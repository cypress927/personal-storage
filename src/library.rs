//! Operations over file metadata. All writes share the command transaction.
use crate::*;
use std::collections::{HashMap, HashSet};

pub fn annotate(c: &Connection, uid: i64, data: &mut Value) -> Result<()> {
    let hashes = c
        .prepare(
            "SELECT v.id,o.hash FROM nodes n JOIN versions v ON n.current=v.id
        JOIN objects o ON v.object=o.id WHERE n.uid=?",
        )?
        .query_map([uid], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)))?
        .collect::<rusqlite::Result<HashMap<_, _>>>()?;
    for file in data["nodes"].as_array_mut().unwrap() {
        if let Some(hash) = hashes.get(&num(file, "current")) {
            file["hash"] = json!(hash);
        }
    }
    for (key, photo) in [("rule", false), ("photoRule", true)] {
        data[key]=c.query_row("SELECT enabled,days,rev,last_run FROM recycle_rules WHERE uid=? AND photos=?",params![uid,photo],|r|Ok(json!({
        "enabled":r.get::<_,bool>(0)?,"days":r.get::<_,i64>(1)?,"rev":r.get::<_,i64>(2)?,"last":r.get::<_,i64>(3)?
    }))).optional()?.unwrap_or(json!({"enabled":false,"days":30,"rev":0}));
        let mut q=c.prepare("SELECT n.id FROM nodes n JOIN recycle_items i ON i.node=n.id WHERE n.uid=? AND (n.parent=-1)=? AND n.trash=n.id")?;
        data[key]["items"] = json!(q
            .query_map(params![uid, photo], |r| r.get::<_, i64>(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?);
    }
    let mut q =
        c.prepare("SELECT day,used,reserved,quota FROM capacity WHERE uid=? ORDER BY day")?;
    data["trend"]=Value::Array(q.query_map([uid],|r|Ok(json!({
        "ts":r.get::<_,i64>(0)?*86400,"used":r.get::<_,i64>(1)?,"reserved":r.get::<_,i64>(2)?,"quota":r.get::<_,i64>(3)?
    })))?.collect::<rusqlite::Result<Vec<_>>>()?);
    Ok(())
}

fn rename(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let Some(items) = v["items"]
        .as_array()
        .filter(|a| !a.is_empty() && a.len() <= 5000)
    else {
        return err("请选择 1 到 5000 项");
    };
    let mut ids = HashSet::new();
    let mut names = HashSet::new();
    let mut updates = Vec::new();
    for f in items {
        let id = num(f, "id");
        let name = txt(f, "name");
        check_name(name)?;
        let Some((parent, old)) = c
            .query_row(
                "SELECT parent,name FROM nodes WHERE id=? AND uid=? AND rev=? AND trash IS NULL",
                params![id, uid, num(f, "rev")],
                |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)),
            )
            .optional()?
        else {
            return err("清单已变化，请重新预览");
        };
        if parent == -1 {
            photos::check_rename(&old, name)?;
        }
        if !ids.insert(id) || (parent != -1 && !names.insert((parent, name))) {
            return err("同一目录的目标名称重复，请修改后重试");
        }
        if old != name {
            updates.push((id, name, old));
        }
    }
    // Free every original name before assigning the new ones, including cycles.
    // The temporary names are impossible to create through the normal name API.
    let changed: Vec<_> = updates.iter().map(|item| item.0).collect();
    for id in &changed {
        c.execute("UPDATE nodes SET name=char(1)||id WHERE id=?", [id])?;
    }
    for (id, name, _) in &updates {
        c.execute(
            "UPDATE nodes SET name=?,modified=? WHERE id=?",
            params![name, now(), id],
        )?;
    }
    files::touch_revisions(c, uid, &changed, 0)?;
    let mut undo = Vec::new();
    for (id, _, old) in &updates {
        let rev: i64 = c.query_row("SELECT rev FROM nodes WHERE id=?", [id], |r| r.get(0))?;
        undo.push(json!({"id":id,"name":old,"rev":rev}));
    }
    Ok(json!({"count":updates.len(),"items":undo}))
}

fn ensure_paths(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let parent = num(v, "parent");
    if parent!=0 && !c.query_row("SELECT EXISTS(SELECT 1 FROM nodes WHERE uid=? AND id=? AND rev=? AND folder=1 AND trash IS NULL)",
        params![uid,parent,num(v,"parentRev")],|r|r.get::<_,bool>(0))?{return err("目标位置已变化，请重新预览")}
    let Some(paths) = v["paths"].as_array().filter(|a| a.len() <= 10000) else {
        return err("请分批导入目录");
    };
    let mut ids = HashMap::from([(String::new(), parent)]);
    for path in paths {
        let Some(path) = path.as_str() else {
            return err("无效目录");
        };
        if path.is_empty() {
            continue;
        }
        if path.split('/').count() > 128 {
            return err("目录超过 128 层，请分批导入");
        }
        let mut p = parent;
        let mut prefix = String::new();
        for part in path.split('/') {
            check_name(part)?;
            if !prefix.is_empty() {
                prefix.push('/')
            }
            prefix.push_str(part);
            if let Some(&id) = ids.get(&prefix) {
                p = id;
                continue;
            }
            let existing=c.query_row("SELECT id,folder FROM nodes WHERE uid=? AND parent=? AND name=? AND trash IS NULL",params![uid,p,part],
                |r|Ok((r.get::<_,i64>(0)?,r.get::<_,bool>(1)?))).optional()?;
            p = match existing {
                Some((_, false)) => return err("同名文件阻挡了目录创建，请调整目标后重试"),
                Some((id, true)) => id,
                None => num(
                    &files::command(c, uid, "mkdir", &json!({"name":part,"parent":p}))?,
                    "id",
                ),
            };
            ids.insert(prefix.clone(), p);
        }
    }
    Ok(json!({"folders":ids}))
}

fn rule(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let photo = match txt(v, "space") {
        "files" | "" => false,
        "photos" => true,
        _ => return err("清理范围无效"),
    };
    let days = num(v, "days");
    let Some(enabled) = v["enabled"].as_bool() else {
        return err("请选择清理方式");
    };
    if !(1..=3650).contains(&days) || (enabled && v["confirm"] != true) {
        return err("请确认清理范围及保留天数（1 到 3650 天）");
    }
    let rev: i64 = c
        .query_row(
            "SELECT rev FROM recycle_rules WHERE uid=? AND photos=?",
            params![uid, photo],
            |r| r.get(0),
        )
        .optional()?
        .unwrap_or_default();
    if rev != num(v, "rev") {
        return err("清理规则已更新，请重新查看");
    }
    c.execute(
        "INSERT INTO recycle_rules(uid,enabled,days,rev,photos) VALUES(?,?,?,?,?) ON CONFLICT(uid,photos)
        DO UPDATE SET enabled=excluded.enabled,days=excluded.days,rev=excluded.rev,last_run=0",
        params![uid, enabled, days, rev + 1,photo],
    )?;
    c.execute(
        "DELETE FROM recycle_items WHERE node IN (SELECT id FROM nodes WHERE uid=? AND (parent=-1)=?)",
        params![uid,photo],
    )?;
    if enabled && v["include"] == true {
        let mut stmt = c.prepare(
            "SELECT id,rev FROM nodes WHERE uid=? AND (parent=-1)=? AND trash=id ORDER BY id",
        )?;
        let items = stmt
            .query_map(params![uid, photo], |r| {
                Ok(json!([r.get::<_, i64>(0)?, r.get::<_, i64>(1)?]))
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        if v["items"] != json!(items) {
            return err("回收站已变化，请重新核对清单");
        }
        c.execute(
            "INSERT INTO recycle_items SELECT id FROM nodes WHERE uid=? AND (parent=-1)=? AND trash=id",
            params![uid,photo],
        )?;
    }
    Ok(json!({"enabled":enabled}))
}
pub fn command(c: &Connection, uid: i64, a: &str, v: &Value) -> Result<Value> {
    match a {
        "batchRename" => rename(c, uid, v),
        "ensurePaths" => ensure_paths(c, uid, v),
        "recycleRule" => rule(c, uid, v),
        "clearTrend" => {
            c.execute("DELETE FROM capacity WHERE uid=?", [uid])?;
            Ok(json!({"ok":true}))
        }
        _ => err("未知的整理操作"),
    }
}

fn sample(c: &Connection, uid: i64) -> Result<()> {
    let measure: bool = c.query_row(
        "SELECT coalesce(json_extract(prefs,'$.trackUsage'),1) FROM users WHERE id=?",
        [uid],
        |r| r.get(0),
    )?;
    if measure {
        let (quota, used, reserved) = space(c, uid)?;
        c.execute(
            "INSERT OR REPLACE INTO capacity VALUES(?,?,?,?,?)",
            params![uid, now() / 86400, used, reserved, quota],
        )?;
    }
    Ok(())
}

/// Finish a successful interactive or queued command in its write transaction.
/// The caller commits only after metadata and the replay receipt agree.
pub fn complete(
    c: &rusqlite::Transaction<'_>,
    uid: i64,
    a: &str,
    v: &Value,
    result: &Value,
    digest: Option<&str>,
) -> Result<()> {
    // Both interactive and queued file operations reach this point. Overwriting
    // a file during upload is handled in upload::save, which knows the actual target.
    if matches!(
        a,
        "purge"
            | "rename"
            | "move"
            | "restoreVersion"
            | "collClean"
            | "batchRename"
            | "photoTransfer"
            | "deleteVersion"
            | "restore"
    ) {
        search::prune(c, uid)?;
    }
    let id = num(v, "id");
    if a == "trash" {
        c.execute("INSERT OR IGNORE INTO recycle_items SELECT n.id FROM nodes n JOIN recycle_rules r ON n.uid=r.uid AND r.photos=(n.parent=-1) WHERE n.id=? AND n.uid=? AND r.enabled=1",params![id,uid])?;
    } else if a == "restore" {
        c.execute("DELETE FROM recycle_items WHERE node=?", [id])?;
    }
    if matches!(
        a,
        "prefs"
            | "livePair"
            | "photoTransfer"
            | "trash"
            | "saveUpload"
            | "cancelUpload"
            | "createUpload"
            | "retryUpload"
            | "purge"
            | "copy"
            | "deleteVersion"
            | "collClean"
    ) {
        sample(c, uid)?;
    }
    records::save(c, uid, a, v, result, digest)
}

// Never include items outside an explicitly confirmed scope. Kept versions
// protect the entire recycled tree from unattended deletion.
pub fn tick(c: &Connection, root: &Path) -> Result<()> {
    let tx = c.unchecked_transaction()?;
    let stamp = now();
    tx.execute("DELETE FROM capacity WHERE day<?", [stamp / 86400 - 89])?;
    let users = tx
        .prepare("SELECT id FROM users WHERE disabled=0")?
        .query_map([], |r| r.get::<_, i64>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let mut changed = false;
    for uid in users {
        for photo in [false, true] {
            if tx.execute(
            "UPDATE recycle_rules SET last_run=? WHERE uid=? AND enabled=1 AND last_run<=? AND photos=?",
            params![stamp, uid, stamp - 3600,photo],
        )? > 0
        {
            let entries=tx.prepare("SELECT n.id,n.rev FROM recycle_items i JOIN nodes n ON i.node=n.id JOIN recycle_rules r ON r.uid=n.uid AND r.photos=(n.parent=-1)
                WHERE n.uid=? AND r.photos=? AND n.id=n.trash AND n.trashed_at<=?-86400*r.days AND NOT EXISTS (
                    SELECT 1 FROM nodes m JOIN versions v ON v.node=m.id JOIN version_notes k ON k.version=v.id
                    WHERE m.trash=n.id AND m.uid=n.uid AND k.keep=1)")?
                .query_map(params![uid,photo,stamp],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,i64>(1)?)))?
                .collect::<rusqlite::Result<Vec<_>>>()?;
            if !entries.is_empty() {
                for (id, rev) in &entries {
                    files::command(&tx, uid, "purge", &json!({"id":id,"rev":rev}))?;
                }
                search::prune(&tx, uid)?;
                tx.execute(
                    "INSERT INTO actions VALUES(?,?,'','autoPurge',?,?)",
                    params![
                        uid,
                        token(),
                        json!({"count":entries.len()}).to_string(),
                        stamp
                    ],
                )?;
                changed = true;
            }
        }
        }
        sample(&tx, uid)?;
    }
    tx.commit()?;
    if changed {
        upload::gc(c, root)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cleanup_only_deletes_opted_in_expired_items_without_protected_versions() -> Result<()> {
        let c = Connection::open_in_memory()?;
        c.execute_batch(include_str!("schema.sql"))?;
        upload::init(&c)?;
        c.execute_batch("
            INSERT INTO users(id,name,password,quota) VALUES (1,'a','',100),(2,'b','',100);
            INSERT INTO recycle_rules(uid,enabled,days,rev) VALUES(1,1,30,1),(2,0,1,1);
            INSERT INTO nodes(id,uid,name,modified,folder,trash,trashed_at) VALUES
             (1,1,'expired',0,1,1,0),(2,1,'excluded',0,1,2,0),(3,1,'protected',0,1,3,0),
             (4,1,'recent',0,1,4,unixepoch()),(5,2,'disabled',0,1,5,0);
            INSERT INTO nodes(id,uid,parent,name,modified,current,trash,trashed_at) VALUES(6,1,3,'child',0,1,3,0);
            INSERT INTO objects VALUES('o','hash',1);
            INSERT INTO versions VALUES(1,6,'o',1,0);
            INSERT INTO version_notes VALUES(1,'',1);
            INSERT INTO recycle_items VALUES(1),(3),(4),(5);
        ")?;
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join(".work/tmp");
        tick(&c, &root)?;
        tick(&c, &root)?;
        assert_eq!(
            c.query_row(
                "SELECT group_concat(id) FROM (SELECT id FROM nodes ORDER BY id)",
                [],
                |r| r.get::<_, String>(0)
            )?,
            "2,3,4,5,6"
        );
        assert_eq!(
            c.query_row(
                "SELECT count(*) FROM actions WHERE action='autoPurge'",
                [],
                |r| r.get::<_, i64>(0)
            )?,
            1
        );
        Ok(())
    }
}
