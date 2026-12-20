"""Collect the pinned SDK and bind the chosen Windows x64 SDK and MSVC together."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

from . import collect as materials
from .paths import digest, directory, validate


# The NuGet servicing revision is not the version in Include, bin and Lib.
NUGET = "10.0.28000.3231"
VERSION = "10.0.28000.0"
LICENSE = ("https://download.microsoft.com/download/0/F/F/"
           "0FF2B061-47DD-4F55-89B6-FD1D8C44F14D/sdk_license.rtf")
SHA256 = {
    "sdk_license.rtf": "dd07eb178e00c6bba4148457fc00ff77cd4887eb521d504186fe59c9ec8bbe62",
    f"microsoft.windows.sdk.cpp.{NUGET}.nupkg":
        "bd4d044d4ebde9841fcb89572f803ecf617f13740c433a87a5c1bab6e275fece",
    f"microsoft.windows.sdk.cpp.x64.{NUGET}.nupkg":
        "283f33573d4a2208247400dec0a62b287d7f35777b4cd039ac09500ffc12b020",
}
LINKER = "CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER"
BIN = "bin/Hostx64/x64"
VC_FILES = [f"{BIN}/{name}.exe" for name in ("cl", "link", "lib", "cvtres")] + [
    "include/vector", "include/vcruntime.h", "lib/x64/libcmt.lib", "lib/x64/vcruntime.lib"]
SDK_FILES = [
    f"Include/{VERSION}/um/Windows.h", f"Include/{VERSION}/shared/sdkddkver.h",
    f"Include/{VERSION}/ucrt/stdio.h", f"Lib/{VERSION}/um/x64/kernel32.Lib",
    f"Lib/{VERSION}/ucrt/x64/ucrt.lib", f"Lib/{VERSION}/ucrt/x64/libucrt.lib",
] + [f"bin/{VERSION}/x64/{name}" for name in (
    "rc.exe", "rcdll.dll", "ServicingCommon.dll", "mt.exe", "midlrtmd.dll")]


def check_layout(base, files, label):
    for name in files:
        *parents, leaf = name.split("/")
        if not validate(directory(base, *parents) / leaf, False):
            raise ValueError(f"{label} 缺少 {name}，请检查来源或更换版本")


def metadata():
    return {"version": VERSION, "nuget": NUGET, "sha256": SHA256}


def verify_package(base, info):
    # Several servicing releases can use the same Include directory. Never
    # report a version just because the native paths happen to match.
    if any(info.get(key) != value for key, value in metadata().items()):
        raise ValueError(f"windows-sdk 版本或摘要清单不匹配，请使用 NuGet {NUGET} 的配套原包")
    check_layout(base, SDK_FILES, "所选 windows-sdk")
    for name, expected in SHA256.items():
        if digest(materials._file(base, "offline/" + name)) != expected:
            raise ValueError(f"windows-sdk 原始材料校验失败 {name}")


def _extract(archive, dest):
    # Only called after checking the fixed digest. Keep the complete original
    # beside its license. No MSBuild imports, NuGet hooks or setup programs.
    with zipfile.ZipFile(archive) as bundle:
        for item in bundle.infolist():
            if item.is_dir() or not item.filename.startswith("c/"):
                continue
            path = dest.joinpath(*materials._parts(item.filename[2:]))
            path.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(item) as src, path.open("xb") as output:
                shutil.copyfileobj(src, output)


def collect(dest, source, offline):
    if source is None and offline:
        raise materials.MissingResource(
            f"离线时请指定 --input windows-sdk=原包目录，需两份 {NUGET} .nupkg 和 sdk_license.rtf")
    if source is not None and not validate(source, True):
        raise ValueError("请指定含 Windows SDK 原包的目录")
    print(f"Windows SDK · NuGet {NUGET} · 请遵守 https://aka.ms/WinSDKLicenseURL ，仅供授权设备使用")
    for name, expected in SHA256.items():
        package = name.removesuffix(f".{NUGET}.nupkg")
        url = LICENSE if name == "sdk_license.rtf" else f"https://api.nuget.org/v3-flatcontainer/{package}/{NUGET}/{name}"
        local = materials._file(source, name) if source else None
        archive = materials._archive(dest, local, url, expected)
        if name.endswith(".nupkg"):
            # The x64 package contains c/{um,ucrt}/x64, without a Lib prefix.
            _extract(archive, dest / "Lib" / VERSION if ".x64." in name else dest)
    check_layout(dest, SDK_FILES, "Windows SDK")
    return metadata()


def msvc_root(env):
    """Respect a chosen VC toolset. In a plain shell consult the VS Installer."""
    chosen = env.get("VCTOOLSINSTALLDIR")
    if chosen:
        root = Path(chosen)
    else:
        base = Path(env.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        query = base / "Microsoft Visual Studio/Installer/vswhere.exe"
        if not query.is_absolute() or not validate(query, False):
            raise ValueError("找不到 vswhere，请安装 MSVC x64 生成工具或在 x64 开发者命令行中运行")
        result = subprocess.run([query, "-latest", "-products", "*", "-requires",
                                 "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                                 "-property", "installationPath", "-utf8"], env=env, capture_output=True)
        location = Path(result.stdout.decode("utf-8-sig").strip())
        if result.returncode or not location.is_absolute():
            raise ValueError("未找到本机 MSVC x64，Windows SDK 不含 C++ 编译器和链接器")
        vc = location / "VC"
        version = (vc / "Auxiliary/Build/Microsoft.VCToolsVersion.default.txt").read_text(
            encoding="utf-8-sig").strip()
        if not re.fullmatch(r"\d+\.\d+\.\d+", version):
            raise ValueError("无法确定本机 MSVC 默认版本，请使用 x64 开发者命令行")
        root = vc / "Tools/MSVC" / version
    if not root.is_absolute() or len(root.parents) < 3 or not re.fullmatch(r"\d+\.\d+\.\d+", root.name):
        raise ValueError("VCToolsInstallDir 无效，请重新选择 x64 MSVC 工具组")
    check_layout(root, VC_FILES, "MSVC x64")
    return root


def _kits_root(env):
    if env.get("WINDOWSSDKDIR"):
        return Path(env["WINDOWSSDKDIR"])
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows Kits\Installed Roots",
                                0, winreg.KEY_READ | winreg.KEY_WOW64_32KEY) as key:
                return Path(winreg.QueryValueEx(key, "KitsRoot10")[0])
        except FileNotFoundError:
            pass
    return Path(env.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Windows Kits/10"


def system_sdk(env):
    """Only resolve Kits for the explicit pairing of packaged MSVC and local SDK."""
    root = _kits_root(env)
    if not root.is_absolute() or not validate(root, True):
        raise ValueError("找不到本机 Windows SDK，请安装或选用 windows-sdk 资源包")
    selected = env.get("WINDOWSSDKVERSION", "").rstrip("\\/")
    pattern = r"10\.0\.\d{1,6}\.\d{1,6}"
    if selected and not re.fullmatch(pattern, selected):
        raise ValueError("WindowsSDKVersion 格式无效，请核对本机 SDK 设置")
    versions = [selected] if selected else sorted(
        (p.name for p in directory(root, "Include").glob("*") if re.fullmatch(pattern, p.name)),
        key=lambda name: tuple(map(int, name.split("."))), reverse=True)
    for version in versions:
        try:
            files = (name.replace(VERSION, version) for name in SDK_FILES)
            check_layout(root, files, f"本机 Windows SDK {version}")
        except ValueError:
            if selected:
                raise
        else:
            return root, version
    raise ValueError("未找到完整的本机 Windows SDK x64，请核对已安装版本或选用 windows-sdk 资源包")


def _without_host_tools(env):
    """Don't let an old developer shell supply a missing tool or adjacent DLL."""
    roots = {Path(env[key]) for key in ("WINDOWSSDKDIR", "WINDOWSSDKBINPATH", "WINDOWSSDKVERBINPATH",
                                        "UNIVERSALCRTSDKDIR", "VCTOOLSINSTALLDIR", "VCINSTALLDIR",
                                        "VSINSTALLDIR", "VCTOOLSREDISTDIR") if env.get(key)}
    for key in ("PROGRAMFILES(X86)", "PROGRAMFILES"):
        if env.get(key):
            roots.update(Path(env[key]) / name for name in ("Windows Kits", "Microsoft Visual Studio"))
    for entry in env["PATH"].split(os.pathsep):
        path = Path(os.path.normpath(entry.strip('"')))
        if path.is_absolute() and not any(path.is_relative_to(root) for root in roots):
            yield entry


def bind(sdk, env, msvc=None):
    if sdk is None:
        sdk, version = system_sdk(env)
        sdk_label = "本机 Windows SDK"
        env.pop("CLOUD_DRIVE_SDK_VERSION", None)
    else:
        check_layout(sdk, SDK_FILES, "所选 windows-sdk")
        version = VERSION
        sdk_label = f"包内 Windows SDK · NuGet {NUGET}"
        env["CLOUD_DRIVE_SDK_VERSION"] = NUGET
    if msvc is None:
        vc = msvc_root(env)
    else:
        from . import windows_msvc
        vc = windows_msvc.packaged_root(msvc)
    tools, native = vc / BIN, sdk / "bin" / version / "x64"
    inc, lib = sdk / "Include" / version, sdk / "Lib" / version
    inherited = list(_without_host_tools(env))
    # os.environ.copy() uppercases names on Windows. Clear target-specific
    # overrides too: cc-rs consults these before consulting CC/CXX and PATH.
    clear = {"CL", "_CL_", "LINK", "_LINK_", "CC_PREFER_CLANG_CL_OVER_MSVC", "EXTERNAL_INCLUDE",
             "RUSTFLAGS", "CARGO_BUILD_RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS",
             "CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_RUSTFLAGS", "VSINSTALLDIR", "VCTOOLSREDISTDIR",
             "DEVENVDIR", "VCTARGETSPATH", "VSAPPIDDIR", "__VSCMD_PREINIT_PATH"}
    for key in ("CC", "CXX", "AR", "CFLAGS", "CXXFLAGS", "ARFLAGS", "LDFLAGS"):
        clear.update((key, "TARGET_" + key, "HOST_" + key, key + "_X86_64_PC_WINDOWS_MSVC",
                      key + "_X86_64-PC-WINDOWS-MSVC"))
    for key in list(env):
        if key.upper() in clear or key.upper().startswith("WINDOWSSDK"):
            del env[key]

    def paths(*items):
        return os.pathsep.join(map(str, items))

    # VCINSTALLDIR and a matching architecture keep find-msvc-tools on the
    # developer-shell path instead of discovering another UCRT in the registry.
    env.update(
        PATH=paths(tools, native, *inherited), VCINSTALLDIR=str(vc.parents[2]) + "\\",
        VCTOOLSINSTALLDIR=str(vc) + "\\", VCTOOLSVERSION=vc.name,
        VSCMD_ARG_TGT_ARCH="x64", VSCMD_ARG_HOST_ARCH="x64",
        INCLUDE=paths(vc / "include", *(inc / name for name in ("ucrt", "um", "shared", "winrt", "cppwinrt"))),
        LIB=paths(vc / "lib/x64", lib / "ucrt/x64", lib / "um/x64"),
        LIBPATH=paths(vc / "lib/x64", sdk / "UnionMetadata" / version, sdk / "References" / version),
        WINDOWSSDKDIR=str(sdk) + "\\", WINDOWSSDKVERSION=version + "\\", WINDOWSSDKLIBVERSION=version + "\\",
        WINDOWSSDKBINPATH=str(sdk / "bin") + "\\", WINDOWSSDKVERBINPATH=str(native.parent) + "\\",
        UNIVERSALCRTSDKDIR=str(sdk) + "\\", UCRTVERSION=version,
        CC=str(tools / "cl.exe"), CXX=str(tools / "cl.exe"), AR=str(tools / "lib.exe"),
        RC=str(native / "rc.exe"), MT=str(native / "mt.exe"))
    env[LINKER] = str(tools / "link.exe")
    label = "包内" if msvc is not None else "本机"
    print(f"{sdk_label} · {version} · {sdk}\n{label} MSVC {vc.name} · {tools}", flush=True)


def check(env):
    """Before cleanup, test DLL loading, resource compilation, C++ and linking."""
    with tempfile.TemporaryDirectory(dir=env["TMPDIR"], prefix="native-") as tmp:
        folder = Path(tmp)
        (folder / "probe.rc").write_bytes(b'1 RCDATA { 42 }\r\n')
        (folder / "probe.cpp").write_bytes(
            b"#include <windows.h>\n#include <stdio.h>\n#include <vector>\n"
            b"int main() { return printf(\"%lu\", std::vector<DWORD>{GetCurrentProcessId()}[0]) < 0; }\n")
        for args in ([env["RC"], "/nologo", "probe.rc"],
                     [env["CXX"], "/nologo", "/MT", "/EHsc", "/c", "probe.cpp", "/sourceDependencies", "deps.json"],
                     [env["AR"], "/nologo", "/out:probe.lib", "probe.obj"],
                     [env[LINKER], "/nologo", "probe.obj", "probe.res", "kernel32.lib", "/out:probe.exe"]):
            result = subprocess.run(args, cwd=folder, env=env, capture_output=True)
            if result.returncode:
                output = (result.stdout + result.stderr).decode("mbcs", "replace")
                raise ValueError(f"Windows SDK / MSVC 预检失败 · {Path(args[0]).name} ({result.returncode}) · {output[-1600:]}")
        deps = json.loads((folder / "deps.json").read_text(encoding="utf-8-sig"))
        headers = {Path(path) for path in deps.get("Data", {}).get("Includes", [])}
        base = Path(env["WINDOWSSDKDIR"]) / "Include" / env["UCRTVERSION"]
        if not {base / "um/Windows.h", base / "ucrt/stdio.h"} <= headers:
            raise ValueError("编译器未使用所选 Windows SDK 和 UCRT 头文件，已停止")
        vc = Path(env["VCTOOLSINSTALLDIR"]) / "include"
        if not {vc / "vector", vc / "vcruntime.h"} <= headers:
            raise ValueError("编译器未使用所选 MSVC 头文件，已停止")
    print("Windows SDK 资源、MSVC 编译、静态库和链接检查通过", flush=True)
