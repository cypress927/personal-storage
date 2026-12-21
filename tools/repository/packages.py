"""Immutable offline packages. Callers hold the repository lock for mutations.

Only the JSON records and raw objects named by SHA-256 are read from ZIP.
A file name in a component is always relative to its own new, empty directory.
An archive never supplies installation commands or links.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time
import unicodedata
import zipfile
import zlib

from .paths import digest as _hash, directory, load, save_json, validate


MAX_FILES = 250_000
MAX_BYTES = 64 * 1024**3  # Includes expanded copies of deduplicated files.
MAX_INDEX = 128 * 1024**2
MAX_MANIFEST = 1024**2
SHA = re.compile(r"[a-f0-9]{64}")
DEVICE = re.compile(r"CON|AUX|PRN|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]", re.I)


def _identifier(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise ValueError("资源包编号或文件摘要应为 64 位小写 SHA-256")
    return value


def validate_segment(name):
    if (not name or name.endswith((".", " ")) or len(name.encode("utf-8")) > 255
            or DEVICE.fullmatch(name.split(".")[0].rstrip())
            or re.search(r'[\x00-\x1f\\/:*?"<>|\ud800-\udfff]', name)):
        raise ValueError(f"资源包中有不安全的路径名称 {name!r}")


def _name(name):
    if not isinstance(name, str) or not re.fullmatch(r"\w[\w.-]{0,95}", name):
        raise ValueError("名称请使用 1 至 96 个字母、汉字、数字、下划线、连字符或中间的点")
    validate_segment(name)
    return name


def check_resource_dirs(parts, path):
    """Reject directory pairs that cleanup must protect, before staging them."""
    parent = ""
    for name in parts:
        if parent.lower() == "data" and name.lower() in {"state", "objects", "staging", "backups"}:
            raise ValueError(f"路径与受保护的运行数据目录重合，请核对并另选材料或先迁出 {path}")
        parent = name


def _tree(folder, *, deleting=False, include_dirs=False):
    def fail(error):
        raise error

    if not validate(folder, True):
        raise ValueError(f"未找到资源目录 {folder}")
    for parent, dirs, names in os.walk(folder, onerror=fail):
        current = Path(parent)
        dirs.sort()
        for name in dirs:
            child = current / name
            check_resource_dirs((current.name, name), child)
            validate(child, True)
        if include_dirs:
            yield current
        for name in sorted(names):
            path = current / name
            validate(path, False, deleting=deleting)
            yield path


def _transfer(source, output=None, limit=MAX_BYTES):
    digest = hashlib.sha256()
    size = 0
    for block in iter(lambda: source.read(1024 * 1024), b""):
        size += len(block)
        if size > limit:
            raise ValueError("资源超过大小限制")
        digest.update(block)
        if output is not None:
            output.write(block)
    return size, digest.hexdigest()


def _file(path, *, archive=None, seen=None):
    """Fingerprint once. Buffer small source files so export needn't reopen them."""
    with path.open("rb") as source:
        info = os.fstat(source.fileno())
        data = source.read(info.st_size + 1) if info.st_size <= 1024 * 1024 else None
        if data is None:
            size, digest = _transfer(source)
        else:
            size, digest = len(data), hashlib.sha256(data).hexdigest()
        if size != info.st_size:
            raise ValueError(f"打包时资源已改变，请重试 {path}")
        if archive is not None and digest not in seen:
            seen.add(digest)
            name = "objects/" + digest
            if path.suffix.lower() in (".gz", ".tgz", ".xz", ".zip", ".nupkg"):
                # Already compressed, including the large V8 and Rust downloads.
                name = zipfile.ZipInfo(name)
            with archive.open(name, "w", force_zip64=True) as obj:
                if data is not None:
                    obj.write(data)
                else:
                    source.seek(0)
                    if _transfer(source, obj) != (size, digest):
                        raise ValueError(f"打包时资源已改变，请重试 {path}")
    return {"sha256": digest, "size": size, "executable": bool(info.st_mode & 0o111)}


def component_path(base, part):
    # Node looks up transitive dependencies in ancestor node_modules before NODE_PATH.
    # Keep the ZIP unchanged and resolve Playwright and its core as local siblings.
    return base / ("node_modules" if part == "playwright" else part)


def _components(metadata):
    parts = metadata.get("components") if isinstance(metadata, dict) else None
    if (not isinstance(parts, dict) or not parts or not isinstance(metadata.get("target"), str)
            or not metadata["target"].isprintable() or "error" in metadata
            or not all(isinstance(v, dict) for v in parts.values())):
        raise ValueError("资源包的组件清单或目标平台无效")
    names = {_name(key) for key in parts}
    if any(key.casefold() == "node_modules" for key in names):
        raise ValueError("node_modules 是 Playwright 的保留目录")
    _check_paths(names)
    return names


def _check_paths(files, *, component=""):
    # Catch file/parent conflicts and aliases even on a case-sensitive export host.
    seen = {}
    for path in files:
        parts = path.split("/")
        if len(parts) > 100 or len(path) > 4096:
            raise ValueError("资源路径过深或过长")
        check_resource_dirs((component, *parts[:-1]), path)
        current = seen
        for index, name in enumerate(parts):
            validate_segment(name)
            key = unicodedata.normalize("NFC", name).casefold()
            leaf = index == len(parts) - 1
            original, children = current.setdefault(key, (name, None if leaf else {}))
            if original != name or (children is None) != leaf:
                raise ValueError(f"资源包内有名称冲突 {path}")
            current = children


def _objects(contents, components):
    if not isinstance(contents, dict) or contents.keys() != components:
        raise ValueError("组件与资源清单不一致")
    sizes = {}
    count = total = 0
    for component, files in contents.items():
        if not isinstance(files, dict) or not files:
            raise ValueError("资源包包含空组件或错误的文件清单")
        count += len(files)
        if count > MAX_FILES:
            raise ValueError("资源包展开后的文件数量超出限制")
        _check_paths(files, component=component)
        for item in files.values():
            if (not isinstance(item, dict) or type(item.get("size")) is not int
                    or item["size"] < 0 or not isinstance(item.get("executable"), bool)):
                raise ValueError("资源包中的文件信息无效")
            digest = _identifier(item.get("sha256"))
            total += item["size"]
            if total > MAX_BYTES or sizes.setdefault(digest, item["size"]) != item["size"]:
                raise ValueError("资源包展开后过大或文件长度冲突")
    return sizes


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"资源包清单存在重复项 {key!r}")
        result[key] = value
    return result


def _read(archive, name, limit):
    if name not in archive.namelist() or archive.getinfo(name).file_size > limit:
        raise ValueError(f"资源包缺少清单或清单过大 {name}")
    return json.loads(archive.read(name).decode("utf-8"), object_pairs_hook=_unique)


def _write(archive, name, data, limit):
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    if len(encoded) > limit:
        raise ValueError(f"资源包清单过大 {name}")
    # ZipFile.open(name, 'w') uses a fixed timestamp, unlike writestr.
    with archive.open(name, "w") as writer:
        writer.write(encoded)


def _unpack(archive, digest, size, writer=None):
    with archive.open("objects/" + digest) as source:
        if _transfer(source, writer, size) != (size, digest):
            raise ValueError(f"资源对象长度或 SHA-256 校验失败 {digest}")


@contextmanager
def _archive(path, *, verify=False, index=False):
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_FILES + 3 or len(entries) != len(set(archive.namelist())):
                raise ValueError("资源包内有过多或重复的 ZIP 条目")
            if any(e.orig_filename != e.filename or e.flag_bits & 0x61
                   or e.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                   or stat.S_IFMT(e.external_attr >> 16) not in (0, stat.S_IFREG) for e in entries):
                raise ValueError("资源包内有不支持的 ZIP 条目")
            info = _read(archive, "manifest.json", MAX_MANIFEST)
            if not isinstance(info, dict) or type(info.get("version")) is not int or info["version"] != 1:
                raise ValueError("无法识别资源包版本，请使用匹配的仓库工具")
            components = _components(info.get("metadata"))
            metadata = info["metadata"]
            if "validation" in metadata:
                raise ValueError("验证记录应独立于材料清单")
            if "validation.json" in archive.namelist():
                record = _read(archive, "validation.json", MAX_MANIFEST)
                if not isinstance(record, dict):
                    raise ValueError("环境验证记录无效")
                metadata["validation"] = record
            contents = None
            if verify or index:
                contents = _read(archive, "contents.json", MAX_INDEX)
                sizes = _objects(contents, components)
                if "validation" in metadata and metadata["validation"].get("materials") != _materials(archive):
                    raise ValueError("全面测试记录与包内材料不一致")
                expected = {"objects/" + digest: size for digest, size in sizes.items()}
                actual = {e.filename: e.file_size for e in entries
                          if e.filename not in ("manifest.json", "contents.json", "validation.json")}
                if actual != expected:
                    raise ValueError("资源包内的对象与清单不符")
                if verify:
                    for digest, size in sizes.items():
                        _unpack(archive, digest, size)
            yield archive, info["metadata"], contents
    except (zipfile.BadZipFile, EOFError, zlib.error, RecursionError, NotImplementedError) as exc:
        raise ValueError(f"资源包格式错误或内容损坏 {path}") from exc


_STAGE_COMMANDS = {
    "browser": "浏览器测试",
    "import": "pack import",
    "export": "pack export",
    "bundle": "env prepare",
    "git": "git export",
}


def _stage_owner(folder):
    info = folder.stat()
    return {"name": folder.name, "device": info.st_dev, "inode": info.st_ino}


def _finish_stage(record, operation, *, current=None, inputs=()):
    """Retain ownership until the last byte has been removed, even across restarts."""
    try:
        owner = load(record)
    except ValueError as exc:
        raise ValueError(f"暂存记录损坏，请先核对并另存后移出 {record}") from exc
    if owner is None and current is None:
        return
    name = (owner or {}).get("name")
    if (not isinstance(name, str) or not re.fullmatch(operation + "-[0-9a-f]{16}", name)
            or set(owner) != {"name", "device", "inode"}
            or any(type(owner[key]) is not int for key in ("device", "inode"))
            or (current is not None and name != current.name)):
        raise ValueError(f"暂存目录归属不明，请先核对 {record}")
    folder = record.parent / name
    try:
        if validate(folder, True):
            if owner != _stage_owner(folder):
                raise ValueError(f"暂存目录已被替换，请先核对 {folder} 和 {record}")
            if any(path.resolve().is_relative_to(folder.resolve()) for path in inputs):
                raise ValueError(f"所选材料位于待清理目录 {folder}，请先另存到其他位置并从该位置重试")
            if operation not in ("bundle", "browser") and any(
                    p.name != operation + ".zip" or not validate(p, False) for p in folder.iterdir()):
                raise ValueError(f"暂存目录含未知文件，请先核对 {folder}")
            _discard(folder)
        record.unlink()
    except OSError as exc:
        command = _STAGE_COMMANDS[operation]
        error = PermissionError if isinstance(exc, PermissionError) else OSError
        raise error(f"暂存清理未完成 {folder}。已发布的文件保留，解除占用或检查权限后重试 {command} · {exc}") from exc


@contextmanager
def staging(root, operation, *, inputs=()):
    """One stage per operation under the repository lock. Collection wraps export."""
    if operation not in _STAGE_COMMANDS:
        raise ValueError("未知的资源包暂存操作")
    parent = directory(root, ".work", "tmp", create=True)
    record = parent / f".pack-{operation}.json"
    _finish_stage(record, operation, inputs=inputs)
    folder = parent / (operation + "-" + os.urandom(8).hex())
    folder.mkdir(mode=0o700)
    try:
        save_json(record, _stage_owner(folder))
    except BaseException:
        folder.rmdir()
        raise
    try:
        yield folder
    finally:
        _finish_stage(record, operation, current=folder)


def create(root, parts, metadata, name=None):
    """Write a single portable copy of each distinct object. Never mutate input."""
    if name is not None:
        _name(name)
    components = _components(metadata)
    if parts.keys() != components:
        raise ValueError("导出的组件与清单不一致")
    contents = {}
    seen = set()
    with staging(root, "export", inputs=parts.values()) as scratch:
        path = scratch / "export.zip"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as out:
            _write(out, "manifest.json", {"version": 1, "metadata": metadata}, MAX_MANIFEST)
            for key, folder in sorted(parts.items()):
                if name is None:
                    print(f"正在保存本机环境 · {key}", flush=True)
                files = contents[key] = {}
                for p in _tree(folder):
                    files[p.relative_to(folder).as_posix()] = _file(p, archive=out, seen=seen)
            _objects(contents, components)
            _write(out, "contents.json", contents, MAX_INDEX)
        if name is None:
            key = _hash(path)
            dest = directory(root, "resources", "packages", create=True) / (key + ".zip")
            if not validate(dest, False) or _hash(dest) != key:
                os.replace(path, dest)
            return dest
        return _publish(root, path, name)


def _publish(root, path, name):
    dest = directory(root, "resources", "exports", create=True) / (_name(name) + ".zip")
    if validate(dest, False):
        if _hash(dest) != _hash(path):
            raise ValueError(f"同名导出文件已有不同内容，请改用其他名称 {dest}")
    else:
        os.replace(path, dest)
    return dest


def _materials(archive):
    # Bind both the component versions and every file to the recorded run.
    value = hashlib.sha256()
    for name in ("manifest.json", "contents.json"):
        value.update(hashlib.sha256(archive.read(name)).digest())
    return value.hexdigest()


def check_snapshot(root, key, *, require_deployed=False):
    """Recheck bytes used during the test. Never repair them during validation."""
    with _archive(_stored(root, key, True), index=True) as (archive, _, contents):
        base = deployment(root, key)
        for part, files in contents.items():
            folder = component_path(base, part)
            if validate(folder, True):
                _check_deployment(folder, files)
            elif require_deployed:
                raise ValueError(f"全面测试期间缺少 {part}，请重新获取本机环境或重新导入环境包后再测试")
        return _materials(archive)


def publish_verified(root, key, name, record):
    """Append the result to a checked copy. Do not recollect or recompress inputs."""
    _name(name)
    with staging(root, "export") as stage:
        path = stage / "export.zip"
        with path.open("xb") as writer:
            copy_pack(root, key, writer)
        with zipfile.ZipFile(path, "a") as archive:
            if "validation.json" in archive.namelist():
                raise ValueError("此包已经是交付包，请直接使用原文件")
            if record.get("materials") != _materials(archive):
                raise ValueError("全面测试记录与包内材料不一致")
            _write(archive, "validation.json", record, MAX_MANIFEST)
        return _publish(root, path, name)


def import_pack(root, path, expected=None, *, check=None):
    path = Path(path)
    if not validate(path, False):
        raise ValueError(f"没有找到资源包 {path}")
    if expected is not None:
        _identifier(expected)
    with staging(root, "import", inputs=[path]) as scratch:
        copy = scratch / "import.zip"
        with path.open("rb") as src, copy.open("xb") as out:
            _, digest = _transfer(src, out, MAX_BYTES + MAX_INDEX * 2)
        if expected is not None and expected != digest:
            raise ValueError("资源包与提供的 SHA-256 不一致")
        with _archive(copy, verify=True) as (_, metadata, _contents):
            if check is not None:
                check(metadata)
        # A later acquisition can retire these internal files. Never treat
        # them as an independent user-owned ZIP that must survive that step.
        source = path.resolve()
        for internal in (".work/environments", ".work/pending", "resources/packages"):
            if source.is_relative_to((root / internal).resolve()):
                raise ValueError(f"所选环境包位于仓库工具的内部目录 {internal}，请先另存到其他位置再导入")
        dest = directory(root, "resources", "packages", create=True) / (digest + ".zip")
        if not validate(dest, False) or _hash(dest) != digest:
            os.replace(copy, dest)
    return digest


def _stored(root, digest, verify):
    _identifier(digest)
    folder = directory(root, "resources", "packages")
    if not validate(folder / (digest + ".zip"), False):
        raise ValueError(f"未找到当前环境，请重新获取本机环境或重新导入环境包 · {digest}")
    path = folder / (digest + ".zip")
    if verify and _hash(path) != digest:
        raise ValueError(f"资源包已变化，请重新获取本机环境或重新导入环境包 · {digest}")
    return path


def inspect_pack(root, id, verify=False):
    with _archive(_stored(root, id, verify), verify=verify) as (_, info, _contents):
        return info


def copy_pack(root, id, output):
    """Stream the imported ZIP unchanged, checking the bytes actually copied."""
    with _stored(root, id, False).open("rb") as source:
        if _transfer(source, output, MAX_BYTES + MAX_INDEX * 2)[1] != id:
            raise ValueError(f"资源包已变化，请重新获取本机环境或重新导入环境包 · {id}")


def component_index(root, id, component):
    """Preview the file list without deploying. Deployment checks the package digest."""
    with _archive(_stored(root, id, False), index=True) as (_, _, contents):
        if component not in contents:
            raise ValueError(f"资源包 {id[:12]} 不含 {component}")
        return contents[component]


def list_packs(root):
    folder = directory(root, "resources", "packages")
    result = {}
    if folder.exists():
        for path in sorted(folder.glob("*.zip")):
            if SHA.fullmatch(path.stem):
                try:
                    result[path.stem] = inspect_pack(root, path.stem)
                except (ValueError, OSError) as error:
                    result[path.stem] = {"components": {}, "error": str(error)}
    return result


def _check_deployment(folder, files):
    """Show the first discrepancy. A build, test or export must not repair it."""
    def mismatch(name, reason):
        raise ValueError(f"{folder.name} 展开文件与原包不一致 · {reason} {folder.name}/{name}。"
                         "请在「获取环境」中重新获取本机环境或重新导入环境包")

    present = {path.relative_to(folder).as_posix(): path for path in _tree(folder, deleting=True)}
    if files.keys() != present.keys():
        extra = present.keys() - files.keys()
        if extra:
            mismatch(min(extra), "新增文件")
        mismatch(min(files.keys() - present.keys()), "缺少文件")

    def check(name):
        actual = _file(present[name])
        expected = files[name]
        if actual != expected:
            reason = "可执行权限已变化" if actual["executable"] != expected["executable"] else "文件内容已变化"
            mismatch(name, reason)

    # On Windows, opening tens of thousands of SDK and vendor files serially
    # dominates repeat builds. Bound pending work and still hash every byte.
    if os.name == "nt" and len(files) >= 512:
        from concurrent.futures import ThreadPoolExecutor
        names = list(present)
        with ThreadPoolExecutor(max_workers=8) as pool:
            for i in range(0, len(names), 512):
                list(pool.map(check, names[i:i + 512]))
    else:
        for name in present:
            check(name)


def _move(source, destination):
    # An indexer can briefly hold a newly staged directory. Do not retry
    # other failures, and surface persistent locks to the recovery code.
    for delay in (0.05, 0.15, 0.30, None):
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            if delay is None or getattr(exc, "winerror", None) not in (5, 32):
                raise
            time.sleep(delay)


def deployment(root, id, *, create=False):
    """One ownership marker on all platforms. Short names also help Windows tools."""
    _identifier(id)
    parent = directory(root, ".work", "environments", create=create)
    folder = parent / id[:20]
    if validate(folder, True):
        if load(folder / ".package.json") != {"sha256": id}:
            raise ValueError(f"部署目录归属不明或编号前缀冲突，请先检查并另存后移出 {folder}")
    elif create:
        # Publish the name and its proof of ownership together. Never adopt an
        # empty, unmarked directory left by an interrupted older implementation.
        with tempfile.TemporaryDirectory(dir=parent) as tmp:
            stage = Path(tmp) / "base"
            stage.mkdir()
            save_json(stage / ".package.json", {"sha256": id})
            _move(stage, folder)
    return folder


def _pending(root, id, *, create=False):
    """Keep the identity outside both trees so even a partial delete is retryable."""
    _identifier(id)
    parent = directory(root, ".work", "pending", create=create)
    slot = parent / id[:20]
    return slot, slot.with_suffix(".json")


def _discard(folder):
    # Revalidate on every retry. Clearing a read-only hard link would change
    # attributes outside this tree, so _tree rejects it before any mutation.
    # POSIX unlink requires write and search permission on the directory,
    # not write permission on its files. Preserve all existing mode bits.
    changes = []
    needed = stat.S_IWRITE if os.name == "nt" else stat.S_IWUSR | stat.S_IXUSR
    try:
        for path in _tree(folder, deleting=True, include_dirs=True):
            mode = path.lstat().st_mode
            if (os.name == "nt" or stat.S_ISDIR(mode)) and mode & needed != needed:
                changes.append((path, stat.S_IMODE(mode) | needed))
        for path, mode in changes:
            path.chmod(mode)
        shutil.rmtree(folder)
    except PermissionError as exc:
        raise PermissionError(f"无法回收 {folder}，解除占用或检查目录权限后重试原操作 · {exc}") from exc


def _finish(root, id):
    slot, record = _pending(root, id)
    owner = load(record)
    present = validate(slot, True)
    if owner is None and not present:
        return
    if not owner or owner.get("sha256") != id or set(owner) != {"sha256", "component"}:
        raise ValueError(f"待清理目录归属不明，请检查并另存后移出 {slot} 和 {record}")
    key = owner["component"]
    if key is not None:
        _name(key)
    if present:
        allowed = {"new"} if key else {"old"}
        if any(p.name not in allowed for p in slot.iterdir()):
            raise ValueError(f"待清理目录含未知文件，请先核对 {slot}")
        old, fresh = slot / "old", slot / "new"
        if validate(old, True):
            if load(old / ".package.json") not in (None, {"sha256": id}):
                raise ValueError(f"待清理目录与记录归属不符，请先核对 {old} 和 {record}")
            _discard(old)
        if validate(fresh, True):
            _discard(fresh)
        slot.rmdir()
    record.unlink()


@contextmanager
def _exchange(root, id, key=None):
    """One in-flight change per package, serialized by the repository lock."""
    slot, record = _pending(root, id, create=True)
    if validate(record, False) or validate(slot, True):
        raise ValueError(f"上次回收尚未完成，请重试并检查 {slot}")
    save_json(record, {"sha256": id, "component": key})
    try:
        slot.mkdir()
    except OSError:
        # A directory created by another actor is not ours to recover.
        record.unlink()
        raise
    try:
        yield slot
    finally:
        _finish(root, id)


def deploy_many(root, id, components, *, problems=None):
    """Expand absent components. Only an explicit acquisition resets cached inputs."""
    _finish(root, id)
    paths = {}
    with _archive(_stored(root, id, True), index=True) as (archive, _, contents):
        selected = list(dict.fromkeys(components))
        missing = [key for key in selected if key not in contents]
        if missing:
            raise ValueError("资源包缺少组件 " + "、".join(missing))
        base = deployment(root, id, create=True)
        for key in selected:
            dest = component_path(base, key)
            files = contents[key]
            try:
                exists = validate(dest, True)
                if exists:
                    _check_deployment(dest, files)
                elif dest != base / key and validate(base / key, True):
                    # Keep one verified copy when moving Playwright to Node's lookup directory.
                    _check_deployment(base / key, files)
                    _move(base / key, dest)
                    exists = True
            except (OSError, ValueError) as exc:
                # Only local test selection can report individual damaged copies.
                # Never return their paths or replace them with another source.
                if problems is None:
                    raise
                problems[key] = str(exc)
                continue
            paths[key] = dest
            if exists:
                continue
            with _exchange(root, id, key) as scratch:
                fresh = scratch / "new"
                parents = set()
                for name, item in files.items():
                    p = fresh / name
                    if p.parent not in parents:
                        p.parent.mkdir(parents=True, exist_ok=True)
                        parents.add(p.parent)
                    with p.open("xb") as writer:
                        _unpack(archive, item["sha256"], item["size"], writer)
                    p.chmod(0o755 if item["executable"] else 0o644)
                _move(fresh, dest)
    return paths


def deploy(root, id, component):
    return deploy_many(root, id, [component])[component]


def copy_for_run(root, key, component, dest):
    """Give a self-modifying tool private files and verify them before launch."""
    files = component_index(root, key, component)
    source = component_path(deployment(root, key), component)
    for path in _tree(source):
        target = dest / path.relative_to(source)
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copy(path, target)
    _check_deployment(dest, files)


def refresh_deployment(root, id):
    """Reacquisition invalidates this exact deployment, even for identical bytes.

    The next command expands only what it needs from the acquired archive.
    Validate every owned tree before moving anything. Leave all ZIPs in place.
    """
    _finish(root, id)
    # deployment() requires the full digest in the ownership marker. Older
    # unmarked directories are neither used nor removed.
    folder = deployment(root, id)
    if folder.exists():
        for _ in _tree(folder, deleting=True):
            pass
        with _exchange(root, id) as slot:
            _move(folder, slot / "old")


def remove(root, id, *, archive_only=False):
    """Caller releases a previously owned private package, never a user's export."""
    path = directory(root, "resources", "packages") / (_identifier(id) + ".zip")
    if not validate(path, False):
        if not archive_only:
            refresh_deployment(root, id)
        return
    original = path.lstat()
    if _hash(path) != id:
        raise ValueError(f"文件与原环境不一致，已保留 {path}")
    if not archive_only:
        refresh_deployment(root, id)
    if validate(path, False):
        # Retiring a large SDK can take time. Do not unlink a replacement.
        current = path.lstat()
        if (not os.path.samestat(original, current) or original.st_size != current.st_size
                or original.st_mtime_ns != current.st_mtime_ns):
            raise ValueError(f"回收期间文件有变化，已保留 {path}")
        path.unlink()
