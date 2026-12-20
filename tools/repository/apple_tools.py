"""The command-line tools needed by this project. No installer or global selection."""
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile

from . import packages
from .paths import directory, program_path, validate


DEFAULT = Path("/Library/Developer/CommandLineTools")
TOOLS = ("clang", "ar", "as", "libtool", "ld", "strip", "dsymutil", "lipo", "llvm-nm",
         "llvm-objdump", "llvm-otool", "install_name_tool", "codesign_allocate", "gnumake", "git")
LIBRARIES = ("libLTO.dylib", "libclang.dylib", "libtapi.dylib", "libcodedirectory.dylib",
             "libswiftDemangle.dylib")
# Store plain files. The ZIP deduplicates aliases while preserving argv[0] on launch.
ALIASES = {"cc": "clang", "c++": "clang", "clang++": "clang", "ranlib": "libtool",
           "nm": "llvm-nm", "otool": "llvm-otool", "objdump": "llvm-objdump",
           "make": "gnumake", "git-upload-pack": "git", "git-receive-pack": "git",
           "git-upload-archive": "git"}


def _probe(env, *cmd, data=None):
    result = subprocess.run(cmd, cwd=env["TMPDIR"], env=env, capture_output=True, input=data)
    if result.returncode:
        error = result.stderr.decode("utf-8", "replace").strip()
        raise ValueError(f"macOS 原生工具检查失败 · {Path(cmd[0]).name} · {error[-1800:]}")
    return (result.stdout + result.stderr).decode("utf-8", "replace").strip()


def _required(path, executable=False):
    if not validate(path, False) or (executable and not os.access(path, os.X_OK)):
        raise ValueError(f"CLT 缺少可用文件 {path}，请重新提取或更换来源")
    return path


def _copy(path, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(_required(path), target)


def _headers(src, dst):
    if not validate(src, True):
        raise ValueError(f"缺少 Clang 内置头文件 {src}")
    for entry in src.iterdir():
        if entry.is_dir():
            packages.check_resource_dirs((dst.name, entry.name), entry)
            _headers(entry, dst / entry.name)
        elif not entry.name.startswith("."):
            _copy(entry, dst / entry.name)


def collect(dest, source, env):
    """Project-specific C/C++ toolchain and local Git for repository tests."""
    source = source or DEFAULT
    if not validate(source, True):
        raise ValueError("未找到独立 CLT，请用 --input clt=CommandLineTools目录 指定来源")
    tools = directory(source, "usr", "bin")
    libs = directory(source, "usr", "lib")
    clang = _required(tools / "clang", True)
    version = re.search(r"Apple clang version ([0-9.]+)", _probe(env, clang, "--version"))
    resources = Path(_probe(env, clang, "-print-resource-dir"))
    if (not version or resources.parent != libs / "clang"
            or not re.fullmatch(r"\d+(?:\.\d+)*", resources.name)):
        raise ValueError("不支持的 Apple Clang 目录结构，请检查 CLT 安装")
    directory(libs, "clang", resources.name, "lib", "darwin")
    bin_out = dest / "usr/bin"
    for name in TOOLS:
        _copy(tools / name, bin_out / name)
    for alias, original in ALIASES.items():
        _copy(bin_out / original, bin_out / alias)
    for name in LIBRARIES:
        _copy(libs / name, dest / "usr/lib" / name)
    clang_out = dest / "usr/lib/clang" / resources.name
    _headers(resources / "include", clang_out / "include")
    runtime = Path("lib/darwin/libclang_rt.osx.a")
    _copy(resources / runtime, clang_out / runtime)
    return {"version": version[1], "resources": resources.name}


def bind_tools(base, env, target):
    tools = directory(base, "usr", "bin")
    libs = directory(base, "usr", "lib")
    for name in (*TOOLS, *ALIASES):
        _required(tools / name, True)
    for name in LIBRARIES:
        _required(libs / name)
    triple = target.replace("-", "_")
    for key in ("CC", "CXX", "AR", "RANLIB", "CFLAGS", "CXXFLAGS", "ARFLAGS", "LDFLAGS",
                "CXXSTDLIB", "BINDGEN_EXTRA_CLANG_ARGS"):
        for variant in (key, "TARGET_" + key, "HOST_" + key, key + "_" + triple, key + "_" + target):
            env.pop(variant, None)
    for key in ("CPATH", "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH", "LIBRARY_PATH", "COMPILER_PATH",
                "TOOLCHAINS", "GCC_EXEC_PREFIX", "CCC_OVERRIDE_OPTIONS", "RUSTFLAGS",
                "CARGO_ENCODED_RUSTFLAGS", "CARGO_BUILD_RUSTFLAGS", f"CARGO_TARGET_{triple.upper()}_RUSTFLAGS"):
        env.pop(key, None)
    env.update(PATH=str(tools) + os.pathsep + env["PATH"], DEVELOPER_DIR=str(base),
               CC=str(tools / "clang"), CXX=str(tools / "clang++"), AR=str(tools / "ar"),
               RANLIB=str(tools / "ranlib"), LD=str(tools / "ld"), NM=str(tools / "nm"),
               LIBCLANG_PATH=str(libs), CLANG_PATH=str(tools / "clang"),
               GIT_EXEC_PATH=str(tools), GIT_TEMPLATE_DIR="", GIT_CONFIG_NOSYSTEM="1")
    env[f"CARGO_TARGET_{triple.upper()}_LINKER"] = env["CC"]


def bind(paths, env, target, *, build=True):
    from . import apple_sdk

    if build or "macos-sdk" in paths:
        if "macos-sdk" in paths:
            sdk = directory(paths["macos-sdk"], "MacOSX.sdk")
            version = apple_sdk.version(sdk)
        else:
            # Resolve a selected system SDK before redirecting DEVELOPER_DIR.
            system = dict(env, xcrun_nocache="1")
            sdk = Path(_probe(system, "/usr/bin/xcrun", "--sdk", "macosx", "--show-sdk-path"))
            version = _probe(system, "/usr/bin/xcrun", "--sdk", "macosx", "--show-sdk-version")
        env.update(SDKROOT=str(sdk), CLOUD_DRIVE_SDK_VERSION=version)
        print(f"macOS SDK {version} · {sdk}", flush=True)
    if "clt" in paths:
        bind_tools(paths["clt"], env, target)
    if build and not env.get("MACOSX_DEPLOYMENT_TARGET"):
        # cc-rs otherwise asks the host xcrun, even with SDKROOT already set.
        value = _probe(env, program_path(env, "rustc"), "--print", "deployment-target")
        match = re.fullmatch(r"MACOSX_DEPLOYMENT_TARGET=(\d+(?:\.\d+){1,2})", value)
        if not match:
            raise ValueError("无法从所选 Rust 确认 macOS 部署目标")
        env["MACOSX_DEPLOYMENT_TARGET"] = match[1]


def check(env, paths):
    """Link C++ against libc++, a C header, and an SDK framework before cleanup."""
    sdk = env["SDKROOT"]
    compiler = env.get("CXX") or program_path(env, "c++")
    source = (b"#include <vector>\n#include <CoreFoundation/CoreFoundation.h>\n"
              b"int main() { return std::vector<int>{int(CFGetTypeID(kCFNull))}.front(); }\n")
    with tempfile.TemporaryDirectory(dir=env["TMPDIR"], prefix="native-") as scratch:
        cmd = [compiler, "-v", "-x", "c++", "-std=c++17", "-", "-framework", "CoreFoundation",
               "-o", str(Path(scratch) / "probe")]
        trace = _probe(env, *cmd, data=source)
    # A path in a warning or a header search list is not proof of a selected sysroot.
    commands = [shlex.split(line) for line in trace.splitlines()
                if " -isysroot " in line or " -syslibroot " in line]

    def programs(flag):
        return {args[0] for args in commands if (flag, sdk) in zip(args, args[1:])}

    linkers = programs("-syslibroot")
    if not programs("-isysroot") or not linkers:
        raise ValueError("未能确认编译器使用所选 macOS SDK，已停止")
    if "clt" in paths:
        linker = str(paths["clt"] / "usr/bin/ld")
        if linkers != {linker}:
            raise ValueError(f"编译器未使用包内链接器 {linker}，已停止")
        print(f"Apple Clang 编译与链接通过 · {compiler} · {linker}", flush=True)
