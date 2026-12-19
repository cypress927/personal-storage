//! Each invocation reads one already-open object. Never pass a user's name,
//! URL or filesystem path to either FFmpeg program.
use crate::core::{err, token, Result};
use crate::upload;
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::{Duration, Instant};

fn ordinary(path: &Path, directory: bool) -> bool {
    let Ok(meta) = path.symlink_metadata() else {
        return false;
    };
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if meta.file_attributes() & 0x400 != 0 {
            return false;
        }
    }
    if directory {
        meta.is_dir()
    } else {
        meta.is_file() && meta.len() > 0
    }
}

fn helper(root: &Path, name: &str) -> Result<PathBuf> {
    let folder = root.parent().unwrap_or(root).join("helpers");
    let mut path = folder.join(name);
    if cfg!(windows) && name != "ggml-base.bin" {
        path.set_extension("exe");
    }
    if !ordinary(&folder, true) || !ordinary(&path, false) {
        return err(if matches!(name, "whisper-cli" | "ggml-base.bin") {
            "缺少语音工具，请在程序旁的 helpers 安装 whisper-cli 和 ggml-base.bin 后重试"
        } else {
            "缺少视频工具，请在程序旁的 helpers 安装 FFmpeg 和 FFprobe 后重试"
        });
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if name != "ggml-base.bin" && path.metadata()?.permissions().mode() & 0o111 == 0 {
            return err("本机视频或语音工具没有执行权限，请修复后重试");
        }
    }
    Ok(path)
}

pub(crate) fn available(root: &Path, speech: bool) -> bool {
    helper(root, "ffmpeg").is_ok()
        && helper(root, "ffprobe").is_ok()
        && (!speech
            || (helper(root, "whisper-cli").is_ok() && helper(root, "ggml-base.bin").is_ok()))
}

pub(crate) fn cleanup(root: &Path) -> Result<()> {
    for entry in fs::read_dir(root.join("maintenance"))? {
        let entry = entry?;
        if entry
            .file_name()
            .to_str()
            .and_then(|s| s.strip_prefix("video-"))
            .is_some_and(|suffix| {
                suffix.len() == 64 && suffix.bytes().all(|b| b.is_ascii_hexdigit())
            })
            && ordinary(&entry.path(), true)
        {
            fs::remove_dir_all(entry.path())?;
        }
    }
    Ok(())
}

pub(super) struct Work<'a> {
    root: &'a Path,
    source: &'a Path,
    pub dir: PathBuf,
}

impl Drop for Work<'_> {
    fn drop(&mut self) {
        if let Err(error) = fs::remove_dir_all(&self.dir) {
            eprintln!("视频临时目录将在下次启动时重试清理，{error}");
        }
    }
}

impl<'a> Work<'a> {
    pub fn new(root: &'a Path, source: &'a Path) -> Result<Self> {
        let key = source
            .file_name()
            .and_then(|v| v.to_str())
            .unwrap_or_default();
        if source != upload::object_path(root, key)?
            || !ordinary(&root.join("objects"), true)
            || !ordinary(&root.join("maintenance"), true)
            || !ordinary(source, false)
        {
            return err("视频原件或临时目录不可用，请检查本机存储");
        }
        let dir = root.join("maintenance").join(format!("video-{}", token()));
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            fs::DirBuilder::new().mode(0o700).create(&dir)?;
        }
        #[cfg(not(unix))]
        fs::create_dir(&dir)?;
        Ok(Self { root, source, dir })
    }

    fn command(&self, name: &str) -> Result<Command> {
        let mut cmd = Command::new(std::path::absolute(helper(self.root, name)?)?);
        cmd.current_dir(&self.dir)
            .env_clear()
            .stdin(Stdio::null())
            .stderr(Stdio::null());
        #[cfg(windows)]
        for key in ["SystemRoot", "WINDIR"] {
            if let Some(value) = std::env::var_os(key) {
                cmd.env(key, value);
            }
        }
        for key in [
            "HOME",
            "USERPROFILE",
            "TMPDIR",
            "TEMP",
            "TMP",
            "XDG_CACHE_HOME",
            "XDG_CONFIG_HOME",
        ] {
            cmd.env(key, &self.dir);
        }
        Ok(cmd)
    }

    pub fn speech(&self) -> Result<Command> {
        let mut cmd = self.command("whisper-cli")?;
        cmd.arg("-m")
            .arg(std::path::absolute(helper(self.root, "ggml-base.bin")?)?);
        Ok(cmd)
    }

    pub fn decoder(&self, probe: bool) -> Result<Command> {
        let mut cmd = self.command(if probe { "ffprobe" } else { "ffmpeg" })?;
        if !probe {
            cmd.args(["-nostdin", "-filter_threads", "1"]);
        }
        if !ordinary(self.source, false) {
            return err("视频原件已变化，请刷新后重试");
        }
        // fd: is seekable on a regular file. Input protocols exclude even
        // file:, so playlists and external references cannot read other data.
        cmd.stdin(File::open(self.source)?).args([
            "-v",
            "error",
            "-max_alloc",
            "134217728",
            "-threads",
            "1",
            "-max_pixels",
            "33554432",
            "-max_streams",
            "32",
            "-probesize",
            "8388608",
            "-analyzeduration",
            "5000000",
            "-protocol_whitelist",
            "fd",
            "-format_whitelist",
            "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi",
        ]);
        Ok(cmd)
    }
}

pub(super) fn run(cmd: &mut Command, seconds: u64, limit: u64, failure: &str) -> Result<Vec<u8>> {
    run_while(cmd, seconds, limit, failure, || Ok(true))
}

pub(super) fn run_while(
    cmd: &mut Command,
    seconds: u64,
    limit: u64,
    failure: &str,
    check: impl Fn() -> Result<bool>,
) -> Result<Vec<u8>> {
    cmd.stdout(if limit > 0 {
        Stdio::piped()
    } else {
        Stdio::null()
    });
    capture_while(cmd, seconds, failure, check, |stream| {
        let mut data = Vec::new();
        if let Some(stream) = stream {
            stream.take(limit + 1).read_to_end(&mut data)?;
            if data.len() as u64 > limit {
                return err("视频工具的输出超出大小上限");
            }
        }
        Ok(data)
    })
}

// The reader may block on a slow or broken decoder. Keep the deadline and
// task cancellation on a separate thread and reap the child before returning.
pub(super) fn capture_while<T: Send>(
    cmd: &mut Command,
    seconds: u64,
    failure: &str,
    check: impl Fn() -> Result<bool>,
    consume: impl FnOnce(Option<ChildStdout>) -> Result<T> + Send,
) -> Result<T> {
    if !check()? {
        return err("索引任务已变更");
    }
    let Ok(mut child) = cmd.spawn() else {
        return err("无法启动视频或语音工具，请检查工具版本和执行权限后重试");
    };
    let stream = child.stdout.take();
    let deadline = Instant::now() + Duration::from_secs(seconds);
    let aborted = AtomicBool::new(false);
    thread::scope(|scope| {
        let reader = scope.spawn(|| {
            let result = consume(stream);
            aborted.store(result.is_err(), Ordering::Release);
            result
        });
        let status = (|| -> Result<_> {
            let mut poll = Instant::now() + Duration::from_millis(400);
            loop {
                if let Some(status) = child.try_wait()? {
                    return Ok(status.success());
                }
                if aborted.load(Ordering::Acquire) {
                    return Ok(false);
                }
                if Instant::now() >= deadline {
                    return err("本机视频或语音处理超时，请检查系统负载后重试");
                }
                if Instant::now() >= poll {
                    if !check()? {
                        return err("索引任务已变更");
                    }
                    poll = Instant::now() + Duration::from_millis(400);
                }
                thread::sleep(Duration::from_millis(20));
            }
        })();
        if !matches!(status, Ok(true)) {
            let _ = child.kill();
            let _ = child.wait();
        }
        let result = reader.join();
        let success = status?;
        let Ok(result) = result else {
            return err("视频工具的输出中断，请重试");
        };
        let data = result?;
        if !success {
            return err(failure);
        }
        Ok(data)
    })
}
