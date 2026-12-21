"""Select a whole environment. Only deploy the parts needed by the operation."""
from datetime import datetime, timezone
import platform
import re

from . import packages, suites
from .paths import check_lock, directory, load, save_json

BUILD = ("rust", "cargo", "v8")
UI = ("node", "playwright", "browser")
MEDIA = ("faces", "clip", "ffmpeg", "speech", "rclone")
APPLE = ("clt", "macos-sdk")
WINDOWS = ("windows-sdk", "msvc")
NATIVE = APPLE + WINDOWS
BASE_COMPONENTS = BUILD + UI + MEDIA + ("fixtures",)
COMPONENTS = BASE_COMPONENTS + NATIVE
REAL = {key: suites.materials(suites.select(ids)) for key, ids in suites.EXTRAS.items()}
PLATFORM_SPECIFIC = {"rust", "v8", "node", "browser", "ffmpeg", "speech", "rclone", *NATIVE}


def native_parts():
    if target() == "x86_64-pc-windows-msvc":
        return WINDOWS
    return APPLE if platform.system() == "Darwin" else ()


def build_parts():
    return BUILD + native_parts()


def available_components():
    return BASE_COMPONENTS + native_parts()


def check_platform(parts):
    if native_parts() != APPLE and set(APPLE).intersection(parts):
        raise ValueError("clt 和 macos-sdk 仅可在 macOS 上选用")
    if native_parts() != WINDOWS and set(WINDOWS).intersection(parts):
        raise ValueError("windows-sdk 和 msvc 仅可在 Windows x64 MSVC 上选用")


def target():
    arch = platform.machine().lower()
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(arch, arch)
    os_name = platform.system()
    return arch + "-" + {"Windows": "pc-windows-msvc", "Darwin": "apple-darwin",
                         "Linux": "unknown-linux-gnu"}.get(os_name, os_name.lower())


FULL = "test --full"


def validate_record(record, meta):
    def sha(value):
        return isinstance(value, str) and packages.SHA.fullmatch(value)

    source = record.get("source") if isinstance(record, dict) else None
    if (not isinstance(source, dict) or not sha(source.get("code")) or source.get("lock") != meta["lock"]
            or not sha(record.get("materials")) or not sha(record.get("snapshot"))
            or record.get("scope") != FULL or type(record.get("status")) is not int or record["status"] != 0
            or record.get("network") != "offline" or "source_after" in record
            or not isinstance(record.get("host"), dict) or record["host"].get("target") != meta["target"]
            or not isinstance(record.get("tools"), dict) or record["tools"].get("target") != meta["target"]
            or record.get("sources") != dict.fromkeys(meta["components"], record["snapshot"])):
        raise ValueError("完整环境的全面测试记录无效，请使用通过全面测试的交付包")
    if "audit" in record:
        from . import audit
        audit.validate(record["audit"])
    try:
        datetime.fromisoformat(record["time"])
    except (KeyError, ValueError, TypeError) as exc:
        raise ValueError("全面测试记录缺少有效时间") from exc


def check_environment(root, meta, *, importing=False):
    if type(meta.get("environment")) is not int or meta["environment"] != 1 or not isinstance(meta.get("components"), dict):
        raise ValueError(meta.get("error") or "不支持此资源包，请使用通过全面测试的完整环境 ZIP")
    if meta.get("target") != target():
        raise ValueError(f"平台不匹配，该环境为 {meta.get('target')}，需要 {target()}")
    parts = meta["components"]
    diff = set(available_components()).symmetric_difference(parts)
    if diff:
        raise ValueError("完整环境中的组件与要求不符 · " + "、".join(sorted(diff)))
    check_lock(root / "Cargo.lock", meta)
    check_lock(root / "Cargo.lock", parts["cargo"])
    revision = parts["playwright"].get("revision")
    if not revision or revision != parts["browser"].get("revision"):
        raise ValueError("Playwright 和 Chromium 版本不匹配，请重新获取本机环境或更换环境包")
    if "validation" in meta:
        validate_record(meta["validation"], meta)
    elif importing:
        raise ValueError("缺少全面测试记录，请导入通过全面测试后导出的环境 ZIP")


def system():
    return {"name": "system", "network": "allow", "sources": dict.fromkeys(COMPONENTS, "system")}


def current(root):
    path = directory(root, ".local") / "settings.json"
    selected = load(path, {"active": "system"})
    name = selected.get("active")
    if name != "system" and (not isinstance(name, str) or not packages.SHA.fullmatch(name)):
        raise ValueError("当前环境设置已失效，请重新获取本机环境或重新导入环境包")
    return selected


def active(root):
    return current(root)["active"]


def activate(root, key, *, filename="", managed=False):
    save_json(directory(root, ".local", create=True) / "settings.json",
              dict(active=key, filename=filename, acquired=datetime.now(timezone.utc).isoformat(), managed=managed))


def qualify(root, key, record):
    """A pass belongs to one acquisition, even if another has identical bytes."""
    selected = current(root)
    if selected["active"] != key:
        raise ValueError("环境已变化，请重新运行全面测试")
    if record is None:
        if "qualification" not in selected:
            return
        del selected["qualification"]
    else:
        selected["qualification"] = record
    save_json(directory(root, ".local") / "settings.json", selected)


def read(root, name=None):
    name = active(root) if name is None else name
    if name == "system":
        return system()
    key = packages._identifier(name)
    check_environment(root, packages.inspect_pack(root, key))
    return {"name": key, "network": "offline", "sources": dict.fromkeys(COMPONENTS, key)}


def summary(profile):
    label = "本机" if profile["name"] == "system" else "完整环境 " + profile["name"][:12]
    return label + (" · 仅用本地资源" if profile["network"] == "offline" else " · 可联网获取依赖")


def resolve(root, sources, components, *, problems=None):
    """Only open packages for requested parts. Never substitute another source."""
    components = tuple(components)
    check_platform(components)
    ids = {sources[part] for part in components}
    if not ids or ids == {"system"}:
        return {}, {}
    if len(ids) != 1:
        raise ValueError("同一操作只能使用一个完整环境")
    key = ids.pop()
    print(f"正在校验和准备 {key[:12]} · " + "、".join(components), flush=True)
    try:
        meta = packages.inspect_pack(root, key)
        details = {}
        for part in components:
            info = meta["components"].get(part)
            if not isinstance(info, dict):
                raise ValueError(f"缺少 {part}")
            if part in PLATFORM_SPECIFIC and meta.get("target") != target():
                raise ValueError(f"{part} 与本机不兼容，包为 {meta.get('target')}，需要 {target()}")
            details[part] = check_lock(root / "Cargo.lock", info) if part == "cargo" else info
        paths = packages.deploy_many(root, key, components, problems=problems)
        if "windows-sdk" in paths:
            from . import windows_sdk
            windows_sdk.verify_package(paths["windows-sdk"], details["windows-sdk"])
        if "msvc" in paths:
            from . import windows_msvc
            windows_msvc.verify_package(paths["msvc"], details["msvc"])
    except (ValueError, OSError) as error:
        raise ValueError(f"资源包 {key[:12]} 无法提供 {', '.join(components)}，{error}") from error
    return paths, details
