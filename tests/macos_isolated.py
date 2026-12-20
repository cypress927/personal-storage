"""Opt-in proof for a trusted offline profile. Use a disposable source checkout."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.repository import profiles
from tools.repository.paths import directory


POLICY = r'''(version 1)
(allow default)
(deny file-read* (subpath "/Library/Developer/CommandLineTools") (regex #"^/Applications/Xcode[^/]*\.app/"))
(deny process-exec (regex #"^/usr/bin/(ar|as|c\+\+|cc|clang(\+\+)?|dsymutil|gcc|g\+\+|git.*|g?make|ld|libtool|lipo|nm|otool|ranlib|strip|xcode.*|xcrun|python3)$"))
(deny network-outbound (remote ip "*:*"))
(allow network-outbound (remote ip "localhost:*"))
'''


def blocked():
    # Distinguish an effective denial (or an absent tool) from a tool returning an error.
    for path in ("/Library/Developer/CommandLineTools/usr/bin/clang",
                 "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk/SDKSettings.json"):
        try:
            with open(path, "rb"):
                raise SystemExit(f"隔离未生效，仍可读取 {path}")
        except (PermissionError, FileNotFoundError):
            pass
    for name in ("xcrun", "clang", "ld", "git"):
        try:
            subprocess.run(["/usr/bin/" + name, "--version"], capture_output=True)
        except (PermissionError, FileNotFoundError):
            continue
        raise SystemExit(f"隔离未生效，仍可执行 /usr/bin/{name}")
    print("隔离检查通过 · 系统 CLT 文件与系统开发命令均不可用", flush=True)


def main():
    parser = argparse.ArgumentParser(description="在独立源码副本上验证包内开发环境，需独立于 CLT 的 Python")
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
        home = Path(tmp)
        # dev invokes python3 by name. Avoid inheriting unrelated tools next to Python.
        (home / "python3").symlink_to(sys.executable)
        env = dict(PATH=tmp + ":/usr/bin:/bin:/usr/sbin:/sbin", HOME=tmp, CFFIXED_USER_HOME=tmp,
                   CARGO_HOME=str(home / "cargo"), RUSTUP_HOME=str(home / "rustup"),
                   TMPDIR=tmp, TMP=tmp, TEMP=tmp, LANG="en_US.UTF-8", PYTHONDONTWRITEBYTECODE="1")
        cmd = ["/usr/bin/sandbox-exec", "-p", POLICY, sys.executable, "-B"]
        result = subprocess.run([*cmd, __file__, "--control"], cwd=ROOT, env=env)
        if result.returncode:
            raise SystemExit("无法验证隔离，请检查 macOS 权限并使用独立于 CLT 和 Xcode 的 Python")
        print("执行 repo.py", args.action, *flags, "· 仅允许本机 IP 回环", flush=True)
        env["CLOUD_DRIVE_EXPECTED_ENVIRONMENT"] = selected["name"]
        return subprocess.run([*cmd, "repo.py", args.action, *flags],
                              cwd=ROOT, env=env).returncode


if __name__ == "__main__":
    if sys.argv[1:] == ["--control"]:
        blocked()
    else:
        try:
            sys.exit(main())
        except (ValueError, OSError) as exc:
            sys.exit(str(exc))
