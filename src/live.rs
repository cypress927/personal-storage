//! The companion is a second immutable stream of the same node. It is
//! deliberately absent from the history picker and version cleanup.
use crate::accounts::user;
use crate::core::{err, now, num, Error, Result};
use crate::{blocking, photos, upload, App};
use axum::extract::{Query, State};
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::fs;
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;

struct PartInfo {
    id: i64,
    album: i64,
    name: String,
    object: String,
    size: i64,
}

fn task(c: &Connection, uid: i64, v: &Value) -> Result<PartInfo> {
    c.query_row("SELECT id,name,object,size,coalesce(a.album,0) FROM uploads u LEFT JOIN upload_albums a ON a.upload=u.id
        WHERE uid=? AND id=? AND rev=? AND status='ready' AND parent=-1 AND coalesce(target,0)=0",
        params![uid,num(v,"id"),num(v,"rev")], |r|Ok(PartInfo{id:r.get(0)?,name:r.get(1)?,object:r.get(2)?,size:r.get(3)?,album:r.get(4)?}))
        .optional()?.ok_or_else(||Error(StatusCode::CONFLICT,"请选择两份已校验且尚未保存的媒体空间任务".into()))
}

// Walk bounded ISO BMFF headers only. Large mdat payloads aren't read while
// publishing. The video track must actually declare a video handler.
pub(crate) fn movie(path: &Path) -> Result<bool> {
    if !fs::symlink_metadata(path)?.is_file() {
        return Ok(false);
    }
    let mut f = fs::File::open(path)?;
    let mut ranges = vec![(0, f.metadata()?.len(), 0)];
    let (mut tracks, mut media) = (false, false);
    let mut budget = 8192;
    while let Some((mut at, end, level)) = ranges.pop() {
        while end - at >= 8 {
            if budget == 0 {
                return Ok(false);
            }
            budget -= 1;
            let mut header = [0u8; 8];
            f.seek(SeekFrom::Start(at))?;
            f.read_exact(&mut header)?;
            let mut size = u32::from_be_bytes(header[..4].try_into().unwrap()) as u64;
            let mut body = at + 8;
            if size == 0 {
                size = end - at
            } else if size == 1 {
                if end - body < 8 {
                    return Ok(false);
                }
                let mut extended = [0; 8];
                f.read_exact(&mut extended)?;
                size = u64::from_be_bytes(extended);
                body += 8;
            }
            if size < body - at || size > end - at {
                return Ok(false);
            }
            at += size;
            match (level, &header[4..]) {
                (0, b"moov") | (1, b"trak") | (2, b"mdia") => ranges.push((body, at, level + 1)),
                (0, b"mdat") if at > body => media = true,
                (3, b"hdlr") if at - body >= 12 => {
                    let mut handler = [0; 12];
                    f.read_exact(&mut handler)?;
                    tracks |= &handler[8..] == b"vide";
                }
                _ => {}
            }
        }
    }
    Ok(tracks && media)
}

pub fn pair(c: &Connection, root: &Path, uid: i64, v: &Value) -> Result<Value> {
    let image = task(c, uid, &v["image"])?;
    let video = task(c, uid, &v["video"])?;
    if image.album != video.album && v.get("album").is_none() {
        return err("两份原件的相册不同，请指定配对后的目标相册");
    }
    let album = photos::album_target(c, uid, v, photos::LIBRARY, image.album)?;
    if v["confirm"] != true
        || image.id == video.id
        || crate::video::is_video(&image.name)
        || !matches!(
            video
                .name
                .rsplit('.')
                .next()
                .unwrap_or("")
                .to_ascii_lowercase()
                .as_str(),
            "mov" | "mp4"
        )
        || !movie(&upload::object_path(root, &video.object)?)?
    {
        return err("请确认配对并提供具有视频轨道的 MOV 或 MP4 原片。已上传的内容保留在任务中");
    }
    let stamp = now();
    c.execute(
        "INSERT INTO nodes(uid,parent,name,modified) VALUES(?,-1,?,?)",
        params![uid, image.name, stamp],
    )?;
    let id = c.last_insert_rowid();
    for part in [&image, &video] {
        c.execute(
            "INSERT INTO versions(node,object,size,created) VALUES(?,?,?,?)",
            params![id, part.object, part.size, stamp],
        )?;
        let version = c.last_insert_rowid();
        if part.id == image.id {
            c.execute(
                "UPDATE nodes SET current=? WHERE id=?",
                params![version, id],
            )?;
            photos::attach(c, root, uid, id)?;
        } else {
            c.execute(
                "INSERT INTO live_pairs(photo,version,name) VALUES(?,?,?)",
                params![id, version, video.name],
            )?;
        }
        c.execute("UPDATE uploads SET status='saved',object=NULL,node=?,updated=?,rev=rev+1,error='' WHERE uid=? AND id=?",params![id,stamp,uid,part.id])?;
    }
    c.execute("DELETE FROM upload_albums WHERE upload=?", [video.id])?;
    let issue = upload::finish_album(c, uid, image.id, id, album)?;
    Ok(json!({"node":id,"count":1,"album":album,"error":issue}))
}

pub fn annotate(c: &Connection, uid: i64, data: &mut Value) -> Result<()> {
    let mut query=c.prepare("SELECT p.photo,p.version,p.name,v.size,o.hash FROM live_pairs p JOIN nodes n ON n.id=p.photo JOIN versions v ON p.version=v.id AND v.node=n.id JOIN objects o ON o.id=v.object WHERE n.uid=?")?;
    let mut info=query.query_map([uid], |r|Ok((r.get::<_,i64>(0)?,json!({"version":r.get::<_,i64>(1)?,"name":r.get::<_,String>(2)?,"size":r.get::<_,i64>(3)?,"hash":r.get::<_,String>(4)?}))))?
        .collect::<rusqlite::Result<std::collections::HashMap<_,_>>>()?;
    let companions: std::collections::HashSet<_> =
        info.values().map(|v| num(v, "version")).collect();
    data["versions"]
        .as_array_mut()
        .unwrap()
        .retain(|v| !companions.contains(&num(v, "id")));
    for node in data["nodes"].as_array_mut().unwrap() {
        if let Some(extra) = info.remove(&num(node, "id")) {
            node["size"] = json!(num(node, "size") + num(&extra, "size"));
            node["history"] = json!(0);
            node["live"] = extra;
        }
    }
    Ok(())
}

pub fn validate(c: &Connection) -> Result<()> {
    if c.prepare("SELECT 1 FROM live_pairs p JOIN nodes n ON p.photo=n.id JOIN versions v ON p.version=v.id
        WHERE n.parent<>-1 OR n.current=p.version OR v.node<>n.id
        UNION ALL SELECT 1 FROM nodes n WHERE n.parent=-1 AND n.folder<>0
        UNION ALL SELECT 1 FROM nodes n JOIN versions v ON n.id=v.node LEFT JOIN live_pairs p ON v.id=p.version
          WHERE n.parent=-1 AND v.id<>n.current AND p.version IS NULL
        UNION ALL SELECT 1 FROM photo_albums a JOIN nodes n ON a.cover=n.id WHERE a.uid<>n.uid
        UNION ALL SELECT 1 FROM photo_people p JOIN nodes n ON p.cover=n.id WHERE p.uid<>n.uid
        UNION ALL SELECT 1 FROM nodes n LEFT JOIN photo_data d ON n.id=d.node WHERE (n.parent=-1)<>(d.node IS NOT NULL)
        UNION ALL SELECT 1 FROM photo_members m JOIN nodes n ON n.id=m.node JOIN photo_albums a ON a.id=m.album WHERE a.uid<>n.uid
        UNION ALL SELECT 1 FROM photo_faces f JOIN media_sources s ON s.id=f.source JOIN photo_people p ON p.id=f.person WHERE p.uid<>s.uid
        UNION ALL SELECT 1 FROM versions v JOIN nodes n ON n.id=v.node LEFT JOIN media_sources s ON s.uid=n.uid AND s.object=v.object WHERE s.id IS NULL
        UNION ALL SELECT 1 FROM media_sources s WHERE NOT EXISTS (SELECT 1 FROM versions v JOIN nodes n ON n.id=v.node WHERE v.object=s.object AND n.uid=s.uid)")?.exists([])?{
        return err("媒体、相册、人物或实况视频的引用不一致");
    }
    Ok(())
}

#[derive(serde::Deserialize)]
pub struct Thumb {
    version: i64,
}
static THUMBS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);
pub async fn thumb(
    State(app): State<App>,
    h: HeaderMap,
    Query(q): Query<Thumb>,
) -> Result<Response> {
    let _permit = THUMBS.acquire().await.unwrap();
    blocking(app,move|app|{
        let (path,video)={
            let c=app.db.lock().unwrap();
            let uid=user(&c,&h)?;
            let key=c.query_row("SELECT v.object,n.name FROM nodes n JOIN versions v ON v.id=n.current AND v.node=n.id JOIN photo_settings s ON s.id=1 WHERE n.uid=? AND n.trash IS NULL AND n.current=? AND s.thumbs=1",
                params![uid,q.version],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?))).optional()?;
            let Some((key,name))=key else{return err("缩略图已关闭或媒体不可用")};
            if !photos::supported(&name){return err("该文件不支持缩略图")}
            let path=upload::object_path(&app.root,&key)?;
            if !fs::symlink_metadata(&path)?.is_file(){return err("原件不可用")}
            (path,crate::video::is_video(&name))
        };
        if video {
            let bytes=crate::video::poster(&app.root,&path)?;
            return Ok(([(header::CONTENT_TYPE,"image/jpeg")],bytes).into_response())
        }
        let input=fs::File::open(path)?;
        let bad=|_:image::ImageError| Error(StatusCode::UNPROCESSABLE_ENTITY,"此照片无法生成缩略图，请查看原图".into());
        use image::ImageDecoder;
        let mut reader=image::ImageReader::new(std::io::BufReader::new(input)).with_guessed_format()?;
        let mut limits=image::Limits::default();
        limits.max_image_width=Some(16000);
        limits.max_image_height=Some(16000);
        limits.max_alloc=Some(160*1024*1024);
        reader.limits(limits);
        let mut decoder=reader.into_decoder().map_err(bad)?;
        if decoder.total_bytes()>160*1024*1024{return err("图片过大，请查看原图")}
        let orientation=decoder.orientation().ok();
        let mut image=image::DynamicImage::from_decoder(decoder).map_err(bad)?.thumbnail(540,540);
        if let Some(orientation)=orientation{image.apply_orientation(orientation)}
        let mut bytes=Vec::new();
        image::codecs::jpeg::JpegEncoder::new_with_quality(&mut bytes,84).encode_image(&image.to_rgb8()).map_err(bad)?;
        Ok(([(header::CONTENT_TYPE,"image/jpeg")],bytes).into_response())
    }).await
}
