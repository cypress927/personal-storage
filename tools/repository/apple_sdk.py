"""Collect a local macOS C/C++ SDK without exporting any symlinks."""
from pathlib import Path
import re
import shutil

from . import packages
from .paths import directory, load, validate


DEFAULT = Path("/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk")
FRAMEWORK = "System/Library/Frameworks/CoreFoundation.framework"
REQUIRED = ("usr/include/stdio.h", "usr/include/c++/v1/vector", "usr/lib/libSystem.tbd",
            "usr/lib/libc++.tbd", FRAMEWORK + "/CoreFoundation.tbd", FRAMEWORK + "/Headers/CoreFoundation.h")
MATERIAL = ("SDKSettings.json", "SDKSettings.plist", "Entitlements.plist", "usr/include", "usr/lib",
            "System/Library/Frameworks", "System/Library/SubFrameworks", "System/Library/CoreServices")
SDK_NAME = re.compile(r"MacOSX(?:[0-9]+(?:\.[0-9]+){0,2})?\.sdk")


def _settings(sdk):
    info = load(sdk / "SDKSettings.json", {})
    number = info.get("Version")
    if (not isinstance(number, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,2}", number)
            or info.get("CanonicalName") != "macosx" + number):
        raise ValueError(f"无法确认 macOS SDK 的版本，请检查 {sdk / 'SDKSettings.json'}")
    return number


def version(sdk):
    """Confirm the materialized SDK can supply C, C++ and native framework inputs."""
    if not validate(sdk, True):
        raise ValueError(f"找不到已部署的 macOS SDK {sdk}")
    for name in REQUIRED:
        *parents, leaf = name.split("/")
        path = directory(sdk, *parents) / leaf
        if not validate(path, False) or not path.stat().st_size:
            raise ValueError(f"macOS SDK 缺少 {name}，请重新导入完整的 SDK")
    return _settings(sdk)


def _sdk_root(source):
    sdk = (source or DEFAULT).absolute()
    if not SDK_NAME.fullmatch(sdk.name):
        raise ValueError("请指定 MacOSX.sdk 或带版本号的 SDK 目录，例如 MacOSX27.3.sdk")
    # Apple's active SDK points at its versioned sibling.
    if sdk.is_symlink():
        target = sdk.readlink()
        if target.parent != Path(".") or not SDK_NAME.fullmatch(target.name):
            raise ValueError(f"SDK 别名只能指向同目录内的版本化 SDK {sdk}")
        sdk = sdk.parent / target
    if not validate(sdk, True):
        raise ValueError(f"未找到 {sdk}，请用 --input macos-sdk=MacOSX.sdk目录 指定来源")
    return sdk


def installed_version(sdk):
    """Report a host SDK, whose version and framework directories may be aliases."""
    return _settings(_sdk_root(sdk))


def _inside(sdk, path):
    """Walk aliases one segment at a time, never following a link outside the SDK."""
    pending = list(reversed(path.relative_to(sdk).parts))
    current = sdk
    hops = 0
    while pending:
        part = pending.pop()
        if part == "..":
            if current == sdk:
                raise ValueError(f"SDK 链接越界 {path}")
            current = current.parent
            continue
        item = current / part
        if item.is_symlink():
            target = item.readlink()
            hops += 1
            if hops > 40 or target.anchor:
                raise ValueError(f"SDK 链接循环或使用绝对路径 {item}")
            pending.extend(reversed(target.parts))
        else:
            if pending and not validate(item, True):
                raise ValueError(f"找不到 SDK 链接中的目录 {item}")
            current = item
    return current


def collect(dest, source=None):
    """Stage public native build inputs. The package layer deduplicates aliases."""
    if not validate(dest, True) or any(dest.iterdir()):
        raise ValueError("请使用空目录暂存 macOS SDK")
    sdk = _sdk_root(source)
    _settings(sdk)
    output = dest / "MacOSX.sdk"
    count = size = 0

    def copy(path, out, parents):
        nonlocal count, size
        if path.is_symlink():
            # Ruby ships Headers/ruby/ruby -> . and cannot be expanded recursively.
            if path.name == "ruby" and path.parent.name == "ruby" and path.readlink() == Path("."):
                return
            path = _inside(sdk, path)
        if path in parents or len(parents) >= 100:
            raise ValueError(f"SDK 目录别名循环或嵌套过深 {path}")
        if path.is_dir():
            validate(path, True)
            packages.check_resource_dirs((out.parent.name, out.name), path)
            for child in path.iterdir():
                if not child.name.startswith(".") and not child.name.endswith(".swiftmodule"):
                    copy(child, out / child.name, parents | {path})
        else:
            if not validate(path, False):
                raise ValueError(f"找不到 SDK 中的文件 {path}")
            count += 1
            size += path.stat().st_size
            if count > packages.MAX_FILES or size > packages.MAX_BYTES:
                raise ValueError("展开后的 SDK 超出资源包容量")
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, out)

    for key in MATERIAL:
        *parents, leaf = key.split("/")
        path = directory(sdk, *parents) / leaf
        if path.is_symlink() or path.exists():
            copy(path, output / key, {sdk})
    return {"version": version(output), "files": count}
