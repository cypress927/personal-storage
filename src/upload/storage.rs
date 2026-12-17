//! Staging files and immutable objects. Verification ends at `ready`.
//! Only registered files are eligible for crash recovery and collection.
use super::{Task, TRANSFERS};
use crate::core::{err, now, room, sync_dir, token, Db, Result};
use crate::settings;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fs;
use std::fs::{File, OpenOptions};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::Mutex;

pub(crate) const MAX_PART: usize = 8 * 1024 * 1024;

// The stage record outlives the upload if a user deletes their task history.
// This gives GC a positive list of owned temporary files, even after a crash.
pub(super) fn stage(root: &Path, id: i64) -> PathBuf {
    root.join("staging").join(format!("{id}.part"))
}

fn has_stage(c: &Connection, path: &Path, id: i64) -> Result<bool> {
    if !regular(path)? {
        return Ok(false);
    }
    if !c.query_row(
        "SELECT EXISTS(SELECT 1 FROM upload_stages WHERE upload=?)",
        [id],
        |r| r.get::<_, bool>(0),
    )? {
        return err("发现未登记的暂存文件，已停止写入，请检查存储");
    }
    Ok(true)
}

pub(crate) fn object_path(root: &Path, key: &str) -> Result<PathBuf> {
    if key.is_empty()
        || !key
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    {
        return err("内容编号无效，请检查存储");
    }
    Ok(root.join("objects").join(key))
}

fn regular(path: &Path) -> Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() => Ok(true),
        Ok(_) => err("存储路径异常，已停止操作"),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(e.into()),
    }
}

pub fn part_list(c: &Connection, uid: i64, id: i64) -> Result<Value> {
    let mut query = c.prepare(
        "SELECT offset,p.size,hash FROM upload_parts p JOIN uploads u ON u.id=p.upload
         WHERE u.uid=? AND p.upload=? AND u.status='uploading' ORDER BY offset",
    )?;
    let parts = query.query_map(params![uid, id], |r| {
        Ok(json!([
            r.get::<_, i64>(0)?,
            r.get::<_, i64>(1)?,
            r.get::<_, String>(2)?
        ]))
    })?;
    Ok(Value::Array(parts.collect::<rusqlite::Result<_>>()?))
}

pub fn part(
    c: &Connection,
    root: &Path,
    uid: i64,
    id: i64,
    offset: i64,
    data: &[u8],
) -> Result<Value> {
    let task = Task::get(c, uid, id)?;
    if task.status != "uploading" {
        return err("这项上传已关闭写入，请刷新任务状态");
    }
    if data.is_empty()
        || data.len() > MAX_PART
        || offset < 0
        || offset > task.received
        || data.len() as i64 > task.size - offset
    {
        return err("分片大小或偏移不正确，请核对服务器已接收的进度");
    }
    let hash = hex::encode(Sha256::digest(data));
    if offset < task.received {
        let same: bool = c.query_row(
            "SELECT EXISTS(SELECT 1 FROM upload_parts WHERE upload=? AND offset=? AND size=? AND hash=?)",
            params![id,offset,data.len() as i64,hash], |r| r.get(0),
        )?;
        if !same {
            return err("重复分片与已接收的内容不一致，请重新选择原文件");
        }
        return Ok(json!({"received":task.received}));
    }
    room(root, data.len() as u64)?;
    let path = stage(root, id);
    let exists = has_stage(c, &path, id)?;
    c.execute(
        "INSERT OR IGNORE INTO upload_stages(upload) VALUES(?)",
        [id],
    )?;
    if !exists && offset > 0 {
        rewind(c, id, 0)?;
        return err("暂存文件丢失，已重置断点，请重新选择原文件");
    }
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(!exists)
        .open(&path)?;
    let actual = file.metadata()?.len() as i64;
    if actual < offset {
        rewind_truncated(c, id, actual)?;
        return err("暂存文件不完整，请从最后一个完整分片继续上传");
    }
    // Bytes written just before an interrupted DB commit are unacknowledged.
    // Replace them only from the last durable offset.
    file.set_len(offset as u64)?;
    file.seek(SeekFrom::Start(offset as u64))?;
    file.write_all(data)?;
    file.sync_all()?;
    if !exists {
        sync_dir(&root.join("staging"))?;
    }
    let received = offset + data.len() as i64;
    let tx = c.unchecked_transaction()?;
    tx.execute(
        "INSERT INTO upload_parts(upload,offset,size,hash) VALUES(?,?,?,?)",
        params![id, offset, data.len() as i64, hash],
    )?;
    tx.execute(
        "UPDATE uploads SET received=?,updated=?,error='' WHERE id=?",
        params![received, now(), id],
    )?;
    tx.commit()?;
    if received == task.size {
        TRANSFERS.notify_one()
    }
    Ok(json!({"received":received}))
}

// A partial receipt cannot be reused. Apply the same rule at startup and
// during a live resume so storage damage never requires a service restart.
fn rewind_truncated(c: &Connection, id: i64, actual: i64) -> Result<()> {
    let prefix = c.query_row(
        "SELECT coalesce(max(offset+size),0) FROM upload_parts
         WHERE upload=? AND offset+size<=?",
        params![id, actual],
        |r| r.get(0),
    )?;
    rewind(c, id, prefix)
}

fn rewind(c: &Connection, id: i64, offset: i64) -> Result<()> {
    let tx = c.unchecked_transaction()?;
    tx.execute(
        "DELETE FROM upload_parts WHERE upload=? AND offset>=?",
        params![id, offset],
    )?;
    tx.execute(
        "UPDATE uploads SET status='uploading',received=?,updated=?,error='分片不完整，请从断点继续上传'
         WHERE id=? AND status IN ('uploading','importing')",
        params![offset,now(),id],
    )?;
    tx.commit()?;
    Ok(())
}

// Check the durable per-part receipts as well as computing the whole digest.
// Read a bounded batch of receipts at a time, with no DB lock during file I/O.
fn verify_stage(db: &Db, task: &Task, input: &mut File) -> Result<String> {
    let mut offset = 0;
    let mut full = Sha256::new();
    let mut buffer = Vec::new();
    while offset < task.size {
        let parts = {
            let c = db.lock().unwrap();
            let mut stmt = c.prepare(
                "SELECT offset,size,hash FROM upload_parts WHERE upload=? AND offset>=? ORDER BY offset LIMIT 256"
            )?;
            let rows = stmt.query_map(params![task.id, offset], |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, i64>(1)?,
                    r.get::<_, String>(2)?,
                ))
            })?;
            rows.collect::<rusqlite::Result<Vec<_>>>()?
        };
        let before = offset;
        for (pos, len, hash) in parts {
            if pos != offset || len <= 0 || len > MAX_PART as i64 || len > task.size - offset {
                break;
            }
            buffer.resize(len as usize, 0);
            if let Err(e) = input.read_exact(&mut buffer) {
                if e.kind() != std::io::ErrorKind::UnexpectedEof {
                    return Err(e.into());
                }
                break;
            }
            if hex::encode(Sha256::digest(&buffer)) != hash {
                break;
            }
            full.update(&buffer);
            offset += len;
        }
        if before == offset || input.stream_position()? != offset as u64 {
            rewind(&db.lock().unwrap(), task.id, offset)?;
            return err("分片未通过校验。已保留正确的前缀，请从断点续传");
        }
    }
    if input.metadata()?.len() != task.size as u64 {
        return err("暂存文件大小异常，请核对上传任务");
    }
    Ok(hex::encode(full.finalize()))
}

pub(crate) fn identical(source: &mut File, mut candidate: File) -> Result<bool> {
    if source.metadata()?.len() != candidate.metadata()?.len() {
        return Ok(false);
    }
    source.rewind()?;
    let mut a = vec![0; 128 * 1024];
    let mut b = vec![0; 128 * 1024];
    loop {
        let len = source.read(&mut a)?;
        if len == 0 {
            return Ok(true);
        }
        candidate.read_exact(&mut b[..len])?;
        if a[..len] != b[..len] {
            return Ok(false);
        }
    }
}

fn ready(c: &Connection, task: &Task, object: &str, digest: Option<&str>) -> Result<()> {
    let tx = c.unchecked_transaction()?;
    if let Some(hash) = digest {
        tx.execute(
            "INSERT INTO objects(id,hash,size) VALUES(?,?,?)",
            params![object, hash, task.size],
        )?;
    }
    if tx.execute(
        "UPDATE uploads SET status='ready',object=?,updated=?,rev=rev+1,error=''
         WHERE id=? AND status='importing'",
        params![object, now(), task.id],
    )? != 1
    {
        return err("上传任务已变化，请刷新状态");
    }
    tx.execute("DELETE FROM upload_parts WHERE upload=?", [task.id])?;
    tx.commit()?;
    Ok(())
}

// One publisher selects a matching object at a time. Uploads, other hashes,
// downloads and directory operations can all continue while comparing bytes.
static PUBLISH: Mutex<()> = Mutex::new(());

pub(super) fn publish(
    db: &Db,
    root: &Path,
    task: &Task,
    mut input: File,
    hash: &str,
) -> Result<()> {
    let _publishing = PUBLISH.lock().unwrap();
    let candidates = {
        let c = db.lock().unwrap();
        if settings::read(&c)?.dedup {
            let mut stmt = c.prepare("SELECT id FROM objects WHERE hash=? AND size=?")?;
            let rows = stmt.query_map(params![hash, task.size], |r| r.get::<_, String>(0))?;
            rows.collect::<rusqlite::Result<Vec<_>>>()?
        } else {
            Vec::new()
        }
    };
    for key in candidates {
        let path = object_path(root, &key)?;
        let candidate = {
            let _reader = db.lock().unwrap();
            if !regular(&path)? {
                continue;
            }
            File::open(&path)?
        };
        if identical(&mut input, candidate)? {
            let c = db.lock().unwrap();
            // The final reference could have disappeared during comparison.
            if c.query_row(
                "SELECT EXISTS(SELECT 1 FROM objects WHERE id=? AND hash=? AND size=?)",
                params![key, hash, task.size],
                |r| r.get::<_, bool>(0),
            )? {
                return ready(&c, task, &key, None);
            }
        } else {
            eprintln!("同摘要的内容不一致，请检查存储对象 {key}");
        }
    }
    drop(input);
    let c = db.lock().unwrap();
    let key = token();
    let target = object_path(root, &key)?;
    if regular(&target)? {
        return err("内容编号被占用，请重试校验");
    }
    // Persist the move intent before the filesystem step. Recovery can find
    // these bytes on either side of the atomic rename.
    if c.execute(
        "UPDATE upload_stages SET candidate=?,digest=? WHERE upload=?",
        params![key, hash, task.id],
    )? != 1
    {
        return err("暂存记录不存在，请核对任务");
    }
    fs::rename(stage(root, task.id), &target)?;
    sync_dir(&root.join("objects"))?;
    sync_dir(&root.join("staging"))?;
    ready(&c, task, &key, Some(hash))
}

// Only called on startup or by the caller that owns this task's finish gate.
// A missing candidate means rename never happened. Re-check the bytes before
// publishing. Only explicitly delegated jobs may resume without a new request.
fn recover_import(c: &Connection, root: &Path, task: &Task) -> Result<()> {
    let candidate = c
        .query_row(
            "SELECT candidate,digest FROM upload_stages WHERE upload=? AND candidate IS NOT NULL",
            [task.id],
            |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)),
        )
        .optional()?;
    if let Some((key, hash)) = candidate {
        let path = object_path(root, &key)?;
        if regular(&path)? {
            let mut content = File::open(path)?;
            let mut digest = Sha256::new();
            let mut buffer = vec![0; 128 * 1024];
            loop {
                let n = content.read(&mut buffer)?;
                if n == 0 {
                    break;
                }
                digest.update(&buffer[..n]);
            }
            if content.metadata()?.len() != task.size as u64
                || hex::encode(digest.finalize()) != hash
            {
                return err("中断的入库内容未通过校验，请检查存储");
            }
            return ready(c, task, &key, Some(&hash));
        }
    }
    c.execute(
        "UPDATE uploads SET status='uploading',error=CASE
            WHEN EXISTS(SELECT 1 FROM upload_finish WHERE upload=uploads.id) THEN ''
            ELSE '上次校验中断，请重试校验' END
         WHERE id=? AND status='importing'",
        [task.id],
    )?;
    Ok(())
}

fn prepare(c: &Connection, root: &Path, task: &Task) -> Result<File> {
    if task.status != "uploading" || task.received != task.size {
        return err("仍有分片尚未上传或任务已关闭，请核对进度");
    }
    let path = stage(root, task.id);
    if !has_stage(c, &path, task.id)? {
        if task.size != 0 {
            rewind(c, task.id, 0)?;
            return err("暂存文件丢失，已重置断点，请重新上传");
        }
        c.execute(
            "INSERT OR IGNORE INTO upload_stages(upload) VALUES(?)",
            [task.id],
        )?;
        File::create_new(&path)?.sync_all()?;
    }
    let file = File::open(path)?;
    c.execute(
        "UPDATE uploads SET status='importing',updated=?,error='' WHERE id=?",
        params![now(), task.id],
    )?;
    Ok(file)
}

pub(super) fn verify(db: &Db, root: &Path, uid: i64, id: i64) -> Result<()> {
    let (task, mut input) = {
        let c = db.lock().unwrap();
        let mut task = Task::get(&c, uid, id)?;
        if task.status == "importing" {
            recover_import(&c, root, &task)?;
            task = Task::get(&c, uid, id)?;
        }
        if task.status == "ready" || task.status == "saved" {
            return Ok(());
        }
        let input = prepare(&c, root, &task)?;
        (task, input)
    };
    let result =
        verify_stage(db, &task, &mut input).and_then(|hash| publish(db, root, &task, input, &hash));
    let c = db.lock().unwrap();
    if let Err(e) = result {
        // Never reopen writing after a successful rename. Such a request can
        // resume the pending DB commit via recover_import on its next attempt.
        if regular(&stage(root, id))? {
            c.execute(
                "UPDATE uploads SET status='uploading',error='校验未完成，请重试'
                       WHERE id=? AND status='importing'",
                [id],
            )?;
        }
        return Err(e);
    }
    if let Err(e) = clean_stage(&c, root, id) {
        eprintln!("暂存清理稍后重试：{e:?}");
    }
    Ok(())
}

pub(super) fn clean_stage(c: &Connection, root: &Path, id: i64) -> Result<()> {
    let path = stage(root, id);
    if regular(&path)? {
        fs::remove_file(path)?;
    } else if let Some((key, digest)) = c
        .query_row(
            "SELECT candidate,digest FROM upload_stages s
         WHERE upload=? AND candidate IS NOT NULL
           AND NOT EXISTS(SELECT 1 FROM uploads WHERE id=s.upload)
           AND NOT EXISTS(SELECT 1 FROM objects WHERE id=s.candidate)",
            [id],
            |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)),
        )
        .optional()?
    {
        // Publication can fail after rename but before the object commits.
        // A cancelled import no longer has an upload to resume on startup.
        let candidate = object_path(root, &key)?;
        if regular(&candidate)? {
            if crate::backup::copy_hash(File::open(&candidate)?, std::io::sink())?.1 != digest {
                return err("中断的入库内容与暂存记录不符，已停止清理，请检查存储");
            }
            fs::remove_file(candidate)?;
        }
    }
    c.execute("DELETE FROM upload_parts WHERE upload=?", [id])?;
    c.execute("DELETE FROM upload_stages WHERE upload=?", [id])?;
    Ok(())
}

pub fn recover(c: &Connection, root: &Path) -> Result<()> {
    let pending = c
        .prepare("SELECT uid,id FROM uploads JOIN upload_stages ON upload=id WHERE status IN ('importing','uploading')")?
        .query_map([], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, i64>(1)?)))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    for (uid, id) in pending {
        let task = Task::internal(c, uid, id)?;
        if task.status == "importing" {
            recover_import(c, root, &task)?;
            if Task::internal(c, uid, id)?.status == "ready" {
                continue;
            }
        }
        let path = stage(root, id);
        if !has_stage(c, &path, id)? {
            if task.received > 0 {
                rewind(c, id, 0)?;
            }
            continue;
        }
        let actual = fs::metadata(&path)?.len() as i64;
        if actual > task.received {
            OpenOptions::new()
                .write(true)
                .open(path)?
                .set_len(task.received as u64)?;
        } else if actual < task.received {
            rewind_truncated(c, id, actual)?;
        }
    }
    if let Err(e) = gc(c, root) {
        eprintln!("清理未完成，将在下一轮重试：{e:?}");
    }
    Ok(())
}

// Hold the caller's metadata lock through reference check and unlink. Unknown
// paths are never collected. A failed unlink leaves a persistent retry record.
pub fn gc(c: &Connection, root: &Path) -> Result<()> {
    if !c.is_autocommit() {
        return Ok(());
    }
    let stages = c
        .prepare(
            "SELECT s.upload FROM upload_stages s LEFT JOIN uploads u ON u.id=s.upload
         WHERE u.id IS NULL OR u.status NOT IN ('uploading','importing')",
        )?
        .query_map([], |r| r.get::<_, i64>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let mut failure = None;
    for id in stages {
        if let Err(e) = clean_stage(c, root, id) {
            failure = Some(e);
        }
    }
    let objects = c.prepare(
        "SELECT o.id FROM objects o
         WHERE NOT EXISTS(SELECT 1 FROM versions WHERE object=o.id)
           AND NOT EXISTS(SELECT 1 FROM uploads WHERE object=o.id AND status IN ('ready','importing'))"
    )?.query_map([],|r|r.get::<_,String>(0))?.collect::<rusqlite::Result<Vec<_>>>()?;
    for key in objects {
        let path = object_path(root, &key)?;
        if regular(&path)? {
            if let Err(e) = fs::remove_file(path) {
                failure = Some(e.into());
                continue;
            }
        }
        c.execute("DELETE FROM objects WHERE id=?", [key])?;
    }
    if let Some(e) = failure {
        return Err(e);
    }
    Ok(())
}
