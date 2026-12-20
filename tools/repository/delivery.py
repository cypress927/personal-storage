"""Prepare once, verify the deployed materials, then export that exact snapshot."""
import json
import os

from . import packages, profiles, reports, runner, suites
from .paths import digest, directory, load, lock_info, project_version, save_json, validate


def prepare_environment(root, env, offline, prepare_runtime):
    from . import prepare
    offline = offline or env.get("CARGO_NET_OFFLINE", "").lower() in ("1", "true")
    print("正在从本机准备完整环境 · " + ("只用本地材料" if offline else "允许获取缺少的依赖"), flush=True)
    with packages.staging(root, "bundle") as stage:
        parts, info = prepare.collect_all(root, env, stage, offline, prepare_runtime)
        meta = {"environment": 1, "target": profiles.target(), "components": info,
                **lock_info(root / "Cargo.lock")}
        profiles.check_environment(root, meta)
        print("正在保存本地快照，尚未导出", flush=True)
        key = packages.create(root, parts, meta).stem
    profiles.activate(root, key)
    print("运行 test --full 全面测试，通过后再执行 pack export 文件名。")
    return 0


def _stamp(root, key, *, create=False):
    return directory(root, ".local", "full", create=create) / (packages._identifier(key) + ".json")


def _revoke(root, key):
    stamp = _stamp(root, key)
    if validate(stamp, False):
        stamp.unlink()


def full_test(root, args, command):
    key = profiles.active(root)
    if key == "system":
        raise ValueError("请先用 env prepare 准备完整环境，或用 pack import 导入已验证的交付包")
    _revoke(root, key)
    args.profile, args.ui, args.real, args.offline = key, True, "all", True
    args.execution_result = None
    status = reports.operation(root, args, command)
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
        print("已导入的交付包复测通过。原文件可直接使用。")
        return 0
    stamp = {k: result[k] for k in ("source", "scope", "time", "host", "tools", "status", "sources", "network")}
    stamp.update(snapshot=key, materials=materials)
    profiles.validate_record(stamp, meta)
    reports.publish_execution(root, result)
    save_json(_stamp(root, key, create=True), stamp)
    print("全面测试通过，当前环境可以导出。")
    return 0


def _qualified(root, key, meta):
    if key == "system":
        raise ValueError("请先从本机准备完整环境，再运行全面测试")
    profiles.check_environment(root, meta)
    if "validation" in meta:
        raise ValueError("已导入的交付包可直接使用。发布新环境请先从本机准备并全面测试")
    record = load(_stamp(root, key))
    if not record or record.get("snapshot") != key:
        raise ValueError("请先运行「全面测试」（test --full）")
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
        raise ValueError("环境材料与全面测试记录不符，请重新准备并测试")
    if reports._source(root, os.environ) != record["source"]:
        raise ValueError(reports.UNSTABLE_INPUTS)
    path = packages.publish_verified(root, key, name, record)
    print(f"已导出 {path}\nSHA-256  {digest(path)}\n仅限在许可范围内使用和转交。")
    return path


def status(root):
    """Read only small manifests for the dashboard. Commands recheck the actual bytes."""
    program = root / "dist" / ("cloud-drive.exe" if os.name == "nt" else "cloud-drive")
    state = dict(version=project_version(root), platform=profiles.target(), root=str(root), program=str(program),
                 built=program.is_file(), active="", packages=[], canExport=False, reason="", warning="",
                 report="", components=list(profiles.available_components()), exports=[])
    warnings = []
    try:
        state["active"] = profiles.active(root)
    except (ValueError, OSError) as exc:
        warnings.append(str(exc))
    try:
        recent = reports.latest(root)
        if recent:
            state["report"] = reports.summary(recent)
    except (ValueError, OSError, AttributeError) as exc:
        warnings.append(f"无法读取最近报告 · {exc}")
    try:
        state["exports"] = [p.relative_to(root).as_posix() for p in sorted(
            directory(root, "resources", "exports").glob("*.zip")) if p.is_file() and not p.is_symlink()]
        items = packages.list_packs(root)
        for key, meta in items.items():
            item = dict(id=key, kind="invalid", target=meta.get("target", ""), size=0, error="", tested="", source="")
            state["packages"].append(item)
            try:
                profiles.check_environment(root, meta)
                item["size"] = (root / "resources/packages" / (key + ".zip")).stat().st_size
                item["kind"] = "verified" if "validation" in meta else "prepared"
                try:
                    record = meta.get("validation") or load(_stamp(root, key))
                    if record:
                        profiles.validate_record(record, meta)
                        item.update(tested=record["time"], source=record["source"]["code"])
                except (ValueError, OSError):
                    warnings.append(f"环境 {key[:12]} 的本机测试记录损坏，请重新全面测试")
            except (OSError, ValueError) as exc:
                item["error"] = str(exc)
                if key == state["active"]:
                    warnings.append(str(exc))
        key = state["active"]
        if key not in ("system", "") and key not in items:
            warnings.append("当前环境已丢失，请重新导入或切换到本机环境")
        try:
            _qualified(root, key, items.get(key, {}))
            state["canExport"] = True
        except (ValueError, OSError) as exc:
            state["reason"] = str(exc)
    except (OSError, ValueError) as exc:
        warnings.append(str(exc))
    state["warning"] = " · ".join(warnings)
    return state


def run(root, args):
    op = args.operation
    if op == "list":
        state = status(root)
        print("当前环境", state["active"], state["warning"])
        for item in state["packages"]:
            kind = {"prepared": "本机快照", "verified": "已导入", "invalid": "不可用"}[item["kind"]]
            print(kind, item["id"], item["target"], item["error"])
        print("可以导出" if state["canExport"] else state["reason"])
        for path in state["exports"]:
            print(path)
    elif op == "report":
        result = reports.latest(root, args.scope)
        print(json.dumps(result, indent=2, ensure_ascii=False) if result else "尚未执行预检、构建或测试")
    elif op == "import":
        print("正在校验整包及全面测试记录", flush=True)
        key = packages.import_pack(root, args.path, args.sha256,
                                   check=lambda data: profiles.check_environment(root, data, importing=True))
        profiles.activate(root, key)
    elif op == "export":
        export(root, args.name)
    elif args.action == "env":
        if op == "show":
            profile = profiles.read(root, args.name)
            print(profiles.summary(profile))
            for key in profiles.available_components():
                print(f"  {key:<12} {profile['sources'][key]}")
        else:
            key = "system" if op == "reset" else profiles.read(root, args.name)["name"]
            if key != "system":
                packages.inspect_pack(root, key, verify=True)
            profiles.activate(root, key)
    else:
        key = profiles.identify(root, args.id)
        if op in ("verify", "show"):
            meta = packages.inspect_pack(root, key, verify=op == "verify")
            if op == "show":
                print(json.dumps(meta, indent=2, ensure_ascii=False))
            else:
                profiles.check_environment(root, meta)
                print("完整环境归档校验通过", key)
        elif not args.yes:
            raise ValueError("请确认清理范围后加 --yes")
        elif op == "purge":
            packages.purge(root, key)
            print("已清理展开副本，完整环境保留")
        elif op == "remove":
            if profiles.active(root) == key:
                raise ValueError("不能移除当前环境，请先切换到其他环境或使用 env reset")
            packages.remove(root, key)
            _revoke(root, key)
            print("已移除环境和展开副本，保留已导出的文件")
    return 0
