"""Check shared media ownership, version lifetimes and consolidation without models."""
from contextlib import closing
import secrets
import sqlite3
import struct
import time

from live import MOVIE
from photo_fixtures import SIZE, label, transfer, upload
from support import Client, instance, server


def configure(api, **patch):
    admin = api.state()["admin"]
    api.action("adminSettings", settingsRev=admin["settingsRev"], **{**admin["settings"], **patch})


def save(api, name, parent=0, **options):
    return api.action("saveUpload", **upload(api, name, parent, **options))["node"]


def purge(api, node):
    api.edit("trash", node)
    api.edit("purge", node)


def indexed_file(api, node):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        media = api.node(node)["media"]
        status = {media["index"][kind] for kind in ("meta", "geo")}
        if status == {"ready"}:
            return media
        assert status <= {"ready", "pending"}, media
        time.sleep(0.1)
    raise AssertionError("文件空间的媒体信息索引超时")


def versions_and_owners(api, guest):
    # Start without a library entry. No transfer should be needed to analyse
    # a file, give someone a name or choose a cover.
    file = save(api, "原件.png")
    old = api.node(file)["current"]
    media = indexed_file(api, file)
    assert (media["camera"], media["lat"], media["lng"]) == ("TestCam", 25.5, -121.5)
    person = api.edit("photoFace", file, name="家人")["person"]
    api.action("photoPerson", id=person, rev=api.state()["people"][0]["rev"], cover=file)
    foreign = save(guest, "同一原件.png")
    assert guest.node(foreign)["media"]["source"] != media["source"]
    assert not guest.state()["people"]
    guest.edit("photoFace", foreign, person=person, expected=409)
    private = guest.edit("photoFace", foreign, name="仅自己")["person"]

    api.action("photoTransfer", parent=-1, move=False, confirm=True,
               items=[dict(api.selection(file)[0], name="错误.jpg")], expected=409)
    copy = transfer(api, -1, file)["ids"][0]
    api.action("photoTransfer", parent=0, move=True, confirm=True,
               items=[dict(api.selection(copy)[0], name="错误格式")], expected=409)
    shared = api.node(copy)["photo"]
    assert shared["source"] == media["source"] and shared["people"] == [person]
    assert shared["faces"] == api.node(file)["media"]["faces"]
    assert (api.state()["user"]["used"], api.state()["admin"]["objects"]) == (SIZE * 2, SIZE)
    stale = api.node(file)["rev"]
    fid = shared["faces"][0]["id"]
    api.edit("photoFace", copy, face=fid, ignore=True)
    assert not api.node(file)["media"]["people"] and api.state()["people"][0]["cover"] is None
    api.action("photoFace", id=file, rev=stale, face=fid, ignore=False, expected=409)
    api.edit("photoFace", file, face=fid, ignore=False)
    assert api.node(copy)["photo"]["people"] == [person]
    assert guest.node(foreign)["media"]["people"] == [private]
    print("通过：只存于文件空间的媒体可分析和标记，跨空间副本同步修正，账号与修订隔离")

    api.action("photoPerson", id=person, rev=api.state()["people"][0]["rev"], cover=file)
    second = label()
    assert save(api, "原件.png", target=file, target_rev=api.node(file)["rev"], content=second) == file
    new = api.node(file)["current"]
    assert old != new and api.state()["people"][0]["cover"] is None
    fresh = indexed_file(api, file)
    assert fresh["source"] != media["source"] and not fresh["people"]
    assert not fresh["camera"] and fresh["lat"] is None
    api.edit("photoFace", file, face=fid, ignore=True, expected=409)
    purge(api, copy)
    # The last remaining reference within this account is now historical.
    api.edit("restoreVersion", file, version=old)
    assert api.node(file)["media"]["source"] == media["source"]
    assert api.node(file)["media"]["people"] == [person]
    api.edit("restoreVersion", file, version=new)
    api.edit("deleteVersion", file, version=old)
    assert api.state()["user"]["used"] == len(second)
    # The guest still holds the physical bytes. Re-upload must start a new
    # owner-specific source, with no resurrection of the deleted association.
    again = save(api, "重新导入.png")
    restored = api.node(again)["media"]
    assert restored["source"] != media["source"] and not restored["faces"]
    assert guest.node(foreign)["media"]["people"] == [private]
    purge(guest, foreign)
    purge(api, file)
    purge(api, again)
    assert api.state()["admin"]["objects"] == 0
    print("通过：版本切换不串用人物和位置，历史引用可恢复，永久删除与重新导入不复活旧关联")


def consolidate(api):
    configure(api, dedup=False)
    file = save(api, "保留甲.png")
    first = indexed_file(api, file)
    library = save(api, "保留乙.png", -1)
    assert api.node(library)["photo"]["source"] != first["source"]
    a = api.edit("photoFace", file, name="甲")["person"]
    b = api.edit("photoFace", library, name="乙")["person"]
    api.edit("photoFace", library, person=a)
    assert api.state()["admin"]["objects"] == SIZE * 2
    api.action("indexPause", category="all", paused=True)
    api.action("photoSettings", epoch=api.state()["photoSettings"]["epoch"], meta=False, geo=False)
    configure(api, dedup=True)
    api.action("consolidate")
    api.action("consolidate")
    state = api.state()
    assert state["user"]["used"] == SIZE * 2 and state["admin"]["objects"] == SIZE
    assert state["photoStats"]["meta"]["count"] == state["photoStats"]["geo"]["count"] == 1
    assert not api.node(file)["media"]["camera"] and api.node(library)["photo"]["lat"] is None
    api.action("photoSettings", epoch=state["photoSettings"]["epoch"], meta=True, geo=True)
    # Running no workers guarantees this is the preserved index.
    left, right = api.node(file)["media"], api.node(library)["photo"]
    assert left["source"] == right["source"] and left["faces"] == right["faces"]
    assert len(left["faces"]) == 2 and set(left["people"]) == {a, b}
    assert left["lat"] == right["lat"] == 25.5 and left["camera"] == right["camera"] == "TestCam"
    purge(api, file)
    assert set(api.node(library)["photo"]["people"]) == {a, b}
    purge(api, library)
    print("通过：关闭检索后整理重复对象，合并两侧手动标记，重新开启无需重新分析")


def large_video(api):
    # Extend the structural video fixture by an ISO BMFF free atom. Stream
    # several parts without allocating the full video or needing a decoder.
    api.action("indexPause", category="all", paused=True)
    block = bytes(4 * 1024 * 1024)
    head = MOVIE + struct.pack(">I4s", len(block) * 2 + 8, b"free")
    size = len(head) + len(block) * 2
    task = api.action("createUpload", name="分片.mov", parent=0, size=size)
    offset = 0
    for part in (head, block, block):
        api.request(f"/api/part?id={task['id']}&offset={offset}", part)
        offset += len(part)
    ready = api.action("finishUpload", id=task["id"])
    file = api.action("saveUpload", id=ready["id"], rev=ready["rev"])["node"]
    person = api.edit("photoFace", file, name="视频人物")["person"]
    copy = transfer(api, -1, file)["ids"][0]
    assert api.node(copy)["photo"]["video"] and api.node(copy)["photo"]["people"] == [person]
    assert api.state()["user"]["used"] == size * 2
    api.edit("trash", file)
    assert api.action("purgePreview", ids=[file]) == {"physical": 0, "logical": size}
    api.edit("purge", file)
    assert api.state()["admin"]["objects"] == size
    api.edit("trash", copy)
    assert api.action("purgePreview", ids=[copy]) == {"physical": size, "logical": size}
    api.edit("purge", copy)
    state = api.state()
    assert state["user"]["used"] == state["user"]["reserved"] == state["admin"]["objects"] == 0


def check(binary):
    credentials = dict(name="guest", password=secrets.token_hex(16))
    with server(binary) as api:
        api.action("setup", name="owner", password=secrets.token_hex(16), quota=64 * 1024 * 1024)
        configure(api, ocr=False)
        api.action("addUser", **credentials, quota=SIZE)
        guest = Client(api.port)
        guest.action("login", **credentials)
        versions_and_owners(api, guest)
        consolidate(api)
        large_video(api)
    path = binary.parent / "data/state/drive.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA query_only=ON")
        for table in ("objects", "versions", "media_sources", "photo_data", "photo_faces",
                      "photo_analysis", "index_tasks", "content_index", "ocr_layout"):
            assert not db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone(), table
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    print("通过：大视频分片、跨空间共享原件、最后引用释放后无媒体关联或索引残留")


if __name__ == "__main__":
    with instance("media-sources") as binary:
        check(binary)
