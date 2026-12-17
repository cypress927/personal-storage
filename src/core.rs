use super::*;
use argon2::{password_hash::SaltString, Argon2, PasswordHash, PasswordHasher, PasswordVerifier};
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};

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
pub fn hash_password(s: &str) -> Result<String> {
    let salt = SaltString::encode_b64(&token().as_bytes()[..24]).unwrap();
    Argon2::default()
        .hash_password(s.as_bytes(), &salt)
        .map(|v| v.to_string())
        .map_err(|_| Error(StatusCode::INTERNAL_SERVER_ERROR, "无法加密密码".into()))
}
pub fn check_password(s: &str) -> Result<String> {
    if !(8..=128).contains(&s.chars().count()) {
        return err("密码长度应为 8 到 128 个字符");
    }
    hash_password(s)
}
pub fn verify(s: &str, hash: &str) -> bool {
    PasswordHash::new(hash)
        .map(|p| Argon2::default().verify_password(s.as_bytes(), &p).is_ok())
        .unwrap_or(false)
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
pub fn setting(c: &Connection, key: &str, default: &str) -> Result<String> {
    Ok(
        c.query_row("SELECT value FROM settings WHERE key=?", [key], |r| {
            r.get(0)
        })
        .optional()?
        .unwrap_or_else(|| default.into()),
    )
}
pub fn settings(c: &Connection) -> Result<Value> {
    Ok(
        json!({"autoSave":setting(c,"autoSave","true")?=="true","dedup":setting(c,"dedup","true")?=="true",
        "history":setting(c,"history","true")?=="true","shareDays":setting(c,"shareDays","7")?.parse::<i64>().unwrap_or(7),
        "documents":setting(c,"documents","true")?=="true","ocr":setting(c,"ocr","true")?=="true",
        "resumeHours":setting(c,"resumeHours","24")?.parse::<i64>().unwrap_or(24)}),
    )
}
pub fn cookie(h: &HeaderMap) -> String {
    let raw = h
        .get("cookie")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("")
        .split(';')
        .find_map(|p| p.trim().strip_prefix("drive_session="))
        .unwrap_or("");
    hex::encode(Sha256::digest(raw.as_bytes()))
}
pub fn user(c: &Connection, h: &HeaderMap) -> Result<i64> {
    access::check_session(c, h)?;
    let uid: i64=c.query_row("SELECT uid FROM sessions s JOIN users u ON u.id=s.uid WHERE s.token=? AND s.expires>? AND u.disabled=0",
        params![cookie(h),now()],|r|r.get(0)).optional()?.ok_or_else(||Error(StatusCode::UNAUTHORIZED,"请登录后继续".into()))?;
    // Tabs share a cookie. Never apply an old tab's edits to a new account.
    if let Some(expected) = h.get("x-drive-user") {
        if expected.as_bytes() != uid.to_string().as_bytes() {
            return err("登录账号已变化，请刷新页面后继续");
        }
    }
    Ok(uid)
}
pub fn is_admin(c: &Connection, uid: i64) -> Result<bool> {
    Ok(c.query_row("SELECT admin FROM users WHERE id=?", [uid], |r| r.get(0))?)
}
pub fn require_admin(c: &Connection, uid: i64) -> Result<()> {
    if !is_admin(c, uid)? {
        return err("仅管理员可以执行此操作");
    }
    Ok(())
}
pub fn login(c: &mut Connection, v: &Value, h: &HeaderMap) -> Result<(Value, String)> {
    let name = txt(v, "name");
    let pass = txt(v, "password");
    let tx = c.transaction()?;
    let uid = if txt(v, "action") == "setup" {
        if tx.query_row("SELECT count(*) FROM users", [], |r| r.get::<_, i64>(0))? != 0 {
            return err("已完成初始化，请登录");
        }
        check_name(name)?;
        tx.execute(
            "INSERT INTO users(name,password,admin,quota) VALUES(?,?,1,?)",
            params![
                name,
                check_password(pass)?,
                if num(v, "quota") > 0 {
                    num(v, "quota").min(9000000000000000)
                } else {
                    50000000000
                }
            ],
        )?;
        tx.last_insert_rowid()
    } else {
        let row = tx
            .query_row(
                "SELECT id,password FROM users WHERE name=? AND disabled=0",
                [name],
                |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)),
            )
            .optional()?;
        match row {
            Some((id, hash)) if verify(pass, &hash) => id,
            _ => return err("账号或密码不正确，或账号已停用"),
        }
    };
    let session = token();
    tx.execute("DELETE FROM sessions WHERE expires<=?", [now()])?;
    tx.execute(
        "INSERT INTO sessions(token,uid,expires) VALUES(?,?,?)",
        params![hex::encode(Sha256::digest(&session)), uid, now() + 604800],
    )?;
    if let Some(generation) = access::remote(h) {
        tx.execute(
            "INSERT INTO lan_sessions VALUES(?,?)",
            params![hex::encode(Sha256::digest(&session)), generation],
        )?;
    }
    tx.commit()?;
    Ok((
        json!({"ok":true}),
        format!("drive_session={session}; HttpOnly; SameSite=Strict; Path=/; Max-Age=604800"),
    ))
}
pub fn snapshot(c: &Connection, root: &Path, h: &HeaderMap) -> Result<Value> {
    let Ok(uid) = user(c, h) else {
        return Ok(
            json!({"setup":!c.query_row("SELECT EXISTS(SELECT 1 FROM users)",[],|r|r.get::<_,bool>(0))?}),
        );
    };
    let (name, admin, prefs): (String, bool, String) = c.query_row(
        "SELECT name,admin,prefs FROM users WHERE id=?",
        [uid],
        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
    )?;
    let (quota, used, reserved) = space(c, uid)?;
    let mut data = files::state(c, uid)?;
    data["user"] = json!({"id":uid,"name":name,"admin":admin,"quota":quota,"used":used,"reserved":reserved,
        "prefs":serde_json::from_str::<Value>(&prefs).unwrap_or(json!({}))});
    data["uploads"] = upload::state(c, uid)?;
    data["settings"] = settings(c)?;
    search::annotate(c, uid, &mut data)?;
    library::annotate(c, uid, &mut data)?;
    access::annotate(c, h, uid, &mut data)?;
    photos::annotate(c, uid, &mut data)?;
    background::annotate(c, uid, &mut data)?;
    live::annotate(c, uid, &mut data)?;
    data["collections"] = collections::state(c, uid)?;
    let mut s=c.prepare("SELECT action,created,CASE WHEN action IN ('move','rename','batchRename') THEN result END,n.node,n.name,json_extract(result,'$.count'),json_extract(result,'$.message'),json_extract(result,'$.ok')
      FROM actions a LEFT JOIN action_nodes n USING(uid,key) WHERE a.uid=? AND created>=? AND action NOT IN ('prefs','','photoIndex') AND action NOT LIKE '%Upload'
      ORDER BY a.rowid DESC LIMIT 500")?;
    data["records"] = Value::Array(
        s.query_map(params![uid, now() - 30 * 86400], |r| {
            let undo = r
                .get::<_, Option<String>>(2)?
                .and_then(|s| serde_json::from_str::<Value>(&s).ok());
            Ok(json!({"action":r.get::<_,String>(0)?,"created":r.get::<_,i64>(1)?,"undo":undo,"node":r.get::<_,Option<i64>>(3)?,"name":r.get::<_,Option<String>>(4)?,"count":r.get::<_,Option<i64>>(5)?,"message":r.get::<_,Option<String>>(6)?,"success":r.get::<_,Option<bool>>(7)?.unwrap_or(true)}))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?,
    );
    if admin {
        data["admin"] = admin::state(c, root)?;
        data["admin"]["ops"] = operations::state(c, root)?;
    }
    Ok(data)
}
