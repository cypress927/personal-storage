#!/usr/bin/env python3
"""Install or verify optional, pinned, offline photo analysis resources."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tarfile
import tempfile
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
CLIP = ("https://huggingface.co/Xenova/chinese-clip-vit-base-patch16/resolve/"
        "f26904860903e70e050b8f48255e5f48401816e9/")
FACE = ("https://raw.githubusercontent.com/justadudewhohacks/face-api.js/"
        "a86f011d72124e5fb93e59d5c4ab98f699dd5c9c/weights/")
URLS = {
    "clip.onnx": CLIP + "onnx/model_quantized.onnx",
    "vocab.txt": CLIP + "vocab.txt",
    "clip-LICENSE": "https://raw.githubusercontent.com/OFA-Sys/Chinese-CLIP/master/MIT-LICENSE.txt",
    "ort-LICENSE": "https://raw.githubusercontent.com/microsoft/onnxruntime/v1.22.0/LICENSE",
}
ARCHIVES = {
    "faces": (
        "https://registry.npmjs.org/face-api.js/-/face-api.js-0.22.2.tgz",
        "db4d2c5d08957cf761b092de2df733ab4c8ad7d4d4e8906b7c6924a6ed0604dd",
        803554,
    ),
    "clip": (
        "https://registry.npmjs.org/onnxruntime-web/-/onnxruntime-web-1.22.0.tgz",
        "e293551f9d36d003e293d0f2937fee7b3dfdcef76d71d1449b55e2d4157c7aea",
        20387966,
    ),
}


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


def copy(stream, dest, limit):
    with dest.open("xb") as out:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            if len(block) > limit:
                raise ValueError(f"文件超过预期大小 {dest.name}")
            out.write(block)
            limit -= len(block)
        if limit:
            raise ValueError(f"文件不完整 {dest.name}")


def download(url, dest, limit):
    print(f"正在获取 {dest.name}", flush=True)
    with urlopen(url, timeout=90) as response:
        if not response.geturl().startswith("https://"):
            raise ValueError("仅支持 HTTPS 下载")
        copy(response, dest, limit)


def stage(item, scratch, source):
    name, pack, limit = item["name"], item["pack"], item["size"]
    dest = scratch / name
    if source:
        if not safe(source / name):
            raise ValueError(f"本地模型包缺少 {name}")
        with (source / name).open("rb") as f:
            copy(f, dest, limit)
    elif name in URLS:
        download(URLS[name], dest, limit)
    elif name.startswith(("tiny_", "face_")):
        download(FACE + name, dest, limit)
    else:
        url, sha, size = ARCHIVES[pack]
        archive = scratch / (pack + ".tgz")
        if not archive.exists():
            download(url, archive, size)
            with archive.open("rb") as f:
                if digest(f) != sha:
                    raise ValueError(f"{archive.name} 校验失败")
        member = "package/LICENSE" if name == "face-LICENSE" else "package/dist/" + name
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
    parser.add_argument("pack", choices=("faces", "clip", "all"), nargs="?", default="all")
    parser.add_argument("--dist", action="store_true", help="使用 dist/models 目录")
    parser.add_argument("--from-dir", type=Path, help="用本地资源目录离线安装")
    args = parser.parse_args()
    manifest = json.loads(Path(__file__).with_name("models.json").read_text(encoding="utf-8"))
    expected = [item for item in manifest if args.pack in ("all", item["pack"])]
    if not expected or any(Path(i["name"]).name != i["name"] or i["name"] in ("", ".", "..")
                           for i in expected):
        raise ValueError("无效的模型清单")
    dest = (ROOT / "dist" if args.dist else ROOT) / "models"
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
            for item in missing:
                stage(item, Path(scratch), args.from_dir)
            if args.dist:
                ensure(dest.parent)
            ensure(dest)
            for item in missing:
                path = dest / item["name"]
                safe(path)
                os.replace(Path(scratch) / path.name, path)
    print(f"模型校验通过 · {args.pack} · 共 {len(expected)} 项 · {dest}")


if __name__ == "__main__":
    try:
        run()
    except (OSError, ValueError, tarfile.TarError) as issue:
        print(f"操作未完成，{issue}", file=sys.stderr)
        sys.exit(1)
