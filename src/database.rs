//! Only a new instance runs the schema. Existing instances and unpacked
//! backups must match the same fresh database before any application write.
use crate::core::{err, sync_dir, Result};
use crate::search;
use rusqlite::Connection;
use rusqlite::OpenFlags;
use std::fs;
use std::path::Path;

pub const FILE: &str = "state/drive.sqlite3";
const SCHEMA: &str = concat!(
    include_str!("schema.sql"),
    "\n",
    include_str!("photos.sql"),
    "\n",
    include_str!("jobs.sql"),
    "\n",
    include_str!("remote/schema.sql"),
    "\n",
    include_str!("remote/files.sql")
);

// Old 0.9.0 snapshots have no album intents. An album may disappear while
// bytes are in flight, so only the upload owns this row and its lifetime.
const UPLOAD_ALBUMS: &str = "CREATE TABLE upload_albums(
 upload INTEGER PRIMARY KEY REFERENCES uploads(id) ON DELETE CASCADE,
 album INTEGER NOT NULL CHECK(album>0)
)";

fn configure(db: &Connection) -> Result<()> {
    // Queries that retain derived data must use the same extension rules as
    // the worker. No schema object or trigger depends on this local function.
    use rusqlite::functions::FunctionFlags;
    db.create_scalar_function(
        "is_image",
        1,
        FunctionFlags::SQLITE_UTF8
            | FunctionFlags::SQLITE_DETERMINISTIC
            | FunctionFlags::SQLITE_DIRECTONLY,
        |ctx| Ok(crate::photos::image(&ctx.get::<String>(0)?)),
    )?;
    db.create_scalar_function(
        "index_format",
        1,
        FunctionFlags::SQLITE_UTF8
            | FunctionFlags::SQLITE_DETERMINISTIC
            | FunctionFlags::SQLITE_DIRECTONLY,
        |ctx| Ok(search::format(&ctx.get::<String>(0)?)),
    )?;
    db.execute_batch(
        "PRAGMA trusted_schema=OFF;
         PRAGMA foreign_keys=ON;
         PRAGMA temp_store=MEMORY;
         PRAGMA synchronous=FULL;",
    )?;
    Ok(())
}

pub fn memory() -> Result<Connection> {
    let mut db = Connection::open_in_memory()?;
    configure(&db)?;
    let tx = db.transaction()?;
    tx.execute_batch(SCHEMA)?;
    tx.execute_batch(UPLOAD_ALBUMS)?;
    tx.commit()?;
    Ok(db)
}

fn definitions(db: &Connection) -> Result<Vec<String>> {
    // SQLite stores the defining SQL without IF NOT EXISTS. Compare this
    // directly, including indexes, views and triggers. GLOB treats '_' as
    // a literal in the reserved prefix for SQLite's own objects.
    let mut stmt = db.prepare(
        "SELECT sql FROM sqlite_schema
         WHERE sql IS NOT NULL AND name NOT GLOB 'sqlite_*'
         ORDER BY type,name",
    )?;
    let sql = stmt
        .query_map([], |row| row.get(0))?
        .collect::<rusqlite::Result<_>>()?;
    Ok(sql)
}

pub fn checked(path: &Path, mode: OpenFlags) -> Result<Connection> {
    if !fs::symlink_metadata(path)?.is_file() {
        return err("数据库路径必须是普通文件");
    }
    let db = Connection::open_with_flags(path, mode | OpenFlags::SQLITE_OPEN_NOFOLLOW)?;
    configure(&db)?;
    let mut expected = definitions(&memory()?)?;
    let actual = definitions(&db)?;
    let previous = !actual.iter().any(|sql| sql == UPLOAD_ALBUMS);
    if previous {
        expected.retain(|sql| sql != UPLOAD_ALBUMS);
    }
    if actual != expected {
        return err("数据库结构与本程序不一致，请保留原数据并使用创建它的程序，或在空目录启动");
    }
    let configured: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM photo_settings WHERE id=1)
            AND EXISTS(SELECT 1 FROM ops_jobs WHERE kind='scan')
            AND EXISTS(SELECT 1 FROM ops_jobs WHERE kind='backup')",
        [],
        |r| r.get(0),
    )?;
    if !configured {
        return err("数据库缺少必要设置，请核对原数据及备份");
    }
    if previous && mode.contains(OpenFlags::SQLITE_OPEN_READ_WRITE) {
        db.execute_batch(UPLOAD_ALBUMS)?;
    }
    Ok(db)
}

pub fn open_existing(root: &Path) -> Result<Connection> {
    let db = checked(&root.join(FILE), OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    db.execute_batch("PRAGMA journal_mode=WAL;")?;
    Ok(db)
}

// The instance lock is held. Only the unpublished database and its rollback
// journal can be discarded after an interrupted first start. Inspect all
// directories before changing any of them.
fn initialize(root: &Path, path: &Path) -> Result<()> {
    let temp = path.with_extension("sqlite3.initializing");
    let journal = path.with_extension("sqlite3.initializing-journal");
    let mut interrupted = Vec::new();
    for dir in ["state", "objects", "staging"] {
        for entry in fs::read_dir(root.join(dir))? {
            let entry = entry?;
            let file = entry.path();
            if (file != temp && file != journal) || !entry.file_type()?.is_file() {
                return err("数据库缺失但数据目录中已有文件，请保留现场并核对数据，或在空目录启动");
            }
            interrupted.push(file);
        }
    }
    for file in interrupted {
        fs::remove_file(file)?;
    }
    let db = memory()?;
    fs::File::create_new(&temp)?;
    db.backup(rusqlite::MAIN_DB, &temp, rusqlite::backup::NO_PROGRESS)?;
    fs::rename(temp, path)?;
    sync_dir(&root.join("state"))
}

pub fn open(root: &Path) -> Result<Connection> {
    let path = root.join(FILE);
    if !path.try_exists()? {
        initialize(root, &path)?;
    }
    open_existing(root)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::access;

    #[test]
    fn access_grants_follow_their_generation_and_share() -> Result<()> {
        let mut db = memory()?;
        db.execute_batch(
            "INSERT INTO users(name,password,admin,quota) VALUES('owner','unused',1,1000);
             INSERT INTO sessions VALUES('local',1,123),('remote',1,123);
             INSERT INTO objects VALUES('one','unused',10);
             INSERT INTO nodes(uid,parent,name,current,modified) VALUES(1,0,'a.txt',1,1);
             INSERT INTO versions(node,object,size,created) VALUES(1,'one',10,1);
             INSERT INTO shares(uid,token,expires) VALUES(1,'share',123);
             INSERT INTO share_versions VALUES(1,1,'a.txt',0);
             INSERT INTO local_access VALUES('private-address','first');
             INSERT INTO lan_sessions VALUES('remote','first');
             INSERT INTO lan_shares VALUES(1,'first');",
        )?;
        let tx = db.transaction()?;
        access::close(&tx)?;
        tx.rollback()?;
        assert!(db
            .prepare("SELECT 1 FROM lan_sessions WHERE token='remote'")?
            .exists([])?);
        assert!(db
            .prepare("SELECT 1 FROM lan_shares WHERE share=1")?
            .exists([])?);

        access::close(&db)?;
        db.execute(
            "INSERT INTO local_access VALUES('private-address','second')",
            [],
        )?;
        assert!(!db.prepare("SELECT 1 FROM lan_sessions")?.exists([])?);
        assert!(!db.prepare("SELECT 1 FROM lan_shares")?.exists([])?);
        assert!(db
            .prepare("SELECT 1 FROM sessions WHERE token='local'")?
            .exists([])?);
        assert!(!db
            .prepare("SELECT 1 FROM sessions WHERE token='remote'")?
            .exists([])?);
        let stale = db
            .execute("INSERT INTO lan_shares VALUES(1,'first')", [])
            .unwrap_err();
        assert_eq!(
            stale.sqlite_error_code(),
            Some(rusqlite::ErrorCode::ConstraintViolation)
        );
        db.execute("INSERT INTO lan_shares VALUES(1,'second')", [])?;
        db.execute("DELETE FROM versions WHERE id=1", [])?;
        assert!(!db.prepare("SELECT 1 FROM shares")?.exists([])?);
        assert!(!db.prepare("SELECT 1 FROM lan_shares")?.exists([])?);
        Ok(())
    }
}
