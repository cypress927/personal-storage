//! Links only own access policy. The manifest owns all version identities,
//! frozen names and presentation order, including Live Photo companions.
use crate::accounts::hash_password;
use crate::core::{err, now, num, token, txt, Result};
use crate::{files, photos, settings};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::collections::HashSet;

pub fn list_links(c: &Connection, uid: i64) -> Result<Vec<Value>> {
    let shares = c.prepare(
        "SELECT s.id,x.version,s.token,x.name,s.paused,s.expires,s.code<>'',n.id,n.rev
         FROM shares s JOIN share_versions x ON x.share=s.id AND x.position=0 JOIN versions v ON v.id=x.version JOIN nodes n ON n.id=v.node
         WHERE s.uid=?1 AND n.uid=?1 AND n.trash IS NULL ORDER BY s.id DESC"
    )?.query_map([uid], |r| Ok(json!({
        "id":r.get::<_,i64>(0)?, "version":r.get::<_,i64>(1)?, "token":r.get::<_,String>(2)?,
        "name":r.get::<_,String>(3)?, "paused":r.get::<_,bool>(4)?,
        "expires":r.get::<_,i64>(5)?, "protected":r.get::<_,bool>(6)?,
        "node":r.get::<_,i64>(7)?, "rev":r.get::<_,i64>(8)?
    })))?.collect::<rusqlite::Result<Vec<_>>>()?;
    Ok(shares)
}
pub fn state(c: &Connection, uid: i64) -> Result<Value> {
    let mut query = c.prepare(
        "SELECT x.share,v.id,n.id,x.name,v.size
        FROM share_versions x JOIN shares s ON s.id=x.share
        JOIN versions v ON v.id=x.version JOIN nodes n ON n.id=v.node
        WHERE n.uid=?1 AND s.uid=?1 AND n.trash IS NULL
        ORDER BY x.share,x.position",
    )?;
    let entries = query
        .query_map([uid], |r| {
            Ok(json!({
                "share":r.get::<_,i64>(0)?,"version":r.get::<_,i64>(1)?,
                "node":r.get::<_,i64>(2)?,"name":r.get::<_,String>(3)?,"size":r.get::<_,i64>(4)?
            }))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    Ok(json!({"entries":entries}))
}

fn list(v: &Value) -> Result<&[Value]> {
    match v["items"].as_array() {
        Some(items) if (1..=1000).contains(&items.len()) => Ok(items),
        _ => err("请一次选择 1 至 1000 项"),
    }
}

pub fn create(c: &Connection, uid: i64, v: &Value, multiple: bool) -> Result<Value> {
    let entries = if multiple {
        list(v)?
    } else {
        std::slice::from_ref(v)
    };
    let days = if v.get("days").is_some() {
        num(v, "days")
    } else {
        settings::read(c)?.share_days
    };
    if !(1..=3650).contains(&days) {
        return err("分享有效期应为 1 至 3650 天");
    }
    if v.get("code").is_some() && !v["code"].is_string() {
        return err("访问码格式无效");
    }
    let code = txt(v, "code");
    if code.len() > 128 || code.chars().any(char::is_control) {
        return err("访问码不能超过 128 字节或包含控制字符");
    }
    let hash = if code.is_empty() {
        String::new()
    } else {
        hash_password(code)?
    };
    let secret = token();
    let expires = now() + days * 86400;

    // The surrounding transaction rolls back the entire link on any conflict.
    c.execute(
        "INSERT INTO shares(uid,token,code,expires) VALUES(?,?,?,?)",
        params![uid, secret, hash, expires],
    )?;
    let link = c.last_insert_rowid();
    let mut seen = HashSet::new();
    let mut position = 0i64;
    let mut file = c.prepare(
        "SELECT n.name,n.current,n.parent FROM nodes n
         WHERE n.uid=? AND n.id=? AND n.rev=? AND n.folder=0 AND n.trash IS NULL",
    )?;
    let mut member = c.prepare(
        "INSERT INTO share_versions(share,version,name,position)
         SELECT ?,id,?,? FROM versions WHERE node=? AND id=?",
    )?;
    let mut companion = c.prepare(
        "INSERT INTO share_versions(share,version,name,position)
         SELECT ?,version,name,? FROM live_pairs WHERE photo=?",
    )?;
    for item in entries {
        let id = num(item, "id");
        if !seen.insert(id) {
            return err("每个文件只能选择一个版本");
        }
        let Some((name, current, parent)) = file
            .query_row(params![uid, id, num(item, "rev")], |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, i64>(1)?,
                    row.get::<_, i64>(2)?,
                ))
            })
            .optional()?
        else {
            return err("文件已变化或不可用，请刷新并重新核对版本");
        };
        let version = if item.get("version").is_none() && !multiple {
            current
        } else {
            num(item, "version")
        };
        if parent == photos::LIBRARY && version != current {
            return err("实况照片必须成组分享");
        }
        if member.execute(params![link, name, position, id, version])? != 1 {
            return err("版本不属于该文件，请重新选择");
        }
        position += 1;
        if parent == photos::LIBRARY {
            position += companion.execute(params![link, position, id])? as i64;
        }
    }
    touch_members(c, uid, &[link])?;
    Ok(json!({"id":link,"token":secret,"expires":expires}))
}

fn touch_members(c: &Connection, uid: i64, links: &[i64]) -> Result<Vec<(i64, i64)>> {
    let mut q = c.prepare(
        "SELECT DISTINCT v.node FROM share_versions x JOIN versions v ON v.id=x.version
         JOIN nodes n ON n.id=v.node WHERE n.uid=? AND n.trash IS NULL
         AND x.share IN (SELECT value FROM json_each(?))",
    )?;
    let changed = q
        .query_map(params![uid, json!(links).to_string()], |r| r.get(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    files::touch_revisions(c, uid, &changed, 0)
}

fn revoke(c: &Connection, uid: i64, links: &[i64]) -> Result<Vec<(i64, i64)>> {
    if links.is_empty() {
        return Ok(vec![]);
    }
    let changed = touch_members(c, uid, links)?;
    c.execute(
        "DELETE FROM shares WHERE uid=? AND id IN (SELECT value FROM json_each(?))",
        params![uid, json!(links).to_string()],
    )?;
    Ok(changed)
}

/// Trashing one member revokes the entire link. Other folders can be
/// affected too, so their confirmations must become stale as well.
pub fn revoke_trashed(c: &Connection, uid: i64, root: i64) -> Result<Vec<(i64, i64)>> {
    let mut q = c.prepare(
        "SELECT DISTINCT x.share FROM share_versions x
        JOIN versions v ON v.id=x.version JOIN nodes n ON n.id=v.node
        WHERE n.uid=? AND n.trash=?",
    )?;
    let links = q
        .query_map(params![uid, root], |r| r.get(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    revoke(c, uid, &links)
}

pub fn update(c: &Connection, uid: i64, a: &str, v: &Value) -> Result<Value> {
    let id = num(v, "id");
    let row = c
        .query_row(
            "SELECT n.rev,s.paused,s.expires FROM shares s JOIN share_versions x ON x.share=s.id AND x.position=0
         JOIN versions ver ON x.version=ver.id JOIN nodes n ON n.id=ver.node
         WHERE n.uid=?1 AND s.uid=?1 AND s.id=?2 AND n.trash IS NULL",
            params![uid, id],
            |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, bool>(1)?,
                    r.get::<_, i64>(2)?,
                ))
            },
        )
        .optional()?;
    let Some((rev, paused, expires)) = row else {
        return err("链接已撤销或不存在，请刷新分享管理");
    };
    if v["rev"].as_i64() != Some(rev) {
        return err("分享状态已变化，请刷新后重新确认");
    }
    if a == "revokeShare" {
        revoke(c, uid, &[id])?;
    } else {
        let Some(value) = v["value"].as_bool() else {
            return err("请选择暂停或恢复分享");
        };
        if expires <= now() {
            return err("分享链接已过期，请新建链接");
        }
        if paused == value {
            return Ok(json!({"id":id,"unchanged":true}));
        }
        c.execute(
            "UPDATE shares SET paused=?1 WHERE uid=?2 AND id=?3",
            params![value, uid, id],
        )?;
        touch_members(c, uid, &[id])?;
    }
    Ok(json!({"id":id}))
}

pub fn revoke_all(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    // Validate against a single snapshot. Several links can share a file.
    let mut ids = HashSet::new();
    for item in list(v)? {
        let id = num(item, "id");
        if !c.query_row("SELECT EXISTS(SELECT 1 FROM shares s JOIN share_versions x ON x.share=s.id AND x.position=0 JOIN versions v ON v.id=x.version
              JOIN nodes n ON n.id=v.node WHERE s.id=?1 AND s.uid=?2 AND n.uid=?2 AND n.rev=?3 AND n.trash IS NULL)",
              params![id,uid,num(item,"rev")], |r|r.get::<_,bool>(0))?{
            return err("分享列表已变化，未撤销任何链接。请刷新并核对");
        }
        ids.insert(id);
    }
    let ids = Vec::from_iter(ids);
    revoke(c, uid, &ids)?;
    Ok(json!({"count":ids.len()}))
}
