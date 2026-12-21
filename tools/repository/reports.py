"""Record observed test conditions. Exporting tools never certifies the resulting ZIP."""
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import platform
import re
import sys
import uuid

from . import profiles, suites, vcs
from .environment import probe
from .paths import digest, directory, load, save_json, text_digest, validate


UNKNOWN = "unknown"
UNSTABLE_INPUTS = "无法确认执行前后的源码、锁文件和提交一致，请重新验证"
RUN = re.compile(r"(?:build|test|verify|check)(?: --(?:debug|all|ui|full|filter|only))?"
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


def _windows_sdk(host, origin, nuget):
    # Re-exporting a component must replace any developer shell's identity.
    host.pop("sdk_source", None)
    host.pop("sdk_nuget", None)
    if origin is None and nuget:
        origin = "official"
    if origin in ("installed", "official", "system"):
        host["sdk_source"] = origin
    if origin == "official" and nuget:
        host["sdk_nuget"] = _version(nuget)


def host_info(root, env):
    system = platform.system()
    host = {"os": system, "version": _version(platform.release()), "target": profiles.target(),
            "python": platform.python_version()}
    if system == "Windows":
        # An installed SDK is not necessarily the one selected for a build.
        host["version"] = _version(platform.win32_ver()[1])
        origin = env.get("CLOUD_DRIVE_SDK_SOURCE") if env.get("CLOUD_DRIVE_SDK_BIN") else None
        _windows_sdk(host, origin, env.get("CLOUD_DRIVE_SDK_VERSION"))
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
            # Only known source text is normalized. Archives remain byte exact.
            fingerprint = digest if path.suffix == ".gz" else text_digest
            h.update(bytes.fromhex(fingerprint(path)))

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
                        (".rs", ".sql", ".js", ".cjs", ".py", ".html", ".css", ".json", ".gz",
                         "-LICENSE", "LICENSE.md")):
                    add(base / filename)
    lock = root / "Cargo.lock"
    return {"revision": vcs.revision(root, env), "code": h.hexdigest(),
            "lock": text_digest(lock) if validate(lock, False) else UNKNOWN}


def _context(root, env):
    return {"source": _source(root, env), "host": host_info(root, os.environ if env is None else env)}


def _observe_source(root, env):
    try:
        return _source(root, env)
    except (OSError, ValueError) as exc:
        print(f"无法记录源码指纹 · {exc}", file=sys.stderr)
        return {}


def _record_source(result, args, root, env):
    after = _observe_source(root, env)
    result["source"] = getattr(args, "initial_source", after)
    if not after or after != result["source"]:
        # Neither checkout was verified as a whole, even if later restored.
        result["source_after"] = after
        print(UNSTABLE_INPUTS, file=sys.stderr)


def _scope(args):
    if getattr(args, "full", False):
        return profiles.FULL
    if getattr(args, "only", None):
        return "test --only"
    if getattr(args, "filter", None):
        return "test --filter"
    flags = ("debug", "ui" if getattr(args, "ui", False) else "all")
    scope = args.action + "".join(" --" + key for key in flags if getattr(args, key, False))
    real = getattr(args, "real", None)
    return f"{scope} --real {real}" if real else scope


def _sources(profile, scope, modules=()):
    if scope == "test --only":
        return {part: profile["sources"][part] for part in suites.parts(modules)}
    if scope == profiles.FULL:
        return {part: profile["sources"][part] for part in profiles.available_components()}
    parts = profiles.build_parts() + (profiles.UI if "--ui" in scope else ())
    mode = scope.partition(" --real ")[2]
    if mode:
        parts += profiles.REAL[mode]
    return {part: profile["sources"][part] for part in parts}


def _execution_scope(scope):
    return isinstance(scope, str) and (scope == "fetch" or RUN.fullmatch(scope))


def scopes(root, *, strict=False):
    """Recover the last execution from either the scope index or the latest recording."""
    folder = directory(root, ".local", "reports")

    def read(name):
        try:
            return load(folder / name, {})
        except (OSError, ValueError) as exc:
            if strict:  # Never export a pass from a potentially outdated copy.
                raise
            print(f"无法读取 {name}，只显示可恢复的执行记录 · {exc}", file=sys.stderr)
            return {}

    runs = {scope: item for scope, item in read("scopes.json").items()
            if _execution_scope(scope) and isinstance(item, dict)
            and item.get("scope") == scope and "phase" not in item and isinstance(item.get("time", ""), str)}
    for name in ("latest.json", "attempt.json"):
        last = read(name)
        scope = last.get("scope")
        if not _execution_scope(scope) or "phase" in last or not isinstance(last.get("time", ""), str):
            continue
        previous = runs.get(scope, {})
        # Finalizing a Tracker run keeps the execution timestamp. A stale
        # pending copy must never undo a final result from another file.
        audit = previous.get("audit")
        if (isinstance(audit, dict) and audit.get("id")
                and last.get("audit") == {"id": audit["id"], "status": "pending"}):
            continue
        if last.get("time", "") >= previous.get("time", ""):
            runs[scope] = last
    return runs


def retry_ids(root, environment):
    """Use only known IDs. Commands, paths and prerequisites come from this checkout."""
    last = max((r for r in scopes(root, strict=True).values() if "modules" in r),
               key=lambda r: r["time"], default=None)
    if not last:
        raise ValueError("没有可重试的模块测试记录")
    if last.get("environment") != environment:
        raise ValueError("最近测试使用了其他环境，请切回原环境或重新选择模块")
    rows = last["modules"]
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("模块测试记录损坏，请重新选择模块")
    ids = [row.get("id") for row in rows if row.get("status") in ("failed", "blocked")]
    if not ids:
        raise ValueError("最近一次模块测试没有失败或被阻塞的项目")
    suites.select(ids)
    return ids


def latest(root, scope=None):
    """A preflight or tracker attempt must not masquerade as the previous build."""
    folder = directory(root, ".local", "reports")
    if scope is None:
        result = load(folder / "attempt.json") or load(folder / "latest.json")
    else:
        runs = scopes(root)
        if scope not in runs:
            available = "、".join(sorted(runs)) or "暂无"
            raise ValueError(f"没有该范围的执行记录，已有范围为 {available}")
        result = runs[scope]
    if result:
        result.setdefault("audit", {"status": UNKNOWN})
    return result


def summary(record):
    status = record.get("status")
    action = "预检" if record.get("phase") == "preflight" else "命令"
    execution = action + ("结果未确认" if status is None else f"失败（退出码 {status}）" if status else "通过")
    if status == 130 and "modules" in record:
        execution = "测试已停止"
    labels = {"passed": "通过", "incomplete": "证据不足", "failed": "失败",
              "pending": "尚未完成", "not_run": "未执行"}
    audit = labels.get(record.get("audit", {}).get("status"), "状态未知")
    warning = " · " + UNSTABLE_INPUTS if "source_after" in record else ""
    detail = "" if audit == "未执行" and record.get("scope") != profiles.FULL else f" · 读取审计{audit}"
    return f"{record.get('scope', '未知操作')} · {execution}{detail}{warning}"


def _attempt(scope):
    return {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "scope": scope,
            "phase": "preflight", "status": None, "audit": {"status": "not_run"}}


def begin_audit(root, scope):
    """The tracker and repo.py take the repository lock separately."""
    run = uuid.uuid4().hex
    attempt = _attempt(scope)
    attempt.update(phase="control", network="offline", audit={"id": run, "status": "failed"})
    try:
        attempt["source"] = _source(root, os.environ)
        selected = profiles.read(root)
        attempt["sources"] = _sources(selected, scope)
        attempt["audit"]["status"] = "pending"
    finally:
        save_json(directory(root, ".local", "reports", create=True) / "attempt.json", attempt)
    return run, selected


def pending_audit(root, run):
    """Match a single operation, never just a timestamp, a profile or an exit code."""
    result = latest(root)
    if not result or result["audit"] != {"id": run, "status": "pending"}:
        raise ValueError("本次审计与最近一次操作不匹配，已保留其他记录，请重新审计")
    return result


def publish_execution(root, result):
    folder = directory(root, ".local", "reports", create=True)
    runs = scopes(root)
    try:
        save_json(folder / "latest.json", result)
        if validate(folder / "attempt.json", False):
            (folder / "attempt.json").unlink()
    except (OSError, ValueError) as exc:
        print(f"无法更新最近执行记录，改用最近尝试保存 · {exc}", file=sys.stderr)
        save_json(folder / "attempt.json", result)
    runs[result["scope"]] = result
    try:
        save_json(folder / "scopes.json", runs)
    except (OSError, ValueError) as exc:
        print(f"无法更新分项记录，已保存到最近记录 · {exc}", file=sys.stderr)


def finish_audit(root, run, summary):
    folder = directory(root, ".local", "reports")
    result = pending_audit(root, run)
    result.pop("browser_session", None)
    # No Tracker output, arguments, exception text or raw paths in the summary.
    result["audit"] = {"id": run, "status": summary["status"], "controls": summary["controls"]}
    for field in ("covered", "missing", "unobserved"):
        result["audit"][field] = summary[field]
    if "phase" in result:
        save_json(folder / "attempt.json", result)
    else:
        publish_execution(root, result)


def _network(args):
    if getattr(args, "network_granted", False):
        return "approved"
    if args.action == "doctor":
        return "offline"
    return getattr(args, "network_mode", "offline" if getattr(args, "offline", False) else "allow")


def _preflight_record(root, args, attempt, status):
    # Resolution itself can fail. Keep only what was actually available and
    # never probe a fallback toolchain after a failed bind.
    attempt.update(status=status, network=_network(args),
                   host=getattr(args, "observed_host", {"os": platform.system(), "target": profiles.target(),
                                                        "python": platform.python_version()}),
                   tools=_tools(getattr(args, "observed_versions", {})))
    if "sources" not in attempt:
        attempt["scope"] = _scope(args)
        try:
            profile = profiles.read(root, getattr(args, "profile", None))
            attempt["sources"] = _sources(profile, attempt["scope"], getattr(args, "modules", ()))
        except (ValueError, OSError):
            attempt["sources"] = {}
    _record_source(attempt, args, root, os.environ)
    save_json(directory(root, ".local", "reports", create=True) / "attempt.json", attempt)


def operation(root, args, command):
    """Keep preflight outcomes separate from the last execution used for comparisons."""
    args.recorded = False
    vars(args).pop("observed_versions", None)
    vars(args).pop("observed_host", None)
    attempt = _attempt(_scope(args))
    token = os.environ.get("CLOUD_DRIVE_AUDIT_RUN", "")
    if attempt["scope"] != profiles.FULL and re.fullmatch("[0-9a-f]{32}", token):
        pending = latest(root)
        if pending and pending.get("audit") == {"id": token, "status": "pending"}:
            attempt = pending
            attempt["phase"] = "preflight"
    args.audit = attempt["audit"]
    source = _observe_source(root, os.environ)
    args.initial_source = attempt.get("source", source)
    status = 1
    try:
        if "id" in args.audit:
            selected = profiles.read(root, getattr(args, "profile", None))
            if (attempt["scope"] != _scope(args)
                    or attempt["sources"] != _sources(selected, attempt["scope"])):
                raise ValueError("待审计操作或组件来源已变化，请重新审计")
            if args.initial_source != source:
                raise ValueError("待审计源码、锁文件或提交已变化，请重新审计")
        status = command(args)
        return status
    finally:
        if not args.recorded:
            try:
                _preflight_record(root, args, attempt, status)
            except (OSError, ValueError) as exc:
                print(f"无法记录本次预检，旧报告不代表本次结果 · {exc}", file=sys.stderr)
        del args.initial_source


def record(root, args, env, profile, versions, status):
    """Keep the latest result per command. A failed retry supersedes the previous pass."""
    # A reporting failure cannot turn a completed command into a preflight.
    args.recorded = True
    try:
        scope = _scope(args)
        result = {"time": datetime.now(timezone.utc).isoformat(), "scope": scope,
                  "status": int(status), "network": _network(args), "audit": getattr(args, "audit", {"status": "not_run"}),
                  "host": host_info(root, env),
                  "tools": _tools(versions), "sources": _sources(profile, scope, getattr(args, "modules", ()))}
        session = versions.get("browser_session")
        if (result["audit"].get("status") == "pending" and isinstance(session, str)
                and re.fullmatch(r"browser-[0-9a-f]{16}", session)):
            result["browser_session"] = session
        if hasattr(args, "module_results"):
            result.update(environment=profile["name"], modules=args.module_results)
        _record_source(result, args, root, env)
        if scope == profiles.FULL and result["audit"].get("status") == "pending":
            for field in ("suite_session", "bindings"):
                if field in versions:
                    result[field] = versions[field]
        else:
            publish_execution(root, result)
        args.execution_result = result
    except (OSError, ValueError) as exc:
        print(f"操作结果未变，无法完整保存验证记录，旧报告不代表本次结果 · {exc}", file=sys.stderr)


def _differences(old, scope, context, profile, versions):
    changes = []
    previous = old["source"]
    for key, label in (("lock", "Cargo.lock"), ("code", "源码"), ("revision", "提交")):
        if context["source"][key] != previous[key]:
            changes.append(label)
    modules = suites.select([m["id"] for m in old["modules"]]) if scope == "test --only" else ()
    if old["sources"] != _sources(profile, scope, modules):
        changes.append("组件来源")
    host = old["host"]
    if "sdk_source" not in host and host.get("sdk_nuget"):
        # Legacy packages only recorded a servicing revision for the official SDK.
        host = dict(host, sdk_source="official")
    for key, value in context["host"].items():
        if host.get(key) != value:
            changes.append(key)
    if versions is not None:
        for key, value in _tools(versions).items():
            if key in old["tools"] and old["tools"][key] != value:
                changes.append(key)
    return changes


def compare(root, profile, versions, env=None):
    """Describe what actually passed, without treating a different action as verified."""
    try:
        recent = latest(root)
        prefix = ""
        if recent and "phase" in recent:
            prefix = f"最近尝试 {recent['time']} · {summary(recent)} · "
            runs = scopes(root)
            old = runs.get(recent["scope"]) or max(runs.values(), key=lambda run: run["time"], default=None)
        else:
            old = recent
        if not old:
            return prefix + "未验证 · 尚无本机执行记录"
        scope = old["scope"]
        if not _execution_scope(scope):
            raise ValueError("未知执行范围")
        option = f'"{scope}"' if " " in scope else scope
        message = prefix + f"上次执行 {old['time']} · {summary(old)} · env report --scope {option}"
        if "source_after" in old:
            return message
        context = _context(root, env)
        changes = _differences(old, scope, context, profile, versions)
        if changes:
            return message + " · 与上次执行有差异 · " + "、".join(changes) + " · 请重新验证"
        if old["status"]:
            return message + " · 修复后重试"
        if scope == "fetch":
            return message + " · 依赖已获取 · 构建未验证"
        return message + " · 仅代表该次执行范围"
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return "未验证 · 无法比对旧记录，可重新执行构建或测试"


def _export_context(context, profile, components):
    # An export has no build environment. The verified package metadata is
    # authoritative even in a developer shell pointing to another installation.
    selected = {part: profile["sources"][part] for part in components if part in profiles.COMPONENTS}
    context["sources"] = {part: value for part, value in selected.items()
                          if re.fullmatch(r"[0-9a-f]{64}|system|explicit", value)}
    host = context["host"]
    if host["os"] == "Windows":
        sdk = components.get("windows-sdk", {})
        vc = components.get("msvc", {})
        host.update(sdk=_version(sdk.get("version")), msvc=_version(vc.get("version")))
        _windows_sdk(host, sdk.get("source"), sdk.get("nuget"))


def evidence(root, profile, versions=None, env=None, *, components=None):
    """Describe matching runs on the source host, never a test of the new package itself."""
    context = _context(root, env)
    if components is not None:
        _export_context(context, profile, components)
    runs = {}
    try:
        previous = scopes(root, strict=True)
        for scope, old in previous.items():
            if (not RUN.fullmatch(scope) or scope == "test --only"
                    or (components is not None and not _sources(profile, scope).keys() <= components.keys())
                    or old["status"] != 0 or old["scope"] != scope or "source_after" in old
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
                audit = old.get("audit", {}).get("status", UNKNOWN)
                if audit in ("passed", "failed", "incomplete", "pending", "not_run", UNKNOWN):
                    runs[scope]["audit"] = audit
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        runs.clear()
    return {**context, "source_runs": runs, "package_tested": False}
