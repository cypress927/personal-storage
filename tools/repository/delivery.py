"""Prepare once, verify the deployed materials, then export that exact snapshot."""
import json
import os
from pathlib import Path

from . import audit, packages, profiles, reports, runner, suites
from .paths import digest, directory, lock_info, project_version, validate


def prepare_environment(root, env, offline, prepare_runtime):
    from . import prepare
    offline = offline or env.get("CARGO_NET_OFFLINE", "").lower() in ("1", "true")
    print("正在重新探测本机工具、依赖和模型 · " + ("只用本地材料" if offline else "允许获取缺少的依赖"), flush=True)
    with packages.staging(root, "bundle") as stage:
        parts, info = prepare.collect_all(root, env, stage, offline, prepare_runtime)
        meta = {"environment": 1, "target": profiles.target(), "components": info,
                **lock_info(root / "Cargo.lock")}
        profiles.check_environment(root, meta)
        print("正在保存本机环境，完成后即可构建", flush=True)
        existing = _existing_archives(root)
        key = packages.create(root, parts, meta).stem
    _acquire(root, key, existing)
    print("已获取本机环境，可以构建。需要导出时，先运行 test --full，再执行 pack export 文件名。")
    return 0


def _existing_archives(root):
    return {p.stem for p in directory(root, "resources", "packages").glob("*.zip")}


def _acquire(root, key, existing, filename=""):
    """Only explicit acquisition replaces a working environment or its runtime files."""
    try:
        previous = profiles.current(root)
    except (OSError, ValueError):
        # Getting an environment must work even with unreadable old settings.
        previous = {}
    old = previous.get("active")
    print("正在启用环境，下次构建或测试将从已校验的材料开始。", flush=True)
    managed = key not in existing or (old == key and previous.get("managed") is True)
    try:
        packages.refresh_deployment(root, key)
        profiles.activate(root, key, filename=filename, managed=managed)
    except (OSError, ValueError):
        if key not in existing and key != old:
            try:
                packages.remove(root, key, archive_only=True)
            except (OSError, ValueError) as exc:
                print(f"本次未启用的内部文件未能回收 · {exc}")
        raise
    if old and old not in ("system", key) and previous.get("managed") is True:
        # The new choice is committed. Only retire the previous internal copy.
        # The selected ZIP, user exports and older untracked packages are untouched.
        try:
            packages.remove(root, old)
        except (OSError, ValueError) as exc:
            print(f"新环境已生效。上次获取的内部文件未能完全回收 · {exc}")


def full_test(root, args):
    key = profiles.active(root)
    if key == "system":
        raise ValueError("请先获取本机环境（env prepare）或导入环境包（pack import）")
    profiles.qualify(root, key, None)
    args.profile, args.ui, args.real, args.offline = key, True, "all", True
    args.execution_result = None
    status = reports.operation(root, args, lambda options: audit.execute(root, options))
    if status:
        return status
    result = args.execution_result
    if not result:
        raise ValueError("无法保存全面测试结果，请检查记录目录后重新测试")
    try:
        return _finish_test(root, key, result)
    except (OSError, ValueError, KeyboardInterrupt):
        # A failed material recheck must not appear as a successful test.
        reports.publish_execution(root, dict(result, status=1))
        raise


def _finish_test(root, key, result):
    expected = [m.id for m in suites.preset(True, "all", True)]
    rows = result.get("modules", [])
    if ([row["id"] for row in rows] != expected or any(row["status"] != "passed" for row in rows)):
        raise ValueError("全面测试未全部通过，不能导出，请重新运行全面测试")
    audit.validate(result.get("audit"))
    if "source_after" in result:
        raise ValueError("全面测试结果未能确认，无法导出，请核对上方提示后重新测试")
    print("正在复核测试使用的全部材料和源码", flush=True)
    meta = packages.inspect_pack(root, key)
    profiles.check_environment(root, meta)
    materials = packages.check_snapshot(root, key, require_deployed=True)
    if profiles.active(root) != key or result.get("source") != reports._source(root, os.environ):
        raise ValueError(reports.UNSTABLE_INPUTS)
    if runner.stop_requested(os.environ):
        reports.publish_execution(root, dict(result, status=130))
        return 130
    if "validation" in meta:
        reports.publish_execution(root, result)
        print("导入的环境包复测通过，可直接使用原 ZIP。")
        return 0
    stamp = {k: result[k] for k in ("source", "scope", "time", "host", "tools", "status", "sources", "network", "audit")}
    stamp.update(snapshot=key, materials=materials)
    profiles.validate_record(stamp, meta)
    reports.publish_execution(root, result)
    profiles.qualify(root, key, stamp)
    print("全面测试通过，当前环境可以导出。")
    return 0


def _qualified(root, key, meta):
    if key == "system":
        raise ValueError("请先获取本机环境，再运行全面测试")
    profiles.check_environment(root, meta)
    if "validation" in meta:
        raise ValueError("当前环境来自已导出的 ZIP，请直接使用原文件。要导出新环境，请先获取本机环境并通过全面测试")
    selected = profiles.current(root)
    record = selected.get("qualification")
    if selected["active"] != key or not isinstance(record, dict) or record.get("snapshot") != key:
        raise ValueError("请先运行「全面测试」（test --full）")
    if "audit" not in record:
        raise ValueError("旧记录没有读取审计，请重新运行全面测试")
    profiles.validate_record(record, meta)
    if reports._source(root, os.environ) != record["source"]:
        raise ValueError("源码、提交或依赖已变化，请重新运行全面测试")
    return record


def export(root, name):
    key = profiles.active(root)
    meta = packages.inspect_pack(root, key) if key != "system" else {}
    record = _qualified(root, key, meta)
    if name.lower().endswith(".zip"):
        name = name[:-4]
    packages._name(name)
    print("正在复核完整环境，导出期间不会重新采集或下载材料", flush=True)
    if packages.check_snapshot(root, key) != record["materials"]:
        raise ValueError("环境材料与全面测试记录不符，请重新获取本机环境并测试")
    if reports._source(root, os.environ) != record["source"]:
        raise ValueError(reports.UNSTABLE_INPUTS)
    path = packages.publish_verified(root, key, name, record)
    print(f"已导出 {path}\nSHA-256  {digest(path)}\n仅限在许可范围内使用和转交。")
    return path


def _choices(root):
    # Show files the user can choose, never internal archives or deployments.
    for folder in (directory(root, "resources"), directory(root, "resources", "exports")):
        if folder.exists():
            for path in sorted(folder.iterdir()):
                if path.suffix.lower() != ".zip":
                    continue
                try:
                    if validate(path, False):
                        yield path.relative_to(root).as_posix()
                except (ValueError, OSError):
                    continue


def status(root):
    """A single selection. Recheck the actual bytes when they are used."""
    program = root / "dist" / ("cloud-drive.exe" if os.name == "nt" else "cloud-drive")
    state = dict(version=project_version(root), platform=profiles.target(), root=str(root), program=str(program),
                 built=program.is_file(), active="", kind="none", name="", acquired="", files=[],
                 canExport=False, reason="请先获取本机环境并通过全面测试", warning="", report="",
                 components=list(profiles.available_components()))
    warnings = []
    try:
        state["files"] = list(_choices(root))
    except (OSError, ValueError) as exc:
        warnings.append(f"无法列出 ZIP，请填写文件路径 · {exc}")
    try:
        recent = reports.latest(root)
        if recent:
            state["report"] = f"{recent.get('time', '')} · {reports.summary(recent)}"
    except (ValueError, OSError, AttributeError) as exc:
        warnings.append(f"无法读取最近报告 · {exc}")
    try:
        selection = profiles.current(root)
        key = state["active"] = selection["active"]
        if key != "system":
            meta = packages.inspect_pack(root, key)
            profiles.check_environment(root, meta)
            imported = "validation" in meta
            state.update(kind="imported" if imported else "local", acquired=selection.get("acquired", ""),
                         name=(selection.get("filename") or "已导入的环境包") if imported else "本机环境")
            try:
                _qualified(root, key, meta)
                state.update(canExport=True, reason="")
            except (ValueError, OSError) as exc:
                state["reason"] = str(exc)
    except (OSError, ValueError) as exc:
        state.update(kind="invalid", reason="请重新获取本机环境或重新导入环境包")
        warnings.append(f"{exc} · {state['reason']}")
    state["warning"] = " · ".join(warnings)
    return state


def run(root, args):
    op = args.operation
    if op == "list":
        state = status(root)
        print("当前环境 · " + (state["name"] or ("不可用" if state["kind"] == "invalid" else "尚未获取")))
        if state["acquired"]:
            print("获取时间", state["acquired"])
        if state["warning"]:
            print(state["warning"])
        print("可以导出" if state["canExport"] else state["reason"])
    elif op == "report":
        result = reports.latest(root, args.scope)
        print(json.dumps(result, indent=2, ensure_ascii=False) if result else "尚未执行预检、构建或测试")
    elif op == "import":
        print("正在校验环境包、平台与全面测试记录", flush=True)
        existing = _existing_archives(root)
        key = packages.import_pack(root, args.path, args.sha256,
                                   check=lambda data: profiles.check_environment(root, data, importing=True))
        name = Path(args.path).name
        _acquire(root, key, existing, name)
        print(f"已导入 {name}，可以离线构建。原 ZIP 已保留，可直接使用。")
    elif op == "export":
        export(root, args.name)
    else:
        raise ValueError("未知的环境操作")
    return 0
