//! One explicitly requested network operation at a time. No URLs, paths,
//! archive names, or expected hashes are accepted from a client.
use super::{folder, metadata, size, valid, verified, Resource, MANIFEST};
use crate::core::{err, room, token, Error, Result};
use crate::App;
use axum::http::StatusCode;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fs;
use std::io::Write;
use std::path::Path;
use std::sync::Mutex;
use std::time::Duration;
use std::{collections::HashMap, fs::File, io::Read, sync::LazyLock};
use url::Url;

#[derive(serde::Deserialize)]
struct Archive {
    url: String,
    size: u64,
    sha256: String,
    members: HashMap<String, String>,
}

#[derive(serde::Deserialize)]
struct Sources {
    urls: HashMap<String, String>,
    archives: HashMap<String, Archive>,
    redirects: Vec<String>,
}

static SOURCES: LazyLock<Sources> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../tools/model-sources.json")).expect("模型来源清单无效")
});

#[derive(serde::Serialize)]
struct Job {
    id: String,
    pack: String,
    phase: &'static str,
    received: u64,
    total: u64,
    message: String,
}

impl Job {
    fn running(&self) -> bool {
        matches!(self.phase, "downloading" | "cancelling" | "publishing")
    }
}

static JOB: Mutex<Option<Job>> = Mutex::new(None);
pub(super) fn progress() -> Value {
    json!(&*JOB.lock().unwrap())
}

pub(super) fn busy() -> bool {
    JOB.lock().unwrap().as_ref().is_some_and(Job::running)
}

pub(super) fn forget(pack: &str) {
    let mut state = JOB.lock().unwrap();
    if state
        .as_ref()
        .is_some_and(|j| j.pack == pack && !j.running())
    {
        *state = None;
    }
}

pub(super) fn cancel(pack: &str, id: &str) -> Result<()> {
    let mut state = JOB.lock().unwrap();
    let Some(j) = state.as_mut().filter(|j| j.pack == pack && j.id == id) else {
        return err("下载任务已变化，请刷新模型状态");
    };
    if j.phase == "publishing" {
        return err("模型正在安装，请等待完成");
    }
    if j.running() {
        j.phase = "cancelling";
        j.message = "正在取消下载".into();
    }
    Ok(())
}

pub(crate) fn shutdown() {
    if let Some(job) = JOB.lock().unwrap().as_mut() {
        if job.phase == "downloading" {
            job.phase = "cancelling";
        }
    }
}

fn update(f: impl FnOnce(&mut Job)) -> Result<()> {
    let mut state = JOB.lock().unwrap();
    let Some(j) = state.as_mut().filter(|j| j.phase == "downloading") else {
        return err("已取消下载");
    };
    f(j);
    Ok(())
}

const STAGE: &str = ".cloud-drive-download-";

fn cleanup(scratch: &Path) -> Result<()> {
    if !metadata(scratch)?.is_some_and(|m| m.is_dir()) {
        return Ok(());
    }
    // Only files created by this installer may be removed. Unknown entries
    // (including symlinks and junctions) must never be followed recursively.
    for name in MANIFEST
        .iter()
        .map(|r| r.name.as_str())
        .chain(["resources.tgz"])
    {
        let path = scratch.join(name);
        if metadata(&path)?.is_some_and(|m| m.is_file()) {
            fs::remove_file(&path)?;
        }
    }
    fs::remove_dir(scratch)?;
    Ok(())
}

pub(crate) fn recover(root: &Path) {
    let Ok(dir) = folder(root) else {
        return;
    };
    let Ok(entries) = fs::read_dir(&dir) else {
        return;
    };
    for entry in entries.flatten() {
        if entry
            .file_name()
            .to_str()
            .and_then(|name| name.strip_prefix(STAGE))
            .is_some_and(|s| s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit()))
        {
            if let Err(e) = cleanup(&entry.path()) {
                eprintln!("模型下载暂存目录未清理 {e:?}");
            }
        }
    }
}

// This entry point runs under the management lock. The background worker
// takes its own shutdown permit and never holds the database during I/O.
pub(super) fn start(app: &App, dir: &Path, pack: &str) -> Result<()> {
    let mut missing = Vec::new();
    for r in MANIFEST.iter().filter(|r| r.pack == pack) {
        if !valid(dir, r, false)? {
            missing.push(r);
        }
    }
    if missing.is_empty() {
        forget(pack);
        return Ok(());
    }
    if metadata(dir)?.is_none() {
        fs::create_dir(dir)?;
    }
    let archive = &SOURCES.archives[pack];
    let needs_archive = missing
        .iter()
        .any(|r| archive.members.contains_key(&r.name));
    let archive_bytes = if needs_archive { archive.size } else { 0 };
    let total = archive_bytes
        + missing
            .iter()
            .filter(|r| SOURCES.urls.contains_key(&r.name))
            .map(|r| r.size)
            .sum::<u64>();
    room(
        dir,
        archive_bytes + missing.iter().map(|r| r.size).sum::<u64>(),
    )?;
    let permit = app.workers.clone().try_acquire_owned().map_err(|_| {
        Error(
            StatusCode::SERVICE_UNAVAILABLE,
            "服务繁忙，请稍后重试下载".into(),
        )
    })?;
    let id = token();
    let dest = dir.to_owned();
    let scratch = dest.join(format!("{STAGE}{id}"));
    fs::create_dir(&scratch)?;
    *JOB.lock().unwrap() = Some(Job {
        id,
        pack: pack.to_owned(),
        phase: "downloading",
        received: 0,
        total,
        message: "正在连接模型来源".into(),
    });
    tokio::task::spawn_blocking(move || {
        let _permit = permit;
        let result = std::panic::catch_unwind(|| {
            install(&dest, &scratch, &missing, needs_archive.then_some(archive))
        })
        .unwrap_or_else(|_| err("下载任务中断，请重试"));
        let removed = cleanup(&scratch);
        let mut state = JOB.lock().unwrap();
        let j = state.as_mut().expect("模型任务未登记");
        let (phase, msg) = match result {
            Ok(()) => ("done", "下载和校验完成".into()),
            Err(_) if j.phase == "cancelling" => ("cancelled", "已取消下载".into()),
            Err(e) => ("failed", e.1),
        };
        j.phase = phase;
        j.message = msg;
        if removed.is_err() {
            j.message.push_str("。暂存未完全清理，下次启动会重试");
        }
    });
    Ok(())
}

fn bad_source() -> Error {
    Error(
        StatusCode::CONFLICT,
        "模型来源或重定向无效，已停止下载".into(),
    )
}

fn redirect(current: &Url, target: &str) -> Result<Url> {
    let next = current.join(target).map_err(|_| bad_source())?;
    for address in [current, &next] {
        if address.scheme() != "https"
            || address.port_or_known_default() != Some(443)
            || !address.username().is_empty()
            || address.password().is_some()
            || !SOURCES
                .redirects
                .iter()
                .any(|host| Some(host.as_str()) == address.host_str())
        {
            return Err(bad_source());
        }
    }
    Ok(next)
}

fn transfer(mut from: impl Read, to: &Path, length: u64, sha: &str, network: bool) -> Result<()> {
    let mut file = File::create_new(to)?;
    let mut bytes = 0;
    let mut buffer = vec![0; 128 * 1024];
    let mut digest = Sha256::new();
    loop {
        let n = from
            .read(&mut buffer)
            .map_err(|_| Error(StatusCode::CONFLICT, "模型数据读取中断，请重试下载".into()))?;
        if n == 0 {
            break;
        }
        bytes += n as u64;
        if bytes > length {
            return err("模型文件超过预期大小，已停止下载");
        }
        update(|job| {
            if network {
                job.received += n as u64;
            }
        })?;
        digest.update(&buffer[..n]);
        file.write_all(&buffer[..n])?;
    }
    if bytes != length || hex::encode(digest.finalize()) != sha {
        return err("模型长度或 SHA-256 校验失败，请重试或使用离线安装");
    }
    file.sync_all()?;
    Ok(())
}

fn download(agent: &ureq::Agent, source: &str, path: &Path, length: u64, sha: &str) -> Result<()> {
    let mut url = Url::parse(source).map_err(|_| bad_source())?;
    for _ in 0..6 {
        update(|j| {
            j.message = format!("正在下载 {}", path.file_name().unwrap().to_string_lossy())
        })?;
        let res = agent.get(url.as_str()).call().map_err(|_| {
            Error(
                StatusCode::CONFLICT,
                format!(
                    "无法连接 {}，请检查网络后重试或离线安装",
                    url.host_str().unwrap_or_default()
                ),
            )
        })?;
        if res.status().is_redirection() {
            let target = res
                .headers()
                .get("location")
                .and_then(|v| v.to_str().ok())
                .ok_or_else(bad_source)?;
            url = redirect(&url, target)?;
        } else if res.status() == StatusCode::OK {
            return transfer(res.into_body().into_reader(), path, length, sha, true);
        } else {
            return err(&format!(
                "模型来源返回 HTTP {}，请稍后重试或离线安装",
                res.status().as_u16()
            ));
        }
    }
    Err(bad_source())
}

// Read only named ordinary files from a verified archive. Never pass member
// paths to the filesystem and never extract arbitrary directories or links.
fn unpack(scratch: &Path, missing: &[&Resource], archive: &Archive, tgz: &Path) -> Result<()> {
    let input = flate2::read::GzDecoder::new(File::open(tgz)?);
    let mut tar = tar::Archive::new(input.take(512 * 1024 * 1024));
    for entry in tar.entries()? {
        update(|_| {})?;
        let mut entry = entry?;
        let Some(item) = missing.iter().find(|r| {
            archive
                .members
                .get(&r.name)
                .is_some_and(|name| entry.path_bytes().as_ref() == name.as_bytes())
        }) else {
            continue;
        };
        if !entry.header().entry_type().is_file() || entry.size() != item.size {
            return err("模型压缩包内容与清单不符");
        }
        transfer(
            &mut entry,
            &scratch.join(&item.name),
            item.size,
            &item.sha256,
            false,
        )?;
    }
    Ok(())
}

fn install(
    dest: &Path,
    scratch: &Path,
    missing: &[&Resource],
    archive: Option<&Archive>,
) -> Result<()> {
    let agent: ureq::Agent = ureq::Agent::config_builder()
        .https_only(true)
        .max_redirects(0)
        .http_status_as_error(false)
        .timeout_resolve(Some(Duration::from_secs(10)))
        .timeout_connect(Some(Duration::from_secs(15)))
        .timeout_per_read(Some(Duration::from_secs(20)))
        .timeout_recv_response(Some(Duration::from_secs(30)))
        .timeout_global(Some(Duration::from_secs(1800)))
        .build()
        .into();
    for item in missing {
        if let Some(url) = SOURCES.urls.get(&item.name) {
            download(
                &agent,
                url,
                &scratch.join(&item.name),
                item.size,
                &item.sha256,
            )?;
        }
    }
    if let Some(archive) = archive {
        let tgz = scratch.join("resources.tgz");
        download(&agent, &archive.url, &tgz, archive.size, &archive.sha256)?;
        update(|j| j.message = "正在校验压缩包内容".into())?;
        unpack(scratch, missing, archive, &tgz)?;
    }
    if !metadata(dest)?.is_some_and(|m| m.is_dir())
        || !metadata(scratch)?.is_some_and(|m| m.is_dir())
    {
        return err("模型目录发生变化，已停止安装");
    }
    for item in missing {
        verified(scratch, item)?;
        size(dest, item)?;
    }
    update(|j| {
        j.phase = "publishing";
        j.message = "正在安装已校验的模型".into();
    })?;
    for item in missing {
        fs::rename(scratch.join(&item.name), dest.join(&item.name))?;
    }
    for item in MANIFEST.iter().filter(|r| r.pack == missing[0].pack) {
        if !valid(dest, item, false)? {
            return err("模型文件发生变化，请重试或离线安装");
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{redirect, Url, MANIFEST, SOURCES};
    #[test]
    fn pinned_sources_are_complete_and_exclusive() {
        for r in MANIFEST.iter() {
            let archive = &SOURCES.archives[&r.pack];
            assert_eq!(archive.sha256.len(), 64);
            assert!(archive.size > 0);
            assert!(archive.url.starts_with("https://registry.npmjs.org/"));
            assert_ne!(
                SOURCES.urls.contains_key(&r.name),
                archive.members.contains_key(&r.name)
            );
        }
        assert!(SOURCES
            .urls
            .values()
            .all(|s| s.starts_with("https://raw.githubusercontent.com/")
                || s.starts_with("https://huggingface.co/")));
        let base = Url::parse("https://huggingface.co/a/b").unwrap();
        assert!(redirect(&base, "/api/resolve-cache/model").is_ok());
        assert!(redirect(&base, "https://cas-bridge.xethub.hf.co/x?q=2").is_ok());
        for bad in [
            "http://huggingface.co/",
            "https://huggingface.co.com/",
            "//other.invalid/a",
            "https://a@huggingface.co",
            "https://huggingface.co:8888/x",
        ] {
            assert!(redirect(&base, bad).is_err());
        }
    }
}
