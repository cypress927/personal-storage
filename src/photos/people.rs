//! Corrections belong to the owner's immutable media source. Entry points
//! still require the selected node and its revision, including in file space.
use super::{checked_name, media_source};
use crate::core::{err, num, txt, Error, Result};
use crate::files;
use axum::http::StatusCode;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::collections::HashSet;

fn new_person(c: &Connection, uid: i64, name: Option<&str>) -> Result<i64> {
    c.execute(
        "INSERT INTO photo_people(uid,name,manual) VALUES(?,?,?)",
        params![uid, name.unwrap_or(""), name.is_some()],
    )?;
    let id = c.last_insert_rowid();
    if name.is_none() {
        c.execute(
            "UPDATE photo_people SET name='未命名人物 '||id WHERE id=?",
            [id],
        )?;
    }
    Ok(id)
}

// A decision about one source affects every current copy, regardless of its
// name or space. Invalidate all affected confirmations, shared ancestors once.
fn touch_sources(c: &Connection, uid: i64, sources: &[i64]) -> Result<()> {
    if sources.is_empty() {
        return Ok(());
    }
    let nodes = c
        .prepare("SELECT node FROM media_current WHERE uid=? AND source IN (SELECT value FROM json_each(?))")?
        .query_map(params![uid, json!(sources).to_string()], |r| r.get(0))?
        .collect::<rusqlite::Result<Vec<i64>>>()?;
    files::touch_revisions(c, uid, &nodes, 0)?;
    // A trashed copy has no live ancestor. Its bin entry can still have
    // a pending permanent-delete confirmation.
    c.execute(
        "WITH affected AS (SELECT id,trash FROM nodes WHERE uid=?1 AND trash IS NOT NULL
           AND id IN (SELECT value FROM json_each(?2)))
         UPDATE nodes SET rev=rev+1 WHERE uid=?1 AND id IN (
           SELECT id FROM affected UNION SELECT trash FROM affected)",
        params![uid, json!(nodes).to_string()],
    )?;
    Ok(())
}

fn touch_person(c: &Connection, uid: i64, id: i64) -> Result<()> {
    let sources = c
        .prepare("SELECT DISTINCT source FROM photo_faces WHERE person=?")?
        .query_map([id], |r| r.get(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    touch_sources(c, uid, &sources)
}

pub(super) fn person(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let id = num(v, "id");
    if id == 0 {
        let id = new_person(c, uid, Some(checked_name(v)?))?;
        return Ok(json!({"id":id}));
    }
    if c.execute(
        "UPDATE photo_people SET manual=1,rev=rev+1 WHERE uid=? AND id=? AND rev=?",
        params![uid, id, num(v, "rev")],
    )? != 1
    {
        return err("人物信息已变化，请刷新后重试");
    }
    if v["delete"] == true {
        touch_person(c, uid, id)?;
        c.execute("DELETE FROM photo_faces WHERE person=? AND box='[]'", [id])?;
        c.execute(
            "UPDATE photo_faces SET person=NULL,ignored=1,manual=1 WHERE person=?",
            [id],
        )?;
        c.execute("DELETE FROM photo_people WHERE id=?", [id])?;
        return Ok(json!({"id":id}));
    }
    if v.get("name").is_some() {
        c.execute(
            "UPDATE photo_people SET name=? WHERE id=?",
            params![checked_name(v)?, id],
        )?;
    }
    if let Some(hidden) = v["hidden"].as_bool() {
        c.execute(
            "UPDATE photo_people SET hidden=? WHERE id=?",
            params![hidden, id],
        )?;
    }
    if let Some(other) = v["merge"].as_i64() {
        if other == id
            || !c.query_row(
                "SELECT EXISTS(SELECT 1 FROM photo_people WHERE uid=? AND id=? AND rev=?)",
                params![uid, other, num(v, "mergeRev")],
                |r| r.get::<_, bool>(0),
            )?
        {
            return err("请选择另一个未变化的人物");
        }
        c.execute(
            "UPDATE photo_faces SET person=?,manual=1 WHERE person=?",
            params![id, other],
        )?;
        c.execute("DELETE FROM photo_people WHERE id=?", [other])?;
    }
    if let Some(raw) = v.get("cover") {
        let cover = raw.as_i64().filter(|i| *i != 0);
        if let Some(node) = cover {
            let source = media_source(c, uid, node, None)?;
            if !c.query_row(
                "SELECT EXISTS(SELECT 1 FROM photo_faces WHERE person=? AND source=? AND ignored=0)",
                params![id, source],
                |r| r.get::<_, bool>(0),
            )? {
                return err("请从含有此人物的图片或视频中选择封面");
            }
        }
        c.execute(
            "UPDATE photo_people SET cover=? WHERE id=?",
            params![cover, id],
        )?;
    }
    // Giving a group a name or a cover is a user decision. Keep its current
    // membership even when the matching model is replaced or deleted.
    if v.get("name").is_some()
        || v.get("cover").is_some()
        || v.get("merge").is_some()
        || v.get("hidden").is_some()
    {
        c.execute("UPDATE photo_faces SET manual=1 WHERE person=?", [id])?;
        touch_person(c, uid, id)?;
    }
    Ok(json!({"id":id}))
}

pub(super) fn face(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let node = num(v, "id");
    let source = media_source(c, uid, node, Some(num(v, "rev")))?;
    let id = num(v, "face");
    if id < 0 {
        return err("请指定有效的人脸");
    }
    let old = if id > 0 {
        c.query_row(
            "SELECT coalesce(person,0) FROM photo_faces WHERE source=? AND id=?",
            params![source, id],
            |r| r.get::<_, i64>(0),
        )
        .optional()?
        .ok_or_else(|| Error(StatusCode::CONFLICT, "人脸已变化，请刷新".into()))?
    } else {
        0
    };
    let mut person = old;
    let mut removed = false;
    if v["delete"] == true {
        if id == 0 {
            return err("请指定要移除的关联");
        }
        removed = c.execute("DELETE FROM photo_faces WHERE id=? AND box='[]'", [id])? == 1;
        if !removed {
            c.execute(
                "UPDATE photo_faces SET person=NULL,ignored=1,manual=1 WHERE id=?",
                [id],
            )?;
        }
    } else {
        if !txt(v, "name").trim().is_empty() {
            person = new_person(c, uid, Some(checked_name(v)?))?;
        } else if let Some(next) = v["person"].as_i64() {
            person = next;
        }
        if person < 0 {
            return err("请指定有效的人物");
        }
        if person > 0
            && c.execute(
                "UPDATE photo_people SET manual=1,rev=rev+(id<>?) WHERE uid=? AND id=?",
                params![old, uid, person],
            )? == 0
        {
            return err("人物已不可用，请重新选择");
        }
        let ignored = v["ignore"].as_bool().unwrap_or(false);
        if person < 1 && !(id > 0 && ignored) {
            return err("请指定人物或创建新人物");
        }
        if id > 0 {
            c.execute(
                "UPDATE photo_faces SET person=nullif(?,0),ignored=?,manual=1 WHERE id=?",
                params![person, ignored, id],
            )?;
        } else {
            if c.query_row(
                "SELECT EXISTS(SELECT 1 FROM photo_faces WHERE source=? AND person=? AND ignored=0)",
                params![source, person],
                |r| r.get::<_, bool>(0),
            )? {
                return err("此内容已含该人物");
            }
            c.execute(
                "INSERT INTO photo_faces(source,person,box,manual) VALUES(?,?,'[]',1)",
                params![source, person],
            )?;
        }
    }
    if old != 0 {
        // The release_auto_person trigger handles deleted links. Reassigning
        // a detected region changes it in place and must retire its old group.
        c.execute(
            "UPDATE photo_people SET rev=rev+?4,cover=CASE WHEN cover IN
              (SELECT node FROM media_current WHERE uid=?1 AND source=?2)
              AND NOT EXISTS(SELECT 1 FROM photo_faces WHERE source=?2 AND person=?3 AND ignored=0)
              THEN NULL ELSE cover END WHERE uid=?1 AND id=?3",
            params![uid, source, old, !removed],
        )?;
        if !removed {
            c.execute(
                "DELETE FROM photo_people WHERE uid=? AND id=? AND manual=0 AND
                   NOT EXISTS(SELECT 1 FROM photo_faces WHERE person=photo_people.id)",
                params![uid, old],
            )?;
        }
    }
    touch_sources(c, uid, &[source])?;
    Ok(json!({"id":node,"person":person}))
}

pub(super) fn vector(value: &Value, len: usize) -> Result<Vec<f32>> {
    let Some(xs) = value.as_array().filter(|v| v.len() == len) else {
        return err("分析特征维度不匹配");
    };
    xs.iter()
        .map(|v| {
            v.as_f64()
                .filter(|x| x.abs() <= 16.)
                .map(|x| x as f32)
                .ok_or_else(|| Error(StatusCode::CONFLICT, "分析特征值无效".into()))
        })
        .collect()
}

fn same_region(a: &[f32], b: &[f32]) -> bool {
    if a.len() != 4 || b.len() != 4 {
        return false;
    }
    let overlap = |k: usize| ((a[k] + a[k + 2]).min(b[k] + b[k + 2]) - a[k].max(b[k])).max(0.);
    let area = overlap(0) * overlap(1);
    area * 2. > a[2] * a[3] + b[2] * b[3] - area
}

// Clearing alone does not unlock names, suppressions or hand-selected regions.
// Trigger release_auto_person removes only orphaned, never-edited identities.
pub(super) fn clear_automatic(c: &Connection, source: Option<i64>) -> Result<()> {
    if let Some(id) = source {
        // Keep the per-source rebuild on the source index.
        c.execute("DELETE FROM photo_faces WHERE source=? AND manual=0", [id])?;
        c.execute("UPDATE photo_faces SET embedding=NULL WHERE source=?", [id])?;
    } else {
        c.execute("DELETE FROM photo_faces WHERE manual=0", [])?;
        c.execute(
            "UPDATE photo_faces SET embedding=NULL WHERE embedding IS NOT NULL",
            [],
        )?;
    }
    Ok(())
}

struct Region {
    id: i64,
    person: Option<i64>,
    time: f64,
    bbox: Vec<f32>,
    ignored: bool,
    manual: bool,
}

fn regions(c: &Connection, source: i64) -> Result<Vec<Region>> {
    let mut q = c.prepare(
        "SELECT id,person,time,box,ignored,manual FROM photo_faces WHERE source=? ORDER BY id",
    )?;
    let rows = q.query_map([source], |r| {
        let raw = r.get::<_, String>(3)?;
        Ok(Region {
            id: r.get(0)?,
            person: r.get(1)?,
            time: r.get(2)?,
            bbox: serde_json::from_str(&raw).unwrap_or_default(),
            ignored: r.get(4)?,
            manual: r.get(5)?,
        })
    })?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

fn merge_faces(c: &Connection, uid: i64, keep: i64, other: i64) -> Result<()> {
    let mut existing = regions(c, keep)?;
    let incoming = regions(c, other)?;
    if existing.is_empty() && incoming.is_empty() {
        return Ok(());
    }
    touch_sources(c, uid, &[keep, other])?;
    c.execute(
        "UPDATE photo_people SET rev=rev+1 WHERE uid=? AND id IN
          (SELECT person FROM photo_faces WHERE source IN (?,?))",
        params![uid, keep, other],
    )?;
    for face in incoming {
        // A tag with no box is a whole-item assertion. Different people can
        // both be tagged. A region, by contrast, can only have one identity.
        let Some(i) = existing.iter().position(|r| {
            r.time == face.time
                && (same_region(&r.bbox, &face.bbox)
                    || (r.bbox.is_empty() && face.bbox.is_empty() && r.person == face.person))
        }) else {
            continue;
        };
        let found = existing.swap_remove(i);
        if face.manual
            && found.manual
            && (face.person != found.person || face.ignored != found.ignored)
        {
            return err(
                "相同内容的同一人脸有不同的手动标记。请先统一人物或忽略状态，再整理重复内容",
            );
        }
        // A manual decision takes priority. A successful detection from the
        // other copy can supply a missing embedding without changing labels.
        let (winner, loser) = if face.manual && !found.manual {
            (face.id, found.id)
        } else {
            (found.id, face.id)
        };
        c.execute(
            "UPDATE photo_faces SET embedding=(SELECT embedding FROM photo_faces WHERE id=?)
             WHERE id=? AND embedding IS NULL",
            params![loser, winner],
        )?;
        c.execute("DELETE FROM photo_faces WHERE id=?", [loser])?;
    }
    c.execute(
        "UPDATE photo_faces SET source=? WHERE source=?",
        params![keep, other],
    )?;
    Ok(())
}

/// Called in the consolidation transaction, *before* the versions are
/// redirected. Each owner retains their own indices, including disabled ones.
pub(crate) fn merge_sources(c: &Connection, keep: &str, drop_object: &str) -> Result<()> {
    if keep == drop_object {
        return Ok(());
    }
    let pairs = c
        .prepare(
            "SELECT old.uid,old.id,target.id FROM media_sources old
          LEFT JOIN media_sources target ON target.uid=old.uid AND target.object=?
          WHERE old.object=?",
        )?
        .query_map(params![keep, drop_object], |r| {
            Ok((
                r.get::<_, i64>(0)?,
                r.get::<_, i64>(1)?,
                r.get::<_, Option<i64>>(2)?,
            ))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    for (uid, other, target) in pairs {
        if let Some(id) = target {
            merge_faces(c, uid, id, other)?;
            c.execute(
                "INSERT INTO photo_analysis(source,kind,result,error)
                   SELECT ?,kind,result,error FROM photo_analysis WHERE source=?
                 ON CONFLICT(source,kind) DO UPDATE SET result=excluded.result,error=''
                   WHERE excluded.error='' AND photo_analysis.error<>''",
                params![id, other],
            )?;
            c.execute("DELETE FROM media_sources WHERE id=?", [other])?;
        } else {
            c.execute(
                "UPDATE media_sources SET object=? WHERE id=?",
                params![keep, other],
            )?;
        }
    }
    Ok(())
}

fn nearest(
    matchers: &mut rusqlite::Statement<'_>,
    uid: i64,
    vector: &[f32],
    used: &HashSet<i64>,
) -> Result<Option<i64>> {
    let mut best = 0.50_f32.powi(2);
    let mut candidate = None;
    let mut rows = matchers.query([uid])?;
    while let Some(row) = rows.next()? {
        let pid = row.get::<_, i64>(0)?;
        if used.contains(&pid) {
            continue;
        }
        let bytes = row.get::<_, Vec<u8>>(1)?;
        if bytes.len() != 512 {
            continue;
        }
        let mut distance = 0.;
        for (a, b) in vector.iter().zip(bytes.as_chunks::<4>().0) {
            let other = f32::from_le_bytes(*b);
            distance += (*a - other).powi(2);
            if distance >= best {
                break;
            }
        }
        if distance < best {
            best = distance;
            candidate = Some(pid);
        }
    }
    Ok(candidate)
}

// Never expose embeddings or use another owner's examples. A person may
// appear across many samples, but only once per frame. First restore all
// hand-edited examples, so a later correction can guide an earlier frame.
pub(super) fn assign(
    c: &Connection,
    uid: i64,
    source: i64,
    samples: &[(f64, &Value)],
) -> Result<()> {
    let locked = regions(c, source)?;
    let mut pending = vec![];
    for &(time, values) in samples {
        let Some(faces) = values.as_array().filter(|a| a.len() <= 100) else {
            return err("每个画面最多支持 100 张人脸");
        };
        let mut regions: Vec<_> = locked
            .iter()
            .filter(|r| r.time == time && r.manual)
            .collect();
        let used: HashSet<_> = regions
            .iter()
            .filter(|r| !r.ignored)
            .filter_map(|r| r.person)
            .collect();
        let mut detections = vec![];
        for item in faces {
            let bbox = vector(&item["box"], 4)?;
            if !bbox.iter().all(|x| (0.0..=1.0).contains(x))
                || bbox[2] == 0.
                || bbox[3] == 0.
                || bbox[0] + bbox[2] > 1.001
                || bbox[1] + bbox[3] > 1.001
            {
                return err("人脸框超出画面范围");
            }
            let vector = vector(&item["vector"], 128)?;
            let blob = vector
                .iter()
                .flat_map(|x| x.to_le_bytes())
                .collect::<Vec<_>>();
            if let Some(pos) = regions.iter().position(|r| same_region(&r.bbox, &bbox)) {
                let fid = regions.swap_remove(pos).id;
                c.execute(
                    "UPDATE photo_faces SET embedding=? WHERE id=?",
                    params![blob, fid],
                )?;
            } else {
                detections.push((bbox, vector, blob));
            }
        }
        pending.push((time, used, detections));
    }
    let mut matchers = c.prepare(
        "SELECT f.person,f.embedding FROM photo_faces f JOIN photo_people p ON p.id=f.person
        WHERE p.uid=?1 AND f.ignored=0 AND f.embedding IS NOT NULL AND f.source IN (
          SELECT m.source FROM media_current m JOIN nodes n ON n.id=m.node
          WHERE m.uid=?1 AND n.trash IS NULL) ORDER BY f.id",
    )?;
    for (time, mut used, detections) in pending {
        for (bbox, vector, blob) in detections {
            let person = if let Some(pid) = nearest(&mut matchers, uid, &vector, &used)? {
                c.execute("UPDATE photo_people SET rev=rev+1 WHERE id=?", [pid])?;
                pid
            } else {
                new_person(c, uid, None)?
            };
            used.insert(person);
            c.execute(
                "INSERT INTO photo_faces(source,person,time,box,embedding) VALUES(?,?,?,?,?)",
                params![source, person, time, json!(bbox).to_string(), blob],
            )?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests;
