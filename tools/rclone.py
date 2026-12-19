#!/usr/bin/env python3
"""Install one pinned network helper beside cloud-drive, or verify it offline."""

import argparse
import hashlib
from http.client import HTTPException
import os
from pathlib import Path
import platform
import stat
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "v1.76.1"
# Pinned from https://downloads.rclone.org/v1.76.1/SHA256SUMS. Do not fetch
# the expected digest from the same request as the binary.
ARCHIVES = {
    "linux-386": "a0fce142e66a6f380e1dfde7810d0ab37e8f5bc0399897491f4f208c555969c7",
    "linux-amd64": "76e009a1d5d9325eeec3f9e0f6140c48f7b06a8cc66cec4d8ce8f1024ffa6c31",
    "linux-arm64": "3eef4b7ed3f71f9d8c37ab63939caafb35f61441819bb91c53b4ce5c1181c698",
    "linux-arm-v7": "e50314809549402de2f8aa6173fb48d31af0f0c3bb05abebdd8a4cdbc3c5c05d",
    "osx-amd64": "e87e6578a46f1f4fc6c47f06cc998b738c6ef4499ead8409f1a85fef63386213",
    "osx-arm64": "f8a11796fca19cf93e8f2ea9975c63ce976b48975af3f3ccf734441479eac292",
    "windows-386": "7c54d5f4bbce65d766e6d407787ac0d6685ee7d8c7eeb5a488840463865ca812",
    "windows-amd64": "dd427474e0cdb8bf1461c742340c893f153ec7bede92e5c1c80659248ec1dfa8",
    "windows-arm64": "66b5f01604aa913284689a6b0c1111523c4d8317d47650232cf995a9fe50f805",
}


def package():
    system = platform.system().lower().replace("darwin", "osx")
    cpu = platform.machine().lower()
    cpu = {"x86_64": "amd64", "aarch64": "arm64", "armv7l": "arm-v7",
           "i386": "386", "i686": "386", "x86": "386"}.get(cpu, cpu)
    target = f"{system}-{cpu}"
    if target not in ARCHIVES:
        raise ValueError(f"暂不支持自动安装到 {target}，仍可使用已挂载的目录")
    return f"rclone-{VERSION}-{target}", ARCHIVES[target]


class ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if (urlsplit(req.full_url).netloc != "github.com" or dest.scheme != "https"
                or dest.netloc != "release-assets.githubusercontent.com"):
            raise ValueError("下载地址异常，已停止安装")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def regular(path, directory=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"拒绝链接或特殊文件 {path}")
    return True


def digest(source, target=None, limit=192 * 1024 * 1024):
    h = hashlib.sha256()
    for block in iter(lambda: source.read(1024 * 1024), b""):
        limit -= len(block)
        if limit < 0:
            raise ValueError("文件超出安装大小上限")
        h.update(block)
        if target is not None:
            target.write(block)
    return h.hexdigest()


def save_archive(stream, archive, expected):
    with stream, archive.open("xb") as target:
        if digest(stream, target, 96 * 1024 * 1024) != expected:
            raise ValueError("安装包 SHA-256 不匹配，原助手未更改")


def download(name, archive, expected):
    urls = (f"https://downloads.rclone.org/{VERSION}/{name}.zip",
            f"https://github.com/rclone/rclone/releases/download/{VERSION}/{name}.zip")
    opener = build_opener(ReleaseRedirect())
    hint = f'也可下载官方 {name}.zip 后使用 --from-archive "{name}.zip" 离线安装'
    for url in urls:
        print(f"正在获取 {url}", flush=True)
        try:
            save_archive(opener.open(url, timeout=90), archive, expected)
            return
        except (URLError, HTTPException, ConnectionError, TimeoutError) as exc:
            if isinstance(exc, HTTPError) and exc.fp is not None:
                exc.close()
            if url == urls[-1]:
                raise ValueError(f"下载失败，{exc}。{hint}") from exc
            print(f"下载失败，{exc}。将重试同版本 GitHub 官方发布包。", flush=True)
            archive.unlink(missing_ok=True)
        except ValueError as exc:
            # An unexpected redirect or failed integrity check needs user attention.
            raise ValueError(f"{exc}。{hint}") from exc


def verify(exe, receipt, archive_hash):
    if not (regular(exe) and regular(receipt) and os.access(exe, os.X_OK)):
        return False
    # A receipt detects local damage, not a malicious replacement of both
    # files. Never execute a helper to decide whether it can be trusted.
    with exe.open("rb") as src, receipt.open("rb") as record:
        return record.read(256) == f"{archive_hash} {digest(src)}\n".encode()


def run():
    parser = argparse.ArgumentParser(description="安装或离线检查 WebDAV、SFTP 和 SMB 共用的 rclone 助手")
    parser.add_argument("--directory", type=Path, default=ROOT / "dist", help="网盘程序所在目录")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--check", action="store_true", help="只核对本地安装记录，无需网络")
    choice.add_argument("--from-archive", type=Path, help="从本机官方 ZIP 安装，校验值仍采用内置清单")
    args = parser.parse_args()
    name, expected = package()
    base = args.directory.absolute()
    if ".." in base.parts:
        raise ValueError("请使用不含上级跳转的目录")
    for path in reversed([base, *base.parents]):
        regular(path, True)
    folder = base / "helpers"
    exe = folder / ("rclone.exe" if os.name == "nt" else "rclone")
    receipt = folder / "rclone.sha256"
    if regular(folder, True) and verify(exe, receipt, expected):
        print(f"网络助手校验通过 · {VERSION} · {exe}")
        return
    if args.check:
        raise ValueError(f"网络助手缺失、版本不符或文件损坏，请安装 {name} 后重试")
    regular(exe)
    regular(receipt)
    if base != ROOT / "dist" and not regular(base, True):
        raise ValueError("请指定已存在的网盘程序目录")
    folder.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=folder, prefix=".install-") as scratch:
        archive = Path(scratch) / "download.zip"
        if args.from_archive:
            if not regular(args.from_archive):
                raise ValueError("找不到指定的 ZIP 安装包")
            save_archive(args.from_archive.open("rb"), archive, expected)
        else:
            download(name, archive, expected)
        staged = Path(scratch) / exe.name
        with ZipFile(archive) as z, z.open(f"{name}/{exe.name}") as src, staged.open("xb") as target:
            checksum = digest(src, target)
        staged.chmod(0o755)
        record = Path(scratch) / receipt.name
        record.write_bytes(f"{expected} {checksum}\n".encode())
        os.replace(staged, exe)
        os.replace(record, receipt)
    if not verify(exe, receipt, expected):
        raise ValueError("安装后校验未通过，请重试")
    print(f"网络助手已安装并校验 · {VERSION} · {exe}")


if __name__ == "__main__":
    try:
        run()
    except (OSError, ValueError, KeyError, BadZipFile) as problem:
        print(f"未完成，{problem}", file=sys.stderr)
        sys.exit(1)
