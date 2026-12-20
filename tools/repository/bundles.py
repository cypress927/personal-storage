"""Turn the effective selection into a standalone, independently importable ZIP."""
import json
from pathlib import Path
import shutil
import tempfile
import zipfile

from . import assets, collect, environment, packages, profiles, vcs
from .paths import digest, directory, lock_info, validate


def select_parts(args):
    inputs = {key: Path(path).absolute() for key, path in profiles.pairs(args.input).items()}
    def parse(text):
        keys = {s.strip() for s in text.split(",")}
        if not keys.issubset(profiles.COMPONENTS):
            raise ValueError("请检查组件名，可选 " + ", ".join(profiles.available_components()))
        return keys

    wanted = (parse(args.components) if args.components is not None
              else set(profiles.SCOPES[args.scope]).union(inputs))
    if args.include and args.components is not None:
        raise ValueError("--include 用于追加预设，不能和 --components 同时使用")
    for included in args.include or []:
        wanted.update(parse(included))
    for excluded in args.exclude or []:
        wanted.difference_update(parse(excluded))
    if not wanted or not wanted.issuperset(inputs):
        raise ValueError("请至少选择一项，并移除未选中组件的 --input")
    if args.rust_source != "current" and ("rust" not in wanted or "rust" in inputs):
        raise ValueError("--rust-source 需要选中 rust，不能同时指定 --input rust=路径")
    if args.sdk_source != "current" and "windows-sdk" not in wanted:
        raise ValueError("--sdk-source 需要选中 windows-sdk")
    if not args.name and args.sdk_source != "installed":
        raise ValueError("请在 pack export 后填写导出文件名，不含 .zip")
    if args.sdk_version is not None:
        from . import windows_sdk
        if args.sdk_source != "installed" or not windows_sdk.KIT_VERSION.fullmatch(args.sdk_version):
            raise ValueError("--sdk-version 仅用于 --sdk-source installed，请填写目录版本，例如 10.0.26100.0")
    profiles.check_platform(wanted)
    return [part for part in profiles.COMPONENTS if part in wanted], inputs


def tool(root, env, args, part, dest, source):
    """A missing local Rust receipt must never trigger an implicit download."""
    if part == "clt":
        from . import apple_tools
        return apple_tools.collect(dest, source, env)
    if part == "macos-sdk":
        from . import apple_sdk
        return apple_sdk.collect(dest, source)
    target = profiles.target()
    if part == "windows-sdk" and args.sdk_source == "installed":
        from . import windows_sdk
        return windows_sdk.collect(dest, source, True, origin="installed", version=args.sdk_version, env=env)
    if part == "msvc":
        # There is no automatic installer or download fallback for MSVC.
        return collect.collect(part, root, dest, env, target, True, source)
    if part == "rust":
        official = args.rust_source == "official"
        if official and not environment.permission(args, "官方 Rust 完整发行包"):
            raise ValueError("离线时无法下载官方 Rust，请选择提取本机工具或提供本地材料")
        return collect.collect(part, root, dest, env, target, not official, source)
    try:
        return collect.collect(part, root, dest, env, target, args.offline, source)
    except collect.MissingResource:
        if not environment.permission(args, part):
            raise
        online = env.copy()
        environment.offline_mode(online, False)
        return collect.collect(part, root, dest, online, target, False, source)


def info_revision(metadata, part):
    return metadata["components"][part].get("revision")


def export(root, env, args, prepare_runtime):
    from . import reports
    parts, inputs = select_parts(args)
    if args.sdk_source == "installed":
        # Stop before gathering unrelated tools or requesting network access.
        from . import windows_sdk
        windows_sdk.check_installed(inputs.get("windows-sdk"), args.sdk_version, env)
    profile = environment.choose_profile(root, args)
    if args.sdk_source != "current":
        profile["sources"]["windows-sdk"] = "system"
    if args.rust_source in ("installed", "official"):
        profile["sources"]["rust"] = "system"
    print("最终导出 · " + "、".join(parts + (["source"] if args.with_source else [])))
    environment.offline_mode(env, args.offline)
    for key in ("CLOUD_DRIVE_V8", "CLOUD_DRIVE_PLAYWRIGHT"):
        env.pop(key, None)
    required = [key for key in parts if key not in inputs]
    # Re-exporting an already packaged component needs no host collector.
    for part, dependency in (("cargo", "rust"), ("browser", "playwright"), ("playwright", "node")):
        collecting = (part in required and profile["sources"][part] == "system")
        if (collecting or (part == "browser" and part in inputs)) and dependency not in inputs and dependency not in required:
            required.append(dependency)
    paths, info = profiles.resolve(root, profile["sources"], required)
    target = profiles.target()
    environment.bind(root, env, paths, system_rust="rust" in required and "rust" not in paths)
    if any(part in paths for part in profiles.APPLE):
        from . import apple_tools
        apple_tools.bind(paths, env, target, build=False)
    metadata = {"target": target, "revision": vcs.revision(root, env), **lock_info(root / "Cargo.lock"),
                "components": {}}
    with tempfile.TemporaryDirectory(dir=root / ".work/tmp", prefix="bundle-") as scratch:
        stage = Path(scratch)
        output = {}
        if args.with_source:
            output["source"] = stage / "source"
            metadata["components"]["source"] = vcs.snapshot(root, output["source"], env)
        for part in parts:
            print(f"正在准备 {part}", flush=True)
            source = inputs.get(part)
            if part in paths:
                dest, record = paths[part], info[part]
                if part == "windows-sdk":
                    record = {"source": "official", **record}
                if part == "msvc":
                    from . import windows_msvc
                    print(windows_msvc.NOTICE, flush=True)
                if part in profiles.MEDIA and not assets.check(root, env, dest, part):
                    raise ValueError(f"所选包中的 {part} 不符合当前项目清单")
                if part == "v8":
                    env["CLOUD_DRIVE_V8"] = str(dest)
                    prepare_runtime(env, True, target=target)
            else:
                dest = directory(stage, part, create=True)
                if part == "v8":
                    if source:
                        env["CLOUD_DRIVE_V8"] = str(source)
                    try:
                        prepare_runtime(env, args.offline, target=target)
                    except environment.MissingRuntime:
                        if not environment.permission(args, part):
                            raise
                        prepare_runtime(env, False, target=target)
                    archive = Path(env["RUSTY_V8_ARCHIVE"])
                    shutil.copy(archive, dest / env["CLOUD_DRIVE_V8_FILENAME"])
                    record = {"version": json.loads((root / "tools/v8.json").read_text(encoding="utf-8"))["version"]}
                elif part in profiles.MEDIA or part == "fixtures":
                    record = assets.collect(root, env, args, part, dest, source)
                else:
                    record = tool(root, env, args, part, dest, source)
            if part in ("rust", "node", "playwright"):
                environment.bind(root, env, {part: dest})
            output[part] = dest
            metadata["components"][part] = record
        if "browser" in output and "playwright" in output:
            if not info_revision(metadata, "browser") or info_revision(metadata, "browser") != info_revision(metadata, "playwright"):
                raise ValueError("Playwright 与无头浏览器修订不匹配，请更换来源")
        versions = {"rustc" if k == "rust" else k: v for k, v in metadata["components"].items()
                    if k in ("rust", "node", "playwright", "browser")}
        effective = {**profile, "sources": {**profile["sources"], **dict.fromkeys(inputs, "explicit")}}
        for part in profiles.WINDOWS:
            if part in output and part not in paths:
                # Neither the NuGet SDK nor the extracted MSVC subset has
                # been exercised by a previous system-toolchain build.
                effective["sources"][part] = "explicit"
        metadata["evidence"] = reports.evidence(root, effective, versions, env, components=metadata["components"])
        print("正在校验并封装，原包和当前方案保持不变", flush=True)
        path = packages.create(root, output, metadata, args.name)
    print(f"已导出 {path}\nSHA-256  {digest(path)}\n使用 pack import 导入，原文件可单独保存。")


def source_zip(root, key):
    source = packages.deploy(root, key, "source")
    output = directory(root, "resources", "exports", create=True) / f"source-from-{key[:16]}.zip"
    with tempfile.TemporaryDirectory(dir=root / ".work/tmp") as temp:
        path = Path(temp) / "source.zip"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for item in sorted(source.rglob("*")):
                if item.is_file():
                    entry = zipfile.ZipInfo(item.relative_to(source).as_posix())
                    entry.external_attr = item.stat().st_mode << 16
                    entry.compress_type = zipfile.ZIP_DEFLATED
                    with archive.open(entry, "w") as dst, item.open("rb") as src:
                        shutil.copyfileobj(src, dst)
        if validate(output, False) and digest(path) != digest(output):
            raise ValueError(f"已存在不同文件，请先移走 {output}")
        path.replace(output)
    print(f"已取出源码 {output}")


def run(root, env, args, prepare_runtime):
    op = args.operation
    if op == "list":
        print("已导入包 · 唯一编号前 8 位以上可用作参数")
        for key, meta in packages.list_packs(root).items():
            print(key, json.dumps(meta.get("error") or meta["target"], ensure_ascii=False),
                  " ".join(meta["components"]))
        print("导出文件")
        for path in sorted(directory(root, "resources", "exports").glob("*.zip")):
            print(path)
    elif op == "import":
        key = packages.import_pack(root, Path(args.path).absolute(), args.sha256)
        print(f"导入并校验通过 · {key}")
        parts = packages.inspect_pack(root, key)["components"]
        if set(profiles.BUILD).issubset(parts):
            print(f"创建并使用离线方案可执行 env save local --package {key[:12]} --use")
        else:
            flags = " ".join(f"--set {part}={key[:12]}" for part in profiles.available_components() if part in parts)
            if flags:
                print(f"补充包可搭配已有方案，用实际方案名替换 BASE · env save local --base BASE {flags} --use")
    elif op == "export":
        export(root, env, args, prepare_runtime)
    else:
        key = profiles.identify(root, args.id)
        if op == "show":
            if args.interactive:
                print(f"资源包 {key}\nsource_runs 只记录来源环境，接收端验证请查看 env report")
            print(json.dumps(packages.inspect_pack(root, key), indent=2, ensure_ascii=False))
        elif op == "verify":
            packages.inspect_pack(root, key, verify=True)
            print("包和文件的摘要校验通过，构建与测试结果请另看 env report")
        elif op == "source":
            source_zip(root, key)
        else:
            if not args.yes:
                raise ValueError("清理部署或删除原包请加 --yes")
            if op == "remove":
                refs = profiles.references(root, key)
                if refs:
                    raise ValueError(f"请先修改或删除引用此包的方案 {', '.join(refs)}")
            print(f"正在回收部署副本 · {key[:12]}", flush=True)
            try:
                if op == "remove":
                    packages.remove(root, key)
                    print("已删除原包和部署副本，导出文件保留")
                else:
                    packages.purge(root, key)
                    print("已清理部署副本，原包和方案保留")
            except OSError as exc:
                raise ValueError(f"回收未完成，原包保留。解除占用或检查权限后重试 pack {op} {key} --yes · {exc}") from exc
    return 0
