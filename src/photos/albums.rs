//! A move changes two sets of memberships, never the library originals.
//! Revision checks, cover updates and the command receipt share one transaction.
use super::{checked_name, member};
use crate::core::{err, num, Result};
use crate::{files, upload};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::collections::HashSet;

fn available(c: &Connection, uid: i64, album: i64, rev: Option<i64>) -> Result<bool> {
    Ok(
        c.prepare("SELECT 1 FROM photo_albums WHERE uid=?1 AND id=?2 AND (?3 IS NULL OR rev=?3)")?
            .exists(params![uid, album, rev])?,
    )
}

// Validate new choices against this account. A previously accepted upload
// may finish after deletion; let it save the original and report the loss.
pub(crate) fn album_target(
    c: &Connection,
    uid: i64,
    v: &Value,
    parent: i64,
    original: i64,
) -> Result<i64> {
    let original = if parent == super::LIBRARY {
        original
    } else {
        0
    };
    let Some(raw) = v.get("album") else {
        return Ok(original);
    };
    let Some(album) = raw.as_i64().filter(|n| *n >= 0) else {
        return err("请选择有效的目标相册");
    };
    if album != 0
        && (parent != super::LIBRARY || (album != original && !available(c, uid, album, None)?))
    {
        return err("目标相册不可用，请重新选择相册或仅保存到媒体库");
    }
    Ok(album)
}

fn touch(c: &Connection, album: i64) -> Result<()> {
    c.execute("UPDATE photo_albums SET rev=rev+1 WHERE id=?", [album])?;
    Ok(())
}

fn link(c: &Connection, album: i64, node: i64) -> Result<bool> {
    Ok(c.execute(
        "INSERT INTO photo_members(album,node) VALUES(?,?) ON CONFLICT(album,node) DO NOTHING",
        params![album, node],
    )? != 0)
}

fn unlink(c: &Connection, album: i64, node: i64) -> Result<bool> {
    let removed = c.execute(
        "DELETE FROM photo_members WHERE album=? AND node=?",
        params![album, node],
    )? != 0;
    if removed {
        c.execute(
            "UPDATE photo_albums SET cover=NULL WHERE id=? AND cover=?",
            params![album, node],
        )?;
    }
    Ok(removed)
}

// A queued upload follows the album's identity across renames and other
// uploads. A deleted target must not prevent saving the new library item.
pub(crate) fn add_uploaded(c: &Connection, uid: i64, album: i64, node: i64) -> Result<bool> {
    if !available(c, uid, album, None)? {
        return Ok(false);
    }
    member(c, uid, node, None)?;
    if link(c, album, node)? {
        touch(c, album)?;
    }
    Ok(true)
}

#[derive(Default)]
struct Changes {
    added: usize,
    existing: usize,
    removed: usize,
}

fn members(c: &Connection, uid: i64, id: i64, v: &Value) -> Result<Changes> {
    let from = v.get("from").map(|source| num(source, "id"));
    if let Some(source) = from {
        if source == id
            || v["add"].as_array().is_none_or(Vec::is_empty)
            || v.get("remove").is_some()
        {
            return err("请选择要移动的媒体和另一个目标相册");
        }
        if !available(c, uid, source, Some(num(&v["from"], "rev")))? {
            return err("原相册已变化，请刷新后重新选择");
        }
    }

    let mut changes = Changes::default();
    let mut seen = HashSet::new();
    let mut changed = Vec::new();
    for verb in ["add", "remove"] {
        let Some(raw) = v.get(verb) else { continue };
        let Some(items) = raw.as_array().filter(|a| seen.len() + a.len() <= 5000) else {
            return err("每次可处理至多 5000 项媒体");
        };
        for item in items {
            let (node, rev) = match item.as_i64() {
                Some(node) => (node, None),
                None => (num(item, "id"), Some(num(item, "rev"))),
            };
            if !seen.insert(node) {
                return err("所选媒体有重复，请重新选择");
            }
            member(c, uid, node, rev)?;
            if verb == "remove" {
                if unlink(c, id, node)? {
                    changes.removed += 1;
                    changed.push(node);
                }
                continue;
            }
            // A move still removes the source membership when the target
            // already contains the item. Touch each changed node only once.
            if let Some(source) = from {
                if !unlink(c, source, node)? {
                    return err("所选媒体已不在原相册中，请刷新后重新选择");
                }
                changes.removed += 1;
            }
            let added = link(c, id, node)?;
            if added {
                changes.added += 1;
            } else {
                changes.existing += 1;
            }
            if added || from.is_some() {
                changed.push(node);
            }
        }
    }
    if !changed.is_empty() {
        files::touch_revisions(c, uid, &changed, 0)?;
    }
    if let Some(source) = from {
        touch(c, source)?;
    }
    if changes.added > 0 {
        upload::resolve_album_issues(c, uid, &changed)?;
    }
    Ok(changes)
}

pub(super) fn command(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let mut id = num(v, "id");
    let new = id == 0;
    if v["delete"] == true
        && (new
            || ["add", "remove", "from"]
                .iter()
                .any(|k| v.get(*k).is_some()))
    {
        return err("请单独确认要删除的相册");
    }
    if new {
        let name = checked_name(v)?;
        c.execute(
            "INSERT INTO photo_albums(uid,name,position)
             SELECT ?1,?2,coalesce(max(position),-1)+1 FROM photo_albums WHERE uid=?1",
            params![uid, name],
        )?;
        id = c.last_insert_rowid();
    } else {
        if !available(c, uid, id, Some(num(v, "rev")))? {
            return err("相册已变化，请刷新后重试");
        }
        if v["delete"] == true {
            c.execute(
                "UPDATE photo_data SET lost_albums=lost_albums+1 WHERE node IN
                 (SELECT m.node FROM photo_members m JOIN nodes n ON n.id=m.node
                  WHERE m.album=? AND n.trash IS NOT NULL)",
                [id],
            )?;
            c.execute("DELETE FROM photo_albums WHERE id=?", [id])?;
            return Ok(json!({"id":id}));
        }
        if v.get("name").is_some() {
            c.execute(
                "UPDATE photo_albums SET name=? WHERE id=?",
                params![checked_name(v)?, id],
            )?;
        }
    }
    let Changes {
        added,
        existing,
        removed,
    } = members(c, uid, id, v)?;
    let edited = ["name", "cover", "position"]
        .iter()
        .any(|k| v.get(*k).is_some());
    if !new && (edited || added > 0 || (removed > 0 && v.get("from").is_none())) {
        touch(c, id)?;
    }
    if let Some(raw) = v.get("cover") {
        let cover = raw.as_i64().filter(|i| *i != 0);
        if let Some(node) = cover {
            member(c, uid, node, None)?;
            if !c.query_row(
                "SELECT EXISTS(SELECT 1 FROM photo_members WHERE album=? AND node=?)",
                params![id, node],
                |r| r.get::<_, bool>(0),
            )? {
                return err("封面必须是本相册内的媒体");
            }
        }
        c.execute(
            "UPDATE photo_albums SET cover=? WHERE id=?",
            params![cover, id],
        )?;
    }
    if let Some(pos) = v["position"].as_u64() {
        let mut sorted = c
            .prepare("SELECT id FROM photo_albums WHERE uid=? AND id<>? ORDER BY position,id")?
            .query_map(params![uid, id], |r| r.get::<_, i64>(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        sorted.insert((pos as usize).min(sorted.len()), id);
        for (p, album) in sorted.into_iter().enumerate() {
            c.execute(
                "UPDATE photo_albums SET position=?1,rev=rev+1 WHERE id=?2 AND position<>?1",
                params![p as i64, album],
            )?;
        }
    }
    Ok(json!({"id":id, "added":added, "existing":existing, "removed":removed}))
}
