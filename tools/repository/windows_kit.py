"""Inventory one installed Windows SDK, including its shared installation files."""
import re
import shutil
import stat

from . import packages
from .paths import digest, directory, validate


VERSION = re.compile(r"10\.0\.[1-9][0-9]{0,5}\.(0|[1-9][0-9]{0,5})")
NOTICES = ("sdk_license.rtf", "sdk_third_party_notices.rtf")
# KitsRoot10 is shared by SDK releases and unrelated products. Preserve whole
# SDK trees, including non-x64 files, without following an arbitrary root entry.
VERSIONED = ("Include", "Lib", "Licenses", "References", "Source", "Redist", "UnionMetadata",
             "bin", "Platforms/UAP", "Extension SDKs/WindowsDesktop")
SHARED = ("App Certification Kit", "Catalogs", "Debuggers", "DesignTime", "Remote",
          "Shortcuts", "Testing", "Windows Performance Toolkit", "UnionMetadata/Facade",
          "Redist/D3D", "Redist/MBN", "bin/x64", "bin/x86", "bin/arm64")


def _files(root, version):
    manifest = root / "SDKManifest.xml"
    if validate(manifest, False):
        yield manifest
    for name in (*SHARED, *(f"{base}/{version}" for base in VERSIONED)):
        folder = directory(root, *name.split("/"))
        if validate(folder, True):
            yield from packages._tree(folder)
    # Compatibility DLLs for other builds are shared files. Preserve the
    # installer spelling (both genxbf.dll and GenXBF.dll occur in one Kit).
    for item in directory(root, "bin").iterdir():
        if not VERSION.fullmatch(item.name) or (root / "Include" / item.name).exists():
            continue
        for arch in ("x86", "x64"):
            folder = directory(root, "bin", item.name, arch)
            if folder.exists():
                for dll in folder.iterdir():
                    if dll.name.lower() == "genxbf.dll" and validate(dll, False):
                        yield dll


def inventory(root, version):
    files = {}
    total = 0
    for path in _files(root, version):
        relative = path.relative_to(root)
        attributes = path.lstat()
        if (any(p.startswith(".") for p in relative.parts)
                or getattr(attributes, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN):
            raise ValueError(f"安装目录包含隐藏材料，请先核对 Windows SDK 来源 {path}")
        total += attributes.st_size
        files[relative.as_posix()] = (attributes.st_size, attributes.st_mtime_ns)
        if len(files) > packages.MAX_FILES or total > packages.MAX_BYTES:
            raise ValueError("Windows SDK 超出资源包容量")
    packages._check_paths(files)
    notices = {name: digest(root / "Licenses" / version / name) for name in NOTICES}
    return files, {"source": "installed", "version": version, "files": len(files),
                   "bytes": total, "notices": notices}


def show_files(files):
    for name in sorted(files):
        print(f"  {name} · {files[name][0]:,} 字节")


def copy_files(root, dest, files):
    if not validate(dest, True) or any(dest.iterdir()) or dest.resolve().is_relative_to(root.resolve()):
        raise ValueError("请使用 Windows SDK 安装目录以外的空目录暂存")
    for index, (name, identity) in enumerate(files.items(), 1):
        *parents, leaf = name.split("/")
        src = directory(root, *parents) / leaf
        if not validate(src, False):
            raise ValueError(f"采集时 Windows SDK 文件消失，请重试 {src}")
        out = dest / name
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, out)
        current = src.lstat()
        if (current.st_size, current.st_mtime_ns) != identity or out.stat().st_size != current.st_size:
            raise ValueError(f"采集时 Windows SDK 文件发生变化，请重试 {src}")
        if index % 2000 == 0:
            print(f"已复制 Windows SDK · {index}/{len(files)}", flush=True)
