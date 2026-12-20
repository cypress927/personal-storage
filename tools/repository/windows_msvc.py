"""Collect x64 build files for the license holder's own build devices."""
from pathlib import Path
import re

from . import collect as materials, packages, windows_sdk
from .paths import directory, validate


ROOT = ("VC", "Tools", "MSVC")
BIN = windows_sdk.BIN
SUBTREES = (BIN, "include", "lib/x64")
# This directory precedes the SDK, Rust and Node in the child PATH.
OTHER_TOOLS = {"rc", "mt", "rustc", "rustdoc", "rustfmt", "cargo", "cargo-clippy",
               "cargo-fmt", "clippy-driver", "node", "git", "python", "python3"}
# Check the compiler passes and adjacent DLLs explicitly. A missing runtime
# could otherwise be satisfied by System32 or by a different developer shell.
REQUIRED = [f"{BIN}/{name}" for name in (
    "c1.dll", "c1xx.dll", "c2.dll", "math.dll", "msobj140.dll", "mspdbcore.dll",
    "mspdbsrv.exe", "ml64.exe", "msvcdis140.dll", "pgodb140.dll", "tbbmalloc.dll",
    "msvcp140.dll", "msvcp140_1.dll", "msvcp140_atomic_wait.dll",
    "vcruntime140.dll", "vcruntime140_1.dll",
)] + ["include/iostream", "lib/x64/libcpmt.lib", "lib/x64/libvcruntime.lib", "lib/x64/oldnames.lib"]
NOTICE = """MSVC x64 · 仅限授权的构建设备使用，请先核对适用的 Visual Studio 许可。
限许可允许的编译、构建、验证及构建过程中的测试。请勿公开、转交第三方或随应用分发。
保留微软及第三方声明。Windows SDK 另有许可。适用条款以实际产品和版本为准。
https://visualstudio.microsoft.com/license-terms/
https://visualstudio.microsoft.com/license-terms/vs2026-ga-community/
https://visualstudio.microsoft.com/license-terms/vs2026-ga-diagnostic-buildtools/
"""


def _language(tools):
    # The locale is installation-specific. Require a complete set in one locale.
    for locale in tools.iterdir():
        files = [locale / name for name in ("clui.dll", "linkui.dll", "cvtresui.dll")]
        if locale.name.isdecimal() and validate(locale, True) and all(validate(p, False) for p in files):
            return files
    raise ValueError("MSVC x64 缺少配套语言文件 clui.dll、linkui.dll 或 cvtresui.dll")


def _check(vc):
    if not re.fullmatch(r"14\.[0-9]+\.[0-9]+", vc.name) or not validate(vc, True):
        raise ValueError("请选择 MSVC 14.x.y 版本目录，例如 VC/Tools/MSVC/14.52.37025")
    names = [*windows_sdk.VC_FILES, *REQUIRED]
    windows_sdk.check_layout(vc, names, "MSVC x64")
    tools = vc / BIN
    for item in tools.iterdir():
        if item.suffix.lower() in (".exe", ".bat", ".com", ".cmd") and item.stem.lower() in OTHER_TOOLS:
            raise ValueError(f"MSVC 目录有与其他工具同名的程序 {item.name}")
    files = [vc / name for name in names] + _language(tools)
    for file in files:
        if not file.stat().st_size:
            raise ValueError(f"MSVC 文件为空 {file}")
        if file.suffix.lower() not in (".exe", ".dll"):
            continue
        # Read IMAGE_FILE_MACHINE_AMD64 without loading DLLs or running the input.
        with file.open("rb") as stream:
            header = stream.read(64)
            stream.seek(int.from_bytes(header[60:64], "little"))
            if header[:2] != b"MZ" or stream.read(6) != b"PE\0\0\x64\x86":
                raise ValueError(f"MSVC 的 {file.name} 不是有效的 x64 文件")
    return vc


def packaged_root(base):
    """Never use a machine-wide fallback or pick the newest of several roots."""
    if not validate(base, True):
        raise ValueError("缺少 msvc 组件目录")
    folder = directory(base, *ROOT)
    versions = list(folder.iterdir()) if folder.exists() else []
    if len(versions) != 1:
        raise ValueError("msvc 组件必须只包含一个工具组版本")
    return _check(versions[0])


def verify_package(base, info):
    vc = packaged_root(base)
    if info.get("version") != vc.name:
        raise ValueError("msvc 清单版本与实际工具组目录不一致")
    if not validate(base / "MSVC.txt", False) or not (base / "MSVC.txt").stat().st_size:
        raise ValueError("msvc 组件缺少使用说明 MSVC.txt")
    return vc


def _notices(vc, dest):
    for name in ("ThirdPartyNotices.txt", "Redist.txt", "LICENSE.txt"):
        if validate(vc / name, False):
            materials._copy(vc / name, dest / "Licenses" / name)
    # Only look outside an explicit version directory for the two known
    # notice names in a standard Visual Studio installation, never another VS.
    if tuple(p.lower() for p in vc.parts[-4:-1]) != ("vc", "tools", "msvc"):
        return
    vs = vc.parents[3]
    if vs == Path(vs.anchor) or not validate(vs, True):
        return
    directory(vs, *vc.parts[-4:-1])
    licenses = directory(vs, "Licenses")
    if licenses.exists():
        for locale in licenses.iterdir():
            if locale.name.isdecimal() and validate(locale, True):
                for name in ("ThirdPartyNotices.txt", "Redist.txt"):
                    if validate(locale / name, False):
                        materials._copy(locale / name, dest / "Licenses" / locale.name / name)


def collect(dest, source, env):
    print(NOTICE, flush=True)
    vc = windows_sdk.msvc_root(env) if source is None else Path(source).absolute()
    if (".." in vc.parts or dest.absolute().is_relative_to(vc)
            or not validate(dest, True) or any(dest.iterdir())):
        raise ValueError("请核对 MSVC 来源路径并使用空的暂存目录")
    _check(vc)
    _notices(vc, dest)
    (dest / "MSVC.txt").write_text(NOTICE, encoding="utf-8")
    target = dest.joinpath(*ROOT, vc.name)
    for subtree in SUBTREES:
        folder = directory(vc, *subtree.split("/"))
        for item in packages._tree(folder):
            relative = item.relative_to(vc)
            if any(part.startswith(".") for part in relative.parts):
                raise ValueError(f"MSVC 工具目录含隐藏文件，请先核对来源 {item}")
            materials._copy(item, target / relative)
    info = {"version": vc.name}
    verify_package(dest, info)
    return info
