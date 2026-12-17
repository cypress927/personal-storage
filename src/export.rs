//! Selected live files and directories, frozen at their requested revisions.
use crate::accounts::user;
use crate::core::{check_name, err, room, token, Error, Result};
use crate::{blocking, download, upload, App};
use axum::body::Body;
use axum::extract::State;
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::Response;
use axum::Form;
use rusqlite::{params, Connection};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::io::{Read, Seek, Write};
use std::path::{Path, PathBuf};
use std::pin::Pin;
use std::task::{Context, Poll};
use tokio::io::{AsyncRead, ReadBuf};
use tokio::sync::{oneshot, Semaphore};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};

pub(crate) static DOWNLOADS: Semaphore = Semaphore::const_new(2);
const CHANGED: &str = "所选项目已变化或无权访问，请刷新列表后重新选择";

#[derive(serde::Deserialize)]
pub struct Selection {
    items: String,
}

#[derive(serde::Deserialize)]
struct Item {
    id: i64,
    rev: i64,
}

pub(crate) struct Object {
    pub key: String,
    pub size: i64,
    pub hash: String,
}

struct Node {
    parent: i64,
    name: String,
    included: bool,
    object: Option<Object>,
    movie: Option<(String, Object)>,
}

// Check every supplied item, including repeated choices and children whose
// parent was also selected. Folder revisions cover all live descendants.
fn verify_items(c: &Connection, uid: i64, items: &str) -> Result<()> {
    let valid: bool = c.query_row(
        "SELECT NOT EXISTS (
           SELECT 1 FROM json_each(?1) i LEFT JOIN nodes n
           ON n.id=json_extract(i.value,'$.id') AND n.rev=json_extract(i.value,'$.rev')
           AND n.uid=?2 AND n.trash IS NULL WHERE n.id IS NULL
         )",
        params![items, uid],
        |r| r.get(0),
    )?;
    if !valid {
        return err(CHANGED);
    }
    Ok(())
}

fn snapshot(c: &Connection, uid: i64, items: &str) -> Result<HashMap<i64, Node>> {
    if !serde_json::from_str::<Vec<Item>>(items)
        .is_ok_and(|items| !items.is_empty() && items.iter().all(|i| i.id > 0 && i.rev > 0))
    {
        return err("请选择有效的文件或文件夹");
    }
    verify_items(c, uid, items)?;
    // UNION visits each selected node once. Ancestors outside the selection
    // provide path components only, never siblings or additional content.
    let mut stmt = c.prepare(
        "WITH RECURSIVE selected(id) AS (
             SELECT json_extract(value,'$.id') FROM json_each(?1)
             UNION
             SELECT n.id FROM nodes n JOIN selected s ON n.parent=s.id
             WHERE n.uid=?2 AND n.trash IS NULL
         ), paths(id) AS (
             SELECT id FROM selected
             UNION
             SELECT n.parent FROM nodes n JOIN paths p ON p.id=n.id
             WHERE n.parent<>0 AND n.uid=?2 AND n.trash IS NULL
         )
         SELECT n.id,n.parent,n.name,n.id IN (SELECT id FROM selected),n.folder,
                v.object,v.size,o.hash,pair.name,m.object,m.size,mo.hash
         FROM paths p JOIN nodes n ON n.id=p.id
         LEFT JOIN versions v ON v.id=n.current AND v.node=n.id
         LEFT JOIN objects o ON o.id=v.object AND o.size=v.size
         LEFT JOIN live_pairs pair ON pair.photo=n.id
         LEFT JOIN versions m ON m.id=pair.version AND m.node=n.id
         LEFT JOIN objects mo ON mo.id=m.object AND mo.size=m.size
         WHERE n.uid=?2 AND n.trash IS NULL",
    )?;
    let mut nodes = HashMap::new();
    let mut rows = stmt.query(params![items, uid])?;
    while let Some(r) = rows.next()? {
        let object = if r.get::<_, bool>(4)? {
            None
        } else {
            Some(Object {
                key: r.get(5)?,
                size: r.get(6)?,
                hash: r.get(7)?,
            })
        };
        nodes.insert(
            r.get(0)?,
            Node {
                parent: r.get(1)?,
                name: r.get(2)?,
                included: r.get(3)?,
                object,
                movie: if let Some(name) = r.get::<_, Option<String>>(8)? {
                    Some((
                        name,
                        Object {
                            key: r.get(9)?,
                            size: r.get(10)?,
                            hash: r.get(11)?,
                        },
                    ))
                } else {
                    None
                },
            },
        );
    }
    Ok(nodes)
}

pub(crate) fn component(s: &str) -> Result<()> {
    check_name(s)?;
    if s.contains(':') || s.ends_with('.') {
        return err("名称包含冒号或以点结尾，无法安全打包，请先改名");
    }
    Ok(())
}

fn paths(nodes: &HashMap<i64, Node>) -> Result<Vec<(String, i64)>> {
    // Siblings become top-level entries. Selections from different folders
    // retain the original paths to keep identically named files distinct.
    let mut parents = nodes
        .values()
        .filter(|n| n.included && !nodes.get(&n.parent).is_some_and(|p| p.included))
        .map(|n| n.parent);
    let Some(first) = parents.next() else {
        return err(CHANGED);
    };
    let base = if parents.all(|id| id == first) {
        first
    } else {
        0
    };
    let mut names = Vec::new();
    let mixed = nodes.values().any(|n| n.parent == -1) && nodes.values().any(|n| n.parent != -1);
    for (&id, node) in nodes.iter().filter(|(_, n)| n.included) {
        if node.parent == -1 {
            component(&node.name)?;
            names.push((format!("照片空间/{id}/{}", node.name), id));
            continue;
        }
        let mut parts = Vec::new();
        let mut current = node;
        let mut len = 0;
        loop {
            component(&current.name)?;
            len += current.name.len() + 1;
            if len > u16::MAX as usize || parts.len() >= nodes.len() {
                return err("目录异常或路径过长，无法安全打包");
            }
            parts.push(current.name.as_str());
            if current.parent == base {
                break;
            }
            let Some(parent) = nodes.get(&current.parent).filter(|p| p.object.is_none()) else {
                return err(CHANGED);
            };
            current = parent;
        }
        parts.reverse();
        if mixed {
            parts.insert(0, "文件空间");
        }
        names.push((parts.join("/"), id));
    }
    names.sort_unstable();
    Ok(names)
}

pub(crate) fn selected_paths(c: &Connection, uid: i64, items: &str) -> Result<Vec<(String, i64)>> {
    paths(&snapshot(c, uid, items)?)
}

pub(crate) fn zip_error(e: zip::result::ZipError) -> Error {
    eprintln!("ZIP: {e}");
    Error(
        StatusCode::CONFLICT,
        "打包失败，请核对文件状态和可用空间后重试".into(),
    )
}

/// Verify the complete object against its immutable digest while writing.
pub(crate) fn write_object<W: Write + Seek>(
    zip: &mut ZipWriter<W>,
    root: &Path,
    name: &str,
    obj: &Object,
    cancel: &oneshot::Sender<()>,
    buf: &mut [u8],
) -> Result<()> {
    room(root, obj.size as u64)?;
    let source = upload::object_path(root, &obj.key)?;
    if download::file_info(&source)?.len() != obj.size as u64 {
        return err("所选文件已变化或内容缺失，请刷新后重试");
    }
    let mut src =
        fs::File::open(source).map_err(|_| Error(StatusCode::CONFLICT, CHANGED.into()))?;
    let options = SimpleFileOptions::default().compression_method(CompressionMethod::Stored);
    zip.start_file(name, options.large_file(obj.size >= u32::MAX as i64))
        .map_err(zip_error)?;
    let mut hash = Sha256::new();
    let mut left = obj.size;
    while left > 0 {
        if cancel.is_closed() {
            return err("打包已取消");
        }
        let n = left.min(buf.len() as i64) as usize;
        src.read_exact(&mut buf[..n])?;
        hash.update(&buf[..n]);
        zip.write_all(&buf[..n])?;
        left -= n as i64;
    }
    if hex::encode(hash.finalize()) != obj.hash || src.metadata()?.len() != obj.size as u64 {
        return err("有文件未通过内容校验，未生成下载包，请检查存储");
    }
    Ok(())
}

fn write_archive(
    out: &mut fs::File,
    root: &Path,
    nodes: &HashMap<i64, Node>,
    cancel: &oneshot::Sender<()>,
) -> Result<()> {
    let mut zip = ZipWriter::new(out);
    let options = SimpleFileOptions::default().compression_method(CompressionMethod::Stored);
    let mut buf = vec![0u8; 128 * 1024];
    for (name, id) in paths(nodes)? {
        if cancel.is_closed() {
            return err("打包已取消");
        }
        let Some(obj) = &nodes[&id].object else {
            zip.add_directory(name, options).map_err(zip_error)?;
            continue;
        };
        write_object(&mut zip, root, &name, obj, cancel, &mut buf)?;
        if let Some((file, movie)) = &nodes[&id].movie {
            component(file)?;
            write_object(
                &mut zip,
                root,
                &format!("照片空间/{id}/{file}"),
                movie,
                cancel,
                &mut buf,
            )?;
        }
    }
    zip.finish().map_err(zip_error)?;
    Ok(())
}

// Keep the guard alive until the HTTP body is dropped, including a client
// disconnect. The file handle drops first, which also permits deletion on Windows.
pub(crate) struct Temporary(PathBuf);

fn staging(root: &Path) -> Result<PathBuf> {
    let dir = root.join("staging");
    if !dir.symlink_metadata()?.is_dir() {
        return err("暂存目录不可用");
    }
    Ok(dir)
}

impl Temporary {
    pub(crate) fn create(root: &Path) -> Result<(Self, fs::File)> {
        let staging = staging(root)?;
        if !root.join("objects").symlink_metadata()?.is_dir() {
            return err("内容目录不可用");
        }
        let path = staging.join(format!("export-{}.zip.part", token()));
        let file = fs::File::create_new(&path)?;
        Ok((Self(path), file))
    }

    pub(crate) fn path(&self) -> Result<&Path> {
        download::file_info(&self.0)?;
        Ok(&self.0)
    }
}

impl Drop for Temporary {
    fn drop(&mut self) {
        if let Err(e) = self.path().and_then(|path| Ok(fs::remove_file(path)?)) {
            eprintln!("下载暂存清理将在重启后重试 {e:?}");
        }
    }
}
struct Download {
    file: tokio::fs::File,
    _temporary: Temporary,
    _slot: tokio::sync::SemaphorePermit<'static>,
}
impl AsyncRead for Download {
    fn poll_read(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &mut ReadBuf<'_>,
    ) -> Poll<std::io::Result<()>> {
        Pin::new(&mut self.file).poll_read(cx, buf)
    }
}

/// Startup only, after taking the instance lock. Ignore upload parts and all
/// other files, including links and unrecognized temporary names.
pub fn cleanup(root: &Path) -> Result<()> {
    for entry in fs::read_dir(staging(root)?)? {
        let entry = entry?;
        let name = entry.file_name();
        let token = name
            .to_str()
            .and_then(|s| s.strip_prefix("export-"))
            .and_then(|s| s.strip_suffix(".zip.part"));
        if token.is_some_and(|s| s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit()))
            && entry.file_type()?.is_file()
        {
            fs::remove_file(entry.path())?;
        }
    }
    Ok(())
}

pub async fn bundle(
    State(app): State<App>,
    h: HeaderMap,
    Form(f): Form<Selection>,
) -> Result<Response> {
    let Ok(slot) = DOWNLOADS.try_acquire() else {
        return err("已有两个下载包正在处理，请稍后重试");
    };
    let (cancel, _client) = oneshot::channel::<()>();
    blocking(app, move |app| {
        let (uid, nodes) = {
            let c = app.db.lock().unwrap();
            let uid = user(&c, &h)?;
            (uid, snapshot(&c, uid, &f.items)?)
        };
        let (temporary, mut file) = Temporary::create(&app.root)?;
        write_archive(&mut file, &app.root, &nodes, &cancel)?;
        {
            let c = app.db.lock().unwrap();
            if user(&c, &h)? != uid {
                return err(CHANGED);
            }
            verify_items(&c, uid, &f.items)?;
        }
        file.rewind()?;
        let size = file.metadata()?.len();
        let data = Download {
            file: tokio::fs::File::from_std(file),
            _temporary: temporary,
            _slot: slot,
        };
        Ok(Response::builder()
            .header(header::CONTENT_TYPE, "application/zip")
            .header(header::CONTENT_LENGTH, size)
            .header(
                header::CONTENT_DISPOSITION,
                "attachment; filename=\"cloud-drive.zip\"",
            )
            .body(Body::from_stream(tokio_util::io::ReaderStream::new(data)))
            .unwrap())
    })
    .await
}
