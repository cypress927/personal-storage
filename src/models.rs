//! Optional local inference packs. Both the installer and the server use
//! the same pinned resource list as the offline deployment utility.
mod install;
use crate::accounts::{is_admin, require_admin, user};
use crate::core::{err, txt, Error, Result};
use crate::server::writable;
use crate::{access, blocking, App};
use axum::extract::State;
use axum::http::{HeaderMap, StatusCode};
use axum::routing::get;
use axum::{Json, Router};
pub(crate) use install::{recover, shutdown};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::fs::File;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;
use std::sync::Mutex;

#[derive(serde::Deserialize)]
struct Resource {
    name: String,
    pack: String,
    size: u64,
    sha256: String,
}
static MANIFEST: LazyLock<Vec<Resource>> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../tools/models.json")).expect("模型清单无效")
});
static MAINTENANCE: Mutex<()> = Mutex::new(());

fn folder(root: &Path) -> Result<PathBuf> {
    let path = root.with_file_name("models");
    if metadata(&path)?.is_some_and(|info| !info.is_dir()) {
        return err("模型目录异常，请检查程序同级的 models 目录");
    }
    Ok(path)
}

// The speech model shares the directory, but is installed separately from
// the two visual packs managed by the web interface.
pub(crate) fn speech_model(root: &Path) -> Result<PathBuf> {
    let path = folder(root)?.join("ggml-base.bin");
    if !metadata(&path)?.is_some_and(|m| m.is_file() && m.len() > 0) {
        return err("缺少语音模型，请在程序旁安装 models/ggml-base.bin 后重试");
    }
    Ok(path)
}

fn metadata(path: &Path) -> Result<Option<fs::Metadata>> {
    let m = match fs::symlink_metadata(path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        v => v?,
    };
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if m.file_attributes() & 0x400 != 0 {
            return err("模型目录含有重解析点");
        }
    }
    if m.is_symlink() {
        return err("模型目录含有符号链接");
    }
    Ok(Some(m))
}

fn size(dir: &Path, r: &Resource) -> Result<Option<u64>> {
    match metadata(&dir.join(&r.name))? {
        Some(m) if m.is_file() => Ok(Some(m.len())),
        Some(_) => err("发现不受支持的模型文件类型"),
        None => Ok(None),
    }
}

fn verified(dir: &Path, r: &Resource) -> Result<()> {
    if size(dir, r)? != Some(r.size) {
        return err(&format!("缺少或不完整的模型文件 {}，请重新安装", r.name));
    }
    let mut file = File::open(dir.join(&r.name))?;
    let mut hasher = Sha256::new();
    let mut buffer = vec![0; 128 * 1024];
    loop {
        let count = file.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        hasher.update(&buffer[..count]);
    }
    if hex::encode(hasher.finalize()) != r.sha256 {
        return err(&format!("模型文件 {} 校验失败，请重新安装", r.name));
    }
    Ok(())
}

// Cache integrity checks by file identity and change stamps. A manual
// verification always hashes the opened file again.
#[derive(PartialEq)]
struct Stamp {
    len: u64,
    modified: std::time::SystemTime,
    #[cfg(unix)]
    file: (u64, u64, i64, i64),
    #[cfg(windows)]
    created: u64,
}

fn stamp(info: &fs::Metadata) -> Result<Stamp> {
    Ok(Stamp {
        len: info.len(),
        modified: info.modified()?,
        #[cfg(unix)]
        file: {
            use std::os::unix::fs::MetadataExt;
            (info.dev(), info.ino(), info.ctime(), info.ctime_nsec())
        },
        #[cfg(windows)]
        created: {
            use std::os::windows::fs::MetadataExt;
            info.creation_time()
        },
    })
}

static CHECKS: LazyLock<Mutex<HashMap<PathBuf, (Stamp, bool)>>> =
    LazyLock::new(|| Mutex::new(HashMap::new()));

fn valid(dir: &Path, r: &Resource, force: bool) -> Result<bool> {
    let path = dir.join(&r.name);
    let Some(info) = metadata(&path)? else {
        return Ok(false);
    };
    if !info.is_file() {
        return err("发现不受支持的模型文件类型");
    }
    if info.len() != r.size {
        return Ok(false);
    }
    let key = stamp(&info)?;
    if !force {
        if let Some((old, ok)) = CHECKS.lock().unwrap().get(&path) {
            if key == *old {
                return Ok(*ok);
            }
        }
    }
    let ok = match verified(dir, r) {
        Ok(_) => true,
        Err(Error(StatusCode::CONFLICT, _)) => false,
        Err(e) => return Err(e),
    };
    if !metadata(&path)?.is_some_and(|m| stamp(&m).is_ok_and(|s| s == key)) {
        return Ok(false);
    }
    CHECKS.lock().unwrap().insert(path, (key, ok));
    Ok(ok)
}

pub(crate) fn model_dir(root: &Path, pack: &str) -> Result<PathBuf> {
    if !matches!(pack, "faces" | "clip") {
        return err("请选择人脸或中文图文模型");
    }
    let dir = folder(root)?;
    for r in MANIFEST.iter().filter(|r| r.pack == pack) {
        if !valid(&dir, r, false)? {
            return err(&format!(
                "模型缺少或损坏，请在管理员 → 媒体索引下载或修复 {}",
                r.name
            ));
        }
    }
    Ok(dir)
}

fn status(dir: &Path, local_admin: bool) -> Result<Value> {
    // A publishing worker may finish while an administrator reads the model
    // files. Sample its phase first so clients keep polling through that race.
    let progress = local_admin.then(install::progress);
    let mut available = json!({"faces":true,"clip":true,"bytes":{"faces":0,"clip":0},
        "expected":{"faces":0,"clip":0},"localAdmin":local_admin,
        "present":{"faces":false,"clip":false}});
    for item in MANIFEST.iter() {
        let measured = size(dir, item)?;
        let pack = &item.pack;
        if !valid(dir, item, false)? {
            available[pack] = json!(false);
        }
        if measured.is_some() {
            available["present"][pack] = json!(true);
        }
        available["bytes"][pack] =
            json!(available["bytes"][pack].as_u64().unwrap_or(0) + measured.unwrap_or(0));
        available["expected"][pack] =
            json!(available["expected"][pack].as_u64().unwrap_or(0) + item.size);
    }
    available["semantic"] = available["clip"].clone();
    available["scenes"] = available["clip"].clone();
    if let Some(job) = progress {
        // A later offline repair or external modification supersedes an old
        // outcome. Never juxtapose "downloaded" and "damaged" in one card.
        let installed = available[txt(&job, "pack")] == true;
        available["job"] = match txt(&job, "phase") {
            "done" if !installed => Value::Null,
            "cancelled" | "failed" if installed => Value::Null,
            _ => job,
        };
    }
    Ok(available)
}

async fn list(State(app): State<App>, h: HeaderMap) -> Result<Json<Value>> {
    blocking(app, move |s| {
        let db = s.db.lock().unwrap();
        let uid = user(&db, &h)?;
        let local_admin = access::remote(&h).is_none() && is_admin(&db, uid)?;
        drop(db);
        status(&folder(&s.root)?, local_admin).map(Json)
    })
    .await
}

async fn manage(State(app): State<App>, h: HeaderMap, Json(v): Json<Value>) -> Result<Json<Value>> {
    writable(&h)?;
    if access::remote(&h).is_some() {
        return err("请在本机管理模型");
    }
    blocking(app, move |s| {
        let _guard = MAINTENANCE.lock().unwrap();
        let pack = txt(&v, "pack");
        if !matches!(pack, "clip" | "faces") {
            return err("请选择人脸或中文图文模型");
        }
        let db = s.db.lock().unwrap();
        require_admin(&db,user(&db,&h)?)?;
        if v.as_object().is_none_or(|body| {
            body.keys().any(|key| !matches!(key.as_str(),"action"|"pack"|"confirm"|"id"))
        }) {
            return err("模型管理只接受固定模型包和操作，不能指定下载地址或安装位置");
        }
        let dir = folder(&s.root)?;
        let resources = || MANIFEST.iter().filter(|r|r.pack==pack);
        let action = txt(&v,"action");
        if action=="cancel" {
            drop(db);
            install::cancel(pack,txt(&v,"id"))?;
        } else if install::busy() {
            drop(db);
            if action!="install" || install::progress()["pack"]!=pack {
                return err("有模型正在下载，请等待完成或先取消");
            }
        } else if action == "remove" && v["confirm"] == true {
            let active:bool = db.query_row(
                "SELECT CASE ? WHEN 'faces' THEN faces ELSE scenes OR semantic END FROM photo_settings WHERE id=1",
                [pack], |r|r.get(0)
            )?;
            if active {
                return err("请先关闭此模型对应的分析功能再移除模型");
            }
            for r in resources() { size(&dir,r)?; }
            for r in resources() {
                if size(&dir,r)?.is_some() {
                    fs::remove_file(dir.join(&r.name))?;
                }
            }
            drop(db);
            install::forget(pack);
        } else {
            drop(db);
            match action {
                "verify"=> {
                    for r in resources(){
                        if !valid(&dir,r,true)? {
                            return err(&format!("{} 缺失或校验失败，请下载并修复",r.name));
                        }
                    }
                }
                "install"=>install::start(s,&dir,pack)?,
                _=>return err("请确认要执行的模型管理操作"),
            }
        }
        status(&dir,true).map(Json)
    }).await
}

pub fn routes() -> Router<App> {
    Router::new().route("/api/models", get(list).post(manage))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn model_allowlist_is_unique_and_flat() {
        let mut known = std::collections::BTreeSet::new();
        for r in MANIFEST.iter() {
            assert!(known.insert(r.name.clone()));
            assert!(matches!(r.pack.as_str(), "faces" | "clip"));
            assert_eq!(Path::new(&r.name).file_name().unwrap(), r.name.as_str());
            assert_eq!(hex::decode(&r.sha256).unwrap().len(), 32);
        }
        assert!(known.contains("clip.onnx"));
        assert!(known.contains("face-api.min.js"));
    }
}
