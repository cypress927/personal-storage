//! Portable, user-scoped ZIPs. Import reads these locally in the browser,
//! verifies the selected bytes, then hands ordinary files to the upload queue.
use crate::accounts::{cookie, user};
use crate::core::{err, now, num, token, txt, Error, Result};
use crate::server::writable;
use crate::{blocking, documents, download, export, upload, App};
use axum::body::Body;
use axum::extract::{Query, State};
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::Response;
use axum::routing::{get, post};
use axum::Extension;
use axum::{Json, Router};
use export::{zip_error, Object, Temporary};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::io::Write;
use std::path::Path;
use std::pin::Pin;
use std::sync::{Arc, Mutex};
use std::task::{Context, Poll};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncSeekExt, ReadBuf};
use tokio::sync::oneshot;
use zip::{write::SimpleFileOptions, CompressionMethod, ZipArchive, ZipWriter};

const CHANGED: &str = "内容或权限已变化，请刷新后重新选择";
const EXPIRED: &str = "导出包已释放或不可用，请重新生成";
const LIFETIME: i64 = 15 * 60;
const MAX_ENTRIES: usize = 100_000;
const MANIFEST_LIMIT: usize = 32 * 1024 * 1024;

struct Package {
    file: Temporary,
    uid: i64,
    session: String,
    expires: i64,
    size: u64,
    split: u64,
    request: String,
    reply: Value,
    _until_released: oneshot::Sender<()>,
    _permit: tokio::sync::SemaphorePermit<'static>,
}
type Packages = Arc<Mutex<HashMap<String, Arc<Package>>>>;

// The same dialog can lose the response after a large package has finished.
// Replaying its request must not consume another staging slot or duplicate it.
fn cached(pool: &HashMap<String, Arc<Package>>, session: &str, request: &str) -> Option<Value> {
    pool.values()
        .find(|p| p.session == session && p.request == request && p.expires > now())
        .map(|p| p.reply.clone())
}

pub fn routes() -> Router<App> {
    Router::new()
        .route("/api/portable/preview", post(preview))
        .route("/api/portable/export", post(build))
        .route("/api/portable/download", get(download_part))
        .route("/api/portable/release", post(release))
        .layer(Extension(Packages::default()))
}

fn source(c: &Connection, h: &HeaderMap, version: i64) -> Result<(i64, String, String)> {
    let uid = user(c, h)?;
    c.query_row(
        "SELECT n.uid,n.name,v.object FROM versions v
      JOIN nodes n ON n.id=v.node WHERE n.uid=? AND v.id=? AND n.trash IS NULL",
        params![uid, version],
        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
    )
    .optional()?
    .ok_or_else(|| Error(StatusCode::CONFLICT, CHANGED.into()))
}

fn read_preview(path: &Path, ext: &str, locate: bool) -> Result<Value> {
    let info = download::file_info(path)?;
    if ext == "zip" {
        // List central-directory entries only. No extraction, no HTML.
        let mut z = ZipArchive::new(fs::File::open(path)?).map_err(|_| {
            Error(
                StatusCode::CONFLICT,
                "无法读取 ZIP 目录，请下载原件查看".into(),
            )
        })?;
        let mut entries = Vec::new();
        let mut chars = 0;
        for i in 0..z.len().min(5000) {
            let entry = z.by_index_raw(i).map_err(zip_error)?;
            chars += entry.name().len();
            if chars > 1024 * 1024 {
                break;
            }
            entries.push(json!({"path":entry.name(),"size":entry.size(),"folder":entry.is_dir()}));
        }
        return Ok(json!({"kind":"zip","total":z.len(),"entries":entries}));
    }
    if ext == "pdf" {
        // Keep all parser state inside the unwind boundary. Browser PDF
        // viewing remains available even if the text layer is unreadable.
        let result = std::panic::catch_unwind(|| {
            let mut result = json!({"kind":"pdf","pages":null});
            if info.len() > 32 * 1024 * 1024 {
                return result;
            }
            if let Ok(doc) = pdf_extract::Document::load(path) {
                result["pages"] = json!(doc.get_pages().len());
                if locate {
                    match documents::pdf_text(doc) {
                        Ok((text, starts)) => {
                            result["text"] = Value::String(text);
                            result["pageStarts"] = json!(starts);
                        }
                        Err(reason) => result["locationError"] = json!(reason),
                    }
                }
            }
            result
        });
        return Ok(result.unwrap_or_else(|_| json!({"kind":"pdf","pages":null})));
    }
    if !documents::supports(ext) {
        return err("此格式暂不支持预览，请下载原件查看");
    }
    let text = documents::extract(path, ext).map_err(|msg| Error(StatusCode::CONFLICT, msg))?;
    Ok(json!({"kind":"text","text":text}))
}

async fn preview(
    State(app): State<App>,
    h: HeaderMap,
    Json(v): Json<Value>,
) -> Result<Json<Value>> {
    writable(&h)?;
    blocking(app, move |app| {
        let ver = num(&v, "version");
        let item = source(&app.db.lock().unwrap(), &h, ver)?;
        let ext = item
            .1
            .rsplit_once('.')
            .map(|(_, e)| e.to_ascii_lowercase())
            .unwrap_or_default();
        let path = upload::object_path(&app.root, &item.2)?;
        let body = read_preview(&path, &ext, v["locate"] == true)?;
        if item != source(&app.db.lock().unwrap(), &h, ver)? {
            return err(CHANGED);
        }
        Ok(Json(body))
    })
    .await
}

struct Plan {
    manifest: Value,
    content: Vec<Option<Object>>,
}

impl Plan {
    fn add(&mut self, record: Value, object: Option<Object>) -> Result<()> {
        if self.content.len() >= MAX_ENTRIES {
            return err("一次最多导出 10 万项，请分批选择");
        }
        if txt(&record, "path").len() > u16::MAX as usize {
            return err("导出路径过长，请缩短名称后重试");
        }
        self.manifest["entries"]
            .as_array_mut()
            .unwrap()
            .push(record);
        self.content.push(object);
        Ok(())
    }
}

fn plan(c: &Connection, uid: i64, v: &Value) -> Result<Plan> {
    let personal = v["personal"] == true;
    let extras = personal && v["extras"] == true;
    let versions = txt(v, "versions");
    if !matches!(versions, "current" | "all" | "history") {
        return err("请选择版本范围");
    }
    let mut p = Plan {
        manifest: json!({"format":"cloud-drive-export-1","versions":versions,"entries":[]}),
        content: Vec::new(),
    };
    let selected = if personal {
        // Only explicit profile fields. Never export credentials, session or
        // sharing tokens, or the account lists available to an administrator.
        let (name, quota, prefs): (String, i64, String) = c.query_row(
            "SELECT name,quota,prefs FROM users WHERE id=?",
            [uid],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )?;
        p.manifest["account"] = json!({"name":name,"quota":quota,"preferences":serde_json::from_str::<Value>(&prefs).unwrap_or_default()});
        let roots = c
            .prepare("SELECT id,rev FROM nodes WHERE uid=? AND parent IN (0,-1) AND trash IS NULL")?
            .query_map([uid], |r| {
                Ok(json!({"id":r.get::<_,i64>(0)?,"rev":r.get::<_,i64>(1)?}))
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        if roots.is_empty() {
            Vec::new()
        } else {
            export::selected_paths(c, uid, &Value::Array(roots).to_string())?
        }
    } else {
        export::selected_paths(c, uid, &v["items"].to_string())?
    };
    let mut paths: Vec<_> = selected
        .into_iter()
        .map(|(path, id)| (format!("files/{path}"), id))
        .collect();
    if extras {
        let mut q=c.prepare("WITH RECURSIVE tree(id,root,path) AS (
            SELECT id,id,'trash/'||id||'/'||name FROM nodes WHERE uid=?1 AND trash=id
            UNION ALL SELECT n.id,t.root,t.path||'/'||n.name FROM tree t JOIN nodes n ON n.parent=t.id
              WHERE n.uid=?1 AND n.trash=t.root AND n.id<>t.root)
            SELECT path,id FROM tree ORDER BY path")?;
        for row in q.query_map([uid], |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?)))? {
            let pair = row?;
            for component in pair.0.split('/') {
                export::component(component)?
            }
            paths.push(pair);
        }
    }
    let mut metadata = c.prepare(
        "SELECT n.name,n.current,n.folder,n.modified,n.fav,n.tags,coalesce(d.body,''),n.rev
        FROM nodes n LEFT JOIN descriptions d ON d.node=n.id WHERE n.uid=? AND n.id=?",
    )?;
    let mut history=c.prepare("SELECT v.id,v.object,v.size,o.hash,v.created,p.name FROM versions v JOIN objects o ON o.id=v.object LEFT JOIN live_pairs p ON p.version=v.id AND p.photo=v.node
        WHERE v.node=? ORDER BY v.id")?;
    for (path, id) in paths {
        let meta = metadata.query_row(params![uid, id], |r| {
            Ok(json!({
                "name":r.get::<_,String>(0)?,"current":r.get::<_,Option<i64>>(1)?,
                "folder":r.get::<_,bool>(2)?,"modified":r.get::<_,i64>(3)?,
                "favorite":r.get::<_,bool>(4)?,"tags":r.get::<_,String>(5)?,
                "description":r.get::<_,String>(6)?,"rev":r.get::<_,i64>(7)?
            }))
        })?;
        if meta["folder"] == true {
            if versions != "history" {
                p.add(json!({"path":format!("{path}/"),"meta":meta}), None)?;
            }
            continue;
        }
        let mut rows = history.query([id])?;
        while let Some(row) = rows.next()? {
            let version: i64 = row.get(0)?;
            let companion: Option<String> = row.get(5)?;
            let current = meta["current"] == version || companion.is_some();
            if (current && versions == "history") || (!current && versions == "current") {
                continue;
            }
            let name = if let Some(movie) = companion {
                export::component(&movie)?;
                format!("{}/{}", path.rsplit_once('/').unwrap().0, movie)
            } else if current {
                path.clone()
            } else {
                format!("history/{version}/{path}")
            };
            let obj = Object {
                key: row.get(1)?,
                size: row.get(2)?,
                hash: row.get(3)?,
            };
            p.add(
                json!({"path":name,"meta":meta,"version":version,"created":row.get::<_,i64>(4)?,
                "size":obj.size,"sha256":obj.hash}),
                Some(obj),
            )?;
        }
    }
    if extras && versions != "history" {
        let mut tasks=c.prepare("SELECT u.id,u.name,u.object,u.size,o.hash,u.updated FROM uploads u JOIN objects o ON o.id=u.object
               WHERE u.uid=? AND u.status='ready'
               AND NOT EXISTS(SELECT 1 FROM remote_incoming WHERE upload=u.id) ORDER BY u.id")?;
        let mut rows = tasks.query([uid])?;
        while let Some(row) = rows.next()? {
            let task: i64 = row.get(0)?;
            let name: String = row.get(1)?;
            export::component(&name)?;
            let obj = Object {
                key: row.get(2)?,
                size: row.get(3)?,
                hash: row.get(4)?,
            };
            p.add(json!({"path":format!("pending/{task}/{name}"),"meta":{"name":name,"modified":row.get::<_,i64>(5)?},
                "size":obj.size,"sha256":obj.hash}),Some(obj))?;
        }
    }
    if p.content.is_empty() && (!personal || versions == "history") {
        return err("没有符合所选版本范围的内容");
    }
    Ok(p)
}

fn write_zip(
    file: &mut fs::File,
    root: &Path,
    p: &Plan,
    cancel: &oneshot::Sender<()>,
) -> Result<String> {
    let mut z = ZipWriter::new(file);
    let opts = SimpleFileOptions::default().compression_method(CompressionMethod::Stored);
    let metadata = p.manifest.to_string();
    if metadata.len() > MANIFEST_LIMIT {
        return err("清单超过 32 MiB，请缩小导出范围");
    }
    let hash = hex::encode(Sha256::digest(metadata.as_bytes()));
    z.start_file("manifest.json", opts).map_err(zip_error)?;
    z.write_all(metadata.as_bytes())?;
    z.start_file("manifest.sha256", opts).map_err(zip_error)?;
    z.write_all(format!("{hash}  manifest.json\n").as_bytes())?;
    let mut buffer = vec![0; 128 * 1024];
    for (index, obj) in p.content.iter().enumerate() {
        if cancel.is_closed() {
            return err("导出已取消");
        }
        let record = &p.manifest["entries"][index];
        let path = txt(record, "path");
        match obj {
            None => {
                z.add_directory(path, opts).map_err(zip_error)?;
            }
            Some(obj) => {
                export::write_object(&mut z, root, path, obj, cancel, &mut buffer)?;
            }
        }
    }
    z.finish().map_err(zip_error)?;
    Ok(hash)
}

async fn build(
    State(app): State<App>,
    Extension(pool): Extension<Packages>,
    h: HeaderMap,
    Json(v): Json<Value>,
) -> Result<Json<Value>> {
    writable(&h)?;
    let request = if txt(&v, "key").is_empty() {
        token()
    } else {
        hex::encode(Sha256::digest(v.to_string().as_bytes()))
    };
    let previous = cached(&pool.lock().unwrap(), &cookie(&h), &request);
    if let Some(reply) = previous {
        return blocking(app, move |app| {
            user(&app.db.lock().unwrap(), &h)?;
            Ok(Json(reply))
        })
        .await;
    }
    let Ok(slot) = export::DOWNLOADS.try_acquire() else {
        return err("已有两个下载包正在处理，请关闭旧导出包后重试");
    };
    let split = num(&v, "split");
    if split != 0 && !(1024 * 1024..=4096_i64 * 1024 * 1024).contains(&split) {
        return err("每卷大小应在 1 至 4096 MiB 之间");
    }
    let (cancel, _client) = oneshot::channel();
    let (until_released, released) = oneshot::channel::<()>();
    let ticket = token();
    let ticket_for_reply = ticket.clone();
    let package = blocking(app, move |app| {
        let (uid, p) = {
            let c = app.db.lock().unwrap();
            let uid = user(&c, &h)?;
            (uid, plan(&c, uid, &v)?)
        };
        let (temporary, mut file) = Temporary::create(&app.root)?;
        let hash = write_zip(&mut file, &app.root, &p, &cancel)?;
        let size = file.metadata()?.len();
        let split = if split == 0 { size } else { split as u64 };
        if size.div_ceil(split) > 10_000 {
            return err("分卷过多，请增大每卷大小");
        }
        let count = p.content.iter().flatten().count();
        drop(file);
        drop(p);
        {
            let c = app.db.lock().unwrap();
            if user(&c, &h)? != uid
                || hex::encode(Sha256::digest(
                    plan(&c, uid, &v)?.manifest.to_string().as_bytes(),
                )) != hash
            {
                return err(CHANGED);
            }
        }
        let expires = now() + LIFETIME;
        let reply = json!({"ticket":ticket_for_reply,"files":count,"bytes":size,"sha256":hash,
            "parts":size.div_ceil(split),"split":split,"expires":expires});
        Ok(Package {
            file: temporary,
            uid,
            session: cookie(&h),
            expires,
            size,
            split,
            request,
            reply,
            _until_released: until_released,
            _permit: slot,
        })
    })
    .await?;
    let response = package.reply.clone();
    {
        let mut active = pool.lock().unwrap();
        if let Some(reply) = cached(&active, &package.session, &package.request) {
            return Ok(Json(reply));
        }
        active.insert(ticket.clone(), Arc::new(package));
    }
    let weak = Arc::downgrade(&pool);
    tokio::spawn(async move {
        tokio::select! {
            _=released=>{},
            _=tokio::time::sleep(std::time::Duration::from_secs(LIFETIME as u64))=>{
                if let Some(pool) = weak.upgrade() {
                    pool.lock().unwrap().remove(&ticket);
                }
            }
        }
    });
    Ok(Json(response))
}

async fn release(
    State(app): State<App>,
    Extension(pool): Extension<Packages>,
    h: HeaderMap,
    Json(v): Json<Value>,
) -> Result<Json<Value>> {
    writable(&h)?;
    blocking(app, move |app| {
        let uid = user(&app.db.lock().unwrap(), &h)?;
        let ticket = txt(&v, "ticket");
        let mut packages = pool.lock().unwrap();
        if packages
            .get(ticket)
            .is_some_and(|p| p.uid == uid && p.session == cookie(&h))
        {
            packages.remove(ticket);
        }
        Ok(Json(json!({"ok":true})))
    })
    .await
}

// Keep the archive alive until the last in-flight body is dropped, even if
// the panel closes mid-download. Drop the file handle first on Windows.
struct PartReader {
    reader: tokio::io::Take<tokio::fs::File>,
    _package: Arc<Package>,
}
impl AsyncRead for PartReader {
    fn poll_read(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &mut ReadBuf<'_>,
    ) -> Poll<std::io::Result<()>> {
        Pin::new(&mut self.reader).poll_read(cx, buf)
    }
}

#[derive(serde::Deserialize)]
struct Download {
    ticket: String,
    part: u64,
}

async fn download_part(
    State(app): State<App>,
    Extension(pool): Extension<Packages>,
    h: HeaderMap,
    Query(query): Query<Download>,
) -> Result<Response> {
    let uid = blocking(app, move |app| {
        user(&app.db.lock().unwrap(), &h).map(|uid| (uid, cookie(&h)))
    })
    .await?;
    let package = pool
        .lock()
        .unwrap()
        .get(&query.ticket)
        .filter(|p| p.uid == uid.0 && p.session == uid.1 && p.expires > now())
        .cloned();
    let Some(package) = package else {
        return err(EXPIRED);
    };
    let total = package.size.div_ceil(package.split);
    if query.part == 0 || query.part > total {
        return err("分卷编号无效");
    }
    let start = (query.part - 1) * package.split;
    let len = package.split.min(package.size - start);
    let ext = if total > 1 {
        format!(".{:05}", query.part)
    } else {
        String::new()
    };
    let filename = format!("cloud-drive-{}.zip{ext}", &query.ticket[..12]);
    let path = package
        .file
        .path()
        .map_err(|_| Error(StatusCode::CONFLICT, EXPIRED.into()))?;
    let mut file = tokio::fs::File::open(path).await?;
    if file.metadata().await?.len() != package.size {
        return err(EXPIRED);
    }
    file.seek(std::io::SeekFrom::Start(start)).await?;
    let stream = PartReader {
        reader: file.take(len),
        _package: package,
    };
    Ok(Response::builder()
        .header(
            header::CONTENT_TYPE,
            if total == 1 {
                "application/zip"
            } else {
                "application/octet-stream"
            },
        )
        .header(
            header::CONTENT_DISPOSITION,
            format!("attachment; filename=\"{filename}\""),
        )
        .header(header::CONTENT_LENGTH, len)
        .body(Body::from_stream(tokio_util::io::ReaderStream::new(stream)))
        .unwrap())
}
