//! User corrections and identity assignment share the same person records.
//! Manual regions always take precedence over inferred matches.
use super::{checked_name, member};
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

pub(super) fn clean_empty(c: &Connection, uid: i64) -> Result<()> {
    c.execute(
        "DELETE FROM photo_people WHERE uid=? AND manual=0 AND
      NOT EXISTS(SELECT 1 FROM photo_faces WHERE person=photo_people.id)",
        [uid],
    )?;
    Ok(())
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
        c.execute(
            "UPDATE nodes SET rev=rev+1 WHERE id IN (SELECT node FROM photo_faces WHERE person=?)",
            [id],
        )?;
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
            "UPDATE nodes SET rev=rev+1 WHERE id IN (SELECT node FROM photo_faces WHERE person=?)",
            [other],
        )?;
        c.execute(
            "UPDATE photo_faces SET person=?,manual=1 WHERE person=?",
            params![id, other],
        )?;
        c.execute("DELETE FROM photo_people WHERE id=?", [other])?;
    }
    if let Some(raw) = v.get("cover") {
        let cover = raw.as_i64().filter(|i| *i != 0);
        if let Some(node) = cover {
            member(c, uid, node, None)?;
            if !c.query_row(
                "SELECT EXISTS(SELECT 1 FROM photo_faces WHERE person=? AND node=? AND ignored=0)",
                params![id, node],
                |r| r.get::<_, bool>(0),
            )? {
                return err("请从此人物的照片中选择封面");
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
    }
    Ok(json!({"id":id}))
}

pub(super) fn face(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let node = num(v, "id");
    member(c, uid, node, Some(num(v, "rev")))?;
    let id = num(v, "face");
    let old = if id > 0 {
        c.query_row(
            "SELECT coalesce(person,0) FROM photo_faces WHERE node=? AND id=?",
            params![node, id],
            |r| r.get::<_, i64>(0),
        )
        .optional()?
        .ok_or_else(|| Error(StatusCode::CONFLICT, "人脸已变化，请刷新".into()))?
    } else {
        0
    };
    let mut person = old;
    if v["delete"] == true {
        if id == 0 {
            return err("请指定要移除的关联");
        }
        if c.execute("DELETE FROM photo_faces WHERE id=? AND box='[]'", [id])? == 0 {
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
        if person > 0
            && c.execute(
                "UPDATE photo_people SET manual=1,rev=rev+1 WHERE uid=? AND id=?",
                params![uid, person],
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
                "SELECT EXISTS(SELECT 1 FROM photo_faces WHERE node=? AND person=? AND ignored=0)",
                params![node, person],
                |r| r.get::<_, bool>(0),
            )? {
                return err("此照片已含该人物");
            }
            c.execute(
                "INSERT INTO photo_faces(node,person,box,manual) VALUES(?,?,'[]',1)",
                params![node, person],
            )?;
        }
    }
    if old != 0 {
        c.execute("UPDATE photo_people SET cover=CASE WHEN cover=?1 AND NOT EXISTS(SELECT 1 FROM photo_faces WHERE node=?1 AND person=?2 AND ignored=0) THEN NULL ELSE cover END,rev=rev+1 WHERE id=?2",params![node,old])?;
    }
    clean_empty(c, uid)?;
    files::touch_parents(c, uid, node)?;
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

// Embeddings are never sent back to clients. Match only this owner's live
// photos. Do not infer the same person twice in a single image.
pub(super) fn assign(c: &Connection, uid: i64, id: i64, values: &Value) -> Result<()> {
    let Some(faces) = values.as_array().filter(|a| a.len() <= 100) else {
        return err("请提供不超过 100 张人脸的特征");
    };
    let mut locked = c
        .prepare("SELECT id,box FROM photo_faces WHERE node=? AND manual=1")?
        .query_map([id], |r| {
            let raw = r.get::<_, String>(1)?;
            Ok((
                r.get::<_, i64>(0)?,
                serde_json::from_str::<Vec<f32>>(&raw).unwrap_or_default(),
            ))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let mut matchers = c.prepare(
        "SELECT f.person,f.embedding FROM photo_faces f JOIN nodes n ON n.id=f.node
        WHERE n.uid=? AND n.trash IS NULL AND n.parent=-1 AND f.node<>? AND f.ignored=0
            AND f.embedding IS NOT NULL AND f.person IS NOT NULL ORDER BY f.id",
    )?;
    let mut used = c.prepare(
        "SELECT DISTINCT person FROM photo_faces WHERE node=? AND manual=1 AND ignored=0 AND person IS NOT NULL")?
        .query_map([id],|row| row.get::<_,i64>(0))?
        .collect::<rusqlite::Result<HashSet<_>>>()?;
    for item in faces {
        let bbox = vector(&item["box"], 4)?;
        if !bbox.iter().all(|x| (0.0..=1.0).contains(x))
            || bbox[2] == 0.
            || bbox[3] == 0.
            || bbox[0] + bbox[2] > 1.001
            || bbox[1] + bbox[3] > 1.001
        {
            return err("人脸框超出图片范围");
        }
        let vector = vector(&item["vector"], 128)?;
        let blob = vector
            .iter()
            .flat_map(|x| x.to_le_bytes())
            .collect::<Vec<_>>();
        if let Some(pos) = locked.iter().position(|(_, old)| same_region(old, &bbox)) {
            let (fid, _) = locked.swap_remove(pos);
            c.execute(
                "UPDATE photo_faces SET embedding=? WHERE id=?",
                params![blob, fid],
            )?;
            continue;
        }
        let mut best = 0.50_f32.powi(2);
        let mut candidate = None;
        let mut rows = matchers.query(params![uid, id])?;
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
                candidate = Some(pid)
            }
        }
        drop(rows);
        let person = if let Some(pid) = candidate {
            c.execute("UPDATE photo_people SET rev=rev+1 WHERE id=?", [pid])?;
            pid
        } else {
            new_person(c, uid, None)?
        };
        used.insert(person);
        c.execute(
            "INSERT INTO photo_faces(node,person,box,embedding) VALUES(?,?,?,?)",
            params![id, person, json!(bbox).to_string(), blob],
        )?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::database;

    #[test]
    fn manual_identity_cannot_be_reassigned_to_a_second_face() -> Result<()> {
        let c = database::memory()?;
        c.execute_batch("INSERT INTO users(id,name,password,quota) VALUES(1,'owner','',10);
            INSERT INTO nodes(id,uid,name,parent,modified) VALUES(1,1,'one.jpg',-1,0),(2,1,'two.jpg',-1,0);
            INSERT INTO photo_data(node,uploaded,taken,camera,width,height)
                VALUES(1,0,'','',100,100),(2,0,'','',100,100);
            INSERT INTO photo_people(id,uid,name,manual) VALUES(1,1,'named',1);
            INSERT INTO photo_faces(node,person,box,manual,embedding) VALUES
                (1,1,'[0,0,0.3,0.3]',1,NULL),(2,1,'[0,0,0.3,0.3]',0,zeroblob(512));")?;
        let results = json!([{"box":[0.6,0.6,0.3,0.3],"vector":vec![0.0;128]}]);
        assign(&c, 1, 1, &results)?;
        let distinct: i64 = c.query_row(
            "SELECT count(DISTINCT person) FROM photo_faces WHERE node=1",
            [],
            |r| r.get(0),
        )?;
        assert_eq!(distinct, 2);
        Ok(())
    }
}
