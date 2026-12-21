//! /api/action has three paths. Session changes own their transaction.
//! Queries and upload finalization use their own consistency checks. All
//! other writes check a receipt, then commit the change and receipt together.
use crate::accounts::{cookie, login, require_admin, user};
use crate::core::{err, num, txt, Result};
use crate::{
    access, accounts, admin, background, backup, cleanup, files, jobs, library, live, operations,
    photos, preferences, records, shares, upload, versions, App,
};
use axum::http::{header, HeaderMap};
use axum::response::{IntoResponse, Response};
use axum::Json;
use rusqlite::Connection;
use serde_json::{json, Value};

pub fn execute(app: &App, h: &HeaderMap, v: &Value) -> Result<Response> {
    let mut c = app.db.lock().unwrap();
    let a = txt(v, "action");
    if matches!(a, "setup" | "login") {
        let (data, cookie) = login(&mut c, v, h)?;
        return Ok(([(header::SET_COOKIE, cookie)], Json(data)).into_response());
    }
    let uid = user(&c, h)?;
    if a.starts_with("remote") {
        crate::remote::authorize(&c, h, uid)?;
    }
    if a == "collPreview" {
        return Ok(Json(versions::command(&c, uid, a, v)?).into_response());
    }
    if a == "purgePreview" {
        return Ok(Json(files::purge_preview(&c, uid, v)?).into_response());
    }
    if a == "logout" {
        c.execute("DELETE FROM sessions WHERE token=?", [cookie(h)])?;
        return Ok((
            [(
                header::SET_COOKIE,
                "drive_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0",
            )],
            Json(json!({"ok":true})),
        )
            .into_response());
    }
    if a == "finishUpload" {
        drop(c);
        return Ok(Json(upload::finish(&app.db, &app.root, uid, num(v, "id"))?).into_response());
    }
    if a == "partList" {
        return Ok(Json(upload::part_list(&c, uid, num(v, "id"))?).into_response());
    }
    // Checking a mounted path can take time. Revalidate authorization and
    // the receipt after releasing the lock. Never trust a client-supplied ID.
    let anchor = if a == "remoteStore" && v["kind"] == "local" {
        if let records::Check::Replay(value) = records::check(&c, uid, v)? {
            return Ok(Json(value).into_response());
        }
        drop(c);
        let id = crate::remote::local_anchor(&app.root, v)?;
        c = app.db.lock().unwrap();
        if user(&c, h)? != uid {
            return err("登录信息已变化，请重试");
        }
        crate::remote::authorize(&c, h, uid)?;
        id
    } else {
        String::new()
    };
    match write(app, &mut c, h, uid, a, v, &anchor) {
        Ok(value) => Ok(Json(value).into_response()),
        Err(problem) => {
            if let Err(log) =
                records::record_failure(&c, uid, a, txt(v, "key"), num(v, "id"), &problem.1)
            {
                eprintln!("无法记录操作失败 {log:?}");
            }
            Err(problem)
        }
    }
}

fn write(
    app: &App,
    c: &mut Connection,
    h: &HeaderMap,
    uid: i64,
    a: &str,
    v: &Value,
    anchor: &str,
) -> Result<Value> {
    let digest = match records::check(c, uid, v)? {
        records::Check::Replay(value) => return Ok(value),
        records::Check::New(digest) => digest,
    };
    if matches!(a, "backup" | "maintenance") {
        require_admin(c, uid)?;
        if a == "backup" {
            let name = format!("{}.zip", txt(v, "key"));
            backup::create(c, &app.root, &name)?;
        } else {
            cleanup(c, &app.root)?;
        }
    }
    if a == "opsRunBackup" {
        operations::prepare_backup(c, &app.root, uid, v)?;
    }
    let tx = c.transaction()?;
    let mut lan_change = None;
    let result = match a {
        op if op.starts_with("remote") => {
            crate::remote::command(&tx, &app.root, uid, op, v, anchor)?
        }
        "lanShare" => access::grant(&tx, uid, v)?,
        "localAccess" => {
            lan_change = Some(access::configure(&tx, h, uid, v)?);
            json!({"ok":true})
        }
        "livePair" => live::pair(&tx, &app.root, uid, v)?,
        "indexPause" | "indexRetry" | "indexLimits" => background::command(&tx, uid, a, v)?,
        "jobResumeUpload" => upload::command(&tx, &app.root, uid, a, v)?,
        op if op.starts_with("job") => jobs::command(&tx, uid, a, v)?,
        op if op.starts_with("photo") => photos::command(&tx, &app.root, uid, a, v)?,
        op if op.starts_with("ops") => operations::command(&tx, &app.root, uid, a, v)?,
        "collShare" => shares::create(&tx, uid, v, true)?,
        "collRevoke" => shares::revoke_all(&tx, uid, v)?,
        "collVersion" | "collClean" => versions::command(&tx, uid, a, v)?,
        "batchRename" | "recycleRule" | "clearTrend" => library::command(&tx, uid, a, v)?,
        "prefs" | "profileData" | "resetPrefs" => preferences::command(&tx, uid, a, v)?,
        "password" => accounts::password(&tx, uid, h, v)?,
        "clearRecords" => records::clear(&tx, uid)?,
        "createUpload" | "saveUpload" | "cancelUpload" | "retryUpload" | "extendUpload"
        | "keepInLibrary" => upload::command(&tx, &app.root, uid, a, v)?,
        "adminSettings" | "addUser" | "editUser" | "deleteUser" | "maintenance" | "consolidate"
        | "verifyObjects" | "backup" | "deleteBackup" | "deletePrevious" | "rebuildIndex"
        | "clearIndex" => admin::command(&tx, &app.root, uid, a, v)?,
        _ => files::interactive(&tx, uid, a, v)?,
    };
    library::complete(&tx, uid, a, v, &result, Some(&digest))?;
    tx.commit()?;
    if let Some(change) = lan_change {
        if app.lan.send(change).is_err() {
            access::close(c)?;
            return err("局域网监听已停止，请重启程序");
        }
    }
    if matches!(
        a,
        "purge"
            | "collClean"
            | "deleteVersion"
            | "cancelUpload"
            | "saveUpload"
            | "deleteUser"
            | "consolidate"
    ) {
        if let Err(e) = upload::gc(c, &app.root) {
            eprintln!("回收待重试 {e:?}");
        }
    }
    Ok(result)
}
