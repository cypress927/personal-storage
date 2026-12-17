//! Uploaded bytes belong to a task until a separate, transactional save.
use crate::*;
use std::fs::{File, OpenOptions};
use std::io::{Read, Seek, SeekFrom, Write};
use std::sync::Mutex;

const MAX_PART: usize = 8 * 1024 * 1024;

pub fn init(c: &Connection) -> Result<()> {
    c.execute_batch(
        "CREATE TABLE IF NOT EXISTS upload_parts(
            upload INTEGER NOT NULL REFERENCES uploads(id) ON DELETE CASCADE,
            offset INTEGER NOT NULL, size INTEGER NOT NULL, hash TEXT NOT NULL,
            PRIMARY KEY(upload, offset)
         );
         CREATE TABLE IF NOT EXISTS upload_stages(
            upload INTEGER PRIMARY KEY, candidate TEXT, digest TEXT
         );
         CREATE INDEX IF NOT EXISTS upload_objects ON uploads(object);",
    )?;
    Ok(())
}

// The stage record outlives the upload if a user deletes their task history.
// This gives GC a positive list of owned temporary files, even after a crash.
fn stage(root: &Path, id: i64) -> PathBuf {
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

struct Task {
    id: i64,
    name: String,
    parent: i64,
    size: i64,
    received: i64,
    status: String,
    rev: i64,
    node: i64,
    target: i64,
    target_rev: i64,
    path: String,
    object: Option<String>,
}

impl Task {
    fn get(c: &Connection, uid: i64, id: i64) -> Result<Self> {
        let task = c
            .query_row(
                "SELECT name,parent,size,received,status,rev,coalesce(node,0),
             coalesce(target,0),coalesce(target_rev,0),path,object
             FROM uploads WHERE uid=? AND id=?",
                params![uid, id],
                |r| {
                    Ok(Self {
                        id,
                        name: r.get(0)?,
                        parent: r.get(1)?,
                        size: r.get(2)?,
                        received: r.get(3)?,
                        status: r.get(4)?,
                        rev: r.get(5)?,
                        node: r.get(6)?,
                        target: r.get(7)?,
                        target_rev: r.get(8)?,
                        path: r.get(9)?,
                        object: r.get(10)?,
                    })
                },
            )
            .optional()?;
        match task {
            Some(t) => Ok(t),
            None => err("找不到这项上传，请刷新上传空间"),
        }
    }

    fn result(&self) -> Value {
        json!({"id":self.id,"rev":self.rev,"node":self.node,"status":self.status,"received":self.received})
    }
}

pub fn state(c: &Connection, uid: i64) -> Result<Value> {
    let mut stmt = c.prepare(
        "SELECT u.id,name,parent,u.size,received,status,updated,rev,coalesce(node,0),
                coalesce(target,0),coalesce(target_rev,0),path,error,auto_save,resume_hours,
                EXISTS(SELECT 1 FROM upload_finish WHERE upload=u.id)
         FROM uploads u
         WHERE uid=? ORDER BY u.id DESC",
    )?;
    let rows = stmt.query_map([uid], |r| {
        Ok(json!({
            "id":r.get::<_,i64>(0)?, "name":r.get::<_,String>(1)?,
            "parent":r.get::<_,i64>(2)?, "size":r.get::<_,i64>(3)?,
            "received":r.get::<_,i64>(4)?, "status":r.get::<_,String>(5)?,
            "updated":r.get::<_,i64>(6)?, "rev":r.get::<_,i64>(7)?,
            "node":r.get::<_,i64>(8)?, "target":r.get::<_,i64>(9)?,
            "target_rev":r.get::<_,i64>(10)?, "path":r.get::<_,String>(11)?,
            "error":r.get::<_,String>(12)?, "autoSave":r.get::<_,bool>(13)?,
            "resumeHours":r.get::<_,i64>(14)?, "delegated":r.get::<_,bool>(15)?
        }))
    })?;
    Ok(Value::Array(rows.collect::<rusqlite::Result<Vec<_>>>()?))
}

fn destination(c: &Connection, uid: i64, mut parent: i64) -> Result<String> {
    if parent == photos::LIBRARY {
        return Ok("照片库".to_string());
    }
    let mut parts = Vec::new();
    while parent != 0 {
        if parts.len() >= 1024 {
            return err("目标目录层级异常，请重新选择位置");
        }
        let entry = c
            .query_row(
                "SELECT name,parent FROM nodes WHERE id=? AND uid=? AND trash IS NULL AND folder=1",
                params![parent, uid],
                |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?)),
            )
            .optional()?;
        let Some((name, up)) = entry else {
            return err("原目录已不可用，请重新选择位置");
        };
        parts.push(name);
        parent = up;
    }
    parts.reverse();
    Ok(format!("/{}", parts.join("/")))
}

fn target_file(c: &Connection, uid: i64, id: i64, rev: i64) -> Result<(String, i64)> {
    let target = c.query_row(
        "SELECT name,parent FROM nodes WHERE uid=? AND id=? AND rev=? AND folder=0 AND parent>=0 AND trash IS NULL",
        params![uid,id,rev], |r| Ok((r.get(0)?,r.get(1)?)),
    ).optional()?;
    match target {
        Some(value) => Ok(value),
        None => err("目标文件已变化，请重新确认版本或另存为新文件"),
    }
}

fn reservation(c: &Connection, uid: i64, size: i64) -> Result<(&'static str, String)> {
    let (quota, used, held) = space(c, uid)?;
    let left = quota.saturating_sub(used).saturating_sub(held).max(0);
    Ok(if size > left {
        (
            "waiting",
            format!("配额还差 {} 字节。请释放空间后重试", size - left),
        )
    } else {
        ("uploading", String::new())
    })
}

fn create(c: &Connection, uid: i64, v: &Value) -> Result<i64> {
    let Some(size) = v["size"].as_i64().filter(|s| *s >= 0) else {
        return err("请提供有效的文件大小");
    };
    let target = num(v, "target");
    let target_rev = num(v, "target_rev");
    let (name, parent) = if target != 0 {
        target_file(c, uid, target, target_rev)?
    } else {
        (txt(v, "name").to_owned(), num(v, "parent"))
    };
    check_name(&name)?;
    let path = destination(c, uid, parent)?;
    let (status, message) = reservation(c, uid, size)?;
    c.execute(
        "INSERT INTO uploads(uid,name,parent,size,status,updated,target,target_rev,path,error,auto_save,resume_hours)
         VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        params![
            uid,
            name,
            parent,
            size,
            status,
            now(),
            target,
            target_rev,
            path,
            message,
            v["autoSave"].as_bool().unwrap_or(setting(c,"autoSave","true")?=="true"),
            setting(c,"resumeHours","24")?.parse::<i64>().unwrap_or(24)
        ],
    )?;
    let id = c.last_insert_rowid();
    // Browser uploads explicitly choose their save policy. Older API callers
    // may intentionally inspect or transform a ready upload before saving.
    if v["autoSave"].is_boolean() {
        jobs::enqueue_upload(c, id)?;
    }
    Ok(id)
}

// The caller owns the transaction. Photo registration only reads immutable
// metadata. Failure leaves the already verified upload in its ready state.
fn save(c: &Connection, root: &Path, uid: i64, task: &Task, v: &Value) -> Result<()> {
    if task.status != "ready" {
        return err("这项上传尚未完成校验，无法保存");
    }
    let confirm = v["confirm"].as_bool().unwrap_or(false);
    let target = v["target"].as_i64().unwrap_or(task.target);
    let target_rev = v["target_rev"].as_i64().unwrap_or(task.target_rev);
    let (name, parent) = if target != 0 {
        target_file(c, uid, target, target_rev)?
    } else {
        (
            v["name"].as_str().unwrap_or(&task.name).to_owned(),
            v["parent"].as_i64().unwrap_or(task.parent),
        )
    };
    check_name(&name)?;
    let path = destination(c, uid, parent)?;
    if confirm && parent > 0 && v.get("parentRev").is_some() {
        let current_rev: i64 = c.query_row(
            "SELECT rev FROM nodes WHERE id=? AND uid=?",
            params![parent, uid],
            |r| r.get(0),
        )?;
        if v["parentRev"].as_i64() != Some(current_rev) {
            return err("目标目录已变化，请核对位置后重新确认");
        }
    }
    if !confirm
        && (target != task.target
            || target_rev != task.target_rev
            || name != task.name
            || parent != task.parent
            || path != task.path)
    {
        return err("保存位置、名称或目标版本发生了变化。已上传的内容仍在，请确认后再保存");
    }
    let timestamp = now();
    let mut discard = None;
    let node = if target != 0 {
        if setting(c, "history", "true")? == "false" {
            let old: i64 = c.query_row("SELECT current FROM nodes WHERE id=?", [target], |r| {
                r.get(0)
            })?;
            collections::guard_delete(c, old)?;
            if v["discardHistory"] != true {
                return err("已关闭新增历史版本。请确认永久删除当前版本，或另存为新文件");
            }
            discard = Some(old);
        }
        target
    } else {
        if parent != photos::LIBRARY && c.query_row(
            "SELECT EXISTS(SELECT 1 FROM nodes WHERE uid=? AND parent=? AND name=? AND trash IS NULL)",
            params![uid,parent,name], |r| r.get::<_,bool>(0),
        )? {
            return err("目标目录中已有同名文件或文件夹。内容已保留，请改名或更换位置");
        }
        c.execute(
            "INSERT INTO nodes(uid,parent,name,modified) VALUES(?,?,?,?)",
            params![uid, parent, name, timestamp],
        )?;
        c.last_insert_rowid()
    };
    c.execute(
        "INSERT INTO versions(node,object,size,created) VALUES(?,?,?,?)",
        params![node, task.object, task.size, timestamp],
    )?;
    let version = c.last_insert_rowid();
    c.execute(
        "UPDATE nodes SET current=?,modified=?,rev=rev+? WHERE id=?",
        params![version, timestamp, i64::from(target != 0), node],
    )?;
    if parent == photos::LIBRARY {
        photos::attach(c, root, uid, node)?;
    }
    if let Some(old) = discard {
        c.execute(
            "DELETE FROM versions WHERE id=? AND node=?",
            params![old, node],
        )?;
    }
    c.execute(
        "UPDATE uploads SET status='saved',object=NULL,node=?,updated=?,rev=rev+1,
         name=?,parent=?,path=?,target=?,target_rev=?,error='' WHERE id=?",
        params![node, timestamp, name, parent, path, target, target_rev, task.id],
    )?;
    files::touch_parents(c, uid, parent)?;
    if target != 0 {
        search::prune(c, uid)?;
    }
    Ok(())
}

pub fn command(c: &Connection, root: &Path, uid: i64, a: &str, v: &Value) -> Result<Value> {
    if a == "createUpload" {
        let id = create(c, uid, v)?;
        return Ok(Task::get(c, uid, id)?.result());
    }
    let id = num(v, "id");
    let task = Task::get(c, uid, id)?;
    match task.status.as_str() {
        "saved" if a == "saveUpload" => return Ok(task.result()),
        "saved" => return err("这项上传已经保存，无法再放弃。请到文件位置查看"),
        "cancelled" | "expired" if a == "cancelUpload" => return Ok(task.result()),
        "cancelled" | "expired" => return err("这项上传已取消或到期，请重新上传"),
        "importing" => return err("正在校验，请稍后再试"),
        _ => {}
    }
    if task.rev != num(v, "rev") {
        return err("上传状态已变化，请刷新后确认");
    }
    match a {
        "saveUpload" => save(c, root, uid, &task, v)?,
        "cancelUpload" => {
            c.execute(
                "UPDATE uploads SET status='cancelled',object=NULL,error='',rev=rev+1,updated=? WHERE id=?",
                params![now(),id],
            )?;
        }
        "retryUpload" if task.status == "waiting" => {
            let (status, message) = reservation(c, uid, task.size)?;
            c.execute(
                "UPDATE uploads SET status=?,error=?,updated=?,rev=rev+1 WHERE id=?",
                params![status, message, now(), id],
            )?;
        }
        "extendUpload" if task.status == "uploading" => {
            c.execute(
                "UPDATE uploads SET updated=?,rev=rev+1 WHERE id=?",
                params![now(), id],
            )?;
        }
        _ => return err("当前上传状态不支持此操作"),
    }
    if matches!(a, "cancelUpload" | "saveUpload") {
        c.execute("DELETE FROM upload_finish WHERE upload=?", [id])?;
    }
    Ok(Task::get(c, uid, id)?.result())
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
    if file.metadata()?.len() < offset as u64 {
        return err("暂存文件不完整，请核对断点或重新上传");
    }
    // Bytes written just before an interrupted DB commit are unacknowledged.
    // Replace them only from the last durable offset.
    file.set_len(offset as u64)?;
    file.seek(SeekFrom::Start(offset as u64))?;
    file.write_all(data)?;
    file.sync_all()?;
    #[cfg(unix)]
    if !exists {
        File::open(root.join("staging"))?.sync_all()?;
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
        jobs::received()
    }
    Ok(json!({"received":received}))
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

fn publish(db: &Db, root: &Path, task: &Task, mut input: File, hash: &str) -> Result<()> {
    let _publishing = PUBLISH.lock().unwrap();
    let candidates = {
        let c = db.lock().unwrap();
        if setting(&c, "dedup", "true")? == "true" {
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
    #[cfg(unix)]
    {
        File::open(root.join("objects"))?.sync_all()?;
        File::open(root.join("staging"))?.sync_all()?;
    }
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

// Bounded stripes serialize duplicate finish requests without keeping a lock
// registry for every upload ever made. Acquire this before the DB lock.
static FINISH: [Mutex<()>; 64] = [const { Mutex::new(()) }; 64];

pub fn finish(db: &Db, root: &Path, uid: i64, id: i64) -> Result<Value> {
    let _finish = FINISH[id as usize % FINISH.len()].lock().unwrap();
    let (task, mut input) = {
        let c = db.lock().unwrap();
        let mut task = Task::get(&c, uid, id)?;
        if task.status == "importing" {
            recover_import(&c, root, &task)?;
            task = Task::get(&c, uid, id)?;
        }
        if task.status == "ready" || task.status == "saved" {
            return Ok(task.result());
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
    Ok(Task::get(&c, uid, id)?.result())
}

fn clean_stage(c: &Connection, root: &Path, id: i64) -> Result<()> {
    let path = stage(root, id);
    if regular(&path)? {
        fs::remove_file(path)?;
    }
    c.execute("DELETE FROM upload_parts WHERE upload=?", [id])?;
    c.execute("DELETE FROM upload_stages WHERE upload=?", [id])?;
    Ok(())
}

pub fn expire(c: &Connection, root: &Path) -> Result<()> {
    c.execute(
        "UPDATE uploads SET status='expired',updated=?,rev=rev+1,error='断点已到期，空间已释放'
         WHERE status='uploading' AND received<size AND updated+resume_hours*3600<=?1",
        params![now()],
    )?;
    gc(c, root)
}

pub fn recover(c: &Connection, root: &Path) -> Result<()> {
    let pending = c
        .prepare("SELECT uid,id FROM uploads JOIN upload_stages ON upload=id WHERE status IN ('importing','uploading')")?
        .query_map([], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, i64>(1)?)))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    for (uid, id) in pending {
        let task = Task::get(c, uid, id)?;
        if task.status == "importing" {
            recover_import(c, root, &task)?;
            if Task::get(c, uid, id)?.status == "ready" {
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
            let verified = c.query_row(
                "SELECT coalesce(max(offset+size),0) FROM upload_parts WHERE upload=? AND offset+size<=?",
                params![id,actual], |r|r.get(0),
            )?;
            rewind(c, id, verified)?;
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

#[cfg(test)]
mod tests {
    use super::*;

    struct Instance {
        db: Db,
        root: PathBuf,
    }

    impl Instance {
        fn new() -> Self {
            let root = Path::new(env!("CARGO_MANIFEST_DIR"))
                .join(".work/tmp")
                .join(token());
            for child in ["objects", "staging"] {
                fs::create_dir_all(root.join(child)).unwrap();
            }
            let c = Connection::open_in_memory().unwrap();
            c.execute_batch(include_str!("schema.sql")).unwrap();
            c.execute_batch(include_str!("jobs.sql")).unwrap();
            init(&c).unwrap();
            c.execute(
                "INSERT INTO users(name,password,quota) VALUES('a','',8),('b','',8)",
                [],
            )
            .unwrap();
            Self {
                db: std::sync::Arc::new(Mutex::new(c)),
                root,
            }
        }

        fn run(&self, uid: i64, action: &str, data: Value) -> Result<Value> {
            let c = self.db.lock().unwrap();
            let tx = c.unchecked_transaction()?;
            let reply = command(&tx, &self.root, uid, action, &data)?;
            tx.commit()?;
            gc(&c, &self.root)?;
            Ok(reply)
        }

        fn create(&self, uid: i64, size: i64) -> i64 {
            num(
                &self
                    .run(uid, "createUpload", json!({"name":"a.txt","size":size}))
                    .unwrap(),
                "id",
            )
        }

        fn write(&self, uid: i64, id: i64, offset: i64, bytes: &[u8]) -> Result<Value> {
            part(&self.db.lock().unwrap(), &self.root, uid, id, offset, bytes)
        }

        fn finish(&self, uid: i64, id: i64) -> Result<Value> {
            finish(&self.db, &self.root, uid, id)
        }

        fn count(&self, subdir: &str) -> usize {
            fs::read_dir(self.root.join(subdir)).unwrap().count()
        }
    }

    impl Drop for Instance {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.root).unwrap();
        }
    }

    #[test]
    fn duplicates_share_bytes_but_keep_independent_quota_and_lifetime() {
        let app = Instance::new();
        let a = app.create(1, 4);
        let b = app.create(2, 4);
        assert!(app.write(2, a, 0, b"test").is_err());
        for (uid, id) in [(1, a), (2, b)] {
            app.write(uid, id, 0, b"test").unwrap();
            assert_eq!(app.write(uid, id, 0, b"test").unwrap()["received"], 4);
            assert!(app.write(uid, id, 0, b"oops").is_err());
            assert_eq!(app.finish(uid, id).unwrap()["rev"], 2);
            assert!(app.write(uid, id, 0, b"test").is_err());
        }
        assert_eq!(app.count("objects"), 1);
        assert_eq!(app.count("staging"), 0);
        let save = json!({"id":a,"rev":2});
        let saved = app.run(1, "saveUpload", save.clone()).unwrap();
        assert_eq!(saved, app.run(1, "saveUpload", save.clone()).unwrap());
        assert!(app.run(1, "cancelUpload", save).is_err());
        {
            let c = app.db.lock().unwrap();
            assert_eq!(space(&c, 1).unwrap(), (8, 4, 0));
            assert_eq!(space(&c, 2).unwrap(), (8, 0, 4));
            c.execute("DELETE FROM nodes WHERE uid=1", []).unwrap();
            gc(&c, &app.root).unwrap();
            assert_eq!(app.count("objects"), 1);
        }
        app.run(2, "cancelUpload", json!({"id":b,"rev":2})).unwrap();
        assert_eq!(app.count("objects"), 0);
    }

    #[test]
    fn quota_retry_expiry_and_invalidated_prefix() {
        let app = Instance::new();
        let a = app.create(1, 6);
        let b = app.create(1, 6);
        assert!(app.write(1, b, 0, b"x").is_err());
        app.write(1, a, 0, b"123").unwrap();
        {
            let c = app.db.lock().unwrap();
            assert_eq!(state(&c, 1).unwrap()[0]["status"], "waiting");
            c.execute("UPDATE uploads SET updated=0", []).unwrap();
            expire(&c, &app.root).unwrap();
        }
        assert!(app.write(1, a, 3, b"456").is_err());
        assert_eq!(app.count("staging"), 0);
        app.run(1, "retryUpload", json!({"id":b,"rev":1})).unwrap();
        app.write(1, b, 0, b"123").unwrap();
        app.write(1, b, 3, b"456").unwrap();
        fs::write(stage(&app.root, b), b"123xxx").unwrap();
        assert!(app.finish(1, b).is_err());
        assert_eq!(state(&app.db.lock().unwrap(), 1).unwrap()[0]["received"], 3);
        app.write(1, b, 3, b"456").unwrap();
        let ready = app.finish(1, b).unwrap();
        {
            let c = app.db.lock().unwrap();
            c.execute("UPDATE users SET quota=1", []).unwrap();
            c.execute("UPDATE uploads SET updated=0", []).unwrap();
            expire(&c, &app.root).unwrap();
        }
        app.run(1, "saveUpload", ready).unwrap();
        assert_eq!(space(&app.db.lock().unwrap(), 1).unwrap(), (1, 6, 0));
    }

    #[test]
    fn crash_after_rename_preserves_ready_bytes_and_save_conflicts_are_retriable() {
        let app = Instance::new();
        let a = app.create(1, 0);
        let first = app.finish(1, a).unwrap();
        app.run(1, "saveUpload", first).unwrap();
        let b = app.create(1, 4);
        app.write(1, b, 0, b"test").unwrap();
        {
            let c = app.db.lock().unwrap();
            let key = token();
            let digest = hex::encode(Sha256::digest(b"test"));
            c.execute("UPDATE uploads SET status='importing' WHERE id=?", [b])
                .unwrap();
            c.execute(
                "UPDATE upload_stages SET candidate=?,digest=? WHERE upload=?",
                params![key, digest, b],
            )
            .unwrap();
            fs::rename(stage(&app.root, b), object_path(&app.root, &key).unwrap()).unwrap();
            recover(&c, &app.root).unwrap();
            recover(&c, &app.root).unwrap();
            assert_eq!(state(&c, 1).unwrap()[0]["status"], "ready");
        }
        let mut data = app.finish(1, b).unwrap();
        assert!(app.run(1, "saveUpload", data.clone()).is_err());
        data["name"] = json!("b.txt");
        data["confirm"] = json!(true);
        app.run(1, "saveUpload", data).unwrap();
        assert_eq!(space(&app.db.lock().unwrap(), 1).unwrap(), (8, 4, 0));
    }

    #[test]
    fn updates_require_the_original_revision_and_explicit_loss_of_history() {
        let app = Instance::new();
        let first = app.create(1, 2);
        app.write(1, first, 0, b"v1").unwrap();
        let saved = app
            .run(1, "saveUpload", app.finish(1, first).unwrap())
            .unwrap();
        let node = num(&saved, "node");
        let plan = json!({"size":2,"target":node,"target_rev":1});
        let second = num(&app.run(1, "createUpload", plan.clone()).unwrap(), "id");
        let late = num(&app.run(1, "createUpload", plan).unwrap(), "id");
        app.write(1, second, 0, b"v2").unwrap();
        app.write(1, late, 0, b"v3").unwrap();
        let mut save = app.finish(1, second).unwrap();
        let stale = app.finish(1, late).unwrap();
        {
            let c = app.db.lock().unwrap();
            c.execute("INSERT INTO settings VALUES('history','false')", [])
                .unwrap();
        }
        assert!(app.run(1, "saveUpload", save.clone()).is_err());
        save["discardHistory"] = json!(true);
        {
            let c = app.db.lock().unwrap();
            c.execute("INSERT INTO shares(uid,version,token,name,expires) SELECT uid,current,'abc',name,? FROM nodes WHERE id=?",
                      params![now()+3600,node]).unwrap();
        }
        assert!(app.run(1, "saveUpload", save.clone()).is_err());
        app.db
            .lock()
            .unwrap()
            .execute("DELETE FROM shares", [])
            .unwrap();
        app.run(1, "saveUpload", save).unwrap();
        assert!(app.run(1, "saveUpload", stale).is_err());
        assert_eq!(space(&app.db.lock().unwrap(), 1).unwrap(), (8, 2, 2));
        assert_eq!(app.count("objects"), 2);
    }

    #[test]
    fn gc_skips_uncommitted_deletes_and_concurrent_finish_cannot_publish_twice() {
        let app = Instance::new();
        let id = app.create(1, 4);
        app.write(1, id, 0, b"data").unwrap();
        std::thread::scope(|scope| {
            let one = scope.spawn(|| app.finish(1, id).unwrap());
            let two = scope.spawn(|| app.finish(1, id).unwrap());
            assert_eq!(one.join().unwrap(), two.join().unwrap());
        });
        let c = app.db.lock().unwrap();
        let tx = c.unchecked_transaction().unwrap();
        command(&tx, &app.root, 1, "cancelUpload", &json!({"id":id,"rev":2})).unwrap();
        gc(&tx, &app.root).unwrap();
        tx.rollback().unwrap();
        assert_eq!(app.count("objects"), 1);
        assert_eq!(space(&c, 1).unwrap(), (8, 0, 4));
    }

    #[test]
    fn changed_directory_must_be_reconfirmed_and_unowned_staging_files_are_preserved() {
        let app = Instance::new();
        app.db
            .lock()
            .unwrap()
            .execute(
                "INSERT INTO nodes(uid,name,folder,modified) VALUES(1,'original',1,0)",
                [],
            )
            .unwrap();
        let id = num(
            &app.run(1, "createUpload", json!({"size":2,"name":"a","parent":1}))
                .unwrap(),
            "id",
        );
        app.db
            .lock()
            .unwrap()
            .execute("UPDATE nodes SET name='changed',rev=2", [])
            .unwrap();
        app.write(1, id, 0, b"ok").unwrap();
        let mut ready = app.finish(1, id).unwrap();
        assert!(app.run(1, "saveUpload", ready.clone()).is_err());
        ready["confirm"] = json!(true);
        ready["parentRev"] = json!(1);
        assert!(app.run(1, "saveUpload", ready.clone()).is_err());
        ready["parentRev"] = json!(2);
        app.run(1, "saveUpload", ready).unwrap();
        let next = app.create(1, 1);
        let unexpected = stage(&app.root, next);
        fs::write(&unexpected, b"unknown").unwrap();
        assert!(app.write(1, next, 0, b"x").is_err());
        app.run(1, "cancelUpload", json!({"id":next,"rev":1}))
            .unwrap();
        assert_eq!(fs::read(unexpected).unwrap(), b"unknown");
    }
}
