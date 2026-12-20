"""Collect a complete developer environment in a caller-owned scratch directory."""
from contextlib import contextmanager
from pathlib import Path
import re
import shutil
import tempfile
from types import SimpleNamespace
from urllib.request import urlopen

from . import assets, collect, environment, profiles
from .paths import digest, directory, load, program_path, validate


PLAYWRIGHT = "1.62.1"
CHROMIUM_REVISION = "1234"
SAMPLE_VERSION = "0.25.2"


def _fixtures(root, dest, offline):
    """Only accept the two published scikit-image samples, even from local input."""
    cache = directory(root, ".work", "vision")
    missing = []
    for name, expected in assets.SAMPLE_DIGESTS.items():
        path = cache / name
        if validate(path, False):
            if digest(path) != expected:
                raise ValueError(f"样本 {path} 的 SHA-256 不符，请移走后重新准备")
            if dest:
                shutil.copy(path, dest / name)
        elif offline:
            missing.append(name)
            continue
        elif dest:
            url = f"https://raw.githubusercontent.com/scikit-image/scikit-image/v{SAMPLE_VERSION}/skimage/data/{name}"
            print(f"正在获取测试样本 {name}", flush=True)
            with urlopen(url, timeout=60) as response, (dest / name).open("xb") as out:
                if response.geturl() != url:
                    raise ValueError(f"测试样本 {name} 下载地址异常")
                out.write(response.read(2 * 1024**2))
        if dest and digest(dest / name) != expected:
            raise ValueError(f"测试样本 {name} 的 SHA-256 不符")
    if missing:
        raise ValueError(f".work/vision/ 缺少 {'、'.join(missing)}")
    return {"version": SAMPLE_VERSION}


def _pinned(info):
    if info["version"] != PLAYWRIGHT or info["revision"] != CHROMIUM_REVISION:
        raise ValueError(f"需要 Playwright {PLAYWRIGHT} 和 Chromium 修订 {CHROMIUM_REVISION}")
    return info


def _modules(root, env, offline):
    for parts in ((".work", "node_modules"), ("node_modules",)):
        source = directory(root, *parts)
        if validate(source / "playwright", True):
            try:
                _pinned(collect.playwright_info(root, env, source))
            except ValueError as error:
                if offline:
                    raise ValueError(f"{source} · {error}") from error
                print(f"{source} 不能用于本次准备，将在独立目录安装 Playwright {PLAYWRIGHT}")
            else:
                return source
    if offline:
        raise ValueError(f"仓库内未安装 Playwright {PLAYWRIGHT}，可以联网准备并自动安装")
    return None


def _install_playwright(root, env, node, dest):
    """Run the staged npm directly, without global modules, shell or install hooks."""
    cli = collect._file(node, "lib/node_modules/npm/bin/npm-cli.js")
    cache = directory(root, ".work", "cache", "npm", create=True)
    print(f"正在获取 Playwright {PLAYWRIGHT} 及其依赖", flush=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix="npm-") as scratch:
        base = Path(scratch)
        install = {k: v for k, v in env.items() if not k.lower().startswith("npm_")
                   and k not in ("NODE_OPTIONS", "NODE_PATH", "NODE_COMPILE_CACHE")}
        install.update(npm_config_cache=str(cache), npm_config_update_notifier="false",
                       npm_config_userconfig=str(base / "user.npmrc"),
                       npm_config_globalconfig=str(base / "global.npmrc"),
                       TMPDIR=scratch, TMP=scratch, TEMP=scratch)
        collect._run(base, install, [
            "node", str(cli), "install", "--prefix", scratch, "--no-save", "--package-lock=false",
            "--ignore-scripts", "--no-audit", "--no-fund", "--no-bin-links", "--omit=optional",
            "--registry=https://registry.npmjs.org/", f"playwright@{PLAYWRIGHT}",
        ])
        return _pinned(collect.collect("playwright", root, dest, env, profiles.target(), True,
                                       source=base / "node_modules"))


def _preflight(root, env, target, offline, prepare_runtime):
    """Report independent missing inputs together, before any SDK or tool copies."""
    errors = []
    sources = {}

    @contextmanager
    def check(label):
        try:
            yield
        except (OSError, ValueError) as exc:
            errors.append(f"  · {label} · {exc}")

    with check("Rust"):
        tools = environment.required_tools(root, env, True, False)
        if tools["target"] != target or not re.search(r"^release: \d+\.\d+\.\d+$", tools["rustc"], re.M):
            raise ValueError(f"需要主机目标为 {target} 的稳定版 Rust")
        if offline:
            collect._run(root, env, ["cargo", "fetch", "--locked", "--offline"])
    with check("Node.js"):
        details = collect._run(root, env, [
            "node", "-p", "[process.versions.node,process.platform,process.arch].join(' ')"])
        version, platform, cpu = details.split()
        arch = {"x64": "x86_64", "arm64": "aarch64"}.get(cpu)
        os_tag = {"darwin": "apple-darwin", "win32": "pc-windows-msvc", "linux": "unknown-linux-gnu"}.get(platform)
        if f"{arch}-{os_tag}" != target or int(version.split(".")[0]) < 20:
            raise ValueError(f"Playwright {PLAYWRIGHT} 需要 {target} 上的 Node.js 20 或更高版本，当前为 {details}")
    with check("Playwright"):
        sources["playwright"] = _modules(root, env, offline)
    with check("Chromium"):
        if validate(directory(root, ".work", "ms-playwright"), True):
            env["PLAYWRIGHT_BROWSERS_PATH"] = str(root / ".work/ms-playwright")
        if offline:
            collect.browser_shell(collect.browser_cache(root, env), CHROMIUM_REVISION)
    with check("测试样本"):
        _fixtures(root, None, offline)
    with check("V8"):
        try:
            prepare_runtime(env, True, target=target)
        except environment.MissingRuntime:
            if offline:
                raise
    for part in profiles.MEDIA:
        with check(part):
            sources[part] = assets.local_source(root, env, part)
            if not sources[part]:
                if offline:
                    raise ValueError(f"缺少通过校验的 {part}，请检查 .work/media/{assets.folder(part)}/")
                if part == "speech" and not shutil.which("cmake", path=env.get("PATH", "")):
                    raise ValueError("构建语音工具需要 CMake 和 C++ 编译器，请先安装 CMake")

    if profiles.native_parts() == profiles.WINDOWS:
        from . import windows_msvc, windows_sdk
        with check("Windows SDK"):
            sources["windows-sdk"] = windows_sdk.installed_sdk(env=env)
        with check("MSVC"):
            windows_msvc._plan(windows_sdk.msvc_root(env), not env.get("VCTOOLSINSTALLDIR"))
    elif profiles.native_parts() == profiles.APPLE:
        from . import apple_sdk, apple_tools
        with check("Command Line Tools"):
            apple_tools._required(apple_tools.DEFAULT / "usr/bin/clang", True)
        with check("macOS SDK"):
            apple_sdk.installed_version(None)
    else:
        with check("本机编译器"):
            program_path(env, "cc")
            program_path(env, "c++")
    if errors:
        hint = "可联网重新准备以获取缺少的依赖。" if offline else ""
        raise ValueError("准备前检查未通过，请补齐本机工具后重试。" + hint + "\n" + "\n".join(errors))
    return sources


def collect_all(root, env, stage, offline, prepare_runtime):
    """The caller publishes the result only after the entire operation succeeds."""
    env = env.copy()
    for key in ("CLOUD_DRIVE_PLAYWRIGHT", "CLOUD_DRIVE_V8", "NODE_PATH", "NODE_OPTIONS",
                "NODE_COMPILE_CACHE", "PLAYWRIGHT_BROWSERS_PATH", "RUSTY_V8_ARCHIVE"):
        env.pop(key, None)
    environment.offline_mode(env, offline)
    environment.bind(root, env, {}, system_rust=True)
    target = profiles.target()
    print(f"检查本机工具和已有材料 · {target}", flush=True)
    sources = _preflight(root, env, target, offline, prepare_runtime)
    parts, components = {}, {}
    args = SimpleNamespace(offline=offline)
    # Browser dependencies are resolved first. Native SDKs are the most expensive
    # copies, and must not start until all other acquisitions have succeeded.
    order = (*profiles.UI, *(name for name in profiles.available_components() if name not in profiles.UI))
    for part in order:
        print(f"正在准备 {part}", flush=True)
        dest = directory(stage, part, create=True)
        if part == "playwright" and not sources[part]:
            record = _install_playwright(root, env, parts["node"], dest)
        elif part == "v8":
            if "RUSTY_V8_ARCHIVE" not in env:
                prepare_runtime(env, offline, target=target)
            shutil.copy(env["RUSTY_V8_ARCHIVE"], dest / env["CLOUD_DRIVE_V8_FILENAME"])
            record = {"version": load(root / "tools/v8.json")["version"]}
        elif part == "fixtures":
            record = _fixtures(root, dest, offline)
        elif part in profiles.MEDIA:
            record = assets.collect(root, env, args, part, dest, sources[part])
        elif part == "clt":
            from . import apple_tools
            record = apple_tools.collect(dest, None, env)
        elif part == "macos-sdk":
            from . import apple_sdk
            record = apple_sdk.collect(dest)
        elif part == "windows-sdk":
            from . import windows_sdk
            kit, version = sources[part]
            record = windows_sdk.collect(dest, kit, True, origin="installed", version=version, env=env)
        else:
            local = offline or part == "rust" or (part == "node" and bool(sources["playwright"]))
            record = collect.collect(part, root, dest, env, target, local, source=sources.get(part))
        if part in ("rust", "node", "playwright"):
            environment.bind(root, env, {part: dest}, suite=True)
        if part == "playwright":
            _pinned(record)
        if part == "browser" and record.get("revision") != components["playwright"]["revision"]:
            raise ValueError("无头 Chromium 与 Playwright 的修订不匹配，请重新准备")
        parts[part], components[part] = dest, record
    return parts, components
