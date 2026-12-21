#!/usr/bin/env python3
"""Local, native builds of cloud-drive. Requires Python 3.9+ and Cargo."""

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import platform
import re
import runpy
import shutil
import subprocess
import sys
import tempfile


sys.dont_write_bytecode = True
from tools.repository.paths import directory, ensure, project_version, script_path, validate
from tools.repository import assets, environment, real, runner, suites, vcs

ROOT = script_path(__file__).parent
WORK = ROOT / ".work"
TARGET = WORK / "target"
DIST = ROOT / "dist"
PROGRAM = "cloud-drive.exe" if os.name == "nt" else "cloud-drive"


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


def check_clean_target(folder=None):
    """Both cleanup entry points must protect data created by cargo run."""
    folder = TARGET if folder is None else folder
    if not validate(folder, True):
        return False

    def stop(error):
        raise error

    for parent, dirs, files in os.walk(folder, onerror=stop):
        for child in dirs:
            path = Path(parent) / child
            if child.casefold() == "data":
                raise ValueError(f"编译目录内有数据目录，请先停机并迁出 {path}")
            validate(path, True)
        for child in files:
            validate(Path(parent) / child, False)
    return True


def resource_groups():
    """Only the named resources in each output directory belong to the tool."""
    models = [item["name"] for item in assets.model_files(ROOT)]
    helpers = [name for part in assets.HELPERS for name in assets.names(ROOT, part)]
    return {
        directory(ROOT, "models"): models,
        directory(WORK, "media", "models"): models,
        directory(WORK, "media", "helpers"): helpers,
        directory(ROOT, "dist", "helpers"): helpers,
        directory(WORK, "vision"): real.SAMPLE_DIGESTS,
    }


def clean(*, program=True, resources=False):
    """Validate all paths first. Builds keep the last good binary until publication."""
    trees = [path for path in (TARGET, directory(WORK, "cache") / "clang") if check_clean_target(path)]
    groups = resource_groups() if resources else {}
    files = [directory(ROOT, "dist") / PROGRAM] if program else []
    files.extend(folder / name for folder, names in groups.items() for name in names)
    existing = [path for path in files if validate(path, False, deleting=True)]
    for path in existing:
        path.unlink()
    for path in trees:
        shutil.rmtree(path)
    if resources:
        for folder in [*groups, WORK / "media"]:
            if validate(folder, True) and not any(folder.iterdir()):
                folder.rmdir()
    if program and validate(DIST, True) and not any(DIST.iterdir()):
        DIST.rmdir()
    scope = ["编译中间文件"]
    if program:
        scope.append(f"dist/{PROGRAM}")
    if resources:
        scope.append("清单内的模型、工具和测试样本")
    print("已清理 · " + "、".join(scope), flush=True)


def build_environment():
    """Keep outputs and scratch files local, inherit the user's normal Cargo setup."""
    temp = str(directory(WORK, "tmp", create=True))
    clang = directory(WORK, "cache", "clang")
    return dict(os.environ, CARGO_TARGET_DIR=str(TARGET), CARGO_BUILD_BUILD_DIR=str(TARGET),
                TMPDIR=temp, TMP=temp, TEMP=temp, CLANG_MODULE_CACHE_PATH=str(clang),
                PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", NODE_DISABLE_COMPILE_CACHE="1")


def locked_version(package):
    """Read Cargo's generated package header without requiring Python 3.11's tomllib."""
    lockfile = ROOT / "Cargo.lock"
    if not lockfile.is_file():
        return None
    header = rf'^\[\[package\]\]\nname = "{re.escape(package)}"\nversion = "([^"]+)"$'
    match = re.search(header, lockfile.read_text(encoding="utf-8"), re.M)
    return match[1] if match else None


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
    """Forward the exact Cargo arguments while protecting local test and data directories."""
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
        env = build_environment()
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
    """Run the chosen modules against the release build in .work."""
    publishing = args.action == "verify"
    strict = publishing or args.full
    problems = environment.browser_issues(ROOT, env, args.modules, strict=strict)
    problems.update(real.stage(ROOT, env, args, base, args.modules, strict=strict))
    tasks = suites.tasks(args.modules, env, base, args.offline, problems)
    if publishing:
        clean(program=False)
    elif getattr(args, "full", False) and check_clean_target():
        print("全面测试将重新编译，保留 dist/ 目录", flush=True)
        shutil.rmtree(TARGET)
    env.pop("PYTHONOPTIMIZE", None)
    env["PROFILE"] = "release"
    status, results = runner.run(ROOT, env, tasks, args.jobs)
    suites.record_results(ROOT, results)
    return status


def guide():
    print(f"""程序 · {DIST / PROGRAM}
模型 · {ROOT / 'models'}
数据 · 运行时在程序旁的 data/ 中创建
默认访问地址 · http://127.0.0.1:7878/
详细步骤见 docs/构建.md。""")


def doctor(args):
    print(f"主机 {platform.system()} {platform.machine()} · Python {platform.python_version()}")
    env = build_environment()
    for name in ("rustc", "cargo"):
        print(f"  {name:<12} {environment.version(ROOT, env, name)}")
    if args.ui:
        for name, value in environment.check_browser(ROOT, env).items():
            print(f"  {name:<12} {value}")
    print("本机工具检查通过")
    return 0


def selection(values):
    """Accept comma-separated names on all shells, including pasted Chinese commas."""
    return [key.strip() for value in values for key in value.replace("，", ",").split(",")]


def parse(argv):
    parser = argparse.ArgumentParser(
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="""个人网盘 · 不带参数进入交互式终端菜单

  build                    只构建程序，输出到 dist/
  clean [--all]            清理编译中间文件和程序，加 --all 同时清理下载的资源
  models list              列出模型、大小和校验状态
  models pull faces,clip   拉取指定模型到仓库 models/，用 all 选全部
  test --core              只测核心功能，--models 只测真实模型，--list 查看全部模块""",
        allow_abbrev=False)
    actions = parser.add_subparsers(title="开发与维护", dest="action", required=True, metavar="操作")
    cleanup = actions.add_parser("clean", description="清理编译中间文件和 dist/ 下的程序", allow_abbrev=False)
    cleanup.add_argument("--all", action="store_true",
                         help="额外删除 models/、.work/media/、.work/vision/ 和 dist/helpers/ 中的清单资源")
    actions.add_parser("guide", help="查看程序、模型和数据位置")
    vcs.add_parser(actions)
    check = actions.add_parser("doctor", help="查看本机 Rust 和 Cargo 版本")
    check.add_argument("--ui", action="store_true", help="同时检查浏览器测试所需组件")
    helper = actions.add_parser("helper", help="管理 WebDAV、SFTP、SMB 备份助手")
    helper.add_argument("--install", action="store_true", help="校验后安装，默认仅离线检查")
    helper.add_argument("--directory", default=str(DIST), help="可执行文件所在目录，默认 dist")
    helper.add_argument("--from-archive", help="离线安装已下载的官方 ZIP，需搭配 --install")
    video = actions.add_parser("media", help="校验或安装本机视频分析工具")
    video.add_argument("--directory", default=str(DIST), help="可执行文件所在目录，默认 dist")
    video.add_argument("--install", action="store_true", help="安装，默认仅检查")
    video.add_argument("--speech", action="store_true", help="仅处理本机语音转写工具")
    video.add_argument("--from-archive", help="离线安装固定发布包，需搭配 --install")
    model = actions.add_parser("models", description="列出或拉取模型到仓库根目录 models/",
                               epilog="示例  models pull faces,clip 或 models pull all", allow_abbrev=False)
    model.add_argument("command", choices=("list", "pull"), nargs="?", default="list",
                       help="list 查看模型与状态，pull 拉取并校验")
    model.add_argument("packs", nargs="*", metavar="标识", help="faces、clip、speech，逗号分隔或 all")
    for option in (model, helper, video):
        option.add_argument("--offline", action="store_true", help="仅使用本地材料")
    document = actions.add_parser("docs", help="从设计文档和插图生成离线 HTML")
    document.add_argument("--check", action="store_true", help="只核对版本与文档，不更新文件")
    for name, title in (("build", "清理并构建"), ("test", "运行 Rust 测试，加 --all 在 .work/ 内运行常规回归"),
                        ("verify", "核对文档，清理、构建、回归测试，通过后再发布"),
                        ("check", "检查全部目标"), ("fetch", "运行 cargo fetch 下载 Cargo 依赖")):
        if name in ("build", "test"):
            command = actions.add_parser(name, description=title, allow_abbrev=False)
        else:
            command = actions.add_parser(name, help=title, allow_abbrev=False)
        offline_help = "向 Cargo 传入 --offline，依赖自身的构建脚本仍可能联网"
        if name in ("test", "verify"):
            offline_help += "。测试材料仅从本地获取"
        command.add_argument("--offline", action="store_true", help=offline_help)
        if name == "build":
            command.add_argument("--debug", action="store_true", help="构建调试版")
        if name == "test":
            command.add_argument("--core", action="store_true", help="只测文件传输、配额、回收、整理、分享和版本")
            command.add_argument("--models", action="store_true", help="只测真实视频、以图搜图和语音，无需浏览器")
            command.add_argument("--list", action="store_true", help="列出可独立选择的测试模块和前置条件")
            command.add_argument("--only", action="extend", nargs="+", metavar="模块", help="只运行指定模块与必要的前置步骤，可用逗号分隔")
            command.add_argument("--failed", action="store_true", help="局部重试最近一次模块测试的失败和阻塞项")
            command.add_argument("--full", action="store_true", help="重新编译，运行含浏览器和真实材料的全面测试")
            command.add_argument("--filter", help="只运行名称含指定文本的 Rust 测试")
            command.add_argument("--all", action="store_true",
                                 help="检查文档，增量构建发布版并运行常规回归，保留 dist/")
        if name in ("test", "verify"):
            command.add_argument("--jobs", type=int, choices=range(1, 9), default=0, metavar="1..8",
                                 help="最多同时执行的模块数，默认自动，1 为串行")
            command.add_argument("--real", choices=suites.EXTRAS,
                                 help="在常规回归上增加真实材料测试，媒体和视觉包含界面回归")
            command.add_argument("--ui", action="store_true",
                                 help="增加 Playwright 浏览器回归" + ("，包含 --all" if name == "test" else ""))
    args = parser.parse_args(argv)
    if args.action == "models":
        if args.command == "list":
            if args.packs or args.offline:
                parser.error("查看模型清单请单独运行 models list")
        else:
            packs = selection(args.packs)
            if packs == ["all"]:
                packs = list(assets.MODELS)
            if not packs or any(key not in assets.MODELS for key in packs):
                parser.error("请运行 models list 查看标识，使用 models pull faces,clip 或 models pull all")
            args.packs = list(dict.fromkeys(packs))
    if args.action == "test":
        presets = args.all or args.ui or bool(args.real)
        if sum((args.list, args.failed, bool(args.only), args.full, args.core, args.models,
                args.filter is not None, presets)) > 1:
            parser.error("请一次选择一个测试范围，用 test --list 查看模块")
        if args.core or args.models:
            args.only = suites.CORE if args.core else suites.MODEL_TESTS
        if args.list and (args.jobs or args.offline):
            parser.error("查看模块清单请单独运行 test --list")
        if args.jobs and not (presets or args.full or args.only or args.failed):
            parser.error("--jobs 控制模块并发，请先选择测试模块、回归范围或全面测试")
        if args.only:
            try:
                args.modules = suites.select(selection(args.only))
            except ValueError as exc:
                parser.error(str(exc))
        if args.filter is not None and (not args.filter.strip() or args.filter.startswith("-")):
            parser.error("请单独运行 test --filter 测试名称")
    return args


def execute(argv):
    return run_action(parse(argv))


def run_action(args):
    if args.action == "test" and args.list:
        group = None
        for item in suites.MODULES:
            if item.group != group:
                group = item.group
                print(group)
            needed = "、".join(item.requires + suites.parts((item,)))
            print(f"  {item.id:<17} {item.label} · {item.description}" + (f" · 需要 {needed}" if needed else ""))
        return 0
    if args.action == "models" and args.command == "list":
        assets.list_models(ROOT)
        return 0
    if args.action == "guide":
        guide()
        return 0
    with repository_lock():
        if args.action == "git":
            return vcs.run(ROOT, args)
        if args.action == "test" and args.failed:
            args.only = suites.retry_ids(ROOT)
            args.modules = suites.select(args.only)
            print("局部重试 · " + "、".join(args.only), flush=True)
        if args.action == "doctor":
            return doctor(args)
        if args.action in ("helper", "media", "models", "test", "verify"):
            args.offline |= os.getenv("CARGO_NET_OFFLINE", "").lower() in ("1", "true")
        if args.action == "clean":
            clean(resources=args.all)
            return 0
        if args.action in ("helper", "media"):
            return assets.helper(ROOT, build_environment(), args)
        if args.action == "models":
            return assets.models(ROOT, build_environment(), args)
        if args.action == "docs":
            docs(args.check)
            return 0
        if args.action in ("build", "verify") and validate(DIST, True):
            validate(DIST / PROGRAM, False)
        if args.action == "verify" or (args.action == "test" and
                                      (args.all or args.ui or args.full or args.real or args.only)):
            return run_suite(args)
        return cargo_action(args)


def run_suite(args):
    if not hasattr(args, "modules"):
        full = args.action == "test" and args.full
        real_mode = "all" if full else args.real
        ui = args.ui or real_mode in ("media", "vision", "all")
        args.modules = suites.preset(ui, real_mode, full)
        if args.action == "verify" or full:
            # No destructive cleanup until documentation and version checks pass.
            docs(check=True)
        else:
            checked_version()
    if any("cargo" in m.resources for m in args.modules):
        validate(TARGET, True)
    if any(m.id == "build" for m in args.modules):
        validate(TARGET / "release", True)
        validate(TARGET / "release" / PROGRAM, False)
    env = build_environment()
    with tempfile.TemporaryDirectory(dir=WORK / "tmp", prefix="suite-") as temp:
        result = verify(args, env, Path(temp))
    if not result:
        if args.action == "verify":
            publish("release")
        else:
            print("所选测试通过，dist/ 保持原样。")
    return result


def cargo_action(args):
    if args.action == "build":
        clean(program=False)
    else:
        validate(TARGET, True)
    env = build_environment()
    cmd = [environment.executable(env, "cargo"), args.action]
    if args.action == "build" and not args.debug:
        cmd.append("--release")
    if args.action in ("test", "check"):
        cmd.append("--locked")
    if args.action == "check":
        cmd.append("--all-targets")
    if args.offline:
        cmd.append("--offline")
    if getattr(args, "filter", None):
        cmd.extend(["--", args.filter])
    print("正在运行", *cmd, flush=True)
    result = subprocess.run(cmd, cwd=ROOT, env=env)
    if result.returncode == 0 and args.action == "build":
        publish("debug" if args.debug else "release")
    elif result.returncode == 0 and args.action == "fetch":
        print("Cargo 依赖已获取。")
    return result.returncode


def main():
    if len(sys.argv) > 1:
        return execute(sys.argv[1:])
    from tools.repository import menu
    return menu.run(execute, PROGRAM)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断，请核对输出，必要时重新执行。", file=sys.stderr)
        sys.exit(130)
    except (OSError, ValueError) as error:
        print(f"操作未完成，{error}", file=sys.stderr)
        sys.exit(1)
