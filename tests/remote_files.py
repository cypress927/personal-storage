"""Exercise both directions through the public owner API on isolated local roots."""
import os
from pathlib import Path
import secrets
import tempfile
import time

from support import CONTENT, SIZE, SCRATCH, instance, server


def state(api, plan):
    plans = api.request("/api/remote")["plans"]
    return next(p for p in plans if p["id"] == plan)


def wait(api, plan, expected="done", predicate=lambda: True):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        p = state(api, plan)
        if p["status"] in ("done", "failed", "blocked"):
            assert p["status"] == expected, p
            if predicate():
                return p
        time.sleep(.08)
    raise AssertionError(p)


def control(api, plan, op):
    return api.action("remoteControl", id=plan, rev=state(api, plan)["rev"], op=op)


def run(api, plan, expected="done"):
    control(api, plan, "run")
    return wait(api, plan, expected)


def find(api, name, parent=0):
    node, = [n for n in api.state()["nodes"]
             if n["parent"] == parent and n["name"] == name and not n["trash"]]
    return node


def live_copies(api, prefix):
    return [n for n in api.state()["nodes"] if n["name"].startswith(prefix) and not n["trash"]]


def exercise(api, root):
    api.action("setup", name="owner", password=secrets.token_hex(16), quota=SIZE * 24)
    store = api.action("remoteStore", name="本地磁盘", kind="local", root=str(root), readOnly=False)

    def plan(kind, path, *, node=0, folder=False, copies=False, trigger="manual", conflict="stop"):
        return api.action(
            "remotePlan", name=Path(path).name, store=store["id"], kind=kind, node=node, path=path,
            folder=folder, policy="copies" if copies else "replace", keep=int(copies),
            trigger=trigger, minutes=1, retries=0, mode="on", conflict=conflict,
        )["id"]

    source = root / "来源"
    (source / "子目录" / "空目录").mkdir(parents=True)
    data = source / "子目录" / "一.bin"
    data.write_bytes(CONTENT)
    (source / "二.bin").write_bytes(CONTENT)
    (source / "空文件").touch()
    pull = plan("pull", "来源", folder=True)
    run(api, pull)
    folder = find(api, "来源")["id"]
    sub = find(api, "子目录", folder)["id"]
    first = find(api, data.name, sub)
    assert find(api, "空目录", sub)["folder"] and not find(api, "空文件", folder)["size"]
    assert api.state()["user"]["used"] == 2 * SIZE and api.state()["admin"]["objects"] == SIZE
    run(api, pull)
    assert api.node(first["id"])["current"] == first["current"]
    # Equal size and equal reported mtime do not guarantee identical bytes.
    stamp = data.stat()
    changed = CONTENT[::-1]
    data.write_bytes(changed)
    os.utime(data, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    run(api, pull)
    assert api.node(first["id"])["history"] == SIZE
    assert api.request(f"/api/download?version={first['current']}") == CONTENT
    assert api.request(f"/api/download?version={api.node(first['id'])['current']}") == changed
    (source / "二.bin").unlink()
    run(api, pull)
    assert find(api, "二.bin", folder)["size"] == SIZE

    push = plan("push", "输出/目录", node=folder, folder=True)
    (root / "输出/目录").mkdir(parents=True)
    run(api, push, "blocked")
    assert not list((root / "输出/目录").iterdir())
    (root / "输出/目录").rmdir()
    run(api, push)
    output = root / "输出/目录/子目录"
    assert (output / "空目录").is_dir()
    target = output / data.name
    assert target.read_bytes() == changed
    target.write_bytes(CONTENT)
    run(api, push, "blocked")
    assert target.read_bytes() == CONTENT
    target.unlink()
    run(api, push)
    assert target.read_bytes() == changed
    api.edit("trash", find(api, "二.bin", folder)["id"])
    run(api, push)
    assert (root / "输出/目录/二.bin").read_bytes() == CONTENT
    control(api, push, "delete")
    assert target.read_bytes() == changed
    print("通过：多层目录、可读原件、空目录、去重计量、同时间同长度更新、历史版本、外部冲突和源删除保护")

    # Never silently discard history. Quota failure shouldn't leak a reservation.
    data.write_bytes(CONTENT)
    for enabled in [False, True]:
        s = api.state()
        api.action("adminSettings", settingsRev=s["admin"]["settingsRev"],
                   **{**s["settings"], "history": enabled})
        run(api, pull, "done" if enabled else "blocked")
        assert api.node(first["id"])["history"] == SIZE * (2 if enabled else 1)
    data.write_bytes(CONTENT * 25)
    run(api, pull, "blocked")
    assert api.state()["user"]["reserved"] == 0 and api.node(first["id"])["history"] == 2 * SIZE
    data.write_bytes(changed)
    run(api, pull)
    assert api.node(first["id"])["history"] == 3 * SIZE
    conflict = root / "同名.bin"
    conflict.write_bytes(changed)
    local = api.action("saveUpload", **api.upload(conflict.name))["node"]
    other = plan("pull", conflict.name, conflict="rename")
    run(api, other)
    alias = find(api, "同名 (2).bin")
    run(api, other)
    assert find(api, alias["name"])["id"] == alias["id"]
    assert api.request(f"/api/download?version={api.node(local)['current']}") == CONTENT
    assert not live_copies(api, "同名 (3)")
    existing = api.action("mkdir", name="已有目录", parent=0)["id"]
    (root / "已有目录").mkdir()
    (root / "已有目录/新增项").touch()
    other_dir = plan("pull", "已有目录", folder=True, conflict="rename")
    run(api, other_dir)
    run(api, other_dir)
    assert find(api, "新增项", find(api, "已有目录 (2)")["id"])
    assert not any(n["parent"] == existing for n in api.state()["nodes"])
    print("通过：关闭版本保护、配额失败后重试、同名另存与再次运行")

    # Retention frees only proven publications. A user edit to either side
    # makes the old tree independent, including new files the task never wrote.
    incoming = root / "独立目录"
    incoming.mkdir()
    item = incoming / "来源.bin"
    item.write_bytes(b"first")
    archive = plan("pull", incoming.name, folder=True, copies=True)
    run(api, archive)
    old, = live_copies(api, "独立目录 (")
    run(api, archive)
    assert len(live_copies(api, "独立目录 (")) == 1
    item.unlink()
    run(api, archive, "blocked")
    assert not api.node(old["id"])["trash"] and len(live_copies(api, "独立目录 (")) == 1
    item.write_bytes(b"second")
    run(api, archive)
    assert api.node(old["id"])["trash"] == old["id"]
    second, = live_copies(api, "独立目录 (")
    extra = api.action("mkdir", name="用户目录", parent=second["id"])["id"]
    item.write_bytes(b"third")
    run(api, archive)
    assert not api.node(extra)["trash"] and len(live_copies(api, "独立目录 (")) == 2

    outgoing = plan("push", "外部目录", node=folder, folder=True, copies=True)
    run(api, outgoing)
    older, = root.glob("外部目录 (*)")
    run(api, outgoing)
    assert [*root.glob("外部目录 (*)")] == [older]
    api.action("mkdir", name="新增", parent=folder)
    run(api, outgoing)
    assert not older.exists()
    edited, = root.glob("外部目录 (*)")
    (edited / "他人.txt").write_text("保留", encoding="utf-8")
    api.action("mkdir", name="再增加", parent=folder)
    run(api, outgoing)
    assert (edited / "他人.txt").read_text(encoding="utf-8") == "保留"
    assert len([*root.glob("外部目录 (*)")]) == 2
    print("通过：独立副本去重、按份轮换、回收站、保留用户改动")

    automatic = plan("push", "自动", node=folder, folder=True, trigger="change")
    wait(api, automatic)
    api.action("mkdir", name="等待触发", parent=folder)
    wait(api, automatic, predicate=(root / "自动/等待触发").is_dir)
    assert api.state()["user"]["reserved"] == 0
    print("通过：按变更触发首次备份，后续目录变化自动发布")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=SCRATCH, prefix="external-") as root, instance("file-backups") as binary:
        with server(binary) as api:
            exercise(api, Path(root))
