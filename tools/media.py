#!/usr/bin/env python3
"""Install pinned video tools or build the optional speech helper."""
import argparse
from http.client import HTTPException
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import build_opener
from zipfile import BadZipFile, ZipFile

sys.dont_write_bytecode = True
if __package__:
    from .rclone import ROOT, ReleaseRedirect, digest, regular, verify
    from .repository.paths import directory, program_path
else:
    from rclone import ROOT, ReleaseRedirect, digest, regular, verify
    from repository.paths import directory, program_path


VERSION = "8.1.3-2"
WHISPER = "1.9.6"
SOURCE_URL = f"https://codeload.github.com/ggml-org/whisper.cpp/tar.gz/refs/tags/v{WHISPER}"
SOURCE_SHA = "7ab15dc88022d2425ad94dcffd8abbf1b6d7018089b4e48d6b40780738e0b445"
# SHA-256 of portable archives from the published GitHub release asset digests.
RELEASE = f"https://github.com/jellyfin/jellyfin-ffmpeg/releases/download/v{VERSION}"
ARCHIVES = {
    "linux64": "1df84d04c4322902dba81c290508cdf3d89524d210b9fe03154bea6c4e3bfbb6",
    "linuxarm64": "6522585818059cc886363fb1dee86ac9b8579fec3b914337fb92974ef9eb9884",
    "mac64": "d394180f1155f84857544a48a99869f5741ccc50c5a1f73d2797429a2b326448",
    "macarm64": "d898cc819e7c4e9219d6410ddbdaada0838f14bec6ff89e283639915394cb43f",
    "win64": "b65dd5011a80b5abec08bd559489cf188217238c8e38b5bf553504c974f5694d",
    "winarm64": "e1e0373cb989440590ce2d124f40988e3165ed338971ae14a97476cd61284785",
}


def package():
    system = {"Darwin": "mac", "Windows": "win", "Linux": "linux"}.get(platform.system(), "")
    cpu = platform.machine().lower()
    arch = {"arm64": "arm64", "aarch64": "arm64", "amd64": "64", "x86_64": "64"}.get(cpu, "")
    if system + arch not in ARCHIVES:
        raise ValueError("此平台请自行准备带 fd 协议的 FFmpeg 和 FFprobe")
    suffix = "clang-gpl.zip" if system == "win" else "gpl.tar.xz"
    filename = f"jellyfin-ffmpeg_{VERSION}_portable_{system}{arch}-{suffix}"
    return filename, ARCHIVES[system + arch]


def fetch(target, url, expected, local):
    if local:
        if not regular(local):
            raise ValueError(f"找不到指定文件 {local}")
        stream = local.open("rb")
    else:
        print(f"正在获取 {url}", flush=True)
        stream = build_opener(ReleaseRedirect()).open(url, timeout=90)
    with stream, target.open("xb") as dst:
        if digest(stream, dst) != expected:
            raise ValueError(f"{target.name} 的 SHA-256 不匹配，原文件未更改")


def helper_folder(base):
    if not base.is_absolute() or ".." in base.parts:
        raise ValueError("请指定不含上级跳转的程序目录绝对路径")
    for path in reversed(base.parents):
        regular(path, True)
    if not regular(base, True) and base != ROOT / "dist":
        raise ValueError("请指定已存在的网盘程序目录")
    return directory(base, "helpers")


def speech_cmake(env):
    """Prefer PATH, then Visual Studio's CMake even outside a developer prompt."""
    try:
        return program_path(env, "cmake")
    except FileNotFoundError:
        pass
    if platform.system() != "Windows":
        raise ValueError("构建语音工具需要 CMake 和 C++ 编译器，请安装 CMake 并确认可从 PATH 运行")
    vs = Path(env.get("VSINSTALLDIR", ""))
    vc = Path(env.get("VCTOOLSINSTALLDIR", ""))
    if not vs.is_absolute() and vc.is_absolute() and vc.parts[-4:-1] == ("VC", "Tools", "MSVC"):
        vs = vc.parents[3]
    if not vs.is_absolute():
        base = Path(env.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        query = base / "Microsoft Visual Studio/Installer/vswhere.exe"
        if query.is_absolute() and regular(query):
            result = subprocess.run([query, "-latest", "-products", "*", "-requires",
                                     "Microsoft.VisualStudio.Component.VC.CMake.Project",
                                     "-property", "installationPath", "-utf8"], env=env, capture_output=True)
            if not result.returncode:
                vs = Path(result.stdout.decode("utf-8-sig").strip())
    cmake = vs / "Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin/cmake.exe"
    if cmake.is_absolute() and regular(cmake) and os.access(cmake, os.X_OK):
        return str(cmake)
    raise ValueError("未找到 CMake。请在 Visual Studio Installer 中检查「用于 Windows 的 C++ CMake 工具」，"
                     "或将 CMake 加入 PATH 后重新启动仓库工具")


def compile_speech(staged, exe, args):
    cmake = speech_cmake(os.environ)
    print(f"构建语音工具 · CMake · {cmake}", flush=True)
    archive = staged / "whisper.tar.gz"
    fetch(archive, SOURCE_URL, SOURCE_SHA, args.from_archive)
    source = staged / f"whisper.cpp-{WHISPER}"
    with tarfile.open(archive) as bundle:
        for member in bundle:
            if not member.isfile():
                continue
            path = staged / member.name
            if source not in path.parents or ".." in path.parts:
                raise ValueError("源码包路径异常")
            path.parent.mkdir(exist_ok=True, parents=True)
            with bundle.extractfile(member) as src, path.open("xb") as dst:
                shutil.copyfileobj(src, dst)
    # Keep generated files, compiler caches and git discovery inside staging.
    env = os.environ.copy()
    for key in ("GIT_CEILING_DIRECTORIES", "CLANG_MODULE_CACHE_PATH", "XDG_CACHE_HOME",
                "HOME", "TMPDIR", "TMP", "TEMP"):
        env[key] = str(staged)
    build = staged / "build"
    subprocess.run([cmake, "-S", source, "-B", build, "-DCMAKE_BUILD_TYPE=Release",
                    "-DBUILD_SHARED_LIBS=OFF", "-DGGML_NATIVE=OFF", "-DGGML_CCACHE=OFF",
                    "-DGGML_METAL=OFF", "-DGGML_OPENMP=OFF", "-DWHISPER_BUILD_TESTS=OFF",
                    "-DWHISPER_BUILD_SERVER=OFF"], cwd=staged, env=env, check=True)
    subprocess.run([cmake, "--build", build, "--config", "Release", "--parallel", "3",
                    "--target", "whisper-cli"], cwd=staged, env=env, check=True)
    binary = build / "bin" / "Release" / exe.name
    if not binary.is_file():
        binary = build / "bin" / exe.name
    os.replace(binary, staged / exe.name)


def extract_video(staged, pairs, args):
    name, expected = package()
    archive = staged / name
    fetch(archive, f"{RELEASE}/{name}", expected, args.from_archive)
    with (ZipFile(archive) if name.endswith(".zip") else tarfile.open(archive)) as bundle:
        for exe, _ in pairs:
            src = (bundle.open(exe.name) if isinstance(bundle, ZipFile)
                   else bundle.extractfile(exe.name))
            with src, (staged / exe.name).open("xb") as dst:
                digest(src, dst)


def install(base, args):
    folder = helper_folder(base)
    expected = SOURCE_SHA if args.speech else package()[1]
    tools = ("whisper-cli",) if args.speech else ("ffmpeg", "ffprobe")
    pairs = [(folder / (tool + (".exe" if os.name == "nt" else "")), folder / (tool + ".sha256"))
             for tool in tools]
    if all(verify(exe, record, expected) for exe, record in pairs):
        return
    if args.check:
        raise ValueError(f"{folder} 中的 {', '.join(tools)} 或校验记录缺失、版本不符或损坏，请重新安装")
    for exe, record in pairs:
        regular(exe)
        regular(record)
    folder.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=folder, prefix=".media-") as scratch:
        staged = Path(scratch)
        if args.speech:
            compile_speech(staged, pairs[0][0], args)
        else:
            extract_video(staged, pairs, args)
        for exe, record in pairs:
            (staged / exe.name).chmod(0o755)
            with (staged / exe.name).open("rb") as src:
                checksum = digest(src)
            (staged / record.name).write_bytes(f"{expected} {checksum}\n".encode())
        for exe, record in pairs:
            os.replace(staged / exe.name, exe)
            os.replace(staged / record.name, record)
            if not verify(exe, record, expected):
                raise ValueError("工具校验失败，请重新安装")


def run():
    parser = argparse.ArgumentParser(description="安装固定版本 FFmpeg、FFprobe，或单独构建语音工具")
    parser.add_argument("--directory", type=Path, default=ROOT / "dist", help="网盘程序所在目录，默认 dist")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--check", action="store_true", help="只校验，不下载、不修改")
    choice.add_argument("--from-archive", type=Path, help="从已有的固定版本安装包离线安装")
    parser.add_argument("--speech", action="store_true", help="仅处理 whisper-cli。编译需要 CMake 与 C++ 编译器，语音模型另行下载")
    args = parser.parse_args()
    base = args.directory.absolute()
    install(base, args)
    name = f"语音工具 · {WHISPER}" if args.speech else f"视频工具 · {VERSION}"
    print(f"校验通过 · {name} · {base / 'helpers'}")


if __name__ == "__main__":
    try:
        run()
    except (OSError, ValueError, HTTPException, KeyError, BadZipFile, tarfile.TarError, subprocess.CalledProcessError) as problem:
        sys.exit(f"未完成，{problem}")
