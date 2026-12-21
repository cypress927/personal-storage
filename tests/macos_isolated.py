"""Opt-in proof for a trusted offline profile. Use a disposable source checkout."""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.repository import macos_audit, profiles
from tools.repository.paths import directory


def main():
    parser = argparse.ArgumentParser(description="在独立源码副本上验证包内开发环境")
    parser.add_argument("action", choices=["doctor", "test", "verify"],
                        help="doctor 仅预检，test 复用编译，verify 清理编译产物并重新发布")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ui", action="store_true")
    scope.add_argument("--real", choices=["all"])
    args = parser.parse_args()
    if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        parser.error("此实验需要 macOS 上可用的 sandbox-exec")
    if args.action == "doctor" and args.real:
        parser.error("doctor 可加 --ui，真实材料请用 test 或 verify")
    selected = profiles.read(ROOT)
    required = profiles.build_parts()
    flags = []
    if args.ui or args.real:
        required += profiles.UI
        flags = ["--ui"]
    if args.real:
        required += profiles.REAL[args.real]
        flags = ["--real", args.real]
    elif args.action == "test" and not args.ui:
        flags = ["--all"]
    missing = [part for part in required if selected["sources"][part] in ("off", "system")]
    if missing:
        parser.error("请先获取本机环境或导入环境包，缺少组件 · " + "、".join(missing))
    if args.action != "doctor":
        flags.append("--offline")
    work = directory(ROOT, ".work", "tmp", create=True)
    with tempfile.TemporaryDirectory(prefix="isolation-", dir=work) as tmp:
        prefix, env = macos_audit.isolation(ROOT, Path(tmp))
        cmd = [*prefix, sys.executable, "-B"]
        print("执行 repo.py", args.action, *flags, "· 仅允许本机 IP 回环", flush=True)
        env["CLOUD_DRIVE_EXPECTED_ENVIRONMENT"] = selected["name"]
        return subprocess.run([*cmd, "repo.py", args.action, *flags],
                              cwd=ROOT, env=env).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
