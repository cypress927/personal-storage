//! A photo has a regular node and immutable content, but no file-system parent.
//! All writes run in the enclosing idempotent command transaction.
use crate::*;
use exif::{In, Tag};
use std::{
    collections::HashSet,
    io::{Cursor, Read},
};

pub const LIBRARY: i64 = -1;
const KINDS: [&str; 4] = ["faces", "scenes", "semantic", "geo"];

fn format_name(name: &str) -> String {
    let ext = name
        .rsplit_once('.')
        .map_or("", |(_, ext)| ext)
        .to_ascii_lowercase();
    match ext.as_str() {
        "jpeg" => "jpg".into(),
        "heif" => "heic".into(),
        _ => ext,
    }
}
pub fn check_rename(old: &str, new: &str) -> Result<()> {
    check_name(new)?;
    if format_name(old) != format_name(new) {
        return err("照片改名时需保留原有图片格式");
    }
    Ok(())
}

fn text(exif: &exif::Exif, tag: Tag) -> String {
    if let Some(exif::Value::Ascii(v)) = exif.get_field(tag, In::PRIMARY).map(|f| &f.value) {
        if let Some(raw) = v.first() {
            return String::from_utf8_lossy(raw)
                .trim()
                .chars()
                .filter(|c| !c.is_control())
                .take(120)
                .collect();
        }
    }
    String::new()
}

fn coordinates(exif: &exif::Exif) -> Option<(f64, f64)> {
    let angle = |tag, dir, pos: &str, neg: &str| {
        let exif::Value::Rational(v) = &exif.get_field(tag, In::PRIMARY)?.value else {
            return None;
        };
        let [degrees, minutes, seconds] = v.as_slice() else {
            return None;
        };
        let value = degrees.to_f64() + minutes.to_f64() / 60. + seconds.to_f64() / 3600.;
        let orientation = text(exif, dir);
        if orientation == pos {
            Some(value)
        } else if orientation == neg {
            Some(-value)
        } else {
            None
        }
    };
    let lat = angle(Tag::GPSLatitude, Tag::GPSLatitudeRef, "N", "S")?;
    let lng = angle(Tag::GPSLongitude, Tag::GPSLongitudeRef, "E", "W")?;
    (lat.abs() <= 90. && lng.abs() <= 180.).then_some((lat, lng))
}

fn valid_date(date: &str) -> bool {
    if !date.is_ascii()
        || date.len() != 16
        || &date[4..5] != "-"
        || &date[7..8] != "-"
        || &date[10..11] != "T"
        || &date[13..14] != ":"
    {
        return false;
    }
    let val = |s: &str| {
        if s.bytes().all(|b| b.is_ascii_digit()) {
            s.parse::<u32>().unwrap_or(10000)
        } else {
            10000
        }
    };
    let year = val(&date[0..4]);
    let max = match val(&date[5..7]) {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if year.is_multiple_of(400) || year.is_multiple_of(4) && !year.is_multiple_of(100) => 29,
        2 => 28,
        _ => 0,
    };
    (1..10000).contains(&year)
        && (1..=max).contains(&val(&date[8..10]))
        && val(&date[11..13]) < 24
        && val(&date[14..16]) < 60
}

fn exif_date(exif: &exif::Exif) -> String {
    for tag in [Tag::DateTimeOriginal, Tag::DateTimeDigitized, Tag::DateTime] {
        let raw = text(exif, tag);
        if raw.is_ascii() && raw.len() >= 16 {
            let date = format!("{}T{}", raw[..10].replace(':', "-"), &raw[11..16]);
            if valid_date(&date) {
                return date;
            }
        }
    }
    String::new()
}

struct Metadata {
    taken: String,
    camera: String,
    width: u32,
    height: u32,
    gps: Option<(f64, f64)>,
}

// Only accept image properties in their declared HEIF containers. A sequence
// resembling an ispe header inside an arbitrary payload must not count.
fn boxes(mut bytes: &[u8]) -> impl Iterator<Item = (&[u8], &[u8])> {
    std::iter::from_fn(move || {
        let kind = bytes.get(4..8)?;
        let (start, end) = match u32::from_be_bytes(bytes[..4].try_into().ok()?) {
            0 => (8, bytes.len()),
            1 => (
                16,
                usize::try_from(u64::from_be_bytes(bytes.get(8..16)?.try_into().ok()?)).ok()?,
            ),
            n => (8, n as usize),
        };
        let body = bytes.get(start..end)?;
        bytes = &bytes[end..];
        Some((kind, body))
    })
}

fn heif_size(data: &[u8]) -> Option<(u32, u32)> {
    let mut root = boxes(data);
    let (kind, ftyp) = root.next()?;
    let (brands, rest) = ftyp.as_chunks::<4>();
    if kind != b"ftyp"
        || !rest.is_empty()
        || brands.len() < 2
        || !brands.iter().enumerate().any(|(i, b)| {
            i != 1 && matches!(b, b"mif1" | b"heic" | b"heix" | b"heis" | b"heim" | b"msf1")
        })
    {
        return None;
    }
    let meta = root.find(|(k, _)| *k == b"meta")?.1.get(4..)?;
    let properties = boxes(meta).find(|(k, _)| *k == b"iprp")?.1;
    let container = boxes(properties).find(|(k, _)| *k == b"ipco")?.1;
    boxes(container)
        .filter(|(k, _)| *k == b"ispe")
        .filter_map(|(_, body)| {
            let [width, height, ..] = body.get(4..)?.as_chunks::<4>().0 else {
                return None;
            };
            Some((u32::from_be_bytes(*width), u32::from_be_bytes(*height)))
        })
        .max_by_key(|(w, h)| u64::from(*w) * u64::from(*h))
}

// Parse at most the first 2 MiB of the immutable image. No pixel decode or
// model inference runs in the writer transaction.
fn inspect(c: &Connection, root: &Path, uid: i64, node: i64) -> Result<Metadata> {
    let (key, name): (String, String) = c.query_row(
        "SELECT v.object,n.name FROM nodes n JOIN versions v ON n.current=v.id AND n.id=v.node
        WHERE n.uid=? AND n.id=? AND n.parent=-1 AND n.folder=0 AND n.trash IS NULL",
        params![uid, node],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?;
    inspect_file(root, &key, &name)
}
pub(crate) fn gps(root: &Path, key: &str, name: &str) -> Result<Value> {
    Ok(json!(inspect_file(root, key, name)?.gps))
}
fn inspect_file(root: &Path, key: &str, name: &str) -> Result<Metadata> {
    let path = upload::object_path(root, key)?;
    if !fs::symlink_metadata(&path)?.is_file() {
        return err("照片内容路径异常");
    }
    let mut data = Vec::new();
    fs::File::open(path)?
        .take(2 * 1024 * 1024)
        .read_to_end(&mut data)?;
    let ext = format_name(name);
    let dimensions = if ext == "heic" {
        heif_size(&data)
    } else {
        use image::ImageFormat::*;
        let reader = image::ImageReader::new(Cursor::new(&data)).with_guessed_format()?;
        let kind = match reader.format() {
            Some(Png) => "png",
            Some(Jpeg) => "jpg",
            Some(Gif) => "gif",
            Some(Bmp) => "bmp",
            Some(WebP) => "webp",
            _ => "?",
        };
        if ext == kind {
            reader.into_dimensions().ok()
        } else {
            None
        }
    };
    let Some((width, height)) = dimensions.filter(|&(w, h)| w > 0 && h > 0) else {
        return err("图片头不可读或与文件名不符。支持 JPEG、PNG、GIF、WebP、BMP、HEIC/HEIF，可改名重试或保存到文件空间");
    };
    let exif = exif::Reader::new()
        .read_from_container(&mut Cursor::new(&data))
        .ok();
    let camera = exif
        .as_ref()
        .map(|x| {
            let make = text(x, Tag::Make);
            let model = text(x, Tag::Model);
            if model.to_lowercase().starts_with(&make.to_lowercase()) {
                model
            } else {
                format!("{make} {model}").trim().to_owned()
            }
        })
        .unwrap_or_default();
    Ok(Metadata {
        width,
        height,
        taken: exif.as_ref().map(exif_date).unwrap_or_default(),
        camera,
        gps: exif.as_ref().and_then(coordinates),
    })
}

pub fn attach(c: &Connection, root: &Path, uid: i64, node: i64) -> Result<()> {
    let m = inspect(c, root, uid, node)?;
    c.execute(
        "INSERT INTO photo_data(node,uploaded,taken,camera,width,height) VALUES(?,?,?,?,?,?)",
        params![node, now(), m.taken, m.camera, m.width, m.height],
    )?;
    if settings(c)?["geo"] == true && !background::paused(c, uid, "geo")? {
        c.execute(
            "INSERT INTO photo_analysis(node,kind,result,error) VALUES(?,'geo',?,'')",
            params![node, json!(m.gps).to_string()],
        )?;
    }
    Ok(())
}

pub(crate) fn settings(c: &Connection) -> Result<Value> {
    Ok(c.query_row("SELECT epoch,faces,scenes,semantic,geo,thumbs FROM photo_settings WHERE id=1",[],|r|Ok(json!({
        "epoch":r.get::<_,i64>(0)?,"faces":r.get::<_,bool>(1)?,"scenes":r.get::<_,bool>(2)?,
        "semantic":r.get::<_,bool>(3)?,"geo":r.get::<_,bool>(4)?,"thumbs":r.get::<_,bool>(5)?
    })))?)
}
fn member(c: &Connection, uid: i64, node: i64, rev: Option<i64>) -> Result<()> {
    if !c.query_row("SELECT EXISTS(SELECT 1 FROM photo_data d JOIN nodes n ON d.node=n.id
        WHERE n.uid=?1 AND n.id=?2 AND n.parent=-1 AND n.trash IS NULL AND (?3 IS NULL OR n.rev=?3))",
        params![uid,node,rev], |r|r.get::<_,bool>(0))?{
        return err("照片已变化或不可用，请刷新后重试")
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
                .is_none_or(|s| !s.is_empty() && !valid_date(s))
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

fn album(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let mut id = num(v, "id");
    if id == 0 {
        let name = checked_name(v)?;
        c.execute("INSERT INTO photo_albums(uid,name,position) SELECT ?1,?2,coalesce(max(position),-1)+1 FROM photo_albums WHERE uid=?1",params![uid,name])?;
        id = c.last_insert_rowid()
    } else {
        if c.execute(
            "UPDATE photo_albums SET rev=rev+1 WHERE id=? AND uid=? AND rev=?",
            params![id, uid, num(v, "rev")],
        )? != 1
        {
            return err("相册已变化，请刷新后重试");
        }
        if v["delete"] == true {
            c.execute("UPDATE photo_data SET lost_albums=lost_albums+1 WHERE node IN
                    (SELECT m.node FROM photo_members m JOIN nodes n ON n.id=m.node WHERE m.album=? AND n.trash IS NOT NULL)",[id])?;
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
    for verb in ["add", "remove"] {
        if let Some(raw) = v.get(verb) {
            let Some(ids) = raw.as_array().filter(|a| a.len() <= 5000) else {
                return err("每次可处理至多 5000 张照片");
            };
            for node in ids {
                let n = node.as_i64().unwrap_or_default();
                member(c, uid, n, None)?;
                let changed = if verb == "add" {
                    c.execute(
                        "INSERT OR IGNORE INTO photo_members(album,node) VALUES(?,?)",
                        params![id, n],
                    )?
                } else {
                    c.execute(
                        "UPDATE photo_albums SET cover=NULL WHERE id=? AND cover=?",
                        params![id, n],
                    )?;
                    c.execute(
                        "DELETE FROM photo_members WHERE album=? AND node=?",
                        params![id, n],
                    )?
                };
                if changed != 0 {
                    files::touch_parents(c, uid, n)?;
                }
            }
        }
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
                return err("封面必须是本相册内的照片");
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
    Ok(json!({"id":id}))
}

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

pub(crate) fn clean_empty(c: &Connection, uid: i64) -> Result<()> {
    c.execute(
        "DELETE FROM photo_people WHERE uid=? AND manual=0 AND
      NOT EXISTS(SELECT 1 FROM photo_faces WHERE person=photo_people.id)",
        [uid],
    )?;
    Ok(())
}

pub fn detach(c: &Connection, uid: i64, id: i64) -> Result<()> {
    c.execute("UPDATE photo_albums SET rev=rev+1 WHERE id IN(SELECT album FROM photo_members WHERE node=?)",[id])?;
    c.execute("UPDATE photo_people SET rev=rev+1 WHERE id IN(SELECT person FROM photo_faces WHERE node=?)",[id])?;
    c.execute("DELETE FROM photo_data WHERE node=?", [id])?;
    clean_empty(c, uid)
}

fn person(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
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

fn face(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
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

fn admin(c: &Connection, uid: i64, a: &str, v: &Value) -> Result<Value> {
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

fn vector(value: &Value, len: usize) -> Result<Vec<f32>> {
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
fn assign(c: &Connection, uid: i64, id: i64, values: &Value) -> Result<()> {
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
    let mut used = HashSet::new();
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

pub(crate) fn publish(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let id = num(v, "id");
    let k = txt(v, "kind");
    let opts = settings(c)?;
    if !KINDS.contains(&k) || opts[k] != true || num(v, "epoch") != num(&opts, "epoch") {
        return err("照片索引开关或任务代次已变化，请刷新");
    }
    if !c.query_row("SELECT EXISTS(SELECT 1 FROM nodes WHERE uid=? AND id=? AND current=? AND parent=-1 AND trash IS NULL)",
         params![uid,id,num(v,"version")],|r|r.get::<_,bool>(0))?{
        return err("照片已变化，请刷新")
    }
    if c.query_row(
        "SELECT EXISTS(SELECT 1 FROM photo_analysis WHERE node=? AND kind=? AND error='')",
        params![id, k],
        |r| r.get::<_, bool>(0),
    )? {
        return Ok(json!({"unchanged":true}));
    }
    let value = match k {
        "geo" => v["value"].clone(),
        "semantic" => json!(vector(&v["value"], 512)?),
        "faces" => {
            assign(c, uid, id, &v["value"])?;
            Value::Null
        }
        "scenes" => {
            let Some(tags) = v["value"].as_array().filter(|a| a.len() <= 64) else {
                return err("场景数量过多");
            };
            if tags.iter().any(|x| {
                x.as_str().is_none_or(|s| {
                    s.len() > 256 || s.trim().is_empty() || s.chars().any(char::is_control)
                })
            }) {
                return err("场景标签不符合要求");
            }
            v["value"].clone()
        }
        _ => return err("请指定照片索引类别"),
    };
    c.execute(
        "INSERT INTO photo_analysis(node,kind,result,error) VALUES(?,?,?,?) ON CONFLICT(node,kind)
         DO UPDATE SET result=excluded.result,error=excluded.error",
        params![id, k, value.to_string(), ""],
    )?;
    Ok(json!({"ok":true}))
}

pub fn command(c: &Connection, root: &Path, uid: i64, a: &str, v: &Value) -> Result<Value> {
    match a {
        "photoTransfer" => files::photo_transfer(c, root, uid, v),
        "photoAlbum" => album(c, uid, v),
        "photoMeta" => edit(c, uid, v),
        "photoFace" => face(c, uid, v),
        "photoPerson" => person(c, uid, v),
        "photoSettings" | "photoRebuild" | "photoClear" => admin(c, uid, a, v),
        _ => err("不支持的照片操作"),
    }
}

pub fn annotate(c: &Connection, uid: i64, data: &mut Value) -> Result<()> {
    let opts = settings(c)?;
    data["albums"]=json!(c.prepare("SELECT id,name,cover,rev FROM photo_albums WHERE uid=? ORDER BY position,id")?
        .query_map([uid],|r|Ok(json!({"id":r.get::<_,i64>(0)?,"name":r.get::<_,String>(1)?,"cover":r.get::<_,Option<i64>>(2)?,"rev":r.get::<_,i64>(3)?})))?
        .collect::<rusqlite::Result<Vec<_>>>()?);
    data["people"]=json!(c.prepare("SELECT id,name,cover,rev,hidden FROM photo_people WHERE uid=? AND (? OR manual=1) ORDER BY hidden,name,id")?
        .query_map(params![uid,opts["faces"]==true],|r|Ok(json!({"id":r.get::<_,i64>(0)?,"name":r.get::<_,String>(1)?,"cover":r.get::<_,Option<i64>>(2)?,
            "rev":r.get::<_,i64>(3)?,"hidden":r.get::<_,bool>(4)?})))?.collect::<rusqlite::Result<Vec<_>>>()?);
    let mut lookup=c.prepare("SELECT uploaded,coalesce(edited_taken,taken),camera,width,height,edited_taken IS NOT NULL,edited_place IS NOT NULL,
                edited_lat,edited_lng,coalesce(edited_place,''),lost_albums FROM photo_data WHERE node=?")?;
    let mut membership=c.prepare("SELECT album FROM photo_members m JOIN photo_albums a ON m.album=a.id WHERE m.node=? AND a.uid=?")?;
    let mut face_query=c.prepare("SELECT id,person,ignored,manual,box FROM photo_faces WHERE node=? AND (? OR manual=1) ORDER BY id")?;
    let mut analysis = c.prepare("SELECT kind,result,error FROM photo_analysis WHERE node=?")?;
    for n in data["nodes"].as_array_mut().unwrap() {
        if num(n, "parent") != LIBRARY {
            n["space"] = json!("files");
            continue;
        }
        n["space"] = json!("photos");
        let id = num(n, "id");
        let mut p=lookup.query_row([id],|r|Ok(json!({
            "uploaded":r.get::<_,i64>(0)?,"taken":r.get::<_,String>(1)?,"camera":r.get::<_,String>(2)?,
            "width":r.get::<_,u32>(3)?,"height":r.get::<_,u32>(4)?,
            "takenManual":r.get::<_,bool>(5)?,"locationManual":r.get::<_,bool>(6)?,
            "lat":r.get::<_,Option<f64>>(7)?,"lng":r.get::<_,Option<f64>>(8)?,
            "place":r.get::<_,String>(9)?,"lostAlbums":r.get::<_,i64>(10)?,
            "people":[],"faces":[],"scenes":[],"semantic":null,"index":{},"errors":{}
        })))?;
        p["albums"] = json!(membership
            .query_map(params![id, uid], |r| r.get::<_, i64>(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?);
        let mut people = Vec::new();
        let mut rows = face_query.query(params![id, opts["faces"] == true])?;
        while let Some(row) = rows.next()? {
            let person = row.get::<_, Option<i64>>(1)?;
            let ignored = row.get::<_, bool>(2)?;
            if let Some(id) = person.filter(|id| !ignored && !people.contains(id)) {
                people.push(id);
            }
            let coords =
                serde_json::from_str::<Value>(&row.get::<_, String>(4)?).unwrap_or(json!([]));
            p["faces"].as_array_mut().unwrap().push(json!({"id":row.get::<_,i64>(0)?,"person":person,"ignored":ignored,"manual":row.get::<_,bool>(3)?,"box":coords}));
        }
        p["people"] = json!(people);
        for k in KINDS {
            p["index"][k] = if opts[k] == true {
                json!("pending")
            } else {
                json!("off")
            };
        }
        let mut rows = analysis.query([id])?;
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
            let result =
                serde_json::from_str::<Value>(&row.get::<_, String>(1)?).unwrap_or(Value::Null);
            match k.as_str() {
                "geo" if p["locationManual"] == false => {
                    p["lat"] = result[0].clone();
                    p["lng"] = result[1].clone();
                }
                "semantic" | "scenes" => p[&k] = result,
                _ => {}
            }
        }
        n["photo"] = p;
    }
    data["photoSettings"] = opts;
    if is_admin(c, uid)? {
        let mut stats = json!({});
        for k in KINDS {
            let (count,mut bytes):(i64,i64)=c.query_row("SELECT count(*),coalesce(sum(length(CAST(result AS BLOB))+length(CAST(error AS BLOB))),0)
                FROM photo_analysis WHERE kind=?",[k],|r|Ok((r.get(0)?,r.get(1)?)))?;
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

    #[test]
    fn heif_dimensions_require_a_complete_image_property() {
        let image = b"\0\0\0\x14ftypheic\0\0\0\0mif1\
                      \0\0\0\x30meta\0\0\0\0\0\0\0\x24iprp\0\0\0\x1cipco\
                      \0\0\0\x14ispe\0\0\0\0\0\0\x04\0\0\0\x03\0";
        assert_eq!(heif_size(image), Some((1024, 768)));
        for n in 0..image.len() {
            assert_eq!(heif_size(&image[..n]), None);
        }
        let mut fake = *image;
        fake[36..40].copy_from_slice(b"free");
        assert_eq!(heif_size(&fake), None);
    }

    #[test]
    fn independent_deadlines_purge_both_streams_and_keep_other_references() -> Result<()> {
        let c = Connection::open_in_memory()?;
        c.execute_batch(crate::SCHEMA)?;
        upload::init(&c)?;
        c.execute_batch("
            INSERT INTO users(id,name,password,quota) VALUES(1,'owner','',100);
            INSERT INTO recycle_rules(uid,enabled,days,rev,photos) VALUES(1,1,7,1,0),(1,1,1,1,1);
            INSERT INTO nodes(id,uid,parent,name,modified,current,trash,trashed_at) VALUES
              (1,1,-1,'photo.png',0,1,1,unixepoch()-2*86400),
              (2,1,0,'shared.png',0,3,2,unixepoch()-2*86400),
              (3,1,-1,'recent.png',0,4,3,unixepoch());
            INSERT INTO photo_data(node,uploaded,taken,camera,width,height)
              VALUES(1,0,'','',1,1),(3,0,'','',1,1);
            INSERT INTO photo_analysis VALUES(1,'scenes','[]','');
            INSERT INTO objects VALUES('still','hash',1),('movie','hash2',2);
            INSERT INTO versions VALUES(1,1,'still',1,0),(2,1,'movie',2,0),(3,2,'still',1,0),(4,3,'still',1,0);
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
        assert_eq!(count("photo_analysis")?, 0);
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
