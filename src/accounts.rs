//! Session and account mutations, including the local recovery command.
use crate::access;
use crate::core::{check_name, err, now, num, token, txt, Error, Result};
use argon2::{password_hash::SaltString, Argon2, PasswordHash, PasswordHasher, PasswordVerifier};
use axum::http::{HeaderMap, StatusCode};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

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
    let digest = hex::encode(Sha256::digest(&session));
    tx.execute("DELETE FROM sessions WHERE expires<=?", [now()])?;
    tx.execute(
        "INSERT INTO sessions(token,uid,expires) VALUES(?,?,?)",
        params![digest, uid, now() + 604800],
    )?;
    if let Some(generation) = access::remote(h) {
        tx.execute(
            "INSERT INTO lan_sessions VALUES(?,?)",
            params![digest, generation],
        )?;
    }
    tx.commit()?;
    Ok((
        json!({"ok":true}),
        format!("drive_session={session}; HttpOnly; SameSite=Strict; Path=/; Max-Age=604800"),
    ))
}
pub fn preferences(tx: &Connection, uid: i64, v: &Value) -> Result<Value> {
    if !v["prefs"].is_object() || v["prefs"].to_string().len() > 131072 {
        return err("偏好格式无效");
    }
    let Some(expected) = v.get("previous").filter(|p| p.is_object()) else {
        return err("请先读取当前个人设置");
    };
    let current: String =
        tx.query_row("SELECT prefs FROM users WHERE id=?", [uid], |r| r.get(0))?;
    if serde_json::from_str::<Value>(&current).ok().as_ref() != Some(expected) {
        return err("个人设置已变化，请刷新后重新选择");
    }
    tx.execute(
        "UPDATE users SET prefs=? WHERE id=?",
        params![v["prefs"].to_string(), uid],
    )?;
    Ok(json!({"ok":true}))
}
pub fn password(tx: &Connection, uid: i64, h: &HeaderMap, v: &Value) -> Result<Value> {
    let hash: String =
        tx.query_row("SELECT password FROM users WHERE id=?", [uid], |r| r.get(0))?;
    if !verify(txt(v, "current"), &hash) {
        return err("当前密码不正确");
    }
    tx.execute(
        "UPDATE users SET password=? WHERE id=?",
        params![check_password(txt(v, "password"))?, uid],
    )?;
    tx.execute(
        "DELETE FROM sessions WHERE uid=? AND token<>?",
        params![uid, cookie(h)],
    )?;
    Ok(json!({"ok":true}))
}
pub fn reset_owner(db: &mut Connection) -> Result<()> {
    println!("即将重置站点所有者密码并退出所有者的全部会话。输入 RESET 确认，其余输入取消。");
    let mut line = String::new();
    std::io::stdin().read_line(&mut line)?;
    if line.trim() != "RESET" {
        println!("已取消");
        return Ok(());
    }
    let tx = db.transaction()?;
    let (id, name): (i64, String) =
        tx.query_row("SELECT id,name FROM users WHERE admin=1", [], |r| {
            Ok((r.get(0)?, r.get(1)?))
        })?;
    let password = token()[..24].to_owned();
    tx.execute(
        "UPDATE users SET password=? WHERE id=?",
        params![hash_password(&password)?, id],
    )?;
    tx.execute("DELETE FROM sessions WHERE uid=?", [id])?;
    tx.commit()?;
    println!("已重置 {name} 的密码。新密码为 {password}，请登录后在个人设置中修改。");
    Ok(())
}
