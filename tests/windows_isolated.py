"""Audit a trusted disposable Windows checkout with MSBuild FileTracker."""
import argparse
import ntpath
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.repository import packages, profiles, reports, windows_sdk
from tools.repository.paths import directory, program_path, script_path

ROOT = script_path(__file__).parents[1]
# Tracker and child tools can spell the same selected checkout using either
# the caller's short drive or its physical path. Map only this checkout.
SHORT_ROOT = str(ROOT).rstrip("\\").upper() + "\\"
REAL_ROOT = str(ROOT.resolve()).rstrip("\\").upper() + "\\"


def host_tools():
    """Look for custom installations as well as the standard Windows Kits roots."""
    import winreg

    kits = {Path(os.environ[key]) for key in ("WindowsSdkDir", "UniversalCRTSdkDir") if os.getenv(key)}
    kits.update(Path(os.environ[key]) / "Windows Kits" / "10" for key in ("ProgramFiles(x86)", "ProgramFiles"))
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows Kits\Installed Roots",
                                0, winreg.KEY_READ | view) as key:
                kits.add(Path(winreg.QueryValueEx(key, "KitsRoot10")[0]))
        except FileNotFoundError:
            pass
    rust = {Path.home() / ".rustup", Path.home() / ".cargo"}
    rust.update(Path(os.environ[key]) for key in ("RUSTUP_HOME", "CARGO_HOME") if os.getenv(key))
    controls = set()
    for kit in kits:
        controls.update(kit.glob("Include/*/um/windows.h"))
        controls.update(kit.glob("Lib/*/um/x64/kernel32.lib"))
    for home in rust:
        controls.update(home.glob("bin/rustc.exe"))
        controls.update(home.glob("toolchains/*/bin/rustc.exe"))
    return kits | rust, controls


def tracker_tools(portable):
    """Find the host tracker separately from the compiler under test."""
    if not portable:
        from tools.repository.windows_sdk import msvc_root
        vc = msvc_root(os.environ)
        return vc.parents[3] / "MSBuild/Current/Bin/amd64", vc, set()

    # With packaged VC, even a machine with only MSBuild may run the audit.
    roots = []
    if os.getenv("VSINSTALLDIR"):
        roots.append(Path(os.environ["VSINSTALLDIR"]))
    query = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
    if query.is_file():
        result = subprocess.run([query, "-products", "*", "-all", "-prerelease", "-property",
                                 "installationPath", "-utf8"], capture_output=True)
        if result.returncode:
            raise ValueError("无法枚举 Visual Studio 安装目录，请检查 vswhere")
        roots.extend(Path(p) for p in result.stdout.decode("utf-8-sig").splitlines() if p)
    host_vc = {root / "VC" for root in roots}
    host_vc.update(Path(os.environ[k]) for k in ("VCINSTALLDIR", "VCTOOLSINSTALLDIR") if os.getenv(k))
    for root in roots:
        tools = root / "MSBuild/Current/Bin/amd64"
        if tools.is_absolute() and (tools / "Tracker.exe").is_file():
            return tools, None, host_vc
    raise ValueError("无法定位本机 x64 MSBuild 的 Tracker.exe，请检查 Visual Studio 安装")


def child_env(tmp):
    keep = ("SystemRoot", "windir", "ComSpec", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432",
            "ProgramData", "SystemDrive", "OS", "PATHEXT", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS")
    env = {key.upper(): os.environ[key] for key in keep if key in os.environ}
    system = Path(env["SYSTEMROOT"])
    search = [Path(sys.executable).parent, system / "System32", system]
    try:
        search.append(Path(program_path(os.environ, "git")).parent)
    except FileNotFoundError:
        pass
    env.update(PATH=os.pathsep.join(map(str, search)), HOME=str(tmp), USERPROFILE=str(tmp),
               APPDATA=str(tmp), LOCALAPPDATA=str(tmp), TMPDIR=str(tmp), TMP=str(tmp), TEMP=str(tmp),
               CARGO_HOME=str(tmp / "cargo"), RUSTUP_HOME=str(tmp / "rustup"), CARGO_NET_OFFLINE="true",
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONNOUSERSITE="1")
    for name in ("rustc", "cargo", "node", "rc", "cl", "link", "lib"):
        if shutil.which(name, path=env["PATH"]):
            raise ValueError(f"收窄后的 PATH 中仍能找到 {name}，请使用独立的 Python 和 Git")
    return env


def canonical(path):
    """Compare Tracker paths lexically, even after the temporary inputs are gone."""
    value = str(path).replace("/", "\\").upper()
    if value.startswith("\\\\?\\UNC\\"):
        value = "\\\\" + value[8:]
    value = ntpath.normpath(value.removeprefix("\\\\?\\"))
    if SHORT_ROOT != REAL_ROOT and value.startswith(SHORT_ROOT):
        return REAL_ROOT + value[len(SHORT_ROOT):]
    return value


def invocations(logs, blocked, *, empty_browser=None):
    # /k includes the call chain. In a real trace one LINK spawned several
    # .read.N logs, each with a command header. Neither a shared prefix nor an
    # identical command line proves two fragments belong to the same invocation.
    prefixes = tuple(canonical(root) + "\\" for root in blocked)
    for log in logs.glob("*.read.*.tlog"):
        image, args, inputs = None, "", set()
        with log.open(encoding="utf-16") as stream:
            for line in stream:
                line = line.rstrip("\r\n").removeprefix("\ufeff")
                if line.upper().startswith("#COMMAND:"):
                    if image:
                        yield log.name.lower(), image, args, inputs
                    match = re.fullmatch(r'(?:"([^"]+)"|(\S+))(?:\s+(.*))?', line[9:].strip())
                    if not match:
                        raise ValueError(f"{log.name} 的跟踪命令不完整")
                    image = canonical(match[1] or match[2])
                    args, inputs = (match[3] or "").upper(), set()
                    path = image
                else:
                    if not ntpath.isabs(line) and not line.startswith("/"):
                        if not image and line.strip():
                            raise ValueError(f"{log.name} 的读取缺少先行命令头，无法归属")
                        continue
                    path = canonical(line)
                    inputs.add(path)
                if path.startswith(prefixes):
                    raise ValueError(f"{log.name} 发现本机来源 · {path[:200]}")
                if not image:
                    raise ValueError(f"{log.name} 的读取缺少先行命令头，无法归属")
        if image:
            yield log.name.lower(), image, args, inputs
        # A Chromium helper can leave just the UTF-16 BOM, or a zero-byte
        # placeholder. Neither can supply an image, arguments or file reads.
        elif (empty_browser is not None and log.stat().st_size == 0
              and (child := BROWSER_LOG.fullmatch(log.name.lower())) and child[2]):
            empty_browser.append(child[1])
        elif log.stat().st_size != 2 or log.read_bytes() != b"\xff\xfe":
            raise ValueError(f"{log.name} 缺少可核对的跟踪命令")


def check_control(logs, controls):
    expected = {canonical(p) for p in controls}
    for _, image, _, inputs in invocations(logs, ()):
        if image == canonical(sys.executable) and expected <= inputs:
            return
    raise ValueError("子进程已知读取未能确认，请检查 MSBuild 的 x64 Tracker")


UI_SCRIPTS = ("ui.cjs", "media_ui.cjs", "visual_ui.cjs")
# Tracker /k omits the ID of the first instance. Later instances carry
# the same Node PID in its own logs and those of the Chromium it launched.
NODE_LOG = re.compile(r"(python-node(?:\.\d+)?)\.read\.\d+\.tlog")
BROWSER_LOG = re.compile(r"(python-node(?:\.\d+)?)-(?:chrome-headless-shell|headless_shell)(\.\d+)?\.read\.\d+\.tlog")


def ui_evidence(script):
    return f"{script} · Node、Playwright 与 Chromium"


def expected(action, ui, portable):
    checks = {"资源编译", "C++ 头文件", "C++ 链接"}
    if portable:
        checks.update(("vcruntime.h", "vector", "libcmt.lib"))
    if action != "test":
        checks.update(("Rust 标准库", "Rust 链接"))
    if action == "build":
        checks.add("项目链接")
    if action in ("build", "test"):
        checks.add("cargo build")
    if ui:
        checks.add("Node 与 Playwright")
    if action == "test":
        checks.add("cargo test")
        if ui:
            checks.update(map(ui_evidence, UI_SCRIPTS))
    return checks


def audit(logs, blocked, record, action, ui=False, *, host_vc=None, summary=None):
    sources, host = record["sources"], record["host"]

    def package(part):
        return packages.deployment(ROOT, sources[part]) / part

    sdk, rust, version = package("windows-sdk"), package("rust"), host["sdk"]
    rc = canonical(sdk / "bin" / version / "x64/rc.exe")
    sdk_headers = {canonical(sdk / "Include" / version / name) for name in ("um/Windows.h", "ucrt/stdio.h")}
    libs = sdk / "Lib" / version
    kernel = canonical(libs / "um/x64/kernel32.lib")
    ucrt = {canonical(libs / "ucrt/x64" / name) for name in ("ucrt.lib", "libucrt.lib")}
    portable = sources.get("msvc", "system") != "system"
    vc = package("msvc") / "VC/Tools/MSVC" / host["msvc"] if portable else host_vc
    compiler, linker = (canonical(vc / windows_sdk.BIN / name) for name in ("cl.exe", "link.exe"))
    headers = {name: canonical(vc / "include" / name) for name in ("vector", "vcruntime.h")}
    static = canonical(vc / "lib/x64/libcmt.lib")
    runtime = {static, canonical(vc / "lib/x64/msvcrt.lib")}
    cargo, rustc = (canonical(rust / "bin" / name) for name in ("cargo.exe", "rustc.exe"))
    stdlib = canonical(rust / "lib/rustlib/x86_64-pc-windows-msvc/lib")
    manifest = {canonical(ROOT / name) for name in ("Cargo.toml", "Cargo.lock")}
    if ui:
        node = canonical(package("node") / "bin/node.exe")
        playwright = canonical(package("playwright") / "playwright/index.js")
        # The test has already reclaimed its private cache. Only the exact
        # session recorded by this audited command can supply launch evidence.
        if action == "test":
            session = record.get("browser_session")
            if not isinstance(session, str) or not re.fullmatch(r"browser-[0-9a-f]{16}", session):
                raise ValueError("无法核对本轮 Chromium 运行目录，请重新审计")
            cache = ROOT / ".work/tmp" / session
        else:
            cache = package("browser")
        revision = record["tools"].get("browser_revision")
        if not isinstance(revision, str) or not re.fullmatch(r"[0-9]{1,12}", revision):
            raise ValueError("无法核对本轮 Chromium 修订号，请重新审计")
        shell = cache / ("chromium_headless_shell-" + revision)
        browsers = {canonical(shell / name) for name in (
            "chrome-headless-shell-win64/chrome-headless-shell.exe", "chrome-win/headless_shell.exe")}

    seen, browser_parents, wrong_browser = set(), set(), set()
    scripts_by_parent = {}
    empty_browser = [] if action == "test" and ui else None
    for log, image, args, inputs in invocations(logs, blocked, empty_browser=empty_browser):
        files = {ntpath.basename(path) for path in inputs}
        if image == cargo and manifest <= inputs:
            command = args.partition(" ")[0]
            if command in ("BUILD", "TEST"):
                seen.add("cargo " + command.lower())
        if ui and image == node and playwright in inputs:
            seen.add("Node 与 Playwright")
            parent = NODE_LOG.fullmatch(log)
            if parent:
                for name in UI_SCRIPTS:
                    path = canonical(ROOT / "tests" / name)
                    # A layout-only launch does not exercise the main UI scenarios.
                    command = args.removesuffix(" --SKIP-LAYOUT") if name == "ui.cjs" else args
                    if path in inputs and canonical(command.strip('"')) in (path, canonical("tests/" + name)):
                        scripts_by_parent.setdefault(parent[1], set()).add(name)
        if ui and "--TYPE=" not in args and (child := BROWSER_LOG.fullmatch(log)):
            if image not in browsers:
                wrong_browser.add(child[1])
            elif ntpath.join(ntpath.dirname(image), "ICUDTL.DAT") in inputs:
                browser_parents.add(child[1])
        if image == rc and "PROBE.RC" in files:
            seen.add("资源编译")
        if image == compiler and "PROBE.CPP" in files:
            seen.update(name for name, path in headers.items() if path in inputs)
            if sdk_headers <= inputs and set(headers.values()) <= inputs:
                seen.add("C++ 头文件")
        if image not in (rustc, linker):
            continue
        std = any(ntpath.dirname(p) == stdlib and re.fullmatch(r"LIBSTD-[0-9A-F]+\.RLIB", ntpath.basename(p))
                  for p in inputs)
        if image == rustc and std:
            seen.add("Rust 标准库")
        if image != linker or kernel not in inputs or not (ucrt & inputs and runtime & inputs):
            continue
        if "PROBE.OBJ" in files:
            seen.add("C++ 链接")
            if static in inputs:
                seen.add("libcmt.lib")
        if std and "-rustc" in log and "-cargo" not in log and any(
                name.startswith("PROBE.") and name.endswith(".O") for name in files):
            seen.add("Rust 链接")
        if std and "-cargo" in log and any(re.fullmatch(r"CLOUD_DRIVE\..+\.O", name) for name in files):
            seen.add("项目链接")

    # Each script needs its own selected browser. Two different scripts
    # sharing an ambiguous parent cannot borrow a single valid launch.
    browser_parents.difference_update(wrong_browser)
    for parent, scripts in scripts_by_parent.items():
        if len(scripts) == 1 and parent in browser_parents:
            seen.add(ui_evidence(next(iter(scripts))))
    if action == "doctor" and browser_parents:
        seen.add("Chromium")
    required = expected(action, ui, portable)
    optional = {"项目链接", "Rust 链接"} if action == "test" else set()
    if action == "doctor" and ui:
        optional.add("Chromium")
    result = summary if summary is not None else {}
    result.update(covered=sorted(seen), missing=sorted(required - seen), unobserved=sorted(optional - seen))
    if empty_browser:
        # The chain can only restrict acceptance. Never merge fragments to
        # reconstruct a command or count an empty file as a browser launch.
        result["unobserved"].append(f"Chromium 空片段 {len(empty_browser)} 个")
        if not set(empty_browser) <= browser_parents:
            result["missing"].append("同一 Node 子进程链中的独立 Chromium 读取")
    if result["missing"]:
        result["status"] = "incomplete"
        raise ValueError("缺少来自所选包的实际读取记录 · " + "、".join(result["missing"]))
    result["status"] = "passed"
    return result


def tracked(command, env):
    # FileTracker can report FTK2009 and omit long paths even when the child
    # succeeds. A partial log is not evidence of isolation.
    incomplete = False
    with subprocess.Popen(command, env=env, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        for line in proc.stdout:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
            if re.search(rb"\bFTK\d{4}\b", line):
                incomplete = True
    if incomplete:
        raise ValueError("MSBuild 跟踪记录不完整。路径过长时请改用较短的副本目录，再重新审计")
    return proc.returncode


def main():
    parser = argparse.ArgumentParser(description="在一次性 Windows 源码副本上收窄环境并审计实际文件读取")
    parser.add_argument("action", choices=["doctor", "build", "test"],
                        help="doctor 检查环境，build 清理并发布，test 复用构建并执行完整回归")
    parser.add_argument("--ui", action="store_true")
    args = parser.parse_args()
    if profiles.target() != "x86_64-pc-windows-msvc" or sys.maxsize < 2**32:
        parser.error("此实验需要 Windows x64、64 位 Python 和 Visual Studio 的 x64 MSBuild")
    if args.action == "build" and args.ui:
        parser.error("界面检查请用 doctor --ui 或 test --ui")
    import repo
    scope = args.action + (" --ui" if args.ui else " --all" if args.action == "test" else "")
    with repo.repository_lock():
        run, selected = reports.begin_audit(ROOT, scope)
    required = profiles.build_parts() + (profiles.UI if args.ui else ())
    portable = selected["sources"].get("msvc", "system") != "system"
    summary = {"status": "failed", "controls": 0, "covered": [], "unobserved": [],
               "missing": sorted(expected(args.action, args.ui, portable))}
    try:
        missing = [key for key in required if (key != "msvc" or portable)
                   and selected["sources"][key] in ("off", "system")]
        if missing:
            parser.error("请先获取本机环境或导入环境包，缺少组件 · " + "、".join(missing))
        status = verify(args, selected, portable, run, summary)
    finally:
        with repo.repository_lock():
            reports.finish_audit(ROOT, run, summary)
    if not status:
        print("读取审计通过 · " + "、".join(summary["covered"]), flush=True)
        if summary["unobserved"]:
            print("本次未能核实 · " + "、".join(summary["unobserved"]), flush=True)
        if args.action == "test" and "项目链接" not in summary["covered"]:
            print("测试可复用已有产物。核对从零构建请在一次性副本运行 tests/windows_isolated.py build。", flush=True)
    return status


def verify(args, selected, portable, run, summary):
    tools, vc, host_vc = tracker_tools(portable)
    exe, dll = tools / "Tracker.exe", tools / "FileTracker64.dll"
    if not exe.is_file() or not dll.is_file():
        raise ValueError("缺少 x64 MSBuild Tracker，无法核实文件读取")
    tracker = [exe, "/d", dll, "/k", "/m", "/if"]
    blocked, controls = host_tools()
    blocked.update(host_vc)
    for root in host_vc:
        controls.update(root.glob("Tools/MSVC/*/include/vector"))
        controls.update(root.glob("Tools/MSVC/*/lib/x64/libcmt.lib"))
    work = directory(ROOT, ".work", "tmp", create=True)
    with tempfile.TemporaryDirectory(prefix="audit-", dir=work) as temp:
        tmp = Path(temp)
        env = child_env(tmp)
        if vc:
            env["VCTOOLSINSTALLDIR"] = str(vc)
        check = directory(tmp, "check", create=True)
        logs = directory(tmp, "build", create=True)
        controls.add(ROOT / "Cargo.toml")
        status = tracked([*tracker, check, "/c", sys.executable, "-S", "-c",
                          "import subprocess,sys; subprocess.check_call(sys.argv[1:])",
                          sys.executable, "-S", "-c",
                          "import sys; [open(p,'rb').read(1) for p in sys.argv[1:]]", *controls], env)
        if status:
            raise ValueError("对照命令失败，请检查 MSBuild 的 x64 Tracker")
        check_control(check, controls)
        summary["controls"] = len(controls)
        print(f"跟踪对照通过 · {len(controls)} 个文件 · 仅审计读取，不拦截文件访问或网络", flush=True)
        env["CLOUD_DRIVE_EXPECTED_ENVIRONMENT"] = selected["name"]
        cmd = ["repo.py", args.action]
        if args.action != "doctor":
            cmd.append("--offline")
        if args.ui:
            cmd.append("--ui")
        elif args.action == "test":
            cmd.append("--all")
        env["CLOUD_DRIVE_AUDIT_RUN"] = run
        status = tracked([*tracker, logs, "/c", sys.executable, "-B", *cmd], env)
        if status:
            return status
        record = reports.pending_audit(ROOT, run)
        if record["status"] != 0 or ("phase" in record and args.action != "doctor"):
            raise ValueError("缺少本次操作成功记录，无法确认读取审计")
        audit(logs, blocked, record, args.action, args.ui, host_vc=vc, summary=summary)
        return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
