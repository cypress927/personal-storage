//! A location is a capability limited to one pre-existing root. The caller
//! owns the backup policy and the content check after publication. This layer
//! never mirrors a tree, recursively deletes, or invents a missing root.
mod config;
mod local;
mod network;
#[cfg(test)]
mod tests;

use crate::core::{check_name, err, txt, Result};
use serde_json::Value;
use std::fs::{self, File};
use std::path::{Path, PathBuf};

pub use config::validate;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Entry {
    pub name: String,
    pub dir: bool,
    pub size: u64,
    /// A change hint, never proof of content equality.
    pub stamp: String,
}

pub fn helper(root: &Path) -> PathBuf {
    root.parent()
        .unwrap_or(root)
        .join("helpers")
        .join(if cfg!(windows) {
            "rclone.exe"
        } else {
            "rclone"
        })
}

// Use one portable namespace for files originating on any platform. Windows
// drive prefixes, devices, alternate data streams and trailing dots have
// special meanings even within a larger relative path.
fn segment(name: &str) -> Result<()> {
    check_name(name)?;
    let stem = name
        .split('.')
        .next()
        .unwrap_or_default()
        .trim_end()
        .to_ascii_uppercase();
    let device = matches!(
        stem.as_str(),
        "NUL" | "CON" | "AUX" | "PRN" | "CONIN$" | "CONOUT$"
    ) || ["COM", "LPT"].iter().any(|prefix| {
        stem.strip_prefix(prefix)
            .is_some_and(|suffix| suffix.chars().count() == 1 && "0123456789¹²³".contains(suffix))
    });
    if device || name.ends_with('.') || name.contains([':', '*', '?', '"', '<', '>', '|']) {
        return err("路径含设备名或特殊字符，无法安全备份");
    }
    Ok(())
}

pub fn safe(path: &str) -> Result<()> {
    if path.len() > 4096 || path.split('/').count() > 256 {
        return err("备份路径太长或目录层数太多");
    }
    path.split('/').try_for_each(segment)
}

pub struct Store {
    backend: Backend,
    read_only: bool,
}

enum Backend {
    Local(local::Directory),
    Network(Box<network::Remote>),
}

impl Store {
    pub fn new(root: &Path, config: &Value) -> Result<Self> {
        validate(root, config)?;
        let backend = if txt(config, "kind") == "local" {
            Backend::Local(local::Directory::open(
                root,
                Path::new(txt(config, "root")),
            )?)
        } else {
            Backend::Network(Box::new(network::Remote::open(root, config)?))
        };
        Ok(Self {
            backend,
            read_only: config["readOnly"].as_bool().unwrap_or(true),
        })
    }

    pub fn check_transfer(&mut self, check: impl Fn() -> Result<()> + Send + Sync + 'static) {
        match &mut self.backend {
            Backend::Network(remote) => remote.check = Some(Box::new(check)),
            Backend::Local(dir) => dir.check = Some(Box::new(check)),
        }
    }

    fn writable(&self, path: &str) -> Result<()> {
        if self.read_only {
            return err("此存储为只读，无法写入或清理");
        }
        safe(path)
    }

    /// Persist this alongside the connection to detect a replaced directory
    /// or an unmounted volume even across process restarts.
    pub fn anchor(&self) -> String {
        match &self.backend {
            Backend::Local(dir) => dir.id.clone(),
            Backend::Network(_) => String::new(),
        }
    }

    pub fn stat(&self, path: &str) -> Result<Option<Entry>> {
        safe(path)?;
        match &self.backend {
            Backend::Local(dir) => dir.stat(path),
            Backend::Network(remote) => remote.stat(path),
        }
    }

    pub fn list(&self, path: &str) -> Result<Vec<Entry>> {
        if !path.is_empty() {
            safe(path)?;
        }
        let mut entries = match &self.backend {
            Backend::Local(dir) => dir.list(path)?,
            Backend::Network(remote) => remote.list(path)?,
        };
        entries.sort_unstable_by(|a, b| a.name.cmp(&b.name));
        if entries.windows(2).any(|p| p[0].name == p[1].name) {
            return err("外部目录返回重名项目，无法确认来源");
        }
        Ok(entries)
    }

    /// A failed or interrupted read must not leave a partial file for a later
    /// command to mistake for the verified input of this backup.
    pub fn get(&self, path: &str, dest: &Path) -> Result<()> {
        let Some(entry) = self.stat(path)?.filter(|e| !e.dir) else {
            return err("找不到来源文件，请核对连接、路径和读取权限");
        };
        let out = File::create_new(dest)?;
        let result = (|| {
            match &self.backend {
                Backend::Local(dir) => dir.copy_out(path, &out, entry.size)?,
                Backend::Network(remote) => remote.copy_out(path, &out, entry.size)?,
            }
            if out.metadata()?.len() != entry.size || self.stat(path)?.as_ref() != Some(&entry) {
                return err("读取期间来源发生变化，本次未保存，请重新读取");
            }
            out.sync_all()?;
            Ok(())
        })();
        drop(out);
        if result.is_err() {
            let _ = fs::remove_file(dest);
        }
        result
    }

    pub fn put(&self, path: &str, source: &Path, replace: bool) -> Result<()> {
        self.writable(path)?;
        if self.stat(path)?.is_some_and(|e| e.dir || !replace) {
            return err("目标已存在，本次没有覆盖");
        }
        let input = local::input(source)?;
        if let Some((parent, _)) = path.rsplit_once('/') {
            self.mkdir(parent)?;
        }
        match &self.backend {
            Backend::Local(dir) => dir.put(path, input, replace),
            Backend::Network(remote) => remote.put(path, input, replace),
        }
    }

    pub fn mkdir(&self, path: &str) -> Result<()> {
        self.writable(path)?;
        match &self.backend {
            Backend::Local(dir) => dir.mkdir(path),
            Backend::Network(remote) => remote.mkdir(path),
        }
    }

    pub fn remove(&self, path: &str) -> Result<()> {
        self.delete(path, false)
    }

    pub fn rmdir(&self, path: &str) -> Result<()> {
        self.delete(path, true)
    }

    fn delete(&self, path: &str, directory: bool) -> Result<()> {
        self.writable(path)?;
        let Some(entry) = self.stat(path)? else {
            return Ok(());
        };
        if entry.dir != directory {
            return err("目标类型已变化，已停止清理");
        }
        match &self.backend {
            Backend::Local(dir) => dir.delete(path, directory),
            Backend::Network(remote) => remote.delete(path, directory),
        }
    }
}
