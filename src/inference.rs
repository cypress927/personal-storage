//! A bounded, disposable process of this same executable hosts the bundled
//! WASM engines. No browser, Node install, script from an upload or LAN request
//! is involved. The child has no database handle and never publishes results.
use crate::core::{err, num, txt, Error, Result};
use crate::{models, upload};
use axum::http::StatusCode;
use image::ImageDecoder;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fs;
use std::path::Path;
use std::sync::Mutex;
use std::{
    io::{BufRead, BufReader, Read, Write},
    process::{Child, Command, Stdio},
    sync::mpsc,
    time::{Duration, Instant},
};

fn error(msg: &str) -> Error {
    Error(StatusCode::CONFLICT, msg.into())
}
pub fn pack(kind: &str) -> &'static str {
    match kind {
        "faces" => "faces",
        "ocr" => "ocr",
        _ => "clip",
    }
}

struct Worker {
    process: Child,
    pack: String,
    memory: i64,
    replies: mpsc::Receiver<String>,
    last: Instant,
    used: usize,
}
impl Drop for Worker {
    fn drop(&mut self) {
        let _ = self.process.kill();
        let _ = self.process.wait();
    }
}
static ENGINE: Mutex<Option<Worker>> = Mutex::new(None);
pub fn retire(stop: bool) {
    if let Ok(mut lock) = ENGINE.try_lock() {
        if stop
            || lock
                .as_ref()
                .is_some_and(|w| w.last.elapsed().as_secs() >= 60)
        {
            *lock = None;
        }
    }
}
fn launch(pack: &str, memory: i64) -> Result<Worker> {
    let mut child = Command::new(std::env::current_exe()?)
        .args(["--local-inference", pack, &memory.to_string()])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()?;
    let stdout = child.stdout.take().unwrap();
    let (tx, rx) = mpsc::sync_channel(1);
    std::thread::spawn(move || {
        for line in BufReader::new(stdout)
            .lines()
            .map_while(std::result::Result::ok)
        {
            if tx.send(line).is_err() {
                break;
            }
        }
    });
    Ok(Worker {
        process: child,
        pack: pack.to_string(),
        memory,
        replies: rx,
        last: Instant::now(),
        used: 0,
    })
}
pub fn predict(root: &Path, kind: &str, object: &str, query: &str, memory: i64) -> Result<Value> {
    run(
        root,
        kind,
        json!({"kind":kind,"object":object,"query":query}),
        memory,
    )
}

// Send only paths relative to the private work area. Requests from the HTTP
// API never control this field, including for text embeddings.
pub(crate) fn frame(root: &Path, kind: &str, path: &Path, memory: i64) -> Result<Value> {
    let relative = path
        .strip_prefix(root.join("maintenance"))
        .map_err(|_| error("抽帧目录异常"))?;
    run(root, kind, json!({"kind":kind,"frame":relative}), memory)
}

// A transient query passes only a 224×224 raster over the engine pipe.
// It has no object id and never needs a path on disk.
pub(crate) fn query_image(root: &Path, rgb: &[u8], memory: i64) -> Result<Vec<f64>> {
    if rgb.len() != 224 * 224 * 3 {
        return err("查询图片尺寸无效");
    }
    let mut result = run(
        root,
        "semantic",
        json!({"kind":"semantic","queryRgb":hex::encode(rgb)}),
        memory,
    )?;
    match serde_json::from_value::<Vec<f64>>(result["vector"].take()) {
        Ok(vector) if vector.len() == 512 && vector.iter().any(|&x| x != 0.) => Ok(vector),
        _ => err("无法分析查询图片，请检查中文图文模型"),
    }
}

fn run(root: &Path, kind: &str, data: Value, memory: i64) -> Result<Value> {
    let pack = pack(kind);
    if pack != "ocr" {
        models::model_dir(root, pack)?;
    }
    let mut guard = ENGINE.lock().unwrap();
    if !guard
        .as_ref()
        .is_some_and(|w| w.pack == pack && w.memory == memory && w.used < 100)
    {
        *guard = None;
        *guard = Some(launch(pack, memory)?);
    }
    let w = guard.as_mut().unwrap();
    let reply = match writeln!(w.process.stdin.as_mut().unwrap(), "{data}") {
        Ok(()) => w.replies.recv_timeout(Duration::from_secs(120)).ok(),
        Err(_) => None,
    };
    let Some(reply) = reply.and_then(|s| serde_json::from_str::<Value>(&s).ok()) else {
        *guard = None;
        return err("本机推理超时或中断，可重试");
    };
    w.last = Instant::now();
    w.used += 1;
    if let Some(issue) = reply["error"].as_str() {
        return err(issue);
    }
    Ok(reply["value"].clone())
}

fn pixels(root: &Path, v: &mut Value, memory: i64) -> Result<Vec<u8>> {
    let kind = txt(v, "kind");
    if kind == "text" {
        return Ok(vec![]);
    }
    if kind == "semantic" && v.get("queryRgb").is_some() {
        let raw = v["queryRgb"].take();
        let Ok(rgb) = hex::decode(raw.as_str().unwrap_or_default()) else {
            return err("查询图片无效");
        };
        if rgb.len() != 224 * 224 * 3 {
            return err("查询图片尺寸无效");
        }
        v["width"] = json!(224);
        v["height"] = json!(224);
        let mut rgba = Vec::with_capacity(224 * 224 * 4);
        for pixel in rgb.as_chunks::<3>().0 {
            rgba.extend_from_slice(pixel);
            rgba.push(255);
        }
        return Ok(rgba);
    }
    let path = if let Some(relative) = v["frame"].as_str() {
        let path = Path::new(relative);
        if !relative.starts_with("video-")
            || !path
                .components()
                .all(|c| matches!(c, std::path::Component::Normal(_)))
        {
            return err("视频帧路径异常");
        }
        root.join("maintenance").join(path)
    } else {
        upload::object_path(root, txt(v, "object"))?
    };
    let info = fs::symlink_metadata(&path)?;
    if !info.is_file() || (kind == "ocr" && info.len() > 32 * 1024 * 1024) {
        return err("无法读取图片，图片文字识别上限为 32 MiB");
    }
    let reader = image::ImageReader::open(path)?.with_guessed_format()?;
    let mut decoder = reader
        .into_decoder()
        .map_err(|_| error("本机无法解码该图片格式"))?;
    let (w, h) = decoder.dimensions();
    if w == 0
        || h == 0
        || u64::from(w) * u64::from(h) > (memory as u64 * 1024 * 1024 / 16).min(64_000_000)
    {
        return err("图片尺寸超出分析内存预算");
    }
    let orientation = decoder.orientation().ok();
    let mut image =
        image::DynamicImage::from_decoder(decoder).map_err(|_| error("图片解码失败"))?;
    if let Some(o) = orientation {
        image.apply_orientation(o)
    }
    let limit = if kind == "ocr" { 3200 } else { 1280 };
    let filter = image::imageops::FilterType::Triangle;
    if matches!(kind, "semantic" | "scenes") {
        image = image.resize_exact(224, 224, filter)
    } else if image.width().max(image.height()) > limit {
        image = image.resize(limit, limit, filter)
    }
    v["width"] = image.width().into();
    v["height"] = image.height().into();
    let mut bytes = image.into_rgba8().into_raw();
    for pixel in bytes.as_chunks_mut::<4>().0 {
        let alpha = u16::from(pixel[3]);
        if alpha != 255 {
            for c in &mut pixel[..3] {
                *c = (255 - (255 - u16::from(*c)) * alpha / 255) as u8
            }
            pixel[3] = 255;
        }
    }
    Ok(bytes)
}

fn eval(scope: &mut v8::PinScope, code: &str) -> Result<String> {
    v8::tc_scope!(let tc, scope);
    let source = v8::String::new(tc, code).ok_or_else(|| error("引擎脚本过大"))?;
    if let Some(value) = v8::Script::compile(tc, source, None).and_then(|s| s.run(tc)) {
        if value.is_string() {
            return Ok(value.to_rust_string_lossy(tc));
        }
        return Ok(String::new());
    }
    let msg = tc
        .exception()
        .map(|e| e.to_rust_string_lossy(tc))
        .unwrap_or_default();
    eprintln!("引擎启动失败 {msg}");
    err("无法运行本机分析引擎")
}
fn put(
    scope: &mut v8::PinScope,
    ctx: v8::Local<v8::Context>,
    name: &str,
    bytes: Vec<u8>,
) -> Result<()> {
    let key = v8::String::new(scope, name).unwrap();
    let len = bytes.len();
    let data = v8::ArrayBuffer::new_backing_store_from_vec(bytes).make_shared();
    let buffer = v8::ArrayBuffer::with_backing_store(scope, &data);
    let array =
        v8::Uint8Array::new(scope, buffer, 0, len).ok_or_else(|| error("无法传递模型资源"))?;
    if ctx.global(scope).set(scope, key.into(), array.into()) != Some(true) {
        return err("无法载入本机模型");
    }
    Ok(())
}

fn load(
    scope: &mut v8::PinScope,
    ctx: v8::Local<v8::Context>,
    dir: &Path,
    pack: &str,
) -> Result<()> {
    eval(scope, include_str!("engine.js"))?;
    eval(scope, include_str!("photo-engine.js"))?;
    if pack == "ocr" {
        for (lang, gz) in [
            (
                "chi_sim",
                &include_bytes!("../web/ocr/chi_sim.traineddata.gz")[..],
            ),
            ("eng", &include_bytes!("../web/ocr/eng.traineddata.gz")[..]),
        ] {
            let mut bytes = vec![];
            flate2::read::GzDecoder::new(gz).read_to_end(&mut bytes)?;
            put(scope, ctx, lang, bytes)?;
            eval(scope, &format!("assets.{lang}={lang}"))?;
        }
        eval(
            scope,
            include_str!("../web/ocr/tesseract-core-lstm.wasm.js"),
        )?;
    } else {
        // Read and authenticate the exact bytes before evaluating any code.
        let manifest: Vec<Value> =
            serde_json::from_str(include_str!("../tools/models.json")).unwrap();
        for item in manifest.iter().filter(|x| x["pack"] == pack) {
            let name = txt(item, "name");
            if name.ends_with("LICENSE") {
                continue;
            }
            let path = dir.join(name);
            let meta = fs::symlink_metadata(&path)?;
            if !meta.is_file() || meta.len() != num(item, "size") as u64 {
                return err("模型文件异常");
            }
            let bytes = fs::read(path)?;
            if hex::encode(Sha256::digest(&bytes)) != txt(item, "sha256") {
                return err("模型文件校验失败");
            }
            if name.ends_with(".js") || name.ends_with(".mjs") {
                let script = String::from_utf8(bytes).map_err(|_| error("模型脚本格式错误"))?;
                // The pinned ORT distribution uses a dynamic import. Resolve
                // the one bundled factory directly in this isolated context.
                match name {
                    "ort-wasm-simd-threaded.mjs" => eval(
                        scope,
                        &script
                            .split("export default")
                            .next()
                            .unwrap()
                            .replace("import.meta.url", "'file:///models/'"),
                    )?,
                    "ort.wasm.min.js" => eval(
                        scope,
                        &script.replace(
                            "(await import(/*webpackIgnore:true*/e)).default",
                            "ortWasmThreaded",
                        ),
                    )?,
                    "face-api.min.js" => eval(scope, &script)?,
                    _ => return err("不支持的模型脚本"),
                };
            } else {
                put(scope, ctx, "resource", bytes)?;
                eval(scope, &format!("assets['{name}']=resource;resource=null"))?;
            }
        }
    }
    Ok(())
}

pub fn child(pack_name: &str, memory: i64) -> Result<()> {
    let dir = std::env::current_exe()?.parent().unwrap().to_owned();
    let root = dir.join("data");
    if pack_name != "ocr" {
        models::model_dir(&root, pack_name)?;
    }
    let platform = v8::new_default_platform(2, false).make_shared();
    v8::V8::initialize_platform(platform);
    v8::V8::initialize();
    let mut isolate = v8::Isolate::new(
        v8::CreateParams::default().heap_limits(0, (memory as usize / 2) * 1024 * 1024),
    );
    v8::scope!(let handle,&mut isolate);
    let ctx = v8::Context::new(handle, Default::default());
    let scope = &mut v8::ContextScope::new(handle, ctx);
    load(scope, ctx, &dir.join("models"), pack_name)?;
    for line in std::io::stdin().lock().lines() {
        let mut v: Value = serde_json::from_str(&line?).map_err(|_| error("任务格式无效"))?;
        let result = (|| -> Result<Value> {
            if pack(txt(&v, "kind")) != pack_name {
                return err("模型类型不匹配");
            }
            let data = pixels(&root, &mut v, memory)?;
            v8::scope!(let local,scope);
            put(local, ctx, "input", data)?;
            put(local, ctx, "requestBytes", v.to_string().into_bytes())?;
            eval(local,"globalThis.answer=null; perform(JSON.parse(new TextDecoder().decode(requestBytes)),input).then(value=>answer=JSON.stringify({value}), e=>answer=JSON.stringify({error:String(e.message||e).slice(0,200)}));input=null")?;
            loop {
                local.perform_microtask_checkpoint();
                let out = eval(local, "answer")?;
                if !out.is_empty() {
                    return serde_json::from_str(&out).map_err(|_| error("引擎返回无效结果"));
                }
                if !v8::Platform::pump_message_loop(&v8::V8::get_current_platform(), local, false) {
                    std::thread::sleep(Duration::from_millis(5));
                }
            }
        })();
        // Only the parent reads this private pipe. If it went away during
        // inference, the worker has no recipient and must release the executable.
        let reply = result.unwrap_or_else(|e| json!({"error":e.1}));
        if writeln!(std::io::stdout().lock(), "{reply}").is_err() {
            break;
        }
    }
    Ok(())
}
