"""Turn the effective selection into a standalone, independently importable ZIP."""
import json
from pathlib import Path
import shutil
import tempfile
import zipfile

from . import assets, collect, environment, packages, profiles, vcs
from .paths import digest, directory, validate


def select_parts(args):
    inputs = {key: Path(path).absolute() for key, path in profiles.pairs(args.input).items()}
    if args.components is not None:
        wanted = {s.strip() for s in args.components.split(",")}
        if not wanted.issubset(profiles.COMPONENTS):
            raise ValueError("请检查组件名，可选 " + ", ".join(profiles.COMPONENTS))
    else:
        wanted = set(profiles.SCOPES[args.scope])
    wanted.update(inputs)
    return [part for part in profiles.COMPONENTS if part in wanted], inputs


def export(root, env, args, prepare_runtime):
    from . import reports
    parts, inputs = select_parts(args)
    profile = environment.choose_profile(root, args)
    environment.offline_mode(env, args.offline)
    for key in ("CLOUD_DRIVE_V8", "CLOUD_DRIVE_PLAYWRIGHT"):
        env.pop(key, None)
    required = [key for key in parts if key not in inputs]
    # Selecting only cargo or browser still uses the configured collector.
    for part, dependency in (("cargo", "rust"), ("browser", "playwright"), ("playwright", "node")):
        if part in required and dependency not in inputs and dependency not in required:
            required.append(dependency)
    paths, info = profiles.resolve(root, profile["sources"], required)
    target = profiles.target()
    environment.bind(root, env, paths)
    metadata = {"target": target, "revision": vcs.revision(root), "lock": digest(root / "Cargo.lock"),
                "components": {}, "evidence": reports.evidence(root, profile)}
    with tempfile.TemporaryDirectory(dir=root / ".work/tmp", prefix="bundle-") as scratch:
        stage = Path(scratch)
        output = {}
        if args.with_source:
            output["source"] = stage / "source"
            metadata["components"]["source"] = vcs.snapshot(root, output["source"])
        for part in parts:
            print(f"正在准备 {part}", flush=True)
            source = inputs.get(part)
            if part in paths:
                dest, record = paths[part], info[part]
            else:
                dest = directory(stage, part, create=True)
                if part == "v8":
                    if source:
                        env["CLOUD_DRIVE_V8"] = str(source)
                    try:
                        prepare_runtime(env, args.offline)
                    except environment.MissingRuntime:
                        if not environment.permission(args, part):
                            raise
                        prepare_runtime(env, False)
                    archive = Path(env["RUSTY_V8_ARCHIVE"])
                    shutil.copy(archive, dest / archive.name)
                    record = {"version": json.loads((root / "tools/v8.json").read_text(encoding="utf-8"))["version"]}
                elif part in profiles.MEDIA or part == "fixtures":
                    record = assets.collect(root, env, args, part, dest, source)
                else:
                    record = collect.collect(part, root, dest, env, target, args.offline, source)
            if part in ("rust", "node", "playwright"):
                environment.bind(root, env, {part: dest})
            output[part] = dest
            metadata["components"][part] = record
        if "browser" in output and "playwright" in output:
            if metadata["components"]["browser"]["revision"] != metadata["components"]["playwright"]["revision"]:
                raise ValueError("Playwright 与无头浏览器修订不匹配，请更换来源")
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
        print(f"导入并校验通过 · {key}\n创建并使用离线方案可执行 env save local --package {key[:12]} --use")
    elif op == "export":
        export(root, env, args, prepare_runtime)
    else:
        key = profiles.identify(root, args.id)
        if op == "show":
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
            packages.purge(root, key)
            if op == "remove":
                packages.remove(root, key)
                print("已删除原包和部署副本，导出文件保留")
            else:
                print("已清理部署副本，原包和方案保留")
    return 0
