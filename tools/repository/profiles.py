"""Named selections contain policy and immutable package IDs, never local paths."""
import platform
import re

from .paths import check_lock, directory, load, save_json, validate

BUILD = ("rust", "cargo", "v8")
UI = ("node", "playwright", "browser")
MEDIA = ("faces", "clip", "ffmpeg", "speech", "rclone")
APPLE = ("clt", "macos-sdk")
WINDOWS = ("windows-sdk", "msvc")
NATIVE = APPLE + WINDOWS
BASE_COMPONENTS = BUILD + UI + MEDIA + ("fixtures",)
COMPONENTS = BASE_COMPONENTS + NATIVE
REAL = {"media": ("ffmpeg", "faces", "clip"), "vision": ("fixtures", "ffmpeg", "faces", "clip"),
        "webdav": ("rclone",), "all": ("fixtures", "ffmpeg", "faces", "clip", "rclone")}
SCOPES = {"build": BUILD, "ui": BUILD + UI, "full": BUILD + UI + MEDIA}
POLICIES = {"offline": "只用本地资源", "ask": "缺少时询问", "allow": "可联网补齐"}
PLATFORM_SPECIFIC = {"rust", "v8", "node", "browser", "ffmpeg", "speech", "rclone", *NATIVE}
PROFILE_VERSION = 1


def native_parts():
    if target() == "x86_64-pc-windows-msvc":
        return WINDOWS
    return APPLE if platform.system() == "Darwin" else ()


def build_parts():
    """Local build requirements differ from the opt-in export presets."""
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


def check_name(name):
    if (not isinstance(name, str) or not re.fullmatch(r"\w[\w-]{0,47}", name)
            or re.fullmatch(r"system|package|con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]", name, re.I)):
        raise ValueError("方案名请用 1 到 48 个汉字、字母、数字、下划线或短横线，避免系统保留名")


def system():
    return {"name": "system", "network": "allow", "sources": dict.fromkeys(COMPONENTS, "system")}


def from_package(key, parts):
    """Packages without native tools retain their original system dependency."""
    check_platform(parts)
    sources = {part: "system" if part in NATIVE else "off" for part in COMPONENTS}
    for part in COMPONENTS:
        if part in parts:
            sources[part] = key
    return {"network": "offline", "sources": sources}


def active(root):
    path = directory(root, ".local") / "settings.json"
    name = load(path, {"active": "system"}).get("active")
    if name != "system":
        check_name(name)
    return name


def names(root):
    return sorted(p.stem for p in directory(root, ".local", "profiles").glob("*.json"))


def _profile_file(root, name, *, create=False):
    """Use the saved spelling even on case-insensitive file systems."""
    check_name(name)
    path = directory(root, ".local", "profiles", create=create) / (name + ".json")
    exists = validate(path, False)
    if exists and name not in names(root):
        raise ValueError("已存在同名方案，请用 env list 查看并使用原名，修改时加 --replace")
    return path, exists


def read(root, name=None):
    if name is None:
        name = active(root)
    if name == "system":
        return system()
    path, _ = _profile_file(root, name)
    profile = load(path)
    if profile is None:
        raise ValueError(f"找不到方案 {name}，请执行 env list 或 env reset")
    sources = profile.get("sources")
    if "version" in profile:
        version = profile.pop("version")
        if type(version) is not int or version != PROFILE_VERSION:
            raise ValueError(f"不支持方案 {name} 的格式版本，可用 env reset 恢复本机方案")
    elif isinstance(sources, dict):
        # A legacy SDK-only profile cannot be distinguished from an unversioned
        # profile that lost its MSVC key. Preserve the historical host default.
        legacy = (BASE_COMPONENTS, BASE_COMPONENTS + APPLE, BASE_COMPONENTS + APPLE + ("windows-sdk",))
        if any(sources.keys() == set(keys) for keys in legacy):
            missing = set(NATIVE).difference(sources)
            sources.update(dict.fromkeys(missing, "system"))
            defaults = [part for part in native_parts() if part in missing]
            if defaults:
                print(f"旧方案 {name} 未记录 {'、'.join(defaults)}，沿用本机。请用 env show 核对来源。")
    if (profile.get("name") != name or profile.get("network") not in tuple(POLICIES)
            or not isinstance(sources, dict) or set(sources) != set(COMPONENTS)
            or not all(isinstance(i, str) and re.fullmatch(r"system|off|[0-9a-f]{64}", i)
                       for i in sources.values())):
        raise ValueError(f"方案 {name} 格式异常，可用 env reset 后重新保存")
    return profile


def summary(profile):
    label = f"环境 {profile['name']} · {POLICIES[profile['network']]}"
    for part in native_parts():
        source = profile["sources"][part]
        label += f" · {part}=" + {"system": "本机", "off": "关闭"}.get(source, source[:12])
    return label


def references(root, key):
    return [name for name in names(root) if key in read(root, name)["sources"].values()]


def identify(root, prefix):
    from . import packages
    if not re.fullmatch("[0-9a-f]{8,64}", prefix):
        raise ValueError("请输入资源包 SHA-256 或至少 8 位的唯一前缀")
    matches = [key for key in packages.list_packs(root) if key.startswith(prefix)]
    if len(matches) != 1:
        raise ValueError(f"找不到唯一资源包 {prefix}，请用 pack list 核对或重新导入")
    return matches[0]


def pairs(items):
    result = {}
    for item in items or ():
        part, _, value = item.partition("=")
        if part not in COMPONENTS or not value or part in result:
            raise ValueError("请为每个组件指定一个来源，例如 rust=system")
        result[part] = value
    check_platform(result)
    return result


def configure(root, args):
    from . import packages
    path, exists = _profile_file(root, args.name, create=True)
    if args.package:
        key = identify(root, args.package)
        parts = packages.inspect_pack(root, key)["components"]
        profile = from_package(key, parts)
    else:
        profile = read(root, args.base or (args.name if exists else "system"))
    profile["name"] = args.name
    if args.network:
        profile["network"] = args.network
    for part, source in pairs(args.overrides).items():
        if source not in ("off", "system"):
            source = identify(root, source)
            if part not in packages.inspect_pack(root, source)["components"]:
                raise ValueError(f"所选包不包含 {part}")
        profile["sources"][part] = source
    if exists and not args.replace:
        if read(root, args.name) != profile:
            raise ValueError("修改原方案请加 --replace，或使用新名称")
        print(f"{summary(profile)} · 已是指定配置")
        return
    save_json(path, dict(profile, version=PROFILE_VERSION))
    print(f"已保存方案 · {summary(profile)}")


def resolve(root, sources, components):
    """Only open packages for requested parts. Never substitute another source."""
    from . import packages
    components = tuple(components)
    check_platform(components)
    groups = {}
    paths, details = {}, {}
    for part in components:
        key = sources[part]
        if key == "off":
            raise ValueError(f"方案未启用 {part}，请用 env save 修改来源或选择其他方案")
        if key != "system":
            groups.setdefault(key, []).append(part)
    for key, parts in groups.items():
        print(f"正在校验和准备 {key[:12]} · " + "、".join(parts), flush=True)
        try:
            meta = packages.inspect_pack(root, key)
            for part in parts:
                info = meta["components"].get(part)
                if not isinstance(info, dict):
                    raise ValueError(f"缺少 {part}")
                if part in PLATFORM_SPECIFIC and meta.get("target") != target():
                    raise ValueError(f"{part} 与本机不兼容，包为 {meta.get('target')}，需要 {target()}")
                if part == "cargo":
                    info = check_lock(root / "Cargo.lock", info)
                details[part] = info
            paths.update(packages.deploy_many(root, key, parts))
            if "windows-sdk" in parts:
                from . import windows_sdk
                windows_sdk.verify_package(paths["windows-sdk"], details["windows-sdk"])
            if "msvc" in parts:
                from . import windows_msvc
                windows_msvc.verify_package(paths["msvc"], details["msvc"])
        except (ValueError, OSError) as error:
            raise ValueError(f"资源包 {key[:12]} 无法提供 {', '.join(parts)}，{error}。可重新导入或切换方案") from error
    return paths, details


def run(root, args):
    action = args.operation
    if action == "list":
        current = active(root)
        for name in ["system", *names(root)]:
            print("→" if name == current else " ", name)
    elif action == "show":
        profile = read(root, args.name)
        print(summary(profile))
        for key in available_components():
            print(f"  {key:<12} {profile['sources'][key]}")
    elif action == "report":
        from . import reports
        record = reports.latest(root, args.scope)
        if not record:
            print("尚未执行预检、构建或测试")
        else:
            import json
            if args.interactive:
                print(reports.summary(record))
            print(json.dumps(record, indent=2, ensure_ascii=False))
    elif action == "delete":
        path, exists = _profile_file(root, args.name)
        current = active(root)
        active_path = path.with_name(current + ".json")
        if current == args.name or (exists and current != "system" and validate(active_path, False)
                                    and active_path.samefile(path)):
            raise ValueError("请先用 env reset 或 env use 切换当前方案")
        if not args.yes:
            raise ValueError("删除方案请加 --yes，原包不受影响")
        if not exists:
            print(f"方案 {args.name} 已不存在，资源包保留")
            return 0
        path.unlink()
        print(f"已移除方案 {args.name}，资源包保留")
    else:
        if action == "save":
            configure(root, args)
            if not args.use:
                return 0
        profile = system() if action == "reset" else read(root, args.name)
        save_json(directory(root, ".local", create=True) / "settings.json", {"active": profile["name"]})
        print("当前" + summary(profile))
    return 0
