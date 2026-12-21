"""Install fixed models and helpers, reusing verified local files when available."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from .paths import directory, validate

MODELS = {"faces": "人脸识别", "clip": "中文图文", "speech": "语音识别"}
HELPERS = {"ffmpeg": ("ffmpeg", "ffprobe"), "whisper": ("whisper-cli",), "rclone": ("rclone",)}


def names(root, part):
    if part in MODELS:
        files = model_files(root)
        return [item["name"] for item in files if item["pack"] == part]
    result = []
    for tool in HELPERS[part]:
        result.extend([tool + (".exe" if os.name == "nt" else ""), tool + ".sha256"])
    return result


def command(base, part, *, check=False):
    if part in MODELS:
        args = ["tools/models.py", "verify" if check else "install", part]
    else:
        args = ["tools/rclone.py" if part == "rclone" else "tools/media.py"]
        if part == "whisper":
            args.append("--speech")
        if check:
            args.append("--check")
    return [sys.executable, "-B", *args, "--directory", str(base)]


def folder(part):
    return "models" if part in MODELS else "helpers"


def check(root, env, base, part):
    return subprocess.run(command(base, part, check=True), cwd=root, env=env, capture_output=True).returncode == 0


def copy_files(source, dest, part, files):
    if not validate(source, True):
        raise ValueError(f"找不到 {part} 材料目录 {source}")
    for name in files:
        if Path(name).name != name or not validate(source / name, False):
            raise ValueError(f"{part} 缺少 {name}")
        shutil.copy(source / name, dest / name)


def local_source(root, env, part):
    locations = ((".work", "media"), ()) if part in MODELS else ((".work", "media"), (), ("dist",))
    for subpath in locations:
        base = directory(root, *subpath)
        source = base / folder(part)
        if validate(source, True) and check(root, env, base, part):
            return source
    return None


def stage(root, env, part, base, *, offline, cache=False):
    """Copy only the requested files into a fresh directory, then check that copy."""
    source = local_source(root, env, part)
    if source is None:
        if offline:
            raise ValueError(f"本地缺少 {part} 或校验未通过，请联网后去掉 --offline 重试")
        dest = directory(root, ".work", "media", create=True) if cache else base
        if subprocess.run(command(dest, part), cwd=root, env=env).returncode:
            raise ValueError(f"{part} 获取失败，请按上方提示修复后重试")
        source = dest / folder(part)
    if source != base / folder(part):
        copy_files(source, directory(base, folder(part), create=True), part, names(root, part))
    if not check(root, env, base, part):
        raise ValueError(f"{part} 与项目固定清单不匹配，请检查指定目录")


def model_files(root):
    """Share the installed names, sizes and digests between listing and cleanup."""
    from ..models import manifest
    return manifest(root)


def list_models(root):
    from ..models import valid
    folder = directory(root, "models")
    files = model_files(root)
    print(f"模型目录 · {folder}")
    for key, label in MODELS.items():
        items = [item for item in files if item["pack"] == key]
        ready = sum(valid(folder, item) for item in items)
        size = sum(item["size"] for item in items)
        state = "已校验" if items and ready == len(items) else f"待补齐 · 有效文件 {ready}/{len(items)}"
        print(f"  {key:<8} {label} · {size / 1e6:.2f} MB · {state}")


def models(root, env, args):
    """Each selected pack is checked and published independently in models/."""
    for pack in args.packs:
        print(f"正在准备{MODELS[pack]}模型 · {pack}", flush=True)
        cmd = [sys.executable, "-B", "tools/models.py", "install", pack]
        if args.offline:
            cmd.append("--offline")
        status = subprocess.run(cmd, cwd=root, env=env).returncode
        if status:
            return status
    print(f"已校验所选模型 · {root / 'models'}")
    return 0


def helper(root, env, args):
    base = Path(args.directory).absolute()
    part = "rclone" if args.action == "helper" else ("whisper" if args.speech else "ffmpeg")
    cmd = command(base, part, check=not args.install)
    if not args.install:
        if args.from_archive:
            raise ValueError("本地材料安装需要指定 --install")
        return subprocess.run(cmd, cwd=root, env=env).returncode
    if args.from_archive:
        cmd.extend(["--from-archive", str(Path(args.from_archive).absolute())])
        return subprocess.run(cmd, cwd=root, env=env).returncode
    return install_helper(root, env, base, part, args.offline)


def install_helper(root, env, base, part, offline):
    if ".." in base.parts:
        raise ValueError("程序目录不能含上级跳转")
    for parent in reversed([base, *base.parents]):
        if parent.parent != parent and (parent.exists() or parent.is_symlink()):
            validate(parent, True)
    if base != root / "dist" and not base.is_dir():
        raise ValueError("请指定已有程序目录")
    if check(root, env, base, part):
        print(f"校验通过 · {part} · {base / 'helpers'}")
        return 0
    with tempfile.TemporaryDirectory(dir=root / ".work/tmp") as temp:
        stage(root, env, part, Path(temp), offline=offline)
        if base == root / "dist":
            directory(root, "dist", create=True)
        dest = directory(base, "helpers", create=True)
        files = names(root, part)
        for name in files:
            validate(dest / name, False)
        # Destination may be on a different volume. Keep replacements local to it.
        with tempfile.TemporaryDirectory(dir=dest, prefix=".install-") as local:
            copy_files(Path(temp) / "helpers", Path(local), part, files)
            for name in files:
                os.replace(Path(local) / name, dest / name)
    return subprocess.run(command(base, part, check=True), cwd=root, env=env).returncode
