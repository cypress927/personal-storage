//! Photo feature controls and publication. Rebuilds replace derived rows in
//! the same transaction as a successful result. Manual edits survive both
//! rebuilding and explicit clearing.
use super::people;
use crate::accounts::require_admin;
use crate::background;
use crate::core::{err, num, txt, Result};
use rusqlite::{params, Connection};
use serde_json::{json, Value};

pub(crate) const KINDS: [&str; 4] = ["faces", "scenes", "semantic", "geo"];

pub(crate) fn settings(c: &Connection) -> Result<Value> {
    Ok(c.query_row("SELECT epoch,faces,scenes,semantic,geo,thumbs FROM photo_settings WHERE id=1",[],|r|Ok(json!({
        "epoch":r.get::<_,i64>(0)?,"faces":r.get::<_,bool>(1)?,"scenes":r.get::<_,bool>(2)?,
        "semantic":r.get::<_,bool>(3)?,"geo":r.get::<_,bool>(4)?,"thumbs":r.get::<_,bool>(5)?
    })))?)
}
pub(super) fn admin(c: &Connection, uid: i64, a: &str, v: &Value) -> Result<Value> {
    require_admin(c, uid)?;
    let current = settings(c)?;
    if num(v, "epoch") != num(&current, "epoch") {
        return err("照片分析设置已更新，请刷新");
    }
    if a == "photoSettings" {
        let mut next = current.clone();
        for k in KINDS.into_iter().chain(["thumbs"]) {
            if let Some(raw) = v.get(k) {
                if !raw.is_boolean() {
                    return err("请指定开关状态");
                }
                next[k] = raw.clone();
            }
        }
        if next == current {
            return Ok(json!({"unchanged":true}));
        }
        background::rescan(c)?;
        c.execute("UPDATE photo_settings SET epoch=epoch+1,faces=?,scenes=?,semantic=?,geo=?,thumbs=? WHERE id=1",
            params![next["faces"]==true,next["scenes"]==true,next["semantic"]==true,next["geo"]==true,next["thumbs"]==true])?;
        return Ok(json!({"ok":true}));
    }
    let kind = txt(v, "kind");
    if !KINDS.contains(&kind) || v["confirm"] != true {
        return err("请确认要处理的照片索引");
    }
    if current[kind] != (a == "photoRebuild") {
        return err("重建前请开启该项，清除前请关闭该项");
    }
    c.execute("UPDATE photo_settings SET epoch=epoch+1 WHERE id=1", [])?;
    if a == "photoRebuild" {
        let count = background::rebuild(c, kind)?;
        return Ok(json!({"count":count,"message":"已安排后台重建，成功后替换旧结果"}));
    }
    c.execute("DELETE FROM index_tasks WHERE category=?", [kind])?;
    if kind == "faces" {
        c.execute("DELETE FROM photo_faces WHERE manual=0", [])?;
        c.execute(
            "UPDATE photo_faces SET embedding=NULL WHERE embedding IS NOT NULL",
            [],
        )?;
        c.execute("DELETE FROM photo_people WHERE manual=0 AND NOT EXISTS(SELECT 1 FROM photo_faces WHERE person=photo_people.id)",[])?;
    }
    let count = c.execute("DELETE FROM photo_analysis WHERE kind=?", [kind])?;
    Ok(json!({"count":count}))
}

/// Called after the worker has rechecked its ticket, source and epoch while
/// holding the writer. No client-supplied action can publish an index result.
pub(crate) fn publish(
    c: &rusqlite::Transaction<'_>,
    uid: i64,
    id: i64,
    kind: &str,
    mut value: Value,
    rebuild: bool,
) -> Result<()> {
    if !rebuild
        && c.query_row(
            "SELECT EXISTS(SELECT 1 FROM photo_analysis WHERE node=? AND kind=? AND error='')",
            params![id, kind],
            |r| r.get::<_, bool>(0),
        )?
    {
        return Ok(());
    }
    if rebuild && kind == "faces" {
        c.execute("DELETE FROM photo_faces WHERE node=? AND manual=0", [id])?;
        c.execute("UPDATE photo_faces SET embedding=NULL WHERE node=?", [id])?;
    }
    let result = match kind {
        "geo" => value,
        "semantic" => json!(people::vector(&value["vector"], 512)?),
        "faces" => {
            people::assign(c, uid, id, &value)?;
            if rebuild {
                people::clean_empty(c, uid)?;
            }
            Value::Null
        }
        "scenes" => {
            let value = value["scenes"].take();
            let Some(tags) = value.as_array().filter(|a| a.len() <= 64) else {
                return err("场景数量过多");
            };
            if tags.iter().any(|x| {
                x.as_str().is_none_or(|s| {
                    s.len() > 256 || s.trim().is_empty() || s.chars().any(char::is_control)
                })
            }) {
                return err("场景标签不符合要求");
            }
            value
        }
        _ => return err("请指定照片索引类别"),
    };
    c.execute(
        "INSERT INTO photo_analysis(node,kind,result,error) VALUES(?,?,?,'') ON CONFLICT(node,kind)
         DO UPDATE SET result=excluded.result,error=''",
        params![id, kind, result.to_string()],
    )?;
    Ok(())
}
