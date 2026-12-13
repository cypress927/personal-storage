//! Content is derived from immutable objects. A session only searches its own
//! current files and explicitly requested recycle bin entries. Never send whole documents as part of a drive snapshot.
use crate::*;
use std::collections::HashMap;

fn format(name: &str) -> String {
    let ext = name
        .rsplit_once('.')
        .map(|(_, s)| s.to_ascii_lowercase())
        .unwrap_or_default();
    match ext.as_str() {
        "jpeg" | "jpg" | "png" | "webp" | "gif" | "bmp" => "ocr".into(),
        _ if documents::supports(&ext) => ext,
        _ => String::new(),
    }
}
fn enabled(c: &Connection, kind: &str) -> Result<bool> {
    Ok(!kind.is_empty()
        && setting(c, if kind == "ocr" { "ocr" } else { "documents" }, "true")? == "true")
}

pub fn annotate(c: &Connection, uid: i64, data: &mut Value) -> Result<()> {
    let mut statement = c.prepare(
        "SELECT n.id,i.kind,i.error FROM nodes n JOIN versions v ON v.id=n.current
        JOIN content_index i ON i.uid=n.uid AND i.object=v.object
        WHERE n.uid=? AND n.trash IS NULL",
    )?;
    let mut found = statement
        .query_map([uid], |r| {
            Ok((
                (r.get::<_, i64>(0)?, r.get::<_, String>(1)?),
                r.get::<_, String>(2)?,
            ))
        })?
        .collect::<rusqlite::Result<HashMap<_, _>>>()?;
    let settings = &data["settings"].clone();
    for n in data["nodes"].as_array_mut().unwrap() {
        if n["folder"] == true || !n["trash"].is_null() {
            continue;
        }
        let kind = format(txt(n, "name"));
        if kind.is_empty() {
            continue;
        }
        let engine = if kind == "ocr" { "ocr" } else { "documents" };
        n["engine"] = json!(engine);
        if settings[engine] != true {
            n["index"] = json!("off");
            continue;
        }
        let error = found.remove(&(num(n, "id"), kind));
        let status = match error {
            None => "pending",
            Some(s) if s.is_empty() => "ready",
            Some(s) => {
                n["indexError"] = json!(s);
                "failed"
            }
        };
        n["index"] = json!(status);
    }
    data["indexEpoch"] = json!(setting(c, "indexEpoch", "initial")?);
    Ok(())
}

// Changing the search scope must only cancel in-flight publications. Existing
// derived text is removed by an explicit maintenance command, never a toggle.
pub fn advance_epoch(c: &Connection) -> Result<()> {
    c.execute(
        "INSERT OR REPLACE INTO settings VALUES('indexEpoch',?)",
        [token()],
    )?;
    Ok(())
}

pub fn maintain(c: &Connection, action: &str, v: &Value) -> Result<Value> {
    let engine = txt(v, "engine");
    if !matches!(engine, "ocr" | "documents") {
        return err("请指定文档或图片文字索引");
    }
    let active = setting(c, engine, "true")? == "true";
    if active != (action == "rebuildIndex") {
        return err("搜索开关已经变化，请刷新后重新核对");
    }
    if txt(v, "epoch") != setting(c, "indexEpoch", "initial")? {
        return err("索引已更新，请刷新后再确认");
    }
    c.execute(
        "DELETE FROM content_index WHERE (kind='ocr')=?",
        [engine == "ocr"],
    )?;
    advance_epoch(c)?;
    Ok(
        json!({"message":if active{"已请求重建。打开各账号的云盘后将重新提取文字。"}else{"已清除选定的文字索引。文件和描述保留，搜索仍处于关闭状态。"}}),
    )
}

// The same bytes may still be owned by a different user. Keep only derived
// entries for an owner's current references and their current file formats.
pub fn prune(c: &Connection, uid: i64) -> Result<()> {
    c.execute("DELETE FROM content_index AS i WHERE uid=? AND NOT EXISTS (
        SELECT 1 FROM versions v JOIN nodes n ON n.current=v.id AND n.uid=i.uid
        WHERE v.object=i.object AND
          ((i.kind='ocr' AND lower(n.name) GLOB '*.*' AND
            (lower(n.name) LIKE '%.jpg' OR lower(n.name) LIKE '%.jpeg' OR lower(n.name) LIKE '%.png'
             OR lower(n.name) LIKE '%.webp' OR lower(n.name) LIKE '%.gif' OR lower(n.name) LIKE '%.bmp'))
           OR lower(n.name) LIKE '%.'||i.kind)
    )",[uid])?;
    Ok(())
}

struct Source {
    object: String,
    kind: String,
    uid: i64,
}

fn source(c: &Connection, h: &HeaderMap, v: &Value) -> Result<Source> {
    let uid = user(c, h)?;
    if txt(v, "epoch") != setting(c, "indexEpoch", "initial")? {
        return err("索引配置已变更，请刷新");
    }
    let row = c
        .query_row(
            "SELECT n.name,v.object FROM nodes n JOIN versions v ON n.current=v.id AND v.node=n.id
       WHERE n.id=? AND n.uid=? AND n.current=? AND n.trash IS NULL",
            params![num(v, "id"), uid, num(v, "version")],
            |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)),
        )
        .optional()?;
    let Some((name, object)) = row else {
        return err("文件已变化，请刷新后再试");
    };
    let kind = format(&name);
    if name != txt(v, "name") || !enabled(c, &kind)? {
        return err("文件名已变化或内容搜索已关闭，请刷新");
    }
    Ok(Source { uid, kind, object })
}

// Serialize duplicate attempts. Heavy parsing runs outside the metadata lock.
static INDEX: Mutex<()> = Mutex::new(());
fn process(app: &App, h: HeaderMap, v: Value) -> Result<Value> {
    let _slot = INDEX.lock().unwrap();
    let src = {
        let c = app.db.lock().unwrap();
        let src = source(&c, &h, &v)?;
        let done = c
            .query_row(
                "SELECT error FROM content_index WHERE uid=? AND object=? AND kind=?",
                params![src.uid, src.object, src.kind],
                |r| r.get::<_, String>(0),
            )
            .optional()?;
        if let Some(error) = done {
            if error.is_empty() || v["retry"] != true {
                return Ok(json!({"error":error}));
            }
        }
        src
    };
    let result = if src.kind == "ocr" {
        if let Some(e) = v["failure"].as_str() {
            Err(e.chars().take(160).collect())
        } else if let Some(s) = v["text"].as_str().filter(|s| s.len() <= 512 * 1024) {
            Ok(s.trim().to_owned())
        } else {
            return err("图片识别结果无效或超过 512 KiB");
        }
    } else {
        let path = upload::object_path(&app.root, &src.object)?;
        if path.is_symlink() {
            return err("索引对象路径异常");
        }
        documents::extract(&path, &src.kind)
    };
    let (body, error) = match result {
        Ok(s) => (s, String::new()),
        Err(e) => (String::new(), e),
    };
    let c = app.db.lock().unwrap();
    let current = source(&c, &h, &v)?;
    if current.uid != src.uid || current.object != src.object || current.kind != src.kind {
        return err("文件已变化，已放弃过期的索引结果");
    }
    c.execute(
        "INSERT INTO content_index(uid,object,kind,body,error) VALUES(?,?,?,?,?)
        ON CONFLICT(uid,object,kind) DO UPDATE SET body=excluded.body,error=excluded.error",
        params![src.uid, src.object, src.kind, body, error],
    )?;
    Ok(json!({"error":error}))
}

pub async fn index(
    State(app): State<App>,
    h: HeaderMap,
    Json(v): Json<Value>,
) -> Result<Json<Value>> {
    writable(&h)?;
    blocking(app, move |app| process(app, h, v)).await.map(Json)
}

fn snippet(s: &str, pos: usize, term: &str) -> String {
    let before = s[..pos]
        .char_indices()
        .rev()
        .nth(38)
        .map(|(i, _)| i)
        .unwrap_or_default();
    let after = s[pos + term.len()..]
        .char_indices()
        .nth(60)
        .map_or(s.len(), |(i, _)| pos + term.len() + i);
    let mut out = String::new();
    if before > 0 {
        out.push('…')
    }
    out.push_str(&s[before..after]);
    if after < s.len() {
        out.push('…')
    }
    out
}

fn query(app: &App, h: HeaderMap, v: Value) -> Result<Value> {
    let Some(terms) = v["terms"].as_array().filter(|arr| arr.len() <= 25) else {
        return err("最多 25 个搜索词");
    };
    let mut patterns = Vec::new();
    for t in terms {
        let term = txt(t, "value").to_lowercase();
        let mode = txt(t, "match");
        if term.is_empty()
            || term.chars().count() > 256
            || !matches!(mode, "contains" | "prefix" | "suffix" | "exact")
        {
            return err("搜索词或匹配方式无效，每个关键词最多 256 字");
        }
        patterns.push((term, mode, t["highlight"] != false));
    }
    // A read-only WAL snapshot avoids holding the writer during a scan.
    let c = Connection::open_with_flags(
        app.root.join("state/drive.sqlite3"),
        rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
    )?;
    c.execute_batch("PRAGMA temp_store=MEMORY; BEGIN;")?;
    let uid = user(&c, &h)?;
    let documents = setting(&c, "documents", "true")? == "true";
    let ocr = setting(&c, "ocr", "true")? == "true";
    if !documents && !ocr {
        return Ok(json!([]));
    }
    let mut stmt = c.prepare(
        "SELECT n.id,n.current,n.name,i.kind,i.body FROM nodes n
       JOIN versions v ON v.id=n.current AND v.node=n.id
       JOIN content_index i ON n.uid=i.uid AND v.object=i.object
       WHERE n.uid=?1 AND (n.trash IS NULL OR ?4) AND i.error=''
       AND ((i.kind<>'ocr' AND ?2) OR (i.kind='ocr' AND ?3))",
    )?;
    let mut rows = stmt.query(params![uid, documents, ocr, v["trash"] == true])?;
    let mut matches = Vec::new();
    while let Some(row) = rows.next()? {
        let name: String = row.get(2)?;
        let kind: String = row.get(3)?;
        if format(&name) != kind {
            continue;
        }
        let text = row.get::<_, String>(4)?;
        let lower = text.to_lowercase();
        let mut hits = Vec::new();
        let mut excerpts: Vec<String> = Vec::new();
        for (i, (term, mode, highlight)) in patterns.iter().enumerate() {
            let pos = match *mode {
                "prefix" => lower.starts_with(term).then_some(0),
                "suffix" => lower.strip_suffix(term).map(str::len),
                "exact" => (lower == *term).then_some(0),
                _ => lower.find(term),
            };
            if let Some(pos) = pos {
                hits.push(i);
                if *highlight && !excerpts.iter().any(|s| s.to_lowercase().contains(term)) {
                    // Preserve original capitalization. Unicode case conversion
                    // can change byte offsets, so check both boundaries.
                    let sample = if text
                        .get(pos..pos + term.len())
                        .is_some_and(|s| s.to_lowercase() == *term)
                    {
                        &text
                    } else {
                        &lower
                    };
                    excerpts.push(snippet(sample, pos, term));
                }
            }
        }
        matches.push(json!({"id":row.get::<_,i64>(0)?,"version":row.get::<_,i64>(1)?,"hits":hits,"snippet":excerpts.join(" · ")}));
    }
    Ok(Value::Array(matches))
}

pub async fn search(
    State(app): State<App>,
    h: HeaderMap,
    Json(v): Json<Value>,
) -> Result<Json<Value>> {
    writable(&h)?;
    blocking(app, move |app| query(app, h, v)).await.map(Json)
}
