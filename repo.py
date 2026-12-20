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
from urllib.request import urlopen


sys.dont_write_bytecode = True
from tools.repository.paths import TOOL_DIRS, ensure, project_version, script_path, validate
from tools.repository import assets, commands, delivery, environment, profiles, real, reports, runner, suites, vcs

ROOT = script_path(__file__).parent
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


def build_environment():
    home, cache, temp = WORK / "home", WORK / "cache", WORK / "tmp"
    for path in (home, cache, temp, WORK / "cargo", cache / "clang"):
        ensure(path)
    env = os.environ.copy()
    env.setdefault("PATH", "")
    env.update(
        HOME=str(home), CFFIXED_USER_HOME=str(home),
        CARGO_HOME=str(WORK / "cargo"), CARGO_TARGET_DIR=str(TARGET),
        CARGO_BUILD_BUILD_DIR=str(TARGET),
        TMPDIR=str(temp), TMP=str(temp), TEMP=str(temp),
        XDG_CACHE_HOME=str(cache), CLANG_MODULE_CACHE_PATH=str(cache / "clang"),
        PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", NODE_DISABLE_COMPILE_CACHE="1",
        npm_config_cache=str(cache / "npm"),
    )
    for key in (*TOOL_DIRS, "CARGO_BUILD_TARGET", "CLOUD_DRIVE_SDK_VERSION", "CLOUD_DRIVE_SDK_SOURCE",
                "CLOUD_DRIVE_V8", "CLOUD_DRIVE_PLAYWRIGHT",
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
        env = build_environment()
        profile = profiles.read(ROOT)
        if toolchain and profile["sources"]["rust"] != "system":
            raise ValueError("指定 +toolchain 前请先切换到本机 Rust 方案")
        needs_v8 = action in ("build", "b", "clippy", "check", "c", "test", "t", "run", "r",
                              "doc", "d", "bench", "rustc")
        parts = ("rust",) if action == "clean" else (profiles.build_parts() if needs_v8 else ("rust", "cargo"))
        paths, _ = profiles.resolve(ROOT, profile["sources"], parts)
        environment.bind_build(ROOT, env, paths, suite=action in ("clippy", "fmt"), toolchain=toolchain)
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


def checked_version():
    version = project_version(ROOT)
    if not version:
        raise ValueError("无法读取 Cargo.toml 的版本号")
    if locked_version("cloud-drive") != version:
        raise ValueError(f"请将 Cargo.lock 中 cloud-drive 的版本号同步至 {version}")
    return version


def docs(check):
    """Regenerate the self-contained preview without touching runtime data."""
    directory = ROOT / "docs"
    validate(directory, True)
    out = directory / "网盘设计方案.html"
    version = checked_version()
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


def verify(args, env, base):
    """Exercise the release build in .work. Only verify cleans and publishes."""
    publishing = args.action == "verify"
    offline = args.offline or env.get("CARGO_NET_OFFLINE") == "true"
    problems = real.stage(ROOT, env, args, base, args.modules, strict=publishing or args.full)
    problems.update(getattr(args, "problems", {}))
    tasks = suites.tasks(args.modules, env, base, offline, problems)
    if not runner.stop_requested(env):
        if publishing:
            clean()
        elif getattr(args, "full", False) and check_clean_target():
            print("全面测试将重新编译，保留 dist/ 目录", flush=True)
            shutil.rmtree(TARGET)
    env.pop("PYTHONOPTIMIZE", None)
    env["PROFILE"] = "release"
    status, args.module_results = runner.run(ROOT, env, tasks, args.jobs)
    return status


def guide():
    startup = r".\dist\cloud-drive.exe" if os.name == "nt" else "./dist/cloud-drive"
    print(f"""
运行与部署
  1. 在仓库根目录运行 {startup}
     程序位于 {DIST / PROGRAM}
  2. 浏览器打开 http://127.0.0.1:7878/，首次使用先创建管理员。
     若端口占用，在启动命令后添加 --port 7879，访问地址也改为 7879。
  3. 运行数据 {DIST / 'data'}
     可选模型 {DIST / 'models'}，管理员 → 媒体索引 → 媒体分析模型 可下载。
     可选视频工具 {DIST / 'helpers'}，用 {REPO} media --install 准备视频，增加 --speech 准备语音。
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
    print("完整环境含 Windows x64 的 MSVC 和 SDK 或 macOS 的 CLT 和 SDK。Linux 需 C/C++ 编译器与开发头文件。")
    profile = profiles.read(ROOT, args.profile)
    print(profiles.summary(profile))
    env = build_environment()
    parts = profiles.build_parts() + (profiles.UI if args.ui else ())
    for part in parts:
        print(f"  {part:<12} {profile['sources'][part][:12]}")
    paths, info = profiles.resolve(ROOT, profile["sources"], parts)
    environment.bind_build(ROOT, env, paths, suite=args.ui)
    host = reports.host_info(ROOT, env)
    args.observed_host = host
    print("所选工具 · " + " · ".join(f"{k} {v}" for k, v in host.items() if k in ("sdk", "msvc", "CC", "CXX", "linker", "libc")))
    environment.offline_mode(env, True)
    versions = environment.required_tools(ROOT, env, args.ui, args.ui)
    args.observed_versions = versions
    environment.check_target(paths, versions, info)
    for name, value in versions.items():
        if isinstance(value, dict):
            value = " · ".join(f"{k} {v}" for k, v in value.items() if v)
        print(f"  {name:<12} {str(value).splitlines()[0]}")
    if "v8" in paths:
        env["CLOUD_DRIVE_V8"] = str(paths["v8"])
    try:
        prepare_runtime(env, True)
        args.offline = True
        environment.dependencies(ROOT, args, env, versions)
    except (ValueError, OSError) as problem:
        print(f"本地依赖不完整 · {problem}")
        print("本机模式可用 fetch 补齐，完整环境请检查 pack list 和 env show。")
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
    for name, title in (("build", "清理并构建"), ("test", "运行 Rust 测试，加 --all 在 .work/ 内运行常规回归"),
                        ("verify", "核对文档，清理、构建、回归测试，通过后再发布"),
                        ("check", "检查全部目标"), ("fetch", "下载锁定的依赖")):
        command = actions.add_parser(name, help=title)
        commands.selection(command)
        if name == "build":
            command.add_argument("--debug", action="store_true", help="构建调试版")
        if name == "test":
            command.add_argument("--list", action="store_true", help="列出可独立选择的测试模块和前置条件")
            command.add_argument("--only", action="extend", nargs="+", metavar="模块", help="只运行指定模块与必要的前置步骤")
            command.add_argument("--failed", action="store_true", help="局部重试最近一次模块测试的失败和阻塞项")
            command.add_argument("--full", action="store_true", help="从头构建并进行全部离线测试，成功后允许导出本机快照")
            command.add_argument("--filter", help="只运行名称含指定文本的 Rust 测试")
            command.add_argument("--all", action="store_true",
                                 help="检查文档，增量构建发布版并运行常规回归，保留 dist/")
        if name in ("test", "verify"):
            command.add_argument("--jobs", type=int, choices=range(1, 9), default=0, metavar="1..8",
                                 help="最多同时执行的模块数，默认自动，1 为串行")
            command.add_argument("--real", choices=profiles.REAL,
                                 help="在常规回归上增加真实材料测试，媒体和视觉包含界面回归")
            command.add_argument("--ui", action="store_true",
                                 help="增加 Playwright 浏览器回归" + ("，包含 --all" if name == "test" else ""))
    args = parser.parse_args(argv)
    if args.action == "test":
        presets = args.all or args.ui or bool(args.real)
        if sum((args.list, args.failed, bool(args.only), args.full, args.filter is not None, presets)) > 1:
            parser.error("请选择一个测试范围，--only、--failed、--list、--full 和 --filter 分别独立使用")
        if args.list and (args.jobs or args.profile or args.offline):
            parser.error("查看模块清单请单独运行 test --list")
        if args.jobs and not (presets or args.full or args.only or args.failed):
            parser.error("--jobs 控制模块并发，请先选择测试模块、回归范围或全面测试")
        if args.only:
            try:
                args.modules = suites.select(args.only)
            except ValueError as exc:
                parser.error(str(exc))
        if args.full and args.profile:
            parser.error("全面测试使用当前完整环境，请单独运行 test --full")
        if args.filter is not None and (not args.filter.strip() or args.filter.startswith("-")):
            parser.error("请单独运行 test --filter 测试名称")
    return args


def execute(argv):
    args = parse(argv)
    result = run_action(args)
    if result == 0 and args.action in ("build", "verify"):
        guide()
    return result


def run_action(args):
    if args.action == "test" and args.list:
        group = None
        for item in suites.catalog():
            if item["group"] != group:
                group = item["group"]
                print(group)
            needed = "、".join(item["requires"] + item["assets"])
            print(f"  {item['id']:<17} {item['label']} · {item['description']}" + (f" · 需要 {needed}" if needed else ""))
        return 0
    if args.action == "gui":
        from tools.repository import gui_server
        return gui_server.run(ROOT, open_browser=not args.no_browser)
    if args.action == "guide":
        guide()
        return 0
    with repository_lock():
        expected = os.environ.pop("CLOUD_DRIVE_EXPECTED_ENVIRONMENT", None)
        if expected is not None and expected != profiles.active(ROOT):
            raise ValueError("当前环境已被其他操作切换，请刷新仓库界面并确认环境后重试")
        if args.action == "git":
            return vcs.run(ROOT, args)
        if args.action in ("env", "pack"):
            if args.operation == "prepare":
                return delivery.prepare_environment(ROOT, build_environment(), args.offline, prepare_runtime)
            return delivery.run(ROOT, args)
        if args.action == "test" and args.failed:
            args.only = reports.retry_ids(ROOT, profiles.read(ROOT, args.profile)["name"])
            args.modules = suites.select(args.only)
            print("局部重试 · " + "、".join(args.only) + " · 不会签发导出资格", flush=True)
        if getattr(args, "full", False):
            return delivery.full_test(ROOT, args, compile_action)
        if args.action == "doctor":
            return reports.operation(ROOT, args, doctor)
        if args.action in ("clean-cache", "clean"):
            (clean_cache if args.action == "clean-cache" else clean)()
            return 0
        if args.action in ("helper", "media"):
            if args.from_archive and profiles.read(ROOT, args.profile)["name"] != "system":
                raise ValueError("完整环境不接受外部工具覆盖，请直接安装包内工具或切换到本机环境")
            return assets.helper(ROOT, build_environment(), args)
        if args.action == "models":
            return assets.models(ROOT, build_environment(), args)
        if args.action == "docs":
            docs(args.check)
            return 0
        return reports.operation(ROOT, args, compile_action)


def compile_action(args):
    real_mode = getattr(args, "real", None)
    if real_mode in ("media", "vision", "all"):
        args.ui = True
    preset = args.action == "verify" or (args.action == "test" and (args.all or args.ui or real_mode))
    if preset:
        args.modules = suites.preset(args.ui, real_mode, getattr(args, "full", False))
        if args.action == "verify" or args.full:
            # No destructive cleanup until documentation and version checks pass.
            docs(check=True)
        else:
            checked_version()
    suite = bool(getattr(args, "modules", None))
    if not suite or any("cargo" in m.resources for m in args.modules):
        validate(TARGET, True)
    if (suite and any(m.id == "build" for m in args.modules)) or args.action == "build":
        profile_dir = "debug" if getattr(args, "debug", False) else "release"
        validate(TARGET / profile_dir, True)
        validate(TARGET / profile_dir / PROGRAM, False)
    env = build_environment()
    try:
        profile, versions = environment.preflight(ROOT, args, env, prepare_runtime, suite=suite)
    except (ValueError, OSError):
        if os.name == "nt" and hasattr(args, "observed_versions"):
            args.observed_host = reports.host_info(ROOT, env)
        raise
    print(reports.compare(ROOT, profile, versions, env))
    status = 1
    try:
        if suite:
            with tempfile.TemporaryDirectory(dir=WORK / "tmp", prefix="suite-") as temp:
                with environment.browser_session(profile, env, versions):
                    result = verify(args, env, Path(temp))
            if not result and runner.stop_requested(env):
                result = 130
            if not result:
                if args.action == "verify":
                    publish("release")
                elif not args.full:
                    print("所选测试通过，dist/ 保持原样。")
            status = result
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
    if getattr(args, "filter", None):
        cmd.extend(["--", args.filter])
    result = subprocess.run(cmd, cwd=ROOT, env=env)
    if result.returncode == 0 and args.action == "build":
        publish("debug" if args.debug else "release")
    elif result.returncode == 0 and args.action == "fetch":
        print(f"依赖已准备，可以运行 {REPO} build --offline")
    return result.returncode


def main():
    return execute(sys.argv[1:] or ["gui"])


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断，请核对输出，必要时重新执行。", file=sys.stderr)
        sys.exit(130)
    except (OSError, ValueError) as error:
        print(f"操作未完成，{error}", file=sys.stderr)
        sys.exit(1)
