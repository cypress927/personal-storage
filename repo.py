#!/usr/bin/env python3
"""Local, native builds of cloud-drive. Requires Python 3.9+ and Cargo."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from urllib.request import urlopen


sys.dont_write_bytecode = True
from tools.repository.paths import ensure, validate
from tools.repository import assets, bundles, commands, environment, profiles, reports, vcs

ROOT = Path(__file__).resolve().parent
WORK = ROOT / ".work"
TARGET = WORK / "target"
DIST = ROOT / "dist"
PROGRAM = "cloud-drive.exe" if os.name == "nt" else "cloud-drive"
PYTHON = "py -3" if os.name == "nt" else "python3"
REPO = PYTHON + " repo.py"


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


@contextmanager
def repository_lock():
    ensure(WORK)
    guard = WORK / "repo.lock"
    validate(guard, False)
    with guard.open("a+b") as handle:
        lock(handle)
        yield


def check_clean_target():
    """Both cleanup entry points must protect data created by cargo run."""
    if not validate(TARGET, True):
        return False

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
    return True


def clean():
    # Check both targets before removing anything. Never recurse into dist.
    executable = DIST / PROGRAM
    published = validate(DIST, True) and validate(executable, False)
    compiled = check_clean_target()
    if published:
        executable.unlink()
    if compiled:
        shutil.rmtree(TARGET)
    print("已清理编译产物，保留运行数据和依赖缓存。", flush=True)


def clean_cache():
    """Only remove the two managed dependency caches. Keep tool settings and test fixtures."""
    cargo = WORK / "cargo"
    paths = []
    if validate(cargo, True):
        for folder in (cargo / "registry", cargo / ".rusty_v8"):
            if not validate(folder, True):
                continue
            paths.append(folder)
            def stop(error):
                raise error
            for parent, dirs, files in os.walk(folder, onerror=stop):
                names = {name.casefold() for name in dirs}
                if Path(parent).name.casefold() == "data" and names & {"state", "objects", "staging", "backups"}:
                    raise ValueError(f"缓存目录内有运行数据，已停止清理 {parent}")
                for name in dirs:
                    validate(Path(parent) / name, True)
                for name in files:
                    validate(Path(parent) / name, False)
    for path in paths:
        shutil.rmtree(path)
    print("已清理 Cargo 仓库缓存和 V8 静态库缓存，保留编译产物、运行数据和媒体模型。")


def build_environment(toolchain=None):
    home, cache, temp = WORK / "home", WORK / "cache", WORK / "tmp"
    for path in (home, cache, temp, WORK / "cargo", cache / "clang"):
        ensure(path)
    env = os.environ.copy()
    rustup = Path(env.get("RUSTUP_HOME", Path.home() / ".rustup"))
    cargo_bin = Path(env.get("CARGO_HOME", Path.home() / ".cargo")) / "bin"
    search = [env.get("PATH", ""), str(cargo_bin)]
    # Bypass rustup's proxy if there is just one installed stable toolchain.
    stable = list((rustup / "toolchains").glob("stable-*/bin"))
    if toolchain:
        # A +toolchain argument needs rustup's Cargo proxy. rustc -vV must
        # also select this toolchain when looking up the matching V8 archive.
        env["RUSTUP_TOOLCHAIN"] = toolchain
        search.reverse()
    elif len(stable) == 1:
        search.insert(0, str(stable[0]))
    env.update(
        PATH=os.pathsep.join(search), RUSTUP_HOME=str(rustup),
        HOME=str(home), CFFIXED_USER_HOME=str(home),
        CARGO_HOME=str(WORK / "cargo"), CARGO_TARGET_DIR=str(TARGET),
        CARGO_BUILD_BUILD_DIR=str(TARGET),
        TMPDIR=str(temp), TMP=str(temp), TEMP=str(temp),
        XDG_CACHE_HOME=str(cache), CLANG_MODULE_CACHE_PATH=str(cache / "clang"),
        PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", NODE_DISABLE_COMPILE_CACHE="1",
        npm_config_cache=str(cache / "npm"),
    )
    for key in ("CARGO_BUILD_TARGET", "CLOUD_DRIVE_SDK_VERSION", "CLOUD_DRIVE_V8", "CLOUD_DRIVE_PLAYWRIGHT",
                "RUSTY_V8_ARCHIVE", "RUSTY_V8_MIRROR", "RUSTY_V8_SRC_BINDING_PATH",
                "V8_FROM_SOURCE", "V8_FORCE_DEBUG"):
        env.pop(key, None)
    env.update(RUSTUP_AUTO_INSTALL="0", RUSTUP_NO_UPDATE_CHECK="1", PIP_DISABLE_PIP_VERSION_CHECK="1",
               XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"),
               XDG_STATE_HOME=str(home / ".local/state"), GIT_CONFIG_NOSYSTEM="1")
    if os.name == "nt":
        env.update(USERPROFILE=str(home), LOCALAPPDATA=str(cache), APPDATA=str(home))
    return env


def host_target(env):
    rust = subprocess.run([environment.executable(env, "rustc"), "-vV"], cwd=ROOT, env=env, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    target = re.search(r"^host: ([A-Za-z0-9_-]+)$", rust.stdout, re.M)
    if rust.returncode or not target:
        raise ValueError("无法确定 Rust 主机平台，请检查稳定版 Rust 和 rustc -vV")
    return target[1]


def runtime_asset(target):
    name = (f"rusty_v8_release_{target}.lib.gz" if "windows" in target
            else f"librusty_v8_release_{target}.a.gz")
    data = json.loads((ROOT / "tools/v8.json").read_text(encoding="utf-8"))
    asset = data["assets"].get(name)
    if not asset:
        raise ValueError(f"当前版本没有适用于 {target} 的预编译 V8，请查看 docs/构建.md")
    return data["version"], name, asset["size"], asset["sha256"]


def verified_archive(path, size, digest):
    if not validate(path, False) or path.stat().st_size != size:
        return False
    h = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest() == digest


def locked_version(package):
    """Read Cargo's generated package header without requiring Python 3.11's tomllib."""
    lockfile = ROOT / "Cargo.lock"
    if not lockfile.is_file():
        return None
    header = rf'^\[\[package\]\]\nname = "{re.escape(package)}"\nversion = "([^"]+)"$'
    match = re.search(header, lockfile.read_text(encoding="utf-8"), re.M)
    return match[1] if match else None


def prepare_runtime(env, offline, target=None):
    # cargo fetch only obtains the crate. The V8 build script separately downloads
    # an archive into target, which clean deletes. Pin a verified copy outside target.
    v8 = locked_version("v8")
    if not v8:
        if target:
            raise ValueError("Cargo.lock 没有锁定 V8 版本")
        return
    version, name, size, digest = runtime_asset(target or host_target(env))
    if version != v8:
        raise ValueError("V8 版本与 Cargo.lock 不一致，请同步 tools/v8.json 的版本和校验值")
    cache = WORK / "cargo/.rusty_v8"
    ensure(cache)
    dest = cache / f"v{version}-{name}"
    if "CLOUD_DRIVE_V8" in env:
        source = Path(env["CLOUD_DRIVE_V8"])
        if source.is_dir():
            validate(source, True)
            dest = source / dest.name if (source / dest.name).exists() else source / name
        else:
            dest = source
        if not verified_archive(dest, size, digest):
            raise ValueError(f"指定的 V8 与 {name} 的大小或摘要不符")
    elif not verified_archive(dest, size, digest):
        if offline:
            raise environment.MissingRuntime(f"缺少或损坏的 V8 缓存 {dest}，联网后执行 {REPO} fetch")
        url = f"https://github.com/denoland/rusty_v8/releases/download/v{version}/{name}"
        print(f"正在获取 V8 {version} 静态库 · {name} · {size/1e6:.1f} MB", flush=True)
        with tempfile.NamedTemporaryFile(dir=WORK / "tmp", delete=False) as out:
            staging = Path(out.name)
        try:
            with urlopen(url, timeout=90) as response, staging.open("wb") as file:
                if not response.geturl().startswith("https://"):
                    raise ValueError("V8 下载需要 HTTPS")
                for block in iter(lambda: response.read(1024 * 1024), b""):
                    if file.tell() + len(block) > size:
                        raise ValueError("V8 下载超过清单大小，请重试")
                    file.write(block)
            if not verified_archive(staging, size, digest):
                raise ValueError("V8 长度或 SHA-256 校验失败，请重新获取依赖")
            os.replace(staging, dest)
        finally:
            staging.unlink(missing_ok=True)
    env["RUSTY_V8_ARCHIVE"] = str(dest)
    env["CLOUD_DRIVE_V8_FILENAME"] = f"v{version}-{name}"
    print(f"V8 静态库校验通过 · {dest}", flush=True)


def cargo_subcommand(command):
    # Only inspect global options. A test filter or an argument to the
    # application (e.g. cargo test clean) is not a Cargo subcommand.
    args = iter(command[1:])
    for arg in args:
        if arg in ("--color", "--config", "--explain") or re.fullmatch(r"-[vq]*[CZ]", arg):
            next(args, None)
        elif not arg.startswith(("-", "+")):
            return arg
    return None


def development_cargo(command):
    """Serialize Cargo with repo.py, including commands that don't need V8."""
    with repository_lock():
        action = cargo_subcommand(command)
        if action == "clean":
            check_clean_target()
            if any(arg.split("=", 1)[0] in ("--target-dir", "--config") for arg in command):
                raise ValueError("清理仅检查仓库的 .work/target/，请移除 --target-dir 或 --config 后重试")
        if action in ("run", "r"):
            print("应用会在程序旁创建 data/。请勿将长期使用的数据留在 .work/target/ 中。", file=sys.stderr)
        if action != "clean":
            validate(TARGET, True)
        toolchain = command[1][1:] if len(command) > 1 and command[1].startswith("+") else None
        env = build_environment(toolchain)
        profile = profiles.read(ROOT)
        if toolchain and profile["sources"]["rust"] != "system":
            raise ValueError("指定 +toolchain 前请先切换到本机 Rust 方案")
        needs_v8 = action in ("build", "b", "clippy", "check", "c", "test", "t", "run", "r",
                              "doc", "d", "bench", "rustc")
        parts = ("rust",) if action == "clean" else (profiles.build_parts() if needs_v8 else ("rust", "cargo"))
        paths, _ = profiles.resolve(ROOT, profile["sources"], parts)
        environment.bind_build(ROOT, env, paths, suite=action in ("clippy", "fmt"))
        if "v8" in paths:
            env["CLOUD_DRIVE_V8"] = str(paths["v8"])
        if profile["network"] != "allow":
            environment.offline_mode(env, True)
        if needs_v8:
            options = command[:command.index("--")] if "--" in command else command
            offline = ("--offline" in options or "--frozen" in options
                       or env.get("CARGO_NET_OFFLINE", "").lower() in ("true", "1"))
            prepare_runtime(env, offline)
        return subprocess.run([environment.executable(env, command[0]), *command[1:]], cwd=ROOT, env=env).returncode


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


def project_version():
    manifest = ROOT / "Cargo.toml"
    if not manifest.is_file():
        return None
    package = manifest.read_text(encoding="utf-8").split("[dependencies]")[0]
    match = re.search(r'^version\s*=\s*"([^"]+)"', package, re.M)
    return match[1] if match else None


def docs(check):
    """Regenerate the self-contained preview without touching runtime data."""
    directory = ROOT / "docs"
    validate(directory, True)
    out = directory / "网盘设计方案.html"
    version = project_version()
    if not version:
        raise ValueError("无法读取 Cargo.toml 的版本号")
    if locked_version("cloud-drive") != version:
        raise ValueError(f"请将 Cargo.lock 中 cloud-drive 的版本号同步至 {version}")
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


def verify(args, env, extra):
    """Exercise the release build in .work. Only verify cleans and publishes."""
    publishing = args.action == "verify"
    if publishing:
        clean()
    env.pop("PYTHONOPTIMIZE", None)
    env["PROFILE"] = "release"
    locked = ["--locked"] + (["--offline"] if args.offline or env.get("CARGO_NET_OFFLINE") == "true" else [])
    commands = [
        [sys.executable, "-B", "tests/repo_check.py"],
        ["cargo", "fmt", "--check"],
        ["cargo", "build", "--release", *locked],
        ["cargo", "clippy", "--release", "--all-targets", *locked, "--", "-D", "warnings"],
        ["cargo", "test", "--release", *locked],
    ]
    commands.extend([sys.executable, "-B", f"tests/{name}.py"]
                    for name in ("smoke", "library", "collections_check", "photos", "live", "media_sources", "video", "visual", "ops",
                                 "jobs", "background", "models_check", "remote_files", "remote_site"))
    if args.ui:
        commands.extend([["node", "tests/ui.cjs"], ["node", "tests/media_ui.cjs"], ["node", "tests/visual_ui.cjs"]])
    # Extended scenarios include the ordinary smoke pass of the same script.
    extended = {piece for cmd in extra for piece in cmd if piece.startswith("tests/")}
    commands = [cmd for cmd in commands if cmd[-1] not in extended]
    for cmd in commands + extra:
        if cmd[0] in ("cargo", "node"):
            cmd[0] = environment.executable(env, cmd[0])
        print("→", " ".join(cmd), flush=True)
        result = subprocess.run(cmd, cwd=ROOT, env=env)
        if result.returncode:
            return result.returncode
    if publishing:
        publish("release")
    else:
        print("全部测试通过，已保留 .work/ 中的编译产物，dist/ 保持原样。")
    return 0


def guide(*, compact=False):
    startup = r".\dist\cloud-drive.exe" if os.name == "nt" else "./dist/cloud-drive"
    if compact:
        print(f"在仓库根目录运行 {startup}，然后打开 http://127.0.0.1:7878/")
        print("数据保存在 dist/data/。输入 11 查看启动、停机、升级与清理说明。")
        return
    print(f"""
运行与部署
  1. 在仓库根目录运行 {startup}
     程序位于 {DIST / PROGRAM}
  2. 浏览器打开 http://127.0.0.1:7878/，首次使用先创建管理员。
     若端口占用，在启动命令后添加 --port 7879，访问地址也改为 7879。
  3. 运行数据 {DIST / 'data'}
     可选模型 {DIST / 'models'}，管理员 → 媒体索引 → 媒体分析模型 可下载。
     可选视频工具 {DIST / 'helpers'}，用菜单 15 分别准备视频和语音。
     外部备份可直接使用本地或已挂载目录。直连 WebDAV、SFTP、SMB 时运行
     {REPO} helper --install，将可选网络助手安装到 {DIST / 'helpers'}。
  4. 在运行窗口按 Ctrl+C，等待“已安全停止”后再复制或移动。

程序总是读取自身旁边的 data/ 和 models/。运行仓库根目录与 dist/ 的程序
会打开不同的实例。已有网盘升级前请备份并停机，确认版本兼容后，只替换
原运行目录中的程序，保留原数据及模型。请勿从 .work/target/ 启动。
清理编译产物运行 {REPO} clean，另清理依赖缓存运行 {REPO} clean-cache。
两项操作均保留 dist/data/、dist/models/ 和 dist/helpers/。详细步骤见 docs/构建.md。""")


def doctor(args):
    print(f"主机 {platform.system()} {platform.machine()} · Python {platform.python_version()}")
    print("Windows x64 的 MSVC 和 SDK、macOS 的 CLT 和 SDK 可分别来自本机或包。Linux 需 C/C++ 编译器与开发头文件。")
    profile = profiles.read(ROOT, args.profile)
    print(profiles.summary(profile))
    env = build_environment()
    parts = profiles.build_parts() + (profiles.UI if args.ui else ())
    for part in parts:
        print(f"  {part:<12} {profile['sources'][part][:12]}")
    paths, _ = profiles.resolve(ROOT, profile["sources"], parts)
    environment.bind_build(ROOT, env, paths, suite=args.ui)
    host = reports.host_info(ROOT, env)
    print("所选工具 · " + " · ".join(f"{k} {v}" for k, v in host.items() if k in ("sdk", "msvc", "CC", "CXX", "linker", "libc")))
    environment.offline_mode(env, True)
    versions = environment.required_tools(ROOT, env, args.ui, args.ui)
    environment.check_target(paths, versions)
    for name, value in versions.items():
        if isinstance(value, dict):
            value = " · ".join(f"{k} {v}" for k, v in value.items() if v)
        print(f"  {name:<12} {str(value).splitlines()[0]}")
    if "v8" in paths:
        env["CLOUD_DRIVE_V8"] = str(paths["v8"])
    try:
        prepare_runtime(env, True)
        args.offline, args.ask = True, False
        environment.dependencies(ROOT, args, env, versions)
    except (ValueError, OSError) as problem:
        print(f"本地依赖不完整 · {problem}")
        print("本机模式可用 fetch 补齐，离线方案请检查 pack list 和 env show。")
        return 1
    print("本地依赖预检通过 · " + reports.compare(ROOT, profile, versions, env))
    return 0


def parse(argv):
    parser = argparse.ArgumentParser(description="云盘仓库工具，build 在依赖预检通过后先清理再构建")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("clean", help="只清理编译产物")
    actions.add_parser("clean-cache", help="仅移除托管的 Cargo 仓库缓存与 V8 静态库缓存")
    actions.add_parser("guide", help="查看启动、停机、清理和升级说明")
    commands.add_parsers(actions)
    check = actions.add_parser("doctor", help="检查所选构建环境，不联网")
    check.add_argument("--ui", action="store_true", help="同时检查浏览器测试所需组件")
    commands.selection(check, offline=False)
    helper = actions.add_parser("helper", help="管理 WebDAV、SFTP、SMB 备份助手")
    helper.add_argument("--install", action="store_true", help="校验后安装，默认仅离线检查")
    helper.add_argument("--directory", default=str(DIST), help="可执行文件所在目录，默认 dist")
    helper.add_argument("--from-archive", help="离线安装已下载的官方 ZIP，需搭配 --install")
    video = actions.add_parser("media", help="校验或安装本机视频分析工具")
    video.add_argument("--directory", default=str(DIST), help="可执行文件所在目录，默认 dist")
    video.add_argument("--install", action="store_true", help="安装，默认仅检查")
    video.add_argument("--speech", action="store_true", help="改为处理本机语音转写工具及模型")
    video.add_argument("--from-archive", help="离线安装固定发布包，需搭配 --install")
    video.add_argument("--from-model", help="离线语音模型，配合 --speech 和 --from-archive")
    model = actions.add_parser("models", help="安装或校验固定媒体模型")
    model.add_argument("command", choices=("install", "verify"))
    model.add_argument("pack", choices=("faces", "clip", "all"), nargs="?", default="all")
    model.add_argument("--dist", action="store_true", help="选择 dist/models 而非根目录 models")
    for option in (model, helper, video):
        commands.selection(option)
    document = actions.add_parser("docs", help="从设计文档和插图生成离线 HTML")
    document.add_argument("--check", action="store_true", help="只核对版本与文档，不更新文件")
    for name, title in (("build", "清理并构建"), ("test", "运行 Rust 测试，加 --all 在 .work/ 内运行全套测试"),
                        ("verify", "核对文档，清理、构建、回归测试，通过后再发布"),
                        ("check", "检查全部目标"), ("fetch", "下载锁定的依赖")):
        command = actions.add_parser(name, help=title)
        commands.selection(command)
        if name == "build":
            command.add_argument("--debug", action="store_true", help="构建调试版")
        if name == "test":
            command.add_argument("--all", action="store_true",
                                 help="检查文档，增量构建发布版并运行全套测试，保留 dist/")
        if name in ("test", "verify"):
            command.add_argument("--real", choices=profiles.REAL,
                                 help="在完整回归上增加真实材料测试，媒体和视觉包含界面回归")
            command.add_argument("--ui", action="store_true",
                                 help="增加 Playwright 浏览器回归" + ("，包含 --all" if name == "test" else ""))
    return parser.parse_args(argv)


def execute(argv, *, from_menu=False):
    args = parse(argv)
    args.interactive = from_menu
    result = run_action(args)
    if result == 0 and args.action in ("build", "verify"):
        guide(compact=from_menu)
    return result


def run_action(args):
    if args.action == "guide":
        guide()
        return 0
    with repository_lock():
        if args.action == "git":
            return vcs.run(ROOT, args)
        if args.action == "env":
            return profiles.run(ROOT, args)
        if args.action == "pack":
            return bundles.run(ROOT, build_environment(), args, prepare_runtime)
        if args.action == "doctor":
            return doctor(args)
        if args.action in ("clean-cache", "clean"):
            (clean_cache if args.action == "clean-cache" else clean)()
            return 0
        if args.action in ("helper", "media"):
            return assets.helper(ROOT, build_environment(), args)
        if args.action == "models":
            return assets.models(ROOT, build_environment(), args)
        if args.action == "docs":
            docs(args.check)
            return 0
        return compile_action(args)


def compile_action(args):
    real_mode = getattr(args, "real", None)
    if real_mode in ("media", "vision", "all"):
        args.ui = True
    suite = args.action == "verify" or (args.action == "test" and (args.all or args.ui or real_mode))
    if suite:
        docs(check=True)
    validate(TARGET, True)
    if suite or args.action == "build":
        profile_dir = "debug" if getattr(args, "debug", False) else "release"
        validate(TARGET / profile_dir, True)
        validate(TARGET / profile_dir / PROGRAM, False)
    env = build_environment()
    profile, versions = environment.preflight(ROOT, args, env, prepare_runtime, suite=suite)
    print(reports.compare(ROOT, profile, versions, env))
    status = 1
    try:
        if suite:
            with tempfile.TemporaryDirectory(dir=WORK / "tmp", prefix="suite-") as temp:
                extra = []
                if real_mode:
                    from tools.repository import real
                    extra = real.commands(ROOT, env, args, Path(temp))
                status = verify(args, env, extra)
        else:
            status = cargo_action(args, env)
        return status
    finally:
        reports.record(ROOT, args, env, profile, versions, status)


def cargo_action(args, env):
    if args.action == "build":
        clean()
    cmd = [environment.executable(env, "cargo"), args.action, "--locked"]
    if args.offline or env.get("CARGO_NET_OFFLINE") == "true":
        cmd.append("--offline")
    if args.action == "build" and not args.debug:
        cmd.append("--release")
    if args.action == "check":
        cmd.append("--all-targets")
    result = subprocess.run(cmd, cwd=ROOT, env=env)
    if result.returncode == 0 and args.action == "build":
        publish("debug" if args.debug else "release")
    elif result.returncode == 0 and args.action == "fetch":
        print(f"依赖已准备，可以运行 {REPO} build --offline")
    return result.returncode


MENU = {
    "1": ("构建发布版（推荐）", ["build"]),
    "2": ("构建调试版", ["build", "--debug"]),
    "3": ("检查开发环境", ["doctor"]),
    "4": ("获取离线构建依赖", ["fetch"]),
    "5": ("运行 Rust 测试", ["test"]),
    "6": ("完整验证并构建发布版", ["verify"]),
    "7": ("清理编译产物", ["clean"]),
    "8": ("清理依赖缓存", ["clean-cache"]),
    "9": ("安装或校验媒体模型", ["models"]),
    "10": ("更新或检查离线文档", ["docs"]),
    "11": ("启动、停机、升级与清理说明", ["guide"]),
    "12": ("检查编译目标", ["check"]),
    "13": ("增量构建并运行全套测试（保留 dist/）", ["test", "--all"]),
    "14": ("管理外部备份助手（WebDAV、SFTP、Samba）", ["helper"]),
    "15": ("校验或安装视频与语音工具", ["media"]),
    "16": ("选择和管理环境、查看验证报告", ["env"]),
    "17": ("导入、导出和清理离线资源包", ["pack"]),
    "18": ("Git 版本管理与源码导出", ["git"]),
}


def show_menu():
    release = project_version() or "版本未知"
    system = "macOS" if sys.platform == "darwin" else platform.system()
    binary = DIST / PROGRAM
    print(f"\nPersonal Storage {release} · 仓库工具 · {system} {platform.machine()}")
    print("发布程序", binary, "（已存在）" if binary.is_file() else "（尚未构建）")
    try:
        print(profiles.summary(profiles.read(ROOT)))
    except (ValueError, OSError) as error:
        print(f"无法读取环境 · {error}，可选 16 恢复本机模式。")
    print("本机先选 3 检查，再选 1 构建。离线先选 17 导入，再选 16 切换。选 11 查看运行说明。\n")

    # These labels contain Chinese and ASCII. Align by terminal cells so a
    # long label never wraps underneath another option in the second column.
    def width(text):
        return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)

    items = [f"  {key:>2}. {title}" for key, (title, _) in MENU.items()] + ["   0. 退出"]
    split = (len(items) + 1) // 2
    left, right = items[:split], items[split:]
    offset = max(map(width, left)) + 4
    if offset + max(map(width, right)) > shutil.get_terminal_size().columns:
        print("\n".join(items))
        return
    for i, label in enumerate(left):
        if i < len(right):
            label += " " * (offset - width(label)) + right[i]
        print(label)


def choose(prompt, choices):
    print(prompt)
    for key, title in choices.items():
        print(f"  {key:>2}. {title}")
    print("   0. 取消本次操作")
    while True:
        key = input("请选择 [0] > ").strip() or "0"
        if key in choices or key == "0":
            return key
        print("请输入列出的编号，输入 0 取消。")


def plan(argv):
    args = list(argv)
    action = args[0]
    if action == "env":
        return commands.profile_plan(ROOT, choose)
    if action == "pack":
        return commands.package_plan(ROOT, choose)
    if action == "git":
        return vcs.plan(choose)
    if action in ("doctor", "guide"):
        return args
    if action == "media":
        where = choose("选择正在运行的程序所在目录。工具只安装到对应的 helpers 子目录。",
                       {"1": str(DIST), "2": str(ROOT)})
        if where == "0":
            return []
        pack = choose("语音转写还需要视频解码。安装后在管理员 → 媒体索引查看状态、开启分析。",
                      {"1": "视频解码、画面抽取和缩略图（FFmpeg、FFprobe）",
                       "2": "语音转写和模型（whisper.cpp，需要 CMake 和 C++ 编译器）"})
        if pack == "0":
            return []
        command = choose("安装会核对固定来源并补齐缺失或损坏的工具。不会自动启用索引或执行重试。",
                         {"1": "只检查（离线）", "2": "按当前方案补齐并安装"})
        if command == "0":
            return []
        args += ["--directory", str(DIST if where == "1" else ROOT)]
        if pack == "2":
            args.append("--speech")
        if command == "2":
            args.append("--install")
    if action == "helper":
        where = choose("请选择程序所在目录。仅网络协议需要 helpers/rclone，本地和已挂载目录可直接使用。",
                       {"1": str(DIST), "2": str(ROOT)})
        if where == "0":
            return []
        command = choose("安装会按当前方案获取并核对指定版本的官方工具，不会创建任务或连接存储。",
                         {"1": "只检查（离线）", "2": "安装到所选目录的 helpers 子目录"})
        if command == "0":
            return []
        return args + ["--directory", str(DIST if where == "1" else ROOT)] + (["--install"] if command == "2" else [])
    if action == "models":
        where = choose("请选择正在运行的程序位置。安装后在对应实例的管理员页面刷新模型状态。",
                       {"1": str(DIST / PROGRAM), "2": str(ROOT / PROGRAM)})
        if where == "0":
            return []
        command = choose("按方案安装只补齐缺失或损坏的资源，安装不会自动开启分析。",
                         {"1": "校验本地文件（离线）", "2": "联网下载并校验"})
        if command == "0":
            return []
        pack = choose("选择固定模型包", {"1": "人脸 · 7.41 MB", "2": "中文图文 · 202.23 MB",
                                        "3": "全部 · 209.64 MB"})
        if pack == "0":
            return []
        args.extend(["verify" if command == "1" else "install", {"1": "faces", "2": "clip", "3": "all"}[pack]])
        if where == "1":
            args.append("--dist")
        print("模型目录", (DIST if where == "1" else ROOT) / "models")
    elif action == "docs":
        mode = choose("检查文档版本和离线预览", {"1": "只检查，不写入", "2": "同步 docs/网盘设计方案.html"})
        if mode == "0":
            return []
        if mode == "1":
            args.append("--check")
    elif action == "verify" or "--all" in args:
        print("检查文档与代码规范，在 .work/ 中构建发布版，运行仓库工具、Rust 和接口测试。")
        if action == "test":
            print("复用现有编译产物，测试成功或失败都保留 dist/ 中的程序。")
        scope = choose("选择测试范围",
                       {"1": "运行全套测试", "2": "增加界面测试（需 Node、Playwright 和 Chromium）",
                        "3": "增加真实材料回归，需提前准备对应资源"})
        if scope == "0":
            return []
        if scope == "2":
            args.append("--ui")
        elif scope == "3":
            real = commands.pick(choose, "需要的资源将准备到临时实例", ["media", "vision", "webdav", "all"],
                                 ["界面、模型与视频解码", "界面、模型、解码和指定样本", "本机 WebDAV 与 rclone", "全部"])
            if not real:
                return []
            args.extend(["--real", real])
    elif action == "test":
        print("使用 .work/ 中的测试目录，不替换 dist/ 中的程序。")
    elif action == "check":
        print("检查程序和测试代码能否编译，不发布可执行文件。")
    elif action == "clean-cache":
        print(f"将删除 {WORK / 'cargo/registry'} 和 {WORK / 'cargo/.rusty_v8'}。")
        print("保留编译产物和运行数据。使用本机依赖时下次构建可能需联网，请先结束其他编译任务。")
    elif action == "fetch":
        print(f"准备 Cargo.lock 中的依赖及本平台的 V8 静态库，缓存于 {WORK / 'cargo'}。")
    if action in ("build", "verify", "clean"):
        print(f"清理范围为 {TARGET} 和 {DIST / PROGRAM}。")
        print("请先停止正在使用这些产物的程序。保留运行数据、模型和依赖缓存。")
        if action != "clean":
            print(f"预检通过后先清理再编译。成功发布到 {DIST / PROGRAM}，失败时旧发布程序也已删除。")
    if action in ("build", "verify", "test", "check"):
        network = choose("依赖模式", {"1": "按当前方案的联网策略执行", "2": "本次仅使用本地资源"})
        if network == "0":
            return []
        if network == "2":
            args.append("--offline")
    print("即将执行", REPO, *args)
    return args if choose("确认执行？", {"1": "执行"}) == "1" else []


def interactive():
    show_menu()
    at_menu = True
    while True:
        # Keep command output and errors in view until the user asks for the menu.
        prompt = "输入编号 · 回车或 0 退出 > " if at_menu else "回车看菜单  编号继续  0 退出 > "
        choice = input(prompt).strip()
        if not choice and not at_menu:
            show_menu()
            at_menu = True
            continue
        if choice in ("", "0"):
            return 0
        if choice not in MENU:
            print("编号无效，请重新输入。")
            continue
        at_menu = False
        title, command = MENU[choice]
        print(f"\n{choice}. {title}")
        try:
            args = plan(command)
        except (ValueError, OSError) as error:
            print(f"无法准备操作，{error}")
            continue
        if not args:
            print("已取消，未执行操作。")
            continue
        try:
            result = execute(args, from_menu=True)
            if not result and args[0] == "git" and args[1] in ("pull", "switch", "create", "merge", "detach"):
                print("版本操作已完成。请重新打开仓库工具以加载当前代码。")
                return 0
            print("操作完成。" if not result else f"操作未完成，退出码 {result}。请按提示修复后重试。")
        except SystemExit:
            # argparse may reject a free-form name entered in the menu.
            print("操作未完成，请核对参数并重试。")
        except (OSError, ValueError) as error:
            print(f"操作未完成，{error}")


def main():
    if len(sys.argv) > 1:
        return execute(sys.argv[1:])
    try:
        return interactive()
    except EOFError:
        print(f"\n已退出。自动化调用请用 {REPO} --help 查看命令。")
        return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断，请核对输出，必要时重新执行。", file=sys.stderr)
        sys.exit(130)
    except (OSError, ValueError) as error:
        print(f"操作未完成，{error}", file=sys.stderr)
        sys.exit(1)
