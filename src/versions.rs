//! All historical version changes, including cleanup previews and protection.
use crate::core::{err, now, num, txt, Error, Result};
use crate::files;
use axum::http::StatusCode;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};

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

pub fn command(c: &Connection, uid: i64, a: &str, v: &Value) -> Result<Value> {
    let node = num(v, "id");
    match a {
        "restoreVersion" | "deleteVersion" => {
            let current = checked(c, uid, v)?;
            let version = num(v, "version");
            if c.query_row("SELECT parent=-1 FROM nodes WHERE id=?", [node], |r| {
                r.get::<_, bool>(0)
            })? {
                return err("照片空间不支持替换或删除版本");
            }
            if !c.query_row(
                "SELECT EXISTS(SELECT 1 FROM versions WHERE node=? AND id=?)",
                params![node, version],
                |r| r.get::<_, bool>(0),
            )? {
                return err("所选版本不存在，请刷新版本列表");
            }
            if a == "restoreVersion" {
                if version == current {
                    return Ok(json!({"id":node,"unchanged":true}));
                }
                c.execute(
                    "UPDATE nodes SET current=?,modified=? WHERE uid=? AND id=?",
                    params![version, now(), uid, node],
                )?;
            } else {
                if version == current {
                    return err("不能单独删除当前版本，请先恢复其他版本");
                }
                guard_delete(c, version)?;
                c.execute(
                    "DELETE FROM versions WHERE node=? AND id=?",
                    params![node, version],
                )?;
            }
            files::touch_parents(c, uid, node)?;
            Ok(json!({"id":node}))
        }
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
        _ => err("未知版本操作"),
    }
}
