"""End-to-end offline checks. No app page, model downloads or OCR client."""
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import time
import zlib

from smoke import Client, WORK, server


def label():
    # Pixel-font test input built without Pillow, fonts or external services.
    font = {"H": [17, 17, 17, 31, 17, 17, 17], "E": [31, 16, 16, 31, 16, 16, 31],
            "L": [16, 16, 16, 16, 16, 16, 31], "O": [14, 17, 17, 17, 17, 17, 14]}
    words = "HELLO"
    w = (len(words) * 6 + 6) * 12
    data = b""
    for y in range(-3, 10):
        bits = "".join(format(font[ch][y], "05b") + "0" for ch in words) if 0 <= y < 7 else "0" * 30
        row = b"".join(bytes([0 if c == "1" else 255])*12 for c in "000"+bits+"000")
        data += (b"\0" + row)*12

    def chunk(name, buf):
        return struct.pack(">I", len(buf)) + name + buf + struct.pack(">I", zlib.crc32(name+buf))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, 156, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(data)) + chunk(b"IEND", b""))


def check(binary):
    owner = dict(name="owner", password=secrets.token_hex(16))
    guest = dict(name="guest", password=secrets.token_hex(16))
    root = binary.parent / "data"
    db = root / "state/drive.sqlite3"

    def upload(api, name, content):
        t = api.action("createUpload", name=name, parent=0, size=len(content), autoSave=False)
        api.request(f"/api/part?id={t['id']}&offset=0", content)
        done = api.action("finishUpload", id=t["id"])
        return api.action("saveUpload", id=t["id"], rev=done["rev"])["node"]

    def wait(read, ok):
        end = time.monotonic()+30
        while time.monotonic() < end:
            result = read()
            if ok(result):
                return result
            time.sleep(.12)
        raise AssertionError(str(result)[:600])

    def pause(api, state, category="all", site=False):
        args = dict(category=category, paused=state, key=secrets.token_hex(16), **{"global": site})
        assert api.action("indexPause", **args) == api.action("indexPause", **args)

    def hits():
        return [r for r in api.request("/api/search", {"terms":[{"value":"HEL", "match":"contains"}]}) if r["hits"]]

    with server(binary) as api:
        api.action("setup", **owner)
        api.action("addUser", quota=1000000, **guest)
        other = Client(api.port)
        other.action("login", **guest)
        other.action("indexPause", expected=409, category="ocr", paused=True, **{"global":True})
        pause(api, True, "ocr", True)
        pause(api, True)
        limits = api.state()["background"]["limits"]
        api.action("indexLimits", limits=limits)
        # The site pause is replayed above. Its audit record must appear once
        # and survive a clear, independently of this admin's personal pause.
        before = api.state()["admin"]["logs"]
        assert [row["action"] for row in before] == ["indexLimits","siteIndexPause","addUser"]
        api.action("clearRecords")
        snapshot = api.state()
        assert snapshot["admin"]["logs"] == before
        assert not any(row["action"]=="indexPause" for row in snapshot["records"])
        assert snapshot["background"]["mine"]["all"]
        pic = upload(api, "sample.png", label())
        doc = upload(api, "alpha.txt", b"HELLO")
        bad = upload(api, "bad.jpg", b"broken")
        guest_doc = upload(other, "alpha.txt", b"other")
        other.action("logout")
        api.action("logout")
        # Observe committed state directly, without any active session.
        with sqlite3.connect(db) as c:
            wait(lambda: c.execute("SELECT body FROM content_index").fetchall(), lambda rows: rows == [("other",)])
        api.action("login", **owner)
        assert not hits()
        assert not any(n["id"] == guest_doc for n in api.state()["nodes"])
    with server(binary) as api:
        api.action("login", **owner)
        assert api.state()["background"]["mine"]["all"]
        assert api.state()["background"]["site"]["ocr"]
        pause(api, False)
        wait(lambda: api.node(doc), lambda f: f["index"]=="ready")
        assert api.node(pic)["index"]=="pending"
        assert hits()[0]["id"]==doc
        pause(api, False, "ocr", True)
        wait(lambda: api.node(pic), lambda f:f["index"]=="ready")
        wait(lambda: api.node(bad), lambda f:f["index"]=="failed")
        locations=next(r["boxes"] for r in hits() if r["id"]==pic)
        assert len(locations)==1 and all(0 <= x <= 1 for x in locations[0]), locations
        api.action("indexRetry", category="ocr", id=bad)
        wait(lambda: api.node(bad), lambda f:f["index"]=="failed")
        api.edit("trash", bad)
        api.edit("purge", bad)
        print("通过：无人登录时建索引、跨重启暂停、账号隔离、失败手动重试、真实图片文字框")

        # A temporary source read failure during rebuild cannot remove a good result.
        with sqlite3.connect(db) as c:
            key=c.execute("SELECT object FROM versions WHERE id=?",(api.node(doc)["current"],)).fetchone()[0]
        source=root/"objects"/key
        parked=source.with_suffix(".parked")
        source.rename(parked)
        try:
            pause(api,True)
            api.action("rebuildIndex",engine="documents",epoch=api.state()["indexEpoch"])
            api.edit("rename",doc,name="renamed.txt")
            pause(api,False)
            wait(lambda: api.state()["background"]["problems"],lambda p:any(e["id"]==doc for e in p))
            assert api.node(doc)["index"]=="ready" and len(hits())==2
        finally:
            parked.rename(source)
        api.action("indexRetry",category="documents",id=doc)
        wait(lambda: api.state()["background"],lambda s:not s["personal"].get("documents"))
        assert len(hits())==2
        pause(api,True)
        cfg=api.state()["admin"]
        api.action("adminSettings",settingsRev=cfg["settingsRev"],**dict(cfg["settings"],ocr=False))
        assert len(hits())==1
        archive=api.action("backup")["name"]
        api.action("clearIndex",engine="ocr",epoch=api.state()["indexEpoch"])
        with sqlite3.connect(db) as c:
            assert c.execute("SELECT count(*) FROM ocr_layout").fetchone()[0]==0
    subprocess.run([binary,"--restore",archive],cwd=binary.parent,check=True,timeout=30)
    with server(binary) as api:
        api.action("login",**owner)
        assert api.state()["background"]["mine"]["all"]
        cfg=api.state()["admin"]
        api.action("adminSettings",settingsRev=cfg["settingsRev"],**dict(cfg["settings"],ocr=True))
        assert next(r["boxes"] for r in hits() if r["id"]==pic)==locations
        print("通过：重建失败不丢已有索引、关闭保留、清除级联、备份还原后复用 OCR 坐标")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=WORK,prefix="index-check-") as tmp:
        path=Path(tmp)/("cloud-drive.exe" if os.name=="nt" else "cloud-drive")
        shutil.copy(WORK/"target"/os.environ.get("PROFILE","debug")/path.name,path)
        check(path)
