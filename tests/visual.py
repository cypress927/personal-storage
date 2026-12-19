"""Image queries are private, transient and scoped to current content."""
import argparse
import http.client
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import struct
import subprocess
import time
import zlib

from media_sources import configure, purge, save
from photo_fixtures import _chunk, transfer
from support import Client, WORK, instance, server

HELPERS = Path(os.environ.get("CLOUD_DRIVE_TEST_ASSETS", WORK / "media")) / "helpers"
MODELS = Path(os.environ.get("CLOUD_DRIVE_TEST_ASSETS", WORK.parent)) / "models"


def picture(width=160, cut=.5, alternate=False, reverse=False):
    height = width // 2
    colours = [(16, 44, 190), (233, 137, 27)] if not alternate else [(20, 189, 91), (203, 79, 188)]
    if reverse:
        colours.reverse()
    lines = []
    for y in range(height):
        pivot = int(width * (cut if y < height * .75 else 1 - cut / 2))
        lines.append(b"\0" + bytes(colours[0]) * pivot + bytes(colours[1]) * (width - pivot))
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(b"".join(lines))) + _chunk(b"IEND", b""))


def query(api, data, mode="auto", trash=False, expected=200):
    return api.request(f"/api/visual?mode={mode}&trash={str(trash).lower()}", data, expected)


def settings(api, **fields):
    return api.action("photoSettings", epoch=api.state()["photoSettings"]["epoch"], **fields)


def wait_for(read, condition):
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        result = read()
        if condition(result):
            return result
        time.sleep(.1)
    raise AssertionError(str(result)[:300])


def check(binary):
    owner = dict(name="owner", password=secrets.token_hex(16))
    guest = dict(name="other", password=secrets.token_hex(16))
    directory = binary.parent
    image = picture()
    sample = picture(72)
    with server(binary) as api:
        api.action("setup", **owner)
        configure(api, ocr=False)
        other = Client(api.port)
        query(other, sample, expected=401)
        # Reject a missing session before waiting for any image bytes.
        with closing(http.client.HTTPConnection("127.0.0.1", api.port, timeout=3)) as request:
            request.request("POST", "/api/visual?mode=auto",
                            headers={"X-Drive": "1", "Content-Length": str(len(sample))})
            assert request.getresponse().status == 401
        query(api, sample, "random", expected=409)
        query(api, b"bad-image", expected=409)
        query(api, image, "content", expected=409)
        assert query(api, image)["total"] == 0
        api.action("addUser", **guest, quota=1_000_000)
        other.action("login", **guest)
        foreign = save(other, "私有.png", content=image)
        outside = other.wait_index(foreign, "visual")["media"]["source"]
        assert not query(api, image)["matches"]
        api.action("indexPause", category="visual", paused=True)
        file = save(api, "图.png", content=image)
        copy = transfer(api, -1, file)["ids"][0]
        assert query(api, image)["indexed"] == 0
        api.action("indexPause", category="visual", paused=False)
        node = api.wait_index(file, "visual")
        source = node["media"]["source"]
        before = api.state()
        assert "frames" not in node["media"] and source != outside
        assert api.node(copy)["photo"]["source"] == source
        for mode in ("same", "auto", "similar"):
            result = query(api, sample, mode)
            assert result["indexed"] == result["total"] == 1, result
            assert set(result["matches"]) == {str(source)}, result
            hit = result["matches"][str(source)]
            assert hit["kind"] == "same" and hit["score"] > .84 and not hit["times"], hit
        assert not query(api, picture(reverse=True), "same")["matches"]
        after = api.state()
        assert before["uploads"] == after["uploads"]
        assert before["user"]["used"] == after["user"]["used"] == len(image) * 2
        assert before["admin"]["objects"] == after["admin"]["objects"] == len(image)
        assert before["records"] == after["records"]
        settings(api, semantic=True)
        assert query(api, sample)["note"] and query(api, sample)["matches"]
        query(api, sample, "content", expected=409)
        settings(api, semantic=False)
        api.edit("trash", copy)
        old = node["current"]
        save(api, "图.png", target=file, target_rev=api.node(file)["rev"], content=picture(reverse=True))
        api.wait_index(file, "visual")
        assert not query(api, image)["matches"]
        assert str(source) in query(api, image, trash=True)["matches"]
        api.edit("purge", copy)
        assert not query(api, image, trash=True)["matches"]
        api.edit("restoreVersion", file, version=old)
        assert str(source) in query(api, sample)["matches"]
        print("通过：缩放、两空间去重、权限、版本、回收、缺模型降级及查询不写入网盘")
        api.action("indexPause", category="visual", paused=True)
        assert str(source) in query(api, image)["matches"]
        settings(api, visual=False, visualStep=5)
        query(api, image, expected=409)
        assert api.state()["photoStats"]["visual"]["count"] == 3
        archive = api.action("backup")["name"]
    subprocess.run([binary, "--restore", archive], cwd=directory, check=True)
    with server(binary) as api:
        api.action("login", **owner)
        query(api, image, expected=409)
        assert api.state()["photoSettings"]["visualStep"] == 5
        settings(api, visual=True)
        assert str(source) in query(api, sample)["matches"]
        settings(api, visual=False)
        api.action("photoClear", kind="visual", confirm=True, epoch=api.state()["photoSettings"]["epoch"])
        settings(api, visual=True)
        assert api.state()["photoStats"]["visual"]["count"] == 0
        assert query(api, image)["indexed"] == 0
        api.action("indexPause", category="visual", paused=False)
        api.wait_index(file, "visual")
        assert str(source) in query(api, sample)["matches"]
        purge(api, file)
        assert not query(api, sample, trash=True)["matches"]
        print("通过：暂停仍可查询、关闭后备份还原、单独清除、重启生成和永久删除")


def footage(folder):
    executable = folder / "helpers" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    output = folder / "input.mp4"
    # 6..7 s is absent from the old 8-frame pass at [0, 2.5, 5, 7.5, ...].
    # A related coarse frame at 13 s leads to a better match at 13.4 s.
    frames = [picture(reverse=True)] * 100
    frames[30:35] = [picture()] * 5
    frames[65:70] = [picture(alternate=True, cut=.625)] * 5
    frames[67] = picture(alternate=True)
    subprocess.run([executable, "-v", "error", "-f", "image2pipe", "-framerate", "5",
                    "-i", "pipe:0", "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "1", output],
                   input=b"".join(frames), cwd=folder, check=True)
    return output.read_bytes()


def check_video(binary, models):
    folder = binary.parent
    shutil.copytree(HELPERS, folder / "helpers")
    if models:
        shutil.copytree(MODELS, folder / "models")
    data = footage(folder)
    with server(binary) as api, closing(sqlite3.connect(folder / "data/state/drive.sqlite3")) as db:
        api.action("setup", name="owner", password=secrets.token_hex(16))
        configure(api, ocr=False)
        clip = save(api, "只在文件夹里.mp4", content=data)
        source = api.wait_index(clip, "visual")["media"]["source"]

        def index():
            raw = db.execute("SELECT result FROM photo_analysis WHERE source=? AND kind='visual'", [source]).fetchone()
            return json.loads(raw[0])

        initial = index()
        assert initial["step"] == 1 and len(initial["frames"]) == 20 * 64
        assert 6 in initial["keys"], initial["keys"]
        hit = query(api, picture(224), "same")["matches"][str(source)]
        assert hit["times"] == [6], hit
        copy = transfer(api, -1, clip)["ids"][0]
        assert api.node(copy)["photo"]["source"] == source
        result = query(api, picture(240, alternate=True), "same")
        assert result["indexed"] == 1 and result["total"] == 1, result
        assert result["matches"][str(source)]["times"] == [13.4], result
        assert not list((folder / "data/maintenance").glob("video-*"))
        print("通过：20 秒真实视频，旧采样遗漏的第 6 秒、精查至 13.4 秒、跨空间复用")
        if models:
            settings(api, semantic=True)
            api.wait_index(clip, "semantic")
            semantic = query(api, picture(), "content")
            match = semantic["matches"][str(source)]
            assert match["kind"] == "content" and 6 in match["times"], semantic
            assert 6 in query(api, picture(), "auto")["matches"][str(source)]["times"]
            print("通过：同一张查询图通过本机中文图文模型命中视频关键帧")
        settings(api, visualStep=2)
        assert index() == initial
        api.action("photoRebuild", kind="visual", confirm=True, epoch=api.state()["photoSettings"]["epoch"])
        wait_for(index, lambda data: data["step"] == 2)
        assert len(index()["frames"]) == 10 * 64
        (folder / "helpers").rename(folder / "unavailable")
        api.action("photoRebuild", kind="visual", confirm=True, epoch=api.state()["photoSettings"]["epoch"])
        wait_for(api.state, lambda state: state["background"]["failed"].get("visual") == 1)
        assert index()["step"] == 2 and str(source) in query(api, picture())["matches"]
        settings(api, visual=False)
        query(api, picture(), expected=409)
        (folder / "unavailable").rename(folder / "helpers")
        settings(api, visual=True)
        api.action("indexRetry", category="visual", id=clip)
        wait_for(api.state, lambda s: not any(s["background"][k].get("visual") for k in ("pending", "failed")))
        assert not list((folder / "data/maintenance").glob("video-*"))
        print("通过：调整间隔后主动重建、失败后保留旧成果、重试及临时帧清理")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--models", action="store_true")
    args = parser.parse_args()
    with instance("visual") as exe:
        check(exe)
    if args.real or args.models:
        with instance("visual-video") as exe:
            check_video(exe, args.models)
