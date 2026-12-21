"""Preflight local tools and dependencies before clearing any build output."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from .paths import load, program_path

MSVC_FLAGS = "CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_RUSTFLAGS"
STATIC_CRT = "-Ctarget-feature=+crt-static"


def offline_mode(env, offline):
    env.update(RUSTUP_AUTO_INSTALL="0", RUSTUP_NO_UPDATE_CHECK="1",
               npm_config_update_notifier="false", npm_config_audit="false",
               PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD="1")
    if offline:
        env.update(CARGO_NET_OFFLINE="true", npm_config_offline="true", GIT_TERMINAL_PROMPT="0")
    else:
        env.pop("CARGO_NET_OFFLINE", None)


def bind_build(env, *, toolchain=None):
    """Discover the user's tools only when this operation needs system Rust."""
    rustup = Path(env.get("RUSTUP_HOME") or Path.home() / ".rustup")
    # The child's CARGO_HOME already points to the repository cache.
    cargo_bin = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo") / "bin"
    search = [env.get("PATH", ""), str(cargo_bin)]
    if toolchain:
        # A +toolchain argument needs the proxy and matching rustc for V8.
        env["RUSTUP_TOOLCHAIN"] = toolchain
        search.reverse()
    else:
        stable = list((rustup / "toolchains").glob("stable-*/bin"))
        if len(stable) == 1:
            search.insert(0, str(stable[0]))
    env.update(PATH=os.pathsep.join(search), RUSTUP_HOME=str(rustup))

    # The Windows V8 library expects LIBCMT. Use the static CRT for Rust and cc-rs too.
    if os.name == "nt":
        env.setdefault(MSVC_FLAGS, STATIC_CRT)


def executable(env, name):
    """Windows process creation does not search the supplied child PATH."""
    if os.name == "nt":
        return program_path(env, name)
    return name


def probe(root, env, *cmd):
    try:
        result = subprocess.run(cmd, cwd=root, env=env, capture_output=True, timeout=15)
        if result.returncode == 0:
            return result.stdout.decode("utf-8", "replace").replace("\r\n", "\n").strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def required_tools(root, env, suite, ui, *, rust=True, selected=None, problems=None):
    checks = [("rustc", "-vV"), ("cargo", "-V")] if rust else []
    if suite and (selected is None or "fmt" in selected):
        checks.extend([("rustfmt", "-V"), ("cargo-fmt", "--version")])
    if suite and (selected is None or "clippy" in selected):
        checks.append(("cargo-clippy", "-V"))
    versions = {}
    for name, flag in checks:
        try:
            output = probe(root, env, executable(env, name), flag)
        except FileNotFoundError:
            # On Windows the lookup happens before probe starts the process.
            if problems is None:
                raise
            output = ""
        if not output:
            message = f"{name} 无法运行，请用 doctor 检查环境并补齐 Rust 工具组"
            if problems is not None and name in ("rustfmt", "cargo-fmt", "cargo-clippy"):
                problems.setdefault("clippy" if name == "cargo-clippy" else "fmt", message)
                continue
            raise ValueError(message)
        versions[name] = output.splitlines()[0]
        if name == "rustc":
            match = re.search(r"^host: ([A-Za-z0-9_-]+)$", output, re.M)
            if not match:
                raise ValueError("无法识别 rustc -vV 的主机目标")
            versions["target"] = match[1]
            versions["rustc"] = output
    if ui:
        node = executable(env, "node")
        versions["node"] = probe(root, env, node, "--version")
        if not versions["node"]:
            raise ValueError("界面测试需要 Node.js，请先安装并加入 PATH")
        versions.update(browser_tools(root, env, node, versions["node"]))
    return versions


def browser_tools(root, env, node, node_version):
    """Use the same Node module resolution and Chromium cache as the test scripts."""
    local = root / ".work/node_modules"
    if local.is_dir():
        env["NODE_PATH"] = os.pathsep.join(filter(None, (str(local), env.get("NODE_PATH"))))
    resolved = probe(root, env, node, "-e",
                     "const pw=require('playwright');"
                     "if(pw.chromium) console.log(require.resolve('playwright-core/package.json',"
                     "{paths:[require.resolve('playwright')]}))")
    if not resolved:
        raise ValueError("无法加载 Playwright，请按 docs/构建.md 安装 Playwright 与 Chromium")
    core = Path(resolved).parent
    package = load(Path(resolved), {})
    version = package.get("version")
    engines = package.get("engines", {})
    if not isinstance(version, str) or not version or not isinstance(engines, dict):
        raise ValueError("无法识别 Playwright 版本，请重新安装 Playwright")
    minimum = re.fullmatch(r">=\s*(\d+)", str(engines.get("node", "")))
    major = re.match(r"v(\d+)", node_version)
    if minimum and (not major or int(major[1]) < int(minimum[1])):
        raise ValueError(f"当前 Playwright 需要 Node.js {minimum[1]} 或以上版本")
    browsers = load(core / "browsers.json", {}).get("browsers")
    if not isinstance(browsers, list):
        raise ValueError("无法识别浏览器清单，请重新安装 Playwright")
    shell = next((item for item in browsers
                  if isinstance(item, dict) and item.get("name") == "chromium-headless-shell"), {})
    revision = shell.get("revision", "")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9]+", revision):
        raise ValueError("找不到 Playwright 对应的 Chromium 版本，请重新安装 Playwright")
    custom = env.get("PLAYWRIGHT_BROWSERS_PATH")
    if custom == "0":
        cache = core / ".local-browsers"
    elif custom:
        cache = root / custom
    elif (root / ".work/ms-playwright").is_dir():
        cache = root / ".work/ms-playwright"
    elif os.name == "nt":
        cache = Path(env["LOCALAPPDATA"]) / "ms-playwright"
    elif sys.platform == "darwin":
        cache = Path(env["HOME"]) / "Library/Caches/ms-playwright"
    else:
        cache = Path(env["XDG_CACHE_HOME"]) / "ms-playwright"
    folder = cache / f"chromium_headless_shell-{revision}"
    binaries = {"headless_shell", "headless_shell.exe", "chrome-headless-shell", "chrome-headless-shell.exe"}
    if not any(p.name in binaries and p.is_file() for p in folder.rglob("*")):
        raise ValueError(f"缺少 Chromium {folder}，请按 docs/构建.md 安装对应的无头浏览器")
    # The GUI fixture changes HOME to isolate its own instance.
    env["PLAYWRIGHT_BROWSERS_PATH"] = str(cache)
    return {"playwright": version, "chromium": revision}


def link_probe(root, env):
    """Check that rustc can find its standard library and the native linker."""
    with tempfile.TemporaryDirectory(dir=env["TMPDIR"], prefix="link-") as scratch:
        output = Path(scratch) / ("probe.exe" if os.name == "nt" else "probe")
        flags = []
        if os.name == "nt":
            linker = env.get("CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER")
            if linker:
                flags.extend(["-C", "linker=" + linker])
            if env.get(MSVC_FLAGS) == STATIC_CRT and not (env.get("RUSTFLAGS") or env.get("CARGO_ENCODED_RUSTFLAGS")):
                flags.append(STATIC_CRT)
        check = subprocess.run([executable(env, "rustc"), *flags, "--crate-name", "probe", "-", "-o", str(output)],
                               cwd=root, env=env, input=b"fn main() {}", capture_output=True)
        if check.returncode:
            detail = check.stderr.decode("utf-8", "replace").strip()
            raise ValueError(f"无法链接最小程序，请检查系统开发工具和 SDK。{detail}")


def dependencies(root, args, env, versions):
    if args.action in ("build", "verify", "doctor") or getattr(args, "full", False):
        link_probe(root, env)
    cargo = executable(env, "cargo")
    cmd = [cargo, "fetch", "--locked", "--target", versions["target"]]
    local = args.offline or env.get("CARGO_NET_OFFLINE") == "true"
    if local:
        result = subprocess.run([*cmd, "--offline"], cwd=root, env=env, stderr=subprocess.PIPE)
        if not result.returncode:
            return
        message = result.stderr.decode("utf-8", "replace").replace("\r\n", "\n").strip()
        raise ValueError(f"离线依赖预检失败，原产物保留。请联网执行 fetch 补齐依赖\n{message}")
    if subprocess.run(cmd, cwd=root, env=env).returncode:
        raise ValueError("Cargo 依赖预检失败，原产物保留，请检查 Cargo.lock 和资源来源")


def preflight(root, args, env, prepare_runtime, *, suite=False):
    """A missing local tool blocks only the modules that need it in an incremental run."""
    offline_mode(env, args.offline)
    if not suite or args.action != "test" or args.full:
        bind_build(env)
        versions = required_tools(root, env, suite, getattr(args, "ui", False))
        prepare_runtime(env, args.offline)
        if args.action in ("build", "verify", "doctor") or getattr(args, "full", False):
            dependencies(root, args, env, versions)
        return versions

    args.problems = {}
    versions = {}
    cargo = {m.id for m in args.modules if "cargo" in m.resources}
    if cargo:
        try:
            bind_build(env)
            versions.update(required_tools(root, env, True, False, selected=cargo, problems=args.problems))
        except (OSError, ValueError) as exc:
            args.problems.update(dict.fromkeys(cargo, str(exc)))
        else:
            # Formatting reads Rust sources without linking V8.
            if cargo - {"fmt"}:
                try:
                    prepare_runtime(env, args.offline)
                except (OSError, ValueError) as exc:
                    args.problems.update(dict.fromkeys(cargo - {"fmt"}, str(exc)))
    browser = {m.id for m in args.modules if "browser" in m.resources}
    if browser:
        try:
            versions.update(required_tools(root, env, False, True, rust=False))
        except (OSError, ValueError) as exc:
            args.problems.update(dict.fromkeys(browser, str(exc)))
    return versions
