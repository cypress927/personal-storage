"""Bind selected components to a single child environment, before cleanup."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from . import profiles, suites
from .paths import RUST_CORE, TOOL_DIRS, directory, load, program_path, save, validate, windows_keys

MSVC_FLAGS = "CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_RUSTFLAGS"
STATIC_CRT = "-Ctarget-feature=+crt-static"


class MissingRuntime(ValueError):
    pass


def choose_profile(root, args):
    selected = profiles.read(root, getattr(args, "profile", None))
    if hasattr(args, "network_mode"):
        return selected
    network = selected["network"]
    if getattr(args, "offline", False) or os.getenv("CARGO_NET_OFFLINE", "").lower() in ("1", "true"):
        network = "offline"
    args.network_mode = network
    args.offline = network != "allow"
    print(profiles.summary({**selected, "network": network}), flush=True)
    return selected


def offline_mode(env, offline):
    env.update(RUSTUP_AUTO_INSTALL="0", RUSTUP_NO_UPDATE_CHECK="1",
               npm_config_update_notifier="false", npm_config_audit="false",
               PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD="1")
    if offline:
        env.update(CARGO_NET_OFFLINE="true", npm_config_offline="true", GIT_TERMINAL_PROMPT="0")
    else:
        env.pop("CARGO_NET_OFFLINE", None)


def binary(folder, name):
    path = folder / "bin" / (name + (".exe" if os.name == "nt" else ""))
    if not validate(path, False) or not os.access(path, os.X_OK):
        raise ValueError(f"工具组不完整或没有执行权限，缺少 {path}")
    return str(path)


def speech_cmake(env):
    """Use the same CMake discovery for preparation and standalone whisper builds."""
    try:
        return program_path(env, "cmake")
    except FileNotFoundError:
        pass
    if profiles.native_parts() == profiles.WINDOWS:
        from . import windows_msvc, windows_sdk
        vs = windows_msvc.installation_root(windows_sdk.msvc_root(env))
        if vs:
            folder = directory(vs, "Common7", "IDE", "CommonExtensions", "Microsoft", "CMake", "CMake", "bin")
            exe = folder / "cmake.exe"
            if validate(exe, False) and os.access(exe, os.X_OK):
                return str(exe)
        raise ValueError("未找到 CMake。请在 Visual Studio Installer 中检查「用于 Windows 的 C++ CMake 工具」，"
                         "或将 CMake 加入 PATH 后重新启动仓库工具")
    raise ValueError("构建语音工具需要 CMake 和 C++ 编译器，请安装 CMake 并确认可从 PATH 运行")


def _system_rust(env, toolchain):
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


def _rust_tools(suite):
    return TOOL_DIRS["CLOUD_DRIVE_RUST_BIN"] if suite else RUST_CORE


def bind(root, env, paths, *, suite=False, system_rust=False, toolchain=None):
    if profiles.target() == "x86_64-pc-windows-msvc":
        windows_keys(env)
    if "rust" in paths:
        rust = paths["rust"]
        selected = {name: binary(rust, name) for name in _rust_tools(suite)}
        for key in ("RUSTUP_TOOLCHAIN", "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER",
                    "CARGO_BUILD_RUSTC_WRAPPER", "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER", "RUSTFLAGS",
                    "CARGO_BUILD_RUSTC", "CARGO_BUILD_RUSTDOC", "CARGO_BUILD_RUSTFLAGS", MSVC_FLAGS,
                    "CARGO_ENCODED_RUSTFLAGS", "RUSTDOCFLAGS", "CARGO_ENCODED_RUSTDOCFLAGS",
                    "RUSTFMT", "CLIPPY_DRIVER", "CARGO_ALIAS_CLIPPY", "CARGO_ALIAS_FMT"):
            env.pop(key, None)
        env.update(PATH=str(rust / "bin") + os.pathsep + env["PATH"],
                   CLOUD_DRIVE_RUST_BIN=str(rust / "bin"), RUSTUP_HOME=str(root / ".work/rustup"),
                   RUSTC=selected["rustc"], RUSTDOC=selected["rustdoc"], CARGO=selected["cargo"])
        if suite:
            env["RUSTFMT"] = selected["rustfmt"]
    elif system_rust:
        _system_rust(env, toolchain)
    if "cargo" in paths:
        home = directory(root, ".work", "vendor-home", create=True)
        if validate(home / "config", False):
            raise ValueError("独立 Cargo 目录含旧配置，请移走 .work/vendor-home/config")
        location = json.dumps(str(paths["cargo"]), ensure_ascii=False)
        save(home / "config.toml", '[source.crates-io]\nreplace-with = "package"\n'
             f'[source.package]\ndirectory = {location}\n[net]\noffline = true\n')
        env.update(CARGO_HOME=str(home), CARGO_NET_OFFLINE="true")
    if "node" in paths:
        binary(paths["node"], "node")
        folder = str(paths["node"] / "bin")
        env.update(CLOUD_DRIVE_NODE_BIN=folder, PATH=folder + os.pathsep + env["PATH"])
    if {"node", "playwright", "browser"}.intersection(paths):
        for key in ("NODE_OPTIONS", "NODE_COMPILE_CACHE", "PLAYWRIGHT_NODEJS_PATH"):
            env.pop(key, None)
    if "playwright" in paths:
        env.update(NODE_PATH=str(paths["playwright"]),
                   CLOUD_DRIVE_PLAYWRIGHT=str(paths["playwright"] / "playwright"))
    if "browser" in paths:
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(paths["browser"])


def bind_build(root, env, paths, *, suite=False, toolchain=None):
    bind(root, env, paths, suite=suite, system_rust="rust" not in paths, toolchain=toolchain)
    if any(key in paths for key in profiles.WINDOWS):
        from . import windows_sdk
        windows_sdk.bind(paths.get("windows-sdk"), env, paths.get("msvc"))
        windows_sdk.check(env)
    if profiles.target() == "x86_64-pc-windows-msvc":
        # Cargo also starts helpers by name. Check the final search order,
        # including binaries that we do not invoke directly in a probe.
        if "rust" in paths:
            for name in _rust_tools(suite):
                tool = Path(program_path(env, name))
                # Cargo searches CARGO_HOME/bin for subcommands before PATH.
                if name.startswith("cargo-") and env.get("CARGO_HOME"):
                    override = directory(Path(env["CARGO_HOME"]), "bin") / tool.name
                    if override != tool and validate(override, False):
                        raise ValueError(f"Cargo 会优先运行 {override}，请移出此文件后重试")
        if "node" in paths:
            program_path(env, "node")
        # The pinned V8 library requests LIBCMT. Match it in Rust and cc-rs
        # (SQLite, aws-lc) instead of mixing the dynamic and static CRTs.
        env.setdefault(MSVC_FLAGS, STATIC_CRT)
    if any(key in paths for key in profiles.APPLE):
        from . import apple_tools
        apple_tools.bind(paths, env, profiles.target())
        apple_tools.check(env, paths)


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
        from . import collect
        node = executable(env, "node")
        versions["node"] = probe(root, env, node, "--version")
        if not versions["node"]:
            raise ValueError("界面测试需要 Node，请先安装 Node 或导入环境包")
        selected_node = Path(program_path(env, "node")).resolve()
        for base in (selected_node.parent / "node_modules", selected_node.parent.parent / "lib/node_modules"):
            manifest = base / "npm/package.json"
            if manifest.is_file():
                versions["npm"] = load(manifest).get("version")
                break
        versions["playwright"] = collect.playwright_info(root, env)
        minimum = re.fullmatch(r">=\s*(\d+)", versions["playwright"].get("node") or "")
        node_version = re.match(r"v(\d+)", versions["node"])
        if minimum and (not node_version or int(node_version[1]) < int(minimum[1])):
            raise ValueError(f"当前 Playwright 需要 Node {minimum[1]} 或以上版本")
        versions["browser"] = collect.browser_info(root, env)
        loaded = probe(root, env, node, "-e",
                       "const pw=require(process.env.CLOUD_DRIVE_PLAYWRIGHT||'playwright');"
                       "if (pw.chromium) console.log(JSON.stringify(Object.keys(require.cache)))")
        if not loaded:
            raise ValueError("选用的 Node 无法载入 Playwright，请检查组合")
        if env.get("CLOUD_DRIVE_PLAYWRIGHT"):
            check_playwright(env, json.loads(loaded))
    return versions


def check_playwright(env, files):
    """Check actual Node module loads, including the transitive playwright-core."""
    main = Path(env["CLOUD_DRIVE_PLAYWRIGHT"]).resolve()
    core = main.parent / "playwright-core"
    loaded = {Path(name) for name in files}
    for folder in (main, core):
        if (folder / "index.js" not in loaded
                or any(entry.parent.name == folder.name and folder not in entry.parents for entry in loaded)):
            raise ValueError(f"Node 未从所选环境加载 {folder.name}，请检查依赖来源并重新获取环境")


def link_probe(root, env):
    """Check that rustc can find its standard library and the native linker."""
    with tempfile.TemporaryDirectory(dir=env["TMPDIR"], prefix="link-") as scratch:
        output = Path(scratch) / ("probe.exe" if os.name == "nt" else "probe")
        flags = []
        if profiles.target() == "x86_64-pc-windows-msvc":
            from . import windows_sdk
            if env.get(windows_sdk.LINKER):
                flags += ["-C", "linker=" + env[windows_sdk.LINKER]]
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
        raise ValueError(f"离线依赖预检失败，原产物保留。请补齐依赖或切换环境\n{message}")
    if subprocess.run(cmd, cwd=root, env=env).returncode:
        raise ValueError("Cargo 依赖预检失败，原产物保留，请检查 Cargo.lock 和资源来源")


def check_target(paths, versions, info=None):
    """Check compatibility of the actual tools in both doctor and preflight."""
    if ("rust" in paths or set(paths).intersection(profiles.WINDOWS)) and versions["target"] != profiles.target():
        raise ValueError("所选 rustc 的主机目标与资源包平台不一致")
    if info and "browser" in info and info["browser"].get("revision") != versions["browser"].get("revision"):
        raise ValueError("包内 Chromium 修订与所选 Playwright 不匹配")


def _selected_tools(root, args, env, profile, prepare_runtime):
    """Each tool group is optional until a selected task actually needs it."""
    parts = suites.parts(args.modules)
    versions = {}
    args.problems = {}

    def prepare(needed, selected):
        # Commit environment changes only for a usable group. In particular a
        # broken local browser must not stop a file test or change its PATH.
        child = env.copy()
        try:
            paths, info = profiles.resolve(root, profile["sources"], needed)
            rust = "rust" in needed
            extended = bool(selected & {"clippy", "fmt"})
            if "v8" in needed:
                bind_build(root, child, paths, suite=extended)
            else:
                bind(root, child, paths, system_rust=rust and "rust" not in paths, suite=extended)
            observed = required_tools(root, child, extended, not rust, rust=rust,
                                      selected=selected, problems=args.problems)
            check_target(paths, observed, info)
            if "v8" in needed:
                if "v8" in paths:
                    child["CLOUD_DRIVE_V8"] = str(paths["v8"])
                try:
                    prepare_runtime(child, args.offline)
                except (OSError, ValueError) as exc:
                    # Formatting only reads Rust source and does not link V8.
                    args.problems.update(dict.fromkeys(selected - {"fmt"}, str(exc)))
        except (OSError, ValueError) as exc:
            # A missing SDK or a broken dependency deployment can still leave
            # formatting usable. Bind only Rust, from the very same source.
            if "fmt" in selected and "v8" in needed:
                prepare(("rust",), {"fmt"})
                selected = selected - {"fmt"}
            args.problems.update(dict.fromkeys(selected, str(exc)))
        else:
            versions.update(observed)
            env.clear()
            env.update(child)

    for resource, group in (("cargo", profiles.build_parts()), ("browser", profiles.UI)):
        needed = tuple(key for key in group if key in parts)
        if needed:
            prepare(needed, {m.id for m in args.modules if resource in m.resources})
    return versions


def preflight(root, args, env, prepare_runtime, *, suite=False):
    profile = choose_profile(root, args)
    offline_mode(env, args.offline)
    if suite and args.action == "test" and not getattr(args, "full", False):
        return profile, _selected_tools(root, args, env, profile, prepare_runtime)
    ui = getattr(args, "ui", False)
    parts = profiles.build_parts() + (profiles.UI if ui else ())
    sources = profile["sources"]
    print(" · ".join(f"{k}={sources[k][:12]}" for k in parts), flush=True)
    paths, info = profiles.resolve(root, sources, parts)
    bind_build(root, env, paths, suite=suite)
    versions = required_tools(root, env, suite, ui)
    args.observed_versions = versions
    check_target(paths, versions, info)
    if "v8" in paths:
        env["CLOUD_DRIVE_V8"] = str(paths["v8"])
    prepare_runtime(env, args.offline)
    if args.action in ("build", "verify") or getattr(args, "full", False):
        dependencies(root, args, env, versions)
    if getattr(args, "full", False) and "clt" in paths:
        from . import macos_audit
        versions["bindings"] = macos_audit.check_bindings(root, env, paths)
    return profile, versions


@contextmanager
def browser_session(root, profile, env, versions):
    """Run once per suite. Chromium and Playwright can write beside their binaries."""
    if "browser" not in versions:
        yield env
        return

    from . import collect, packages
    print("正在准备本轮浏览器临时目录", flush=True)
    with packages.staging(root, "browser") as cache:
        if profile["name"] == "system":
            # Copy only the selected revision and its helpers, never a user cache.
            info = collect.collect("browser", root, cache, env, profiles.target(), offline=True)
            if info["revision"] != versions["browser"]["revision"]:
                raise ValueError("浏览器版本在预检后发生变化，请重新测试")
        else:
            packages.copy_for_run(root, profile["name"], "browser", cache)
        versions["browser_session"] = cache.name
        yield dict(env, PLAYWRIGHT_BROWSERS_PATH=str(cache))
