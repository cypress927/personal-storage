"""Use an isolated instance. Only --download contacts the fixed model sources."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import tempfile
import time

from smoke import Client, server, WORK

MANIFEST = json.loads((WORK.parent / "tools/models.json").read_text(encoding="utf-8"))
API = "/api/models"


def job_finished(api, job_id):
    deadline = time.monotonic() + 1200
    previous = 0
    while time.monotonic() < deadline:
        status = api.request(API)
        job = status["job"]
        assert job["id"] == job_id
        assert previous <= job["received"] <= job["total"]
        previous = job["received"]
        if job["phase"] not in ("downloading", "cancelling", "publishing"):
            return job
        time.sleep(0.25)
    raise AssertionError("下载未在预期时间完成")


def download_pack(api, directory, pack):
    def start():
        return api.request(API, {"action": "install", "pack": pack})["job"]

    first = start()
    assert start()["id"] == first["id"]
    api.request(API, {"action": "verify", "pack": pack}, expected=409)
    cancel = {"action": "cancel", "pack": pack, "id": first["id"]}
    api.request(API, cancel)
    assert job_finished(api, first["id"])["phase"] == "cancelled"
    assert not list(directory.glob(".cloud-drive-download-*"))
    second = start()
    assert first["id"] != second["id"]
    api.request(API, cancel, expected=409)
    # Leave the server alone. Closing the request and using no UI must not
    # stop the download. The subsequent GET only observes progress.
    time.sleep(1)
    done = job_finished(api, second["id"])
    assert done["phase"] == "done" and done["received"] == done["total"], done
    assert not list(directory.glob(".cloud-drive-download-*"))
    before = {}
    for item in MANIFEST:
        if item["pack"] != pack:
            continue
        path = directory / item["name"]
        before[path] = path.stat().st_mtime_ns
        assert path.stat().st_size == item["size"]
        with path.open("rb") as fp:
            h = hashlib.sha256()
            for block in iter(lambda: fp.read(1024 * 1024), b""):
                h.update(block)
        assert h.hexdigest() == item["sha256"]
    assert api.request(API, {"action": "install", "pack": pack})[pack]
    assert api.request(API, {"action": "verify", "pack": pack})[pack]
    assert not api.state()["photoSettings"]["faces" if pack == "faces" else "semantic"]

    broken = directory / ("tiny_face_detector_model-shard1" if pack == "faces" else "vocab.txt")
    before.pop(broken)
    with broken.open("r+b") as f:
        c = f.read(1)
        f.seek(0)
        f.write(bytes([c[0] ^ 1]))
    assert not api.request(API)[pack]
    api.request(API, {"action": "verify", "pack": pack}, expected=409)
    repair = job_finished(api, start()["id"])
    assert repair["phase"] == "done" and repair["received"] == broken.stat().st_size, repair
    assert api.request(API, {"action": "verify", "pack": pack})[pack]
    for path, stamp in before.items():
        assert path.stat().st_mtime_ns == stamp, "完整的资源不应重复安装"
    print(f"通过 {pack} 取消、后台安装、重复请求、完整性检查和选择性修复")


def check(program, packs):
    directory = program.parent / "models"
    staged = directory / (".cloud-drive-download-" + "1" * 64)
    staged.mkdir(parents=True)
    (staged / "resources.tgz").write_bytes(b"partial")
    unrelated = directory / "unrelated"
    unrelated.write_bytes(b"keep")
    with server(program) as api:
        assert not staged.exists()
        api.request(API, expected=401)
        api.action("setup", name="owner", password=secrets.token_hex(16))
        status = api.request(API)
        assert status["localAdmin"] and not status["faces"] and not status["clip"]
        assert sum(status["expected"].values()) == sum(x["size"] for x in MANIFEST)
        guest = Client(api.port)
        login = dict(name="guest", password=secrets.token_hex(16))
        api.action("addUser", quota=1000000, **login)
        guest.action("login", **login)
        assert not guest.request(API)["localAdmin"] and "job" not in guest.request(API)
        guest.request(API, {"action": "install", "pack": "faces"}, expected=409)
        api.request(API, {"action": "install", "pack": "unknown"}, expected=409)
        api.request(API, {"action": "install", "pack": "faces", "url": "https://example.invalid/"}, expected=409)
        api.request(API, {"action": "remove", "pack": "faces"}, expected=409)
        item = next(x for x in MANIFEST if x["name"] == "face-api.min.js")
        (directory / item["name"]).write_bytes(bytes(item["size"]))
        assert not api.request(API)["faces"] and api.request(API)["present"]["faces"]
        api.request(API, {"action": "verify", "pack": "faces"}, expected=409)
        for pack in packs:
            download_pack(api, directory, pack)
        for pack in ("faces", "clip"):
            for _ in range(2):
                status = api.request(API, {"action": "remove", "pack": pack, "confirm": True})
                assert not status[pack] and not status["present"][pack]
        assert unrelated.read_bytes() == b"keep"
        print("通过模型管理权限、清单范围、损坏检测、暂存回收和幂等移除")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--download", choices=["faces", "clip", "all"])
    pack = parser.parse_args().download
    with tempfile.TemporaryDirectory(dir=WORK, prefix="model-check-") as scratch:
        exe = Path(scratch) / ("cloud-drive.exe" if os.name == "nt" else "cloud-drive")
        shutil.copy(WORK / "target" / os.environ.get("PROFILE", "debug") / exe.name, exe)
        check(exe, ["faces", "clip"] if pack == "all" else ([pack] if pack else []))
