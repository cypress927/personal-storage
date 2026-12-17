//! Commands mutate the schedule, never the remote directory. The single
//! worker owns cleanup and acknowledges stop at an operation boundary.
use super::*;
use crate::core::check_name;

fn changed() -> Error {
    conflict("设置或任务已变化，请刷新后再操作")
}
fn revision(c: &Connection, v: &Value) -> Result<(String, String, String)> {
    c.query_row(
        "SELECT config,status,mode FROM remote_plans WHERE id=? AND rev=?",
        params![num(v, "id"), num(v, "rev")],
        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
    )
    .optional()?
    .ok_or_else(changed)
}
fn save_store(c: &Connection, root: &Path, v: &Value, anchor: &str) -> Result<i64> {
    let id = num(v, "id");
    let name = txt(v, "name").trim();
    check_name(name)?;
    let mut cfg = json!({"name":name,"readOnly":v["readOnly"]==true});
    for field in ["kind", "root", "host", "user", "hostKey", "share", "domain"] {
        let s = txt(v, field);
        if s.len() > 8192 || s.contains(['\n', '\r', '\0']) {
            return err("存储设置包含无效字符或过长内容");
        }
        cfg[field] = json!(s);
    }
    if let Some(port) = v["port"].as_i64() {
        if port != 0 {
            cfg["port"] = json!(port)
        }
    }
    if cfg["port"].is_null() {
        match txt(&cfg, "kind") {
            "sftp" => cfg["port"] = json!(22),
            "smb" => cfg["port"] = json!(445),
            _ => {}
        }
    }
    let password = v["password"].as_str();
    if password.is_some_and(|s| s.len() > 4096 || s.contains(['\n', '\r', '\0'])) {
        return err("请检查连接密码格式");
    }
    let mut checked = cfg.clone();
    let previous = if id > 0 {
        c.query_row(
            "SELECT secret FROM remote_stores WHERE id=? AND rev=?",
            params![id, num(v, "rev")],
            |r| r.get::<_, String>(0),
        )
        .optional()?
        .ok_or_else(changed)?
    } else {
        String::new()
    };
    checked["password"] = json!(password.unwrap_or(&previous));
    storage::validate(root, &checked)?;
    if id == 0 {
        c.execute(
            "INSERT INTO remote_stores(name,config,secret,anchor) VALUES(?,?,?,?)",
            params![name, cfg.to_string(), password.unwrap_or(""), anchor],
        )?;
        return Ok(c.last_insert_rowid());
    }
    let (raw, prior_anchor) = c
        .query_row(
            "SELECT config,anchor FROM remote_stores WHERE id=? AND rev=?",
            params![id, num(v, "rev")],
            |r| Ok((r.get(0)?, r.get::<_, String>(1)?)),
        )
        .optional()?
        .ok_or_else(changed)?;
    let mut old = decode(raw)?;
    if !previous.is_empty()
        && password.is_none()
        && [
            "kind", "root", "host", "port", "user", "share", "domain", "hostKey",
        ]
        .iter()
        .any(|k| old[*k] != cfg[*k])
    {
        return err("连接地址或账号已改变，请重新输入凭据");
    }
    old["name"] = cfg["name"].clone();
    if (old != cfg || (!prior_anchor.is_empty() && prior_anchor != anchor)) && in_use(c, id)? {
        return err("已有任务引用该位置，只能修改名称和凭据。更换路径请新建存储");
    }
    if c.query_row("SELECT EXISTS(SELECT 1 FROM remote_plans WHERE store=? AND status IN ('running','stopping'))",[id],|r|r.get::<_,bool>(0))?{return err("该位置正在使用，请先暂停并等待任务停止")}
    c.execute("UPDATE remote_stores SET config=?,secret=COALESCE(?,secret),name=?,anchor=?,rev=rev+1,authorized=1 WHERE id=?",params![cfg.to_string(),password,name,anchor,id])?;
    Ok(id)
}
fn in_use(c: &Connection, id: i64) -> Result<bool> {
    Ok(c.query_row("SELECT EXISTS(SELECT 1 FROM remote_plans WHERE store=? AND (json_extract(config,'$.kind')!='fetch' OR status IN ('running','queued','stopping','retry','paused')))",[id],|r|r.get(0))?)
}
// Compare the actual addresses even for differently named connections.
// User names and access levels do not make two destinations disjoint.
fn overlaps(a: &Value, x: &str, b: &Value, y: &str) -> bool {
    if a["kind"] != b["kind"] {
        return false;
    }
    if a["kind"] != "local"
        && a["kind"] != "webdav"
        && (!txt(a, "host").eq_ignore_ascii_case(txt(b, "host"))
            || !txt(a, "share").eq_ignore_ascii_case(txt(b, "share"))
            || num(a, "port") != num(b, "port"))
    {
        return false;
    }
    let target = |cfg: &Value, relative: &str| {
        let host = if cfg["kind"] == "webdav" {
            txt(cfg, "host").trim_end_matches('/')
        } else {
            ""
        };
        let mut path = PathBuf::from(host.to_lowercase());
        path.push(txt(cfg, "root").to_lowercase());
        path.push(relative.to_lowercase());
        path
    };
    let (x, y) = (target(a, x), target(b, y));
    x.starts_with(&y) || y.starts_with(&x)
}
fn options(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let name = txt(v, "name").trim();
    check_name(name)?;
    let kind = txt(v, "kind");
    let path = txt(v, "path");
    storage::safe(path)?;
    let trigger = txt(v, "trigger");
    let minutes = num(v, "minutes");
    let keep = num(v, "keep");
    let retries = num(v, "retries");
    if !matches!(kind, "site" | "push" | "pull")
        || !matches!(trigger, "manual" | "interval" | "change")
        || !matches!(txt(v, "mode"), "on" | "off" | "paused")
        || !(0..=1000).contains(&keep)
        || !(0..=5).contains(&retries)
        || (trigger == "interval" && !(1..=525600).contains(&minutes))
        || (trigger == "change" && (kind != "push" || !(1..=3600).contains(&minutes)))
    {
        return err("请核对方向、触发条件、保留数量和重试次数");
    }
    let store = num(v, "store");
    let location = config(c, store, v["storeRev"].as_i64())?;
    if kind != "pull" && location["readOnly"] == true {
        return err("只读位置不能作为备份目标");
    }
    let node = if kind == "site" { 0 } else { num(v, "node") };
    let folder = kind != "site" && v["folder"] == true;
    let policy = if kind == "site" {
        "copies"
    } else {
        txt(v, "policy")
    };
    let collision = if kind == "site" {
        "stop"
    } else {
        txt(v, "conflict")
    };
    if !matches!(policy, "copies" | "replace")
        || !matches!(collision, "stop" | "rename" | "overwrite")
    {
        return err("请核对副本和冲突策略");
    }
    if kind != "site" {
        let is_dir = if node == 0 {
            true
        } else {
            c.query_row(
                "SELECT folder FROM nodes WHERE id=? AND uid=? AND parent>=0 AND trash IS NULL",
                params![node, uid],
                |r| r.get::<_, bool>(0),
            )
            .optional()?
            .ok_or_else(|| conflict("网盘位置已变化，请重新选择"))?
        };
        if (kind == "pull" && !is_dir) || (kind == "push" && is_dir != folder) {
            return err("请核对网盘中的文件或文件夹类型");
        }
    }
    // No two tasks may form a feedback loop or share a writable target.
    let mut st=c.prepare("SELECT p.config,s.config FROM remote_plans p JOIN remote_stores s ON s.id=p.store WHERE p.id<>? AND json_extract(p.config,'$.kind')<>'fetch'")?;
    let mut rows = st.query([num(v, "id")])?;
    while let Some(r) = rows.next()? {
        let other = decode(r.get(0)?)?;
        let origin = decode(r.get(1)?)?;
        if (kind != "pull" || other["kind"] != "pull")
            && overlaps(&location, path, &origin, txt(&other, "path"))
        {
            return err("该外部路径已被其他任务使用，请选择互不包含的目标目录");
        }
    }
    Ok(
        json!({"name":name,"kind":kind,"node":node,"path":path,"folder":folder,"policy":policy,"keep":keep,
 "conflict":collision,"trigger":trigger,"minutes":minutes,"retries":retries}),
    )
}
fn schedule(p: &Value, mode: &str) -> i64 {
    if mode == "on" && p["trigger"] == "interval" {
        now() + num(p, "minutes") * 60
    } else {
        0
    }
}
fn save_plan(c: &Connection, uid: i64, v: &Value) -> Result<i64> {
    let p = options(c, uid, v)?;
    let id = num(v, "id");
    let mode = txt(v, "mode");
    let store = num(v, "store");
    let next = schedule(&p, mode);
    if id == 0 {
        c.execute(
            "INSERT INTO remote_plans(uid,store,config,mode,next,namespace) VALUES(?,?,?,?,?,?)",
            params![uid, store, p.to_string(), mode, next, token()],
        )?;
        return Ok(c.last_insert_rowid());
    }
    let (raw, status, old_mode) = revision(c, v)?;
    let old = decode(raw)?;
    if ["kind", "node", "path", "folder", "policy"]
        .iter()
        .any(|k| old[*k] != p[*k])
        || store
            != c.query_row("SELECT store FROM remote_plans WHERE id=?", [id], |r| {
                r.get::<_, i64>(0)
            })?
    {
        return err("更换来源、目标或保存方式请新建任务");
    }
    if matches!(status.as_str(), "running" | "stopping" | "queued" | "retry") {
        return err("请先暂停任务并等待当前步骤完成");
    }
    if mode != old_mode && matches!(status.as_str(), "failed" | "blocked" | "paused") {
        return err("请使用任务上的继续或关闭按钮调整运行状态");
    }
    c.execute("UPDATE remote_plans SET config=?,mode=?,next=CASE WHEN status='blocked' THEN 0 ELSE ? END,rev=rev+1,dirty=1,observed=CASE WHEN next>0 OR ? THEN '' ELSE observed END WHERE id=?",
 params![p.to_string(),mode,next,p["trigger"]!=old["trigger"],id])?;
    Ok(id)
}
fn fetch(c: &Connection, uid: i64, v: &Value) -> Result<i64> {
    let store = num(v, "store");
    config(c, store, Some(num(v, "rev")))?;
    storage::safe(txt(v, "path"))?;
    site::point_name(txt(v, "point"))?;
    if c.query_row("SELECT EXISTS(SELECT 1 FROM remote_plans WHERE json_extract(config,'$.kind')='fetch' AND status NOT IN ('done','stopped','failed','blocked'))",[],|r|r.get::<_,bool>(0))?{
 return err("正在取回整站备份，请等待完成或先停止")
 }
    c.execute(
        "DELETE FROM remote_plans WHERE json_extract(config,'$.kind')='fetch'",
        [],
    )?;
    let p = json!({"name":"取回整站备份","kind":"fetch","path":txt(v,"path"),"point":txt(v,"point"),"trigger":"manual"});
    c.execute("INSERT INTO remote_plans(uid,store,config,mode,status,namespace) VALUES(?,?,?,'on','queued',?)",
 params![uid,store,p.to_string(),token()])?;
    Ok(c.last_insert_rowid())
}
fn control(c: &Connection, root: &Path, v: &Value) -> Result<i64> {
    let (raw, status, mode) = revision(c, v)?;
    let p = decode(raw)?;
    let id = num(v, "id");
    let op = txt(v, "op");
    let active = status == "running";
    if status == "stopping" {
        return err("任务正在停止，完成后可重新操作");
    }
    match op {
        "run" | "resume" => {
            if active || matches!(status.as_str(), "queued" | "retry") {
                return err("任务已在执行或排队");
            }
            if op == "run" && mode != "on" {
                return err("请先启用任务");
            }
            let store = c.query_row("SELECT store FROM remote_plans WHERE id=?", [id], |r| {
                r.get(0)
            })?;
            config(c, store, None)?;
            let pending: bool =
                c.query_row("SELECT run<>'' FROM remote_plans WHERE id=?", [id], |r| {
                    r.get(0)
                })?;
            let run = op == "run" || pending;
            c.execute("UPDATE remote_plans SET rev=rev+1,mode='on',status=?,attempt=0,next=?,message=? WHERE id=?",
 params![if run{"queued"}else{"idle"},if run{0}else{schedule(&p,"on")},if run{"等待执行"}else{"计划已启用"},id])?;
        }
        "pause" | "off" | "stop" => {
            let mode = match op {
                "pause" => "paused",
                "off" => "off",
                "stop" if mode == "paused" => "off",
                _ => &mode,
            };
            if op == "pause" && status == "queued" {
                c.execute(
                    "UPDATE remote_plans SET run=? WHERE id=? AND run=''",
                    params![token(), id],
                )?;
            }
            let state = if active {
                "stopping"
            } else if op == "pause" {
                "paused"
            } else {
                "stopping"
            };

            c.execute(
                "UPDATE remote_plans SET rev=rev+1,mode=?,status=?,dirty=1,observed=CASE WHEN next>0 THEN '' ELSE observed END,next=0,message=? WHERE id=?",
                params![
                    mode,
                    state,
                    if active {
                        "等待当前步骤结束"
                    } else if op == "pause" {
                        "已暂停"
                    } else {
                        "正在停止"
                    },
                    id
                ],
            )?;
        }
        "delete" => {
            if active || matches!(status.as_str(), "queued" | "retry") {
                return err("请先停止任务，再删除设置");
            }
            files::cancel(c, root, id)?;
            c.execute("DELETE FROM remote_plans WHERE id=?", [id])?;
        }
        _ => return err("不支持的备份操作"),
    }
    Ok(id)
}
pub fn command(
    c: &Connection,
    root: &Path,
    uid: i64,
    a: &str,
    v: &Value,
    anchor: &str,
) -> Result<Value> {
    let id = match a {
        "remoteStore" => save_store(c, root, v, anchor)?,
        "remotePlan" => save_plan(c, uid, v)?,
        "remoteFetch" => fetch(c, uid, v)?,
        "remoteControl" => control(c, root, v)?,
        "remoteForget" => {
            let id = num(v, "id");
            if in_use(c, id)? {
                return err("该位置仍被任务引用，请先删除相应任务");
            }
            c.execute(
                "DELETE FROM remote_plans WHERE store=? AND json_extract(config,'$.kind')='fetch'",
                [id],
            )?;
            if c.execute(
                "DELETE FROM remote_stores WHERE id=? AND rev=?",
                params![id, num(v, "rev")],
            )? == 0
            {
                return Err(changed());
            }
            id
        }
        "remoteClear" => {
            c.execute("DELETE FROM remote_history", [])?;
            0
        }
        _ => return err("未知的备份命令"),
    };
    let rev = if a == "remoteFetch" || num(v, "id") == 0 {
        1
    } else {
        num(v, "rev") + 1
    };
    Ok(json!({"id":id,"rev":rev,"ok":true}))
}
pub(super) fn next(p: &Value, mode: &str) -> i64 {
    schedule(p, mode)
}
