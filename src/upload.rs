//! Upload metadata and user intent. A task reserves logical space, storage
//! verifies bytes, and a separate save creates the visible file or version.
use crate::core::{check_name, err, now, num, space, Db, Result};
use crate::{files, library, photos, search, settings, versions, App};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::path::Path;
use std::sync::Mutex;
use tokio::sync::Notify;

mod storage;
#[cfg(test)]
mod tests;
pub(crate) use storage::{gc, identical, object_path, part, part_list, recover, MAX_PART};

pub(crate) static TRANSFERS: Notify = Notify::const_new();

// One owner for the task row and the public upload list. The object key stays
// inside SQL and is transferred to a version only in the save transaction.
#[derive(serde::Serialize)]
struct Task {
    id: i64,
    name: String,
    parent: i64,
    album: i64,
    size: i64,
    received: i64,
    status: String,
    rev: i64,
    node: i64,
    target: i64,
    target_rev: i64,
    path: String,
    updated: i64,
    error: String,
    #[serde(rename = "autoSave")]
    auto_save: bool,
    #[serde(rename = "resumeHours")]
    resume_hours: i64,
    delegated: bool,
}

impl Task {
    const SELECT: &'static str = "SELECT id,name,parent,size,received,status,rev,coalesce(node,0),
        coalesce(target,0),coalesce(target_rev,0),path,updated,error,auto_save,resume_hours,
        EXISTS(SELECT 1 FROM upload_finish WHERE upload=u.id), coalesce(a.album,0)
        FROM uploads u LEFT JOIN upload_albums a ON a.upload=u.id WHERE uid=?";

    fn read(r: &rusqlite::Row<'_>) -> rusqlite::Result<Self> {
        Ok(Self {
            id: r.get(0)?,
            name: r.get(1)?,
            parent: r.get(2)?,
            size: r.get(3)?,
            received: r.get(4)?,
            status: r.get(5)?,
            rev: r.get(6)?,
            node: r.get(7)?,
            target: r.get(8)?,
            target_rev: r.get(9)?,
            path: r.get(10)?,
            updated: r.get(11)?,
            error: r.get(12)?,
            auto_save: r.get(13)?,
            resume_hours: r.get(14)?,
            delegated: r.get(15)?,
            album: r.get(16)?,
        })
    }

    fn get(c: &Connection, uid: i64, id: i64) -> Result<Self> {
        if c.prepare("SELECT 1 FROM remote_incoming WHERE upload=?")?
            .exists([id])?
        {
            return err("请在外部备份任务中处理这项传输");
        }
        Self::internal(c, uid, id)
    }

    fn internal(c: &Connection, uid: i64, id: i64) -> Result<Self> {
        match c
            .query_row(
                &format!("{} AND id=?", Self::SELECT),
                params![uid, id],
                Self::read,
            )
            .optional()?
        {
            Some(task) => Ok(task),
            None => err("找不到这项上传，请刷新上传空间"),
        }
    }

    fn result(&self) -> Value {
        json!({"id":self.id,"rev":self.rev,"node":self.node,
               "status":self.status,"received":self.received,"error":self.error,"album":self.album})
    }
}

pub fn state(c: &Connection, uid: i64) -> Result<Value> {
    let mut stmt = c.prepare(&format!(
        "{} AND NOT EXISTS(SELECT 1 FROM remote_incoming WHERE upload=u.id) ORDER BY id DESC",
        Task::SELECT
    ))?;
    let rows = stmt.query_map([uid], |r| Task::read(r).map(|task| json!(task)))?;
    Ok(Value::Array(rows.collect::<rusqlite::Result<_>>()?))
}

/// A remote worker has already received and hashed an entire local file.
/// Register the move before renaming, then use the ordinary publication
/// pipeline (including byte comparison, crash recovery and collection).
pub(crate) fn import_local(
    db: &Db,
    root: &Path,
    uid: i64,
    id: i64,
    source: &Path,
    hash: &str,
) -> Result<()> {
    let task = {
        let c = db.lock().unwrap();
        let task = Task::internal(&c, uid, id)?;
        if task.status != "uploading"
            || task.received != 0
            || !c
                .prepare("SELECT 1 FROM remote_incoming WHERE upload=?")?
                .exists([id])?
        {
            return err("外部备份的上传预留已失效，请重试");
        }
        let path = storage::stage(root, id);
        if path.try_exists()? || source.symlink_metadata()?.len() != task.size as u64 {
            return err("暂存内容与预留大小不一致，请重新核对");
        }
        c.execute("INSERT INTO upload_stages(upload) VALUES(?)", [id])?;
        std::fs::rename(source, path)?;
        c.execute(
            "UPDATE uploads SET received=size,status='importing',updated=? WHERE id=?",
            params![now(), id],
        )?;
        task
    };
    // Store::get synced the writable handle before this file was moved.
    let file = std::fs::File::open(storage::stage(root, id))?;
    storage::publish(db, root, &task, file, hash)?;
    storage::clean_stage(&db.lock().unwrap(), root, id)
}

fn delegate(c: &Connection, id: i64) -> Result<()> {
    c.execute("INSERT OR IGNORE INTO upload_finish VALUES(?)", [id])?;
    TRANSFERS.notify_one();
    Ok(())
}

fn directory(c: &Connection, uid: i64, mut parent: i64) -> Result<(String, i64)> {
    if parent == photos::LIBRARY {
        return Ok(("媒体库".to_string(), 0));
    }
    let mut parts = Vec::new();
    let mut parent_rev = 0;
    while parent != 0 {
        if parts.len() >= 1024 {
            return err("目标目录层级异常，请重新选择位置");
        }
        let entry = c
            .query_row(
                "SELECT name,parent,rev FROM nodes WHERE id=? AND uid=? AND trash IS NULL AND folder=1",
                params![parent, uid],
                |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?,r.get::<_, i64>(2)?)),
            )
            .optional()?;
        let Some((name, up, rev)) = entry else {
            return err("原目录已不可用，请重新选择位置");
        };
        if parts.is_empty() {
            parent_rev = rev;
        }
        parts.push(name);
        parent = up;
    }
    parts.reverse();
    Ok((format!("/{}", parts.join("/")), parent_rev))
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

struct Destination {
    target: i64,
    target_rev: i64,
    name: String,
    parent: i64,
    album: i64,
    path: String,
}

// Creation records this intent. Saving resolves it against the live tree
// again, with the same ownership and version checks for both entry points.
fn destination(
    c: &Connection,
    uid: i64,
    v: &Value,
    original: Option<&Task>,
) -> Result<Destination> {
    let target = match v.get("target") {
        None => original.map_or(0, |task| task.target),
        Some(value) => match value.as_i64() {
            Some(id) => id,
            None => return err("请选择有效的目标文件"),
        },
    };
    let (name, parent, target_rev) = if target != 0 {
        let rev = match v.get("target_rev") {
            Some(value) => value.as_i64(),
            None => original
                .filter(|task| task.target == target)
                .map(|task| task.target_rev),
        };
        let Some(rev) = rev else {
            return err("请确认目标文件的当前版本");
        };
        let (name, parent) = target_file(c, uid, target, rev)?;
        (name, parent, rev)
    } else {
        let name = match v.get("name") {
            None => original.map_or("", |task| task.name.as_str()),
            Some(Value::String(name)) => name.as_str(),
            _ => return err("请指定文件名"),
        };
        let parent = match v.get("parent") {
            None => original.map_or(0, |task| task.parent),
            Some(value) => match value.as_i64() {
                Some(id) => id,
                None => return err("请选择目标位置"),
            },
        };
        (name.to_owned(), parent, 0)
    };
    check_name(&name)?;
    let (path, parent_rev) = directory(c, uid, parent)?;
    let album = photos::album_target(c, uid, v, parent, original.map_or(0, |t| t.album))?;
    if let Some(task) = original {
        if v["confirm"] == true {
            if parent > 0 && v["parentRev"].as_i64() != Some(parent_rev) {
                return err("目标目录已变化，请核对位置后重新确认");
            }
        } else if target != task.target
            || target_rev != task.target_rev
            || name != task.name
            || parent != task.parent
            || album != task.album
            || path != task.path
        {
            return err("保存位置、名称或目标版本发生了变化。已上传的内容仍在，请确认后再保存");
        }
    }
    Ok(Destination {
        target,
        target_rev,
        name,
        parent,
        album,
        path,
    })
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
    let Destination {
        target,
        target_rev,
        name,
        parent,
        album,
        path,
    } = destination(c, uid, v, None)?;
    let (status, message) = reservation(c, uid, size)?;
    if v.get("autoSave").is_some_and(|value| !value.is_boolean()) {
        return err("请明确指定上传完成后的保存方式");
    }
    let opts = settings::read(c)?;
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
            v["autoSave"].as_bool().unwrap_or(opts.auto_save),
            opts.resume_hours
        ],
    )?;
    let id = c.last_insert_rowid();
    if album != 0 {
        c.execute("INSERT INTO upload_albums VALUES(?,?)", params![id, album])?;
    }
    // Omitting the policy reserves the task for manual verification and save.
    // Explicit false delegates verification only, e.g. for a Live Photo pair.
    if v["autoSave"].is_boolean() {
        delegate(c, id)?;
    }
    Ok(id)
}

// A saved upload with a missing album needs only a new association. Keep the
// issue on the upload receipt (one per original, even for Live Photos).
pub(crate) fn finish_album(
    c: &Connection,
    uid: i64,
    upload: i64,
    node: i64,
    album: i64,
) -> Result<&'static str> {
    if album == 0 {
        c.execute("DELETE FROM upload_albums WHERE upload=?", [upload])?;
        return Ok("");
    }
    c.execute(
        "INSERT INTO upload_albums VALUES(?,?) ON CONFLICT(upload) DO UPDATE SET album=excluded.album",
        params![upload,album],
    )?;
    if photos::add_uploaded(c, uid, album, node)? {
        return Ok("");
    }
    let issue = "已保存到媒体库，原相册已删除。请重新选择相册，无需再次上传。";
    c.execute(
        "UPDATE uploads SET error=? WHERE id=?",
        params![issue, upload],
    )?;
    Ok(issue)
}

// Adding to an album or moving out of Media completes the outstanding
// decision. Moving the node back later must not revive the old reminder.
pub(crate) fn resolve_album_issues(c: &Connection, uid: i64, nodes: &[i64]) -> Result<()> {
    c.execute(
        "UPDATE uploads SET error='' WHERE uid=? AND status='saved' AND error<>''
          AND id IN (SELECT upload FROM upload_albums)
          AND node IN (SELECT value FROM json_each(?))",
        params![uid, json!(nodes).to_string()],
    )?;
    Ok(())
}

// The caller owns the transaction. Photo registration only reads immutable
// metadata. Failure leaves the already verified upload in its ready state.
fn save(c: &Connection, root: &Path, uid: i64, task: &Task, v: &Value) -> Result<()> {
    if task.status != "ready" {
        return err("这项上传尚未完成校验，无法保存");
    }
    let Destination {
        target,
        target_rev,
        name,
        parent,
        album,
        path,
    } = destination(c, uid, v, Some(task))?;
    let timestamp = now();
    let mut discard = None;
    let node = if target != 0 {
        if !settings::read(c)?.history {
            let old: i64 = c.query_row("SELECT current FROM nodes WHERE id=?", [target], |r| {
                r.get(0)
            })?;
            versions::guard_delete(c, old)?;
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
        "INSERT INTO versions(node,object,size,created)
         SELECT ?,object,size,? FROM uploads WHERE id=?",
        params![node, timestamp, task.id],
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
    if album != 0 || task.album != 0 {
        finish_album(c, uid, task.id, node, album)?;
    }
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
    if a == "keepInLibrary" {
        if task.status != "saved" || task.rev != num(v, "rev") || task.node != num(v, "node") {
            return err("上传记录已变化，请刷新后核对");
        }
        if task.album != 0 && !task.error.is_empty() {
            c.execute("UPDATE uploads SET error='' WHERE id=?", [id])?;
            c.execute("DELETE FROM upload_albums WHERE upload=?", [id])?;
        }
        return Ok(json!({"node":task.node}));
    }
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
        "jobResumeUpload" if task.status == "uploading" => {
            if v["autoSave"].as_bool() != Some(task.auto_save) {
                return err("保存策略已变化，请刷新任务后再继续");
            }
            delegate(c, id)?;
            return Ok(json!({"id":id}));
        }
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

// Bounded stripes serialize duplicate finish requests without keeping a lock
// registry for every upload ever made. Acquire this before the DB lock.
static FINISH: [Mutex<()>; 64] = [const { Mutex::new(()) }; 64];

pub fn finish(db: &Db, root: &Path, uid: i64, id: i64) -> Result<Value> {
    let _finish = FINISH[id as usize % FINISH.len()].lock().unwrap();
    storage::verify(db, root, uid, id)?;

    // A manual save, pairing, cancellation or account disable may have won
    // the race during verification. Re-read the durable state before saving.
    let mut c = db.lock().unwrap();
    let tx = c.transaction()?;
    let task = Task::get(&tx, uid, id)?;
    if !matches!(task.status.as_str(), "ready" | "saved")
        || !tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM users WHERE id=? AND disabled=0)",
            [uid],
            |r| r.get::<_, bool>(0),
        )?
    {
        return err("上传任务已变化，请刷新后确认");
    }
    if !task.delegated {
        return Ok(task.result());
    }

    // Spend the delegation outside the savepoint. A conflict rolls back all
    // file effects but keeps verified bytes and the reason for a manual retry.
    tx.execute("DELETE FROM upload_finish WHERE upload=?", [id])?;
    let auto_save = task.auto_save && task.status == "ready";
    let result = if auto_save {
        let request = json!({"id":id,"rev":task.rev,"key":format!("upload:{id}")});
        tx.execute_batch("SAVEPOINT autosave")?;
        let result = match save(&tx, root, uid, &task, &request) {
            Ok(()) => {
                let saved = Task::get(&tx, uid, id)?.result();
                library::complete(&tx, uid, "saveUpload", &request, &saved, None)?;
                saved
            }
            Err(e) => {
                tx.execute_batch("ROLLBACK TO autosave")?;
                tx.execute("UPDATE uploads SET error=? WHERE id=?", params![e.1, id])?;
                Task::get(&tx, uid, id)?.result()
            }
        };
        tx.execute_batch("RELEASE autosave")?;
        result
    } else {
        task.result()
    };
    tx.commit()?;
    if auto_save && result["status"] == "saved" {
        if let Err(e) = gc(&c, root) {
            eprintln!("待回收上传对象 {e:?}")
        }
    }
    Ok(result)
}

pub(crate) fn transfer(app: &App) -> Result<bool> {
    let next = {
        let c = app.db.lock().unwrap();
        c.query_row(
            "SELECT u.uid,u.id FROM upload_finish f JOIN uploads u ON u.id=f.upload
           JOIN users a ON a.id=u.uid AND a.disabled=0
           WHERE u.status='ready' OR (u.status='uploading' AND u.received=u.size AND u.error='')
           ORDER BY u.id LIMIT 1",
            [],
            |r| Ok((r.get::<_, i64>(0)?, r.get::<_, i64>(1)?)),
        )
        .optional()?
    };
    let Some((uid, id)) = next else {
        return Ok(false);
    };
    if let Err(e) = finish(&app.db, &app.root, uid, id) {
        let c = app.db.lock().unwrap();
        c.execute(
            "UPDATE uploads SET error=? WHERE uid=? AND id=? AND status='uploading' AND error=''",
            params![e.1, uid, id],
        )?;
        return Err(e);
    }
    Ok(true)
}

pub fn expire(c: &Connection, root: &Path) -> Result<()> {
    c.execute(
        "UPDATE uploads SET status='expired',updated=?,rev=rev+1,error='断点已到期，空间已释放'
         WHERE status='uploading' AND received<size AND updated+resume_hours*3600<=?1
            AND NOT EXISTS(SELECT 1 FROM remote_incoming WHERE upload=uploads.id)",
        params![now()],
    )?;
    c.execute(
        "DELETE FROM upload_finish WHERE upload IN
         (SELECT id FROM uploads WHERE status IN ('saved','cancelled','expired'))",
        [],
    )?;
    gc(c, root)
}
