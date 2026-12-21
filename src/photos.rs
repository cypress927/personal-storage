//! A photo has a regular node and immutable content, but no file-system parent.
//! All writes run in the enclosing idempotent command transaction.
use crate::accounts::is_admin;
use crate::core::{check_name, err, num, txt, Result};
use crate::files;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::path::Path;
mod albums;
mod analysis;
mod metadata;
mod people;
pub(crate) mod semantic;
pub(crate) use albums::{add_uploaded, album_target};
pub(crate) use analysis::{publish, settings, KINDS};
pub(crate) use metadata::{attach, check_rename, properties, valid_date};
pub(crate) use people::merge_sources;
pub(crate) use semantic::semantic_matches;

pub(crate) fn image(name: &str) -> bool {
    name.rsplit_once('.').is_some_and(|(_, ext)| {
        matches!(
            ext.to_ascii_lowercase().as_str(),
            "jpg" | "jpeg" | "gif" | "webp" | "bmp" | "png" | "heic" | "heif"
        )
    })
}
pub(crate) fn supported(name: &str) -> bool {
    image(name) || crate::video::is_video(name)
}

fn media_source(c: &Connection, uid: i64, node: i64, rev: Option<i64>) -> Result<i64> {
    let row = c
        .query_row(
            "SELECT m.source,n.name FROM media_current m JOIN nodes n ON n.id=m.node
        WHERE m.uid=?1 AND m.node=?2 AND n.trash IS NULL AND (?3 IS NULL OR n.rev=?3)",
            params![uid, node, rev],
            |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)),
        )
        .optional()?;
    match row {
        Some((source, name)) if supported(&name) => Ok(source),
        _ => err("媒体已变化或不可用，请刷新后重试"),
    }
}

pub const LIBRARY: i64 = -1;

fn member(c: &Connection, uid: i64, node: i64, rev: Option<i64>) -> Result<()> {
    if !c.query_row("SELECT EXISTS(SELECT 1 FROM photo_data d JOIN nodes n ON d.node=n.id
        WHERE n.uid=?1 AND n.id=?2 AND n.parent=-1 AND n.trash IS NULL AND (?3 IS NULL OR n.rev=?3))",
        params![uid,node,rev], |r|r.get::<_,bool>(0))?{
        return err("媒体已变化或不可用，请刷新后重试")
    }
    Ok(())
}

fn nullable_coordinate(v: &Value, key: &str, limit: f64) -> Result<Option<f64>> {
    if v[key].is_null() {
        return Ok(None);
    }
    match v[key].as_f64().filter(|n| n.abs() <= limit) {
        Some(n) => Ok(Some(n)),
        _ => err("请检查经纬度，纬度为 -90 至 90，经度为 -180 至 180"),
    }
}

fn edit(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let id = num(v, "id");
    member(c, uid, id, Some(num(v, "rev")))?;
    if let Some(taken) = v.get("taken") {
        if !taken.is_null()
            && taken
                .as_str()
                .is_none_or(|s| !s.is_empty() && !metadata::valid_date(s))
        {
            return err("请填写有效的拍摄日期和时间");
        }
        c.execute(
            "UPDATE photo_data SET edited_taken=? WHERE node=?",
            params![taken.as_str(), id],
        )?;
    }
    if v["resetLocation"] == true {
        c.execute(
            "UPDATE photo_data SET edited_lat=NULL,edited_lng=NULL,edited_place=NULL WHERE node=?",
            [id],
        )?;
    } else if ["lat", "lng", "place"]
        .iter()
        .any(|key| v.get(key).is_some())
    {
        let lat = nullable_coordinate(v, "lat", 90.)?;
        let lng = nullable_coordinate(v, "lng", 180.)?;
        let place = txt(v, "place").trim();
        if lat.is_some() != lng.is_some()
            || place.chars().count() > 250
            || place.chars().any(char::is_control)
        {
            return err("请填写完整的经纬度，地点限 250 字");
        }
        c.execute(
            "UPDATE photo_data SET edited_lat=?,edited_lng=?,edited_place=? WHERE node=?",
            params![lat, lng, place, id],
        )?;
    }
    files::touch_parents(c, uid, id)?;
    Ok(json!({"id":id}))
}

fn checked_name(v: &Value) -> Result<&str> {
    let name = txt(v, "name").trim();
    check_name(name)?;
    if name.chars().count() > 80 {
        return err("名称最多 80 个字");
    }
    Ok(name)
}

pub fn detach(c: &Connection, id: i64) -> Result<()> {
    c.execute("UPDATE photo_albums SET rev=rev+1 WHERE id IN(SELECT album FROM photo_members WHERE node=?)",[id])?;
    c.execute("DELETE FROM photo_data WHERE node=?", [id])?;
    Ok(())
}

pub fn command(c: &Connection, root: &Path, uid: i64, a: &str, v: &Value) -> Result<Value> {
    match a {
        "photoTransfer" => files::photo_transfer(c, root, uid, v),
        "photoAlbum" => albums::command(c, uid, v),
        "photoMeta" => edit(c, uid, v),
        "photoFace" => people::face(c, uid, v),
        "photoPerson" => people::person(c, uid, v),
        "photoSettings" | "photoRebuild" | "photoClear" => analysis::admin(c, uid, a, v),
        _ => err("不支持的媒体操作"),
    }
}

// Keep the expression identical to the covering index in photos.sql.
const INDEX_STATS: &str =
    "SELECT count(*),coalesce(sum(length(CAST(result AS BLOB))+length(CAST(error AS BLOB))),0)
     FROM photo_analysis WHERE kind=?";

pub fn annotate(c: &Connection, uid: i64, data: &mut Value) -> Result<()> {
    let opts = settings(c)?;
    data["albums"]=json!(c.prepare("SELECT id,name,cover,rev FROM photo_albums WHERE uid=? ORDER BY position,id")?
        .query_map([uid],|r|Ok(json!({"id":r.get::<_,i64>(0)?,"name":r.get::<_,String>(1)?,"cover":r.get::<_,Option<i64>>(2)?,"rev":r.get::<_,i64>(3)?})))?
        .collect::<rusqlite::Result<Vec<_>>>()?);
    data["people"]=json!(c.prepare("SELECT id,name,cover,rev,hidden FROM photo_people WHERE uid=? AND (? OR manual=1) ORDER BY hidden,name,id")?
        .query_map(params![uid,opts["faces"]==true],|r|Ok(json!({"id":r.get::<_,i64>(0)?,"name":r.get::<_,String>(1)?,"cover":r.get::<_,Option<i64>>(2)?,
            "rev":r.get::<_,i64>(3)?,"hidden":r.get::<_,bool>(4)?})))?.collect::<rusqlite::Result<Vec<_>>>()?);
    let mut lookup=c.prepare("SELECT m.source,d.uploaded,d.edited_taken,d.edited_lat,d.edited_lng,d.edited_place,d.lost_albums
        FROM media_current m LEFT JOIN photo_data d ON d.node=m.node WHERE m.node=? AND m.uid=?")?;
    let mut membership=c.prepare("SELECT album FROM photo_members m JOIN photo_albums a ON m.album=a.id WHERE m.node=? AND a.uid=?")?;
    let mut face_query=c.prepare("SELECT id,person,ignored,manual,box,time FROM photo_faces WHERE source=? AND (? OR manual=1) ORDER BY time,id")?;
    // Large per-frame indexes and transcripts stay on the server. A state
    // snapshot needs only the fields shown in this file's media details.
    let mut analysis = c.prepare("SELECT kind,CASE WHEN kind IN ('geo','meta','scenes') THEN result END,error FROM photo_analysis WHERE source=?")?;
    for n in data["nodes"].as_array_mut().unwrap() {
        let library = num(n, "parent") == LIBRARY;
        n["space"] = json!(if library { "photos" } else { "files" });
        let name = txt(n, "name");
        if n["folder"] == true || !supported(name) {
            continue;
        }
        let video = crate::video::is_video(name);
        let id = num(n, "id");
        let (source, mut p) = lookup.query_row(params![id, uid], |r| {
            let taken = r.get::<_, Option<String>>(2)?;
            let place = r.get::<_, Option<String>>(5)?;
            Ok((
                r.get::<_, i64>(0)?,
                json!({
                    "uploaded":r.get::<_,Option<i64>>(1)?.unwrap_or_else(||num(n,"modified")),
                    "takenManual":taken.is_some(),"locationManual":place.is_some(),
                    "taken":taken.unwrap_or_default(),"place":place.unwrap_or_default(),
                    "lat":r.get::<_,Option<f64>>(3)?,"lng":r.get::<_,Option<f64>>(4)?,
                    "lostAlbums":r.get::<_,Option<i64>>(6)?.unwrap_or_default(),
                    "width":0,"height":0,"camera":"","video":video,"duration":0,
                    "people":[],"faces":[],"scenes":[],"albums":[],
                    "sceneFrames":[],"index":{},"errors":{}
                }),
            ))
        })?;
        p["source"] = json!(source);
        if library {
            p["albums"] = json!(membership
                .query_map(params![id, uid], |r| r.get::<_, i64>(0))?
                .collect::<rusqlite::Result<Vec<_>>>()?);
        }
        let mut people = Vec::new();
        let mut rows = face_query.query(params![source, opts["faces"] == true])?;
        while let Some(row) = rows.next()? {
            let person = row.get::<_, Option<i64>>(1)?;
            let ignored = row.get::<_, bool>(2)?;
            if let Some(id) = person.filter(|id| !ignored && !people.contains(id)) {
                people.push(id);
            }
            let coords =
                serde_json::from_str::<Value>(&row.get::<_, String>(4)?).unwrap_or(json!([]));
            p["faces"].as_array_mut().unwrap().push(json!({"id":row.get::<_,i64>(0)?,"person":person,"ignored":ignored,"manual":row.get::<_,bool>(3)?,"box":coords,"time":row.get::<_,f64>(5)?}));
        }
        p["people"] = json!(people);
        for k in KINDS {
            p["index"][k] = if opts[k] == true && (k != "speech" || video) {
                json!("pending")
            } else {
                json!("off")
            };
        }
        let mut rows = analysis.query([source])?;
        while let Some(row) = rows.next()? {
            let k = row.get::<_, String>(0)?;
            if opts[&k] != true {
                continue;
            }
            let error = row.get::<_, String>(2)?;
            if !error.is_empty() {
                p["index"][&k] = json!("error");
                p["errors"][&k] = json!(error);
                continue;
            }
            p["index"][&k] = json!("ready");
            let Some(raw) = row.get::<_, Option<String>>(1)? else {
                continue;
            };
            let result = serde_json::from_str::<Value>(&raw).unwrap_or(Value::Null);
            match k.as_str() {
                "geo" if p["locationManual"] == false => {
                    p["lat"] = result[0].clone();
                    p["lng"] = result[1].clone();
                }
                "meta" => {
                    for key in ["width", "height", "camera", "duration", "taken"] {
                        if !result[key].is_null() && (key != "taken" || p["takenManual"] != true) {
                            p[key] = result[key].clone();
                        }
                    }
                }
                "scenes" if video => {
                    let mut tags = std::collections::BTreeSet::new();
                    for frame in result.as_array().into_iter().flatten() {
                        tags.extend(
                            frame["value"]
                                .as_array()
                                .into_iter()
                                .flatten()
                                .filter_map(Value::as_str),
                        );
                    }
                    p["scenes"] = json!(tags);
                    p["sceneFrames"] = result;
                }
                "scenes" => p[&k] = result,
                _ => {}
            }
        }
        n[if library { "photo" } else { "media" }] = p;
    }
    data["photoSettings"] = opts;
    if is_admin(c, uid)? {
        let mut stats = json!({});
        let mut usage = c.prepare(INDEX_STATS)?;
        for k in KINDS {
            let (count, mut bytes): (i64, i64) =
                usage.query_row([k], |r| Ok((r.get(0)?, r.get(1)?)))?;
            if k == "faces" {
                bytes += c.query_row(
                    "SELECT coalesce(sum(length(embedding)),0) FROM photo_faces",
                    [],
                    |r| r.get::<_, i64>(0),
                )?;
            }
            stats[k] = json!({"count":count,"bytes":bytes});
        }
        data["photoStats"] = stats;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core::token;
    use crate::{database, library};

    #[test]
    fn admin_stats_count_indexed_bytes_after_replacement_and_removal() -> Result<()> {
        let c = database::memory()?;
        c.execute_batch(
            "INSERT INTO users(id,name,password,admin,quota) VALUES(1,'owner','',1,10);
             INSERT INTO objects VALUES('a','a',1);
             INSERT INTO nodes(id,uid,name,current,modified) VALUES(1,1,'clip.mp4',1,0);
             INSERT INTO versions VALUES(1,1,'a',1,0);
             INSERT INTO photo_analysis VALUES(1,'visual','{}','错误'),(1,'meta','{}','');",
        )?;
        let plan: String = c.query_row(
            &format!("EXPLAIN QUERY PLAN {INDEX_STATS}"),
            ["visual"],
            |r| r.get(3),
        )?;
        assert!(plan.contains("photo_analysis_sizes"), "{plan}");
        let stats = || -> Result<Value> {
            let mut data = json!({"nodes":[]});
            annotate(&c, 1, &mut data)?;
            Ok(data["photoStats"]["visual"].take())
        };
        assert_eq!(stats()?, json!({"count":1,"bytes":8}));
        c.execute(
            "UPDATE photo_analysis SET result=?,error='' WHERE kind='visual'",
            ["a".repeat(240_000)],
        )?;
        assert_eq!(stats()?, json!({"count":1,"bytes":240_000}));
        c.execute("DELETE FROM versions", [])?;
        assert_eq!(stats()?, json!({"count":0,"bytes":0}));
        Ok(())
    }

    #[test]
    fn independent_deadlines_purge_both_streams_and_keep_other_references() -> Result<()> {
        let c = database::memory()?;
        c.execute_batch("
            INSERT INTO users(id,name,password,quota) VALUES(1,'owner','',100);
            INSERT INTO recycle_rules(uid,enabled,days,rev,photos) VALUES(1,1,7,1,0),(1,1,1,1,1);
            INSERT INTO nodes(id,uid,parent,name,modified,current,trash,trashed_at) VALUES
              (1,1,-1,'photo.png',0,1,1,unixepoch()-2*86400),
              (2,1,0,'shared.png',0,3,2,unixepoch()-2*86400),
              (3,1,-1,'recent.png',0,4,3,unixepoch());
            INSERT INTO photo_data(node,uploaded) VALUES(1,0),(3,0);
            INSERT INTO objects VALUES('still','hash',1),('movie','hash2',2);
            INSERT INTO versions VALUES(1,1,'still',1,0),(2,1,'movie',2,0),(3,2,'still',1,0),(4,3,'still',1,0);
            INSERT INTO photo_analysis VALUES(1,'scenes','[]','');
            INSERT INTO live_pairs VALUES(1,2,'movie.mov');
            INSERT INTO recycle_items VALUES(1),(2),(3);")?;
        // No backing files are needed. GC sees an isolated, empty directory.
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join(".work/tmp")
            .join(token());
        library::tick(&c, &root)?;
        library::tick(&c, &root)?;
        let count = |table: &str| -> rusqlite::Result<i64> {
            c.query_row(&format!("SELECT count(*) FROM {table}"), [], |r| r.get(0))
        };
        assert_eq!(count("nodes")?, 2);
        assert_eq!(count("versions")?, 2);
        assert_eq!(count("objects")?, 1);
        assert_eq!(count("live_pairs")?, 0);
        assert_eq!(count("photo_data")?, 1);
        assert_eq!(count("photo_analysis")?, 1);
        assert_eq!(count("media_sources")?, 1);
        assert_eq!(count("recycle_items")?, 2);
        c.execute_batch(
            "UPDATE nodes SET trashed_at=0;
            UPDATE recycle_rules SET last_run=0,enabled=(photos=0);",
        )?;
        library::tick(&c, &root)?;
        assert_eq!(count("nodes")?, 1);
        assert_eq!(count("photo_data")?, 1);
        assert_eq!(count("objects")?, 1);
        assert_eq!(count("actions")?, 2);
        Ok(())
    }
}
