"""Trace a Linux full test. Native linkers, C/C++, Python and OS libraries stay on the host."""
import codecs
import os
import posixpath
import re
import shutil
import subprocess
import sys

from . import packages, profiles
from .paths import TOOL_DIRS, load


def required():
    return {"cargo build", "cargo test", "Rust 编译", "Rust 标准库", "Cargo 依赖源码",
            "V8 静态库", "Node 与 Playwright", "Chromium", "视觉样本和模型", "语音模型", "FFmpeg", "rclone"}


_EXEC = re.compile(r'(?:execve\(|execveat\([^,]+, )"((?:[^"\\]|\\.)*)", \["(?:[^"\\]|\\.)*"(.*)\)\s+= 0$')
_OPEN = re.compile(r'\)\s+= \d+<(.+)>$')
_THREAD = re.compile(r'\bCLONE_THREAD\b.*\s+= (\d+)$')
_TRUNCATED = "strace 跟踪记录不完整，请检查可用空间和子进程跟踪权限后重新运行全面测试"


def _path(value):
    # strace escapes non-ASCII path bytes as octal. Never print the original
    # trace line, which may include unrelated arguments or temporary paths.
    return posixpath.normpath(os.fsdecode(codecs.escape_decode(value.encode())[0]))


def _events(log):
    """-z emits complete successful calls. -y supplies the resolved path even for relative openat."""
    leader = None
    finished = False
    if not log.is_file():
        raise ValueError(_TRUNCATED)
    with log.open(encoding="utf-8") as stream:
        for line in stream:
            pid, _, call = line.rstrip("\n").partition(" ")
            call = call.lstrip()
            if not pid.isdecimal() or not line.endswith("\n"):
                raise ValueError(_TRUNCATED)
            if call.startswith("+++ "):
                if pid == leader:
                    finished = call == "+++ exited with 0 +++"
                yield pid, "exit", "", ""
            elif call.startswith(("clone(", "clone3(")):
                match = _THREAD.search(call)
                if match:
                    yield pid, "thread", match[1], ""
            elif call.startswith("execve"):
                match = _EXEC.fullmatch(call)
                if not match or not match[1]:
                    raise ValueError(_TRUNCATED)
                leader = leader or pid
                yield pid, "exec", _path(match[1]), match[2]
            elif call.startswith(("open(", "openat(", "openat2(")):
                if re.search(r"\bO_(WRONLY|PATH|DIRECTORY)\b", call):
                    continue
                match = _OPEN.search(call)
                if not match:
                    raise ValueError(_TRUNCATED)
                yield pid, "open", _path(match[1]), ""
            else:
                raise ValueError(_TRUNCATED)
    if not finished:
        raise ValueError(_TRUNCATED)


def _audit(root, log, record, summary):
    sources, tools = record.get("sources"), record.get("tools")
    session, suite = record.get("browser_session"), record.get("suite_session")
    if (not isinstance(sources, dict) or set(sources) != set(profiles.BASE_COMPONENTS)
            or any(value != sources["rust"] for value in sources.values())
            or not isinstance(tools, dict) or not isinstance(tools.get("browser_revision"), str)
            or not re.fullmatch(r"[0-9]{1,12}", tools["browser_revision"])
            or not isinstance(suite, str) or not re.fullmatch(r"suite-[a-zA-Z0-9_-]+", suite)
            or not isinstance(session, str) or not re.fullmatch("browser-[0-9a-f]{16}", session)):
        raise ValueError("无法核对本轮环境、测试材料或 Chromium 运行目录，请重新运行全面测试")
    folder = packages.deployment(root, sources["rust"])
    modules = packages.component_path(folder, "playwright").as_posix() + "/"
    base = folder.as_posix() + "/"
    root = root.as_posix() + "/"
    work = root + ".work/"
    shell = work + "tmp/" + session + "/chromium_headless_shell-" + tools["browser_revision"] + "/"
    assets = work + "tmp/" + suite + "/"
    helpers = assets + "helpers/"
    vision = {assets + name for name in ("astronaut.png", "chelsea.png", "models/clip.onnx",
                                          "models/face_recognition_model-shard1")}
    pinned = {tool: base + "rust/bin/" + tool for tool in TOOL_DIRS["CLOUD_DRIVE_RUST_BIN"]}
    pinned["node"] = base + "node/bin/node"
    seen, processes = set(), {}

    def outside(name):
        raise ValueError(f"读取审计发现所选环境之外的依赖 · {name}，请检查本机配置并重新运行全面测试")

    for pid, kind, path, args in _events(log):
        if kind == "exit":
            processes.pop(pid, None)
            continue
        if kind == "thread":
            if pid in processes:
                processes[path] = processes[pid]
            continue
        name = path.rsplit("/", 1)[-1]
        local = path[len(work):] if path.startswith(work) else ""
        # tests/repo_check.py runs one shell stub to check the dev wrapper.
        stub = re.fullmatch(r"repo-check-[a-z0-9_]{8}/\.cargo/bin/cargo", local)
        if kind == "exec":
            processes.pop(pid, None)
            if stub:
                continue
            if name in pinned and path != pinned[name]:
                outside(name)
            if name in ("rustup", "npm", "npx", "nodejs", "chromium", "chromium-browser", "chrome"):
                outside(name)
            if name in ("ffmpeg", "ffprobe", "whisper-cli", "rclone"):
                if not path.startswith((helpers, work + "tmp/t-")):
                    outside(name)
                if path == helpers + "ffmpeg":
                    seen.add("FFmpeg")
                if name == "rclone" and path.startswith(work + "tmp/t-"):
                    seen.add("rclone")
            if name in ("chrome-headless-shell", "headless_shell"):
                if not path.startswith(shell):
                    outside("Chromium")
            if name == "rustc" and ', "--crate-name", "cloud_drive"' in args:
                seen.add("Rust 编译")
            processes[pid] = (path, args.split('"', 2)[1] if '"' in args else "", set())
            continue
        # Only Python checks the disposable deployment and synthetic fixtures.
        # Never let an outside compiler or Node borrow their paths.
        fixture = local.startswith(("tmp/deploy-", "pending/")) or re.match(
            r"(repo-check-|tmp|report-)[a-z0-9_]{8}/", local)
        if stub or (fixture and pid in processes and posixpath.basename(processes[pid][0]).startswith("python")):
            continue
        if not path.startswith((base, work + "target/", shell)):
            if path.startswith((work + "environments/", work + "media/", work + "vision/", root + "models/")):
                outside("其他环境或本机资源")
            if (name.endswith((".rlib", ".rmeta", ".crate")) or name.startswith("librustc_driver")
                    or "librusty_v8" in name or name == "Cargo.toml" and not path.startswith(root)
                    or name.endswith(".rs") and not path.startswith((root + "src/", work + "tmp/"))
                    and path != root + "build.rs"
                    or any(part in path for part in ("/.rustup/", "/.cargo/", "/rustlib/", "/.rusty_v8/",
                                                     "/cargo/registry/", "/cargo/git/"))):
                outside("Rust / Cargo / V8")
            if (name.startswith("libnode.") or any(part in path for part in
                    ("/node_modules/", "/playwright/", "/playwright-core/", "/ms-playwright/", "/chromium_headless_shell-"))):
                outside("Node / Playwright / Chromium")
        # Require the actual consumer, not the Python checksum pass over all package files.
        if pid not in processes:
            continue
        image, action, inputs = processes[pid]
        tool = image.rsplit("/", 1)[-1]
        if tool == "cargo" and action in ("build", "test"):
            if path in (root + "Cargo.toml", root + "Cargo.lock"):
                inputs.add(name)
                if len(inputs) == 2:
                    seen.add("cargo " + action)
        if tool in ("rustc", "clippy-driver") and path.startswith(base + "cargo/") and name.endswith(".rs"):
            seen.add("Cargo 依赖源码")
        if tool in ("rustc", "ld", "ld.bfd", "ld.gold", "ld.lld", "rust-lld") and path.startswith(
                base + "rust/lib/rustlib/") and re.fullmatch(r"libstd-[a-f0-9]+\.rlib", name):
            seen.add("Rust 标准库")
        if (image.startswith((work + "target/release/build/v8-", work + "target/release/build/v8/"))
                and tool in ("build-script-build", "build_script_build")
                and path.startswith(base + "v8/") and name.endswith(".a.gz")):
            seen.add("V8 静态库")
        if tool == "node" and action.startswith("tests/"):
            if path == modules + "playwright/index.js":
                inputs.add("playwright")
            if path.startswith(modules + "playwright-core/") and name.endswith(".js"):
                inputs.add("playwright-core")
            if {"playwright", "playwright-core"} <= inputs:
                seen.add("Node 与 Playwright")
            if action == "tests/vision.cjs" and path in vision:
                inputs.add(path)
                if vision <= inputs:
                    seen.add("视觉样本和模型")
        if image == helpers + "whisper-cli" and path == helpers + "ggml-base.bin":
            seen.add("语音模型")
        if (tool in ("headless_shell", "chrome-headless-shell") and name == "icudtl.dat"
                and path == image.rsplit("/", 1)[0] + "/" + name):
            seen.add("Chromium")
    summary.update(covered=sorted(seen), missing=sorted(required() - seen))
    if summary["missing"]:
        summary["status"] = "incomplete"
        raise ValueError("缺少来自所选包的实际读取记录 · " + "、".join(summary["missing"]) + "，请重新运行全面测试")
    summary["status"] = "passed"


def run(root, scratch, command, summary):
    tracer = shutil.which("strace", path="/usr/bin:/bin")
    if not tracer:
        raise ValueError("Linux 全面测试需要 strace，请先安装到系统工具目录后重试")
    env = {key: os.environ[key] for key in ("CLOUD_DRIVE_TEST_EVENTS", "CLOUD_DRIVE_TEST_STOP") if key in os.environ}
    env.update(PATH="/usr/bin:/bin", HOME=str(scratch), TMPDIR=str(scratch), LANG="C.UTF-8",
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", CARGO_NET_OFFLINE="true")
    # The before/after source fingerprints use Git if it is available. Expose
    # the parent's specific Git without restoring its entire developer PATH.
    git = shutil.which("git")
    if git and git != shutil.which("git", path=env["PATH"]):
        (scratch / "git").symlink_to(os.path.abspath(git))
        env["PATH"] = str(scratch) + ":" + env["PATH"]
    log = scratch / "strace.log"

    def trace(cmd):
        # strace always prints complete file names. Bound argv strings separately.
        return subprocess.run([tracer, "-f", "-q", "-z", "-y", "-s", "64", "-e", "signal=none", "-e",
                               "trace=execve,execveat,clone,clone3,?open,openat,openat2", "-o", str(log), "--", *cmd],
                              cwd=root, env=env, start_new_session=True).returncode

    marker = scratch / "control"
    marker.write_bytes(b"ok")
    probe = ("import subprocess,sys;subprocess.run([sys.executable,'-I','-B','-c',"
             "'import sys;assert open(sys.argv[1], \"rb\").read() == b\"ok\"',sys.argv[1]],check=True)")
    try:
        hint = "strace 未能记录控制子进程的读取，请升级 strace 并检查当前环境允许跟踪自己的子进程后重试"
        if trace([sys.executable, "-I", "-B", "-c", probe, str(marker)]):
            raise ValueError(hint)
        leader, children, readers = None, set(), set()
        for pid, kind, path, _ in _events(log):
            if kind == "exec":
                leader = leader or pid
                if pid != leader:
                    children.add(pid)
            if kind == "open" and path == marker.as_posix():
                readers.add(pid)
        if not readers & children:
            raise ValueError(hint)
        summary["controls"] = 1
        print("读取审计对照通过 · 已确认 strace 可以记录子进程的文件读取", flush=True)
        log.unlink()
        code = trace(command)
        if code:
            return code
        print("正在核对读取审计证据", flush=True)
        _audit(root, log, load(scratch / "result.json", {}), summary)
        return 0
    finally:
        log.unlink(missing_ok=True)
