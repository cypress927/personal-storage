"""Menu actions produce the same arguments as the documented CLI."""
from . import profiles, vcs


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
    group.add_argument("--package", help="从指定资源包建立离线方案，未包含的项关闭")
    save.add_argument("--set", dest="overrides", action="append", metavar="组件=来源",
                      help="可重复，来源为 system、off 或包 ID。组件含 " + " ".join(profiles.COMPONENTS))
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
    export.add_argument("name", help="文件名，不含 .zip")
    group = export.add_mutually_exclusive_group()
    group.add_argument("--scope", choices=profiles.SCOPES, default="build", help="构建、含界面回归、含模型和助手")
    group.add_argument("--components", help="按逗号指定组件，可选 " + ", ".join(profiles.COMPONENTS))
    export.add_argument("--input", action="append", metavar="组件=路径", help="指定已有目录或官方发行材料，可重复")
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
        args = ["env", "save", name]
        base = pick(choose, "以哪套环境为起点？", ["system", "package", *profiles.names(root)],
                    ["本机", "已导入包，缺少的组件关闭", *profiles.names(root)])
        if not base:
            return []
        if base == "package":
            from . import packages
            key = select_package(root, choose)
            if not key:
                return []
            args.extend(["--package", key])
            parts = packages.inspect_pack(root, key)["components"]
            draft = {"sources": {c: key if c in parts else "off" for c in profiles.COMPONENTS},
                     "network": "offline"}
        else:
            args.extend(["--base", base])
            draft = profiles.read(root, base)
    changes = {}
    while True:
        labels = [f"{k} · {v[:12]}" for k, v in draft["sources"].items()]
        choice = pick(choose, "按需更换来源，system 为本机，off 为关闭",
                      ["done", "network", *profiles.COMPONENTS],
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
        scope = pick(choose, "导出范围", ["build", "ui", "full", "custom"],
                     ["构建和接口测试 · Rust、Cargo 依赖、V8", "再加界面测试 · Node、Playwright、Chromium",
                      "再加模型和全部助手，不含私人样本", "指定组件或从本地材料制包"])
        if not scope:
            return []
        name = input("导出文件名，不含 .zip，留空取消 > ").strip()
        if not name:
            return []
        args.append(name)
        if scope == "custom":
            print("可选组件", ", ".join(profiles.COMPONENTS))
            keys = input("用英文逗号分隔组件，留空取消 > ").strip()
            if not keys:
                return []
            args.extend(["--components", keys])
            for key in keys.split(","):
                path = input(f"{key} 本地材料路径，留空沿用方案 > ").strip().strip('"')
                if path:
                    args.extend(["--input", f"{key.strip()}={path}"])
        else:
            args.extend(["--scope", scope])
        source = choose("资源保存在 resources/exports/，不会进入 Git。", {"1": "仅环境", "2": "附带当前已提交源码"})
        if source == "0":
            return []
        if source == "2":
            args.append("--with-source")
        network = choose("联网导出会尝试获取对应版本的官方完整工具包，可能需要数 GB。",
                         {"1": "仅本地", "2": "按方案允许联网获取"})
        if network == "0":
            return []
        args.append("--offline" if network == "1" else "--online")
    else:
        key = select_package(root, choose)
        if not key:
            return []
        args.append(key)
        if op not in ("purge", "remove"):
            return args
        args.append("--yes")
    print("即将执行", *args)
    return args if choose("确认本次操作？", {"1": "执行"}) == "1" else []
