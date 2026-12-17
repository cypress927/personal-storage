"""A disposable service with no browser or client-side scheduler."""
import secrets
import sqlite3
import subprocess
import time

from photo_fixtures import IMAGE
from support import Client, instance, server


def wait_for(read, ready):
    end = time.monotonic() + 15
    while time.monotonic() < end:
        value = read()
        if ready(value):
            return value
        time.sleep(.07)
    raise AssertionError(str(value)[:600])


def status(api, task, expected):
    return wait_for(lambda: next(j for j in api.request("/api/jobs")["jobs"] if j["id"] == task),
                    lambda j: j["state"] == expected)


def upload(api, name, payload, auto=True, parent=0):
    task = api.action("createUpload", name=name, size=len(payload), parent=parent, autoSave=auto)
    if payload:
        api.request("/api/part?id=%d&offset=0" % task["id"], payload)
    # No finishUpload / saveUpload call.
    return task["id"]


def received(api, task, expected):
    return wait_for(lambda: next(t for t in api.state()["uploads"] if t["id"] == task),
                    lambda t: t["status"] == expected and
                    (expected != 'ready' or not t['autoSave'] or t['error']))


def check(binary):
    credentials = dict(name="owner", password=secrets.token_hex(16))
    guest = dict(name="guest", password=secrets.token_hex(16))
    with server(binary) as api:
        api.action("setup", **credentials)
        api.action("addUser", **guest, quota=50000)
        other = Client(api.port)
        other.action("login", **guest)
        first = upload(api, "one.png", IMAGE)
        second = upload(api, "two.png", IMAGE)
        empty = upload(api, "empty.bin", b"")
        deferred = upload(api, "manual.bin", b"wait", False)
        api.action("logout")
        time.sleep(.3)
        api.action("login", **credentials)
        a = received(api, first, "saved")["node"]
        b = received(api, second, "saved")["node"]
        received(api, empty, "saved")
        manual = received(api, deferred, "ready")
        assert not manual["node"] and not manual["error"]
        assert api.action("finishUpload", id=first)["node"] == a
        assert len(api.state()["nodes"]) == 3
        # Omitting the policy keeps both steps under client control, even with
        # site-wide auto-save enabled. Explicit hand-off checks the policy.
        staged = api.action("createUpload", name="staged.bin", size=0)
        assert not received(api, staged["id"], "uploading")["delegated"]
        assert api.action("finishUpload", id=staged["id"])["status"] == "ready"
        resumed = api.action("createUpload", name="resumed.bin", size=4, parent=0)
        api.request(f"/api/part?id={resumed['id']}&offset=0", b"da")
        assert not received(api, resumed["id"], "uploading")["delegated"]
        request = dict(id=resumed["id"], rev=resumed["rev"], autoSave=True)
        other.action("jobResumeUpload", **request, expected=409)
        api.action("jobResumeUpload", **dict(request, autoSave=False), expected=409)
        api.action("jobResumeUpload", **request)
        api.request(f"/api/part?id={resumed['id']}&offset=2", b"ta")
        assert received(api, resumed["id"], "saved")["node"]
        api.action("jobResumeUpload", **request, expected=409)
        conflict = received(api, upload(api, "one.png", IMAGE), "ready")
        assert "同名" in conflict["error"] and not conflict["delegated"]
        api.action("jobResumeUpload", id=conflict["id"], rev=conflict["rev"], autoSave=True, expected=409)
        assert "同名" in api.action("finishUpload", id=conflict["id"])["error"]
        api.action("saveUpload", id=conflict["id"], rev=conflict["rev"], name="three.png", confirm=True)
        print("通过：无页面自动校验及保存、空文件、待保存任务、同名冲突和幂等收尾")
        parent = api.action("mkdir", name="在哪", parent=0)["id"]
        api.edit("copy", b, name="two.png", parent=parent)
        payload = [dict(i, parent=parent, parentRev=api.node(parent)["rev"]) for i in api.selection(a,b)]
        api.action("jobBatch", kind="purge", items=payload, confirm=True, expected=409)
        api.action("jobBatch", kind="copy", items=[payload[0]] * 2, confirm=True, expected=409)
        assert not api.request("/api/jobs")["jobs"]
        request = dict(kind="copy", items=payload, key=secrets.token_hex(16), confirm=True)
        job = api.action("jobBatch", **request)["id"]
        assert api.action("jobBatch", **request)["id"] == job
        blocked = status(api, job, "blocked")
        assert blocked["done"] == 1 and blocked["node"] == b and "同名" in blocked["error"]
        assert not other.request("/api/jobs")["jobs"]
        other.action("jobStop", id=job, rev=blocked["rev"], expected=409)
        other.action("jobBatch", **request, expected=409)
    with server(binary) as api:
        api.action("login", **credentials)
        assert status(api, job, "blocked")["rev"] == blocked["rev"]
        retry = dict(id=job, rev=blocked["rev"], node=b, nodeRev=api.node(b)["rev"], confirm=True,
                     parent=parent, parentRev=api.node(parent)["rev"], name="other.png",
                     key=secrets.token_hex(16))
        api.action("jobRetry", **dict(retry, confirm=False), expected=409)
        # A missing destination must not silently turn a retry into a copy to root.
        api.action("jobRetry", **{k: v for k, v in retry.items() if k != "parent"}, expected=409)
        api.action("jobRetry", **dict(retry, parentRev=0), expected=409)
        assert status(api, job, "blocked")["rev"] == blocked["rev"]
        api.action("jobRetry", **retry)
        api.action("jobRetry", **retry)
        done = status(api, job, "done")
        assert done["done"] == 2 and not done["skipped"]
        children = [n for n in api.state()["nodes"] if n["parent"] == parent]
        assert sorted(n["name"] for n in children) == ["one.png", "other.png", "two.png"]
        assert api.action("jobBatch", **request)["id"] == job
        # A replayed skip must never advance past a second, distinct conflict.
        duplicates = [dict(i, parent=parent, parentRev=api.node(parent)["rev"])
                      for i in api.selection(a, b)]
        again = api.action("jobBatch", kind="copy", items=duplicates, confirm=True)["id"]
        first_issue = status(api, again, "blocked")
        assert first_issue["node"] == a
        skip = dict(id=again, rev=first_issue["rev"], node=a, key=secrets.token_hex(16))
        api.action("jobSkip", **skip)
        api.action("jobSkip", **skip)
        last_issue = status(api, again, "blocked")
        assert last_issue["node"] == b and last_issue["skipped"] == 1
        api.action("jobStop", id=again, rev=first_issue["rev"], expected=409)
        api.action("jobStop", id=again, rev=last_issue["rev"])
        assert status(api, again, "stopped")["done"] == 0
        assert {n["id"] for n in api.state()["nodes"] if n["parent"] == parent} == {n["id"] for n in children}
        fresh = api.action("mkdir", name="to", parent=0)["id"]
        destinations = [dict(i,parent=fresh,parentRev=api.node(fresh)["rev"]) for i in api.selection(a,b)]
        moving = api.action("jobBatch", kind="move", items=destinations, confirm=True)["id"]
        assert status(api, moving, "done")["done"] == 2
        assert api.node(a)["parent"] == api.node(b)["parent"] == fresh
        # Revocation by the first trash must not invalidate the next item of
        # the same batch. An unrelated edit must still block it.
        api.action("collShare", items=[dict(item, version=api.node(item["id"])["current"])
                                       for item in api.selection(a, b)])
        trash = api.action("jobBatch", kind="trash", items=api.selection(a,b), confirm=True)["id"]
        assert status(api, trash, "done")["done"] == 2
        restore = [dict(i, parent=fresh, parentRev=api.node(fresh)["rev"])
                   for i in api.selection(a, b)]
        restoring = api.action("jobBatch", kind="restore", items=restore, confirm=True)["id"]
        assert status(api, restoring, "done")["done"] == 2
        assert all(not api.node(i)["trash"] and api.node(i)["parent"] == fresh for i in (a, b))
        trash = api.action("jobBatch", kind="trash", items=api.selection(a,b), confirm=True)["id"]
        assert status(api, trash, "done")["done"] == 2
        original = api.selection(a,b)
        api.edit("trash", parent)
        purge = api.action("jobBatch", kind="purge", items=original, confirm=True)["id"]
        assert status(api,purge,"done")["done"] == 2
        assert api.node(parent)["trash"] == parent
        assert not any(n["id"] in (a,b) for n in api.state()["nodes"])
        api.edit("restore", parent)
        api.action("clearRecords")
        assert not api.request("/api/jobs")["jobs"]
        print("通过：批量任务跨重启、冲突修正与重放、跳过和停止、账号隔离、连续写入、恢复与清空范围")
        broken = received(api, upload(api, "bad.png", b"broken"), "saved")["node"]
        api.action("indexPause", category="similar", paused=True)
        api.action("jobAnalyze", photos=None, expected=409)
        report = api.action("jobAnalyze", photos=False)["id"]
        held = status(api, report, "running")
        assert held["held"] and held["done"] == 0
        api.action("jobPause", id=report, rev=held["rev"])
    with server(binary) as api:
        api.action("login", **credentials)
        waiting = status(api, report, "paused")
        api.action("indexPause", category="similar", paused=False)
        assert status(api, report, "paused")["done"] == 0
        api.action("jobResume", id=report, rev=waiting["rev"])
        ready = status(api, report, "done")
        assert ready["done"] == 4 and ready["skipped"] == 1, ready
        groups = api.request("/api/jobs?report=all")
        assert len(groups["issues"]) == len(groups["groups"]) == 1
        assert len(groups["groups"][0]) == 4
    with server(binary) as api:
        api.action("login", **credentials)
        assert groups["groups"] == api.request("/api/jobs?report=all")["groups"]
        # Retry must respect the same current-version filter as the report.
        original_name = api.node(broken)["name"]
        api.edit("rename", broken, name="excluded.ocr")
        assert not api.request("/api/jobs?report=all")["issues"]
        api.action("jobRetry", id=report, rev=ready["rev"], expected=409)
        api.edit("rename", broken, name=original_name)
        assert groups["issues"] == api.request("/api/jobs?report=all")["issues"]
        api.edit("trash", broken)
        assert not api.request("/api/jobs?report=all")["issues"]
        api.action("jobRetry", id=report, rev=ready["rev"], expected=409)
        api.edit("restore", broken)
        assert groups["issues"] == api.request("/api/jobs?report=all")["issues"]
        api.action("jobRetry", id=report, rev=ready["rev"])
        ready = status(api,report,"done")
        assert ready["skipped"] == 1
        # A blocked destructive/copy task must never replay from a snapshot.
        item = api.node(children[0]["id"])
        batch = api.action("jobBatch", kind="copy", items=[
            dict(id=item["id"], rev=item["rev"], parent=parent, parentRev=api.node(parent)["rev"])
        ], confirm=True)["id"]
        status(api, batch, "blocked")
        backup = api.action("backup")["name"]
        api.edit("trash", parent)
        assert not api.request("/api/jobs?report=all")["groups"]
        api.action("jobClear", id=report, rev=ready["rev"])
        assert not api.request("/api/jobs?report=all")["issues"]
        api.action("jobAnalyze", id=report, rev=ready["rev"], photos=False, expected=409)
        print("通过：相似图片持久分组、失败重试、过滤失效引用和清除报告")
    subprocess.run([binary, "--restore", backup], cwd=binary.parent, check=True, timeout=30)
    with server(binary) as api:
        api.action("login", **credentials)
        restored = api.request("/api/jobs?report=all")
        assert restored["groups"] == groups["groups"] and restored["issues"] == groups["issues"]
        assert [j["kind"] for j in restored["jobs"]] == ["similar"]
        assert len([n for n in api.state()["nodes"] if n["parent"] == parent]) == 3
        print("通过：还原保留相似图片报告和错误明细，不重放文件批次")
        # Stop after the upload bytes are persisted and reproduce an interruption
        # between starting verification and publishing the verified object.
        task = api.action("createUpload", name="interrupted.bin", size=4, parent=0)["id"]
        api.request(f"/api/part?id={task}&offset=0", b"data")
    db = sqlite3.connect(binary.parent / "data/state/drive.sqlite3")
    try:
        with db:
            db.execute("INSERT INTO upload_finish VALUES(?)", (task,))
            db.execute("UPDATE uploads SET status='importing',auto_save=1 WHERE id=?", (task,))
    finally:
        db.close()
    with server(binary) as api:
        api.action("login", **credentials)
        completed = received(api, task, "saved")
        assert api.node(completed["node"])["size"] == 4
        assert api.action("finishUpload", id=task)["node"] == completed["node"]
        assert len([n for n in api.state()["nodes"] if n["name"] == "interrupted.bin"]) == 1
        print("通过：校验中重启后自动接续并只保存一次")


if __name__ == "__main__":
    with instance("jobs") as binary:
        check(binary)
