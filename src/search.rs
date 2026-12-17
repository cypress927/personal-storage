//! Content is derived from immutable objects. A session only searches its own
//! current files and explicitly requested recycle bin entries. Never send whole documents as part of a drive snapshot.
use crate::accounts::user;
use crate::core::{err, num, token, txt, Result};
use crate::server::writable;
use crate::settings::setting;
use crate::{background, blocking, database, documents, settings, App};
use axum::extract::State;
use axum::http::HeaderMap;
use axum::Json;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::collections::HashMap;

pub(crate) fn format(name: &str) -> String {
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
    let opts = settings::read(c)?;
    let active = if engine == "ocr" {
        opts.ocr
    } else {
        opts.documents
    };
    if active != (action == "rebuildIndex") {
        return err("搜索开关已经变化，请刷新后重新核对");
    }
    if txt(v, "epoch") != setting(c, "indexEpoch", "initial")? {
        return err("索引已更新，请刷新后再确认");
    }
    if active {
        background::rebuild(c, engine)?;
    } else {
        c.execute("DELETE FROM index_tasks WHERE category=?", [engine])?;
        c.execute(
            "DELETE FROM content_index WHERE (kind='ocr')=?",
            [engine == "ocr"],
        )?;
    }
    advance_epoch(c)?;
    Ok(
        json!({"message":if active{"已在后台安排重建，成功后替换已有索引。"}else{"已清除选定的文字索引。文件和描述保留，搜索仍处于关闭状态。"}}),
    )
}

// The same bytes may still be owned by a different user. Keep only derived
// entries for an owner's current references and their current file formats.
pub fn prune(c: &Connection, uid: i64) -> Result<()> {
    c.execute(
        "DELETE FROM content_index AS i WHERE uid=? AND NOT EXISTS (
        SELECT 1 FROM versions v JOIN nodes n ON n.current=v.id AND n.uid=i.uid
        WHERE v.object=i.object AND index_format(n.name)=i.kind
    )",
        [uid],
    )?;
    Ok(())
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

// The engine records UTF-16 offsets in the original text. Match positions
// refer to bytes of the lowercased string, whose length can differ in Unicode.
#[derive(serde::Deserialize)]
struct Layout {
    width: u32,
    height: u32,
    boxes: Vec<[u32; 6]>,
}

fn regions(text: &str, layout: &str, mut spans: Vec<(usize, usize)>) -> Vec<[f64; 4]> {
    let Ok(Layout {
        width,
        height,
        boxes,
    }) = serde_json::from_str(layout)
    else {
        return vec![];
    };
    if width == 0 || height == 0 || boxes.is_empty() {
        return vec![];
    }
    let mut offsets = vec![0usize];
    let mut at = 0;
    for ch in text.chars() {
        let next = at + ch.to_lowercase().map(char::len_utf8).sum::<usize>();
        if ch.len_utf16() == 2 {
            offsets.push(at);
        }
        offsets.push(next);
        at = next;
    }
    spans.sort_unstable();
    let mut ranges: Vec<(usize, usize)> = vec![];
    for (start, end) in spans {
        if let Some(last) = ranges.last_mut().filter(|last| last.1 > start) {
            last.1 = last.1.max(end)
        } else {
            ranges.push((start, end))
        }
    }
    let mut out = vec![];
    let (w, h) = (width as f64, height as f64);
    let mut cursor = 0;
    for (start, end) in ranges {
        let mut line: Option<[u32; 4]> = None;
        let mut emit = |[x, y, r, b]: [u32; 4]| {
            out.push([
                x as f64 / w,
                y as f64 / h,
                (r - x) as f64 / w,
                (b - y) as f64 / h,
            ])
        };
        while let Some(&[a, z, x, y, r, b]) = boxes.get(cursor) {
            let (Some(&left), Some(&right)) = (offsets.get(a as usize), offsets.get(z as usize))
            else {
                break;
            };
            if left >= end {
                break;
            }
            cursor += 1;
            if right <= start || r <= x || b <= y || r > width || b > height {
                continue;
            }
            if let Some([lx, ly, lr, lb]) = line {
                if y < lb && b > ly && x >= lx && x.saturating_sub(lr) < (b - y).saturating_mul(3) {
                    line = Some([lx, y.min(ly), lr.max(r), b.max(lb)]);
                    continue;
                }
                emit([lx, ly, lr, lb]);
            }
            line = Some([x, y, r, b]);
        }
        if let Some(last) = line {
            emit(last)
        }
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
        app.root.join(database::FILE),
        rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
    )?;
    c.execute_batch("PRAGMA temp_store=MEMORY; BEGIN;")?;
    let uid = user(&c, &h)?;
    let settings::Site { documents, ocr, .. } = settings::read(&c)?;
    if !documents && !ocr {
        return Ok(json!([]));
    }
    let mut stmt = c.prepare(
        "SELECT n.id,n.current,n.name,i.kind,i.body,i.object FROM nodes n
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
        let mut spans = Vec::new();
        for (i, (term, mode, highlight)) in patterns.iter().enumerate() {
            let pos = match *mode {
                "prefix" => lower.starts_with(term).then_some(0),
                "suffix" => lower.strip_suffix(term).map(str::len),
                "exact" => (lower == *term).then_some(0),
                _ => lower.find(term),
            };
            if let Some(pos) = pos {
                hits.push(i);
                if *highlight && kind == "ocr" {
                    if *mode == "contains" {
                        spans.extend(lower.match_indices(term).map(|(p, s)| (p, p + s.len())));
                    } else {
                        spans.push((pos, pos + term.len()));
                    }
                }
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
        let boxes = if spans.is_empty() {
            vec![]
        } else {
            let layout: Option<String> = c
                .query_row(
                    "SELECT layout FROM ocr_layout WHERE uid=? AND object=?",
                    params![uid, row.get::<_, String>(5)?],
                    |r| r.get(0),
                )
                .optional()?;
            layout
                .map(|s| regions(&text, &s, spans))
                .unwrap_or_default()
        };
        matches.push(json!({"id":row.get::<_,i64>(0)?,"version":row.get::<_,i64>(1)?,"hits":hits,"snippet":excerpts.join(" · "),"boxes":boxes}));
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn index_lifetime_follows_current_formats_even_when_paused() -> Result<()> {
        let c = database::memory()?;
        c.execute_batch("INSERT INTO users(id,name,password,quota) VALUES(1,'owner','',10);
            INSERT INTO objects VALUES('a','a',1);
            INSERT INTO nodes(id,uid,name,current,modified) VALUES(1,1,'one.JpG',1,0),(2,1,'two.ocr',2,0);
            INSERT INTO versions VALUES(1,1,'a',1,0),(2,2,'a',1,0);
            INSERT INTO content_index VALUES(1,'a','ocr','body','');
            INSERT INTO ocr_layout(uid,object,layout) VALUES(1,'a','{}');
            INSERT INTO settings VALUES('ocr','false');")?;
        let has_boxes = || {
            c.query_row("SELECT EXISTS(SELECT 1 FROM ocr_layout)", [], |r| {
                r.get::<_, bool>(0)
            })
        };
        prune(&c, 1)?;
        assert!(has_boxes()?);
        c.execute("UPDATE nodes SET name='one.JPEG',trash=1 WHERE id=1", [])?;
        prune(&c, 1)?;
        assert!(has_boxes()?);
        c.execute("DELETE FROM nodes WHERE id=1", [])?;
        prune(&c, 1)?;
        assert!(!has_boxes()?);
        Ok(())
    }

    #[test]
    fn regions_follow_utf16_and_split_wrapped_lines() {
        // Surrogate pair, expanding lowercase mapping, two Han characters.
        let text = "🗺İ白云";
        let layout = json!({"width":100,"height":100,
            "boxes":[[0,2,0,0,8,9],[2,3,9,0,12,9],[3,4,13,0,21,9],[4,5,0,10,9,20]]});
        let lower = text.to_lowercase();
        let start = lower.find('白').unwrap();
        let span = (start, lower.len());
        assert_eq!(
            regions(text, &layout.to_string(), vec![span, span]),
            vec![[0.13, 0.0, 0.08, 0.09], [0.0, 0.1, 0.09, 0.1]]
        );
        assert!(regions(text, "{}", vec![span]).is_empty());
    }
}
