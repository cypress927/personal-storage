"""Audit a trusted disposable Windows checkout with MSBuild FileTracker."""
import argparse
from pathlib import Path
import sys
import tempfile

# Keep a short drive when the caller maps a long checkout path with subst.
sys.path.insert(0, str(Path(__file__).absolute().parents[1]))

from tools.repository import profiles, reports, windows_audit
from tools.repository.paths import directory, script_path

ROOT = script_path(__file__).parents[1]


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
    import repo
    scope = args.action + (" --ui" if args.ui else " --all" if args.action == "test" else "")
    with repo.repository_lock():
        run, selected = reports.begin_audit(ROOT, scope)
    required = profiles.build_parts() + (profiles.UI if args.ui else ())
    portable = selected["sources"].get("msvc", "system") != "system"
    summary = {"status": "failed", "controls": 0, "covered": [], "unobserved": [],
               "missing": sorted(windows_audit.expected(args.action, args.ui, portable))}
    try:
        missing = [key for key in required if (key != "msvc" or portable)
                   and selected["sources"][key] in ("off", "system")]
        if missing:
            parser.error("请先获取本机环境或导入环境包，缺少组件 · " + "、".join(missing))
        status = verify(args, selected, portable, run, summary)
    finally:
        with repo.repository_lock():
            reports.finish_audit(ROOT, run, summary)
    if not status:
        print("读取审计通过 · " + "、".join(summary["covered"]), flush=True)
        if summary["unobserved"]:
            print("本次未能核实 · " + "、".join(summary["unobserved"]), flush=True)
        if args.action == "test" and "项目链接" not in summary["covered"]:
            print("测试可复用已有产物。核对从零构建请在一次性副本运行 tests/windows_isolated.py build。", flush=True)
    return status


def verify(args, selected, portable, run, summary):
    work = directory(ROOT, ".work", "tmp", create=True)
    with tempfile.TemporaryDirectory(prefix="audit-", dir=work) as temp:
        prefix, env, logs, blocked, vc = windows_audit.tracking(ROOT, Path(temp), portable, summary)
        env["CLOUD_DRIVE_EXPECTED_ENVIRONMENT"] = selected["name"]
        cmd = ["repo.py", args.action]
        if args.action != "doctor":
            cmd.append("--offline")
        if args.ui:
            cmd.append("--ui")
        elif args.action == "test":
            cmd.append("--all")
        env["CLOUD_DRIVE_AUDIT_RUN"] = run
        status = windows_audit.tracked([*prefix, sys.executable, "-B", *cmd], env, ROOT)
        if status:
            return status
        record = reports.pending_audit(ROOT, run)
        if record["status"] != 0 or ("phase" in record and args.action != "doctor"):
            raise ValueError("缺少本次操作成功记录，无法确认读取审计")
        windows_audit.audit(logs, blocked, record, args.action, args.ui, host_vc=vc, summary=summary, root=ROOT)
        return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
