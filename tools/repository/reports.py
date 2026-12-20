"""Record observed test conditions. Exporting tools never certifies the resulting ZIP."""
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import platform
import re
import sys

from . import profiles, vcs
from .environment import probe
from .paths import digest, directory, load, save_json, validate


UNKNOWN = "unknown"
RUN = re.compile(r"(?:build|test|verify|check)(?: --(?:debug|all|ui))?"
                 r"(?: --real (?:" + "|".join(map(re.escape, profiles.REAL)) + r"))?")


def _version(text):
    match = re.search(r"\d+(?:\.\d+){1,4}", str(text))
    return match[0] if match else UNKNOWN


def _macos_sdk(root, env):
    if env.get("CLOUD_DRIVE_SDK_VERSION"):
        return _version(env["CLOUD_DRIVE_SDK_VERSION"])
    if env.get("SDKROOT"):
        from . import apple_sdk
        try:
            return _version(apple_sdk.installed_version(Path(env["SDKROOT"])))
        except (OSError, ValueError):
            return UNKNOWN
    return _version(probe(root, env, "xcrun", "--show-sdk-version"))


def host_info(root, env):
    system = platform.system()
    host = {"os": system, "version": _version(platform.release()), "target": profiles.target(),
            "python": platform.python_version()}
    if system == "Windows":
        # An installed SDK is not necessarily the one selected for a build.
        host["version"] = _version(platform.win32_ver()[1])
        if env.get("CLOUD_DRIVE_SDK_VERSION"):
            host["sdk_nuget"] = _version(env["CLOUD_DRIVE_SDK_VERSION"])
        for key, var, component in (("sdk", "WindowsSDKVersion", "Windows Kits"),
                                    ("msvc", "VCToolsVersion", "MSVC")):
            match = re.search(component + r"[\\/](?:10[\\/]include[\\/])?([\d.]+)",
                              env.get("INCLUDE", ""), re.I)
            host[key] = _version(env.get(var) or env.get(var.upper()) or (match[1] if match else ""))
    else:
        child = dict(env, xcrun_nocache="1", TMPDIR=str(root / ".work"))
        if system == "Darwin":
            host["version"] = _version(platform.mac_ver()[0])
            host["sdk"] = _macos_sdk(root, child)
            if env.get("MACOSX_DEPLOYMENT_TARGET"):
                host["deployment_target"] = _version(env["MACOSX_DEPLOYMENT_TARGET"])
        else:
            host["libc"] = _version(platform.libc_ver()[1])
            host["linker"] = _version(probe(root, child, "ld", "--version"))
        for key, default in (("CC", "cc"), ("CXX", "c++")):
            name = env.get(key) or default
            result = probe(root, child, name, "--version") if os.path.basename(name) in (
                "cc", "c++", "clang", "clang++", "gcc", "g++") else ""
            host[key] = _version(result)
    return host


def _tools(versions):
    # Never persist raw output, paths, arbitrary keys or environment variables.
    result = {}
    for key in ("rustc", "cargo", "rustfmt", "cargo-clippy", "cargo-fmt",
                "node", "npm", "playwright", "browser"):
        if key not in versions:
            continue
        item = versions[key]
        result[key] = _version(item.get("version") if isinstance(item, dict) else item)
        if key == "browser" and isinstance(item, dict):
            revision = str(item.get("revision", ""))
            if re.fullmatch(r"[0-9]{1,12}", revision):
                result["browser_revision"] = revision
    commit = re.search(r"(?m)^commit-hash: ([a-f0-9]{40,64})$", str(versions.get("rustc", "")))
    if commit:
        result["rustc_commit"] = commit[1]
    target = versions.get("target")
    if isinstance(target, str) and re.fullmatch("[A-Za-z0-9_-]{1,80}", target):
        result["target"] = target
    return result


def _source(root, env):
    # The checkout may be dirty or restored from a ZIP without .git. Hash build
    # inputs independently of Git, ignoring local assets and generated caches.
    h = hashlib.sha256()

    def add(path):
        if validate(path, False):
            h.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
            h.update(bytes.fromhex(digest(path)))

    for name in ("Cargo.toml", "repo.py", "dev", "README.md", "README.en.md"):
        add(root / name)
    if validate(root / "docs", True):
        for name in ("构建.md", "网盘设计方案.md", "网盘设计方案.html", "design.css"):
            add(root / "docs" / name)
        for picture in sorted((root / "docs").glob("*.svg")):
            add(picture)
    for name in ("src", "web", "tools", "tests"):
        if not validate(root / name, True):
            continue
        for folder, dirs, files in os.walk(root / name):
            base = Path(folder)
            dirs[:] = sorted(d for d in dirs if not d.startswith(".")
                             and d not in ("__pycache__", "node_modules") and validate(base / d, True))
            for filename in sorted(files):
                if not filename.startswith(".") and filename.endswith(
                        (".rs", ".sql", ".js", ".cjs", ".py", ".html", ".css", ".json", ".gz")):
                    add(base / filename)
    lock = root / "Cargo.lock"
    return {"revision": vcs.revision(root, env), "code": h.hexdigest(),
            "lock": digest(lock) if validate(lock, False) else UNKNOWN}


def _context(root, env):
    return {"source": _source(root, env), "host": host_info(root, os.environ if env is None else env)}


def _scope(args):
    flags = ("debug", "ui" if getattr(args, "ui", False) else "all")
    scope = args.action + "".join(" --" + key for key in flags if getattr(args, key, False))
    real = getattr(args, "real", None)
    return f"{scope} --real {real}" if real else scope


def _sources(profile, scope):
    parts = profiles.build_parts() + (profiles.UI if "--ui" in scope else ())
    mode = scope.partition(" --real ")[2]
    if mode:
        parts += profiles.REAL[mode]
    return {part: profile["sources"][part] for part in parts}


def record(root, args, env, profile, versions, status):
    """Keep the latest result per command. A failed retry supersedes the previous pass."""
    try:
        folder = directory(root, ".local", "reports", create=True)
        scope = _scope(args)
        network = getattr(args, "network_mode", "offline" if getattr(args, "offline", False) else "allow")
        if getattr(args, "network_granted", False):
            network = "approved"
        result = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "scope": scope,
                  "status": int(status), "network": network, **_context(root, env),
                  "tools": _tools(versions), "sources": _sources(profile, scope)}
        save_json(folder / "latest.json", result)
        runs = load(folder / "scopes.json", {})
        runs[scope] = result
        save_json(folder / "scopes.json", runs)
    except (OSError, ValueError) as exc:
        print(f"操作结果未变，无法保存验证记录 · {exc}", file=sys.stderr)


def _differences(old, scope, context, profile, versions):
    changes = []
    previous = old["source"]
    for key, label in (("lock", "Cargo.lock"), ("code", "源码"), ("revision", "提交")):
        if context["source"][key] != previous[key]:
            changes.append(label)
    if old["sources"] != _sources(profile, scope):
        changes.append("组件来源")
    for key, value in context["host"].items():
        if old["host"].get(key) != value:
            changes.append(key)
    if versions is not None:
        for key, value in _tools(versions).items():
            if key in old["tools"] and old["tools"][key] != value:
                changes.append(key)
    return changes


def compare(root, profile, versions, env=None):
    """Describe what actually passed, without treating a different action as verified."""
    try:
        old = load(directory(root, ".local", "reports") / "latest.json")
        if not old:
            return "未验证 · 尚无本机执行记录"
        scope = old["scope"]
        context = _context(root, env)
        changes = _differences(old, scope, context, profile, versions)
        if changes:
            return "与上次执行有差异 · " + "、".join(changes) + " · 请重新验证"
        if old["status"]:
            return f"上次 {scope} 失败 · 请查看 env report，修复后重试"
        if scope == "fetch":
            return "依赖已获取 · 构建未验证"
        return f"上次 {scope} 通过 · 仅代表该次执行范围"
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return "未验证 · 无法比对旧记录，可重新执行构建或测试"


def evidence(root, profile, versions=None, env=None):
    """Describe matching runs on the source host, never a test of the new package itself."""
    context = _context(root, env)
    runs = {}
    try:
        previous = load(directory(root, ".local", "reports") / "scopes.json", {})
        for scope, old in previous.items():
            if (not RUN.fullmatch(scope)
                    or old["status"] != 0 or old["scope"] != scope
                    or _differences(old, scope, context, profile, versions)):
                continue
            # Report files can be edited. Copy only recognized, validated fields.
            tools = _tools(old["tools"])
            for key, pattern in (("browser_revision", r"[0-9]{1,12}"), ("rustc_commit", r"[a-f0-9]{40,64}")):
                if re.fullmatch(pattern, old["tools"].get(key, "")):
                    tools[key] = old["tools"][key]
            if old["network"] in ("offline", "ask", "allow", "approved"):
                runs[scope] = {"time": datetime.fromisoformat(old["time"]).isoformat(),
                               "network": old["network"], "tools": tools}
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        runs.clear()
    return {**context, "source_runs": runs, "package_tested": False}
