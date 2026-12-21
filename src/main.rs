mod access;
mod accounts;
mod admin;
mod assets;
mod background;
mod backup;
mod commands;
mod core;
mod database;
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
mod operations;
mod photos;
mod portable;
mod preferences;
mod records;
mod remote;
mod search;
mod server;
mod settings;
mod shares;
mod upload;
mod versions;
mod video;
mod visual;
use crate::core::{check_name, err, now, Db, Error, Result};
use axum::http::StatusCode;
use rusqlite::Connection;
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
fn cleanup(c: &Connection, root: &Path) -> Result<()> {
    upload::expire(c, root)?;
    jobs::expire(c)?;
    c.execute("DELETE FROM sessions WHERE expires<=?", [now()])?;
    records::expire(c)?;
    Ok(())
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
    if let Err(e) = tokio::runtime::Runtime::new()
        .unwrap()
        .block_on(start(&args))
    {
        eprintln!("{}", e.1);
        std::process::exit(1)
    }
}
async fn start(args: &[String]) -> Result<()> {
    let dir = std::env::current_exe()?.parent().unwrap().to_owned();
    let root = dir.join("data");
    let reset_settings = matches!(args, [op, ..] if op == "--reset-settings");
    let owned_dir = |path: &Path| -> Result<()> {
        if path.is_symlink() {
            return err("运行目录内不允许使用符号链接");
        }
        fs::create_dir_all(path)?;
        Ok(())
    };
    if reset_settings {
        // A mistyped recovery command must not create a new instance or
        // run ordinary startup cleanup in an unrelated data directory.
        if args.len() != 1 {
            return err("用法：cloud-drive --reset-settings");
        }
        if root.is_symlink()
            || root.join("state").is_symlink()
            || !root.join(database::FILE).is_file()
        {
            return err("未找到可重置的已有数据库，请核对程序所在目录");
        }
    } else {
        owned_dir(&root)?;
    }
    let lock_path = root.join("instance.lock");
    if lock_path.is_symlink() {
        return err("实例锁不允许使用符号链接");
    }
    let lock = fs::File::options()
        .write(true)
        .create(true)
        .truncate(false)
        .open(lock_path)?;
    if lock.try_lock().is_err() {
        return err("网盘实例已运行，请使用已有实例");
    }
    if reset_settings {
        if root.join("maintenance").is_symlink()
            || root.join("maintenance/restoring").try_exists()?
        {
            return err("实例可能正在恢复，请先核对维护目录并完成整站恢复");
        }
        let mut db = database::open_existing(&root)?;
        println!("数据目录 {}", root.display());
        return settings::reset_offline(&mut db);
    }
    backup::recover(&root)?;
    for child in ["state", "staging", "objects", "backups", "maintenance"] {
        owned_dir(&root.join(child))?;
    }
    if let [op, name] = args {
        if op == "--restore" {
            check_name(name)?;
            backup::restore(&root, name)?;
            println!("已恢复，启动服务前请核对旧实例保留目录。");
            return Ok(());
        }
    }
    if matches!(args, [op] if op == "--reset-owner") {
        let mut db = database::open_existing(&root)?;
        return accounts::reset_owner(&mut db);
    }
    let (port, lan_ip) = access::endpoints(args)?;
    let c = database::open(&root)?;
    export::cleanup(&root)?;
    video::cleanup(&root)?;
    access::close(&c)?;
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
    remote::recover(&app)?;
    models::recover(&app.root);
    let listener = tokio::net::TcpListener::bind(("127.0.0.1", port))
        .await
        .map_err(|e| Error(StatusCode::CONFLICT, format!("监听失败 {e}")))?;
    let local = listener.local_addr()?;
    let lan_addr = lan_ip.map(|ip| std::net::SocketAddrV4::new(ip, local.port()));
    let initial = lan_addr
        .map(|addr| access::open(&app.db.lock().unwrap(), addr))
        .transpose()?;
    println!("云盘 http://{}  数据目录 {}", local, app.root.display());
    if let Some(addr) = lan_addr {
        println!("局域网 http://{addr}/  仅限可信网络，HTTP 不加密。首次使用请在本机创建管理员。");
    } else {
        println!(
            "仅本机访问。在管理员 → 系统设置 → 访问范围开启局域网，或在可信网络中用 --lan 启动。"
        );
    }
    let lan_worker = tokio::spawn(access::supervise(app.clone(), changes, initial));
    let index_worker = tokio::spawn(background::serve(app.clone()));
    let backup_worker = tokio::spawn(remote::serve(app.clone()));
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
    axum::serve(listener, server::router(None).with_state(app.clone()))
        .with_graceful_shutdown(async move {
            tokio::select! { _=tokio::signal::ctrl_c()=>{}, _=rx.changed()=>{} }
        })
        .await?;
    app.stop.send_replace(true);
    let _ = backup_worker.await;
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
    {
        let c = app.db.lock().unwrap();
        access::close(&c)?;
        c.execute_batch("PRAGMA wal_checkpoint(TRUNCATE)")?;
    }
    drop(app);
    println!("已安全停止，可复制运行目录。");
    Ok(())
}
