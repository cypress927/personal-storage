"""Run the real build in a macOS read sandbox. No privileged tracing daemon."""
import json
import os
from pathlib import Path
import subprocess
import sys

from . import packages, profiles, suites
from .paths import load, program_path, TOOL_DIRS

SANDBOX = "/usr/bin/sandbox-exec"
BASE = r'''(version 1)
(allow default)
(deny file-read-data process-exec
    (require-all (regex #"^/(opt|Library|nix|Applications|Users|Volumes|private/tmp)/")
        (require-not (require-any (subpath "/Library/Preferences") (subpath "/Library/Fonts")
                                  (subpath (param "REPO"))))))
(deny file-read-data process-exec (subpath "/usr/local")
     (subpath "/Library/Developer") (subpath "/Applications")
     (regex #"^/usr/bin/(ar|as|c\+\+|cc|clang(\+\+)?|dsymutil|gcc|g\+\+|git.*|g?make|ld|libtool|lipo|nm|otool|ranlib|strip|xcode.*|xcrun|python3)$"))
(deny network-outbound (remote ip "*:*"))
(allow network-outbound (remote ip "localhost:*"))
'''


def required():
    return {"Rust 工具与标准库", "Cargo 依赖源码", "V8 静态库", "CLT 与 SDK 编译链接",
            "Node 与 Playwright", "本轮 Chromium", "隔离环境全面测试"}


def policy(root, scratch):
    python = Path(sys.executable).resolve()
    prefix = Path(sys.base_prefix).resolve()
    allowed = [("literal", python), ("subpath", prefix / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}")]
    if "Python3.framework" in prefix.parts or "Python.framework" in prefix.parts:
        allowed.append(("subpath", prefix))
    denied = [("literal", scratch / "denied")]
    for item in ("node_modules", ".work/cargo/registry", ".work/cargo/.rusty_v8", ".work/rustup",
                 ".work/ms-playwright", ".work/node_modules", ".work/media", ".work/vision"):
        denied.append(("subpath", root / item))
    selected = profiles.active(root)[:20]
    for item in (root / ".work/environments").glob("*"):
        if item.name != selected:
            denied.append(("subpath", item))
    # Sandbox parameters avoid interpolating paths into the policy.
    params = ["-D", f"REPO={root}"]
    rules = BASE
    for action, paths in (("allow", allowed), ("deny", denied)):
        for kind, path in paths:
            key = "P" + str(len(params))
            params.extend(("-D", f"{key}={path}"))
            rules += f'({action} file-read-data process-exec ({kind} (param "{key}")))\n'
    return [SANDBOX, *params, "-p", rules]


def control(test):
    try:
        Path(test).read_bytes()
    except PermissionError:
        pass
    else:
        raise ValueError("隔离未生效，仍能读取对照文件")
    for path in ("/Library/Developer/CommandLineTools/usr/bin/clang",
                 "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk/SDKSettings.json"):
        try:
            with open(path, "rb"):
                raise ValueError(f"隔离未生效，仍能读取 {path}")
        except (PermissionError, FileNotFoundError):
            pass
    for cmd in ("xcrun", "clang", "ld", "git"):
        try:
            subprocess.run(["/usr/bin/" + cmd, "--version"], capture_output=True)
        except (PermissionError, FileNotFoundError):
            continue
        raise ValueError("隔离未生效，仍能执行系统开发工具 " + cmd)


def check_bindings(root, env, paths):
    """Check the tools' own resolution, including Cargo overrides outside CARGO_HOME."""
    from .environment import probe
    for name in (*TOOL_DIRS["CLOUD_DRIVE_RUST_BIN"], "node"):
        program_path(env, name)
    for name in ("cargo-clippy", "cargo-fmt"):
        if (Path(env["CARGO_HOME"]) / "bin" / name).exists():
            raise ValueError("独立 Cargo 目录中有额外的 " + name)
    if probe(root, env, "rustc", "--print", "sysroot") != str(paths["rust"]):
        raise ValueError("Rust 标准库未从所选环境加载")
    if Path(env["RUSTY_V8_ARCHIVE"]).parent != paths["v8"]:
        raise ValueError("V8 未从所选环境加载")
    metadata = probe(root, env, "cargo", "metadata", "--format-version", "1", "--locked", "--offline")
    if not metadata:
        raise ValueError("无法确认 Cargo 依赖的实际来源")
    manifests = [Path(p["manifest_path"]) for p in json.loads(metadata)["packages"]]
    if len(manifests) < 2 or any(p != root / "Cargo.toml" and paths["cargo"] not in p.parents for p in manifests):
        raise ValueError("Cargo 使用了所选环境以外的依赖源码")
    # apple_tools.check has already compiled and linked with the selected sysroots.
    return ["Rust 工具与标准库", "Cargo 依赖源码", "CLT 与 SDK 编译链接", "Node 与 Playwright"]


def v8_reads(build, selected):
    # Cargo saves the locked V8 build script's stdout. It prints this line
    # only after opening the archive and reading its gzip header.
    paths = set()
    for pattern in ("v8-*/output", "v8/*/run/stdout"):
        for log in build.glob(pattern):
            for line in log.read_text(encoding="utf-8").splitlines():
                if line.startswith("Detected GZIP archive: "):
                    paths.add(Path(line.removeprefix("Detected GZIP archive: ")))
    return bool(paths) and all(path.parent == selected and path.name.endswith(".a.gz") for path in paths)


def isolation(root, scratch):
    if not Path(SANDBOX).is_file():
        raise ValueError("本机缺少 sandbox-exec，无法执行 macOS 读取审计")
    denied = scratch / "denied"
    denied.write_bytes(b"control")
    (scratch / "python3").symlink_to(sys.executable)
    env = dict(PATH=str(scratch) + ":/usr/bin:/bin:/usr/sbin:/sbin", HOME=str(scratch),
               CFFIXED_USER_HOME=str(scratch), TMPDIR=str(scratch), TEMP=str(scratch), TMP=str(scratch),
               LANG="en_US.UTF-8", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    for name in ("CLOUD_DRIVE_TEST_EVENTS", "CLOUD_DRIVE_TEST_STOP"):
        if name in os.environ:
            env[name] = os.environ[name]
    prefix = policy(root, scratch)
    check = [sys.executable, "-B", "-S", "-c",
             "import sys; from tools.repository.macos_audit import control; control(sys.argv[1])", str(denied)]
    if subprocess.run([*prefix, *check], env=env, cwd=root).returncode:
        raise ValueError("macOS 读取隔离对照失败，请检查 sandbox-exec 权限和 Python 安装")
    print("读取隔离对照通过 · 已限制系统开发工具与外部依赖读取", flush=True)
    return prefix, env


def run(root, scratch, command, summary):
    prefix, env = isolation(root, scratch)
    summary["controls"] = 1
    status = subprocess.run([*prefix, *command], env=env, cwd=root, start_new_session=True).returncode
    if status:
        return status
    print("正在核对读取审计证据", flush=True)
    result = load(scratch / "result.json", {})
    covered = set(result.get("bindings", []))
    if result.get("scope") == profiles.FULL and result.get("status") == 0:
        covered.add("隔离环境全面测试")
        key = result.get("sources", {}).get("v8")
        if key and v8_reads(root / ".work/target/release/build", packages.deployment(root, key) / "v8"):
            covered.add("V8 静态库")
        scripts = {m.id for m in suites.preset(True, "all", True) if "browser" in m.resources}
        passed = {row["id"] for row in result.get("modules", []) if row["status"] == "passed"}
        if result.get("browser_session") and scripts <= passed:
            covered.add("本轮 Chromium")
    summary.update(covered=sorted(covered), missing=sorted(required() - covered))
    if summary["missing"]:
        summary["status"] = "incomplete"
        raise ValueError("缺少来自所选包的实际读取记录 · " + "、".join(summary["missing"]))
    summary["status"] = "passed"
    return 0
