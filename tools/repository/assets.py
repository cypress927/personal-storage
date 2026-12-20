"""Fixed models and helpers. Collect from an allowlist, never copy a live instance."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from . import environment, profiles
from .paths import digest, directory, validate

MODELS = ("faces", "clip")
HELPERS = {"ffmpeg": ("ffmpeg", "ffprobe"), "speech": ("whisper-cli",), "rclone": ("rclone",)}
SAMPLE_DIGESTS = {
    "astronaut.png": "88431cd9653ccd539741b555fb0a46b61558b301d4110412b5bc28b5e3ea6cb5",
    "chelsea.png": "596aa1e7cb875eb79f437e310381d26b338a81c2da23439704a73c4651e8c4bb",
}
SAMPLES = tuple(SAMPLE_DIGESTS)


def names(root, part):
    if part == "fixtures":
        return SAMPLES
    if part in MODELS:
        files = json.loads((root / "tools/models.json").read_text(encoding="utf-8"))
        return [item["name"] for item in files if item["pack"] == part]
    result = ["ggml-base.bin"] if part == "speech" else []
    for tool in HELPERS[part]:
        result.extend([tool + (".exe" if os.name == "nt" else ""), tool + ".sha256"])
    return result


def helper_command(base, part):
    script = "tools/rclone.py" if part == "rclone" else "tools/media.py"
    cmd = [sys.executable, "-B", script, "--directory", str(base)]
    return cmd + (["--speech"] if part == "speech" else [])


def folder(part):
    return "models" if part in MODELS else "helpers"


def check(root, env, base, part):
    if part in MODELS:
        cmd = [sys.executable, "-B", "tools/models.py", "verify", part, "--directory", str(base)]
    else:
        cmd = [*helper_command(base, part), "--check"]
    return subprocess.run(cmd, cwd=root, env=env, capture_output=True).returncode == 0


def copy_files(root, source, dest, part):
    if not validate(source, True):
        raise ValueError(f"找不到 {part} 材料目录 {source}")
    for name in names(root, part):
        if Path(name).name != name or not validate(source / name, False):
            raise ValueError(f"{part} 缺少 {name}")
        shutil.copy(source / name, dest / name)


def local_source(root, env, part):
    """Use the same allowlist for the up-front inventory and collection."""
    for subpath in ((".work", "media"), (), ("dist",)):
        base = directory(root, *subpath)
        source = base / folder(part)
        if validate(source, True) and check(root, env, base, part):
            return source
    return None


def collect(root, env, args, part, dest, source=None):
    if part == "fixtures":
        raise ValueError("测试样本需要先获取本机环境或导入环境包")
    source = source or local_source(root, env, part)
    if source:
        copy_files(root, source, directory(dest, folder(part), create=True), part)
    else:
        if args.offline:
            raise ValueError(f"本地缺少或未通过校验的 {part}，请允许联网后重新获取本机环境")
        cmd = ([sys.executable, "-B", "tools/models.py", "install", part, "--directory", str(dest)]
               if part in MODELS else helper_command(dest, part))
        if subprocess.run(cmd, cwd=root, env=env).returncode:
            raise ValueError(f"{part} 获取失败，请按上方提示修复后重试")
    if not check(root, env, dest, part):
        raise ValueError(f"{part} 与项目固定清单不匹配，请检查指定目录")
    spec = "models.json" if part in MODELS else ("rclone.py" if part == "rclone" else "media.py")
    return {"version": digest(root / "tools" / spec)[:12]}


def stage(root, env, args, parts, base, *, problems=None):
    profile = environment.choose_profile(root, args)
    paths, _ = profiles.resolve(root, profile["sources"], parts, problems=problems)
    for part in parts:
        if problems is not None and part in problems:
            continue
        try:
            _stage_part(root, env, args, paths, part, base)
        except (OSError, ValueError) as exc:
            if problems is None:
                raise
            problems[part] = str(exc)


def _stage_part(root, env, args, paths, part, base):
    if part not in paths:
        if part == "fixtures":
            raise ValueError("请先用 env prepare 获取本机环境，或用 pack import 导入已验证的环境")
        if getattr(args, "real", None) or getattr(args, "only", None):
            source = local_source(root, env, part)
            if not source:
                raise ValueError(f"本机缺少 {part}，请先用 env prepare 获取本机环境或导入环境包")
            collect(root, env, args, part, base, source)
        else:
            collect(root, env, args, part, base)
    elif part == "fixtures":
        copy_files(root, paths[part], base, part)
    else:
        name = folder(part)
        copy_files(root, directory(paths[part], name), directory(base, name, create=True), part)
        if not check(root, env, base, part):
            raise ValueError(f"包中 {part} 与当前项目不匹配，请更换资源包")


def models(root, env, args):
    cmd = [sys.executable, "-B", "tools/models.py", args.command, args.pack]
    if args.dist:
        cmd.append("--dist")
    if args.command == "verify":
        return subprocess.run(cmd, cwd=root, env=env).returncode
    with tempfile.TemporaryDirectory(dir=root / ".work/tmp") as temp:
        stage(root, env, args, MODELS if args.pack == "all" else [args.pack], Path(temp))
        return subprocess.run([*cmd, "--from-dir", str(Path(temp) / "models")], cwd=root, env=env).returncode


def helper(root, env, args):
    base = Path(args.directory).absolute()
    part = "rclone" if args.action == "helper" else ("speech" if args.speech else "ffmpeg")
    cmd = helper_command(base, part)
    model = getattr(args, "from_model", None)
    if not args.install:
        if model or args.from_archive:
            raise ValueError("本地材料安装需要指定 --install")
        return subprocess.run([*cmd, "--check"], cwd=root, env=env).returncode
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
    with tempfile.TemporaryDirectory(dir=root / ".work/tmp") as temp:
        stage(root, env, args, [part], Path(temp))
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
