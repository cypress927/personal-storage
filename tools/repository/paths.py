"""Boundaries for managed files. No global working directory."""
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import tempfile


def project_version(root):
    manifest = root / "Cargo.toml"
    if not validate(manifest, False):
        return ""
    package = manifest.read_text(encoding="utf-8").split("[dependencies]")[0]
    match = re.search(r'^version\s*=\s*"([^"]+)"', package, re.M)
    return match[1] if match else ""


def script_path(filename):
    """Keep an explicit short Windows drive while still resolving script links."""
    path = Path(filename).absolute()
    resolved = path.resolve()
    if os.name == "nt":
        drive = Path(path.anchor)
        if drive.resolve() / path.relative_to(drive) == resolved:
            return path
    return resolved


def validate(path, directory, *, deleting=False):
    """Check without following symlinks, including Windows junctions."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError(f"路径为链接或重解析点，已停止操作 {path}")
    if directory:
        if not stat.S_ISDIR(info.st_mode) or os.path.ismount(path):
            raise ValueError(f"目录类型异常或为挂载点，已停止操作 {path}")
    elif not stat.S_ISREG(info.st_mode):
        raise ValueError(f"不是普通文件，已停止操作 {path}")
    elif deleting and info.st_nlink > 1 and not info.st_mode & stat.S_IWRITE:
        # TemporaryDirectory may clear read-only attributes to remove a file.
        # That would also change every other hard link to it.
        raise ValueError(f"发现只读硬链接，已停止清理 {path}")
    return True


def ensure(path):
    if not validate(path, True):
        path.mkdir()


def directory(root, *names, create=False):
    path = root
    for name in names:
        path = path / name
        if create:
            ensure(path)
        else:
            validate(path, True)
    return path


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def load(path, default=None):
    if not validate(path, False):
        return default
    if path.stat().st_size > 1024 * 1024:
        raise ValueError(f"配置文件过大 {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(value, dict):
            return value
    except (ValueError, RecursionError):
        pass
    raise ValueError(f"无法读取 {path}，请检查文件内容")


def save(path, text):
    validate(path, False)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        staging = Path(out.name)
    try:
        staging.write_text(text, encoding="utf-8")
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)


def save_json(path, value):
    save(path, json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n")


def program_path(env, name):
    """Search child PATH in order. Windows shutil.which may prepend the cwd."""
    if Path(name).is_absolute():
        return str(name)
    executable = name + (".exe" if os.name == "nt" else "")
    for entry in env.get("PATH", "").split(os.pathsep):
        folder = Path(entry.strip('"'))
        if folder.is_absolute():
            candidate = folder / executable
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    raise FileNotFoundError(f"本机 PATH 中找不到 {name}，请安装对应工具")
