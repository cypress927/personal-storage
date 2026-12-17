mod access;
mod admin;
mod background;
mod backup;
mod collections;
mod core;
mod documents;
mod download;
mod export;
mod files;
mod inference;
mod jobs;
mod library;
mod live;
mod maintenance;
mod models;
mod photos;
const SCHEMA: &str = concat!(
    include_str!("schema.sql"),
    "\n",
    include_str!("photos.sql"),
    "\n",
    include_str!("jobs.sql")
);
mod operations;
mod portable;
mod search;
mod upload;
use crate::core::*;
use axum::{
    body::{to_bytes, Body},
    extract::{DefaultBodyLimit, Query, State},
    http::{header, HeaderMap, StatusCode},
    response::{Html, IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
};

#[derive(Clone)]
struct App {
    db: Db,
    lan: tokio::sync::mpsc::UnboundedSender<access::Change>,
    root: PathBuf,
    stop: tokio::sync::watch::Sender<bool>,
    workers: Arc<tokio::sync::Semaphore>,
    parts: Arc<tokio::sync::Semaphore>,
}
const WORKERS: usize = 8;

async fn blocking<T: Send + 'static>(
    app: App,
    f: impl FnOnce(&App) -> Result<T> + Send + 'static,
) -> Result<T> {
    let slot = app.workers.clone().acquire_owned().await.unwrap();
    tokio::task::spawn_blocking(move || {
        let _slot = slot;
        f(&app)
    })
    .await
    .map_err(|_| {
        Error(
            StatusCode::INTERNAL_SERVER_ERROR,
            "任务中断，请核对当前状态".into(),
        )
    })?
}
fn writable(h: &HeaderMap) -> Result<()> {
    if h.get("x-drive").and_then(|v| v.to_str().ok()) != Some("1") {
        return err("请从本站提交操作");
    }
    Ok(())
}

fn action(app: &App, h: HeaderMap, v: Value) -> Result<Response> {
    let mut c = app.db.lock().unwrap();
    let a = txt(&v, "action");
    if matches!(a, "setup" | "login") {
        let (data, cookie) = login(&mut c, &v, &h)?;
        return Ok(([(header::SET_COOKIE, cookie)], Json(data)).into_response());
    }
    let uid = user(&c, &h)?;
    if a == "collPreview" {
        return Ok(Json(collections::command(&c, &app.root, uid, a, &v)?).into_response());
    }
    if a == "purgePreview" {
        return Ok(Json(files::purge_preview(&c, uid, &v)?).into_response());
    }
    if a == "logout" {
        c.execute("DELETE FROM sessions WHERE token=?", [cookie(&h)])?;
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
        return Ok(Json(jobs::finish(&app.db, &app.root, uid, num(&v, "id"))?).into_response());
    }
    if a == "partList" {
        let mut query=c.prepare("SELECT offset,p.size,hash FROM upload_parts p JOIN uploads u ON u.id=p.upload WHERE uid=? AND upload=? AND u.status='uploading' ORDER BY offset")?;
        let parts = query
            .query_map(params![uid, num(&v, "id")], |r| {
                Ok(json!([
                    r.get::<_, i64>(0)?,
                    r.get::<_, i64>(1)?,
                    r.get::<_, String>(2)?
                ]))
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        return Ok(Json(parts).into_response());
    }
    let key = txt(&v, "key");
    if !(16..=80).contains(&key.len())
        || !key.bytes().all(|x| x.is_ascii_alphanumeric() || x == b'-')
    {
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
        return Ok(
            Json(serde_json::from_str::<Value>(&result).unwrap_or(json!({"ok":true})))
                .into_response(),
        );
    }
    // Keep a replay check without persisting a fast verifier for a password
    // or a short sharing code that appeared in a request.
    let digest = if ["password", "current", "code"]
        .iter()
        .any(|k| !txt(&v, k).is_empty())
    {
        hash_password(&digest)?
    } else {
        digest
    };
    if matches!(a, "backup" | "maintenance") {
        require_admin(&c, uid)?;
        if a == "backup" {
            let name = format!("{key}.zip");
            backup::create(&c, &app.root, &name)?;
        } else {
            cleanup(&c, &app.root)?;
        }
    }
    if a == "opsRunBackup" {
        operations::prepare_backup(&c, &app.root, uid, &v)?;
    }
    let tx = c.transaction()?;
    let mut lan_change = None;
    let result = match a {
        "lanShare" => access::grant(&tx, uid, &v)?,
        "localAccess" => {
            lan_change = Some(access::configure(&tx, &h, uid, &v)?);
            json!({"ok":true})
        }
        "livePair" => live::pair(&tx, &app.root, uid, &v)?,
        "indexPause" | "indexRetry" | "indexLimits" => background::command(&tx, uid, a, &v)?,
        op if op.starts_with("job") => jobs::command(&tx, uid, a, &v)?,
        op if op.starts_with("photo") => photos::command(&tx, &app.root, uid, a, &v)?,
        op if op.starts_with("ops") => operations::command(&tx, &app.root, uid, a, &v)?,
        op if op.starts_with("coll") => collections::command(&tx, &app.root, uid, a, &v)?,
        "batchRename" | "recycleRule" | "ensurePaths" | "clearTrend" => {
            library::command(&tx, uid, a, &v)?
        }
        "prefs" => {
            if !v["prefs"].is_object() || v["prefs"].to_string().len() > 131072 {
                return err("偏好格式无效");
            }
            if let Some(expected) = v.get("previous") {
                let current: String =
                    tx.query_row("SELECT prefs FROM users WHERE id=?", [uid], |r| r.get(0))?;
                if serde_json::from_str::<Value>(&current).ok().as_ref() != Some(expected) {
                    return err("个人设置已变化，请刷新后重新选择");
                }
            }
            tx.execute(
                "UPDATE users SET prefs=? WHERE id=?",
                params![v["prefs"].to_string(), uid],
            )?;
            json!({"ok":true})
        }
        "password" => {
            let hash: String =
                tx.query_row("SELECT password FROM users WHERE id=?", [uid], |r| r.get(0))?;
            if !verify(txt(&v, "current"), &hash) {
                return err("当前密码不正确");
            }
            tx.execute(
                "UPDATE users SET password=? WHERE id=?",
                params![check_password(txt(&v, "password"))?, uid],
            )?;
            tx.execute(
                "DELETE FROM sessions WHERE uid=? AND token<>?",
                params![uid, cookie(&h)],
            )?;
            json!({"ok":true})
        }
        "clearRecords" => {
            jobs::clear_records(&tx, uid)?;
            tx.execute("DELETE FROM action_nodes WHERE uid=?", [uid])?;
            tx.execute("DELETE FROM action_failures WHERE uid=?", [uid])?;
            tx.execute("UPDATE actions SET action='',result=CASE WHEN action IN ('move','rename','batchRename') THEN '{}' ELSE result END WHERE uid=? AND action NOT LIKE 'ops%' AND action NOT IN ('localAccess','adminSettings','editUser','addUser','deleteUser','backup','deleteBackup','deletePrevious','maintenance','consolidate','verifyObjects','clearIndex','rebuildIndex')",[uid])?;
            tx.execute(
                "DELETE FROM uploads WHERE uid=? AND status IN ('cancelled','expired','saved')",
                [uid],
            )?;
            json!({"ok":true})
        }
        "createUpload" | "saveUpload" | "cancelUpload" | "retryUpload" | "extendUpload" => {
            upload::command(&tx, &app.root, uid, a, &v)?
        }
        "adminSettings" | "addUser" | "editUser" | "deleteUser" | "maintenance" | "consolidate"
        | "verifyObjects" | "backup" | "deleteBackup" | "deletePrevious" | "rebuildIndex"
        | "clearIndex" => admin::command(&tx, &app.root, uid, a, &v)?,
        "defer" | "discardPlan" => files::plan(&tx, uid, a, &v)?,
        _ => {
            let result = files::command(&tx, uid, a, &v)?;
            if let Some(plan) = v["plan"].as_i64() {
                if tx.execute(
                    "DELETE FROM plans WHERE id=? AND uid=? AND node=? AND action=?",
                    params![plan, uid, num(&v, "id"), a],
                )? != 1
                {
                    return err("该计划已处理，请刷新查看结果");
                }
            }
            result
        }
    };
    if matches!(
        a,
        "trash"
            | "purge"
            | "rename"
            | "move"
            | "restoreVersion"
            | "collClean"
            | "batchRename"
            | "photoTransfer"
            | "deleteVersion"
            | "saveUpload"
    ) {
        search::prune(&tx, uid)?;
    }
    tx.execute(
        "INSERT INTO actions(uid,key,digest,action,result,created) VALUES(?,?,?,?,?,?)",
        params![
            uid,
            key,
            digest,
            if a == "clearRecords" { "" } else { a },
            result.to_string(),
            now()
        ],
    )?;
    tx.execute(
        "DELETE FROM action_failures WHERE uid=? AND key=?",
        params![uid, key],
    )?;
    library::after(&tx, uid, a, &v, &result)?;
    tx.commit()?;
    if let Some(change) = lan_change {
        if app.lan.send(change).is_err() {
            access::close(&c)?;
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
        if let Err(e) = upload::gc(&c, &app.root) {
            eprintln!("回收待重试 {e:?}");
        }
    }
    Ok(Json(result).into_response())
}
fn cleanup(c: &Connection, root: &Path) -> Result<()> {
    upload::expire(c, root)?;
    jobs::expire(c)?;
    c.execute("DELETE FROM sessions WHERE expires<=?", [now()])?;
    c.execute(
        "DELETE FROM action_failures WHERE created<?",
        [now() - 30 * 86400],
    )?;
    c.execute("DELETE FROM actions WHERE created<?", [now() - 30 * 86400])?;
    c.execute(
        "DELETE FROM uploads WHERE status IN ('cancelled','expired','saved') AND updated<?",
        [now() - 30 * 86400],
    )?;
    Ok(())
}

async fn api(State(app): State<App>, h: HeaderMap, Json(v): Json<Value>) -> Result<Response> {
    writable(&h)?;
    blocking(app, move |s| {
        let action_name = txt(&v, "action").to_owned();
        let key = txt(&v, "key").to_owned();
        let node = num(&v, "id");
        let result = action(s, h.clone(), v);
        if let Err(problem) = &result {
            let c = s.db.lock().unwrap();
            if let Ok(uid) = user(&c, &h) {
                let _ = library::record_failure(&c, uid, &action_name, &key, node, &problem.1);
            }
        }
        result
    })
    .await
}
async fn state(State(app): State<App>, h: HeaderMap) -> Result<Json<Value>> {
    blocking(app, move |s| {
        snapshot(&s.db.lock().unwrap(), &s.root, &h).map(Json)
    })
    .await
}
#[derive(serde::Deserialize)]
struct Part {
    id: i64,
    offset: i64,
}
async fn part(
    State(app): State<App>,
    Query(q): Query<Part>,
    h: HeaderMap,
    body: Body,
) -> Result<Json<Value>> {
    writable(&h)?;
    let slot = app.parts.clone().acquire_owned().await.unwrap();
    let body = to_bytes(body, 8 * 1024 * 1024).await.map_err(|_| {
        Error(
            StatusCode::BAD_REQUEST,
            "读取分片失败，单片不能超过 8 MB".into(),
        )
    })?;
    blocking(app, move |s| {
        let _slot = slot;
        let c = s.db.lock().unwrap();
        upload::part(&c, &s.root, user(&c, &h)?, q.id, q.offset, &body).map(Json)
    })
    .await
}

async fn stop(State(app): State<App>, h: HeaderMap) -> Result<Json<Value>> {
    writable(&h)?;
    blocking(app, move |s| {
        let c = s.db.lock().unwrap();
        require_admin(&c, user(&c, &h)?)?;
        s.stop.send_replace(true);
        Ok(Json(json!({"ok":true})))
    })
    .await
}

fn web(lan: Option<(std::net::SocketAddr, String)>) -> Router<App> {
    let page = concat!(
        include_str!("../web/index.html"),
        "\n<script src=\"/vue.js\"></script>",
        "<script src=\"/icons.js\"></script><script src=\"/admin.js\"></script>",
        "<script src=\"/filters.js\"></script><script src=\"/search.js\"></script>",
        "<script src=\"/app.js\"></script></body></html>"
    );
    let script = "text/javascript; charset=utf-8";
    macro_rules! asset {
        ($path:literal,$mime:expr) => {
            get(move || async move {
                (
                    [(header::CONTENT_TYPE, $mime)],
                    &include_bytes!(concat!("../web/", $path))[..],
                )
            })
        };
    }
    Router::new()
        .merge(models::routes())
        .route("/api/thumb", get(live::thumb))
        .merge(portable::routes())
        .merge(collections::routes())
        .route("/filters.js", asset!("filters.js", script))
        .route("/search.js", asset!("search.js", script))
        .route("/api/jobs", get(jobs::list))
        .route("/api/background", get(background::status))
        .route("/api/embedding", post(background::embedding))
        .route("/api/search", post(search::search))
        .route("/", get(move || async move { Html(page) }))
        .route(
            "/licenses",
            get(|| async {
                concat!(
                    "Vue\n",
                    include_str!("../web/VUE-LICENSE"),
                    "\nLucide\n",
                    include_str!("../web/LUCIDE-LICENSE"),
                    "\nTesseract.js, Tesseract core, chi_sim and eng\n",
                    include_str!("../web/ocr/LICENSE.md"),
                    include_str!("../web/ocr/CORE-LICENSE"),
                    "\nrusty_v8 142.2.0 (denoland/rusty_v8 v142.2.0)\n",
                    include_str!("../tools/licenses/rusty-v8-LICENSE"),
                    "\nV8 14.2.231.17 (denoland/v8 d86ca95b57fb8a0e6dc8c5951a78adc9b8832512)\n",
                    include_str!("../tools/licenses/V8-LICENSE")
                )
            }),
        )
        .route(
            "/style.css",
            get(|| async {
                (
                    [(header::CONTENT_TYPE, "text/css; charset=utf-8")],
                    concat!(
                        include_str!("../web/style.css"),
                        "\n",
                        include_str!("../web/pages.css"),
                        "\n",
                        include_str!("../web/filters.css"),
                        "\n",
                        include_str!("../web/search.css"),
                        "\n",
                        include_str!("../web/library.css"),
                        "\n",
                        include_str!("../web/portable.css"),
                        "\n",
                        include_str!("../web/collections.css"),
                        "\n",
                        include_str!("../web/operations.css"),
                        "\n",
                        include_str!("../web/photo-admin.css"),
                        "\n",
                        include_str!("../web/spaces.css"),
                        "\n",
                        include_str!("../web/photos.css")
                    ),
                )
            }),
        )
        .route(
            "/vue.js",
            get(move || async move {
                (
                    [(header::CONTENT_TYPE, script)],
                    include_str!("../web/vue.js"),
                )
            }),
        )
        .route(
            "/icons.js",
            get(move || async move {
                (
                    [(header::CONTENT_TYPE, script)],
                    include_str!("../web/icons.js"),
                )
            }),
        )
        .route(
            "/admin.js",
            get(move || async move {
                (
                    [(header::CONTENT_TYPE, script)],
                    include_str!("../web/admin.js"),
                )
            }),
        )
        .route(
            "/app.js",
            get(move || async move {
                (
                    [(header::CONTENT_TYPE, script)],
                    concat!(
                        include_str!("../web/hash.js"),
                        "\n;\n",
                        include_str!("../web/intake.js"),
                        "\n;\n",
                        include_str!("../web/background.js"),
                        "\n;\n",
                        include_str!("../web/jobs.js"),
                        "\n;\n",
                        include_str!("../web/library.js"),
                        "\n;\n",
                        include_str!("../web/operations.js"),
                        "\n;\n",
                        include_str!("../web/portable.js"),
                        "\n;\n",
                        include_str!("../web/collections.js"),
                        "\n;\n",
                        include_str!("../web/world.js"),
                        "\n;\n",
                        include_str!("../web/vision.js"),
                        "\n;\n",
                        include_str!("../web/photo-admin.js"),
                        "\n;\n",
                        include_str!("../web/spaces.js"),
                        "\n;\n",
                        include_str!("../web/photos.js"),
                        "\n;\n",
                        include_str!("../web/app.js")
                    ),
                )
            }),
        )
        .route("/api/state", get(state))
        .route("/api/action", post(api))
        .route(
            "/api/part",
            post(part).layer(DefaultBodyLimit::max(8 * 1024 * 1024)),
        )
        .route("/api/download", get(download::private))
        .route("/api/backup", get(download::archive))
        .route("/api/public", post(download::public))
        .route("/api/export", post(export::bundle))
        .route("/api/stop", post(stop))
        .layer(axum::middleware::from_fn(
            move |mut req: axum::extract::Request, next: axum::middleware::Next| {
                let allowed = access::admit(&mut req, lan.as_ref());
                async move {
                    if !allowed {
                        return StatusCode::FORBIDDEN.into_response();
                    }
                    let mut r = next.run(req).await;
                    let h = r.headers_mut();
                    h.insert(header::CACHE_CONTROL, "no-store".parse().unwrap());
                    h.insert("x-content-type-options", "nosniff".parse().unwrap());
                    h.insert("referrer-policy", "no-referrer".parse().unwrap());
                    h.insert("x-frame-options", "SAMEORIGIN".parse().unwrap());
                    r
                }
            },
        ))
}
fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    if let [op, pack, limit] = args.as_slice() {
        if op == "--local-inference" {
            if let Err(e) =
                inference::child(pack, limit.parse::<i64>().unwrap_or(1024).clamp(256, 4096))
            {
                eprintln!("{}", e.1);
                std::process::exit(1)
            }
            return;
        }
    }
    if let Err(e) = tokio::runtime::Runtime::new().unwrap().block_on(start()) {
        eprintln!("{}", e.1);
        std::process::exit(1)
    }
}
async fn start() -> Result<()> {
    let args = std::env::args().skip(1).collect::<Vec<_>>();
    let dir = std::env::current_exe()?.parent().unwrap().to_owned();
    let root = dir.join("data");
    let owned_dir = |path: &Path| -> Result<()> {
        if path.is_symlink() {
            return err("运行目录内不允许使用符号链接");
        }
        fs::create_dir_all(path)?;
        Ok(())
    };
    owned_dir(&root)?;
    let lock = fs::File::options()
        .write(true)
        .create(true)
        .truncate(false)
        .open(root.join("instance.lock"))?;
    if lock.try_lock().is_err() {
        return err("网盘实例已运行，请使用已有实例");
    }
    backup::recover(&root)?;
    for child in ["state", "staging", "objects", "backups", "maintenance"] {
        owned_dir(&root.join(child))?;
    }
    export::cleanup(&root)?;
    if let [op, name] = args.as_slice() {
        if op == "--restore" {
            check_name(name)?;
            backup::restore(&root, name)?;
            println!("已恢复，启动服务前请核对旧实例保留目录。");
            return Ok(());
        }
    }
    let port = match args.as_slice() {
        [op] if op == "--reset-owner" => {
            let mut db = Connection::open_with_flags(
                root.join("state/drive.sqlite3"),
                rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE,
            )?;
            println!(
                "即将重置站点所有者密码并退出所有者的全部会话。输入 RESET 确认，其余输入取消。"
            );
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
            return Ok(());
        }
        [] => 7878,
        [op, p] if op == "--port" => p
            .parse::<u16>()
            .map_err(|_| Error(StatusCode::BAD_REQUEST, "端口格式错误".into()))?,
        _ => {
            return err("用法：cloud-drive [--port 7878] 或 --restore 备份文件名 或 --reset-owner")
        }
    };
    let c = Connection::open(root.join("state/drive.sqlite3"))?;
    // A previous development build may have opened an empty instance.
    if c.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name='recycle_rules') AND NOT EXISTS(SELECT 1 FROM pragma_table_info('recycle_rules') WHERE name='photos')",[],|r|r.get::<_,bool>(0))? {
        if c.query_row("SELECT EXISTS(SELECT 1 FROM users)",[],|r|r.get::<_,bool>(0))? {
            return err("旧开发版数据目录不兼容，请在新目录启动并保留原目录");
        }
        c.execute_batch("BEGIN; DROP TABLE recycle_rules; DROP INDEX IF EXISTS node_names; COMMIT;")?;
    }
    c.execute_batch(SCHEMA)?;
    access::close(&c)?;
    upload::init(&c)?;
    upload::recover(&c, &root)?;
    background::rescan(&c)?;
    if let Err(e) = cleanup(&c, &root) {
        eprintln!("自动清理将在稍后重试 {e:?}");
    }
    let (stop, mut rx) = tokio::sync::watch::channel(false);
    let (lan, changes) = tokio::sync::mpsc::unbounded_channel();
    let app = App {
        lan,
        root,
        db: Arc::new(Mutex::new(c)),
        stop,
        workers: Arc::new(tokio::sync::Semaphore::new(WORKERS)),
        parts: Arc::new(tokio::sync::Semaphore::new(4)),
    };
    models::recover(&app.root);
    let listener = tokio::net::TcpListener::bind(("127.0.0.1", port))
        .await
        .map_err(|e| Error(StatusCode::CONFLICT, format!("监听失败 {e}")))?;
    println!(
        "云盘 http://{}  数据目录 {}",
        listener.local_addr()?,
        app.root.display()
    );
    let lan_worker = tokio::spawn(access::supervise(app.clone(), changes));
    let index_worker = tokio::spawn(background::serve(app.clone()));
    let job_worker = tokio::spawn(jobs::serve(app.clone()));
    let worker = app.clone();
    let cleaner = tokio::spawn(async move {
        let mut minutes = 0;
        loop {
            tokio::time::sleep(std::time::Duration::from_secs(60)).await;
            minutes = (minutes + 1) % 10;
            if let Err(e) = blocking(worker.clone(), move |app| {
                let db = app.db.lock().unwrap();
                if minutes == 0 {
                    cleanup(&db, &app.root)?;
                }
                let auto = library::tick(&db, &app.root);
                operations::tick(&db, &app.root)?;
                auto
            })
            .await
            {
                eprintln!("定期清理待重试 {e:?}")
            }
        }
    });
    axum::serve(listener, web(None).with_state(app.clone()))
        .with_graceful_shutdown(async move {
            tokio::select! { _=tokio::signal::ctrl_c()=>{}, _=rx.changed()=>{} }
        })
        .await?;
    lan_worker.abort();
    let _ = lan_worker.await;
    models::shutdown();
    index_worker.abort();
    let _ = index_worker.await;
    job_worker.abort();
    let _ = job_worker.await;
    cleaner.abort();
    let _ = cleaner.await;
    // A disconnected client can leave a checksum worker running outside
    // the database lock. Drain it before declaring the directory portable.
    let _drained = app
        .workers
        .clone()
        .acquire_many_owned(WORKERS as u32)
        .await
        .unwrap();
    inference::retire(true);
    app.db
        .lock()
        .unwrap()
        .execute_batch("PRAGMA wal_checkpoint(TRUNCATE)")?;
    drop(app);
    println!("已安全停止，可复制运行目录。");
    Ok(())
}
