"""Run Windows tests once under MSBuild FileTracker and verify the observed reads."""
import ntpath
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from . import packages, profiles, runner, windows_sdk
from .paths import TOOL_DIRS, directory, load, program_path, script_path

ROOT = script_path(__file__).parents[2]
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
        vc = windows_sdk.msvc_root(os.environ)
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
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONNOUSERSITE="1",
               PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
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
FULL_SCRIPTS = ("ui.cjs", "ui.cjs --layout-only", "media_ui.cjs", "visual_ui.cjs --real",
                "vision.cjs", "repo_gui.cjs")
# Tracker /k omits the ID of the first instance. Later instances carry
# the same Node PID in its own logs and those of the Chromium it launched.
# The repository UI runs via a Python fixture which starts the Node driver.
NODE_CHAIN = r"((?:python(?:\.\d+)?-)+node(?:\.\d+)?)"
NODE_LOG = re.compile(NODE_CHAIN + r"\.read\.\d+\.tlog")
BROWSER_LOG = re.compile(NODE_CHAIN + r"-(?:chrome-headless-shell|headless_shell)(\.\d+)?\.read\.\d+\.tlog")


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
        checks.update(("Node 与 Playwright", "playwright-core"))
    if action == "test":
        checks.add("cargo test")
        if ui:
            checks.update(map(ui_evidence, UI_SCRIPTS))
    return checks


def required():
    cold = expected("build", True, True) | {"cargo test", "Cargo 依赖源码", "V8 静态库"}
    materials = {"视觉样本和模型", "语音模型", "FFmpeg", "rclone"}
    return cold | materials | set(map(ui_evidence, FULL_SCRIPTS))


def _ui_script(root, args, inputs, full):
    match = re.fullmatch(r'(?:"([^"]+)"|(\S+))(?:\s+(.*))?', args)
    if not match:
        return None
    script, flags = canonical(match[1] or match[2]), match[3] or ""
    for label in FULL_SCRIPTS if full else UI_SCRIPTS:
        name, _, option = label.partition(" ")
        path = canonical(root / "tests" / name)
        if path not in inputs or script not in (path, canonical("tests/" + name)):
            continue
        if flags == option.upper() or (label == "ui.cjs" and flags == "--SKIP-LAYOUT") or label == "vision.cjs":
            return label
    return None


def _suite_observer(root, record, node, seen):
    session = record.get("suite_session")
    if not isinstance(session, str) or not re.fullmatch(r"suite-[a-zA-Z0-9_-]+", session):
        raise ValueError("无法核对本轮测试材料目录，请重新运行全面测试")
    tmp = root / ".work/tmp"
    base = tmp / session
    helpers = base / "helpers"
    whisper, ffmpeg, rclone = (canonical(helpers / name) for name in ("whisper-cli.exe", "ffmpeg.exe", "rclone.exe"))
    model = canonical(helpers / "ggml-base.bin")
    samples = ("astronaut.png", "chelsea.png", "models/clip.onnx", "models/face_recognition_model-shard1")
    vision = {canonical(base / name) for name in samples}
    vision.add(canonical(root / "tests/vision.cjs"))
    webdav = {rclone, canonical(root / "tests/remote_webdav.py")}
    python = canonical(sys.executable)
    allowed = (canonical(helpers) + "\\", canonical(tmp) + "\\T-")

    def inspect(log, image, inputs):
        if (ntpath.basename(image) in ("WHISPER-CLI.EXE", "FFMPEG.EXE", "FFPROBE.EXE", "RCLONE.EXE")
                and not image.startswith(allowed)):
            raise ValueError(f"{log} 使用了测试目录以外的助手 · {image[:200]}")
        if image == node and vision <= inputs:
            seen.add("视觉样本和模型")
        if image == whisper and model in inputs:
            seen.add("语音模型")
        if image == ffmpeg:
            seen.add("FFmpeg")
        # The WebDAV test copies the helper into its disposable server instance.
        if image == python and webdav <= inputs:
            seen.add("rclone")

    return inspect


def _full_observer(root, package, record, vc, sdk, version, browsers, seen):
    """Check the cold build, and reject mixed provenance even after a good invocation."""
    bins = {"CLOUD_DRIVE_RUST_BIN": package("rust") / "bin",
            "CLOUD_DRIVE_NODE_BIN": package("node") / "bin",
            "CLOUD_DRIVE_MSVC_BIN": vc / windows_sdk.BIN,
            "CLOUD_DRIVE_SDK_BIN": sdk / "bin" / version / "x64"}
    tools = {name.upper() + ".EXE": canonical(bins[key] / (name + ".exe"))
             for key, names in TOOL_DIRS.items() for name in names}
    target = canonical(root / ".work/target") + "\\"
    vendor = canonical(package("cargo")) + "\\"
    selected = (vendor, target, canonical(root / "src") + "\\", canonical(package("rust")) + "\\",
                canonical(sdk) + "\\", canonical(vc) + "\\", canonical(root / ".work/tmp") + "\\")
    playwright = canonical(package("playwright")) + "\\"
    runtime = load(root / "tools/v8.json", {})
    if not isinstance(runtime.get("version"), str):
        raise ValueError("无法核对所选 V8 版本，请检查 tools/v8.json")
    filename = "rusty_v8_release_x86_64-pc-windows-msvc.lib.gz"
    archives = {canonical(package("v8") / name) for name in (filename, f"v{runtime['version']}-{filename}")}
    suite = _suite_observer(root, record, tools["NODE.EXE"], seen)

    def inspect(log, image, inputs):
        suite(log, image, inputs)
        name = ntpath.basename(image)
        if ((name in tools and ntpath.isabs(image) and tools[name] != image)
                or (name in ("CHROME-HEADLESS-SHELL.EXE", "HEADLESS_SHELL.EXE", "CHROME.EXE")
                    and image not in browsers)):
            raise ValueError(f"{log} 使用了环境包以外的工具 · {image[:200]}")
        if image == tools["NODE.EXE"]:
            for path in inputs:
                if (path.endswith((".JS", ".MJS", ".CJS", ".NODE")) and not path.startswith(playwright)
                        and any(p in path for p in ("\\NODE_MODULES\\", "\\PLAYWRIGHT\\", "\\PLAYWRIGHT-CORE\\"))):
                    raise ValueError(f"{log} 使用了环境包以外的 Node 依赖 · {path[:200]}")
        if name.startswith(("BUILD-SCRIPT-", "BUILD_SCRIPT_")):
            for path in inputs:
                if path.endswith(filename.upper()) and path not in archives:
                    raise ValueError(f"{log} 使用了环境包以外的 V8 静态库 · {path[:200]}")
            if image.startswith(target) and "-cargo" in log and archives & inputs:
                seen.add("V8 静态库")
        if name in ("RUSTC.EXE", "CLIPPY-DRIVER.EXE", "LINK.EXE", "CL.EXE", "LIB.EXE"):
            for path in inputs:
                if (path.endswith((".RS", ".RLIB", ".RMETA", ".LIB", ".H", ".HPP"))
                        and not path.startswith(selected)):
                    raise ValueError(f"{log} 读取了环境包与项目以外的编译依赖 · {path[:200]}")
                if (image == tools["RUSTC.EXE"] and "-cargo" in log and path.startswith(vendor)
                        and path.endswith(".RS")):
                    seen.add("Cargo 依赖源码")

    return inspect


def audit(logs, blocked, record, action, ui=False, *, host_vc=None, summary=None, root=ROOT):
    full = action == "full"
    if full:
        action, ui = "test", True
    sources, host = record["sources"], record["host"]

    def package(part):
        return packages.component_path(packages.deployment(root, sources[part]), part)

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
    manifest = {canonical(root / name) for name in ("Cargo.toml", "Cargo.lock")}
    if ui:
        node = canonical(package("node") / "bin/node.exe")
        playwright = canonical(package("playwright") / "playwright/index.js")
        core = canonical(package("playwright") / "playwright-core") + "\\"
        # The test has already reclaimed its private cache. Only the exact
        # session recorded by this audited command can supply launch evidence.
        if action == "test":
            session = record.get("browser_session")
            if not isinstance(session, str) or not re.fullmatch(r"browser-[0-9a-f]{16}", session):
                raise ValueError("无法核对本轮 Chromium 运行目录，请重新审计")
            cache = root / ".work/tmp" / session
        else:
            cache = package("browser")
        revision = record["tools"].get("browser_revision")
        if not isinstance(revision, str) or not re.fullmatch(r"[0-9]{1,12}", revision):
            raise ValueError("无法核对本轮 Chromium 修订号，请重新审计")
        shell = cache / ("chromium_headless_shell-" + revision)
        browsers = {canonical(shell / name) for name in (
            "chrome-headless-shell-win64/chrome-headless-shell.exe", "chrome-win/headless_shell.exe")}

    seen, browser_parents, wrong_browser = set(), set(), set()
    if full:
        inspect = _full_observer(root, package, record, vc, sdk, version, browsers, seen)
    scripts_by_parent = {}
    empty_browser = [] if action == "test" and ui else None
    for log, image, args, inputs in invocations(logs, blocked, empty_browser=empty_browser):
        if full:
            inspect(log, image, inputs)
        files = {ntpath.basename(path) for path in inputs}
        if image == cargo and manifest <= inputs:
            command = args.partition(" ")[0]
            if command in ("BUILD", "TEST"):
                seen.add("cargo " + command.lower())
        if ui and image == node and playwright in inputs:
            seen.add("Node 与 Playwright")
            parent = NODE_LOG.fullmatch(log)
            # Node can load a local playwright/index.js but resolve playwright-core
            # from an ancestor's node_modules. Require both in this same invocation.
            if any(path.startswith(core) and path.endswith((".JS", ".MJS", ".CJS"))
                   and "\\NODE_MODULES\\" not in path[len(core):] for path in inputs):
                seen.add("playwright-core")
                if parent and (name := _ui_script(root, args, inputs, full)):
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
    mandatory = required() if full else expected(action, ui, portable)
    optional = {"项目链接", "Rust 链接"} if action == "test" and not full else set()
    if action == "doctor" and ui:
        optional.add("Chromium")
    result = summary if summary is not None else {}
    result.update(covered=sorted(seen), missing=sorted(mandatory - seen), unobserved=sorted(optional - seen))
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


def tracked(command, env, root=ROOT, *, separate=False):
    # FileTracker can report FTK2009 and omit long paths even when the child
    # succeeds. A partial log is not evidence of isolation.
    incomplete = False
    group = runner.process_group() if separate else {}
    with subprocess.Popen(command, env=env, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **group) as proc:
        for line in proc.stdout:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
            if re.search(rb"\bFTK\d{4}\b", line):
                incomplete = True
    if incomplete and not proc.returncode:
        raise ValueError("MSBuild 跟踪记录不完整。路径过长时请改用较短的副本目录，再重新审计")
    return proc.returncode


def tracking(root, tmp, portable, summary):
    """Prove the tracker can see a child read before launching the command."""
    tools, vc, host_vc = tracker_tools(portable)
    exe, dll = tools / "Tracker.exe", tools / "FileTracker64.dll"
    if not exe.is_file() or not dll.is_file():
        raise ValueError("缺少 x64 MSBuild Tracker，无法核实文件读取")
    tracker = [exe, "/d", dll, "/k", "/m", "/if"]
    blocked, controls = host_tools()
    blocked.update(host_vc)
    for vc_home in host_vc:
        controls.update(vc_home.glob("Tools/MSVC/*/include/vector"))
        controls.update(vc_home.glob("Tools/MSVC/*/lib/x64/libcmt.lib"))
    env = child_env(tmp)
    if vc:
        env["VCTOOLSINSTALLDIR"] = str(vc)
    check = directory(tmp, "check", create=True)
    logs = directory(tmp, "build", create=True)
    controls.add(root / "Cargo.toml")
    status = tracked([*tracker, check, "/c", sys.executable, "-S", "-c",
                      "import subprocess,sys; subprocess.check_call(sys.argv[1:])",
                      sys.executable, "-S", "-c",
                      "import sys; [open(p,'rb').read(1) for p in sys.argv[1:]]", *controls], env, root)
    if status:
        raise ValueError("对照命令失败，请检查 MSBuild 的 x64 Tracker")
    check_control(check, controls)
    summary["controls"] = len(controls)
    print(f"跟踪对照通过 · {len(controls)} 个文件 · 仅审计读取，不拦截文件访问或网络", flush=True)
    return [*tracker, logs, "/c"], env, logs, blocked, vc


def run(root, scratch, command, summary):
    """The caller owns the lock and final report. Never rerun the worker or grant export here."""
    summary.update(status="failed", controls=0, covered=[], missing=sorted(required()), unobserved=[])
    if profiles.target() != "x86_64-pc-windows-msvc" or sys.maxsize < 2**32:
        raise ValueError("Windows 读取审计需要 Windows x64、64 位 Python 和 Visual Studio 的 x64 MSBuild")
    prefix, env, logs, blocked, _ = tracking(root, scratch, True, summary)
    for key in ("CLOUD_DRIVE_TEST_EVENTS", "CLOUD_DRIVE_TEST_STOP"):
        if key in os.environ:
            env[key] = os.environ[key]
    status = tracked([*prefix, *command], env, root, separate=True)
    if status:
        return status
    print("正在核对读取审计证据", flush=True)
    record = load(scratch / "result.json", {})
    if (record.get("scope") != profiles.FULL or type(record.get("status")) is not int
            or record["status"] != 0 or "phase" in record
            or not all(isinstance(record.get(key), dict) for key in ("sources", "host", "tools"))
            or not all(isinstance(record["host"].get(key), str)
                       and re.fullmatch(r"\d+(?:\.\d+){1,4}", record["host"][key]) for key in ("sdk", "msvc"))
            or not all(isinstance(record["sources"].get(key), str)
                       and packages.SHA.fullmatch(record["sources"][key]) for key in profiles.available_components())):
        raise ValueError("缺少本轮全面测试的环境或成功记录，无法核对实际读取")
    audit(logs, blocked, record, "full", root=root, summary=summary)
    return 0
