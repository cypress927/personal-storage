"""One full run under the platform observer. Only its parent may grant export."""
import os
from pathlib import Path
import sys
import tempfile
import uuid

from . import profiles, reports, runner
from .paths import directory, load, save_json


def backend():
    if sys.platform == "win32":
        from . import windows_audit
        return "msbuild-tracker", windows_audit
    if sys.platform == "darwin":
        from . import macos_audit
        return "sandbox-exec", macos_audit
    if sys.platform.startswith("linux"):
        from . import linux_audit
        return "strace", linux_audit
    raise ValueError("当前平台不支持全面测试的读取审计，可使用局部测试或构建")


def validate(summary):
    method, observer = backend()
    if (not isinstance(summary, dict) or summary.get("method") != method
            or summary.get("status") != "passed" or type(summary.get("controls")) is not int
            or summary["controls"] < 1 or summary.get("missing") != []
            or not isinstance(summary.get("covered"), list)
            or not all(isinstance(name, str) for name in summary["covered"])
            or not observer.required() <= set(summary["covered"])):
        raise ValueError("缺少通过本平台读取审计的完整证据，请重新运行全面测试")


def worker():
    """Internal child. The parent holds the lock and owns all persistent reports."""
    import repo
    scratch = Path(sys.argv[1])
    if scratch.parent != repo.WORK / "tmp" or not scratch.name.startswith("audit-"):
        raise ValueError("审计临时目录无效")
    request = load(scratch / "request.json")
    if not request or profiles.active(repo.ROOT) != request["key"]:
        raise ValueError("当前环境已变化，请重新运行全面测试")
    jobs = request["jobs"]
    args = repo.parse(["test", "--full"] + (["--jobs", str(jobs)] if jobs else []))
    args.profile, args.ui, args.real, args.offline = request["key"], True, "all", True
    args.initial_source = request["source"]
    args.audit = {"id": request["id"], "status": "pending"}
    # GUI jobs already have a stop marker. CLI jobs receive Ctrl+C via the parent.
    os.environ.setdefault("CLOUD_DRIVE_TEST_STOP", str(scratch / "stop"))
    status = repo.compile_action(args)
    if getattr(args, "execution_result", None):
        save_json(scratch / "result.json", args.execution_result)
    return status


def main():
    try:
        return worker()
    except (OSError, ValueError) as exc:
        print(f"操作未完成，{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def _result(scratch, request):
    result = load(scratch / "result.json")
    if not result:
        return None
    key = request["key"]
    if (result.get("audit") != {"status": "pending", "id": request["id"]}
            or result.get("scope") != profiles.FULL or "phase" in result
            or result.get("source") != request["source"] or result.get("network") != "offline"
            or result.get("sources") != dict.fromkeys(profiles.available_components(), key)
            or result.get("environment") != key or type(result.get("status")) is not int):
        raise ValueError("读取记录与本次全面测试或所选环境不匹配，请重新测试")
    for field in ("browser_session", "suite_session", "bindings"):
        result.pop(field, None)
    return result


def execute(root, args):
    method, observer = backend()
    print(f"正在启动读取审计 · {method} · 与本轮全面测试一起执行", flush=True)
    proof = args.audit
    proof.update(status="failed", method=method, controls=0, covered=[], missing=[], unobserved=[])
    request = dict(id=uuid.uuid4().hex, source=args.initial_source, key=args.profile, jobs=args.jobs)
    parent = directory(root, ".work", "tmp", create=True)
    result = None
    status = 1
    try:
        with tempfile.TemporaryDirectory(dir=parent, prefix="audit-") as name:
            scratch = Path(name)
            save_json(scratch / "request.json", request)
            command = [sys.executable, "-I", "-S", "-B", "-u", "-X", "utf8", "-c",
                       "import sys;sys.path.insert(0,'.');from tools.repository.audit import main;sys.exit(main())", name]
            try:
                # Keep the lock and raw evidence until the tracer and all modules exit.
                with runner.interrupt(scratch / "stop") as stop:
                    code = observer.run(root, scratch, command, proof)
                if stop.is_set():
                    code = 130
            finally:
                result = _result(scratch, request)
        if code:
            status = code
            proof["status"] = "incomplete"
            return status
        if not result or result["status"] != 0:
            raise ValueError("未收到本次全面测试的成功记录，请重新测试")
        validate(proof)
        print(f"读取审计通过 · {proof['controls']} 项对照 · {len(proof['covered'])} 项已核实", flush=True)
        status = 0
        return 0
    except KeyboardInterrupt:
        status = 130
        raise
    finally:
        if status:
            if proof["status"] != "incomplete":
                proof["status"] = "failed"
            if status == 130:
                print("全面测试已停止 · 读取审计未完成", flush=True)
            elif proof["status"] == "incomplete" and (not result or result["status"]):
                print("预检或测试未通过 · 读取审计未完成", flush=True)
            else:
                print("读取审计未通过 · 本次未获得导出资格", flush=True)
        if result:
            result.update(audit=proof, status=status)
            args.execution_result = result
            if status:
                reports.publish_execution(root, result)
            args.recorded = True
