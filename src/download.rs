use crate::*;
use axum::{body::Body, Form};
use tokio::io::{AsyncReadExt, AsyncSeekExt};

#[derive(serde::Deserialize)]
pub struct Download {
    version: Option<i64>,
    upload: Option<i64>,
    preview: Option<u8>,
}
#[derive(serde::Deserialize)]
pub struct Share {
    token: String,
    code: String,
}
#[derive(serde::Deserialize)]
pub struct Backup {
    name: String,
}

fn open(root: &Path, name: String, object: String) -> Result<(fs::File, String)> {
    check_name(&object)?;
    let file = root.join("objects").join(object);
    if file.is_symlink() {
        return err("文件路径异常");
    }
    Ok((fs::File::open(file)?, name))
}
pub async fn private(
    State(app): State<App>,
    Query(q): Query<Download>,
    h: HeaderMap,
) -> Result<Response> {
    let headers = h.clone();
    let (file,name)=blocking(app,move|s|{
        let c=s.db.lock().unwrap();
        let uid=user(&c,&h)?;
        let row=if let Some(id)=q.upload{
            c.query_row("SELECT name,object FROM uploads WHERE uid=? AND id=? AND status='ready'",params![uid,id],|r|Ok((r.get(0)?,r.get(1)?))).optional()?
        }else{
            c.query_row("SELECT n.name,v.object FROM versions v JOIN nodes n ON n.id=v.node WHERE n.uid=? AND n.trash IS NULL AND v.id=?",params![uid,q.version],|r|Ok((r.get(0)?,r.get(1)?))).optional()?
        };
        match row{Some((name,key))=>open(&s.root,name,key),None=>err("文件不可用或版本已删除")}
    }).await?;
    send(file, name, q.preview == Some(1), &headers).await
}
pub async fn archive(
    State(app): State<App>,
    Query(q): Query<Backup>,
    h: HeaderMap,
) -> Result<Response> {
    let headers = h.clone();
    let (file, name) = blocking(app, move |s| {
        let c = s.db.lock().unwrap();
        require_admin(&c, user(&c, &h)?)?;
        check_name(&q.name)?;
        let path = backup::archive_path(&s.root, &q.name)?;
        if !q.name.ends_with(".zip") || path.is_symlink() {
            return err("无效的备份名");
        }
        Ok((fs::File::open(path)?, q.name))
    })
    .await?;
    send(file, name, false, &headers).await
}
pub async fn public(
    State(app): State<App>,
    h: HeaderMap,
    Form(f): Form<Share>,
) -> Result<Response> {
    let (file,name)=blocking(app,move|s|{
        let c=s.db.lock().unwrap();
        let row=c.query_row("SELECT s.name,v.object,s.code FROM shares s JOIN versions v ON v.id=s.version JOIN nodes n ON n.id=v.node JOIN users u ON u.id=n.uid WHERE n.uid=s.uid AND n.trash IS NULL AND s.token=? AND s.expires>? AND s.paused=0 AND u.disabled=0",params![f.token,now()],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?))).optional()?;
        match row{
            Some((name,key,hash)) if hash.is_empty()||verify(&f.code,&hash)=>open(&s.root,name,key),
            _=>err("链接无效、已暂停或访问码不正确")
        }
    }).await?;
    send(file, name, false, &h).await
}

fn mime(name: &str) -> &'static str {
    match name
        .rsplit('.')
        .next()
        .unwrap_or("")
        .to_lowercase()
        .as_str()
    {
        "jpg" | "jpeg" => "image/jpeg",
        "webp" => "image/webp",
        "png" => "image/png",
        "gif" => "image/gif",
        "pdf" => "application/pdf",
        "txt" | "md" | "json" | "log" | "csv" => "text/plain; charset=utf-8",
        "mp4" => "video/mp4",
        "webm" => "video/webm",
        "mp3" => "audio/mpeg",
        "wav" => "audio/wav",
        "ogg" => "audio/ogg",
        _ => "application/octet-stream",
    }
}
fn range(spec: &str, len: u64) -> Option<(u64, u64)> {
    let (a, b) = spec.strip_prefix("bytes=")?.split_once('-')?;
    if len == 0 {
        return None;
    }
    let lo = if a.is_empty() {
        len.saturating_sub(b.parse().ok()?)
    } else {
        a.parse().ok()?
    };
    let hi = if b.is_empty() || a.is_empty() {
        len - 1
    } else {
        b.parse::<u64>().ok()?.min(len - 1)
    };
    (lo <= hi).then_some((lo, hi))
}
async fn send(file: fs::File, name: String, preview: bool, h: &HeaderMap) -> Result<Response> {
    let size = file.metadata()?.len();
    let mut file = tokio::fs::File::from_std(file);
    let mut resp = Response::builder().header("Accept-Ranges", "bytes");
    let mut length = size;
    if let Some(spec) = h.get(header::RANGE).and_then(|v| v.to_str().ok()) {
        let Some((start, end)) = range(spec, size) else {
            return Ok(resp
                .status(416)
                .header("Content-Range", format!("bytes */{size}"))
                .body(Body::empty())
                .unwrap());
        };
        file.seek(std::io::SeekFrom::Start(start)).await?;
        length = end - start + 1;
        resp = resp
            .status(206)
            .header("Content-Range", format!("bytes {start}-{end}/{size}"));
    }
    let kind = mime(&name);
    let how = if preview && kind != "application/octet-stream" {
        "inline"
    } else {
        "attachment"
    };
    let encoded = name
        .bytes()
        .map(|b| format!("%{b:02X}"))
        .collect::<String>();
    let stream = tokio_util::io::ReaderStream::new(file.take(length));
    Ok(resp
        .header(header::CONTENT_TYPE, kind)
        .header(header::CONTENT_LENGTH, length)
        .header(
            "Content-Disposition",
            format!("{how}; filename*=UTF-8''{encoded}"),
        )
        .body(Body::from_stream(stream))
        .unwrap())
}
