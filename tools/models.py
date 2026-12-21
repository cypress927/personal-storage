#!/usr/bin/env python3
"""Install or verify optional, pinned, offline analysis resources."""

import argparse
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import stat
import sys
import tarfile
import tempfile
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler


ROOT = Path(__file__).resolve().parents[1]
SOURCES = json.loads(Path(__file__).with_name("model-sources.json").read_text(encoding="utf-8"))


# The server's web installer only manages the visual packs in models.json.
# The repository tool adds speech to that list for the same checks and staging.
SPEECH = dict(name="ggml-base.bin", pack="speech", size=147951465,
              sha256="60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe",
              url="https://huggingface.co/ggerganov/whisper.cpp/resolve/"
                  "5359861c739e955e79d9a303bcbc70fb988958b1/ggml-base.bin")


def manifest(root):
    files = json.loads((root / "tools/models.json").read_text(encoding="utf-8"))
    files.append(SPEECH)
    for item in files:
        name = item["name"]
        if name in ("", ".", "..") or Path(name).name != name:
            raise ValueError(f"模型清单无效 · {name}")
    return files


class ModelRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if (urlsplit(req.full_url).hostname not in SOURCES["redirects"]
                or dest.scheme != "https" or dest.hostname not in SOURCES["redirects"]
                or dest.port not in (None, 443) or dest.username is not None
                or dest.password is not None):
            raise ValueError("模型下载地址跳转到未授权的来源")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def safe(path, directory=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    check = stat.S_ISDIR if directory else stat.S_ISREG
    if (not check(info.st_mode) or os.path.ismount(path)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"需要普通文件或目录，拒绝链接和挂载点 {path}")
    return True


def ensure(directory):
    if not safe(directory, True):
        directory.mkdir()


def digest(stream):
    h = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        h.update(block)
    return h.hexdigest()


def valid(folder, item):
    path = folder / item["name"]
    if not safe(path) or path.stat().st_size != item["size"]:
        return False
    with path.open("rb") as handle:
        return digest(handle) == item["sha256"]


def copy(stream, dest, limit, *, progress=False):
    total = limit
    report = 16 * 1024 * 1024
    with dest.open("xb") as out:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            if len(block) > limit:
                raise ValueError(f"文件超过预期大小 {dest.name}")
            out.write(block)
            limit -= len(block)
            if progress and total - limit >= report:
                print(f"{dest.name} · {(total-limit)/1e6:.0f} / {total/1e6:.0f} MB", flush=True)
                report += 16 * 1024 * 1024
        if limit:
            raise ValueError(f"文件不完整 {dest.name}")


def download(url, dest, limit):
    print(f"正在获取 {dest.name}", flush=True)
    with build_opener(ModelRedirects()).open(url, timeout=90) as response:
        if not response.geturl().startswith("https://"):
            raise ValueError("仅支持 HTTPS 下载")
        copy(response, dest, limit, progress=True)


def local_copy(item, dest):
    """A partial pack may still contain individual files worth reusing."""
    for base in (ROOT, ROOT / ".work/media"):
        folder = base / "models"
        if (folder != dest and safe(base, True) and safe(folder, True) and valid(folder, item)):
            return folder
    return None


def stage(item, scratch, source):
    name, pack, limit = item["name"], item["pack"], item["size"]
    dest = scratch / name
    if source:
        if not safe(source / name):
            raise ValueError(f"本地模型包缺少 {name}")
        with (source / name).open("rb") as f:
            copy(f, dest, limit)
    elif "url" in item or name in SOURCES["urls"]:
        download(item.get("url") or SOURCES["urls"][name], dest, limit)
    else:
        package = SOURCES["archives"][pack]
        archive = scratch / (pack + ".tgz")
        if not archive.exists():
            download(package["url"], archive, package["size"])
            with archive.open("rb") as f:
                if digest(f) != package["sha256"]:
                    raise ValueError(f"{archive.name} 校验失败")
        member = package["members"][name]
        with tarfile.open(archive, "r:gz") as tar:
            info = tar.getmember(member)
            if not info.isfile():
                raise ValueError(f"不支持的包内容 {name}")
            with tar.extractfile(info) as f:
                copy(f, dest, limit)
    if not valid(scratch, item):
        raise ValueError(f"{name} SHA-256 校验失败，请重新安装")


def run():
    parser = argparse.ArgumentParser(description="获取或检查云盘本地分析模型。仅 install 会联网")
    parser.add_argument("command", choices=("install", "verify"))
    parser.add_argument("pack", choices=("faces", "clip", "speech", "all"), nargs="?", default="all")
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--directory", type=Path, help="在指定目录内准备 models/")
    where.add_argument("--dist", action="store_true", help="使用 dist/models 目录")
    parser.add_argument("--from-dir", type=Path, help="用本地资源目录离线安装")
    parser.add_argument("--offline", action="store_true", help="只复用本机已有资源")
    args = parser.parse_args()
    expected = [item for item in manifest(ROOT) if args.pack in ("all", item["pack"])]
    if not expected:
        raise ValueError("无效的模型清单")
    dest = (args.directory or (ROOT / "dist" if args.dist else ROOT)) / "models"
    if args.directory:
        if ".." in args.directory.parts:
            raise ValueError("目标目录不能含上级跳转")
        for path in reversed([args.directory.absolute(), *args.directory.absolute().parents]):
            if path.parent != path and not safe(path, True):
                raise ValueError("目标目录不存在")
    if args.dist:
        safe(dest.parent, True)
    safe(dest, True)
    missing = [item for item in expected if not valid(dest, item)]
    if missing and args.command == "verify":
        raise ValueError("缺少或损坏的资源 " + "、".join(i["name"] for i in missing))
    if missing:
        if args.from_dir and not safe(args.from_dir, True):
            raise ValueError("找不到指定的本地资源目录")
        ensure(ROOT / ".work")
        # Never replace a file before the complete requested set verifies.
        with tempfile.TemporaryDirectory(prefix="models-", dir=ROOT / ".work") as scratch:
            for index, item in enumerate(missing, 1):
                source = args.from_dir or local_copy(item, dest)
                if not source and args.offline:
                    raise ValueError(f"本地缺少或损坏 {item['name']}，请去掉 --offline 重试")
                action = "复用" if source else "下载"
                print(f"[{index}/{len(missing)}] {action}并校验 {item['name']}", flush=True)
                stage(item, Path(scratch), source)
            if args.dist:
                ensure(dest.parent)
            elif args.directory:
                safe(dest.parent, True)
            ensure(dest)
            for item in missing:
                path = dest / item["name"]
                safe(path)
                os.replace(Path(scratch) / path.name, path)
    print(f"模型校验通过 · {args.pack} · 共 {len(expected)} 项 · {dest}")


if __name__ == "__main__":
    try:
        run()
    except (OSError, ValueError, HTTPException, tarfile.TarError, KeyError) as issue:
        print(f"操作未完成，{issue}", file=sys.stderr)
        sys.exit(1)
