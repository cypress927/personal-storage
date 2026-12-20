"""Materialize only the selected build and browser dependencies, never a user home.

The caller supplies a fresh staging directory. Local inputs are read-only.
Official installers are kept with their checksum but no installer is executed.
"""

import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen
import zipfile

from . import packages
from .paths import digest, directory, load, lock_info, program_path, validate


EXE = ".exe" if os.name == "nt" else ""
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
MAX_ARCHIVE = 2 * 1024**3


class MissingResource(ValueError):
    """An offline collection can be retried online in the same staging directory."""


def _run(root, env, args):
    # Windows does not use the child's PATH to locate the executable.
    args = [program_path(env, args[0]), *args[1:]]
    proc = subprocess.run(args, cwd=root, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode:
        raise ValueError(f"{Path(args[0]).name} 执行失败，{proc.stderr.strip()[-1500:]}")
    return proc.stdout.strip()


def _parts(name, *, selected=True):
    if not isinstance(name, str):
        raise ValueError(f"资源路径无效 {name}")
    parts = name.split("/")
    for part in parts:
        packages.validate_segment(part)
    if selected:
        packages.check_resource_dirs(parts[:-1], name)
    return parts


def _file(base, name):
    *parents, leaf = _parts(name)
    path = directory(base, *parents) / leaf
    if not validate(path, False):
        raise ValueError(f"缺少资源文件 {path}")
    return path


def _copy(src, dest):
    if not validate(src, False):
        raise ValueError(f"缺少资源文件 {src}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(src, dest)


def _tree(src, dest, *, skip=(), skip_file=None):
    if not validate(src, True):
        raise ValueError(f"缺少资源目录 {src}")
    for child in src.iterdir():
        if child.name in skip or child.name.startswith((".env", ".git", ".npmrc")) or child.name in (
                ".bin", ".links", ".DS_Store", ".ssh", ".netrc", ".aws", ".yarnrc"):
            continue
        if child.is_dir():
            packages.check_resource_dirs((dest.name, child.name), child)
            _tree(child, dest / child.name, skip=skip, skip_file=skip_file)
        elif skip_file is None or not skip_file(child):
            _copy(child, dest / child.name)


def _vendor(root, dest, env, offline, source):
    lock = _file(root, "Cargo.lock")
    if source is None:
        args = ["cargo", "vendor", "--locked", "--versioned-dirs"]
        if offline:
            args.append("--offline")
        # Keep any partially vendored crates away from the retry destination.
        with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
            output = Path(scratch) / "vendor"
            try:
                _run(root, env, [*args, str(output)])
            except ValueError as exc:
                if not offline or "offline" not in str(exc):
                    raise
                raise MissingResource(f"Cargo 导出需要锁文件涉及的所有平台依赖。请先允许联网获取依赖，"
                                      f"或提供完整的版本化 vendor 目录。\n{exc}") from exc
            # Check the tree while still owned by the disposable vendor job.
            for _ in packages._tree(output):
                pass
            for crate in output.iterdir():
                crate.rename(dest / crate.name)
    # Include exactly the crates and files from the lock and Cargo checksum manifests.
    # A user-supplied vendor tree may be shared with unrelated projects.
    count = 0
    for block in lock.read_text(encoding="utf-8").split("[[package]]")[1:]:
        fields = dict(re.findall(r'^(name|version|source|checksum) = "([^"]+)"$', block, re.M))
        if "source" not in fields:
            continue
        if (fields["source"] != "registry+https://github.com/rust-lang/crates.io-index"
                or not re.fullmatch(r"[a-f0-9]{64}", fields.get("checksum", ""))):
            raise ValueError("当前仅支持带校验值的 crates.io 锁定依赖")
        name = fields.get("name", "") + "-" + fields.get("version", "")
        if len(_parts(name)) != 1:
            raise ValueError("Cargo.lock 中的包名无效")
        crate = directory(source or dest, name)
        manifest = _file(crate, ".cargo-checksum.json")
        # V8 alone has a manifest larger than the limit for ordinary settings.
        if manifest.stat().st_size > 64 * 1024**2:
            raise ValueError(f"依赖 {name} 的清单过大")
        checksums = json.loads(manifest.read_text(encoding="utf-8"))
        if (not isinstance(checksums, dict) or checksums.get("package") != fields["checksum"] or
                not isinstance(checksums.get("files"), dict) or "Cargo.toml" not in checksums["files"]):
            raise ValueError(f"依赖 {name} 的清单与 Cargo.lock 不符")
        if source:
            for filename, checksum in checksums["files"].items():
                path = _file(crate, filename)
                if digest(path) != checksum:
                    raise ValueError(f"依赖文件校验失败 {path}")
                _copy(path, dest / name / filename)
            _copy(manifest, dest / name / manifest.name)
        count += 1
    if not count:
        raise ValueError("Cargo.lock 未列出可打包的依赖")
    fingerprint = lock_info(lock)
    return {"version": fingerprint["lock"][:12], **fingerprint, "crates": count}


def _sha(text, filename):
    for line in text.splitlines():
        fields = line.split()
        if (len(fields) in (1, 2) and re.fullmatch(r"[0-9a-fA-F]{64}", fields[0])
                and (len(fields) == 1 or fields[1].lstrip("*") == filename)):
            return fields[0].lower()
    raise ValueError(f"找不到 {filename} 的 SHA-256 校验值")


def _archive(dest, source, url=None, expected=None):
    filename = source.name if source else url.rsplit("/", 1)[1]
    target = dest / "offline" / filename
    target.parent.mkdir(exist_ok=True)
    if source:
        if not expected:
            sidecar = _file(source.parent, filename + ".sha256")
            expected = _sha(sidecar.read_text(encoding="utf-8"), filename)
        if source.stat().st_size > MAX_ARCHIVE:
            raise ValueError("离线安装包过大")
        _copy(source, target)
    else:
        if not expected:
            checksums = url.rsplit("/", 1)[0] + "/SHASUMS256.txt" if filename.startswith("node-") else url + ".sha256"
            with urlopen(checksums, timeout=60) as response:
                if not response.geturl().startswith("https://"):
                    raise ValueError("获取校验清单需要 HTTPS")
                expected = _sha(response.read(1024**2).decode("utf-8"), filename)
        print(f"正在获取官方离线安装包 {filename}", flush=True)
        with urlopen(url, timeout=120) as response, target.open("xb") as out:
            if not response.geturl().startswith("https://"):
                raise ValueError("下载需要 HTTPS")
            for block in iter(lambda: response.read(1024**2), b""):
                if out.tell() + len(block) > MAX_ARCHIVE:
                    raise ValueError("离线安装包过大")
                out.write(block)
    if digest(target) != expected:
        raise ValueError(f"安装包 SHA-256 不匹配 {filename}")
    (target.parent / (filename + ".sha256")).write_text(expected + "\n", encoding="ascii")
    return target


def _unpack(archive, dest, select):
    """Copy only known compiler/runtime files. Never pass archive paths to extractall."""
    prefix = re.sub(r"\.(?:tar\.(?:xz|gz)|zip)$", "", archive.name)
    total = 0

    def save(name, mode, size, read):
        nonlocal total
        top, *parts = _parts(name, selected=False)
        if top != prefix:
            raise ValueError(f"安装包顶级目录不匹配 {top}")
        relative = select("/".join(parts))
        if not relative:
            return
        total += size
        if total > 4 * MAX_ARCHIVE:
            raise ValueError("解压后的资源过大")
        out = dest.joinpath(*_parts(relative))
        out.parent.mkdir(parents=True, exist_ok=True)
        with read() as stream, out.open("xb") as file:
            shutil.copyfileobj(stream, file)
        if mode & 0o111:
            out.chmod(0o755)

    try:
        if archive.suffix == ".zip":
            with zipfile.ZipFile(archive) as bundle:
                for item in bundle.infolist():
                    mode = item.external_attr >> 16
                    if not item.is_dir() and not stat.S_ISLNK(mode):
                        save(item.filename, mode, item.file_size, lambda: bundle.open(item))
        else:
            with tarfile.open(archive, "r:*") as bundle:
                for item in bundle:
                    if item.isfile():
                        save(item.name, item.mode, item.size, lambda: bundle.extractfile(item))
    except (tarfile.TarError, zipfile.BadZipFile, EOFError) as exc:
        raise ValueError(f"安装包无法读取 {archive.name}") from exc


def _rust_url(sysroot, target, version):
    filename = f"rust-{version}-{target}.tar.xz"
    manifest = directory(sysroot, "lib", "rustlib") / "multirust-channel-manifest.toml"
    if validate(manifest, False):
        section = f"[pkg.rust.target.{target}]"
        body = manifest.read_text(encoding="utf-8").partition(section)[2].split("\n[", 1)[0]
        fields = dict(re.findall(r'^(xz_url|xz_hash) = "([^"]+)"$', body, re.M))
        if fields:
            if (not re.fullmatch(r"https://static\.rust-lang\.org/dist/(?:\d{4}-\d\d-\d\d/)?"
                                 + re.escape(filename), fields.get("xz_url", ""))
                    or not re.fullmatch("[0-9a-f]{64}", fields.get("xz_hash", ""))):
                raise ValueError("rustup 记录的发行包与当前 Rust 版本、目标或校验值不符")
            return fields["xz_url"], fields["xz_hash"]
    return "https://static.rust-lang.org/dist/" + filename, None


def _rust(root, dest, env, target, offline, source):
    components = ("rustc", "cargo", f"rust-std-{target}", "rustfmt-preview", "clippy-preview")
    if source and source.is_file():
        match = re.fullmatch(rf"rust-({VERSION})-{re.escape(target)}\.tar\.(?:xz|gz)", source.name)
        if not match:
            raise ValueError(f"请选择当前平台的 rust-版本-{target}.tar.xz")
        version = match[1]
        archive = _archive(dest, source)
    else:
        sysroot = source or Path(_run(root, env, ["rustc", "--print=sysroot"]))
        rustc = str(_file(sysroot, "bin/rustc" + EXE))
        info = _run(root, env, [rustc, "-vV"])
        match = re.search(rf"^release: ({VERSION})$", info, re.M)
        if f"host: {target}" not in info.splitlines() or not match:
            raise ValueError(f"需要稳定版 Rust 且主机目标为 {target}")
        version = match[1]
        archive = None
        if not offline and not source:
            url, checksum = _rust_url(sysroot, target, version)
            archive = _archive(dest, None, url, checksum)
    if archive:
        def select(name):
            component, _, relative = name.partition("/")
            if component in components and relative.startswith(("bin/", "lib/", "libexec/", "etc/", "share/")):
                return relative
        _unpack(archive, dest, select)
    else:
        # Use the install receipts, never an entire prefix such as /usr/local.
        receipts = directory(sysroot, "lib", "rustlib")
        selected = []
        for component in components:
            choices = (f"manifest-{component}-{target}", f"manifest-{component}")
            receipt = next((receipts / n for n in choices if validate(receipts / n, False)), None)
            if not receipt:
                issue = ValueError if source else MissingResource
                raise issue(f"当前 Rust 缺少 {component} 安装清单。请补齐本机稳定版 Rust 工具链后重试")
            selected.append(receipt)
        for receipt in selected:
            for entry in receipt.read_text(encoding="utf-8").splitlines():
                kind, _, filename = entry.partition(":")
                if kind != "file" or not filename.startswith(("bin/", "lib/", "libexec/", "etc/", "share/")):
                    raise ValueError(f"不支持的 Rust 安装清单条目 {entry}")
                _copy(_file(sysroot, filename), dest / filename)
            _copy(receipt, dest / "lib/rustlib" / receipt.name)
    for tool in ("rustc", "cargo", "rustdoc", "rustfmt", "cargo-fmt", "cargo-clippy", "clippy-driver"):
        _file(dest, "bin/" + tool + EXE)
    if not any((dest / "lib/rustlib" / target / "lib").glob("libstd*.rlib")):
        raise ValueError(f"缺少 Rust 目标 {target} 的标准库")
    return {"version": version, "archive": archive.name if archive else None}


def _node_archive(version, target):
    machine = {"x86_64": "x64", "aarch64": "arm64", "i686": "x86"}.get(target.split("-")[0])
    system = next((name for tag, name in (("windows", "win"), ("darwin", "darwin"), ("linux", "linux"))
                   if tag in target), None)
    if not machine or not system:
        raise ValueError("此平台暂不支持下载 Node，请指定本地安装目录")
    ext = "zip" if system == "win" else "tar.xz"
    return f"node-v{version}-{system}-{machine}.{ext}"


def _node(root, dest, env, target, offline, source):
    npm = dest / "lib/node_modules/npm"
    exe = "node" + EXE
    archive = None
    if source and source.is_file():
        match = re.fullmatch(rf"node-v({VERSION})-.*", source.name)
        if not match or source.name.replace(".tar.gz", ".tar.xz") != _node_archive(match[1], target):
            raise ValueError("Node 安装包名称、格式或平台不匹配")
        version = match[1]
        archive = _archive(dest, source)
    else:
        if source:
            node = _file(source, "bin/" + exe if (source / "bin" / exe).exists() else exe)
        else:
            node = Path(program_path(env, "node")).resolve()
        version = _run(root, env, [str(node), "--version"]).lstrip("v")
        if not re.fullmatch(VERSION, version):
            raise ValueError("无法确定本机 Node 版本")
        prefix = node.parent.parent if node.parent.name == "bin" else node.parent
        package = next((directory(prefix, *p.split("/")) for p in
                        ("lib/node_modules/npm", "node_modules/npm", "share/nodejs/npm")
                        if (prefix / p / "package.json").exists()), None)
        if not source and not offline and not package:
            filename = _node_archive(version, target)
            archive = _archive(dest, None, f"https://nodejs.org/dist/v{version}/{filename}")
        else:
            _copy(node, dest / "bin" / exe)
            if package:
                _tree(package, npm)
            else:
                print("此 Node 安装不含 npm。现有界面测试使用已展开的模块，无需 npm。")
    if archive:
        def select(name):
            if name in ("bin/node", "node.exe"):
                return "bin/" + exe
            if name.startswith("node_modules/npm/"):
                return "lib/" + name
            if name.startswith("lib/node_modules/npm/") or name == "LICENSE":
                return name
        _unpack(archive, dest, select)
    _file(dest, "bin/" + exe)
    meta = {"version": version, "npm": None}
    if npm.exists() or archive:
        meta["npm"] = load(_file(npm, "package.json")).get("version")
        if not isinstance(meta["npm"], str) or not re.fullmatch(VERSION, meta["npm"]):
            raise ValueError("npm 的版本信息无效")
        for command in ("npm", "npx"):
            script = f"../lib/node_modules/npm/bin/{command}-cli.js"
            _file(npm, f"bin/{command}-cli.js")
            if os.name == "nt":
                (dest / "bin" / (command + ".cmd")).write_text(
                    f'@"%~dp0node.exe" "%~dp0{script}" %*\n', encoding="ascii")
            else:
                launcher = dest / "bin" / command
                launcher.write_text(f'#!/bin/sh\np=$(dirname "$0")\nexec "$p/node" "$p/{script}" "$@"\n',
                                    encoding="ascii")
                launcher.chmod(0o755)
    return meta


def _playwright(root, env, source=None):
    if source:
        base = source
    elif env.get("CLOUD_DRIVE_PLAYWRIGHT"):
        base = Path(env["CLOUD_DRIVE_PLAYWRIGHT"]).parent
    else:
        try:
            manifest = _run(root, env, ["node", "-p", "require.resolve('playwright/package.json')"])
        except (ValueError, FileNotFoundError) as exc:
            raise ValueError("找不到 Playwright，请运行 env prepare 或导入完整环境") from exc
        base = Path(manifest).parent.parent
    playwright = directory(base, "playwright")
    nested = playwright / "node_modules/playwright-core"
    core = directory(playwright, "node_modules", "playwright-core") if nested.is_dir() else directory(base, "playwright-core")
    package = load(_file(playwright, "package.json"))
    core_package = load(_file(core, "package.json"))
    version = package.get("version")
    dependencies = package.get("dependencies")
    if (not isinstance(version, str) or not re.fullmatch(VERSION + r"(?:-[\w.-]+)?", version)
            or version != core_package.get("version") or not isinstance(dependencies, dict)
            or dependencies.get("playwright-core") != version):
        raise ValueError("playwright 和 playwright-core 的版本不符，请提供同一次安装的模块")
    items = load(_file(core, "browsers.json")).get("browsers", [])
    if not isinstance(items, list):
        raise ValueError("Playwright 浏览器清单无效")
    browsers = {b["name"]: b for b in items if isinstance(b, dict) and isinstance(b.get("name"), str)}
    shell = browsers.get("chromium-headless-shell", {})
    revision = shell.get("revision")
    if not isinstance(revision, str) or not re.fullmatch("[0-9]+", revision):
        raise ValueError("Playwright 清单中缺少 chromium-headless-shell 修订号")
    engines = package.get("engines")
    info = {"version": version, "revision": revision, "node": engines.get("node") if isinstance(engines, dict) else None}
    return playwright, core, browsers, info


def playwright_info(root, env, source=None):
    return _playwright(root, env, source)[3]


def _modules(root, dest, env, source):
    playwright, core, _, info = _playwright(root, env, source)
    base = playwright.parent
    # Walk actual installed packages, including present optional dependencies.
    # Ignore siblings and extraneous nested modules such as project-local tooling.
    todo = [(playwright, dest / "playwright"), (core, dest / "playwright-core")]
    visited = set()
    while todo:
        folder, out = todo.pop()
        if folder in visited:
            continue
        visited.add(folder)
        pkg = load(_file(folder, "package.json"))
        _tree(folder, out, skip=("node_modules", ".local-browsers"))
        required = pkg.get("dependencies", {})
        optional = pkg.get("optionalDependencies", {})
        if not isinstance(required, dict) or not isinstance(optional, dict):
            raise ValueError(f"模块依赖声明无效 {folder.name}")
        for name in sorted(set(required) | set(optional)):
            if name == "playwright-core" and folder == playwright:
                continue
            if not re.fullmatch(r"(?:@[\w.-]+/)?[\w.-]+", name):
                raise ValueError(f"无效的 npm 依赖名称 {name}")
            parts = _parts(name)
            nested = directory(folder, "node_modules", *parts)
            if nested.is_dir():
                todo.append((nested, out / "node_modules" / name))
            elif directory(base, *parts).is_dir():
                todo.append((base / name, dest / name))
            elif name in required:
                raise ValueError(f"缺少 Playwright 依赖 {name}，请提供完整的 node_modules 目录")
    return info


def browser_cache(root, env, core=None):
    if env.get("PLAYWRIGHT_BROWSERS_PATH") == "0" and core:
        return core / ".local-browsers"
    if env.get("PLAYWRIGHT_BROWSERS_PATH"):
        return root / env["PLAYWRIGHT_BROWSERS_PATH"]
    if os.name == "nt":
        return Path(env["LOCALAPPDATA"]) / "ms-playwright"
    if sys.platform == "darwin":
        return Path(env["HOME"]) / "Library/Caches/ms-playwright"
    return Path(env.get("XDG_CACHE_HOME") or Path(env["HOME"]) / ".cache") / "ms-playwright"


def browser_shell(cache, revision):
    shell = directory(cache, "chromium_headless_shell-" + revision)
    binaries = ("headless_shell", "headless_shell.exe", "chrome-headless-shell", "chrome-headless-shell.exe")
    if not validate(cache, True) or not any(item.name in binaries and item.is_file() for item in shell.rglob("*")):
        raise FileNotFoundError(f"缺少与 Playwright 匹配的无头 Chromium {shell}")
    return shell


def _browser(root, env, source=None):
    _, core, browsers, info = _playwright(root, env)
    cache = source or browser_cache(root, env, core)
    folders = [browser_shell(cache, info["revision"])]
    for name in ("ffmpeg", "winldd"):
        revision = browsers.get(name, {}).get("revision", "")
        if isinstance(revision, str) and re.fullmatch("[0-9]+", revision) and validate(cache / f"{name}-{revision}", True):
            folders.append(cache / f"{name}-{revision}")
    return folders, {"version": browsers["chromium-headless-shell"].get("browserVersion"),
                     "revision": info["revision"]}


def browser_info(root, env, source=None):
    try:
        return _browser(root, env, source)[1]
    except FileNotFoundError as exc:
        raise ValueError(str(exc)) from exc


def _chromium(root, dest, env, offline, source):
    try:
        folders, info = _browser(root, env, source)
    except FileNotFoundError as exc:
        if source:
            raise ValueError(str(exc)) from exc
        if offline:
            raise MissingResource(str(exc)) from exc
        playwright = _playwright(root, env)[0]
        # The enclosing export owns both the download and its filtered copy.
        # Its next retry also cleans up when Chromium is now in the cache.
        with tempfile.TemporaryDirectory(dir=dest.parent) as staging:
            install = {key: value for key, value in env.items() if not key.startswith("PLAYWRIGHT_")}
            install.update(PLAYWRIGHT_BROWSERS_PATH=staging, TMPDIR=staging, TMP=staging, TEMP=staging)
            print("正在获取与所选 Playwright 匹配的无头 Chromium", flush=True)
            _run(root, install, ["node", str(_file(playwright, "cli.js")), "install", "--only-shell", "chromium"])
            return _chromium(root, dest, env, True, Path(staging))

    def windows_shell_log(path):
        # Chromium can leave this file beside its executable in a previously used cache.
        return (path.name.casefold() == "debug.log" and path.parent.parent == folders[0]
                and path.parent.name.casefold() in ("chrome-headless-shell-win64", "chrome-win"))

    for folder in folders:
        _tree(folder, dest / folder.name, skip=("DEPENDENCIES_VALIDATED",), skip_file=windows_shell_log)
    return info


def collect(component, root, dest, env, target, offline, source=None):
    if not validate(dest, True) or any(dest.iterdir()):
        raise ValueError("请用空目录暂存组件")
    if source:
        source = Path(source).absolute()
        if not validate(source, source.is_dir()):
            raise ValueError(f"本地资源不存在 {source}")
    if component == "rust":
        return _rust(root, dest, env, target, offline, source)
    if component == "windows-sdk":
        from . import windows_sdk
        return windows_sdk.collect(dest, source, offline)
    if component == "msvc":
        from . import windows_msvc
        return windows_msvc.collect(dest, source, env)
    if component == "cargo":
        return _vendor(root, dest, env, offline, source)
    if component == "node":
        return _node(root, dest, env, target, offline, source)
    if component == "playwright":
        return _modules(root, dest, env, source)
    if component == "browser":
        return _chromium(root, dest, env, offline, source)
    raise ValueError(f"不支持的开发组件 {component}")
