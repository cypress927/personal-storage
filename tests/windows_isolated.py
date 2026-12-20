"""Audit a trusted disposable Windows checkout with MSBuild FileTracker."""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.repository import packages, profiles
from tools.repository.paths import directory, program_path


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


def reads(logs, blocked=(), commands=None):
    # /k preserves caller names. /m retains reads of temporary files. Avoid /a and /e,
    # which would also record GetFileAttributes (e.g. tool discovery).
    prefixes = tuple(str(root).upper() + "\\" for root in blocked)
    for log in logs.glob("*.read.*.tlog"):
        process = log.name.lower().split(".read.")[0]
        with log.open(encoding="utf-16") as stream:
            for line in stream:
                line = line.rstrip().upper()
                command = line.startswith("#COMMAND: ")
                if command:
                    line = line.removeprefix("#COMMAND: ")
                    line = line[1:].partition('"')[0] if line.startswith('"') else line.partition(" ")[0]
                line = line.removeprefix("\\\\?\\")
                if line.startswith(prefixes):
                    raise ValueError(f"{log.name} 发现本机来源 · {line[:200]}")
                if not command:
                    yield process, line
                elif commands is not None:
                    commands[process] = line


def audit(logs, blocked, sources, action):
    sdk = str(packages.deployment(ROOT, sources["windows-sdk"]) / "windows-sdk").upper() + "\\"
    rust = str(packages.deployment(ROOT, sources["rust"]) / "rust").upper() + "\\"
    vc = None
    if sources.get("msvc", "system") != "system":
        vc = str(packages.deployment(ROOT, sources["msvc"]) / "msvc").upper() + "\\VC\\TOOLS\\MSVC\\"
    seen = set()
    commands = {}
    links = {}
    for log, path in reads(logs, blocked, commands):
        image = commands.get(log, "")
        if vc and "-cl" in log and path.startswith(vc) and image.startswith(vc) and image.endswith(r"\CL.EXE"):
            if path.endswith(r"\INCLUDE\VECTOR"):
                seen.add("vector")
            if path.endswith(r"\INCLUDE\VCRUNTIME.H"):
                seen.add("vcruntime.h")
        if "-rc" in log and path.endswith(r"\PROBE.RC"):
            seen.add("资源编译")
        if "-cl" in log and path.startswith(sdk):
            if path.endswith(r"\UM\WINDOWS.H"):
                seen.add("windows.h")
            if path.endswith(r"\UCRT\STDIO.H"):
                seen.add("stdio.h")
        if "-link" not in log:
            continue
        if vc and not (image.startswith(vc) and image.endswith(r"\LINK.EXE")):
            continue
        inputs = links.setdefault(log, set())
        if vc and path.startswith(vc):
            if path.endswith(r"\LIB\X64\LIBCMT.LIB"):
                inputs.add("libcmt")
            if path.endswith(r"\LIB\X64\MSVCRT.LIB"):
                inputs.add("msvcrt")
        if path.startswith(sdk) and path.endswith(r"\UM\X64\KERNEL32.LIB"):
            inputs.add("kernel32")
        if path.startswith(sdk) and path.endswith((r"\UCRT\X64\UCRT.LIB", r"\UCRT\X64\LIBUCRT.LIB")):
            inputs.add("ucrt")
        if path.startswith(rust) and path.endswith(".RLIB") and r"\LIBSTD-" in path:
            inputs.add("std")
        if path.endswith(r"\PROBE.OBJ"):
            inputs.add("cpp")
        if re.search(r"\\CLOUD_DRIVE[.-][^\\\s]*\.O$", path):
            inputs.add("app")
    for log, inputs in links.items():
        if {"kernel32", "ucrt"} <= inputs and (not vc or inputs & {"libcmt", "msvcrt"}):
            if "cpp" in inputs:
                seen.add("C++ 链接")
                if "libcmt" in inputs:
                    seen.add("libcmt.lib")
            if "std" in inputs and "-rustc" in log and "-cargo" not in log:
                seen.add("Rust 链接")
            if {"std", "app"} <= inputs and "-cargo" in log:
                seen.add("项目链接")
    expected = {"资源编译", "windows.h", "stdio.h", "C++ 链接"}
    if vc:
        expected.update(("vector", "vcruntime.h", "libcmt.lib"))
    if action != "test":
        expected.add("Rust 链接")
    if action == "build":
        expected.add("项目链接")
    if expected - seen:
        raise ValueError("缺少来自所选包的实际读取记录 · " + "、".join(sorted(expected - seen)))
    print("读取审计通过 · " + "、".join(sorted(seen)), flush=True)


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
    selected = profiles.read(ROOT)
    required = profiles.build_parts() + (profiles.UI if args.ui else ())
    portable = selected["sources"].get("msvc", "system") != "system"
    missing = [key for key in required if (key != "msvc" or portable)
               and selected["sources"][key] in ("off", "system")]
    if missing:
        parser.error("请先为这些组件选择资源包并切换方案 · " + "、".join(missing))

    tools, vc, host_vc = tracker_tools(portable)
    exe, dll = tools / "Tracker.exe", tools / "FileTracker64.dll"
    if not exe.is_file() or not dll.is_file():
        parser.error("所选 MSVC 所在的 Visual Studio 缺少 x64 MSBuild Tracker，无法核实文件读取")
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
        if status or not {str(p).upper() for p in controls} <= {p for _, p in reads(check)}:
            raise ValueError("子进程已知读取未能确认，请检查 MSBuild 的 x64 Tracker")
        print(f"跟踪对照通过 · {len(controls)} 个文件 · 仅审计读取，不拦截文件访问或网络", flush=True)
        cmd = ["repo.py", args.action, "--profile", selected["name"]]
        if args.action != "doctor":
            cmd.append("--offline")
        if args.ui:
            cmd.append("--ui")
        elif args.action == "test":
            cmd.append("--all")
        status = tracked([*tracker, logs, "/c", sys.executable, "-B", *cmd], env)
        if status:
            return status
        audit(logs, blocked, selected["sources"], args.action)
        return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
