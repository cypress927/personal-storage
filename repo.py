#!/usr/bin/env python3
"""Local, native builds of cloud-drive. Requires Python 3.9+ and Cargo."""

import argparse
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent
WORK = ROOT / ".work"
TARGET = WORK / "target"
DIST = ROOT / "dist"
PROGRAM = "cloud-drive.exe" if os.name == "nt" else "cloud-drive"


def validate(path, directory):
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
    return True


def ensure(path):
    if not validate(path, True):
        path.mkdir()


def lock(handle):
    # Released by the OS even if a process is interrupted. Never remove the
    # lock file, as two processes could then lock different file objects.
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        raise ValueError("另一个仓库任务正在运行或无法取得锁，请稍后重试") from exc


def clean():
    # Someone may have launched a binary in either the Cargo output tree or
    # dist. Never recurse into dist, and fail closed on data inside target.
    executable = DIST / PROGRAM
    published = validate(DIST, True) and validate(executable, False)
    compiled = validate(TARGET, True)
    if compiled:
        def stop(error):
            raise error

        for parent, dirs, files in os.walk(TARGET, onerror=stop):
            for child in dirs:
                path = Path(parent) / child
                if child.casefold() == "data":
                    raise ValueError(f"编译目录内有数据目录，请先停机并迁出 {path}")
                validate(path, True)
            for child in files:
                validate(Path(parent) / child, False)
    if published:
        executable.unlink()
    if compiled:
        shutil.rmtree(TARGET)
    print("已清理编译产物，保留运行数据和依赖缓存。", flush=True)


def build_environment():
    home, cache, temp = WORK / "home", WORK / "cache", WORK / "tmp"
    for path in (home, cache, temp, WORK / "cargo", cache / "clang"):
        ensure(path)
    env = os.environ.copy()
    rustup = Path(env.get("RUSTUP_HOME", Path.home() / ".rustup"))
    cargo_bin = Path(env.get("CARGO_HOME", Path.home() / ".cargo")) / "bin"
    search = [env.get("PATH", ""), str(cargo_bin)]
    # Bypass rustup's proxy if there is just one installed stable toolchain.
    stable = list((rustup / "toolchains").glob("stable-*/bin"))
    if len(stable) == 1:
        search.insert(0, str(stable[0]))
    env.update(
        PATH=os.pathsep.join(search), RUSTUP_HOME=str(rustup),
        HOME=str(home), CFFIXED_USER_HOME=str(home),
        CARGO_HOME=str(WORK / "cargo"), CARGO_TARGET_DIR=str(TARGET),
        CARGO_BUILD_BUILD_DIR=str(TARGET),
        TMPDIR=str(temp), TMP=str(temp), TEMP=str(temp),
        XDG_CACHE_HOME=str(cache), CLANG_MODULE_CACHE_PATH=str(cache / "clang"),
        PYTHONDONTWRITEBYTECODE="1", NODE_DISABLE_COMPILE_CACHE="1",
        npm_config_cache=str(cache / "npm"),
    )
    env.pop("CARGO_BUILD_TARGET", None)
    if os.name == "nt":
        env.update(USERPROFILE=str(home), LOCALAPPDATA=str(cache), APPDATA=str(home))
    return env


def publish(profile):
    ensure(DIST)
    binary = TARGET / profile / PROGRAM
    if not (validate(TARGET, True) and validate(binary.parent, True) and validate(binary, False)):
        raise ValueError(f"构建完成但未找到程序 {binary}")
    ensure(WORK / "tmp")
    validate(DIST / PROGRAM, False)
    with tempfile.NamedTemporaryFile(dir=WORK / "tmp", delete=False) as out:
        staging = Path(out.name)
    try:
        shutil.copy(binary, staging)
        os.replace(staging, DIST / PROGRAM)
    finally:
        staging.unlink(missing_ok=True)
    print(f"已构建 {DIST / PROGRAM}")


def docs(check):
    """Regenerate the self-contained preview without touching runtime data."""
    directory = ROOT / "docs"
    validate(directory, True)
    out = directory / "网盘设计方案.html"
    manifest = (ROOT / "Cargo.toml").read_text(encoding="utf-8").split("[dependencies]")[0]
    match = re.search(r'^version\s*=\s*"([^"]+)"', manifest, re.M)
    if not match:
        raise ValueError("无法读取 Cargo.toml 的版本号")
    version = match[1]
    for path in (ROOT / "README.md", ROOT / "README.en.md", ROOT / "web/index.html", directory / "构建.md"):
        text = path.read_text(encoding="utf-8")
        target = text.partition("\n")[0] if path.suffix == ".md" else text
        label = r"本机版\s+" if path.suffix == ".html" else r"(?<![\w.+-])"
        if not re.search(label + re.escape(version) + r"(?![\w.+-])", target):
            raise ValueError(f"请将 {path.name} 中的版本号同步至 {version}")
    render = runpy.run_path(str(ROOT / "tools/design.py"))["render"]
    page = render(directory, version)
    if validate(out, False) and out.read_text(encoding="utf-8") == page:
        print(f"文档与离线预览已同步 · {version}", flush=True)
        return
    if check:
        raise ValueError("离线文档需要更新，请运行 python3 repo.py docs")
    ensure(WORK / "tmp")
    with tempfile.NamedTemporaryFile(dir=WORK / "tmp", delete=False) as file:
        staging = Path(file.name)
    try:
        staging.write_bytes(page.encode("utf-8"))
        staging.chmod(0o644)
        os.replace(staging, out)
    finally:
        staging.unlink(missing_ok=True)
    print(f"已更新 {out} · {version}", flush=True)


def verify(args):
    """Build first, then exercise the same executable that will be published."""
    docs(check=True)
    clean()
    env = build_environment()
    env["PROFILE"] = "release"
    locked = ["--locked"] + (["--offline"] if args.offline else [])
    commands = [
        [sys.executable, "-B", "tests/repo_check.py"],
        ["cargo", "fmt", "--check"],
        ["cargo", "build", "--release", *locked],
        ["cargo", "clippy", "--release", "--all-targets", *locked, "--", "-D", "warnings"],
        ["cargo", "test", "--release", *locked],
    ]
    commands.extend([sys.executable, "-B", f"tests/{name}.py"]
                    for name in ("smoke", "library", "collections_check", "photos", "live", "ops"))
    if args.ui:
        commands.append(["node", "tests/ui.cjs"])
    for cmd in commands:
        print("→", " ".join(cmd), flush=True)
        result = subprocess.run(cmd, cwd=ROOT, env=env)
        if result.returncode:
            return result.returncode
    publish("release")
    return 0


def main():
    parser = argparse.ArgumentParser(description="云盘仓库工具，build 总是先运行 clean")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("clean", help="只清理编译产物")
    document = actions.add_parser("docs", help="从设计文档和插图生成离线 HTML")
    document.add_argument("--check", action="store_true", help="只核对版本与文档，不更新文件")
    for name, title in (("build", "清理并构建"), ("test", "运行 Rust 测试"),
                        ("verify", "核对文档，清理、构建、回归测试，通过后再发布"),
                        ("check", "检查全部目标"), ("fetch", "下载锁定的依赖")):
        command = actions.add_parser(name, help=title)
        if name != "fetch":
            command.add_argument("--offline", action="store_true", help="仅使用本地依赖")
        if name == "build":
            command.add_argument("--debug", action="store_true", help="构建调试版")
        if name == "verify":
            command.add_argument("--ui", action="store_true", help="同时运行 Playwright 浏览器回归")
    args = parser.parse_args()
    ensure(WORK)
    guard = WORK / "repo.lock"
    validate(guard, False)
    with guard.open("a+b") as handle:
        lock(handle)
        if args.action == "docs":
            docs(args.check)
            return 0
        if args.action == "verify":
            return verify(args)
        if args.action in ("clean", "build"):
            clean()
        if args.action == "clean":
            return 0
        validate(TARGET, True)
        cmd = ["cargo", args.action, "--locked"]
        if getattr(args, "offline", False):
            cmd.append("--offline")
        if args.action == "build" and not args.debug:
            cmd.append("--release")
        if args.action == "check":
            cmd.append("--all-targets")
        result = subprocess.run(cmd, cwd=ROOT, env=build_environment())
        if result.returncode == 0 and args.action == "build":
            publish("debug" if args.debug else "release")
        return result.returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        print(f"操作未完成，{error}", file=sys.stderr)
        sys.exit(1)
