use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::path::Path;

#[derive(Debug)]
pub struct Error(pub StatusCode, pub String);
pub type Result<T> = std::result::Result<T, Error>;
pub type Db = std::sync::Arc<std::sync::Mutex<Connection>>;

impl IntoResponse for Error {
    fn into_response(self) -> Response {
        (self.0, axum::Json(json!({"error":self.1}))).into_response()
    }
}
impl From<rusqlite::Error> for Error {
    fn from(e: rusqlite::Error) -> Self {
        eprintln!("SQLite: {e}");
        let msg = match e.sqlite_error_code() {
            Some(rusqlite::ErrorCode::DiskFull) => "磁盘已满，释放空间后重试",
            Some(rusqlite::ErrorCode::ConstraintViolation) => "名称或操作已存在，请刷新后重新选择",
            _ => "数据库操作未完成，请检查存储状态后重试",
        };
        Self(StatusCode::CONFLICT, msg.into())
    }
}
impl From<std::io::Error> for Error {
    fn from(e: std::io::Error) -> Self {
        eprintln!("I/O: {e}");
        Self(
            StatusCode::INSUFFICIENT_STORAGE,
            "文件读写未完成，请检查可用空间和目录权限后重试".into(),
        )
    }
}
pub fn err<T>(msg: &str) -> Result<T> {
    Err(Error(StatusCode::CONFLICT, msg.into()))
}
pub fn now() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs() as i64
}
pub fn token() -> String {
    let mut b = [0u8; 32];
    getrandom::fill(&mut b).expect("无法读取系统随机数");
    hex::encode(b)
}
pub fn txt<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or_default()
}
pub fn num(v: &Value, k: &str) -> i64 {
    v[k].as_i64().unwrap_or_default()
}
pub fn check_name(s: &str) -> Result<()> {
    if s.is_empty()
        || s.trim() != s
        || s == "."
        || s == ".."
        || s.len() > 255
        || s.chars().any(|c| c.is_control() || "/\\".contains(c))
    {
        return err("名称不能为空、首尾不能有空格，也不能含路径分隔符或控制字符");
    }
    Ok(())
}
/// Persist changes to directory entries on systems supporting directory fsync.
pub fn sync_dir(path: &Path) -> Result<()> {
    #[cfg(unix)]
    std::fs::File::open(path)?.sync_all()?;
    #[cfg(not(unix))]
    let _ = path;
    Ok(())
}
// The filesystem and the account quota are different limits. Check at
// each materialization, after the idempotent replay path has returned.
pub fn room(root: &Path, bytes: u64) -> Result<()> {
    if fs2::available_space(root).is_ok_and(|n| n < bytes.saturating_add(8 * 1024 * 1024)) {
        return Err(Error(
            StatusCode::INSUFFICIENT_STORAGE,
            "本机磁盘空间不足，需为数据库和清理保留 8 MiB。释放磁盘空间后可重试。".into(),
        ));
    }
    Ok(())
}
pub fn space(c: &Connection, uid: i64) -> Result<(i64, i64, i64)> {
    Ok(c.query_row("SELECT quota,
        (SELECT coalesce(sum(size),0) FROM versions v JOIN nodes n ON n.id=v.node WHERE n.uid=?1),
        (SELECT coalesce(sum(size),0) FROM uploads WHERE uid=?1 AND status IN ('uploading','importing','ready'))
        FROM users WHERE id=?1",[uid],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?)))?)
}
