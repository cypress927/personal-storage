//! Optional browser inference packs next to the executable. Installation is
//! explicit. Never serve executable JavaScript just because its filename matches.
use crate::*;
use std::fs::File;
use std::io::{Read, Seek};
use std::sync::LazyLock;
use tokio_util::io::ReaderStream;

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

fn folder(app: &App) -> Result<PathBuf> {
    let path = app.root.with_file_name("models");
    if metadata(&path)?.is_some_and(|info| !info.is_dir()) {
        return err("模型目录异常，请检查程序同级的 models 目录");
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

fn verified(dir: &Path, r: &Resource) -> Result<File> {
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
    file.rewind()?;
    Ok(file)
}

fn status(dir: &Path) -> Result<Value> {
    let mut available = json!({"faces":true,"clip":true,"bytes":{"faces":0,"clip":0},
        "present":{"faces":false,"clip":false}});
    for item in MANIFEST.iter() {
        let measured = size(dir, item)?;
        let pack = &item.pack;
        if measured != Some(item.size) {
            available[pack] = json!(false);
        }
        if measured.is_some() {
            available["present"][pack] = json!(true);
        }
        available["bytes"][pack] =
            json!(available["bytes"][pack].as_u64().unwrap_or(0) + measured.unwrap_or(0));
    }
    available["semantic"] = available["clip"].clone();
    available["scenes"] = available["clip"].clone();
    Ok(available)
}

async fn list(State(app): State<App>, h: HeaderMap) -> Result<Json<Value>> {
    blocking(app, move |s| {
        user(&s.db.lock().unwrap(), &h)?;
        status(&folder(s)?).map(Json)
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
        let removing = txt(&v,"action")=="remove" && v["confirm"]==true;
        if !removing && txt(&v, "action") != "verify" {
            return err("请确认要执行的模型管理操作");
        }
        let db = s.db.lock().unwrap();
        require_admin(&db,user(&db,&h)?)?;
        let dir = folder(s)?;
        let resources = MANIFEST.iter().filter(|r|r.pack==pack);
        if removing {
            let active:bool = db.query_row(
                "SELECT CASE ? WHEN 'faces' THEN faces ELSE scenes OR semantic END FROM photo_settings WHERE id=1",
                [pack], |r|r.get(0)
            )?;
            if active {
                return err("请先关闭此模型对应的分析功能再移除模型");
            }
            // Preflight every entry, including Windows junctions, before deletion.
            status(&dir)?;
            for r in resources {
                if size(&dir,r)?.is_some() {
                    fs::remove_file(dir.join(&r.name))?;
                }
            }
        } else {
            drop(db);
            for r in resources {
                verified(&dir,r)?;
            }
        }
        status(&dir).map(Json)
    }).await
}

async fn resource(
    State(app): State<App>,
    h: HeaderMap,
    axum::extract::Path(name): axum::extract::Path<String>,
) -> Result<Response> {
    blocking(app, move |s| {
        user(&s.db.lock().unwrap(), &h)?;
        let Some(r) = MANIFEST.iter().find(|r| r.name == name) else {
            return Err(Error(StatusCode::NOT_FOUND, "没有该模型文件".into()));
        };
        let file = verified(&folder(s)?, r)?;
        let content_type = if name.ends_with(".js") || name.ends_with(".mjs") {
            "text/javascript; charset=utf-8"
        } else if name.ends_with(".wasm") {
            "application/wasm"
        } else if name.ends_with(".json") {
            "application/json"
        } else if name.ends_with(".txt") || name.ends_with("-LICENSE") {
            "text/plain; charset=utf-8"
        } else {
            "application/octet-stream"
        };
        let body = Body::from_stream(ReaderStream::with_capacity(
            tokio::fs::File::from_std(file),
            128 * 1024,
        ));
        Ok((
            [
                (header::CONTENT_TYPE, content_type.to_string()),
                (header::CONTENT_LENGTH, r.size.to_string()),
            ],
            body,
        )
            .into_response())
    })
    .await
}

pub fn routes() -> Router<App> {
    Router::new()
        .route(
            "/vision-worker.js",
            get(|| async {
                (
                    [(header::CONTENT_TYPE, "text/javascript; charset=utf-8")],
                    include_str!("../web/vision-worker.js"),
                )
            }),
        )
        .route("/api/models", get(list).post(manage))
        .route("/models/{name}", get(resource))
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
