//! The service serializes actions and timer ticks under the database lock.
//! Checksums are receipts for immutable objects, never a source of file data.
use crate::accounts::require_admin;
use crate::core::{err, now, num, token, txt, Result};
use crate::{backup, maintenance, upload};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::io::Read;
use std::path::Path;
use std::time::UNIX_EPOCH;

const BATCH_BYTES: i64 = 64 * 1024 * 1024;
const MAX_AGE: i64 = 7 * 86400;

pub fn state(c: &Connection, _: &Path) -> Result<Value> {
    let mut state = json!({"version":env!("CARGO_PKG_VERSION"),"reports":{}});
    for kind in ["scan", "backup"] {
        state[kind]=c.query_row(
            "SELECT mode,hours,keep,rev,next_run,last_run,last_ok,message,cursor<>'',inspected,hashed
             FROM ops_jobs WHERE kind=?", [kind], |r| Ok(json!({
                "mode":r.get::<_,String>(0)?,"hours":r.get::<_,i64>(1)?,"keep":r.get::<_,i64>(2)?,
                "rev":r.get::<_,i64>(3)?,"next":r.get::<_,i64>(4)?,"last":r.get::<_,i64>(5)?,
                "ok":r.get::<_,bool>(6)?,"message":r.get::<_,String>(7)?,
                "pending":r.get::<_,bool>(8)?,"inspected":r.get::<_,i64>(9)?,"hashed":r.get::<_,i64>(10)?
            })))?;
    }
    let mut reports = c.prepare("SELECT kind,created,result FROM ops_reports")?;
    let mut rows = reports.query([])?;
    while let Some(row) = rows.next()? {
        let k: String = row.get(0)?;
        let result: String = row.get(2)?;
        state["reports"][k] = json!({"created":row.get::<_,i64>(1)?,
            "result":serde_json::from_str::<Value>(&result).unwrap_or(Value::Null)});
    }
    let names = c
        .prepare("SELECT name FROM ops_archives WHERE digest<>'' ORDER BY seq DESC")?
        .query_map([], |r| r.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    state["archives"] = json!(names);
    state["objects"] = json!(count(c, "SELECT count(*) FROM objects")?);
    state["verified"] = json!(count(c, "SELECT count(*) FROM ops_verified")?);
    Ok(state)
}

fn count(c: &Connection, sql: &str) -> Result<i64> {
    Ok(c.query_row(sql, [], |r| r.get(0))?)
}

fn schedule(c: &Connection, v: &Value) -> Result<Value> {
    let mode = txt(v, "mode");
    let kind = txt(v, "kind");
    let hours = num(v, "hours");
    let keep = if kind == "backup" { num(v, "keep") } else { 7 };
    if !matches!(kind, "backup" | "scan")
        || !matches!(mode, "on" | "off" | "paused")
        || !(1..=8760).contains(&hours)
        || !(1..=100).contains(&keep)
    {
        return err("请核对计划状态、周期间隔与保留数量");
    }
    let next = if mode == "on" {
        now() + hours * 3600
    } else {
        0
    };
    if c.execute(
        "UPDATE ops_jobs SET mode=?1,hours=?2,keep=?3,rev=rev+1,
       next_run=CASE WHEN ?1='on' AND cursor<>'' THEN ?4 ELSE ?5 END,
       cursor=CASE WHEN ?1='off' THEN '' ELSE cursor END
       WHERE kind=?6 AND rev=?7",
        params![mode, hours, keep, now() + 60, next, kind, num(v, "rev")],
    )? != 1
    {
        return err("维护计划已变更，请刷新后重新核对");
    }
    if kind == "scan" && mode == "off" {
        c.execute("DELETE FROM ops_verified", [])?;
    }
    Ok(json!({"message":"计划已保存，已有文件和备份保持原样。"}))
}

fn finish(c: &Connection, kind: &str, success: bool, message: &str) -> Result<()> {
    let at = now();
    c.execute("UPDATE ops_jobs SET last_run=?1,last_ok=?2,message=?3,
        next_run=CASE WHEN mode<>'on' THEN 0 WHEN cursor<>'' AND ?2 THEN ?1+60 ELSE ?1+3600*hours END
        WHERE kind=?4",params![at,success,message,kind])?;
    Ok(())
}

fn modified(path: &Path, size: i64) -> Result<i64> {
    let m = fs::symlink_metadata(path)?;
    if !m.is_file() || size < 0 || m.len() != size as u64 {
        return err("发现异常路径或内容长度不一致，请核对存储和备份");
    }
    Ok(m.modified()?
        .duration_since(UNIX_EPOCH)
        .ok()
        .and_then(|d| i64::try_from(d.as_nanos()).ok())
        .unwrap_or_default())
}

// Inspect one bounded group in object ID order. A file never spans two
// transactions. The cursor advances only with the corresponding receipts.
fn scan(c: &Connection, root: &Path) -> Result<Value> {
    let (mut cursor, mut inspected, mut hashed): (String, i64, i64) = c.query_row(
        "SELECT cursor,inspected,hashed FROM ops_jobs WHERE kind='scan'",
        [],
        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
    )?;
    if cursor.is_empty() {
        maintenance::check_references(c)?;
        inspected = 0;
        hashed = 0;
    }
    let rows = c
        .prepare(
            "SELECT o.id,o.hash,o.size,v.modified,v.checked FROM objects o
        LEFT JOIN ops_verified v ON v.object=o.id AND v.hash=o.hash
        WHERE o.id>? ORDER BY o.id LIMIT 64",
        )?
        .query_map([&cursor], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, i64>(2)?,
                r.get::<_, Option<i64>>(3)?,
                r.get::<_, Option<i64>>(4)?,
            ))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let mut bytes = 0i64;
    let mut buf = vec![0u8; 128 * 1024];
    let at = now();
    for (key, hash, size, old, verified) in rows {
        let path = upload::object_path(root, &key)?;
        let stamp = modified(&path, size)?;
        let fresh = stamp > 0
            && old == Some(stamp)
            && verified.is_some_and(|t| t <= at && t > at - MAX_AGE);
        if !fresh {
            if bytes > 0 && bytes.saturating_add(size) > BATCH_BYTES {
                break;
            }
            maintenance::checked_file(root, &key, size, &hash, &mut buf)?;
            if modified(&path, size)? != stamp {
                return err("文件在校验期间发生了变化，请重试");
            }
            c.execute(
                "INSERT OR REPLACE INTO ops_verified VALUES(?,?,?,?)",
                params![key, hash, stamp, at],
            )?;
            bytes += size;
            hashed += 1;
        }
        inspected += 1;
        cursor = key;
    }
    let pending: bool = c.query_row(
        "SELECT EXISTS(SELECT 1 FROM objects WHERE id>?)",
        [&cursor],
        |r| r.get(0),
    )?;
    if !pending {
        cursor.clear()
    }
    c.execute(
        "UPDATE ops_jobs SET cursor=?,inspected=?,hashed=? WHERE kind='scan'",
        params![cursor, inspected, hashed],
    )?;
    let message = format!(
        "{}，已检查 {inspected} 个对象，其中 {hashed} 个重新计算了摘要。",
        if pending {
            "本批已通过，还有待检查的对象"
        } else {
            "本轮巡检已通过"
        }
    );
    finish(c, "scan", true, &message)?;
    Ok(json!({"message":message,"inspected":inspected,"hashed":hashed,"pending":pending}))
}

fn archive_digest(path: &Path) -> Result<String> {
    if !fs::symlink_metadata(path)?.is_file() {
        return err("备份文件路径异常");
    }
    let mut sha = Sha256::new();
    let mut src = fs::File::open(path)?;
    let mut buf = vec![0; 128 * 1024];
    loop {
        let len = src.read(&mut buf)?;
        if len == 0 {
            break;
        }
        sha.update(&buf[..len]);
    }
    Ok(hex::encode(sha.finalize()))
}

fn check_revision(c: &Connection, v: &Value) -> Result<()> {
    let rev = count(c, "SELECT rev FROM ops_jobs WHERE kind='backup'")?;
    if v["rev"].as_i64() != Some(rev) {
        return err("备份保留规则已变化，请先刷新核对");
    }
    Ok(())
}

// Reserve a random, private archive name before publication. A retry of the
// same request reuses it. No user-supplied filename enters the rotation list.
fn publish(c: &Connection, root: &Path, request: &str) -> Result<()> {
    if !c.is_autocommit() {
        return err("需要先提交当前操作再创建备份");
    }
    let previous = c
        .query_row(
            "SELECT name,digest FROM ops_archives WHERE request=?",
            [request],
            |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)),
        )
        .optional()?;
    let (name, digest) = match previous {
        Some(pair) => pair,
        None => {
            let name = format!("plan-{}.zip", token());
            if backup::archive_path(root, &name)?.try_exists()? {
                return err("备份名称已存在，请重试");
            }
            c.execute(
                "INSERT INTO ops_archives(request,name,digest,created) VALUES(?,?,'',?)",
                params![request, name, now()],
            )?;
            (name, String::new())
        }
    };
    let path = backup::archive_path(root, &name)?;
    if !digest.is_empty() {
        if archive_digest(&path)? != digest {
            return err("计划备份已被替换，请核对现有副本");
        }
        return Ok(());
    }
    backup::create(c, root, &name)?;
    let digest = archive_digest(&path)?;
    c.execute(
        "UPDATE ops_archives SET digest=? WHERE request=?",
        params![digest, request],
    )?;
    Ok(())
}

pub fn prepare_backup(c: &Connection, root: &Path, uid: i64, v: &Value) -> Result<()> {
    require_admin(c, uid)?;
    check_revision(c, v)?;
    let result = publish(c, root, txt(v, "key"));
    if let Err(e) = &result {
        finish(c, "backup", false, &e.1)?
    }
    result
}

// Rotation happens after publication. Missing copies stop counting. A file
// replaced at a known path loses its registration and is never deleted.
fn rotate(c: &Connection, root: &Path, request: &str) -> Result<Value> {
    let keep = count(c, "SELECT keep FROM ops_jobs WHERE kind='backup'")?;
    let rows=c.prepare("SELECT name,digest FROM ops_archives WHERE digest<>'' ORDER BY (request=?) DESC,seq DESC")?
        .query_map([request],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?)))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let current: String = c.query_row(
        "SELECT name FROM ops_archives WHERE request=? AND digest<>''",
        [request],
        |r| r.get(0),
    )?;
    let mut retained = 0;
    let mut deleted = 0;
    let mut detached = 0;
    for (name, digest) in rows {
        let path = backup::archive_path(root, &name)?;
        if path.try_exists()? {
            if retained < keep {
                retained += 1;
                continue;
            }
            if name.starts_with("plan-") && name.len() == 73 && archive_digest(&path)? == digest {
                fs::remove_file(path)?;
                deleted += 1;
            } else {
                detached += 1;
            }
        }
        c.execute("DELETE FROM ops_archives WHERE name=?", [name])?;
    }
    let message=format!("计划备份已完成，保留 {retained} 份，按规则清理 {deleted} 份。另有 {detached} 份内容已变化，已保留并移出计划。");
    finish(c, "backup", true, &message)?;
    Ok(json!({"name":current,"message":message}))
}

// A comparison never returns file names, account names or content. Identify
// records by owner + node ID and keep only a compact signature per file.
struct Inventory {
    files: HashMap<(i64, i64), [u8; 32]>,
    summary: Value,
}

fn inventory(c: &Connection) -> Result<Inventory> {
    let mut files = HashMap::new();
    let mut statement = c.prepare(
        "SELECT n.uid,n.id,json_array(n.parent,n.name,n.tags,n.fav,n.trash,n.current,o.hash,d.body,
         (SELECT json_array(p.edited_taken,p.edited_lat,p.edited_lng,p.edited_place,l.name,
           (SELECT json_group_array(json_array(a.id,a.name,a.position,a.cover) ORDER BY a.id)
            FROM photo_members m JOIN photo_albums a ON m.album=a.id WHERE m.node=n.id))
          FROM photo_data p LEFT JOIN live_pairs l ON l.photo=p.node WHERE p.node=n.id),
         (SELECT json_group_array(json_array(f.id,f.time,f.box,f.ignored,t.id,t.name,t.hidden,t.cover) ORDER BY f.id)
            FROM media_current mc JOIN photo_faces f ON mc.source=f.source LEFT JOIN photo_people t ON t.id=f.person
            WHERE mc.node=n.id AND f.manual=1),
         (SELECT json_group_array(json_array(h.id,content.hash,h.created,m.note,m.keep) ORDER BY h.id)
          FROM versions h JOIN objects content ON content.id=h.object
          LEFT JOIN version_notes m ON m.version=h.id WHERE h.node=n.id))
       FROM nodes n JOIN versions v ON n.current=v.id JOIN objects o ON o.id=v.object
       LEFT JOIN descriptions d ON d.node=n.id WHERE n.folder=0",
    )?;
    let mut rows = statement.query([])?;
    while let Some(row) = rows.next()? {
        let value: String = row.get(2)?;
        files.insert(
            (row.get(0)?, row.get(1)?),
            Sha256::digest(value.as_bytes()).into(),
        );
    }
    let summary = json!({
        "accounts":count(c,"SELECT count(*) FROM users")?,
        "folders":count(c,"SELECT count(*) FROM nodes WHERE folder=1")?,
        "files":count(c,"SELECT count(*) FROM nodes WHERE folder=0 AND trash IS NULL")?,
        "trash":count(c,"SELECT count(*) FROM nodes WHERE folder=0 AND trash IS NOT NULL")?,
        "versions":count(c,"SELECT count(*) FROM versions WHERE id NOT IN (SELECT version FROM live_pairs)")?,
        "photos":count(c,"SELECT count(*) FROM photo_data")?,
        "live":count(c,"SELECT count(*) FROM live_pairs")?,
        "albums":count(c,"SELECT count(*) FROM photo_albums")?,
        "photoIndex":count(c,"SELECT count(*) FROM photo_analysis")?,
        "ready":count(c,"SELECT count(*) FROM uploads WHERE status='ready'")?,
        "index":count(c,"SELECT count(*) FROM content_index")?,
        "bytes":count(c,"SELECT coalesce(sum(size),0) FROM objects")?
    });
    Ok(Inventory { files, summary })
}

fn compare(c: &Connection, root: &Path, action: &str, v: &Value) -> Result<Value> {
    let name = txt(v, "name");
    let other = if action == "opsCompare" {
        txt(v, "other")
    } else {
        ""
    };
    if name.is_empty() || name == other {
        return err("请选择备份和不同的对照来源");
    }
    let identity = if other.is_empty() {
        "当前网盘"
    } else {
        other
    };
    let baseline = if other.is_empty() {
        inventory(c)?
    } else {
        backup::inspect(root, other, false, inventory)?
    };
    let rehearse = action != "opsCompare";
    let snapshot = backup::inspect(root, name, rehearse, inventory)?;
    let mut changed = 0;
    let mut same = 0;
    for (k, d) in &baseline.files {
        if let Some(copy) = snapshot.files.get(k) {
            if copy == d {
                same += 1
            } else {
                changed += 1
            }
        }
    }
    let before_only = baseline.files.len() - same - changed;
    let after_only = snapshot.files.len() - same - changed;
    let message=match action{
        "opsUpgradeCheck"=>{
            maintenance::check_references(c)?;
            if c.query_row("PRAGMA integrity_check",[],|r|r.get::<_,String>(0))?!="ok"{
                return err("当前数据库校验失败，暂缓升级并检查存储")
            }
            if changed+before_only+after_only>0 || snapshot.summary!=baseline.summary{
                "备份可在当前版本恢复，但与在线数据存在差异。升级前请新建备份并重新检查。"
            }else{
                "当前数据库与引用检查通过，所选备份可由当前程序恢复。请保留原目录，用目标版本在副本上另行验证。"
            }
        },
        "opsRehearse"=>"已在独立副本中还原数据库及全部内容，并重新核对引用与摘要。演练副本已清理，在线实例未切换。",
        _=>"备份校验通过，已比较两侧的文件与占用。"
    };
    let result = json!({"message":message,"name":name,"baseline":identity,"before":baseline.summary,
        "after":snapshot.summary,"beforeOnly":before_only,"afterOnly":after_only,
        "changed":changed,"same":same});
    c.execute(
        "INSERT OR REPLACE INTO ops_reports VALUES(?,?,?)",
        params![action, now(), result.to_string()],
    )?;
    Ok(result)
}

fn health(c: &Connection, root: &Path) -> Result<Value> {
    let mut schedules = json!({});
    let mut query = c.prepare("SELECT kind,mode,hours,last_run,last_ok,next_run FROM ops_jobs")?;
    let mut rows = query.query([])?;
    while let Some(row) = rows.next()? {
        let name: String = row.get(0)?;
        schedules[name] = json!({"mode":row.get::<_,String>(1)?,"hours":row.get::<_,i64>(2)?,
        "last":row.get::<_,i64>(3)?,"ok":row.get::<_,bool>(4)?,"next":row.get::<_,i64>(5)?});
    }
    let physical = count(c, "SELECT coalesce(sum(size),0) FROM objects")?;
    let logical=count(c,"SELECT (SELECT coalesce(sum(size),0) FROM versions)+(SELECT coalesce(sum(size),0) FROM uploads WHERE status='ready')")?;
    let report = json!({
        "version":env!("CARGO_PKG_VERSION"),"generatedUnixSeconds":now(),
        "databaseOk":c.query_row("PRAGMA quick_check",[],|r|r.get::<_,String>(0))?=="ok",
        "referencesOk":maintenance::check_references(c).is_ok(),
        "accounts":count(c,"SELECT count(*) FROM users")?,
        "currentFiles":count(c,"SELECT count(*) FROM nodes WHERE folder=0 AND trash IS NULL")?,
        "unresolvedUploads":count(c,"SELECT count(*) FROM uploads WHERE status IN ('uploading','importing','waiting','ready')")?,
        "diskFreeBytes":fs2::available_space(root).ok(),"logicalBytes":logical,"objectBytes":physical,"dedupSavedBytes":(logical-physical).max(0),
        "objects":count(c,"SELECT count(*) FROM objects")?,
        "verificationReceipts":count(c,"SELECT count(*) FROM ops_verified")?,
        "schedules":schedules
    });
    Ok(json!({"message":"已生成健康报告。","report":report}))
}

pub fn command(c: &Connection, root: &Path, uid: i64, a: &str, v: &Value) -> Result<Value> {
    require_admin(c, uid)?;
    match a {
        "opsSchedule" => schedule(c, v),
        "opsRunScan" => scan(c, root),
        "opsRunBackup" => {
            check_revision(c, v)?;
            rotate(c, root, txt(v, "key"))
        }
        "opsCompare" | "opsRehearse" | "opsUpgradeCheck" => compare(c, root, a, v),
        "opsHealth" => health(c, root),
        _ => err("未知的维护任务"),
    }
}

// A missed interval runs once after restart, never a backlog. A failed
// batch leaves its cursor unchanged. Other kinds keep their own deadlines.
pub fn tick(c: &Connection, root: &Path) -> Result<()> {
    if !c.is_autocommit() {
        return err("维护计划需要独立事务");
    }
    c.execute(
        "DELETE FROM ops_archives WHERE digest='' AND created<?",
        [now() - 86400],
    )?;
    for kind in ["scan", "backup"] {
        let due = c
            .query_row(
                "SELECT rev,next_run FROM ops_jobs WHERE kind=? AND mode='on' AND next_run<=?",
                params![kind, now()],
                |r| Ok((r.get::<_, i64>(0)?, r.get::<_, i64>(1)?)),
            )
            .optional()?;
        let Some((rev, deadline)) = due else { continue };
        let request = format!("schedule:{kind}:{rev}:{deadline}");
        let run = (|| -> Result<()> {
            if kind == "backup" {
                publish(c, root, &request)?
            }
            let tx = c.unchecked_transaction()?;
            if kind == "backup" {
                rotate(&tx, root, &request)?;
            } else {
                scan(&tx, root)?;
            }
            tx.commit()?;
            Ok(())
        })();
        if let Err(e) = run {
            finish(c, kind, false, &e.1)?;
        }
        let label = if kind == "backup" {
            "opsScheduledBackup"
        } else {
            "opsScheduledScan"
        };
        c.execute(
            "INSERT OR IGNORE INTO actions(uid,key,digest,action,result,created)
           SELECT u.id,?,'',?,json_object('ok',j.last_ok,'message',j.message),j.last_run
           FROM users u CROSS JOIN ops_jobs j WHERE u.admin=1 AND j.kind=?",
            params![request, label, kind],
        )?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{database, settings};
    use std::path::PathBuf;

    struct Scratch(PathBuf);
    impl Scratch {
        fn new() -> Self {
            let path = Path::new(env!("CARGO_MANIFEST_DIR"))
                .join(".work/tmp")
                .join(token());
            for dir in ["objects", "staging", "maintenance", "backups", "state"] {
                fs::create_dir_all(path.join(dir)).unwrap();
            }
            Self(path)
        }
    }
    impl Drop for Scratch {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).unwrap()
        }
    }
    fn db() -> Result<Connection> {
        let c = database::memory()?;
        c.execute(
            "INSERT INTO users(name,password,admin,quota) VALUES('owner','test',1,1000)",
            [],
        )?;
        Ok(c)
    }

    #[test]
    fn inspection_receipts_are_bounded_restartable_and_expire() -> Result<()> {
        let tmp = Scratch::new();
        let c = db()?;
        for i in 0..65 {
            let id = format!("key-{i:02}");
            fs::write(tmp.0.join("objects").join(&id), b"abc")?;
            c.execute(
                "INSERT INTO objects VALUES(?,?,3)",
                params![id, hex::encode(Sha256::digest(b"abc"))],
            )?;
        }
        schedule(&c, &json!({"kind":"scan","mode":"on","hours":3,"rev":1}))?;
        c.execute("UPDATE ops_jobs SET next_run=0 WHERE kind='scan'", [])?;
        tick(&c, &tmp.0)?;
        let first = state(&c, &tmp.0)?;
        assert_eq!(first["scan"]["pending"], true);
        assert_eq!(first["verified"], 64);
        schedule(
            &c,
            &json!({"kind":"scan","mode":"paused","hours":3,"rev":2}),
        )?;
        tick(&c, &tmp.0)?;
        assert_eq!(state(&c, &tmp.0)?["verified"], 64);
        assert_eq!(scan(&c, &tmp.0)?["hashed"], 65);
        assert_eq!(scan(&c, &tmp.0)?["hashed"], 0);
        c.execute(
            "UPDATE ops_verified SET checked=0 WHERE object='key-64'",
            [],
        )?;
        assert_eq!(scan(&c, &tmp.0)?["hashed"], 1);
        fs::write(tmp.0.join("objects/key-00"), b"bad")?;
        c.execute(
            "UPDATE ops_verified SET checked=0 WHERE object='key-00'",
            [],
        )?;
        schedule(&c, &json!({"kind":"scan","mode":"on","hours":3,"rev":3}))?;
        c.execute("UPDATE ops_jobs SET next_run=0 WHERE kind='scan'", [])?;
        tick(&c, &tmp.0)?;
        assert_eq!(state(&c, &tmp.0)?["scan"]["ok"], false);
        schedule(&c, &json!({"kind":"scan","mode":"off","hours":3,"rev":4}))?;
        assert_eq!(state(&c, &tmp.0)?["verified"], 0);
        Ok(())
    }

    #[test]
    fn due_backup_runs_once_preserves_manual_and_detaches_replacements() -> Result<()> {
        let tmp = Scratch::new();
        let c = db()?;
        let folder = tmp.0.join("backups");
        backup::create(&c, &tmp.0, "manual.zip")?;
        schedule(
            &c,
            &json!({"kind":"backup","mode":"on","hours":24,"keep":1,"rev":1}),
        )?;
        for round in 1..=3 {
            c.execute(
                "UPDATE ops_jobs SET next_run=? WHERE kind='backup'",
                [round],
            )?;
            tick(&c, &tmp.0)?;
            let current = state(&c, &tmp.0)?;
            assert_eq!(current["backup"]["ok"], true, "{current}");
            assert_eq!(current["archives"].as_array().unwrap().len(), 1);
            let name = current["archives"][0].as_str().unwrap();
            let path = folder.join(name);
            assert!(path.is_file());
            tick(&c, &tmp.0)?;
            assert_eq!(current["archives"], state(&c, &tmp.0)?["archives"]);
            if round == 1 {
                fs::write(path, b"replacement")?;
            }
        }
        assert!(folder.join("manual.zip").is_file());
        assert_eq!(fs::read_dir(&folder)?.count(), 3);
        assert!(fs::read_dir(&folder)?
            .any(|entry| fs::read(entry.unwrap().path()).unwrap() == b"replacement"));
        Ok(())
    }

    #[test]
    fn rehearsal_keeps_disabled_indexes_without_touching_live_data() -> Result<()> {
        let tmp = Scratch::new();
        let c = db()?;
        let key = "test-obj";
        fs::write(tmp.0.join("objects").join(key), b"xyz")?;
        c.execute(
            "INSERT INTO objects VALUES(?,?,3)",
            params![key, hex::encode(Sha256::digest(b"xyz"))],
        )?;
        c.execute_batch(
            "INSERT INTO nodes(uid,parent,name,current,modified) VALUES(1,0,'pic.png',1,1);
             INSERT INTO versions(node,object,size,created) VALUES(1,'test-obj',3,1);
             INSERT INTO settings VALUES('ocr','false');
             INSERT INTO content_index VALUES(1,'test-obj','ocr','新图片','');
             INSERT INTO ocr_layout(uid,object,layout) VALUES(1,'test-obj','[]');",
        )?;
        backup::create(&c, &tmp.0, "current.zip")?;
        c.execute("DELETE FROM content_index", [])?;
        backup::inspect(&tmp.0, "current.zip", true, |copy| {
            assert!(!settings::read(copy)?.ocr);
            assert_eq!(count(copy, "SELECT count(*) FROM ocr_layout")?, 1);
            assert_eq!(inventory(copy)?.summary["index"], 1);
            Ok(())
        })?;
        assert_eq!(count(&c, "SELECT count(*) FROM ocr_layout")?, 0);
        assert!(!tmp.0.join("maintenance/inspecting-backup").exists());
        assert_eq!(fs::read(tmp.0.join("objects").join(key))?, b"xyz");
        Ok(())
    }

    #[test]
    fn incomplete_database_is_neither_repaired_nor_published() -> Result<()> {
        let tmp = Scratch::new();
        let c = db()?;
        c.execute("DROP TABLE index_control", [])?;
        assert!(backup::create(&c, &tmp.0, "incomplete.zip").is_err());
        assert!(!tmp.0.join("backups/incomplete.zip").exists());
        assert!(!tmp.0.join("maintenance/creating-backup").exists());
        assert_eq!(
            count(
                &c,
                "SELECT count(*) FROM sqlite_schema WHERE name='index_control'"
            )?,
            0
        );
        Ok(())
    }
}
