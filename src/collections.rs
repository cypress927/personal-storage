//! Immutable link membership and explicit, revision-checked version maintenance.
use crate::*;
use std::collections::HashSet;

pub fn state(c: &Connection, uid: i64) -> Result<Value> {
    let mut query = c.prepare(
        "SELECT x.share,v.id,n.id,x.name,v.size
        FROM share_versions x JOIN shares s ON s.id=x.share
        JOIN versions v ON v.id=x.version JOIN nodes n ON n.id=v.node
        WHERE n.uid=?1 AND s.uid=?1 AND n.trash IS NULL
        ORDER BY x.share,x.version<>s.version,x.version",
    )?;
    let entries = query
        .query_map([uid], |r| {
            Ok(json!({
                "share":r.get::<_,i64>(0)?,"version":r.get::<_,i64>(1)?,
                "node":r.get::<_,i64>(2)?,"name":r.get::<_,String>(3)?,"size":r.get::<_,i64>(4)?
            }))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    Ok(json!({"entries":entries}))
}

pub fn guard_delete(c: &Connection, version: i64) -> Result<()> {
    let (keep, linked): (bool, bool) = c.query_row(
        "SELECT EXISTS(SELECT 1 FROM version_notes WHERE version=?1 AND keep=1),
                EXISTS(SELECT 1 FROM share_versions x JOIN shares s ON s.id=x.share
                       WHERE x.version=?1 AND s.expires>?2)",
        params![version, now()],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?;
    if keep {
        return err("该版本已指定保留，请先在历史版本中取消保留或另存为新文件");
    }
    if linked {
        return err("该版本仍关联有效或已暂停的分享，请先撤销链接或另存为新文件");
    }
    Ok(())
}

fn checked(c: &Connection, uid: i64, v: &Value) -> Result<i64> {
    let current=c.query_row("SELECT current FROM nodes WHERE id=? AND uid=? AND rev=? AND trash IS NULL AND folder=0",
        params![num(v,"id"),uid,num(v,"rev")],|r|r.get::<_,i64>(0)).optional()?;
    current.ok_or_else(|| {
        Error(
            StatusCode::CONFLICT,
            "文件已变化或不可用，请刷新并重新核对版本".into(),
        )
    })
}

fn preview(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let current = checked(c, uid, v)?;
    if c.query_row(
        "SELECT parent=-1 FROM nodes WHERE id=?",
        [num(v, "id")],
        |r| r.get::<_, bool>(0),
    )? {
        return err("照片空间没有可清理的历史版本");
    }
    let Some(amount) = v["amount"].as_i64() else {
        return err("请填写整数");
    };
    let (keep, cutoff) = match txt(v, "policy") {
        "count" if (0..=1_000_000).contains(&amount) => (amount, i64::MAX),
        "days" if (1..=36500).contains(&amount) => (0, now() - 86400 * amount),
        _ => return err("请填写 0 至 1000000 个历史版本，或 1 至 36500 天"),
    };
    let mut q = c.prepare(
        "SELECT v.id,v.size,v.created,coalesce(m.keep,0),
      EXISTS(SELECT 1 FROM share_versions x JOIN shares s ON s.id=x.share
             WHERE x.version=v.id AND s.expires>?3)
      FROM versions v LEFT JOIN version_notes m ON m.version=v.id
      WHERE v.node=?1 AND v.id<>?2 ORDER BY v.created DESC,v.id DESC LIMIT -1 OFFSET ?4",
    )?;
    let mut rows = q.query(params![num(v, "id"), current, now(), keep])?;
    let mut ids = Vec::new();
    let mut skipped = Vec::new();
    let mut bytes = 0_i64;
    while let Some(r) = rows.next()? {
        if r.get::<_, i64>(2)? >= cutoff {
            continue;
        }
        let id = r.get::<_, i64>(0)?;
        if r.get::<_, bool>(3)? || r.get::<_, bool>(4)? {
            skipped.push(id);
        } else {
            ids.push(id);
            bytes += r.get::<_, i64>(1)?;
        }
    }
    Ok(json!({"ids":ids,"skipped":skipped,"bytes":bytes}))
}

fn list(v: &Value) -> Result<&[Value]> {
    match v["items"].as_array() {
        Some(items) if (1..=1000).contains(&items.len()) => Ok(items),
        _ => err("请一次选择 1 至 1000 项"),
    }
}

fn share(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let entries = list(v)?;
    let mut seen = HashSet::new();
    for item in entries {
        let id = num(item, "id");
        if !seen.insert(id) {
            return err("每个文件只能选择一个版本");
        }
        let current = checked(c, uid, item)?;
        if current != num(item, "version")
            && c.query_row("SELECT parent=-1 FROM nodes WHERE id=?", [id], |r| {
                r.get::<_, bool>(0)
            })?
        {
            return err("实况照片必须成组分享");
        }
        if !c.query_row(
            "SELECT EXISTS(SELECT 1 FROM versions WHERE node=? AND id=?)",
            params![id, num(item, "version")],
            |r| r.get::<_, bool>(0),
        )? {
            return err("版本不属于该文件，请重新选择");
        }
    }
    // Single links and manifests use exactly the same access policy and token.
    let first = &entries[0];
    let request = json!({"id":first["id"],"rev":first["rev"],"version":first["version"],
                        "days":v["days"],"code":txt(v,"code")});
    if v.get("code").is_some_and(|code| !code.is_string()) {
        return err("访问码格式无效");
    }
    let link = files::command(c, uid, "share", &request)?;
    for item in &entries[1..] {
        let node = num(item, "id");
        c.execute(
            "INSERT INTO share_files(share,version,name)
                   SELECT ?,?,name FROM nodes WHERE id=? AND uid=?",
            params![num(&link, "id"), num(item, "version"), node, uid],
        )?;
        files::touch_parents(c, uid, node)?;
    }
    c.execute(
        "INSERT INTO share_files(share,version,name)
        SELECT ?1,p.version,p.name FROM live_pairs p JOIN nodes n ON n.id=p.photo
        JOIN json_each(?2) AS j ON json_extract(j.value,'$.id')=p.photo
        WHERE j.key>0 AND n.uid=?3 AND n.current=json_extract(j.value,'$.version')",
        params![num(&link, "id"), v["items"].to_string(), uid],
    )?;
    Ok(link)
}

pub fn touch_members(c: &Connection, uid: i64, share: i64) -> Result<()> {
    let mut q = c.prepare(
        "SELECT v.node FROM share_files x JOIN versions v ON v.id=x.version WHERE x.share=?",
    )?;
    let nodes = q
        .query_map([share], |r| r.get::<_, i64>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    for node in nodes {
        files::touch_parents(c, uid, node)?;
    }
    Ok(())
}

pub fn revoke(c: &Connection, uid: i64, id: i64) -> Result<()> {
    let node: i64 = c.query_row(
        "SELECT v.node FROM shares s JOIN versions v ON v.id=s.version
                               WHERE s.id=? AND s.uid=?",
        params![id, uid],
        |r| r.get(0),
    )?;
    touch_members(c, uid, id)?;
    files::touch_parents(c, uid, node)?;
    c.execute("DELETE FROM shares WHERE uid=? AND id=?", params![uid, id])?;
    Ok(())
}

fn revoke_all(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    // Validate against a single snapshot. Several links can share a file.
    let mut ids = HashSet::new();
    for item in list(v)? {
        let id = num(item, "id");
        if !c.query_row("SELECT EXISTS(SELECT 1 FROM shares s JOIN versions v ON v.id=s.version
              JOIN nodes n ON n.id=v.node WHERE s.id=?1 AND s.uid=?2 AND n.uid=?2 AND n.rev=?3 AND n.trash IS NULL)",
              params![id,uid,num(item,"rev")], |r|r.get::<_,bool>(0))?{
            return err("分享列表已变化，未撤销任何链接。请刷新并核对");
        }
        ids.insert(id);
    }
    for id in &ids {
        revoke(c, uid, *id)?;
    }
    Ok(json!({"count":ids.len()}))
}

pub fn command(c: &Connection, _root: &Path, uid: i64, a: &str, v: &Value) -> Result<Value> {
    let node = num(v, "id");
    match a {
        "collShare" => share(c, uid, v),
        "collRevoke" => revoke_all(c, uid, v),
        "collVersion" => {
            if checked(c, uid, v)? != num(v, "version")
                && c.query_row("SELECT parent=-1 FROM nodes WHERE id=?", [node], |r| {
                    r.get::<_, bool>(0)
                })?
            {
                return err("实况视频不能单独设置版本");
            }
            let version = num(v, "version");
            let (Some(note), Some(keep)) = (v["note"].as_str(), v["keep"].as_bool()) else {
                return err("请核对版本备注和保留状态");
            };
            if note.chars().count() > 1000 || note.contains('\0') {
                return err("备注最多 1000 字，不可包含空字符");
            }
            if !c.query_row(
                "SELECT EXISTS(SELECT 1 FROM versions WHERE id=? AND node=?)",
                params![version, node],
                |r| r.get::<_, bool>(0),
            )? {
                return err("该版本不可用");
            }
            let changed = if !keep && note.is_empty() {
                c.execute("DELETE FROM version_notes WHERE version=?", [version])?
            } else {
                c.execute(
                    "INSERT INTO version_notes(version,note,keep) VALUES(?,?,?)
                   ON CONFLICT(version) DO UPDATE SET note=excluded.note,keep=excluded.keep
                   WHERE note<>excluded.note OR keep<>excluded.keep",
                    params![version, note, keep],
                )?
            };
            if changed > 0 {
                files::touch_parents(c, uid, node)?;
            }
            Ok(json!({"id":node,"version":version}))
        }
        "collPreview" => preview(c, uid, v),
        "collClean" => {
            let result = preview(c, uid, v)?;
            if v["ids"] != result["ids"] || result["ids"] == json!([]) {
                return err("待删除版本已变化或为空，请重新预览");
            }
            c.execute(
                "DELETE FROM versions WHERE node=? AND id IN (SELECT value FROM json_each(?))",
                params![node, result["ids"].to_string()],
            )?;
            files::touch_parents(c, uid, node)?;
            Ok(result)
        }
        _ => err("未知版本或分享操作"),
    }
}

pub fn routes() -> Router<App> {
    Router::new().route("/api/share-list", post(download::manifest))
}
