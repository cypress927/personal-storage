"""Photo library integration checks using a disposable instance in .work."""
import os
import sqlite3
import json
from pathlib import Path
import secrets
import shutil
import struct
import subprocess
import tempfile
import zlib

from smoke import Client, WORK, server


def png():
    """Tiny lossless fixture with camera, capture time and GPS in a TIFF IFD."""
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    def field(tag, kind, count, value):
        return struct.pack("<HHII", tag, kind, count, value)

    def angle(x):
        return struct.pack("<IIIIII", x, 1, 30, 1, 0, 1)

    exif = (b"II*\0\x08\0\0\0\x03\0" + field(0x110, 2, 8, 50)
            + field(0x132, 2, 20, 58) + field(0x8825, 4, 1, 78)
            + bytes(4) + b"TestCam\0" + b"2025:06:23 04:05:06\0"
            + b"\x04\0" + field(1, 2, 2, ord("N")) + field(2, 5, 3, 132)
            + field(3, 2, 2, ord("W")) + field(4, 5, 3, 156)
            + bytes(4) + angle(25) + angle(121))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"eXIf", exif) + chunk(b"IDAT", zlib.compress(b"\0\xcc\xdd\xee")) + chunk(b"IEND", b""))


IMAGE = png()
SIZE = len(IMAGE)


def upload(api, name="旅行.png", parent=-1, content=IMAGE, **extra):
    task = api.action("createUpload", name=name, size=len(content), parent=parent, **extra)
    assert task["status"] == "uploading"
    api.request("/api/part?id=%d&offset=0" % task["id"], content)
    ready = api.action("finishUpload", id=task["id"])
    return dict(id=task["id"], rev=ready["rev"])


def transfer(api, parent, *ids, move=False, expected=200, **extra):
    return api.action("photoTransfer", items=api.selection(*ids), move=move, parent=parent,
                      confirm=True, expected=expected, **extra)


def check(binary):
    owner = dict(name="owner", password=secrets.token_hex(12))
    guest = dict(name="guest", password=secrets.token_hex(12))
    with server(binary) as api:
        api.action("setup", **owner)
        api.action("addUser", **guest, quota=SIZE)
        other = Client(api.port)
        other.action("login", **guest)
        # An invalid format must not discard a verified upload. The user can
        # redirect it to the file tree and confirm the original bytes.
        task = upload(api, content=b"not a PNG")
        api.action("saveUpload", **task, expected=409)
        assert not api.state()["nodes"] and api.state()["user"]["reserved"] == 9
        wrong = api.action("saveUpload", **task, confirm=True, name="raw.bin", parent=0)["node"]
        assert api.request('/api/download?version=' + str(api.node(wrong)["current"])) == b"not a PNG"
        transfer(api, -1, wrong, expected=409)
        api.edit("trash", wrong)
        api.edit("purge", wrong)
        api.action("mkdir", parent=-1, name="forbidden", expected=409)
        a = api.action("saveUpload", **upload(api))["node"]
        b = api.action("saveUpload", **upload(api))["node"]
        assert api.node(a)["space"] == "photos"
        m = api.node(a)["photo"]
        assert (m["width"], m["height"], m["camera"]) == (1, 1, "TestCam")
        assert (m["taken"], m["lat"], m["lng"]) == ("2025-06-23T04:05", 25.5, -121.5)
        assert api.state()["user"]["used"] == SIZE * 2
        assert api.state()["admin"]["objects"] == SIZE
        api.edit("rename", a, name="伪装.pdf", expected=409)
        api.edit("move", a, parent=0, expected=409)
        api.edit("copy", a, parent=0, expected=409)
        api.edit("photoMeta", a, taken="2025-02-29T17:30", expected=409)
        api.edit("photoMeta", a, taken="2024-02-29T17:30", lat=30.2, lng=120.1, place="杭州")
        m = api.node(a)["photo"]
        assert m["locationManual"] and m["takenManual"] and m["place"] == "杭州"
        api.edit("photoMeta", a, taken=None, resetLocation=True)
        assert api.node(a)["photo"]["lat"] == 25.5
        api.edit("photoMeta", b, lat=None, lng=None, place="")
        assert api.node(b)["photo"]["lat"] is None

        # Collision in the second member rolls back the first copy.
        transfer(api, 0, a, b, expected=409)
        assert api.state()["user"]["used"] == SIZE * 2
        fields = dict(parent=0, items=api.selection(a), move=False, confirm=True, key=secrets.token_hex(16))
        result = api.action("photoTransfer", **fields)
        assert api.action("photoTransfer", **fields) == result
        f = result["ids"][0]
        assert api.node(f)["space"] == "files" and "photo" not in api.node(f)
        transfer(api, -1, f, move=True)
        assert api.node(f)["space"] == "photos"
        assert api.state()["user"]["used"] == SIZE * 3
        transfer(api, 0, f, move=True)
        assert api.node(f)["space"] == "files"
        ready = upload(api, parent=0, target=f, target_rev=api.node(f)["rev"])
        api.action("saveUpload", **ready)
        transfer(api, -1, f, move=True, expected=409)
        api.action("createUpload", parent=-1, name="x.png", target=a, target_rev=api.node(a)["rev"],
                   size=SIZE, expected=409)
        g = other.action("saveUpload", **upload(other))["node"]
        transfer(other, 0, g, expected=409)
        other.action("photoTransfer", **fields, expected=409)
        assert len(other.state()["nodes"]) == 1 and api.state()["admin"]["objects"] == SIZE
        print("通过：图片类型、EXIF/GPS、同名照片、配额去重、跨空间冲突回滚、版本保护和账号隔离")

        album = api.action("photoAlbum", name="旅行", add=[a, b], cover=a)["id"]
        assert api.node(a)["photo"]["albums"] == [album]
        assert not other.state()["albums"]
        other.action("photoAlbum", id=album, rev=1, delete=True, expected=409)
        api.action("photoAlbum", name="越权", add=[g], expected=409)
        assert len(api.state()["albums"]) == 1
        api.action("recycleRule", space="photos", days=10, enabled=True, include=False, rev=0, confirm=True)
        api.edit("trash", a)
        api.edit("trash", f)
        assert api.state()["photoRule"]["items"] == [a] and not api.state()["rule"]["items"]
        api.edit("restore", a, parent=0, expected=409)
        api.action("photoAlbum", id=album, rev=api.state()["albums"][0]["rev"], delete=True)
        assert api.edit("restore", a, parent=-1)["lostAlbums"] == 1
        assert not api.node(a)["photo"]["albums"] and not api.node(b)["trash"]
        assert not api.state()["photoRule"]["items"]
        assert api.node(f)["trash"] == f
        album = api.action("photoAlbum", name="相册", add=[a, b], cover=b)["id"]
        print("通过：相册操作、独立清理规则、回收来源、恢复时忽略已删除相册")

        def epoch():
            return api.state()["photoSettings"]["epoch"]

        # Manual people, coordinates and album covers work without AI. Neither
        # hidden nor ignored associations should disappear on the next refresh.
        manual = api.edit("photoFace", a, name="家人")["person"]
        fid = api.node(a)["photo"]["faces"][0]["id"]
        api.action("photoPerson", id=manual, rev=api.state()["people"][0]["rev"], cover=a, hidden=True)
        assert api.state()["people"][0]["hidden"] and api.state()["people"][0]["cover"] == a
        other.edit("photoFace", g, person=manual, expected=409)
        api.edit("photoFace", a, face=fid, ignore=True)
        assert api.state()["people"][0]["cover"] is None and not api.node(a)["photo"]["people"]
        api.edit("photoFace", a, face=fid, ignore=False)
        assert api.node(a)["photo"]["people"] == [manual]
        api.action("photoPerson", id=manual, rev=api.state()["people"][0]["rev"], delete=True)
        assert not api.state()["people"] and not api.node(a)["photo"]["faces"]

        api.edit("photoMeta", b, lat=21, lng=120, place="手动地点")
        api.action("photoSettings", geo=False, epoch=epoch())
        assert api.node(a)["photo"]["lat"] is None and api.node(b)["photo"]["lat"] == 21
        assert api.state()["photoStats"]["geo"]["count"] == 3
        api.action("photoRebuild", kind="geo", confirm=True, epoch=epoch(), expected=409)
        api.action("photoClear", kind="geo", confirm=True, epoch=epoch())
        assert [r["action"] for r in api.state()["admin"]["logs"][:2]] == ["photoClear","photoSettings"]
        assert api.node(b)["photo"]["place"] == "手动地点"
        api.action("photoSettings", geo=True, epoch=epoch())
        api.action("photoClear", kind="geo", confirm=True, epoch=epoch(), expected=409)
        api.wait_index(a,"geo")
        assert api.node(a)["photo"]["lat"] == 25.5
        print("通过：关闭分析时手动标记人物、隐藏及撤销忽略、手工地点与 EXIF 重建分离")

        disabled = epoch()
        other.action("photoSettings", faces=True, epoch=disabled, expected=409)
        api.action("photoSettings", faces=True, scenes=True, semantic=True, epoch=disabled)
        api.action("photoIndex",id=a,version=api.node(a)["current"],kind="scenes",
                   value=["forged"],epoch=epoch(),expected=409)
        # Prepare pre-existing analysis rows in this disposable fixture. Model
        # files are deliberately absent. Real inference is covered by vision.cjs.
        uid=api.state()["user"]["id"]
        with sqlite3.connect(binary.parent/"data/state/drive.sqlite3") as db:
            db.execute("INSERT INTO photo_analysis VALUES(?,?,?,?)",(a,"scenes",json.dumps(["海边","天空"]),""))
            db.execute("INSERT INTO photo_analysis VALUES(?,?,?,?)",(a,"semantic",json.dumps([1]+[0]*511),""))
            person=db.execute("INSERT INTO photo_people(uid,name) VALUES(?,?)",(uid,"未命名人物 1")).lastrowid
            for node in [a,b]:
                db.execute("INSERT INTO photo_analysis VALUES(?,?,?,?)",(node,"faces","null",""))
                db.execute("INSERT INTO photo_faces(node,person,box) VALUES(?,?,?)",(node,person,"[0.1,0.2,0.4,0.4]"))
        db.close()
        person = api.node(a)["photo"]["people"][0]
        assert api.node(b)["photo"]["people"] == [person] and not other.state()["people"]
        api.action("photoPerson", id=person, name="小明", rev=api.state()["people"][0]["rev"])
        fid = api.node(b)["photo"]["faces"][0]["id"]
        api.edit("photoFace", b, face=fid, ignore=True)
        assert not api.node(b)["photo"]["people"]
        split = api.edit("photoFace", b, face=fid, name="小林")["person"]
        people = {p["id"]: p["rev"] for p in api.state()["people"]}
        api.action("photoPerson", id=person, rev=people[person], merge=split, mergeRev=people[split])
        assert api.node(b)["photo"]["people"] == [person]
        api.action("photoSettings", faces=False, scenes=False, semantic=False, epoch=epoch())
        assert not api.node(a)["photo"]["scenes"] and api.node(a)["photo"]["semantic"] is None
        assert api.state()["photoStats"]["semantic"]["count"] == 1
        name = api.action("backup")["name"]
    subprocess.run([binary, "--restore", name], cwd=binary.parent, check=True)
    with server(binary) as api:
        api.action("login", **owner)
        assert not api.state()["photoRule"]["enabled"]
        assert api.node(b)["photo"]["albums"] == [album]
        assert api.node(b)["photo"]["people"] == [person]
        assert api.state()["photoStats"]["faces"]["count"] == 2
        api.action("photoClear", kind="faces", confirm=True, epoch=epoch())
        assert api.node(b)["photo"]["people"] == [person]
        api.action("photoSettings", faces=True, scenes=True, semantic=True, epoch=epoch())
        assert api.node(a)["photo"]["scenes"] == ["海边", "天空"]
        assert len(api.node(a)["photo"]["semantic"]) == 512
        assert api.node(a)["photo"]["index"]["faces"] == "pending"
        assert api.node(b)["photo"]["people"] == [person]
        assert len(api.node(b)["photo"]["faces"]) == 1
        api.action("photoRebuild", kind="scenes", confirm=True, epoch=epoch())
        assert api.node(a)["photo"]["index"]["scenes"] == "ready"
        assert api.node(a)["photo"]["scenes"] == ["海边","天空"]
        api.edit("trash", b)
        api.edit("purge", b)
        assert api.state()["albums"][0]["cover"] is None
        assert api.state()["admin"]["objects"] == SIZE
        print("通过：特征分组、人物命名纠正、关闭与清除分离、备份恢复复用分析结果、人工标记保留")

        directory = api.action("mkdir", parent=0, name="照片导出")["id"]
        stale = api.node(directory)["rev"]
        api.action("mkdir", parent=directory, name="新文件夹")
        transfer(api, directory, a, move=True, parentRev=stale, expected=409)
        assert api.node(a)["photo"]["albums"] == [album]
        api.edit("description", a, description="保留的描述")
        api.edit("favorite", a, value=True)
        api.edit("tags", a, tags="假日")
        api.edit("photoMeta", a, taken="2018-05-22T11:30")
        before = api.state()["user"]["used"]
        transfer(api, directory, a, move=True, parentRev=api.node(directory)["rev"])
        file = api.node(a)
        assert file["space"] == "files" and "photo" not in file
        assert file["description"] == "保留的描述" and file["fav"] and file["tags"] == "假日"
        assert not api.state()["photoStats"]["semantic"]["count"]
        api.edit("photoMeta", a, taken=None, expected=409)
        transfer(api, -1, a, move=True)
        metadata = api.node(a)["photo"]
        assert not metadata["people"] and not metadata["albums"] and not metadata["takenManual"]
        assert metadata["taken"] == "2025-06-23T04:05" and metadata["semantic"] is None
        assert api.state()["user"]["used"] == before
        print("通过：目标修订校验、转出后专属信息清除、重新转入只按原件读取、通用信息保留")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=WORK, prefix="photos-") as directory:
        program = Path(directory) / ("cloud-drive.exe" if os.name == "nt" else "cloud-drive")
        shutil.copy(WORK / "target" / os.environ.get("PROFILE", "debug") / program.name, program)
        check(program)
