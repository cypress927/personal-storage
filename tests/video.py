"""Shared video search, with an optional real decoder and inference pass."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import time

from live import MOVIE
from media_sources import configure, save
from photo_fixtures import label, transfer
from support import WORK, instance, server

HELPERS = Path(os.environ.get("CLOUD_DRIVE_TEST_ASSETS", WORK / "media")) / "helpers"
MODELS = Path(os.environ.get("CLOUD_DRIVE_TEST_ASSETS", WORK.parent)) / "models"


def wait(read, condition):
    end = time.monotonic() + 90
    while time.monotonic() < end:
        item = read()
        if condition(item):
            return item
        time.sleep(.15)
    raise AssertionError(str(item)[:1200])


def fixture(directory, image=None):
    ffmpeg = HELPERS / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    output = directory / ("portrait.mp4" if image else "clip.mp4")
    # One blank frame, then two frames with the same legible word.
    subprocess.run([ffmpeg, "-v", "error", "-f", "image2pipe", "-framerate", "1",
                    "-i", "pipe:0", "-vf", "drawbox=color=white:t=fill:enable='lt(t,1)'",
                    "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "1",
                    "-metadata", "location=+32.515-125.12/", output],
                   cwd=directory, input=(image or label()) * 3, check=True)
    return output.read_bytes()


def check_person(api, directory, portrait, settings):
    """Recognize a named still from Media inside a file-only video."""
    image = portrait.read_bytes()
    settings(scenes=False, semantic=False)
    configure(api, ocr=False)
    picture = save(api, "portrait.png", parent=-1, content=image)
    people = api.wait_index(picture, "faces")["photo"]["people"]
    assert len(people) == 1, people
    person = next(p for p in api.state()["people"] if p["id"] == people[0])
    api.action("photoPerson", id=person["id"], rev=person["rev"], name="测试人物")
    video = save(api, "portrait.mp4", content=fixture(directory, image))
    media = api.wait_index(video, "faces")["media"]
    assert media["people"] == people, media["people"]
    assert [f["time"] for f in media["faces"]] == [1, 2]
    copy = transfer(api, -1, video)["ids"][0]
    assert api.node(copy)["photo"]["faces"] == media["faces"]
    print("通过：媒体库人物命中仅存于文件夹的视频，跨两个采样时间复用同一身份，复制后保留结果")


def check(binary, real, models, portrait):
    path = binary.parent
    db = path / "data/state/drive.sqlite3"
    content = fixture(path) if real else MOVIE
    owner = dict(name="owner", password=secrets.token_hex(16))
    with server(binary) as api:
        api.action("setup", **owner)

        def settings(**patch):
            api.action("photoSettings", epoch=api.state()["photoSettings"]["epoch"], **patch)

        def search(word, field="content"):
            return [x for x in api.request("/api/search", dict(terms=[
                dict(value=word, field=field, match="contains")])) if x["hits"]]

        file = save(api, "独立视频.mp4", content=content)
        copy = transfer(api, -1, file)["ids"][0]
        version = api.node(copy)["current"]
        assert api.request("/api/download?version=" + str(version)) == content
        assert not api.state()["mediaTools"]["video"]
        assert api.node(file)["media"]["video"] and api.node(copy)["photo"]["video"]
        wait(lambda: api.node(copy), lambda x: x["index"] == "failed")
        assert "视频工具" in api.node(file)["indexError"]
        report = api.state()["background"]
        assert report["failed"]["ocr"] == 1
        assert set(next(x for x in report["problems"] if x["kind"] == "ocr")["ids"]) == {file, copy}
        assert api.state()["user"]["used"] == len(content) * 2
        source = api.node(file)["media"]["source"]
        assert source == api.node(copy)["photo"]["source"]
        if real:
            shutil.copytree(HELPERS, path / "helpers")
            api.action("indexRetry", category="all", id=file)
            api.wait_index(file)
            assert api.node(copy)["index"] == "ready"
            for key in ("meta", "geo"):
                api.wait_index(copy, key)
            m = api.node(file)["media"]
            assert m["duration"] == 3 and m["width"] == 432 and m["lat"] == 32.515, m
            for key in [file, copy]:
                assert api.request("/api/thumb?version=" + str(api.node(key)["current"])).startswith(b"\xff\xd8")
            found = search("HEL", "visual")
            assert sorted(x["id"] for x in found) == [file, copy], found
            assert all(x["times"] == [1, 2] for x in found), found
            assert not search("HEL", "speech")
            assert not list((path / "data/maintenance").glob("video-*"))
            print("通过：安装解码器后重试、跨空间实际抽帧、GPS、缩略图、画面文字及命中秒数")
            if models:
                shutil.copytree(MODELS, path / "models")
                settings(faces=True, scenes=True, semantic=True)
                for kind in ("faces", "scenes", "semantic"):
                    wait(lambda: api.node(file)["media"], lambda m: m["index"][kind] != "pending")
                    api.wait_index(file, kind)
                assert "semanticFrames" not in api.node(copy)["photo"]
                scores = api.request("/api/semantic", {"query": "白色背景上的文字"})
                assert set(scores) == {str(source)}
                assert all(t in [0, 1, 2] for t in scores[str(source)]["times"])
                with closing(sqlite3.connect(db)) as c:
                    row = c.execute("SELECT result FROM photo_analysis WHERE kind='semantic'").fetchone()
                    vectors = json.loads(row[0])
                    assert [f["time"] for f in vectors] == [0, 1, 2]
                    assert all(len(f["value"]) == 512 for f in vectors)
                frames = api.node(file)["media"]["sceneFrames"]
                assert [f["time"] for f in frames] == [0, 1, 2]
                assert api.node(copy)["photo"]["sceneFrames"] == frames
                assert api.state()["photoStats"]["faces"]["count"] == 1
                print("通过：两个空间复用真实视频人脸检测、场景与语义逐帧分析")
                if portrait:
                    check_person(api, path, portrait, settings)

        # Restore a pre-existing transcript, without requiring a speech model.
        api.action("indexPause", category="all", paused=True)
        configure(api, ocr=False)
        with closing(sqlite3.connect(db)) as c, c:
            c.execute("INSERT INTO photo_analysis VALUES(?, 'speech', ?, '')",
                      (source, json.dumps([dict(text="山谷", time=0), dict(text="松树", time=1.25)])))
        assert not search("松树")
        settings(speech=True)
        for field in ["content", "speech"]:
            found = search("松树", field)
            assert {x["id"] for x in found} == {file, copy}
            assert all(x["times"] == [1.25] for x in found)
        assert not search("松树", "visual")
        assert "松树" not in str(api.state())
        settings(speech=False)
        assert not search("松树")
        assert api.state()["photoStats"]["speech"]["count"] == 1
        archive = api.action("backup")["name"]
    subprocess.run([binary, "--restore", archive], cwd=path, check=True)
    with server(binary) as api:
        api.action("login", **owner)
        assert api.state()["photoSettings"]["speech"] is False and not search("松树")
        assert api.state()["photoStats"]["speech"]["count"] == 1
        settings(speech=True)
        restored = search("松树", "speech")
        assert {x["id"] for x in restored} == {file, copy}
        assert all(x["times"] == [1.25] for x in restored)
        if real:
            configure(api, ocr=True)
            visual = search("HEL", "visual")
            assert len(visual) == 2 and all(x["times"] == [1, 2] for x in visual)
        settings(speech=False)
        api.action("photoClear", epoch=api.state()["photoSettings"]["epoch"], kind="speech", confirm=True)
        assert api.state()["photoStats"]["speech"]["count"] == 0
        print("通过：缺工具仍可保存原件、语音与画面搜索独立、关闭后备份恢复命中时间和单独清除")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--models", action="store_true")
    parser.add_argument("--portrait", type=Path, help="scikit-image astronaut.png for a positive cross-space face match")
    args = parser.parse_args()
    with instance("video") as binary:
        models = args.models or args.portrait is not None
        check(binary, args.real or models, models, args.portrait)
