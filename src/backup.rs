//! Offline restore keeps the instance lock and backups in place. Until the
//! final rename, maintenance/restoring/old is a durable rollback journal.
use crate::*;
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipArchive, ZipWriter};

const DB: &str = "state/drive.sqlite3";
const PARTS: [&str; 3] = ["state", "objects", "staging"];

fn zip_error(e: zip::result::ZipError) -> Error {
    eprintln!("Backup ZIP: {e}");
    Error(
        axum::http::StatusCode::CONFLICT,
        "备份包无法读写，请检查空间和备份完整性".into(),
    )
}

fn is_dir(p: &Path) -> Result<bool> {
    match fs::symlink_metadata(p) {
        Ok(m) if m.is_dir() => Ok(true),
        Ok(_) => err("维护目录异常，不能使用链接或普通文件替代目录"),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(e.into()),
    }
}

fn ensure_dir(p: &Path) -> Result<()> {
    if !is_dir(p)? {
        fs::create_dir(p)?;
    }
    Ok(())
}

fn sync_dir(p: &Path) -> Result<()> {
    #[cfg(unix)]
    File::open(p)?.sync_all()?;
    #[cfg(not(unix))]
    let _ = p;
    Ok(())
}

fn file(p: &Path) -> Result<File> {
    if !fs::symlink_metadata(p).is_ok_and(|m| m.is_file()) {
        return err("备份或文件内容不存在，或路径不是普通文件");
    }
    Ok(File::open(p)?)
}

fn key_ok(key: &str) -> bool {
    !key.is_empty()
        && key.len() < 240
        && key
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
}

pub(crate) fn archive_path(root: &Path, name: &str) -> Result<PathBuf> {
    if !name.strip_suffix(".zip").is_some_and(key_ok) {
        return err("请使用备份列表中的完整文件名");
    }
    ensure_dir(&root.join("maintenance"))?;
    ensure_dir(&root.join("backups"))?;
    Ok(root.join("backups").join(name))
}

fn copy_hash(mut src: impl Read, mut dst: impl Write) -> Result<(u64, String)> {
    let mut buf = [0u8; 65536];
    let mut h = Sha256::new();
    let mut size = 0u64;
    loop {
        let len = src.read(&mut buf)?;
        if len == 0 {
            break;
        }
        h.update(&buf[..len]);
        dst.write_all(&buf[..len])?;
        size += len as u64;
    }
    Ok((size, hex::encode(h.finalize())))
}

fn schema(c: &Connection) -> Result<Vec<String>> {
    let mut s=c.prepare("SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY type,name")?;
    let rows = s
        .query_map([], |row| row.get(0))?
        .collect::<rusqlite::Result<_>>()?;
    Ok(rows)
}

fn validate(c: &Connection) -> Result<()> {
    // Reject foreign schemas, including extra triggers, before consulting the
    // snapshot's own tables. Restore only accepts this application's format.
    c.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY; PRAGMA query_only=ON;")?;
    let reference = Connection::open_in_memory()?;
    let (base, search) = SCHEMA.split_once("-- Search v2").unwrap();
    reference.execute_batch(base)?;
    upload::init(&reference)?;
    let actual = schema(c)?;
    if actual != schema(&reference)? {
        let (search, extensions) = search
            .split_once("-- Extensions v3")
            .unwrap_or((search, ""));
        reference.execute_batch(search)?;
        if actual != schema(&reference)? {
            reference.execute_batch(extensions)?;
        }
        if actual != schema(&reference)? {
            return err("备份的数据库结构与本程序不一致，请使用创建备份时的版本");
        }
    }
    if c.query_row("PRAGMA integrity_check", [], |r| r.get::<_, String>(0))? != "ok"
        || c.prepare("PRAGMA foreign_key_check")?.exists([])?
    {
        return err("备份数据库校验未通过");
    }
    let invalid:bool = c.query_row(
        "WITH RECURSIVE reachable(id) AS (
             SELECT id FROM nodes WHERE (parent IN (0,-1) AND trash IS NULL) OR trash=id
             UNION
             SELECT n.id FROM reachable r JOIN nodes p ON p.id=r.id
             JOIN nodes n ON n.parent=p.id AND n.uid=p.uid AND n.trash IS p.trash
             WHERE p.folder=1
         )
         SELECT NOT EXISTS(SELECT 1 FROM users WHERE admin=1 AND disabled=0)
           OR EXISTS(SELECT 1 FROM nodes n LEFT JOIN users u ON u.id=n.uid
                     LEFT JOIN versions v ON v.node=n.id AND v.id=n.current
                     WHERE n.id<=0 OR (n.parent=-1 AND n.folder<>0) OR u.id IS NULL OR (n.folder=0 AND v.id IS NULL)
                     OR (n.folder=1 AND n.current IS NOT NULL) OR n.id NOT IN (SELECT id FROM reachable))
           OR EXISTS(SELECT 1 FROM versions v JOIN objects o ON o.id=v.object WHERE v.size<>o.size)
           OR EXISTS(SELECT 1 FROM uploads u LEFT JOIN objects o ON u.object=o.id
                     WHERE u.status<>'ready' OR o.id IS NULL OR u.size<>o.size OR u.received<>u.size
                     OR NOT EXISTS(SELECT 1 FROM users WHERE id=u.uid))
           OR EXISTS(SELECT 1 FROM sessions) OR EXISTS(SELECT 1 FROM shares)
           OR EXISTS(SELECT 1 FROM actions) OR EXISTS(SELECT 1 FROM upload_parts)
           OR EXISTS(SELECT 1 FROM upload_stages)",
        [],|r|r.get(0))?;
    if invalid {
        return err("备份中存在无效的账号、目录、上传任务或文件引用");
    }
    Ok(())
}

// Settings and completed search indexes belong to the snapshot. Timers,
// verification receipts and authorization to rotate archives belong only
// to the machine that produced them. Never trust these on import either.
fn detach_runtime(c: &Connection) -> Result<()> {
    let present = |name: &str| {
        c.query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?)",
            [name],
            |r| r.get::<_, bool>(0),
        )
    };
    if present("action_failures")? {
        c.execute("DELETE FROM action_failures", [])?;
    }
    if present("local_access")? {
        c.execute("DELETE FROM local_access", [])?;
    }
    if present("recycle_rules")? {
        c.execute("UPDATE recycle_rules SET enabled=0", [])?;
    }
    if present("file_jobs")? {
        c.execute_batch("DELETE FROM file_jobs WHERE kind<>'similar'; UPDATE file_jobs SET state='paused',rev=rev+1 WHERE state='running'; DELETE FROM upload_finish;")?;
    }
    if present("ops_jobs")? {
        c.execute_batch(
            "DELETE FROM ops_verified;
             DELETE FROM ops_archives;
             DELETE FROM ops_reports;
             UPDATE ops_jobs SET mode=CASE WHEN mode='on' THEN 'paused' ELSE mode END,
                 next_run=0,last_run=0,last_ok=1,message='',cursor='',inspected=0,hashed=0;",
        )?;
    }
    Ok(())
}

fn objects(c: &Connection, mut process: impl FnMut(&str, u64, &str) -> Result<()>) -> Result<()> {
    let mut stmt = c.prepare("SELECT id,size,hash FROM objects ORDER BY id")?;
    let mut rows = stmt.query([])?;
    while let Some(row) = rows.next()? {
        let id: String = row.get(0)?;
        let hash: String = row.get(2)?;
        if !key_ok(&id) || hash.len() != 64 || !hash.bytes().all(|x| x.is_ascii_hexdigit()) {
            return err("备份中存在无效内容编号或摘要");
        }
        let Ok(size) = u64::try_from(row.get::<_, i64>(1)?) else {
            return err("备份中的文件大小无效");
        };
        process(&format!("objects/{id}"), size, &hash)?;
    }
    Ok(())
}

fn start(z: &mut ZipWriter<File>, name: &str, size: u64) -> Result<()> {
    let options = SimpleFileOptions::default()
        .compression_method(CompressionMethod::Stored)
        .large_file(size >= u32::MAX as u64)
        .unix_permissions(0o600);
    z.start_file(name, options).map_err(zip_error)?;
    Ok(())
}

fn build(c: &Connection, root: &Path, work: &Path, target: &Path) -> Result<()> {
    let bytes:i64=c.query_row("SELECT coalesce(sum(size),0) FROM objects WHERE EXISTS(SELECT 1 FROM versions WHERE object=objects.id)
                                  OR EXISTS(SELECT 1 FROM uploads WHERE object=objects.id AND status='ready')",[],|r|r.get(0))?;
    room(root, bytes as u64)?;
    let db = work.join("drive.sqlite3");
    c.backup(rusqlite::MAIN_DB, &db, rusqlite::backup::NO_PROGRESS)?;
    let snapshot = Connection::open(&db)?;
    // Preserve content_index in the same SQLite snapshot as the objects,
    // account settings and file versions, including paused search categories.
    // Only unverified transfers and transient session data are excluded.
    snapshot.execute_batch(
        "PRAGMA temp_store=MEMORY; PRAGMA journal_mode=DELETE; PRAGMA secure_delete=ON;
         PRAGMA foreign_keys=ON;
         DELETE FROM sessions; DELETE FROM shares; DELETE FROM actions;
         DELETE FROM upload_stages; DELETE FROM upload_parts;
         DELETE FROM uploads WHERE status<>'ready';
         DELETE FROM objects WHERE NOT EXISTS(SELECT 1 FROM versions WHERE object=objects.id)
                             AND NOT EXISTS(SELECT 1 FROM uploads WHERE object=objects.id);",
    )?;
    detach_runtime(&snapshot)?;
    // Compact directly into our private work directory. With temp_store set to
    // MEMORY a plain VACUUM can stage a database-sized copy in RAM.
    let compact = work.join("packed.sqlite3");
    let Some(destination) = compact.to_str() else {
        return err("备份工作目录路径无法编码");
    };
    snapshot.execute("VACUUM INTO ?1", [destination])?;
    drop(snapshot);
    fs::remove_file(&db)?;
    let snapshot =
        Connection::open_with_flags(&compact, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    validate(&snapshot)?;
    let temp = work.join("archive.part");
    let mut z = ZipWriter::new(File::create_new(&temp)?);
    let db = file(&compact)?;
    start(&mut z, DB, db.metadata()?.len())?;
    let (_, hash) = copy_hash(db, &mut z)?;
    let manifest = json!({"format":"cloud-drive-1","database":hash,"created":now()}).to_string();
    start(&mut z, "manifest.json", manifest.len() as u64)?;
    z.write_all(manifest.as_bytes())?;
    objects(&snapshot, |key, size, hash| {
        let src = file(&root.join(key))?;
        start(&mut z, key, size)?;
        let (bytes, digest) = copy_hash(src, &mut z)?;
        if bytes != size || digest != hash {
            return err("文件内容与登记的长度或摘要不符，未发布备份");
        }
        Ok(())
    })?;
    z.finish().map_err(zip_error)?.sync_all()?;
    fs::rename(temp, target)?;
    sync_dir(&root.join("backups"))
}

/// Caller owns the write lock but has not started a transaction.
pub fn create(c: &Connection, root: &Path, name: &str) -> Result<()> {
    let target = archive_path(root, name)?;
    let published = target.try_exists()?;
    if !is_dir(&root.join("objects"))? {
        return err("内容目录缺失，备份已停止");
    }
    let work = root.join("maintenance/creating-backup");
    if is_dir(&work)? {
        fs::remove_dir_all(&work)?;
    }
    fs::create_dir(&work)?;
    // A previous attempt may have published the ZIP just before a crash.
    // Reuse it only after checking its contents, without replacing it.
    let result = if published {
        fs::create_dir(work.join("state"))
            .map_err(Error::from)
            .and_then(|_| unpack(&target, &work, false))
    } else {
        build(c, root, &work, &target)
    };
    let cleanup = fs::remove_dir_all(&work);
    result?;
    cleanup?;
    Ok(())
}

fn unpack(archive: &Path, next: &Path, write_objects: bool) -> Result<()> {
    let mut z = ZipArchive::new(file(archive)?).map_err(zip_error)?;
    if z.has_overlapping_files().map_err(zip_error)? {
        return err("备份包条目重叠");
    }
    for i in 0..z.len() {
        let entry = z.by_index(i).map_err(zip_error)?;
        let key = entry.name();
        if !(key == DB
            || key == "manifest.json"
            || key.strip_prefix("objects/").is_some_and(key_ok))
            || !entry.is_file()
            || entry.encrypted()
            || entry.name_raw() != key.as_bytes()
            || entry.compression() != CompressionMethod::Stored
            || entry.size() != entry.compressed_size()
        {
            return err("备份包含无效路径、链接或无法识别的条目");
        }
    }
    let manifest: Value = {
        let entry = z.by_name("manifest.json").map_err(zip_error)?;
        if entry.size() > 4096 {
            return err("备份清单过大");
        }
        let Ok(m) = serde_json::from_reader(entry) else {
            return err("备份清单损坏");
        };
        m
    };
    if manifest["format"] != "cloud-drive-1" {
        return err("无法识别此备份格式");
    }
    let path = next.join(DB);
    let db = File::create_new(&path)?;
    let (_, hash) = copy_hash(z.by_name(DB).map_err(zip_error)?, &db)?;
    if hash != txt(&manifest, "database") {
        return err("备份数据库摘要不符，原数据未改变");
    }
    db.sync_all()?;
    drop(db);
    let c = Connection::open_with_flags(path, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    validate(&c)?;
    let mut expected = 2;
    objects(&c, |key, size, hash| {
        // Generate the output path from a validated database key only. No
        // ZIP entry is ever used as a destination path or passed to extract().
        let entry = z.by_name(key).map_err(zip_error)?;
        if entry.size() != size {
            return err("备份中的文件长度不符");
        }
        let (bytes, digest) = if write_objects {
            let out = File::create_new(next.join(key))?;
            let content = copy_hash(entry, &out)?;
            out.sync_all()?;
            content
        } else {
            copy_hash(entry, std::io::sink())?
        };
        if bytes != size || digest != hash {
            return err("文件摘要校验失败，原数据未改变");
        }
        expected += 1;
        Ok(())
    })?;
    if expected != z.len() {
        return err("备份内有清单以外的文件");
    }
    Ok(())
}

// The recovered database is upgraded in an isolated directory. Both a
// rehearsal and a real restore use this exact migration and validation path.
fn prepare_snapshot(next: &Path) -> Result<Connection> {
    let db = Connection::open(next.join(DB))?;
    db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY;")?;
    db.execute_batch(SCHEMA)?;
    upload::init(&db)?;
    detach_runtime(&db)?;
    db.execute_batch("PRAGMA wal_checkpoint(TRUNCATE);")?;
    validate(&db)?;
    live::validate(&db)?;
    Ok(db)
}

pub(crate) fn inspect<T>(
    root: &Path,
    name: &str,
    rehearse: bool,
    inspect: impl FnOnce(&Connection) -> Result<T>,
) -> Result<T> {
    let archive = archive_path(root, name)?;
    let work = root.join("maintenance/inspecting-backup");
    if is_dir(&work)? {
        fs::remove_dir_all(&work)?;
    }
    fs::create_dir(&work)?;
    let result = (|| {
        for key in PARTS {
            fs::create_dir(work.join(key))?;
        }
        unpack(&archive, &work, rehearse)?;
        let db = prepare_snapshot(&work)?;
        if rehearse {
            maintenance::verify(&db, &work)?;
        }
        inspect(&db)
    })();
    // All SQLite, ZIP and object handles have dropped before removal.
    fs::remove_dir_all(work)?;
    result
}

fn relocate(from: &Path, to: &Path, key: &str) -> Result<()> {
    if is_dir(&to.join(key))? {
        return err("恢复目标已存在，已停止以保留原有数据");
    }
    fs::rename(from.join(key), to.join(key))?;
    sync_dir(to)?;
    sync_dir(from)
}

/// Must run with the instance lock, before creating any missing live paths or
/// opening SQLite. Rolling back a second interruption follows the same rules.
pub fn recover(root: &Path) -> Result<()> {
    let maintenance = root.join("maintenance");
    ensure_dir(&maintenance)?;
    for name in ["creating-backup", "inspecting-backup"] {
        let scratch = maintenance.join(name);
        if is_dir(&scratch)? {
            fs::remove_dir_all(scratch)?;
        }
    }
    let work = maintenance.join("restoring");
    if !is_dir(&work)? {
        return Ok(());
    }
    let old = work.join("old");
    let next = work.join("next");
    if is_dir(&old)? {
        for key in PARTS {
            if is_dir(&old.join(key))? {
                if is_dir(&root.join(key))? {
                    if !is_dir(&next)? {
                        return err("恢复日志不完整，已保留现场");
                    }
                    relocate(root, &next, key)?;
                }
                relocate(&old, root, key)?;
            }
        }
        // Do not discard unknown data found alongside old instance directories.
        fs::remove_dir(&old)?;
    }
    if is_dir(&next)? {
        fs::remove_dir_all(next)?;
    }
    fs::remove_dir(work)?;
    sync_dir(&maintenance)
}

fn switch(root: &Path, archive: &Path, work: &Path) -> Result<()> {
    let maintenance = root.join("maintenance");
    let old = work.join("old");
    let next = work.join("next");
    fs::create_dir(&next)?;
    for key in PARTS {
        fs::create_dir(next.join(key))?;
    }
    unpack(archive, &next, true)?;
    drop(prepare_snapshot(&next)?);
    for key in PARTS {
        sync_dir(&next.join(key))?;
    }
    sync_dir(&next)?;
    fs::create_dir(&old)?;
    sync_dir(work)?;
    sync_dir(&maintenance)?;
    for key in PARTS {
        ensure_dir(&root.join(key))?;
        relocate(root, &old, key)?;
        relocate(&next, root, key)?;
    }
    let previous = maintenance.join(format!("previous-{}-{}", now(), token()));
    fs::rename(work, &previous)?;
    eprintln!("原实例目录已保留在 {}", previous.join("old").display());
    if sync_dir(&maintenance).is_err() {
        return err("数据已切换，但尚未确认写入磁盘。请保留旧实例，核对目录和存储状态后再启动");
    }
    Ok(())
}

/// The caller must stop the server and hold the instance lock throughout.
pub fn restore(root: &Path, name: &str) -> Result<()> {
    let archive = archive_path(root, name)?;
    recover(root)?;
    let work = root.join("maintenance/restoring");
    fs::create_dir(&work)?;
    if let Err(e) = switch(root, &archive, &work) {
        if recover(root).is_err() {
            return err("恢复中断，原数据已保留。请检查空间和目录权限后重新启动以继续回退");
        }
        return Err(e);
    }
    Ok(())
}
