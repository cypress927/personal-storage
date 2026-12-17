//! Mounted storage is a user-selected existing directory. Never create or
//! recreate its root, and never follow links encountered inside it.
use super::{config, segment, Entry};
use crate::core::{err, sync_dir, token, Result};
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{self, Read, Write};
#[cfg(unix)]
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
#[cfg(windows)]
use std::os::windows::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

pub(super) struct Directory {
    base: PathBuf,
    pub(super) id: String,
    pub(super) check: Option<Box<dyn Fn() -> Result<()> + Send + Sync>>,
}

#[cfg(unix)]
fn identity(_: &Path, m: &Metadata) -> Result<String> {
    Ok(format!("unix:{}:{}", m.dev(), m.ino()))
}

#[cfg(windows)]
fn handle_info(
    file: &File,
) -> Result<windows_sys::Win32::Storage::FileSystem::BY_HANDLE_FILE_INFORMATION> {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Storage::FileSystem::GetFileInformationByHandle;
    let mut info = std::mem::MaybeUninit::uninit();
    // SAFETY: the handle stays open for the duration of the call and Windows
    // initializes the entire structure on success.
    unsafe {
        if GetFileInformationByHandle(file.as_raw_handle(), info.as_mut_ptr()) == 0 {
            return Err(io::Error::last_os_error().into());
        }
        Ok(info.assume_init())
    }
}

#[cfg(windows)]
fn identity(path: &Path, _: &Metadata) -> Result<String> {
    use windows_sys::Win32::Storage::FileSystem::{
        FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT, FILE_READ_ATTRIBUTES,
    };
    let dir = OpenOptions::new()
        .access_mode(FILE_READ_ATTRIBUTES)
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
        .open(path)?;
    let info = handle_info(&dir)?;
    Ok(format!(
        "windows:{}:{}:{}",
        info.dwVolumeSerialNumber, info.nFileIndexHigh, info.nFileIndexLow
    ))
}

pub(super) fn ordinary(path: &Path) -> Result<Option<Metadata>> {
    let m = match fs::symlink_metadata(path) {
        Ok(m) => m,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e.into()),
    };
    #[cfg(windows)]
    if m.file_attributes() & 0x400 != 0 {
        return err("存储位置不允许使用重解析点或链接");
    }
    if !m.is_dir() && !m.is_file() {
        return err("备份路径不允许使用符号链接或特殊文件");
    }
    Ok(Some(m))
}

fn info(name: String, m: Metadata) -> Result<Entry> {
    #[cfg(unix)]
    if m.is_file() && m.nlink() > 1 {
        return err("外部文件存在多个硬链接，无法确认其边界");
    }
    let stamp = format!("{:?}", m.modified()?);
    #[cfg(unix)]
    let stamp = format!(
        "{stamp}:{}:{}:{}:{}",
        m.dev(),
        m.ino(),
        m.ctime(),
        m.ctime_nsec()
    );
    Ok(Entry {
        name,
        dir: m.is_dir(),
        size: if m.is_file() { m.len() } else { 0 },
        stamp,
    })
}

pub(super) fn input(path: &Path) -> Result<File> {
    let Some(m) = ordinary(path)?.filter(Metadata::is_file) else {
        return err("待传输的文件已不可用");
    };
    let mut op = OpenOptions::new();
    op.read(true);
    #[cfg(unix)]
    op.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    #[cfg(windows)]
    op.custom_flags(0x0020_0000); // FILE_FLAG_OPEN_REPARSE_POINT
    let file = op.open(path)?;
    let opened = file.metadata()?;
    if !opened.is_file() || opened.len() != m.len() {
        return err("读取前文件已经变化，请重新核对");
    }
    #[cfg(unix)]
    if opened.ino() != m.ino() || opened.dev() != m.dev() {
        return err("读取前文件已经替换，请重新核对");
    }
    #[cfg(windows)]
    if opened.file_attributes() & 0x400 != 0 || handle_info(&file)?.nNumberOfLinks > 1 {
        return err("不允许读取重解析点或多重硬链接");
    }
    Ok(file)
}

// Never emulate no-replace with exists() followed by rename(). A different
// writer could create the destination while the upload is still in flight.
#[cfg(any(target_os = "linux", target_os = "macos"))]
fn rename_new(from: &Path, to: &Path) -> io::Result<()> {
    use std::{ffi::CString, os::unix::ffi::OsStrExt};
    let from = CString::new(from.as_os_str().as_bytes())?;
    let to = CString::new(to.as_os_str().as_bytes())?;
    // SAFETY: both NUL-terminated paths remain alive through the system call.
    #[cfg(target_os = "macos")]
    let status = unsafe { libc::renamex_np(from.as_ptr(), to.as_ptr(), libc::RENAME_EXCL) };
    // Use the syscall so older glibc releases can still start the program.
    #[cfg(target_os = "linux")]
    let status = unsafe {
        libc::syscall(
            libc::SYS_renameat2,
            libc::AT_FDCWD,
            from.as_ptr(),
            libc::AT_FDCWD,
            to.as_ptr(),
            libc::RENAME_NOREPLACE,
        )
    };
    if status == 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}

#[cfg(windows)]
fn rename_new(from: &Path, to: &Path) -> io::Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::MoveFileExW;
    let wide = |p: &Path| p.as_os_str().encode_wide().chain([0]).collect::<Vec<_>>();
    let (from, to) = (wide(from), wide(to));
    // SAFETY: the already validated paths are NUL-terminated UTF-16. Zero
    // flags forbid replacement and cross-volume copy/delete fallback.
    if unsafe { MoveFileExW(from.as_ptr(), to.as_ptr(), 0) } != 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}

fn publish_new(tmp: &Path, target: &Path) -> Result<()> {
    #[cfg(any(target_os = "linux", target_os = "macos", windows))]
    match rename_new(tmp, target) {
        Ok(()) => return Ok(()),
        Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {
            return err("传输期间目标已被创建，未覆盖")
        }
        Err(e)
            if matches!(
                e.kind(),
                io::ErrorKind::InvalidInput | io::ErrorKind::Unsupported
            ) => {}
        Err(e) => return Err(e.into()),
    }
    // Some filesystems lack exclusive rename but support atomic linking.
    if fs::hard_link(tmp, target).is_err() {
        return err("目标已存在或不支持安全发布，请检查目录权限和文件系统");
    }
    fs::remove_file(tmp)?;
    Ok(())
}

impl Directory {
    pub(super) fn open(root: &Path, base: &Path) -> Result<Self> {
        for part in base.ancestors() {
            if !ordinary(part)?.is_some_and(|m| m.is_dir()) {
                return err("找不到存储根目录，请检查共享挂载和目录权限");
            }
        }
        let base = fs::canonicalize(base)?;
        config::overlap(&fs::canonicalize(root)?, &base)?;
        let id = identity(&base, &fs::metadata(&base)?)?;
        Ok(Self {
            base,
            id,
            check: None,
        })
    }

    fn target(&self, path: &str, create_dirs: bool) -> Result<PathBuf> {
        let Some(root) = ordinary(&self.base)?.filter(Metadata::is_dir) else {
            return err("存储根目录已断开，请检查挂载");
        };
        if identity(&self.base, &root)? != self.id {
            return err("存储根目录已被替换，请重新核对");
        }
        let mut target = self.base.clone();
        for name in path.split('/').filter(|part| !part.is_empty()) {
            target.push(name);
            let info = ordinary(&target)?;
            if create_dirs {
                if info.is_none() {
                    fs::create_dir(&target)?;
                    sync_dir(target.parent().unwrap())?;
                }
                if !ordinary(&target)?.is_some_and(|m| m.is_dir()) {
                    return err("目标目录与已有文件冲突");
                }
            }
        }
        Ok(target)
    }

    pub(super) fn stat(&self, path: &str) -> Result<Option<Entry>> {
        let target = self.target(path, false)?;
        ordinary(&target)?
            .map(|m| info(path.rsplit('/').next().unwrap().to_string(), m))
            .transpose()
    }

    pub(super) fn list(&self, path: &str) -> Result<Vec<Entry>> {
        let target = self.target(path, false)?;
        let mut entries = Vec::new();
        for child in fs::read_dir(target)? {
            let child = child?;
            let Ok(name) = child.file_name().into_string() else {
                return err("存储目录中存在无法识别的文件名");
            };
            segment(&name)?;
            let Some(m) = ordinary(&child.path())? else {
                return err("列出目录时项目发生变化，请重试");
            };
            entries.push(info(name, m)?)
        }
        Ok(entries)
    }

    pub(super) fn mkdir(&self, path: &str) -> Result<()> {
        self.target(path, true).map(|_| ())
    }

    // Mounted network shares can take minutes to transfer one large file.
    // Poll the worker between chunks, never hold its lock during I/O.
    fn transfer(&self, source: File, mut dest: &File, size: u64) -> Result<()> {
        let mut source = source.take(size.saturating_add(1));
        let mut buf = vec![0; 1024 * 1024];
        let mut copied = 0;
        let mut next = Instant::now();
        loop {
            if let Some(check) = &self.check {
                if Instant::now() >= next {
                    check()?;
                    next = Instant::now() + Duration::from_millis(400);
                }
            }
            let n = source.read(&mut buf)?;
            if n == 0 {
                break;
            }
            dest.write_all(&buf[..n])?;
            copied += n as u64;
        }
        if copied != size {
            return err("传输期间来源大小变化，本次未保存");
        }
        Ok(())
    }

    pub(super) fn copy_out(&self, path: &str, out: &File, size: u64) -> Result<()> {
        let src = input(&self.target(path, false)?)?;
        self.transfer(src, out, size)
    }

    pub(super) fn put(&self, path: &str, source: File, replace: bool) -> Result<()> {
        let target = self.target(path, false)?;
        let before = self.stat(path)?;
        if replace && !before.as_ref().is_some_and(|e| !e.dir) {
            return err("更新前目标已移动或类型已改变，请核对后重试");
        }
        let parent = target.parent().unwrap();
        let tmp = parent.join(format!(".cloud-drive-{}.part", token()));
        let mut options = OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        options.mode(0o600);
        let dest = options.open(&tmp)?;
        let result = (|| {
            let size = source.metadata()?.len();
            self.transfer(source, &dest, size)?;
            dest.sync_all()?;
            drop(dest);
            self.target(path, false)?;
            if replace {
                if self.stat(path)? != before {
                    return err("传输期间目标已变化，本次没有覆盖");
                }
                fs::rename(&tmp, &target)?;
            } else {
                publish_new(&tmp, &target)?;
            }
            sync_dir(parent)
        })();
        if result.is_err() {
            let _ = fs::remove_file(&tmp);
        }
        result
    }

    pub(super) fn delete(&self, path: &str, directory: bool) -> Result<()> {
        let target = self.target(path, false)?;
        let result = if directory {
            fs::remove_dir(&target)
        } else {
            fs::remove_file(&target)
        };
        match result {
            Ok(()) => sync_dir(target.parent().unwrap()),
            Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
            Err(e) => Err(e.into()),
        }
    }
}
