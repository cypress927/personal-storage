"""HTTP checks for paired photo streams. No external fixtures or codecs."""
import hashlib
import io
import json
import secrets
import struct
import subprocess
import zipfile

from photo_fixtures import IMAGE, SIZE, transfer, upload
from support import Client, instance, public, selection, server


def movie(handler=b"vide"):
    """Minimal ISO BMFF structural fixture for a video or audio track."""
    def atom(kind, payload):
        return struct.pack(">I4s", 8 + len(payload), kind) + payload
    media = atom(b"mdia", atom(b"hdlr", bytes(8) + handler))
    return (atom(b"ftyp", b"qt  " + bytes(4)) + atom(b"moov", atom(b"trak", media))
            + atom(b"mdat", b"sample bytes"))


MOVIE = movie()
PAIR_SIZE = SIZE + len(MOVIE)


def check_album_uploads(binary):
    owner = dict(name="owner", password=secrets.token_hex(16))
    with server(binary) as api:
        api.action("setup", **owner)
        album = api.action("photoAlbum", name="旅途")["id"]
        # Two queued items have the same destination, even as membership changes.
        for _ in range(2):
            task = upload(api, album=album, autoSave=True)
            saved = api.action("finishUpload", id=task["id"])
            assert saved["status"] == "saved" and api.node(saved["node"])["photo"]["albums"] == [album]
        assert api.state()["user"]["used"] == 2 * SIZE
        api.action("createUpload", parent=0, name="a.png", size=SIZE, album=album, expected=409)
        guest = dict(name="guest", password=secrets.token_hex(16))
        api.action("addUser", **guest, quota=PAIR_SIZE)
        other = Client(api.port)
        other.action("login", **guest)
        other.action("createUpload", parent=-1, name="a.png", size=SIZE, album=album, expected=409)
        assert not other.state()["uploads"]
        manual = upload(api, album=album)
        staged = upload(api, album=album)
        keep = upload(api, album=album)
        moved = upload(api, name="转移.png", album=album)
        regular = upload(api)
        backup = api.action("backup")["name"]

    subprocess.run([binary, "--restore", backup], cwd=binary.parent, check=True)
    with server(binary) as api:
        api.action("login", **owner)
        current = api.state()["albums"][0]
        api.action("photoAlbum", id=album, rev=current["rev"], name="改名")
        result = api.action("saveUpload", **manual)
        assert api.node(result["node"])["photo"]["albums"] == [album]
        image = upload(api, album=album)
        video = upload(api, name="旅行.MOV", content=MOVIE)
        api.action("livePair", image=image, video=video, confirm=True, expected=409)
        live = api.action("livePair", image=image, video=video, confirm=True, album=album)
        assert api.node(live["node"])["photo"]["albums"] == [album]
        check_streams(api, live["node"])
        current = api.state()["albums"][0]
        api.action("photoAlbum", id=album, rev=current["rev"], delete=True)
        replacement = api.action("photoAlbum", name="改名")["id"]
        assert replacement != album
        # A same-name replacement must never silently receive the original.
        result = api.action("saveUpload", **staged)
        assert result["status"] == "saved" and "相册" in result["error"]
        node = api.node(result["node"])
        assert not node["photo"]["albums"]
        assert api.action("saveUpload", **staged)["node"] == node["id"]
        kept = api.action("saveUpload", **keep)
        fields = {k: kept[k] for k in ("id", "rev", "node")}
        api.action("keepInLibrary", **dict(fields, node=node["id"]), expected=409)
        api.action("keepInLibrary", **fields)
        api.action("keepInLibrary", **fields)
        assert not api.node(kept["node"])["photo"]["albums"]
        assert not api.action("saveUpload", **keep)["error"]
        used = api.state()["user"]["used"]
        api.action("photoAlbum", id=replacement, rev=1, add=api.selection(node["id"]))
        assert api.state()["user"]["used"] == used
        assert not next(t for t in api.state()["uploads"] if t["id"] == staged["id"])["error"]
        api.action("saveUpload", **regular, album=replacement, expected=409)
        saved = api.action("saveUpload", **regular, album=replacement, confirm=True)
        assert api.node(saved["node"])["photo"]["albums"] == [replacement]
        file = api.action("saveUpload", **upload(api, parent=0))["node"]
        copied = transfer(api, -1, file, album=replacement)["ids"][0]
        assert api.node(copied)["photo"]["albums"] == [replacement]
        transfer(api, -1, file, move=True, album=album, expected=409)
        assert api.node(file)["space"] == "files"
        missing = api.action("saveUpload", **moved)
        assert missing["error"]
        transfer(api, 0, missing["node"], move=True)
        transfer(api, -1, missing["node"], move=True)
        assert not api.action("saveUpload", **moved)["error"]
        print("通过：上传与实况配对保留相册目标，备份还原、同名重建、重选相册和跨空间整理")


def check_streams(api, photo):
    node = api.node(photo)
    live = node["live"]
    assert node["size"] == PAIR_SIZE and not node["history"]
    assert live["size"] == len(MOVIE) and live["hash"] == hashlib.sha256(MOVIE).hexdigest()
    assert not any(v["id"] == live["version"] for v in api.state()["versions"])
    assert api.request(f'/api/download?version={node["current"]}') == IMAGE
    assert api.request(f'/api/download?version={live["version"]}') == MOVIE
    return node["current"], live["version"]


def check_exports(api, photo):
    items = api.selection(photo)
    expected = {f"媒体空间/{photo}/旅行.png": IMAGE, f"媒体空间/{photo}/旅行.MOV": MOVIE}
    with zipfile.ZipFile(io.BytesIO(api.request("/api/export", items))) as archive:
        assert len(archive.namelist()) == 2
        for path, content in expected.items():
            assert archive.read(path) == content
    api.request("/api/portable/export", dict(items=items, versions="history"), expected=409)
    for scope in ["current", "all"]:
        ticket = api.request("/api/portable/export", dict(items=items, versions=scope))["ticket"]
        try:
            payload = api.request(f"/api/portable/download?ticket={ticket}&part=1")
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                entries = json.loads(archive.read("manifest.json"))["entries"]
                assert len(entries) == 2
                for entry in entries:
                    path = entry["path"]
                    content = expected[path.removeprefix("files/")]
                    assert archive.read(path) == content
                    assert entry["sha256"] == hashlib.sha256(content).hexdigest()
        finally:
            api.request("/api/portable/release", dict(ticket=ticket))


def check(binary):
    owner = dict(name="owner", password=secrets.token_hex(16))
    guest = dict(name="guest", password=secrets.token_hex(16))
    with server(binary) as api:
        api.action("setup", **owner, quota=PAIR_SIZE + SIZE)
        api.action("addUser", **guest, quota=PAIR_SIZE)
        other = Client(api.port)
        other.action("login", **guest)
        image = upload(api)
        bad = upload(api, name="音频.mp4", content=movie(b"soun"))
        api.action("livePair", image=image, video=bad, confirm=True, expected=409)
        assert not api.state()["nodes"]
        api.action("saveUpload", **bad, expected=409)
        api.action("cancelUpload", **bad)
        video = upload(api, name="旅行.MOV", content=MOVIE)
        # A valid MOV may be saved alone, but can never act as the still image.
        api.action("livePair", image=video, video=image, confirm=True, expected=409)
        api.action("livePair", image=image, video=video, confirm=False, expected=409)
        api.action("livePair", image=image, video=image, confirm=True, expected=409)
        other.action("livePair", image=image, video=video, confirm=True, expected=409)
        assert api.state()["user"]["reserved"] == PAIR_SIZE and not api.state()["nodes"]
        request = dict(image=image, video=video, confirm=True, key=secrets.token_hex(16))
        photo = api.action("livePair", **request)["node"]
        assert api.action("livePair", **request)["node"] == photo
        api.action("livePair", image=image, video=video, confirm=True, expected=409)
        assert len(api.state()["nodes"]) == 1
        assert api.state()["user"]["used"] == PAIR_SIZE and not api.state()["user"]["reserved"]
        still, companion = check_streams(api, photo)
        other.request(f"/api/download?version={companion}", expected=409)
        assert api.request(f"/api/thumb?version={still}").startswith(b"\xff\xd8")
        api.request(f"/api/thumb?version={companion}", expected=409)
        other.request(f"/api/thumb?version={still}", expected=409)
        api.action("photoSettings", epoch=api.state()["photoSettings"]["epoch"], thumbs=False)
        api.request(f"/api/thumb?version={still}", expected=409)
        api.action("photoSettings", epoch=api.state()["photoSettings"]["epoch"], thumbs=True)
        for op in ("restoreVersion", "deleteVersion"):
            api.edit(op, photo, version=companion, expected=409)
        api.edit("collVersion", photo, version=companion, keep=True, note="", expected=409)
        api.edit("collPreview", photo, policy="count", amount=0, expected=409)
        for move in [True, False]:
            transfer(api, 0, photo, move=move, expected=409)
        check_exports(api, photo)
        print("通过：实况配对失败保留、重复请求、配额、缩略图、归属权限、版本保护与两种打包导出")

        file = api.action("saveUpload", **upload(api, parent=0))["node"]
        assert api.state()["admin"]["objects"] == PAIR_SIZE
        waiting = api.action("createUpload", name="x.png", size=1, parent=-1)
        assert waiting["status"] == "waiting" and not api.state()["user"]["reserved"]
        api.action("cancelUpload", id=waiting["id"], rev=waiting["rev"])
        api.edit("share", photo, version=companion, expected=409)
        api.action("collShare", items=selection(api, (photo, companion)), days=3, expected=409)
        single = api.edit("share", photo)["token"]
        assert api.node(photo)["shares"] == 1
        assert public(api, single) == IMAGE and public(api, single, companion) == MOVIE
        grouped = api.action("collShare", items=selection(api, (photo, still), (file, api.node(file)["current"])), days=1)
        manifest = api.request("/api/share-list", dict(token=grouped["token"]))["entries"]
        assert [e["version"] for e in manifest] == [still, companion, api.node(file)["current"]]
        reversed_link = api.action("collShare", items=selection(api, (file, api.node(file)["current"]), (photo, still)))
        ordered = api.request("/api/share-list", dict(token=reversed_link["token"]))["entries"]
        assert [e["version"] for e in ordered] == [api.node(file)["current"], still, companion]
        assert [row["version"] for row in api.state()["collections"]["entries"]
                if row["share"] == reversed_link["id"]] == [entry["version"] for entry in ordered]
        api.action("revokeShare", id=reversed_link["id"], rev=api.node(file)["rev"])
        assert api.node(photo)["shares"] == 2
        for space, days in [("photos", 3), ("files", 7)]:
            api.action("recycleRule", space=space, days=days, enabled=True, include=False, rev=0, confirm=True)
        before_trash = api.node(file)["rev"]
        api.edit("trash", photo)
        assert api.node(file)["rev"] > before_trash and api.node(file)["shares"] == 0
        api.edit("trash", file)
        public(api, single, companion, expected=409)
        public(api, grouped["token"], expected=409)
        api.request(f"/api/download?version={companion}", expected=409)
        assert api.action("purgePreview", ids=[photo]) == dict(logical=PAIR_SIZE, physical=len(MOVIE))
        assert api.action("purgePreview", ids=[file, photo]) == dict(logical=PAIR_SIZE + SIZE, physical=PAIR_SIZE)
        state = api.state()
        assert state["photoRule"]["items"] == [photo] and state["rule"]["items"] == [file]
        api.action("recycleRule", space="files", enabled=False, days=7, rev=state["rule"]["rev"])
        assert not api.state()["rule"]["items"] and api.state()["photoRule"] == state["photoRule"]
        api.action("recycleRule", space="files", days=7, rev=api.state()["rule"]["rev"], enabled=True,
                   include=True, items=[[file, api.node(file)["rev"]]], confirm=True)
        assert api.state()["rule"]["items"] == [file]
        backup = api.action("backup")["name"]
        print("通过：成组分享、撤销链接、独立清理规则、逻辑及物理释放预估")

    subprocess.run([binary, "--restore", backup], cwd=binary.parent, check=True)
    with server(binary) as api:
        api.action("login", **owner)
        assert not api.state()["rule"]["enabled"] and not api.state()["photoRule"]["enabled"]
        api.edit("restore", photo, parent=-1)
        assert check_streams(api, photo) == (still, companion)
        public(api, single, expected=409)
        api.edit("trash", photo)
        api.edit("purge", photo)
        assert api.state()["user"]["used"] == SIZE and api.state()["admin"]["objects"] == SIZE
        api.edit("purge", file)
        assert not api.state()["user"]["used"] and not api.state()["admin"]["objects"]
        print("通过：实况两份原件备份恢复、旧链接保持撤销、去重内容按引用释放")


if __name__ == "__main__":
    with instance("album-upload") as binary:
        check_album_uploads(binary)
    with instance("live") as binary:
        check(binary)
