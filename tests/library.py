"""Account-scoped file organization, receipts, quota, policies and backup."""
import hashlib
import secrets
import subprocess
import time

from support import Client, CONTENT, SIZE, instance, server


def check_directory_rename(api):
    paths = ["top", "top/parent", "top/parent/child", "top/parent/child/leaf",
             "top/parent/retired", "top/sibling"]
    folders = api.action("ensurePaths", parent=0, paths=paths)["folders"]
    top, parent, child, leaf, retired, sibling = (folders[path] for path in paths)
    api.edit("trash", retired)
    before = {n["id"]: n for n in api.state()["nodes"]}
    items = [dict(id=i, rev=before[i]["rev"], name=name)
             for i, name in [(parent, "P"), (child, "C"), (sibling, "sibling")]]
    result = api.action("batchRename", items=items)
    assert result["count"] == 2
    after = {n["id"]: n for n in api.state()["nodes"]}
    assert after[parent]["name"] == "P" and after[child]["name"] == "C"
    for i in (top, parent, child, leaf):
        assert after[i]["rev"] == before[i]["rev"] + 1
    for i in (retired, sibling):
        assert after[i] == before[i]
    api.action("trash", id=child, rev=before[child]["rev"], expected=409)
    api.action("trash", id=leaf, rev=before[leaf]["rev"], expected=409)
    api.action("batchRename", items=result["items"])
    assert api.node(parent)["name"] == "parent" and api.node(child)["name"] == "child"
    api.action("trash", id=leaf, rev=after[leaf]["rev"], expected=409)


def check(binary):
    credentials = dict(name="owner", password=secrets.token_hex(12))
    with server(binary) as api:
        api.action("setup", **credentials)
        a = api.action("saveUpload", **api.upload("a.bin"))["node"]
        b = api.action("saveUpload", **api.upload("b.bin"))["node"]
        other = Client(api.port)
        fields = dict(name="member",password=secrets.token_hex(12))
        api.action("addUser", quota=SIZE*3, **fields)
        other.action("login", **fields)
        assert not other.state()["nodes"]
        assert not other.state()["trend"]
        assert api.state()["user"]["used"] == 2*SIZE
        assert api.state()["admin"]["objects"] == SIZE
        assert api.node(a)["hash"] == api.node(b)["hash"] == hashlib.sha256(CONTENT).hexdigest()
        assert api.state()["trend"][0]["used"] == 2*SIZE
        swap = dict(items=[dict(item,name=name) for item,name in zip(api.selection(a,b),["b.bin","a.bin"])])
        other.action("batchRename", expected=409, **swap)
        key = secrets.token_hex(16)
        result = api.action("batchRename", key=key, **swap)
        assert api.action("batchRename",key=key,**swap) == result
        assert api.node(a)["name"] == "b.bin"
        assert api.node(b)["name"] == "a.bin"
        api.action("batchRename",expected=409, **swap)
        assert api.state()["failures"][0]["action"] == "batchRename"
        api.action("batchRename",items=result["items"])
        assert api.node(a)["name"] == "a.bin"
        api.action("mkdir", parent=0,name="taken")
        items = [dict(item,name=name) for item,name in zip(api.selection(a,b),["free","taken"])]
        api.action("batchRename",items=items,expected=409)
        assert api.node(a)["name"]=="a.bin" and api.node(b)["name"]=="b.bin"
        paths = dict(paths=["year/01","year/02","year/01"],parent=0)
        first = api.action("ensurePaths", **paths)
        assert first == api.action("ensurePaths", **paths)
        api.action("ensurePaths",paths=["new","a.bin/test"],parent=0,expected=409)
        assert not any(n["name"]=="new" for n in api.state()["nodes"])
        for entry in ("ensurePaths", "mkdirTree"):
            for invalid in ("a/../b", "x/" * 128 + "y", "/leading", "double//separator"):
                api.action(entry, name="new", paths=["valid", invalid], parent=0, expected=409)
            api.action(entry, name="new", paths=["valid"], parent=None, expected=409)
        assert not any(n["name"] in {"new", "valid"} for n in api.state()["nodes"])
        check_directory_rename(api)
        print("通过：同内容双份配额、批量互换、幂等重放、撤销、冲突回滚、目录复用和账号隔离")
        api.edit("trash", a)
        rule = dict(enabled=True,days=1,rev=0,space="files")
        api.action("recycleRule", expected=409, **rule)
        api.action("recycleRule",expected=409,confirm=True,include=True,items=[],**rule)
        api.action("recycleRule",confirm=True,include=False,**rule)
        api.edit("trash",b)
        assert api.state()["rule"]["items"]==[b]
        api.edit("restore",b,parent=0,name="b.bin")
        assert not api.state()["rule"]["items"]
        api.action("prefs", prefs={"trackUsage":False}, expected=409)
        api.action("prefs", previous=api.state()["user"]["prefs"], prefs={"trackUsage":False})
        api.action("clearTrend")
        api.edit("trash",b)
        assert api.state()["trend"]==[]
        api.action("localAccess",address="0.0.0.0:8100",confirm=True,expected=409)
        api.action("localAccess", address=None, expected=409)
        api.action("lanShare", id=0, value=None, expected=409)
        assert api.state()["lan"]==""
        api.action("clearRecords")
        assert not api.state()["failures"]
        # Disable physical deduplication, index both copies, pause searching,
        # then consolidate. The retained object keeps a ready index.
        def settings(**patch):
            current=api.state()["admin"]
            api.action("adminSettings", settingsRev=current["settingsRev"], **{**current["settings"], **patch})
        settings(dedup=False)
        for i in [1,2,3]:
            if i==3:
                api.action("indexPause",category="documents",paused=True)
            task=api.action("createUpload",name=f"text{i}.txt",parent=0,size=SIZE)
            api.request(f"/api/part?id={task['id']}&offset=0",b"t"*SIZE)
            ready=api.action("finishUpload",id=task["id"])
            node=api.action("saveUpload",id=task["id"],rev=ready["rev"])["node"]
            if i!=3:
                api.wait_index(node)
        deadline=time.monotonic()+10
        while not api.state()["background"]["personal"].get("documents"):
            assert time.monotonic()<deadline
            time.sleep(.1)
        assert api.state()["admin"]["indexed"]==2
        settings(documents=False)
        api.action("consolidate")
        assert not api.state()["background"]["personal"].get("documents")
        assert api.state()["admin"]["indexed"]==1
        assert api.state()["admin"]["objects"]==2*SIZE
        assert api.node(node)["index"]=="off"
        name=api.action("backup")["name"]
    subprocess.run([binary,"--restore",name],cwd=binary.parent,check=True)
    with server(binary) as api:
        api.action("login",**credentials)
        assert not api.state()["rule"]["enabled"]
        assert api.state()["user"]["used"]==SIZE*5
        assert api.state()["admin"]["indexed"]==1
        settings(documents=True)
        assert api.node(node)["index"]=="ready"
        print("通过：关闭搜索后合并重复对象，恢复备份并重新开启可直接复用原索引")
        assert not api.state()["lan"]
        print("通过：清理范围确认、移出计划、关闭趋势、清除记录及恢复后暂停清理")


if __name__ == "__main__":
    with instance("library") as binary:
        check(binary)
