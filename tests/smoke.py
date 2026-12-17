"""Offline HTTP and restore check. Run ./dev cargo build, then ./dev python3 -B tests/smoke.py."""

import http.client
import io
import json
import os
from contextlib import contextmanager
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from urllib.parse import urlencode
import zipfile

if not __debug__:
    raise SystemExit("接口测试依赖断言，请移除 -O 或 PYTHONOPTIMIZE 后重试")


WORK = Path(__file__).resolve().parents[1] / ".work"
CONTENT = "同一份文件，独立的逻辑副本".encode() + bytes(range(256))
SIZE = len(CONTENT)


@contextmanager
def server(binary):
    # Let the OS allocate a free loopback port. Only contact our own child.
    proc = subprocess.Popen(
        [binary, "--port", "0"], cwd=binary.parent, stdout=subprocess.PIPE
    )
    try:
        first = proc.stdout.readline()
        match = re.search(rb"http://127\.0\.0\.1:(\d+)", first)
        assert match, f"服务未就绪 {first!r}"
        api = Client(int(match[1]))
        yield api
        api.request("/api/stop", b"")
        assert proc.wait(timeout=15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()


class Client:
    def __init__(self, port):
        self.port = port
        self.cookie = ""

    def request(self, path, body=None, expected=200):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {"X-Drive": "1", "Cookie": self.cookie}
        if isinstance(body, dict):
            headers["Content-Type"] = "application/json"
            body = json.dumps(body).encode()
        elif isinstance(body, list):
            headers = {"Cookie": self.cookie, "Content-Type": "application/x-www-form-urlencoded"}
            body = urlencode({"items": json.dumps(body)}).encode()
        try:
            conn.request("GET" if body is None else "POST", path, body, headers)
            response = conn.getresponse()
            raw = response.read()
            assert response.status == expected, (path, response.status, raw[:512])
            if response.getheader("Set-Cookie"):
                self.cookie = response.getheader("Set-Cookie").split(";")[0]
            return json.loads(raw) if response.getheader("Content-Type", "").startswith("application/json") else raw
        finally:
            conn.close()

    def action(self, action, expected=200, **fields):
        fields.setdefault("key", secrets.token_hex(16))
        return self.request("/api/action", dict(action=action, **fields), expected)

    def state(self):
        return self.request("/api/state")

    def node(self, node_id):
        return next(n for n in self.state()["nodes"] if n["id"] == node_id)

    def wait_index(self, nid, photo=None):
        end = time.monotonic()+25
        while time.monotonic()<end:
            n=self.node(nid)
            state=n["photo"]["index"][photo] if photo else n["index"]
            if state=="ready":
                return n
            assert state=="pending", n
            time.sleep(.1)
        raise AssertionError("索引超时")

    def edit(self, action, node_id, **fields):
        return self.action(action, id=node_id, rev=self.node(node_id)["rev"], **fields)

    def selection(self, *ids):
        return [{"id": i, "rev": self.node(i)["rev"]} for i in ids]

    def upload(self, name):
        task = self.action("createUpload", name=name, parent=0, size=SIZE)
        assert task["status"] == "uploading"
        url = f"/api/part?id={task['id']}&offset=0"
        self.request(url, CONTENT)
        self.request(url, CONTENT)
        result = self.action("finishUpload", id=task["id"])
        assert result["status"] == "ready"
        return dict(id=result["id"], rev=result["rev"])


def run(binary):
    credentials = {"name": "owner", "password": secrets.token_hex(16)}
    staging = binary.parent / "data/staging"
    with server(binary) as api:
        assert api.state()["setup"]
        api.action("setup", quota=SIZE * 4, **credentials)
        first = api.upload("原件.bin")
        original = api.action("saveUpload", **first)["node"]
        again = api.upload("原件.bin")
        error = api.action("saveUpload", expected=409, **again)
        assert "同名" in error["error"]
        state = api.state()
        assert len(state["nodes"]) == 1 and state["user"]["reserved"] == SIZE
        assert api.request(f"/api/download?upload={again['id']}") == CONTENT
        change = dict(name="副本.bin", confirm=True, key=secrets.token_hex(16), **again)
        other = api.action("saveUpload", **change)["node"]
        assert api.action("saveUpload", **change)["node"] == other
        state = api.state()
        assert state["user"]["used"] == 2 * SIZE and state["user"]["reserved"] == 0
        assert state["admin"]["objects"] == SIZE
        folder = api.action("mkdir", parent=0, name="资料")["id"]
        api.edit("rename", original, name="文件.bin")
        api.edit("move", original, parent=folder)
        api.edit("favorite", original, value=True)
        api.edit("tags", original, tags="示例")
        api.edit("description", original, description="画册来源\n第二行")
        old = api.selection(folder)
        api.action("mkdir", parent=folder, name="空目录")
        api.request("/api/export", old, expected=409)
        selected = api.selection(folder, original, original, other)
        with zipfile.ZipFile(io.BytesIO(api.request("/api/export", selected))) as archive:
            assert sorted(archive.namelist()) == sorted(
                ["资料/", "资料/空目录/", "资料/文件.bin", "副本.bin"]
            )
            assert all(entry.compress_type == zipfile.ZIP_STORED for entry in archive.infolist())
            assert archive.read("资料/文件.bin") == archive.read("副本.bin") == CONTENT
        for _ in range(100):
            if not list(staging.glob("export-*.zip.part")):
                break
            time.sleep(0.02)
        assert not list(staging.glob("export-*.zip.part"))
        api.edit("trash", folder)
        assert api.node(original)["trash"] == folder
        api.request("/api/export", api.selection(original), expected=409)
        print("通过：目录和批量打包、去除重复选择、修订检查、回收站隔离、下载暂存回收")
        api.edit("restore", folder, parent=0)
        assert api.node(original)["fav"] and api.node(original)["tags"] == "示例"
        api.edit("trash", other)
        assert api.action("purgePreview",ids=[other]) == {"logical": SIZE, "physical": 0}
        api.edit("purge", other)
        version = api.node(original)["current"]
        assert api.request(f"/api/download?version={version}") == CONTENT
        print("通过：上传、同名冲突、幂等保存、去重配额、文件整理和回收站")

        api.edit("share", original, days=2)
        pending = api.upload("等待保存.bin")
        api.action("createUpload", parent=0, name="未完成.bin", size=SIZE)
        key = secrets.token_hex(16)
        folder_path = binary.parent / "data/backups"
        (folder_path / f"{key}.zip").write_bytes(b"incomplete")
        api.action("backup", key=key, expected=409)
        assert (folder_path / f"{key}.zip").read_bytes() == b"incomplete"
        api.action("deleteBackup", name=f"{key}.zip")
        backup = api.action("backup")["name"]
        shutil.copy(folder_path / backup, folder_path / f"{key}.zip")
        assert api.action("backup", key=key)["name"] == f"{key}.zip"
        api.action("deleteBackup", name=f"{key}.zip")
        old_cookie = api.cookie
        api.edit("trash", folder)
        api.edit("purge", folder)
        assert api.state()["user"]["used"] == 0

    subprocess.run([binary, "--restore", backup], cwd=binary.parent, check=True, timeout=30)
    orphan = staging / f"export-{secrets.token_hex(32)}.zip.part"
    unrelated = staging / "export-unrecognized.zip.part"
    orphan.touch()
    unrelated.touch()
    with server(binary) as api:
        assert not orphan.exists() and unrelated.exists()
        api.cookie = old_cookie
        assert "user" not in api.state()
        api.action("login", **credentials)
        state = api.state()
        assert not state["shares"] and not state["records"]
        assert state["user"]["used"] == SIZE and state["user"]["reserved"] == SIZE
        assert api.node(original)["description"] == "画册来源\n第二行"
        assert api.request(f"/api/download?version={version}") == CONTENT
        assert api.request(f"/api/download?upload={pending['id']}") == CONTENT
        assert api.action("saveUpload", **pending)["status"] == "saved"
        print("通过：备份、离线恢复、旧会话与分享失效、待保存内容可继续保存")
        old = state["admin"]["previous"][0]["name"]
        api.action("deletePrevious",name=old)
        assert not api.state()["admin"]["previous"]
        saved = api.node(original)
        api.edit("defer",original,op="rename",name="计划改名.bin",parent=folder)
        plan = api.state()["plans"][0]
        assert api.node(original)["name"] == saved["name"]
        api.edit("rename",original,plan=plan["id"],name=plan["name"])
        assert not api.state()["plans"]
        assert api.node(original)["name"] == plan["name"]
        tree = api.action("mkdirTree",name="导入",parent=0,paths=["", "甲/乙", "甲/丙"])
        assert api.node(tree["folders"]["甲/乙"])["parent"] == tree["folders"]["甲"]
        assert api.node(tree["folders"]["甲/丙"])["parent"] == tree["folders"]["甲"]
        api.action("mkdirTree",expected=409,name="导入",parent=0,paths=["重复"])
        assert not any(n["name"]=="重复" for n in api.state()["nodes"])
        print("通过：去重清理预览、旧副本清理、延后改名、目录导入和冲突回滚")
        child = Client(api.port)
        member = {"name":"guest","password":secrets.token_hex(16)}
        api.action("addUser",quota=SIZE,**member)
        child.action("login",**member)
        assert not child.state()["nodes"]
        task = child.upload("other.bin")
        assert child.state()["user"]["reserved"]==SIZE
        child.action("saveUpload",**task)
        assert child.state()["user"]["used"]==SIZE
        assert api.state()["admin"]["objects"] == SIZE
        member_id = child.state()["user"]["id"]
        child.action("verifyObjects", expected=409)
        api.action("deleteUser", expected=409, id=member_id, name=member["name"])
        api.action("editUser",id=member_id,quota=SIZE,disabled=True)
        assert "user" not in child.state()
        api.action("deleteUser", expected=409, id=member_id, name="拼错")
        api.action("deleteUser", id=member_id, name=member["name"])
        assert len(api.state()["admin"]["users"]) == 1
        assert api.request(f"/api/download?version={version}") == CONTENT
        print("通过：账号隔离、配额耗尽后保存、跨账号去重、停用并删除账号")
        halfway = api.action("createUpload", name="重启后继续.bin", parent=folder, size=SIZE)
        upload_id = halfway["id"]
        api.request(f"/api/part?id={upload_id}&offset=0", CONTENT[:73])
        api.edit("rename", folder, name="改变的目录")
    with server(binary) as api:
        api.action("login", **credentials)
        receipts = api.action("partList", id=upload_id)
        assert len(receipts) == 1 and receipts[0][:2] == [0, 73]
        api.request(f"/api/part?id={upload_id}&offset=73", CONTENT[73:])
        task = api.action("finishUpload", id=upload_id)
        api.action("saveUpload", expected=409, id=upload_id, rev=task["rev"])
        assert api.request(f"/api/download?upload={upload_id}") == CONTENT
        saved = api.action("saveUpload", id=upload_id, rev=task["rev"], parent=0, confirm=True)
        assert api.node(saved["node"])["parent"] == 0
        print("通过：重启后断点续传、原目录改变后拒绝自动保存、手动换位置")
        settings = api.state()["settings"]
        settings["dedup"] = False
        api.action("adminSettings", settingsRev=0, **settings)
        separate = api.upload("不去重.bin")
        assert api.state()["admin"]["objects"] == 2 * SIZE
        settings["dedup"] = True
        api.action("adminSettings", expected=409, settingsRev=0, **settings)
        api.action("adminSettings", settingsRev=1, **settings)
        api.action("verifyObjects")
        damaged = next((binary.parent / "data/objects").iterdir())
        damaged.write_bytes(bytes(SIZE))
        api.action("verifyObjects", expected=409)
        api.action("consolidate", expected=409)
        assert api.state()["admin"]["objects"] == 2 * SIZE
        damaged.write_bytes(CONTENT)
        api.action("consolidate")
        api.action("consolidate")
        api.action("verifyObjects")
        state = api.state()
        assert state["admin"]["objects"] == SIZE and state["admin"]["logical"] == 4 * SIZE
        assert state["user"]["used"] == 3 * SIZE and state["user"]["reserved"] == SIZE
        assert api.request(f"/api/download?upload={separate['id']}") == CONTENT
        assert api.request(f"/api/download?version={version}") == CONTENT
        print("通过：去重开关、过期设置写入拦截、同长度损坏检测、整理失败回滚、重复整理和配额一致性")
        cookie = api.cookie
        locked = subprocess.run(
            [binary, "--reset-owner"], cwd=binary.parent, input=b"RESET\n",
            capture_output=True, timeout=10
        )
        assert locked.returncode != 0 and "已运行" in locked.stderr.decode()
    reset = subprocess.run(
        [binary, "--reset-owner"], cwd=binary.parent, input=b"RESET\n",
        capture_output=True, check=True, timeout=15
    )
    password = re.search(r"新密码为 ([0-9a-f]{24})", reset.stdout.decode()).group(1)
    with server(binary) as api:
        api.cookie = cookie
        assert "user" not in api.state()
        api.action("login", expected=409, **credentials)
        api.action("login", name=credentials["name"], password=password)
        assert api.request(f"/api/download?version={version}") == CONTENT
        api.action("prefs", previous={}, prefs={"grid":True})
        api.action("prefs", previous={}, prefs={}, expected=409)
        assert api.state()["user"]["prefs"] == {"grid":True}
        print("通过：实例互斥、离线重置所有者密码、旧会话失效、偏好冲突保护")


def search_checks(binary):
    with server(binary) as api:
        owner_password = secrets.token_hex(16)
        api.action("setup", name="admin", password=owner_password)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("word/document.xml",
                '<w:document><w:p><w:r><w:t>星球探险 Voyage</w:t></w:r></w:p></w:document>')
        doc = buf.getvalue()

        def upload(name, data, client=api, **extra):
            t = client.action("createUpload", parent=0, name=name, size=len(data), **extra)
            client.request(f"/api/part?id={t['id']}&offset=0", data)
            complete = client.action("finishUpload", id=t["id"])
            return client.action("saveUpload", id=t["id"], rev=complete["rev"])["node"]

        terms = {"terms":[{"value":v, "match":"contains"} for v in ["星球", "VOYAGE", "再次更新"]]}
        idx = upload("正文.docx", doc)
        api.edit("description", idx, description="原始描述")
        api.wait_index(idx)
        api.request("/api/index", {"id":idx, "text":"forged"}, expected=404)
        clone = api.edit("copy", idx, parent=0, name="另一个.docx")["id"]
        assert api.node(clone)["description"] == "原始描述"
        api.edit("description", clone, description="")
        assert api.node(idx)["description"] == "原始描述"
        hits = api.request("/api/search", terms)
        assert len(hits) == 2 and all(x["hits"] == [0,1] for x in hits)
        assert api.state()["admin"]["indexed"] == 1
        other = Client(api.port)
        member = {"name":"other","password":secrets.token_hex(16)}
        api.action("addUser",quota=SIZE*100,**member)
        other.action("login",**member)
        assert other.request("/api/search",terms) == []
        api.action("indexPause",category="documents",paused=True)
        api.edit("trash",clone)
        assert [x["id"] for x in api.request("/api/search",terms)] == [idx]
        api.edit("rename",idx,name="新内容.txt")
        # The recycled copy still owns its index. Only an explicit inclusive
        # search may see it. Restoring with another format drops the final
        # matching reference just as a rename would.
        assert api.request("/api/search", terms) == []
        inclusive = dict(terms, trash=True)
        assert [x["id"] for x in api.request("/api/search", inclusive)] == [clone]
        assert other.request("/api/search", inclusive) == []
        assert api.state()["admin"]["indexed"] == 1
        api.edit("restore", clone, parent=0, name="recover.bin")
        assert api.request("/api/search", inclusive) == []
        assert api.state()["admin"]["indexed"] == 0, "恢复时更换格式后旧索引应释放"
        api.edit("trash", clone)
        api.edit("purge", clone)
        upload("新内容.txt","再次更新".encode(),target=idx,target_rev=api.node(idx)["rev"])
        api.action("indexPause",category="documents",paused=False)
        api.wait_index(idx)
        assert api.request("/api/search",terms)[0]["hits"] == [2]
        old = api.state()
        api.action("adminSettings",settingsRev=old["admin"]["settingsRev"],
                   **dict(old["settings"],documents=False))
        assert api.state()["admin"]["indexStats"] == old["admin"]["indexStats"]
        assert api.request("/api/search",terms)==[]
        assert api.node(idx)["index"] == "off"
        stale_epoch=api.state()["indexEpoch"]
        api.action("rebuildIndex",engine="ocr",epoch=stale_epoch)
        assert api.state()["admin"]["indexed"] == 1
        api.action("adminSettings",settingsRev=api.state()["admin"]["settingsRev"],**old["settings"])
        assert api.node(idx)["index"] == "ready"
        assert api.request("/api/search",terms)[0]["hits"] == [2]
        api.action("clearIndex",engine="documents",epoch=stale_epoch,expected=409)
        # Both accounts own the same bytes. Generation is paused for
        # documents globally and the OCR engine still works independently.
        api.action("indexPause",category="documents",paused=True,**{"global": True})
        pending = upload("未处理.txt", "等待提取".encode())
        other_doc = upload("新内容.txt", "再次更新".encode(), other)
        from background import label
        image = upload("截屏.png", label())
        other_image = upload("截屏.png", label(), other)
        api.wait_index(image)
        other.wait_index(other_image)

        query = {"terms": [{"value": word, "match": "contains"}
                           for word in ("再次更新", "HEL", "等待提取")]}

        def matches(client):
            rows = client.request("/api/search", query)
            return {r["id"]: r["hits"] for r in rows if r["hits"]}

        doc_result = {idx: [0]}
        owner_results = {**doc_result, image: [1]}
        member_results = {other_image: [1]}
        assert matches(api) == owner_results and matches(other) == member_results
        before = api.state()
        api.action("adminSettings", settingsRev=before["admin"]["settingsRev"],
                   **dict(before["settings"], ocr=False))
        saved = api.state()
        assert saved["admin"]["indexed"] == 3
        assert saved["admin"]["indexStats"] == before["admin"]["indexStats"]
        assert matches(api) == doc_result and not matches(other)
        assert api.node(pending)["index"] == other.node(other_doc)["index"] == "pending"
        backup = api.action("backup")["name"]

        # The old result survives a rebuild. Only an explicit clear removes it.
        api.action("rebuildIndex", engine="documents", epoch=api.state()["indexEpoch"])
        assert api.node(idx)["index"] == "ready" and matches(api) == doc_result
        api.action("adminSettings",settingsRev=api.state()["admin"]["settingsRev"],
                   **dict(api.state()["settings"],documents=False))
        api.action("clearIndex",engine="documents",epoch=api.state()["indexEpoch"])
        api.action("clearIndex", engine="ocr", epoch=api.state()["indexEpoch"])
        assert api.state()["admin"]["indexed"] == 0
        print("通过：压缩 DOCX 搜索、描述复制、账号隔离、关闭不清除、重新开启立即命中、按类别重建")
    subprocess.run([binary, "--restore",backup],cwd=binary.parent,check=True,timeout=30)
    with server(binary) as api:
        api.action("login",name="admin",password=owner_password)
        other = Client(api.port)
        other.action("login", **member)
        restored = api.state()
        assert restored["settings"] == saved["settings"] and not restored["settings"]["ocr"]
        assert restored["admin"]["indexStats"] == saved["admin"]["indexStats"]
        assert api.node(idx)["description"] == "原始描述"
        assert api.node(idx)["index"] == "ready"
        assert api.node(image)["index"] == other.node(other_image)["index"] == "off"
        assert matches(api) == doc_result and not matches(other)
        assert api.node(pending)["index"] == other.node(other_doc)["index"] == "pending"

        # No index requests after restore. Re-enabling OCR must reuse its saved
        # text immediately, without exposing a different account's results.
        api.action("adminSettings", settingsRev=restored["admin"]["settingsRev"],
                   **dict(restored["settings"], ocr=True))
        assert api.node(image)["index"] == other.node(other_image)["index"] == "ready"
        assert matches(api) == owner_results and matches(other) == member_results
        assert api.node(pending)["index"] == other.node(other_doc)["index"] == "pending"
        print("通过：整站恢复保留描述、文档与已关闭的图片索引，重新启用直接命中，待提取状态与账号隔离不变")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="smoke-", dir=WORK) as isolated:
        binary = Path(isolated) / ("cloud-drive.exe" if os.name == "nt" else "cloud-drive")
        shutil.copy(WORK / "target" / os.environ.get("PROFILE", "debug") / binary.name, binary)
        run(binary)
        nested = Path(isolated) / "search"
        nested.mkdir()
        search_checks(Path(shutil.copy(binary,nested)))
