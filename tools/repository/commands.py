"""Menu actions produce the same arguments as the documented CLI."""
from . import profiles, vcs


def package_defaults():
    native = profiles.native_parts()
    if native:
        return "缺少的 " + " 和 ".join(native) + " 沿用本机，其他缺项关闭"
    return "缺少的组件关闭"


def selection(command, offline=True):
    command.add_argument("--profile", help="仅本次使用指定方案，system 为本机")
    if offline:
        group = command.add_mutually_exclusive_group()
        group.add_argument("--offline", action="store_true", help="禁止脚本联网补齐资源")
        group.add_argument("--online", action="store_true", help="本次允许询问型方案补齐，不能覆盖离线方案")


def add_parsers(actions):
    vcs.add_parser(actions)
    env = actions.add_parser("env", help="选择、修改环境及查看实测结果")
    sub = env.add_subparsers(dest="operation", required=True)
    sub.add_parser("list", help="列出方案")
    sub.add_parser("report", help="最近一次构建或测试的实测条件与结果")
    sub.add_parser("show", help="查看来源").add_argument("name", nargs="?")
    sub.add_parser("use", help="切换方案").add_argument("name")
    sub.add_parser("reset", help="恢复本机模式，保留具名方案和所有包")
    delete = sub.add_parser("delete", help="只删除未使用的方案")
    delete.add_argument("name")
    delete.add_argument("--yes", action="store_true")
    save = sub.add_parser("save", help="新建、复制或修改方案")
    save.add_argument("name")
    group = save.add_mutually_exclusive_group()
    group.add_argument("--base", help="从另一方案复制，默认 system，修改时沿用原方案")
    group.add_argument("--package", help="从指定资源包建立离线方案，" + package_defaults())
    save.add_argument("--set", dest="overrides", action="append", metavar="组件=来源",
                      help="可重复，来源为 system、off 或包 ID。组件含 " + " ".join(profiles.available_components()))
    save.add_argument("--network", choices=profiles.POLICIES)
    save.add_argument("--use", action="store_true", help="保存后切换")
    save.add_argument("--replace", action="store_true", help="允许修改已有方案")
    pack = actions.add_parser("pack", help="独立导出、导入、校验与清理资源包")
    sub = pack.add_subparsers(dest="operation", required=True)
    sub.add_parser("list", help="列出已导入包和导出文件")
    item = sub.add_parser("import", help="导入可信 ZIP，仅校验和保管")
    item.add_argument("path")
    item.add_argument("--sha256", help="可信来源提供的整包摘要")
    for name, title in (("verify", "校验全部内容"), ("show", "查看清单及实测证据"),
                        ("purge", "清理此包的部署副本，下次自动恢复"),
                        ("remove", "删除未被方案引用的已导入包和部署，保留导出文件"),
                        ("source", "将组合包中的源码单独取出为普通源码 ZIP")):
        item = sub.add_parser(name, help=title)
        item.add_argument("id", help="完整 SHA-256 或至少 8 位的唯一前缀")
        if name in ("purge", "remove"):
            item.add_argument("--yes", action="store_true")
    export = sub.add_parser("export", help="从当前方案收集资源到 resources/exports")
    windows = "windows-sdk" in profiles.native_parts()
    export.add_argument("name", nargs="?" if windows else None, help="导出文件名，不含 .zip" +
                        ("，只核对 installed 时可以省略" if windows else ""))
    group = export.add_mutually_exclusive_group()
    group.add_argument("--scope", choices=profiles.SCOPES, default="build", help="构建、含界面回归、含模型和助手")
    group.add_argument("--components", help="按逗号指定组件，可选 " + ", ".join(profiles.available_components()))
    include_help = "在预设范围中添加组件，用英文逗号分隔"
    input_help = "指定已有目录或官方发行材料，可重复"
    if "clt" in profiles.native_parts():
        include_help += "。预设不含 Apple 工具，按需添加 --include clt,macos-sdk"
    if windows:
        include_help += "。预设不含 Windows 工具，按需添加 --include windows-sdk,msvc"
        input_help += "。windows-sdk 默认指向含两份 .nupkg 和 sdk_license.rtf 的目录，installed 时指定 Kits 根目录。msvc 指向 VC/Tools/MSVC/版本号"
        export.add_argument("--sdk-source", choices=("current", "installed", "official"), default="current",
                            help="沿用方案，system 使用固定官方原包。installed 只检查本机 Kits，裁剪范围未确认时停止。official 指定固定 NuGet 原包")
        export.add_argument("--sdk-version", help="仅在检查 installed 时指定安装目录版本，例如 10.0.26100.0")
    else:
        export.set_defaults(sdk_source="current", sdk_version=None)
    export.add_argument("--include", action="append", help=include_help)
    export.add_argument("--exclude", action="append", help="从导出范围取消指定组件，用英文逗号分隔")
    export.add_argument("--rust-source", choices=("current", "installed", "official"), default="current",
                        help="默认沿用方案，本机 Rust 直接提取。installed 强制提取本机，official 下载本机同版发行包")
    export.add_argument("--input", action="append", metavar="组件=路径", help=input_help)
    export.add_argument("--with-source", action="store_true", help="附带当前干净 Git 提交的源码")
    selection(export)


def pick(choose, prompt, values, labels=None):
    if not values:
        print("暂无可选项。请先创建方案或导入资源包。")
        return None
    key = choose(prompt, {str(i): label for i, label in enumerate(labels or values, 1)})
    return values[int(key) - 1] if key != "0" else None


def select_package(root, choose, part=None):
    from . import packages
    items = packages.list_packs(root)
    keys = [key for key, meta in items.items() if not part or part in meta["components"]]
    labels = [f"{key[:12]} · {items[key].get('target', '?')} · "
              + (items[key].get("error") or ", ".join(items[key]["components"])) for key in keys]
    return pick(choose, "选择已导入资源包", keys, labels)


def profile_plan(root, choose):
    action = pick(choose, "环境与验证", ["show", "use", "save", "edit", "reset", "delete", "report"],
                  ["查看当前方案和每项来源", "选择已保存方案", "创建或复制方案", "修改已有方案",
                   "恢复本机模式，保留所有方案和资源", "删除一个未使用方案", "查看最近一次实测报告"])
    if not action:
        return []
    if action in ("show", "report"):
        return ["env", action]
    if action == "reset":
        return ["env", "reset"] if choose("下次使用本机工具，允许联网补齐依赖。", {"1": "恢复"}) == "1" else []
    if action in ("edit", "use", "delete"):
        name = pick(choose, "选择方案", profiles.names(root))
        if not name:
            return []
        if action == "use":
            return ["env", "use", name]
        if action == "delete":
            return ["env", "delete", name, "--yes"] if choose(f"删除 {name}，保留资源包。", {"1": "删除"}) == "1" else []
        args = ["env", "save", name, "--replace"]
        draft = profiles.read(root, name)
    else:
        name = input("新方案名，留空取消 > ").strip()
        if not name:
            return []
        profiles.check_name(name)
        args = ["env", "save", name]
        base = pick(choose, "以哪套环境为起点？", ["system", "package", *profiles.names(root)],
                    ["本机", "已导入包，" + package_defaults(), *profiles.names(root)])
        if not base:
            return []
        if base == "package":
            from . import packages
            key = select_package(root, choose)
            if not key:
                return []
            args.extend(["--package", key])
            parts = packages.inspect_pack(root, key)["components"]
            draft = profiles.from_package(key, parts)
        else:
            args.extend(["--base", base])
            draft = profiles.read(root, base)
    changes = {}
    components = profiles.available_components()
    while True:
        labels = [f"{k} · {draft['sources'][k][:12]}" for k in components]
        choice = pick(choose, "按需更换来源，system 为本机，off 为关闭",
                      ["done", "network", *components],
                      ["完成设置", "联网策略 · " + profiles.POLICIES[draft["network"]], *labels])
        if not choice:
            return []
        if choice == "done":
            break
        if choice == "network":
            rule = pick(choose, "联网策略", list(profiles.POLICIES), list(profiles.POLICIES.values()))
            if rule:
                draft["network"] = rule
            continue
        source = pick(choose, "选择 " + choice + " 的来源", ["system", "off", "pack"], ["本机", "关闭", "资源包"])
        if source == "pack":
            source = select_package(root, choose, choice)
        if source:
            draft["sources"][choice] = changes[choice] = source
    for component, source in changes.items():
        args.extend(["--set", f"{component}={source}"])
    args.extend(["--network", draft["network"]])
    mode = choose(f"保存 {name}，修改当前方案会立即生效", {"1": "保存并切换", "2": "仅保存"})
    return [] if mode == "0" else args + (["--use"] if mode == "1" else [])


def package_plan(root, choose):
    op = pick(choose, "离线资源包", ["list", "import", "export", "show", "verify", "source", "purge", "remove"],
              ["查看已导入包和导出文件", "导入 ZIP", "导出当前环境或指定组件", "查看来源与验证条件",
               "校验整包", "单独取出源码 ZIP", "清理部署副本，保留原包", "删除未被引用的原包和部署"])
    if not op:
        return []
    args = ["pack", op]
    if op == "list":
        return args
    if op == "import":
        print("请只使用可信来源。导入不会运行工具，切换方案后构建会运行其中的代码。")
        path = input("ZIP 路径，留空取消 > ").strip().strip('"')
        if not path:
            return []
        sha = input("整包 SHA-256，留空仅校验内部一致性 > ").strip()
        return [*args, path] + (["--sha256", sha] if sha else [])
    if op == "export":
        return export_plan(choose)
    else:
        key = select_package(root, choose)
        if not key:
            return []
        args.append(key)
        if op not in ("purge", "remove"):
            return args
        args.append("--yes")
    if op == "purge":
        print("只清理已展开的文件，保留原包、方案和导出文件。下次使用时重新展开。")
    else:
        print("删除导入的原包和已展开的文件，保留导出文件。仍有方案引用时会停止。")
    print("即将执行", *args)
    return args if choose("确认本次操作？", {"1": "执行"}) == "1" else []


def export_plan(choose):
    scope = pick(choose, "先选起点，再按需增减组件", ["build", "ui", "full", "custom"],
                 ["构建与接口测试", "加界面回归", "再加模型和助手", "从空列表选择"])
    if not scope:
        return []
    selected = set(profiles.SCOPES.get(scope, ()))
    components = profiles.available_components()
    descriptions = ("Rust 工具链", "Cargo 依赖源码", "V8 静态库", "Node 与可用的 npm",
                    "Playwright 模块", "Chromium 无头浏览器", "人脸模型", "图文模型",
                    "视频解码", "语音工具与模型", "网络助手", "显式提供的测试样本")
    native = {"clt": "本项目使用的 Apple 命令行开发工具，不含 SDK", "macos-sdk": "macOS SDK",
              "windows-sdk": "Windows SDK x64 · 复用资源包、核对安装版或使用官方原包",
              "msvc": "MSVC x64 · 从本机提取编译器、链接器、头文件和库，不含 SDK"}
    descriptions += tuple(native[key] for key in profiles.native_parts())
    for i, (key, label) in enumerate(zip(components, descriptions), 1):
        mark = "选" if key in selected else "  "
        print(f"  {i:>2} [{mark}] {key} · {label}")
    while True:
        answer = input("输入要切换的编号，多个用空格分隔。回车确定，0 取消 > ").strip()
        if answer == "0":
            return []
        if not answer and selected:
            break
        positions = answer.replace(",", " ").replace("，", " ").split()
        choices = {str(i): part for i, part in enumerate(components, 1)}
        if not positions or not all(pos in choices for pos in positions):
            print("至少选一项，请输入上面列出的编号。")
            continue
        selected.symmetric_difference_update({choices[pos] for pos in positions})
        print("当前已选 · " + ("、".join(k for k in components if k in selected) or "空"))
    parts = [key for key in components if key in selected]
    if selected.intersection(profiles.APPLE):
        print("包含 Apple 开发资源，请仅在有权使用的 macOS 设备上自用。")
    args = ["--components", ",".join(parts)]
    sdk = None
    if "windows-sdk" in selected:
        print("请先核对微软 SDK 许可 https://aka.ms/WinSDKLicenseURL 。仅供获授权设备使用。")
        sdk = pick(choose, "Windows SDK 来源", ["current", "installed", "official"],
                   ["沿用方案，已选包直接复用，system 使用固定官方原包",
                    "核对本机已安装的 Kits，裁剪许可尚未确认，会停止导出",
                    "指定固定官方原包，使用本地目录或按联网策略获取"])
        if not sdk:
            return []
        args.extend(["--sdk-source", sdk])
        if sdk != "current":
            hint = ("已安装的 Kits 根目录，留空查找本机" if sdk == "installed" else
                    "含两份 .nupkg 和 sdk_license.rtf 的目录，留空按联网策略获取")
            folder = input(hint + " > ").strip().strip('"')
            if folder:
                args.extend(["--input", "windows-sdk=" + folder])
        if sdk == "installed":
            version = input("SDK 目录版本，留空采用当前选择或最高版本 > ").strip()
            if version:
                args.extend(["--sdk-version", version])
            # No other material, filename or network choice is needed to
            # inspect a local SDK whose export scope cannot be established.
            print("仅核对已安装的 SDK，不导出文件 ·", *args[2:])
            return ["pack", "export", *args, "--offline"]
    if "msvc" in selected:
        print("请先核对本机 Visual Studio 许可和目标设备的使用授权，勿公开分发 MSVC 工具。")
        print("本机来源只提取已安装的 x64 工具组，不下载或运行安装程序。")
    inputs = set()
    others = [part for part in parts if part != "windows-sdk"]
    if others:
        mode = choose("其他材料来源" if sdk else "材料来源", {"1": "沿用当前方案", "2": "为部分组件指定本地路径"})
        if mode == "0":
            return []
    if others and mode == "2":
        hints = {"clt": "CommandLineTools 目录", "macos-sdk": "MacOSX.sdk 目录",
                 "msvc": "MSVC 工具组版本目录（VC/Tools/MSVC/版本号）"}
        for key in others:
            path = input(f"{key} {hints.get(key, '本地材料路径')}，留空沿用方案 > ").strip().strip('"')
            if path:
                args.extend(["--input", f"{key}={path}"])
                inputs.add(key)
    rust = None
    if "rust" in selected and "rust" not in inputs:
        rust = pick(choose, "Rust 将在仓库内直接运行，接收方无需预装",
                    ["current", "installed", "official"],
                    ["沿用方案，本机直接提取，资源包原样复用", "指定提取本机 Rust，不下载",
                     "下载本机同版完整官方发行包，包括原始归档"])
        if not rust:
            return []
        args.extend(["--rust-source", rust])
    name = input("导出文件名，不含 .zip，留空取消 > ").strip()
    if not name:
        return []
    source = choose("保存到 resources/exports/，不进入 Git", {"1": "仅资源", "2": "附带当前已提交源码"})
    if source == "0":
        return []
    if source == "2":
        args.append("--with-source")
    if selected == {"msvc"}:
        args.append("--offline")
    elif rust == "official":
        policy = choose("完整发行包需要联网，离线方案仍禁止下载。", {"1": "允许联网获取"})
        if policy == "0":
            return []
        args.append("--online")
    else:
        policy = choose("缺少可下载的材料时如何处理？", {"1": "仅用本地", "2": "按方案允许联网"})
        if policy == "0":
            return []
        args.append("--offline" if policy == "1" else "--online")
    print("最终导出", name + ".zip", *args)
    return ["pack", "export", name, *args] if choose("确认导出？", {"1": "执行"}) == "1" else []
