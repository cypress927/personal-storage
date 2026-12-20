"""An empty installation can find, verify and restore a point without its creator."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
import subprocess
import tempfile
import time
import zipfile

from support import Client, SCRATCH, instance, server


def wait(api, *, fetch=False, expected="done"):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        state = api.request("/api/remote")
        job = state["fetch"] if fetch else state["plans"][0]
        if job["status"] in ("done", "failed", "blocked", "stopped", "paused"):
            assert job["status"] == expected, job
            return job
        time.sleep(.08)
    raise AssertionError(job)


def create(binary, root, owner, content, password):
    with server(binary) as api:
        api.action("setup", quota=8_000_000, **owner)
        member = dict(name="member", password=secrets.token_hex(16))
        api.action("addUser", quota=100000, **member)
        regular = Client(api.port)
        regular.action("login", **member)
        regular.request("/api/remote", expected=409)
        regular.action("remoteClear", expected=409)
        api.action("remoteStore", name="网盘本身", kind="local", root=str(binary.parent), expected=409)
        remote = dict(name="资料", kind="webdav", host="https://example.invalid", user="user")
        web = api.action("remoteStore", password=password, **remote)
        assert password not in json.dumps(api.request("/api/remote"))
        api.action("remoteStore", id=web["id"], rev=1, **dict(remote, host="https://other.invalid"), expected=409)
        store = api.action("remoteStore", name="备份盘", kind="local", root=str(root))
        browse = dict(store=store["id"], rev=1)
        api.request("/api/remote", dict(browse, path="../"), expected=409)
        plan = dict(name="全部", store=store["id"], storeRev=1, kind="site", path="副本",
                    keep=2, trigger="manual", mode="on")
        job = api.action("remotePlan", **plan)
        api.action("remotePlan", **dict(plan, path="副本/重复"), expected=409)
        alias = api.action("remoteStore", name="同一目录", kind="local", root=str(root), readOnly=True)
        api.action("remotePlan", **dict(plan, store=alias["id"], kind="pull", policy="replace",
                                      conflict="stop", folder=True), expected=409)
        task = api.action("createUpload", name="内容.bin", size=len(content), parent=0)
        api.request(f"/api/part?id={task['id']}&offset=0", content)
        ready = api.action("finishUpload", id=task["id"])
        node = api.action("saveUpload", id=task["id"], rev=ready["rev"])["node"]
        api.upload("待保存.txt")
        folder = root / "副本" / "cloud-drive-v1"
        block = folder / "blocks" / hashlib.sha256(content).hexdigest()
        for n in range(3):
            api.action("saveUpload", **api.upload(f"第{n}份.txt"))
            payload = dict(id=job["id"], rev=job["rev"], op="run", key=secrets.token_hex(16))
            job = api.action("remoteControl", **payload)
            assert job == api.action("remoteControl", **payload)
            result = wait(api)
            assert "未完成" not in result["message"], result
            assert block.read_bytes() == content
            if not n:
                first = next((folder / "points").iterdir())
                original = block.stat().st_mtime_ns
            assert original == block.stat().st_mtime_ns
        points = list((folder / "points").iterdir())
        assert len(points) == 2 and not first.exists()
        refs = {piece["hash"] for p in points for piece in json.loads(p.read_bytes())["pieces"]}
        assert refs == {p.name for p in (folder / "blocks").iterdir()}
        assert len(api.request("/api/remote")["history"]) == 3
        api.action("remoteClear")
        assert not api.request("/api/remote")["history"]
    # Crash after publication, before committing the local acknowledgement.
    # An unreferenced block was staged before the interruption as well.
    orphan_bytes = b"interrupted transfer"
    orphan = block.parent / hashlib.sha256(orphan_bytes).hexdigest()
    orphan.write_bytes(orphan_bytes)
    with closing(sqlite3.connect(binary.parent / "data/state/drive.sqlite3")) as c, c:
        run, = c.execute("SELECT run FROM remote_points ORDER BY rowid DESC LIMIT 1").fetchone()
        c.execute("UPDATE remote_plans SET status='running',run=?", (run,))
        c.execute("UPDATE remote_points SET published=0 WHERE run=?", (run,))
        c.execute("INSERT INTO remote_retired VALUES(?,?)", (job["id"], orphan.name))
    with server(binary) as api:
        api.action("login", **owner)
        wait(api)
        assert not orphan.exists() and set((folder / "points").iterdir()) == set(points)
    return node, block


def recover(binary, root, owner, content, password, node, block):
    with server(binary) as api:
        api.action("setup", name="fresh", password=secrets.token_hex(16), quota=8_000_000)
        store = api.action("remoteStore", name="取回", kind="local", root=str(root), readOnly=True)
        source = dict(store=store["id"], rev=1, path="副本")
        api.action("remotePlan", name="只读", kind="site", trigger="manual", mode="on",
                   store=store["id"], path="test", expected=409)
        points = api.request("/api/remote", dict(source, op="points"))["points"]
        assert len(points) == 2 and points[0]["bytes"] > len(content)
        block.write_bytes(b"?" * len(content))
        api.action("remoteFetch", **source, point=points[0]["name"])
        wait(api, fetch=True, expected="failed")
        backups = binary.parent / "data" / "backups"
        assert not list(backups.glob("*.zip"))
        block.write_bytes(content)
        for _ in range(2):
            api.action("remoteFetch", **source, point=points[0]["name"])
            wait(api, fetch=True)
        archive, = backups.glob("*.zip")
        with zipfile.ZipFile(archive) as z:
            assert password.encode() not in z.read("state/drive.sqlite3")
        assert api.action("opsRehearse", name=archive.name)["after"]["accounts"] == 2
    subprocess.run([binary, "--restore", archive.name], cwd=binary.parent, check=True, timeout=30)
    with server(binary) as api:
        api.action("login", **owner)
        assert api.node(node)["size"] == len(content)
        assert any(u["name"] == "待保存.txt" for u in api.state()["uploads"])
        state = api.request("/api/remote")
        assert len(state["stores"]) == 3 and not state["history"]
        assert all(not s["authorized"] and not s["hasPassword"] for s in state["stores"])
        plan, = state["plans"]
        assert plan["mode"] == "off"
        api.action("remoteControl", id=plan["id"], rev=plan["rev"], op="resume", expected=409)


def restart(binary, base, credentials):
    # Simulate an installation that slept through several intervals. The
    # replacement mount must not receive the data even if the path exists.
    root = base / "mount"
    original = base / "unmounted"
    root.mkdir()
    db = binary.parent / "data/state/drive.sqlite3"
    with server(binary) as api:
        api.action("setup", quota=8_000_000, **credentials)
        storage = api.action("remoteStore", name="共享", kind="local", root=str(root))
        node = api.action("saveUpload", **api.upload("自动.txt"))["node"]
        task = api.action("remotePlan", name="计划备份", store=storage["id"], kind="push",
                          node=node, policy="replace", conflict="stop", path="自动.txt",
                          trigger="interval", minutes=1, retries=0, mode="on")
    root.rename(original)
    root.mkdir()
    with closing(sqlite3.connect(db)) as c, c:
        c.execute("UPDATE remote_plans SET next=1")
    with server(binary) as api:
        api.action("login", **credentials)
        blocked = wait(api, expected="blocked")
        assert "挂载" in blocked["message"] and not list(root.iterdir())
        api.action("remoteControl", id=task["id"], rev=1, op="pause")
        api.action("remoteControl", id=task["id"], rev=1, op="run", expected=412)
    root.rmdir()
    original.rename(root)
    with server(binary) as api:
        api.action("login", **credentials)
        assert wait(api, expected="paused")["mode"] == "paused"
        api.action("remoteControl", id=task["id"], rev=2, op="resume")
        wait(api)
        assert (root / "自动.txt").is_file()
    # A lost response on an interrupted run reuses the registered copy.
    with closing(sqlite3.connect(db)) as c, c:
        c.execute("UPDATE remote_plans SET status='running',run=?", (secrets.token_hex(32),))
    with server(binary) as api:
        deadline = time.monotonic() + 12
        while True:
            with closing(sqlite3.connect(db)) as c:
                state, due = c.execute("SELECT status,next FROM remote_plans").fetchone()
            if state == "done":
                break
            assert time.monotonic() < deadline, state
            time.sleep(.1)
        assert due > time.time() and len(list(root.iterdir())) == 1
        api.action("login", **credentials)
        api.action("remoteControl", id=task["id"], rev=3, op="off")
        assert wait(api, expected="stopped")["mode"] == "off"
    print("通过挂载点替换保护、跨重启暂停、停机补跑、无人登录接续与旧指令拦截。")


if __name__ == "__main__":
    credentials = dict(name="owner", password=secrets.token_hex(16))
    secret = secrets.token_hex(24)
    payload = secrets.token_bytes(300_000)
    with tempfile.TemporaryDirectory(dir=SCRATCH, prefix="replica-") as external:
        with instance("restart") as worker:
            restart(worker, Path(external), credentials)
        with instance("source") as source:
            args = create(source, Path(external), credentials, payload, secret)
        with instance("recovery") as recovery:
            recover(recovery, Path(external), credentials, payload, secret, *args)
    print("整站外部备份通过，含复用、轮换、损坏拦截、空机取回、演练与离线恢复。")
