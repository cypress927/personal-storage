//! Command receipts and their history views. A client key is checked before
//! doing work. The receipt and metadata effects share the command transaction.
//! Clearing a user's history must retain replay protection and admin records.
use crate::accounts::{hash_password, verify};
use crate::core::{err, now, num, txt, Error, Result};
use crate::jobs;
use axum::http::StatusCode;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

pub enum Check {
    New(String),
    Replay(Value),
}

fn valid_key(key: &str) -> bool {
    (16..=80).contains(&key.len()) && key.bytes().all(|x| x.is_ascii_alphanumeric() || x == b'-')
}

pub fn check(c: &Connection, uid: i64, v: &Value) -> Result<Check> {
    let key = txt(v, "key");
    if !valid_key(key) {
        return err("缺少有效的操作编号");
    }
    let digest = hex::encode(Sha256::digest(v.to_string()));
    if let Some((original, result)) = c
        .query_row(
            "SELECT digest,result FROM actions WHERE uid=? AND key=?",
            params![uid, key],
            |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)),
        )
        .optional()?
    {
        let matches = if original.starts_with('$') {
            verify(&digest, &original)
        } else {
            digest == original
        };
        if !matches {
            return err("操作编号不可用于其他请求");
        }
        // Never claim success or reapply the operation if the stored result is unreadable.
        let value = serde_json::from_str(&result).map_err(|_| {
            Error(
                StatusCode::CONFLICT,
                "无法读取此前的操作结果，请刷新核对".into(),
            )
        })?;
        return Ok(Check::Replay(value));
    }
    // Keep a replay check without persisting a fast verifier for a password
    // or a short sharing code that appeared in a request.
    let digest = if ["password", "current", "code"]
        .iter()
        .any(|k| !txt(v, k).is_empty())
    {
        hash_password(&digest)?
    } else {
        digest
    };
    Ok(Check::New(digest))
}

// Only the administrator can submit a global index action. Give it a distinct
// history label so a personal pause by the same account remains personal.
fn label<'a>(action: &'a str, v: &Value) -> &'a str {
    match action {
        "clearRecords" => "",
        "indexPause" if v["global"] == true => "siteIndexPause",
        "indexRetry" if v["global"] == true => "siteIndexRetry",
        _ => action,
    }
}

// Server jobs use reserved keys containing ':' and have no client digest.
pub fn save(
    tx: &rusqlite::Transaction<'_>,
    uid: i64,
    a: &str,
    v: &Value,
    result: &Value,
    digest: Option<&str>,
) -> Result<()> {
    let key = txt(v, "key");
    tx.execute(
        "INSERT INTO actions(uid,key,digest,action,result,created) VALUES(?,?,?,?,?,?)",
        params![
            uid,
            key,
            digest.unwrap_or_default(),
            label(a, v),
            result.to_string(),
            now()
        ],
    )?;
    if digest.is_some() {
        tx.execute(
            "DELETE FROM action_failures WHERE uid=? AND key=?",
            params![uid, key],
        )?;
    }
    let id = num(v, "id");
    let node = match a {
        "mkdir" | "mkdirTree" | "copy" => num(result, "id"),
        "saveUpload" | "livePair" => num(result, "node"),
        "move" | "rename" | "tags" | "description" | "favorite" | "trash" | "restore"
        | "restoreVersion" | "deleteVersion" | "collClean" | "collVersion" => id,
        _ => 0,
    };
    if node > 0 {
        tx.execute(
            "INSERT INTO action_nodes SELECT uid,?,id,name FROM nodes WHERE uid=? AND id=?",
            params![key, uid, node],
        )?;
    }
    Ok(())
}

// Store only the classification, a validated object reference and the
// application error. Never persist request bodies or credentials for retry.
pub fn record_failure(
    c: &Connection,
    uid: i64,
    a: &str,
    key: &str,
    node: i64,
    message: &str,
) -> Result<()> {
    let file = matches!(
        a,
        "move"
            | "copy"
            | "rename"
            | "trash"
            | "restore"
            | "purge"
            | "collVersion"
            | "collClean"
            | "deleteVersion"
            | "restoreVersion"
    );
    if !valid_key(key)
        || !(file
            || matches!(
                a,
                "mkdir"
                    | "mkdirTree"
                    | "ensurePaths"
                    | "batchRename"
                    | "backup"
                    | "maintenance"
                    | "verifyObjects"
                    | "opsCompare"
                    | "opsRehearse"
                    | "opsRunBackup"
                    | "opsRunScan"
                    | "opsUpgradeCheck"
            ))
    {
        return Ok(());
    }
    c.execute(
        "INSERT OR REPLACE INTO action_failures(uid,key,action,node,message,created)
        SELECT ?1,?2,?3,(SELECT id FROM nodes WHERE id=?4 AND uid=?1 AND ?5),?6,?7
        WHERE NOT EXISTS(SELECT 1 FROM actions WHERE uid=?1 AND key=?2)",
        params![uid, key, a, node, file, message, now()],
    )?;
    Ok(())
}

// Reading and clearing must use exactly the same scope. Only static SQL is
// interpolated here. Request data always goes through query parameters.
const UNDOABLE: &str = "action IN ('move','rename','batchRename')";
const ADMIN: &str = "action LIKE 'ops%' OR action IN (
    'localAccess','adminSettings','editUser','addUser','deleteUser','backup',
    'deleteBackup','deletePrevious','maintenance','consolidate','verifyObjects',
    'clearIndex','rebuildIndex','photoSettings','photoClear','photoRebuild',
    'siteIndexPause','siteIndexRetry','indexLimits')";

pub fn admin_logs(c: &Connection) -> Result<Vec<Value>> {
    let mut logs = c.prepare(&format!(
        "SELECT action,name,created FROM actions a JOIN users u ON a.uid=u.id
         WHERE {ADMIN} ORDER BY a.rowid DESC LIMIT 50"
    ))?;
    let rows = logs.query_map([], |r| {
        Ok(json!({
            "action":r.get::<_,String>(0)?,
            "name":r.get::<_,String>(1)?,
            "created":r.get::<_,i64>(2)?
        }))
    })?;
    Ok(rows.collect::<rusqlite::Result<Vec<_>>>()?)
}

pub fn clear(tx: &rusqlite::Transaction<'_>, uid: i64) -> Result<Value> {
    jobs::clear_records(tx, uid)?;
    tx.execute("DELETE FROM action_nodes WHERE uid=?", [uid])?;
    tx.execute("DELETE FROM action_failures WHERE uid=?", [uid])?;
    tx.execute(
        &format!(
            "UPDATE actions SET action='',result=CASE WHEN {UNDOABLE}
         THEN '{{}}' ELSE result END WHERE uid=? AND NOT ({ADMIN})"
        ),
        [uid],
    )?;
    tx.execute(
        "DELETE FROM uploads WHERE uid=? AND status IN ('cancelled','expired','saved')",
        [uid],
    )?;
    Ok(json!({"ok":true}))
}

pub fn cutoff() -> i64 {
    now() - 30 * 86400
}

pub fn expire(c: &Connection) -> Result<()> {
    let before = cutoff();
    c.execute("DELETE FROM action_failures WHERE created<?", [before])?;
    c.execute("DELETE FROM actions WHERE created<?", [before])?;
    c.execute(
        "DELETE FROM uploads WHERE status IN ('cancelled','expired','saved') AND updated<?",
        [before],
    )?;
    Ok(())
}

pub fn annotate(c: &Connection, uid: i64, data: &mut Value) -> Result<()> {
    let mut failed = c.prepare(
        "SELECT action,node,message,created FROM action_failures
         WHERE uid=? ORDER BY created DESC LIMIT 100",
    )?;
    let failures = failed.query_map([uid], |r| {
        Ok(json!({
            "action":r.get::<_,String>(0)?,
            "node":r.get::<_,Option<i64>>(1)?,
            "message":r.get::<_,String>(2)?,
            "created":r.get::<_,i64>(3)?
        }))
    })?;
    data["failures"] = Value::Array(failures.collect::<rusqlite::Result<Vec<_>>>()?);

    // Return only fields used by this view. Full results can include private
    // share tokens. Only move and rename receipts contain undo instructions.
    let mut history = c.prepare(&format!(
        "SELECT action, created, result, n.node, n.name, {UNDOABLE}
         FROM actions a LEFT JOIN action_nodes n USING(uid,key)
         WHERE a.uid=? AND created>=? AND action NOT IN ('prefs','profileData','','photoIndex')
           AND action NOT LIKE '%Upload' ORDER BY a.rowid DESC LIMIT 500"
    ))?;
    let records = history.query_map(params![uid, cutoff()], |r| {
        let result = serde_json::from_str::<Value>(&r.get::<_, String>(2)?);
        let (summary, undoable) = match result {
            Ok(value) => (value, r.get::<_, bool>(5)?),
            Err(_) => (
                json!({"ok":false,"message":"操作结果无法读取，请核对当前状态"}),
                false,
            ),
        };
        Ok(json!({
            "action":r.get::<_,String>(0)?,"created":r.get::<_,i64>(1)?,
            "node":r.get::<_,Option<i64>>(3)?,"name":r.get::<_,Option<String>>(4)?,
            "count":summary["count"].as_i64(),"message":summary["message"].as_str(),
            "success":summary["ok"].as_bool().unwrap_or(true),
            "undo":undoable.then_some(&summary)
        }))
    })?;
    data["records"] = Value::Array(records.collect::<rusqlite::Result<Vec<_>>>()?);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{core::token, database};

    #[test]
    fn clearing_history_preserves_replay_and_separates_accounts() -> Result<()> {
        let mut c = database::memory()?;
        let request = json!({"action":"share","key":token(),"id":1});
        let response = json!({"token":"private-token"});
        let Check::New(digest) = check(&c, 1, &request)? else {
            panic!("unexpected replay")
        };
        let tx = c.transaction()?;
        save(&tx, 1, "share", &request, &response, Some(&digest))?;
        tx.commit()?;

        let mut snapshot = json!({});
        annotate(&c, 1, &mut snapshot)?;
        assert_eq!(snapshot["records"][0]["action"], "share");
        assert!(!snapshot.to_string().contains("private-token"));
        let tx = c.transaction()?;
        clear(&tx, 1)?;
        tx.commit()?;
        annotate(&c, 1, &mut snapshot)?;
        assert_eq!(snapshot["records"], json!([]));
        assert!(matches!(check(&c, 1, &request)?, Check::Replay(v) if v == response));
        assert!(matches!(check(&c, 2, &request)?, Check::New(_)));
        let mut changed = request;
        changed["id"] = 2.into();
        assert!(check(&c, 1, &changed).is_err());
        Ok(())
    }

    #[test]
    fn damaged_receipt_is_not_replayed_or_reported_as_success() -> Result<()> {
        let c = database::memory()?;
        let request = json!({"action":"rename","key":token()});
        let Check::New(digest) = check(&c, 1, &request)? else {
            panic!("unexpected replay")
        };
        c.execute(
            "INSERT INTO actions VALUES(1,?,?,'rename','invalid',?)",
            params![txt(&request, "key"), digest, now()],
        )?;
        assert!(check(&c, 1, &request).is_err());
        let mut snapshot = json!({});
        annotate(&c, 1, &mut snapshot)?;
        let record = &snapshot["records"][0];
        assert_eq!(record["success"], false);
        assert!(record["undo"].is_null());
        Ok(())
    }
}
