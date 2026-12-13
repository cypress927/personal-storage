"""Exercise versions, pinned manifests and cleanup in a disposable drive."""
import http.client
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
from urllib.parse import urlencode

from smoke import Client, WORK, server


def contents(api, name, text, target=0):
    body = text.encode()
    created = api.action("createUpload", name=name, size=len(body), parent=0, target=target,
                         target_rev=api.node(target)["rev"] if target else 0)
    api.request(f"/api/part?id={created['id']}&offset=0", body)
    ready = api.action("finishUpload", id=created["id"])
    return {"id": ready["id"], "rev": ready["rev"]}


def publish(api, name, text, target=0):
    node = api.action("saveUpload", **contents(api, name, text, target))["node"]
    return node, api.node(node)["current"]


def public(api, token, version=None, code="", expected=200, span=None):
    fields = {"token": token, "code": code}
    if version is not None:
        fields["version"] = version
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if span:
        headers["Range"] = span
    conn = http.client.HTTPConnection("127.0.0.1", api.port, timeout=10)
    try:
        conn.request("POST", "/api/public", urlencode(fields), headers)
        result = conn.getresponse()
        data = result.read()
        assert result.status == expected, (result.status, data[:180])
        return data
    finally:
        conn.close()


def selection(api, *pairs):
    return [dict(id=n, rev=api.node(n)["rev"], version=v) for n, v in pairs]


def link_selection(api):
    return [dict(id=r["id"], rev=r["rev"]) for r in api.state()["shares"]]


def run(binary):
    owner = {"name": "owner", "password": secrets.token_hex(16)}
    with server(binary) as api:
        api.action("setup", quota=10_000_000, **owner)
        guest = {"name": "guest", "password": secrets.token_hex(16)}
        api.action("addUser", quota=10_000_000, **guest)
        child = Client(api.port)
        child.action("login", **guest)
        a, a1 = publish(api, "画册.txt", "旧画册")
        b, b1 = publish(api, "简介.txt", "summary")
        _, a2 = publish(api, "", "画册第二版", a)
        _, a3 = publish(api, "", "画册第三版", a)
        _, a4 = publish(api, "", "画册第四版", a)

        api.edit("collVersion", a, note="保留原稿", version=a1, keep=True)
        api.edit("deleteVersion", a, version=a1, expected=409)
        child.action("collVersion", id=a, rev=api.node(a)["rev"], note="跨账号",
                     version=a1, keep=False, expected=409)
        child.action("collShare", items=selection(api, (a, a1)), days=2, expected=409)
        api.action("collShare", items=selection(api, (a, b1)), days=2, expected=409)
        assert not api.state()["shares"]

        key = secrets.token_hex(16)
        items = selection(api, (b, b1), (a, a2))
        link = api.action("collShare", items=items, days=1, code="提取码", key=key)
        assert api.action("collShare", items=items, days=1, code="提取码", key=key) == link
        token = link["token"]
        access = {"token": token, "code": "提取码"}
        assert len(api.state()["shares"]) == 1
        assert len(api.state()["collections"]["entries"]) == 2
        assert not child.state()["collections"]["entries"]
        assert api.node(a)["shares"] == api.node(b)["shares"] == 1
        public(api, token, a2, expected=409)
        api.request("/api/share-list", {"token": token, "code": "错误"}, expected=409)
        manifest = api.request("/api/share-list", access)
        assert [r["version"] for r in manifest["entries"]] == [b1, a2]
        assert not any("note" in r or "node" in r for r in manifest["entries"])
        assert public(api, **access) == b"summary"
        assert public(api, **access, span="bytes=1-3", expected=206) == b"umm"
        assert public(api, **access, version=a2) == "画册第二版".encode()
        public(api, **access, version=a4, expected=409)
        api.edit("rename", a, name="新名字.txt")
        assert api.request("/api/share-list", access) == manifest

        api.action("pauseShare", **link_selection(api)[0], value=True)
        public(api, **access, expected=409)
        api.request("/api/share-list", access, expected=409)
        api.edit("deleteVersion", a, version=a2, expected=409)
        plan = api.edit("collPreview", a, policy="count", amount=0)
        assert plan["ids"] == [a3] and set(plan["skipped"]) == {a1, a2}
        assert not api.edit("collPreview", a, policy="count", amount=1)["ids"]
        assert not api.edit("collPreview", a, policy="days", amount=1)["ids"]
        api.edit("collClean", a, policy="count", amount=0, ids=[a2], expected=409)
        old_rev = api.node(a)["rev"]
        api.action("pauseShare", **link_selection(api)[0], value=False)
        api.action("collClean", id=a, rev=old_rev, policy="count", amount=0,
                   ids=plan["ids"], expected=409)
        held = api.state()["user"]["used"]
        api.edit("collClean", a, policy="count", amount=0, ids=plan["ids"])
        assert api.state()["user"]["used"] == held - len("画册第三版".encode())
        assert public(api, **access, version=a2) == "画册第二版".encode()
        print("通过：版本保护、固定清单、精确授权、访问码、暂停、恢复、按数量清理及过期确认拒绝")

        # Disabling history cannot discard a protected current version.
        api.edit("restoreVersion", a, version=a2)
        settings = api.state()["settings"]
        api.action("adminSettings", settingsRev=api.state()["admin"]["settingsRev"],
                   **dict(settings, history=False))
        waiting = contents(api, "", "替换仍被分享的版本", a)
        api.action("saveUpload", **waiting, discardHistory=True, expected=409)
        api.action("cancelUpload", **waiting)
        api.edit("restoreVersion", a, version=a1)
        waiting = contents(api, "", "替换指定保留版本", a)
        api.action("saveUpload", **waiting, discardHistory=True, expected=409)
        api.action("cancelUpload", **waiting)
        api.edit("restoreVersion", a, version=a4)

        old = api.edit("share", b, version=b1, days=2)
        assert public(api, old["token"]) == b"summary"
        links = link_selection(api)
        child.action("collRevoke", items=links, expected=409)
        api.action("collRevoke", items=links + [{"id": -1, "rev": 0}], expected=409)
        assert len(api.state()["shares"]) == 2
        assert api.action("collRevoke", items=links)["count"] == 2
        public(api, **access, expected=409)
        public(api, old["token"], expected=409)

        link = api.action("collShare", items=selection(api, (b, b1), (a, a2)), days=2)
        api.edit("trash", a)
        api.edit("restore", a, parent=0)
        public(api, link["token"], expected=409)
        assert not api.state()["shares"] and not api.state()["collections"]["entries"]
        assert api.node(b)["shares"] == 0
        print("通过：替换保护、旧版链接兼容、同文件多个链接原子撤销、清单次项回收后整条链接永久失效")

    # Only this isolated, stopped test database is adjusted to simulate age.
    db = sqlite3.connect(binary.parent / "data/state/drive.sqlite3")
    try:
        db.execute("UPDATE versions SET created=0 WHERE id=?", (a2,))
        db.commit()
    finally:
        db.close()
    with server(binary) as api:
        api.action("login", **owner)
        plan = api.edit("collPreview", a, policy="days", amount=14)
        assert plan["ids"] == [a2]
        api.edit("collClean", a, policy="days", amount=14, ids=plan["ids"])
        api.action("collShare", items=selection(api, (b, b1), (a, a1)), days=2)
        backup = api.action("backup")["name"]
    subprocess.run([binary, "--restore", backup], cwd=binary.parent, check=True, timeout=30)
    with server(binary) as api:
        api.action("login", **owner)
        state = api.state()
        assert not state["shares"] and not state["collections"]["entries"]
        v = next(v for v in state["versions"] if v["id"] == a1)
        assert v["note"] == "保留原稿" and v["keep"]
        assert not any(v["id"] == a2 for v in state["versions"])
        print("通过：按时间清理、备份恢复保留版本备注和指定保留、旧分享清单失效")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="collections-", dir=WORK) as directory:
        executable = "cloud-drive.exe" if os.name == "nt" else "cloud-drive"
        binary = Path(directory) / executable
        shutil.copy(WORK / "target" / os.environ.get("PROFILE", "debug") / executable, binary)
        run(binary)
