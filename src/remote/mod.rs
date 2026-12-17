//! Local owner-only control plane. Network I/O is always outside the SQLite
//! writer lock. Only durable commands go through the receipt mechanism.
mod control;
mod files;
mod site;
mod storage;
mod worker;
use crate::core::{err, now, num, token, txt, Error, Result};
use crate::App;
use axum::{
    extract::State,
    http::{HeaderMap, StatusCode},
    routing::get,
    Json, Router,
};
pub use control::command;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    path::{Path, PathBuf},
};
pub use worker::{recover, serve};

fn conflict(msg: &str) -> Error {
    Error(StatusCode::PRECONDITION_FAILED, msg.into())
}
fn digest(path: &Path) -> Result<String> {
    Ok(crate::backup::copy_hash(fs::File::open(path)?, std::io::sink())?.1)
}
fn decode(s: String) -> Result<Value> {
    serde_json::from_str(&s).map_err(|_| conflict("备份设置无法读取，请核对数据目录"))
}
pub fn authorize(c: &Connection, h: &HeaderMap, uid: i64) -> Result<()> {
    crate::accounts::require_admin(c, uid)?;
    if crate::access::remote(h).is_some() {
        return err("外部备份只允许在网盘主机上管理");
    }
    Ok(())
}
pub fn detach(c: &Connection) -> Result<()> {
    files::detach(c)?;
    c.execute_batch("DELETE FROM remote_history;
 DELETE FROM remote_plans WHERE json_extract(config,'$.kind')='fetch';
 DELETE FROM remote_retired; DELETE FROM remote_pieces; DELETE FROM remote_points;
 UPDATE remote_stores SET authorized=0,secret='',anchor='';
 UPDATE remote_plans SET mode='off',status='idle',run='',attempt=0,observed='',next=0,last_run=0,
 last_ok=0,total=0,done=0,message='已恢复，请核对存储并重新授权',namespace=lower(hex(randomblob(32)));")?;
    Ok(())
}
pub fn routes() -> Router<App> {
    Router::new().route("/api/remote", get(status).post(browse))
}
// Bind the root at authorization time, before a later scheduled write can
// mistake an empty mount point for the device the user actually selected.
pub fn local_anchor(root: &Path, v: &Value) -> Result<String> {
    Ok(storage::Store::new(root, v)?.anchor())
}
fn open_store(root: &Path, cfg: &Value) -> Result<storage::Store> {
    let store = storage::Store::new(root, cfg)?;
    if store.anchor() != txt(cfg, "anchor") {
        return Err(conflict(
            "存储目录或磁盘已变化，请重新挂载原目录或新建存储。未写入当前目录",
        ));
    }
    Ok(store)
}
fn config(c: &Connection, id: i64, rev: Option<i64>) -> Result<Value> {
    let row = c
        .query_row(
            "SELECT config,secret,rev,authorized,anchor FROM remote_stores WHERE id=?",
            [id],
            |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, i64>(2)?,
                    r.get::<_, bool>(3)?,
                    r.get::<_, String>(4)?,
                ))
            },
        )
        .optional()?;
    let Some((raw, secret, current, authorized, anchor)) = row else {
        return err("找不到存储位置，请刷新");
    };
    if rev.is_some_and(|n| n != current) {
        return err("存储位置已变化，请重新核对");
    }
    if !authorized {
        return err("请先在本机核对并重新授权存储位置");
    }
    let mut value = decode(raw)?;
    value["anchor"] = json!(anchor);
    value["password"] = json!(secret);
    Ok(value)
}

fn public_state(c: &Connection, root: &Path) -> Result<Value> {
    let mut stores = Vec::new();
    let mut stmt =
        c.prepare("SELECT config,id,rev,authorized,secret<>'' FROM remote_stores ORDER BY id")?;
    let mut rows = stmt.query([])?;
    while let Some(row) = rows.next()? {
        let mut v = decode(row.get(0)?)?;
        v["id"] = json!(row.get::<_, i64>(1)?);
        v["rev"] = json!(row.get::<_, i64>(2)?);
        v["authorized"] = json!(row.get::<_, bool>(3)?);
        v["hasPassword"] = json!(row.get::<_, bool>(4)?);
        stores.push(v)
    }
    let mut plans = Vec::new();
    let mut fetch = Value::Null;
    let mut stmt = c.prepare(
        "SELECT p.config,p.id,p.rev,p.store,p.mode,p.status,p.message,p.last_ok AS lastOk,
         p.last_run AS lastRun,p.next,p.attempt,p.done,p.total,coalesce(u.size,0) AS reserved
         FROM remote_plans p LEFT JOIN remote_incoming i ON i.plan=p.id
         LEFT JOIN uploads u ON u.id=i.upload ORDER BY p.id DESC",
    )?;
    let mut rows = stmt.query([])?;
    while let Some(row) = rows.next()? {
        let mut p = decode(row.get(0)?)?;
        for field in ["mode", "status", "message"] {
            p[field] = json!(row.get::<_, String>(field)?);
        }
        for field in [
            "id", "rev", "store", "lastOk", "lastRun", "next", "attempt", "done", "total",
            "reserved",
        ] {
            p[field] = json!(row.get::<_, i64>(field)?);
        }
        if p["kind"] == "fetch" {
            fetch = p
        } else {
            plans.push(p)
        }
    }
    let mut stmt = c.prepare(
        "SELECT id,plan,name,status,message,created FROM remote_history ORDER BY id DESC LIMIT 100",
    )?;
    let history=stmt.query_map([],|r|Ok(json!({
        "id":r.get::<_,i64>(0)?, "plan":r.get::<_,i64>(1)?, "name":r.get::<_,String>(2)?,
        "status":r.get::<_,String>(3)?, "message":r.get::<_,String>(4)?, "created":r.get::<_,i64>(5)?
    })))?.collect::<rusqlite::Result<Vec<_>>>()?;
    Ok(
        json!({"helper":storage::helper(root).is_file(),"stores":stores,
        "plans":plans,"fetch":fetch,"history":history}),
    )
}

async fn status(State(app): State<App>, h: HeaderMap) -> Result<Json<Value>> {
    crate::blocking(app, move |app| {
        let c = app.db.lock().unwrap();
        authorize(&c, &h, crate::accounts::user(&c, &h)?)?;
        public_state(&c, &app.root).map(Json)
    })
    .await
}

async fn browse(State(app): State<App>, h: HeaderMap, Json(v): Json<Value>) -> Result<Json<Value>> {
    crate::server::writable(&h)?;
    crate::blocking(app, move |app| {
        let cfg = {
            let c = app.db.lock().unwrap();
            authorize(&c, &h, crate::accounts::user(&c, &h)?)?;
            config(&c, num(&v, "store"), Some(num(&v, "rev")))?
        };
        let store = open_store(&app.root, &cfg)?;
        let path = txt(&v, "path");
        if !path.is_empty() {
            storage::safe(path)?
        }
        if v["op"] == "points" {
            storage::safe(path)?;
            return Ok(Json(json!({"points":site::list(&store,path,&app.root)?})));
        }
        let mut entries = Vec::new();
        for e in store.list(path)? {
            entries.push(json!({"name":e.name,"dir":e.dir,"size":e.size,"stamp":e.stamp}));
        }
        Ok(Json(json!({"entries":entries})))
    })
    .await
}

struct Context {
    app: App,
    store: storage::Store,
    id: i64,
    uid: i64,
    run: String,
    plan: Value,
    work: PathBuf,
    namespace: String,
}
fn running(app: &App, c: &Connection, id: i64, run: &str) -> Result<()> {
    if *app.stop.borrow() || !c.prepare(
        "SELECT 1 FROM remote_plans WHERE id=? AND run=? AND status='running' AND mode='on'"
    )?.exists(params![id,run])? {
        return err("本次备份已中断")
    }
    Ok(())
}
impl Context {
    fn ensure(&self, c: &Connection) -> Result<()> {
        running(&self.app, c, self.id, &self.run)
    }
    fn check(&self) -> Result<()> {
        self.ensure(&self.app.db.lock().unwrap())
    }
    fn progress(&self, done: i64, total: i64, message: &str) -> Result<()> {
        let c = self.app.db.lock().unwrap();
        self.ensure(&c)?;
        c.execute(
            "UPDATE remote_plans SET done=?,total=?,message=? WHERE id=?",
            params![done, total, message, self.id],
        )?;
        Ok(())
    }
}
