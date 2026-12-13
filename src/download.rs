use crate::*;
use axum::{body::Body, Form};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncSeekExt, AsyncWriteExt};

#[derive(serde::Deserialize)]
pub struct Download {
    version: Option<i64>,
    upload: Option<i64>,
    preview: Option<u8>,
}
#[derive(serde::Deserialize)]
pub struct Share {
    token: String,
    #[serde(default)]
    code: String,
    version: Option<i64>,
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
            c.query_row("SELECT coalesce(p.name,n.name),v.object FROM versions v JOIN nodes n ON n.id=v.node LEFT JOIN live_pairs p ON p.version=v.id WHERE n.uid=? AND n.trash IS NULL AND v.id=?",params![uid,q.version],|r|Ok((r.get(0)?,r.get(1)?))).optional()?
        };
        match row{Some((name,key))=>open(&s.root,name,key),None=>err("文件不可用或版本已删除")}
    }).await?;
    send(file, name, q.preview == Some(1), &headers, None).await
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
    send(file, name, false, &headers, None).await
}

const UNAVAILABLE: &str = "链接无效、已过期、已暂停或访问码不正确";
fn authorize(c: &Connection, h: &HeaderMap, f: &Share) -> Result<(i64, i64, i64)> {
    crate::access::share_allowed(c, h, &f.token)?;
    let row = c
        .query_row(
            "SELECT s.id,s.version,s.expires,s.code
      FROM shares s JOIN users u ON u.id=s.uid WHERE s.token=?1 AND s.expires>?2
      AND s.paused=0 AND u.disabled=0
      AND NOT EXISTS(SELECT 1 FROM share_versions x LEFT JOIN versions v ON v.id=x.version
          LEFT JOIN nodes n ON n.id=v.node WHERE x.share=s.id AND
          (n.uid IS NULL OR n.uid<>s.uid OR n.trash IS NOT NULL))",
            params![f.token, now()],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get::<_, String>(3)?)),
        )
        .optional()?;
    match row {
        Some((id, v, expires, hash)) if hash.is_empty() || verify(&f.code, &hash) => {
            Ok((id, v, expires))
        }
        _ => err(UNAVAILABLE),
    }
}

// Expose only the chosen names and versions. Private paths, notes and
// descriptions do not cross the sharing boundary.
pub async fn manifest(
    State(app): State<App>,
    h: HeaderMap,
    Json(f): Json<Share>,
) -> Result<Json<Value>> {
    writable(&h)?;
    blocking(app, move |s| {
        let c = s.db.lock().unwrap();
        let (id, first, expires) = authorize(&c, &h, &f)?;
        let mut stmt = c.prepare(
            "SELECT x.name,v.id,v.size,v.created FROM share_versions x
          JOIN versions v ON v.id=x.version WHERE x.share=? ORDER BY v.id<>?,v.id",
        )?;
        let entries = stmt
            .query_map(params![id, first], |r| {
                Ok(json!({
                    "name":r.get::<_,String>(0)?,"version":r.get::<_,i64>(1)?,
                    "size":r.get::<_,i64>(2)?,"created":r.get::<_,i64>(3)?
                }))
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        Ok(Json(json!({"expires":expires,"entries":entries})))
    })
    .await
}

pub async fn public(
    State(app): State<App>,
    h: HeaderMap,
    Form(f): Form<Share>,
) -> Result<Response> {
    let headers = h.clone();
    let (file, name, id, token) = blocking(app.clone(), move |s| {
        let c = s.db.lock().unwrap();
        let (id, first, _) = authorize(&c, &headers, &f)?;
        let row = c
            .query_row(
                "SELECT x.name,v.object FROM share_versions x JOIN versions v ON v.id=x.version
          WHERE x.share=? AND x.version=?",
                params![id, f.version.unwrap_or(first)],
                |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)),
            )
            .optional()?;
        let Some((name, key)) = row else {
            return err(UNAVAILABLE);
        };
        let (file, name) = open(&s.root, name, key)?;
        Ok((file, name, id, f.token))
    })
    .await?;
    send(file, name, false, &h, Some((app, id, token))).await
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
        "mov" => "video/quicktime",
        "heic" | "heif" => "image/heic",
        "bmp" => "image/bmp",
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
async fn send(
    file: fs::File,
    name: String,
    preview: bool,
    h: &HeaderMap,
    share: Option<(App, i64, String)>,
) -> Result<Response> {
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
    let mut source = file.take(length);
    let input: Box<dyn AsyncRead + Unpin + Send> = if let Some((app, id, token)) = share {
        // Keep only a bounded amount in flight. Revocation, pause, expiry
        // or a disabled account closes an active transfer on the next chunk.
        let (output, mut sink) = tokio::io::duplex(128 * 1024);
        let auth = Arc::new((h.clone(), token));
        tokio::spawn(async move {
            let mut chunk = vec![0u8; 256 * 1024];
            while let Ok(n) = source.read(&mut chunk).await {
                if n == 0 {
                    break;
                }
                let auth = auth.clone();
                let allowed = blocking(app.clone(), move |s| {
                    let c = s.db.lock().unwrap();
                    crate::access::share_allowed(&c, &auth.0, &auth.1)?;
                    Ok(c.query_row(
                        "SELECT EXISTS(SELECT 1 FROM shares s JOIN users u ON s.uid=u.id
                        WHERE s.id=? AND s.expires>? AND s.paused=0 AND u.disabled=0)",
                        params![id, now()],
                        |r| r.get::<_, bool>(0),
                    )?)
                })
                .await;
                if !matches!(allowed, Ok(true)) || sink.write_all(&chunk[..n]).await.is_err() {
                    break;
                }
            }
        });
        Box::new(output)
    } else {
        Box::new(source)
    };
    let stream = tokio_util::io::ReaderStream::new(input);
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
