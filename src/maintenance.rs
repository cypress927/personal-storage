//! Run under the caller's database lock. Only the caller can commit and run GC.
use crate::core::{err, Result};
use crate::{background, live, upload};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fs;
use std::fs::File;
use std::io::{Read, Seek};
use std::path::Path;

pub(crate) fn check_references(c: &Connection) -> Result<()> {
    let invalid: bool = c.query_row(
        "SELECT EXISTS(
            SELECT 1 FROM versions v LEFT JOIN objects o ON o.id=v.object
            WHERE o.id IS NULL OR v.size<>o.size
         ) OR EXISTS(
            SELECT 1 FROM uploads u LEFT JOIN objects o ON o.id=u.object
            WHERE (u.status='ready' AND (o.id IS NULL OR u.received<>u.size))
               OR (u.object IS NOT NULL AND (o.id IS NULL OR u.size<>o.size))
         ) OR EXISTS(
            SELECT 1 FROM nodes n LEFT JOIN versions v ON n.current=v.id AND n.id=v.node
            WHERE (n.folder=0 AND v.id IS NULL) OR (n.folder=1 AND n.current IS NOT NULL)
         )",
        [],
        |r| r.get(0),
    )?;
    if invalid || c.prepare("PRAGMA foreign_key_check")?.exists([])? {
        return err("文件、版本或上传任务的内容引用有误，请核对备份");
    }
    live::validate(c)
}

pub(crate) fn checked_file(
    root: &Path,
    key: &str,
    size: i64,
    hash: &str,
    buf: &mut [u8],
) -> Result<File> {
    let path = upload::object_path(root, key)?;
    if !fs::symlink_metadata(&path).is_ok_and(|m| m.is_file()) {
        return err(&format!("内容对象 {key} 不存在或路径异常，请核对备份"));
    }
    let mut file = File::open(path)?;
    if size < 0 || file.metadata()?.len() != size as u64 {
        return err(&format!("内容对象 {key} 的大小与记录不符，请核对备份"));
    }
    let mut sha = Sha256::new();
    loop {
        let n = file.read(buf)?;
        if n == 0 {
            break;
        }
        sha.update(&buf[..n]);
    }
    if file.stream_position()? != size as u64 || hex::encode(sha.finalize()) != hash {
        return err(&format!("内容对象 {key} 未通过 SHA-256 校验，请核对备份"));
    }
    file.rewind()?;
    Ok(file)
}

pub fn verify(c: &Connection, root: &Path) -> Result<Value> {
    if c.query_row("PRAGMA integrity_check", [], |r| r.get::<_, String>(0))? != "ok" {
        return err("数据库完整性检查未通过，请核对备份");
    }
    check_references(c)?;
    let mut statement = c.prepare("SELECT id,size,hash FROM objects")?;
    let mut rows = statement.query([])?;
    let mut buf = vec![0; 128 * 1024];
    let mut count = 0_u64;
    while let Some(row) = rows.next()? {
        let key: String = row.get(0)?;
        let hash: String = row.get(2)?;
        checked_file(root, &key, row.get(1)?, &hash, &mut buf)?;
        count += 1;
    }
    Ok(json!({"message":format!(
        "数据库和文件引用检查通过。已核对 {count} 个内容对象的大小和 SHA-256 摘要，全部一致。"
    )}))
}

pub fn consolidate(c: &Connection, root: &Path) -> Result<Value> {
    if c.is_autocommit() {
        return err("整理重复内容需要在事务中执行");
    }
    check_references(c)?;
    // The cursor reads the immutable object table only. Updating references
    // cannot change which candidates the cursor will visit next.
    let mut statement = c.prepare(
        "SELECT o.id,o.size,o.hash FROM objects o
         JOIN (SELECT hash,size FROM objects GROUP BY hash,size HAVING count(*)>1) d
           ON d.hash=o.hash AND d.size=o.size
         ORDER BY o.hash,o.size,o.id",
    )?;
    let mut rows = statement.query([])?;
    let mut referenced = c.prepare(
        "SELECT EXISTS(SELECT 1 FROM versions WHERE object=?1)
             OR EXISTS(SELECT 1 FROM uploads WHERE object=?1 AND status IN ('ready','importing'))",
    )?;
    let mut buf = vec![0; 128 * 1024];
    let mut kept: Option<(String, i64, String, File)> = None;
    let mut merged = 0_u64;
    let mut bytes = 0_u128;
    while let Some(row) = rows.next()? {
        let key: String = row.get(0)?;
        // Never resurrect an unreferenced object that is awaiting collection.
        if !referenced.query_row([&key], |r| r.get::<_, bool>(0))? {
            continue;
        }
        let size: i64 = row.get(1)?;
        let hash: String = row.get(2)?;
        let file = checked_file(root, &key, size, &hash, &mut buf)?;
        if let Some((id, len, digest, source)) = &mut kept {
            if *len == size && *digest == hash {
                if !upload::identical(source, file)? {
                    return err("发现摘要一致但字节不同的内容，已停止整理，所有引用保持不变");
                }
                crate::photos::merge_sources(c, id, &key)?;
                c.execute(
                    "UPDATE versions SET object=? WHERE object=?",
                    params![&*id, key],
                )?;
                c.execute(
                    "UPDATE uploads SET object=? WHERE object=?",
                    params![&*id, key],
                )?;
                // The losing object will be garbage-collected with ON DELETE
                // CASCADE. Transfer index rows for each owner first, including
                // disabled categories, preferring a successful extraction.
                c.execute(
                    "INSERT INTO content_index(uid,object,kind,body,error)
                     SELECT uid,?1,kind,body,error FROM content_index WHERE object=?2
                     ON CONFLICT(uid,object,kind) DO UPDATE SET body=excluded.body,error=''
                     WHERE excluded.error='' AND content_index.error<>''",
                    params![&*id, key],
                )?;
                c.execute("INSERT OR IGNORE INTO ocr_layout(uid,object,layout)
                    SELECT l.uid,?1,l.layout FROM ocr_layout l
                    JOIN content_index src ON src.uid=l.uid AND src.kind='ocr' AND src.object=l.object
                    JOIN content_index dst ON dst.uid=l.uid AND dst.kind='ocr' AND dst.object=?1
                    WHERE l.object=?2 AND src.body=dst.body",params![&*id,key])?;
                c.execute("DELETE FROM content_index WHERE object=?", [&key])?;
                merged += 1;
                bytes += size as u128;
                continue;
            }
        }
        kept = Some((key, size, hash, file));
    }
    let message = if merged == 0 {
        "没有需要合并的重复内容。".to_string()
    } else {
        background::reuse_after_merge(c)?;
        format!("已合并 {merged} 个重复内容对象，预计可回收 {bytes} 字节。文件、版本和个人配额保持不变。")
    };
    Ok(json!({"message":message}))
}
