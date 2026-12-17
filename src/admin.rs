use crate::*;

fn previous_date(name: &str) -> Option<i64> {
    let (time, id) = name.strip_prefix("previous-")?.split_once('-')?;
    if id.len() != 64 || !id.bytes().all(|c| c.is_ascii_hexdigit()) {
        return None;
    }
    time.parse().ok()
}

pub fn state(c: &Connection, root: &Path) -> Result<Value> {
    let users = c
        .prepare("SELECT id,name,admin,disabled FROM users ORDER BY id")?
        .query_map([], |r| {
            Ok((
                r.get::<_, i64>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, bool>(2)?,
                r.get::<_, bool>(3)?,
            ))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let mut list = Vec::new();
    for (id, name, admin, disabled) in users {
        let (quota, used, reserved) = space(c, id)?;
        list.push(json!({ "id":id,"name":name,"admin":admin,"disabled":disabled,"quota":quota,"used":used,"reserved":reserved }));
    }
    let mut backups = Vec::new();
    let mut previous = Vec::new();
    for entry in fs::read_dir(root.join("maintenance"))? {
        let entry = entry?;
        let name = entry.file_name().to_string_lossy().into_owned();
        if let Some(created) = previous_date(&name) {
            if entry.file_type()?.is_dir() {
                previous.push(json!({"name":name,"created":created}));
            }
        }
    }
    for item in fs::read_dir(root.join("backups"))? {
        let item = item?;
        if !item.file_type()?.is_file()
            || item.path().extension().and_then(|p| p.to_str()) != Some("zip")
        {
            continue;
        }
        let m = item.metadata()?;
        backups.push(json!({"name":item.file_name().to_string_lossy(),"size":m.len(),"created":m.modified()?.duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_secs()}));
    }
    let logs=c.prepare("SELECT action,name,created FROM actions a JOIN users u ON a.uid=u.id WHERE action LIKE 'ops%' OR action IN ('localAccess','adminSettings','editUser','addUser','deleteUser','backup','deleteBackup','deletePrevious','maintenance','consolidate','verifyObjects','clearIndex','rebuildIndex') ORDER BY a.rowid DESC LIMIT 50")?.query_map([],|r|Ok(json!({"action":r.get::<_,String>(0)?,"name":r.get::<_,String>(1)?,"created":r.get::<_,i64>(2)?})))?.collect::<rusqlite::Result<Vec<_>>>()?;
    let objects: i64 = c.query_row("SELECT coalesce(sum(size),0) FROM objects", [], |r| {
        r.get(0)
    })?;
    let logical:i64=c.query_row("SELECT (SELECT coalesce(sum(size),0) FROM versions)+(SELECT coalesce(sum(size),0) FROM uploads WHERE status='ready')",[],|r|r.get(0))?;
    let (unused,unlinked):(i64,i64)=c.query_row("SELECT count(*),coalesce(sum(size),0) FROM objects o
       WHERE NOT EXISTS(SELECT 1 FROM versions v WHERE v.object=o.id)
       AND NOT EXISTS(SELECT 1 FROM uploads u WHERE u.object=o.id AND u.status IN ('ready','importing'))",[],|r|Ok((r.get(0)?,r.get(1)?)))?;
    let stages: i64 = c.query_row(
        "SELECT count(*) FROM upload_stages s LEFT JOIN uploads u ON s.upload=u.id
        WHERE u.id IS NULL OR u.status NOT IN ('uploading','importing')",
        [],
        |r| r.get(0),
    )?;
    let mut stats = json!({});
    let mut indexed = 0_i64;
    for engine in ["documents", "ocr"] {
        let (count, bytes): (i64, i64) = c.query_row(
            "SELECT count(*),coalesce(sum(length(CAST(body AS blob))+coalesce(length(layout),0)),0)
            FROM content_index LEFT JOIN ocr_layout USING(uid,object,kind) WHERE (kind='ocr')=?",
            [engine == "ocr"],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )?;
        stats[engine] = json!({"count":count,"bytes":bytes});
        indexed += count;
    }
    Ok(
        json!({"diskFree":fs2::available_space(root).ok(),"unused":unused,"unlinked":unlinked,"stages":stages,"users":list,"root":root,"previous":previous,"backups":backups,"objects":objects,"logical":logical,"logs":logs,"indexed":indexed,"indexStats":stats,
        "settings":settings(c)?,"settingsRev":setting(c,"rev","0")?.parse::<i64>().unwrap_or_default()}),
    )
}

pub fn command(c: &Connection, root: &Path, uid: i64, a: &str, v: &Value) -> Result<Value> {
    require_admin(c, uid)?;
    let id = num(v, "id");
    match a {
        "rebuildIndex" | "clearIndex" => return search::maintain(c, a, v),
        "verifyObjects" => return maintenance::verify(c, root),
        "consolidate" => return maintenance::consolidate(c, root),
        "deleteUser" => {
            let confirmed: bool = c.query_row(
                "SELECT EXISTS(SELECT 1 FROM users WHERE id=? AND name=? AND disabled=1 AND admin=0)",
                params![id, txt(v,"name")], |r| r.get(0)
            )?;
            if !confirmed {
                return err("仅可删除已停用的普通账号，请核对账号名称和状态");
            }
            if c.query_row(
                "SELECT EXISTS(SELECT 1 FROM uploads WHERE uid=? AND status='importing')",
                [id],
                |r| r.get::<_, bool>(0),
            )? {
                return err("此账号仍有文件正在校验，请等待校验完成后重试");
            }
            // The stage journal survives until GC has removed the owned
            // temporary files. Other accounts' content references stay live.
            for table in ["sessions", "shares", "plans", "actions", "uploads", "nodes"] {
                c.execute(&format!("DELETE FROM {table} WHERE uid=?"), [id])?;
            }
            c.execute("DELETE FROM users WHERE id=?", [id])?;
        }
        "adminSettings" => {
            let rev = setting(c, "rev", "0")?.parse::<i64>().unwrap_or_default();
            if v["settingsRev"].as_i64() != Some(rev) {
                return err("配置已变化，请刷新后重新核对");
            }
            for k in [
                "autoSave",
                "dedup",
                "resumeHours",
                "history",
                "shareDays",
                "documents",
                "ocr",
            ] {
                if matches!(k, "documents" | "ocr") {
                    if v.get(k).is_none() {
                        continue;
                    }
                    if v[k].as_bool() != Some(setting(c, k, "true")? == "true") {
                        background::rescan(c)?;
                        search::advance_epoch(c)?
                    }
                }
                let valid = match k {
                    "resumeHours" => (1..=720).contains(&num(v, k)),
                    "shareDays" => (1..=365).contains(&num(v, k)),
                    _ => v[k].is_boolean(),
                };
                if !valid {
                    return err("请检查系统设置的取值范围");
                }
                c.execute(
                    "INSERT OR REPLACE INTO settings VALUES(?,?)",
                    params![k, v[k].to_string()],
                )?;
            }
            c.execute(
                "INSERT OR REPLACE INTO settings VALUES('rev',?)",
                [(rev + 1).to_string()],
            )?;
        }
        "addUser" | "editUser" => {
            let quota = num(v, "quota");
            if !(1..=9000000000000000i64).contains(&quota) {
                return err("请设置有效的配额");
            }
            let pass = txt(v, "password");
            if a == "addUser" {
                let name = txt(v, "name");
                check_name(name)?;
                c.execute(
                    "INSERT INTO users(name,password,quota) VALUES(?,?,?)",
                    params![name, check_password(pass)?, quota],
                )?;
            } else {
                let disabled = v["disabled"].as_bool().unwrap_or(false);
                if let Some(prev) = v["previous"].as_object() {
                    let unchanged: bool = c.query_row(
                        "SELECT EXISTS(SELECT 1 FROM users WHERE id=? AND quota=? AND disabled=?)",
                        params![
                            id,
                            prev.get("quota").and_then(Value::as_i64),
                            prev.get("disabled").and_then(Value::as_bool)
                        ],
                        |r| r.get(0),
                    )?;
                    if !unchanged {
                        return err("账号已变化，请刷新后核对当前配额和状态");
                    }
                }
                if id == uid && disabled {
                    return err("不能停用当前管理员");
                }
                if c.execute(
                    "UPDATE users SET quota=?,disabled=? WHERE id=?",
                    params![quota, disabled, id],
                )? == 0
                {
                    return err("账号不存在");
                }
                if !pass.is_empty() {
                    c.execute(
                        "UPDATE users SET password=? WHERE id=?",
                        params![check_password(pass)?, id],
                    )?;
                }
                if disabled || !pass.is_empty() {
                    c.execute("DELETE FROM sessions WHERE uid=?", [id])?;
                }
                if disabled {
                    c.execute("DELETE FROM shares WHERE uid=?", [id])?;
                }
            }
        }
        "deletePrevious" => {
            let name = txt(v, "name");
            if previous_date(name).is_none() {
                return err("无效的恢复副本");
            }
            let dir = root.join("maintenance").join(name);
            if dir.try_exists()? {
                if !fs::symlink_metadata(&dir)?.is_dir() {
                    return err("旧副本路径已变化");
                }
                fs::remove_dir_all(dir)?;
            }
        }
        "deleteBackup" => {
            let name = txt(v, "name");
            check_name(name)?;
            if !name.ends_with(".zip") {
                return err("备份名称不正确");
            }
            let file = backup::archive_path(root, name)?;
            if file.exists() {
                fs::remove_file(file)?;
            }
            c.execute("DELETE FROM ops_archives WHERE name=?", [name])?;
        }
        "backup" => return Ok(json!({"name":format!("{}.zip",txt(v,"key"))})),
        "maintenance" => {
            let check: String = c.query_row("PRAGMA quick_check", [], |r| r.get(0))?;
            if check != "ok" {
                return err("数据库校验异常，请检查备份");
            }
            let mut stmt = c.prepare("SELECT id,size FROM objects")?;
            let mut rows = stmt.query([])?;
            let mut count = 0;
            while let Some(r) = rows.next()? {
                let p = root.join("objects").join(r.get::<_, String>(0)?);
                if fs::metadata(p).map(|m| m.len()).ok() != Some(r.get::<_, i64>(1)? as u64) {
                    return err("发现文件缺失或长度异常，请核对备份");
                }
                count += 1;
            }
            return Ok(
                json!({"message":format!("数据库检查通过，已核对 {count} 个内容对象的大小并清理过期任务。")}),
            );
        }
        _ => return err("无效的管理操作"),
    }
    Ok(json!({"ok":true}))
}
