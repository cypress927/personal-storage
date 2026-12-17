//! Only a fixed helper and a small set of commands. Never splice credentials
//! into a URI, argument, config file or error report. The configured server
//! must enforce its own directory restrictions and limit other writers.
use super::{config, helper, local, segment, Entry};
use crate::core::{err, token, txt, Result};
use serde_json::Value;
use std::{
    collections::BTreeMap,
    fs::File,
    io::{Read, Write},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    thread,
    time::{Duration, Instant},
};

const LIST_LIMIT: u64 = 32 * 1024 * 1024;
const CONTROL: Duration = Duration::from_secs(60);
const TRANSFER: Duration = Duration::from_secs(24 * 3600);

pub(super) struct Remote {
    pub(super) check: Option<Box<dyn Fn() -> Result<()> + Send + Sync>>,
    exe: PathBuf,
    scratch: PathBuf,
    prefix: String,
    env: BTreeMap<String, String>,
}

pub(super) fn settings(v: &Value) -> Result<(String, BTreeMap<String, String>)> {
    let (host, port) = config::endpoint(v)?;
    let kind = txt(v, "kind");
    let root = txt(v, "root");
    let mut prefix = String::from("external:");
    let mut vars = BTreeMap::new();
    let mut set = |name: &str, value: &str| {
        vars.insert(format!("RCLONE_CONFIG_EXTERNAL_{name}"), value.to_owned());
    };
    set("TYPE", kind);
    set("USER", txt(v, "user"));
    if kind == "webdav" {
        set("URL", txt(v, "host"));
        set("VENDOR", "other");
        set("AUTH_REDIRECT", "false");
    } else {
        set("HOST", &host);
        set("PORT", &port.to_string());
        if kind == "sftp" {
            set("HOST_KEYS", &config::host_key(v)?);
            set("SHELL_TYPE", "none");
            set("SKIP_LINKS", "true");
            set("DISABLE_HASHCHECK", "true");
        } else {
            let share = txt(v, "share");
            prefix.push_str(share);
            if !root.is_empty() {
                prefix.push('/')
            }
            if !txt(v, "domain").is_empty() {
                set("DOMAIN", txt(v, "domain"))
            }
        }
    }
    prefix.push_str(root);
    Ok((prefix, vars))
}

impl Remote {
    pub(super) fn open(root: &Path, v: &Value) -> Result<Self> {
        let exe = helper(root);
        if !local::ordinary(exe.parent().unwrap())?.is_some_and(|m| m.is_dir())
            || !local::ordinary(&exe)?.is_some_and(|m| m.is_file())
        {
            return err("缺少网络助手，请用仓库工具安装 rclone，或使用已挂载的目录");
        }
        let scratch = root.join("remote-work");
        if !local::ordinary(&scratch)?.is_some_and(|m| m.is_dir()) {
            return err("网盘的备份工作目录不可用");
        }
        let (prefix, env) = settings(v)?;
        let mut remote = Self {
            check: None,
            exe,
            scratch,
            prefix,
            env,
        };
        // Older binaries can silently ignore the pinned host_keys option.
        let version = remote.required(&["version"])?;
        if version
            .split(|b| *b == b'\n')
            .next()
            .and_then(|s| std::str::from_utf8(s).ok())
            .map(str::trim)
            != Some("rclone v1.76.1")
        {
            return err("网络助手版本不匹配，请用仓库工具重新安装");
        }
        let pass = txt(v, "password");
        if !pass.is_empty() {
            let encoded = remote
                .run(&["obscure", "-"], None, None, Some(pass), CONTROL)?
                .and_then(|bytes| String::from_utf8(bytes).ok())
                .filter(|s| !s.trim().is_empty());
            let Some(encoded) = encoded else {
                return err("无法准备存储登录信息");
            };
            remote
                .env
                .insert("RCLONE_CONFIG_EXTERNAL_PASS".into(), encoded.trim().into());
        }
        let (host, port) = config::endpoint(v)?;
        config::resolve(&host, port)?;
        if !remote.stat("")?.is_some_and(|e| e.dir) {
            return err("外部存储根目录不存在，请核对地址、共享名和权限");
        }
        Ok(remote)
    }

    fn target(&self, path: &str) -> String {
        if path.is_empty() {
            return self.prefix.clone();
        }
        let sep = if self.prefix.ends_with([':', '/']) {
            ""
        } else {
            "/"
        };
        format!("{}{sep}{path}", self.prefix)
    }

    // File contents travel through file handles. Only bounded control output
    // (JSON, the helper version or an obscured password) is captured in RAM.
    fn run(
        &self,
        args: &[&str],
        source: Option<File>,
        sink: Option<File>,
        secret: Option<&str>,
        limit: Duration,
    ) -> Result<Option<Vec<u8>>> {
        let mut cmd = Command::new(&self.exe);
        cmd.env_clear().current_dir(&self.scratch);
        #[cfg(windows)]
        for key in ["SystemRoot", "WINDIR"] {
            if let Some(value) = std::env::var_os(key) {
                cmd.env(key, value);
            }
        }
        for name in [
            "HOME",
            "USERPROFILE",
            "TMPDIR",
            "TMP",
            "TEMP",
            "XDG_CACHE_HOME",
            "XDG_CONFIG_HOME",
        ] {
            cmd.env(name, &self.scratch);
        }
        cmd.envs(&self.env)
            .args(["--config=", "--cache-dir"])
            .arg(&self.scratch)
            .arg("--temp-dir")
            .arg(&self.scratch)
            .args([
                "--retries=1",
                "--low-level-retries=1",
                "--contimeout=10s",
                "--timeout=45s",
                "--checkers=1",
                "--transfers=1",
                "--stats=0",
                "--log-level=EMERGENCY",
            ])
            .args(args)
            .stderr(Stdio::null())
            .stdin(if secret.is_some() {
                Stdio::piped()
            } else {
                source.map_or_else(Stdio::null, Stdio::from)
            })
            .stdout(sink.map_or_else(Stdio::piped, Stdio::from));
        let Ok(mut child) = cmd.spawn() else {
            return err("无法启动网络助手，请检查版本和执行权限");
        };
        let output = child.stdout.take();
        let deadline = Instant::now() + limit;
        thread::scope(|scope| -> Result<_> {
            let reader = output.map(|stream| {
                scope.spawn(move || {
                    let mut data = Vec::new();
                    stream
                        .take(LIST_LIMIT + 1)
                        .read_to_end(&mut data)
                        .map(|_| data)
                })
            });
            let status = (|| -> Result<_> {
                if let Some(value) = secret {
                    let Some(mut stdin) = child.stdin.take() else {
                        return err("无法传递助手凭据");
                    };
                    writeln!(stdin, "{value}")?;
                }
                // A download or a staged upload is safe to interrupt. Once
                // publication starts, wait for the outcome before stopping.
                let interruptible = matches!(args.first(), Some(&"cat" | &"rcat"));
                let mut poll = Instant::now();
                loop {
                    if interruptible && Instant::now() >= poll {
                        if let Some(check) = &self.check {
                            check()?;
                        }
                        poll = Instant::now() + Duration::from_millis(400);
                    }
                    if let Some(status) = child.try_wait()? {
                        return Ok(status);
                    }
                    if Instant::now() >= deadline {
                        return err("存储连接超时，请检查网络后重试");
                    }
                    thread::sleep(Duration::from_millis(10));
                }
            })();
            if status.is_err() {
                let _ = child.kill();
                let _ = child.wait();
            }
            let mut data = Vec::new();
            if let Some(reader) = reader {
                let Ok(bytes) = reader.join() else {
                    return err("网络助手响应中断");
                };
                data = bytes?;
                if data.len() as u64 > LIST_LIMIT {
                    return err("单个目录的清单太大，请选择更小的子目录");
                }
            }
            match status?.code() {
                Some(0) => Ok(Some(data)),
                Some(3 | 4) => Ok(None),
                Some(10) => err("远端传输超时，请检查网络后重试"),
                _ => err("存储操作失败，请核对网络、地址、登录凭据、主机密钥与存储权限"),
            }
        })
    }

    fn required(&self, args: &[&str]) -> Result<Vec<u8>> {
        self.execute(args, None, CONTROL)
    }

    fn execute(&self, args: &[&str], input: Option<File>, limit: Duration) -> Result<Vec<u8>> {
        match self.run(args, input, None, None, limit)? {
            Some(data) => Ok(data),
            None => err("外部文件或目录不存在，请核对路径"),
        }
    }

    pub(super) fn list(&self, path: &str) -> Result<Vec<Entry>> {
        let bytes = self.required(&["lsjson", "--no-mimetype", &self.target(path)])?;
        let Ok(items) = serde_json::from_slice::<Vec<Value>>(&bytes) else {
            return err("外部目录清单无法读取");
        };
        items
            .iter()
            .map(|v| {
                let name = txt(v, "Name");
                segment(name)?;
                if name != txt(v, "Path") {
                    return err("外部目录清单返回了越界路径");
                }
                entry(v)
            })
            .collect()
    }

    pub(super) fn stat(&self, path: &str) -> Result<Option<Entry>> {
        let Some(bytes) = self.run(
            &["lsjson", "--stat", "--no-mimetype", &self.target(path)],
            None,
            None,
            None,
            CONTROL,
        )?
        else {
            return Ok(None);
        };
        let Ok(v) = serde_json::from_slice::<Value>(&bytes) else {
            return err("外部项目属性无法读取");
        };
        let mut result = entry(&v)?;
        // Some backends report an empty basename for a directory stat.
        if let Some(name) = path.rsplit('/').next() {
            if !path.is_empty() && !result.name.is_empty() && result.name != name {
                return err("存储返回的名称和指定路径不一致");
            }
            result.name = name.into();
        }
        Ok(Some(result))
    }

    pub(super) fn mkdir(&self, path: &str) -> Result<()> {
        self.required(&["mkdir", &self.target(path)])?;
        Ok(())
    }

    pub(super) fn copy_out(&self, path: &str, out: &File, size: u64) -> Result<()> {
        let count = size.saturating_add(1).to_string();
        if self
            .run(
                &["cat", "--count", &count, &self.target(path)],
                None,
                Some(out.try_clone()?),
                None,
                TRANSFER,
            )?
            .is_none()
        {
            return err("无法读取外部来源");
        }
        Ok(())
    }

    pub(super) fn delete(&self, path: &str, dir: bool) -> Result<()> {
        if dir && !self.list(path)?.is_empty() {
            return err("目录仍有内容，未删除");
        }
        let op = if dir { "rmdir" } else { "deletefile" };
        self.required(&[op, &self.target(path)])?;
        Ok(())
    }

    /// Keep the previous version until the server acknowledges the move.
    /// A failed response can mean the move succeeded. Never roll it back
    /// blindly or delete the last known good copy on an unreachable server.
    pub(super) fn put(&self, path: &str, source: File, replace: bool) -> Result<()> {
        let before = self.stat(path)?;
        if replace && before.is_none() {
            return err("更新前目标已移走，请核对后重试");
        }
        if before.as_ref().is_some_and(|e| e.dir || !replace) {
            return err("目标已存在，本次没有覆盖");
        }
        let dir = path.rsplit_once('/').map_or("", |(d, _)| &path[..=d.len()]);
        let stem = format!("{dir}.cloud-drive-{}", token());
        let tmp = format!("{stem}.part");
        let old = format!("{stem}.old");
        let src = self.target(&tmp);
        let dst = self.target(path);
        let backup = self.target(&old);
        let size = source.metadata()?.len();
        let mut saved = false;
        let publish = (|| {
            self.execute(
                &["rcat", "--size", &size.to_string(), &src],
                Some(source),
                TRANSFER,
            )?;
            if !self.stat(&tmp)?.is_some_and(|e| !e.dir && e.size == size)
                || self.stat(path)? != before
            {
                return err("传输期间数据或目标发生变化，本次未发布");
            }
            let option = if before.is_some() {
                self.execute(&["copyto", "--immutable", &dst, &backup], None, TRANSFER)?;
                saved = true;
                if self.stat(path)? != before {
                    return err("目标已变化，本次没有覆盖");
                }
                "--no-check-dest"
            } else {
                "--immutable"
            };
            self.execute(&["moveto", option, &src, &dst], None, TRANSFER)?;
            Ok(())
        })();
        if publish.is_err() {
            let _ = self.delete(&tmp, false);
        }
        if saved {
            let cleanup = if publish.is_ok() {
                self.delete(&old, false)
            } else {
                match self.stat(path) {
                    Ok(None) => self
                        .execute(&["moveto", "--immutable", &backup, &dst], None, TRANSFER)
                        .map(|_| ()),
                    Ok(current) if current == before => self.delete(&old, false),
                    _ => err("目标状态未确认"),
                }
            };
            if cleanup.is_err() {
                return err(&format!(
                    "未能确认原文件已安全替换或恢复，请核对目标和保留的临时副本 {old}"
                ));
            }
        }
        publish
    }
}

fn entry(v: &Value) -> Result<Entry> {
    let Some(dir) = v["IsDir"].as_bool() else {
        return err("外部存储未返回文件类型");
    };
    let size = if dir {
        0
    } else if let Some(n) = v["Size"].as_u64() {
        n
    } else {
        return err("远端没有提供有效的文件大小，无法核对配额");
    };
    Ok(Entry {
        name: txt(v, "Name").to_owned(),
        dir,
        size,
        stamp: txt(v, "ModTime").to_owned(),
    })
}
