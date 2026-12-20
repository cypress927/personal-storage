"""Boundaries for managed files. No global working directory."""
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import tempfile


RUST_CORE = ("rustc", "cargo", "rustdoc")
# These are child-only bindings, discarded before each new operation.
TOOL_DIRS = {
    "CLOUD_DRIVE_RUST_BIN": RUST_CORE + ("rustfmt", "cargo-fmt", "cargo-clippy", "clippy-driver"),
    "CLOUD_DRIVE_NODE_BIN": ("node",),
    "CLOUD_DRIVE_MSVC_BIN": ("cl", "link", "lib"),
    "CLOUD_DRIVE_SDK_BIN": ("rc", "mt"),
}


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


def windows_keys(env):
    """Use the same case-insensitive names as Windows os.environ."""
    for key in list(env):
        if key != key.upper():
            env[key.upper()] = env.pop(key)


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


def _text_bytes(path):
    """Git can materialize CRLF instead of LF. Preserve every other byte."""
    if not validate(path, False):
        raise ValueError(f"缺少构建输入 {path}")
    return path.read_bytes().replace(b"\r\n", b"\n")


def text_digest(path):
    return hashlib.sha256(_text_bytes(path)).hexdigest()


def lock_info(path):
    return {"lock": text_digest(path), "lock_format": "lf-v1"}


def check_lock(path, info):
    """Upgrade raw legacy IDs only after proving the current lock is equivalent."""
    current = lock_info(path)
    if "lock_format" in info and info["lock_format"] != current["lock_format"]:
        raise ValueError("不支持的 Cargo.lock 指纹格式，请使用匹配的仓库工具")
    expected = info.get("lock")
    if expected != current["lock"]:
        if "lock_format" in info or expected not in (
                digest(path), hashlib.sha256(_text_bytes(path).replace(b"\n", b"\r\n")).hexdigest()):
            raise ValueError("Cargo.lock 已变化，请更换完整环境或用 env reset 切换到本机")
    return {**info, **current, "version": current["lock"][:12]}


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
    raise ValueError(f"无法读取 {path}，可用 env reset 恢复本机方案")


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
    pinned = next((env.get(key) for key, names in TOOL_DIRS.items() if name in names), None)
    if pinned:
        expected = Path(pinned) / executable
        if not validate(expected, False) or not os.access(expected, os.X_OK):
            raise FileNotFoundError(f"所选工具缺失或不可执行 {expected}，请核对来源或重新导入")
    for entry in env.get("PATH", "").split(os.pathsep):
        folder = Path(entry.strip('"'))
        if folder.is_absolute():
            candidate = folder / executable
            if candidate.is_file() and os.access(candidate, os.X_OK):
                if pinned and candidate != expected:
                    raise ValueError(f"{name} 未从所选目录 {pinned} 解析，已停止。请核对工具来源或重新导入")
                return str(candidate)
    raise FileNotFoundError(f"所选环境中找不到 {name}，请核对来源或安装对应工具")
