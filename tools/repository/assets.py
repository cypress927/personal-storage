"""Install fixed models and helpers, reusing verified local files when available."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from .paths import directory, validate

MODELS = ("faces", "clip")
HELPERS = {"ffmpeg": ("ffmpeg", "ffprobe"), "speech": ("whisper-cli",), "rclone": ("rclone",)}


def names(root, part):
    if part in MODELS:
        files = json.loads((root / "tools/models.json").read_text(encoding="utf-8"))
        return [item["name"] for item in files if item["pack"] == part]
    result = ["ggml-base.bin"] if part == "speech" else []
    for tool in HELPERS[part]:
        result.extend([tool + (".exe" if os.name == "nt" else ""), tool + ".sha256"])
    return result


def command(base, part, *, check=False):
    if part in MODELS:
        args = ["tools/models.py", "verify" if check else "install", part]
    else:
        args = ["tools/rclone.py" if part == "rclone" else "tools/media.py"]
        if part == "speech":
            args.append("--speech")
        if check:
            args.append("--check")
    return [sys.executable, "-B", *args, "--directory", str(base)]


def folder(part):
    return "models" if part in MODELS else "helpers"


def check(root, env, base, part):
    return subprocess.run(command(base, part, check=True), cwd=root, env=env, capture_output=True).returncode == 0


def copy_files(root, source, dest, part):
    if not validate(source, True):
        raise ValueError(f"找不到 {part} 材料目录 {source}")
    for name in names(root, part):
        if Path(name).name != name or not validate(source / name, False):
            raise ValueError(f"{part} 缺少 {name}")
        shutil.copy(source / name, dest / name)


def local_source(root, env, part):
    for subpath in ((".work", "media"), (), ("dist",)):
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
        copy_files(root, source, directory(base, folder(part), create=True), part)
    if not check(root, env, base, part):
        raise ValueError(f"{part} 与项目固定清单不匹配，请检查指定目录")


def models(root, env, args):
    cmd = [sys.executable, "-B", "tools/models.py", args.command, args.pack]
    if args.dist:
        cmd.append("--dist")
    if args.command == "verify":
        return subprocess.run(cmd, cwd=root, env=env).returncode
    with tempfile.TemporaryDirectory(dir=root / ".work/tmp") as temp:
        for part in MODELS if args.pack == "all" else [args.pack]:
            stage(root, env, part, Path(temp), offline=args.offline)
        return subprocess.run([*cmd, "--from-dir", str(Path(temp) / "models")], cwd=root, env=env).returncode


def helper(root, env, args):
    base = Path(args.directory).absolute()
    part = "rclone" if args.action == "helper" else ("speech" if args.speech else "ffmpeg")
    cmd = command(base, part, check=not args.install)
    model = getattr(args, "from_model", None)
    if not args.install:
        if model or args.from_archive:
            raise ValueError("本地材料安装需要指定 --install")
        return subprocess.run(cmd, cwd=root, env=env).returncode
    if args.from_archive:
        if part == "speech" and not model:
            raise ValueError("离线安装语音工具需要同时指定 --from-archive 和 --from-model")
        cmd.extend(["--from-archive", str(Path(args.from_archive).absolute())])
        if model:
            cmd.extend(["--from-model", str(Path(model).absolute())])
        return subprocess.run(cmd, cwd=root, env=env).returncode
    if model:
        raise ValueError("请同时指定 --from-archive")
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
        stage(root, env, part, Path(temp), offline=args.offline)
        if base == root / "dist":
            directory(root, "dist", create=True)
        dest = directory(base, "helpers", create=True)
        files = names(root, part)
        for name in files:
            validate(dest / name, False)
        # Destination may be on a different volume. Keep replacements local to it.
        with tempfile.TemporaryDirectory(dir=dest, prefix=".install-") as local:
            copy_files(root, Path(temp) / "helpers", Path(local), part)
            for name in files:
                os.replace(Path(local) / name, dest / name)
    return subprocess.run([*cmd, "--check"], cwd=root, env=env).returncode
