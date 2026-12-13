"""Run ./dev python3 -B tests/ops.py against a newly built, isolated instance."""
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import tempfile

from smoke import Client, CONTENT, WORK, server


def check_access_schema():
    """Exercise scope lifecycle constraints without opening a network socket."""
    db = sqlite3.connect(":memory:")
    try:
        db.executescript((WORK.parent / "src/schema.sql").read_text(encoding="utf-8"))
        db.executescript("""
            INSERT INTO users(name,password,admin,quota) VALUES('owner','unused',1,1000);
            INSERT INTO sessions VALUES('local',1,123),('remote',1,123);
            INSERT INTO objects VALUES('one','unused',10);
            INSERT INTO nodes(uid,parent,name,current,modified) VALUES(1,0,'a.txt',1,1);
            INSERT INTO versions(node,object,size,created) VALUES(1,'one',10,1);
            INSERT INTO shares(uid,version,token,name,expires) VALUES(1,1,'share','a.txt',123);
            INSERT INTO local_access VALUES('private-address','first');
            INSERT INTO lan_sessions VALUES('remote','first');
            INSERT INTO lan_shares VALUES(1,'first');
        """)
        assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
        # A failed scope change must leave both sessions and grants intact.
        db.execute("BEGIN")
        db.execute("DELETE FROM sessions WHERE token IN (SELECT token FROM lan_sessions)")
        db.execute("DELETE FROM local_access")
        db.rollback()
        assert db.execute("SELECT token FROM lan_sessions").fetchall() == [("remote",)]
        assert db.execute("SELECT share FROM lan_shares").fetchall() == [(1,)]
        # Closing and reusing the same address must not resurrect the old scope.
        with db:
            db.execute("DELETE FROM sessions WHERE token IN (SELECT token FROM lan_sessions)")
            db.execute("DELETE FROM local_access")
            db.execute("INSERT INTO local_access VALUES('private-address','second')")
        assert db.execute("SELECT token FROM sessions").fetchall() == [("local",)]
        assert db.execute("SELECT token FROM shares").fetchall() == [("share",)]
        assert not db.execute("SELECT * FROM lan_sessions").fetchall()
        assert not db.execute("SELECT * FROM lan_shares").fetchall()
        try:
            with db:
                db.execute("INSERT INTO lan_shares VALUES(1,'first')")
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("已关闭的访问范围接受了旧授权")
        db.execute("INSERT INTO lan_shares VALUES(1,'second')")
        db.execute("DELETE FROM shares")
        assert not db.execute("SELECT * FROM lan_shares").fetchall()
        print("通过：内存数据库访问范围回滚、会话隔离、同址重开、旧授权拒绝和撤销级联")
    finally:
        db.close()


def exercise(binary):
    owner = dict(name="maintenance-owner", password=secrets.token_hex(16))
    member = dict(name="maintenance-guest", password=secrets.token_hex(16))
    data = binary.parent / "data"
    archives = data / "backups"
    work = data / "maintenance/inspecting-backup"
    with server(binary) as api:
        api.action("setup", quota=1000000, **owner)
        api.action("addUser", quota=100000, **member)
        other = Client(api.port)
        other.action("login", **member)
        other.action("opsHealth", expected=409)
        other.action("opsRunBackup", expected=409, rev=1)
        assert not list(archives.glob("*.zip"))

        def settings(kind):
            return api.state()["admin"]["ops"][kind]

        def configure(kind, mode, hours=3, keep=1):
            args = dict(kind=kind, mode=mode, hours=hours, keep=keep, rev=settings(kind)["rev"])
            api.action("opsSchedule", **args)
            api.action("opsSchedule", expected=409, **args)
            job = settings(kind)
            assert job["mode"] == mode and job["hours"] == hours
            assert bool(job["next"]) == (mode == "on")
            return job["rev"]

        assert settings("scan")["mode"] == settings("backup")["mode"] == "off"
        configure("scan", "on")
        node = api.action("saveUpload", **api.upload("private-name.bin"))["node"]
        version = api.node(node)["current"]
        api.edit("share", node, days=3)
        assert api.action("opsRunScan")["hashed"] == 1
        assert api.action("opsRunScan")["hashed"] == 0
        configure("scan", "paused")
        assert api.state()["admin"]["ops"]["verified"] == 1
        configure("scan", "off")
        assert api.state()["admin"]["ops"]["verified"] == 0
        configure("scan", "on")
        revision = configure("backup", "on")
        api.action("opsRunBackup", rev=revision - 1, expected=409)
        assert not list(archives.glob("*.zip"))
        manual = api.action("backup")["name"]
        key = secrets.token_hex(16)
        one = api.action("opsRunBackup", rev=revision, key=key)
        assert api.action("opsRunBackup", rev=revision, key=key) == one
        assert len(list(archives.glob("*.zip"))) == 2
        two = api.action("opsRunBackup", rev=revision)
        assert not (archives / one["name"]).exists()
        assert (archives / manual).is_file() and (archives / two["name"]).is_file()
        assert settings("backup")["last"] > 0
        print("通过：维护权限、计划修订、巡检记录、计划备份幂等与手动备份保护")

        api.edit("rename", node, name="renamed.bin")
        now = api.node(node)
        original = api.action("opsCompare", name=manual, other=two["name"])
        assert original["changed"] == 0 and original["same"] == 1
        changed = api.action("opsCompare", name=manual)
        assert changed["changed"] == 1 and changed["same"] == 0
        assert not work.exists()
        rehearsal = api.action("opsRehearse", name=manual)
        assert rehearsal["after"]["accounts"] == 2 and not work.exists()
        upgrade = api.action("opsUpgradeCheck", name=manual)
        assert upgrade["changed"] == 1 and not work.exists()
        api.action("opsRehearse", name="../manual.zip", expected=409)
        (archives / "broken.zip").write_bytes(b"broken")
        api.action("opsRehearse", name="broken.zip", expected=409)
        assert not work.exists()
        assert api.node(node) == now
        assert api.request(f"/api/download?version={version}") == CONTENT
        assert api.state()["shares"]
        report = api.action("opsHealth")["report"]
        assert report["databaseOk"] and report["referencesOk"]
        assert report["currentFiles"] == 1
        text = json.dumps(report)
        for secret in [owner["name"], member["name"], owner["password"], "renamed.bin",
                       api.state()["shares"][0]["token"], str(data)]:
            assert secret not in text
        print("通过：两份备份互比、在线差异检查、恢复演练、损坏包隔离、升级检查、健康报告脱敏")

    subprocess.run([binary, "--restore", manual], cwd=binary.parent, check=True, timeout=30)
    with server(binary) as api:
        api.action("login", **owner)
        after = api.state()
        ops = after["admin"]["ops"]
        assert not ops["reports"] and not ops["archives"] and ops["verified"] == 0
        assert not after["shares"]
        assert ops["backup"]["mode"] == ops["scan"]["mode"] == "paused"
        assert ops["backup"]["keep"] == 1 and ops["scan"]["hours"] == 3
        assert ops["backup"]["next"] == ops["scan"]["next"] == 0
        assert api.node(node)["name"] == "private-name.bin"
        assert api.request(f"/api/download?version={version}") == CONTENT
        assert (archives / manual).is_file() and (archives / two["name"]).is_file()
        print("通过：恢复后计划配置保留且暂停，清除派生记录，原备份保留")


if __name__ == "__main__":
    check_access_schema()
    with tempfile.TemporaryDirectory(prefix="ops-", dir=WORK) as isolated:
        binary = Path(isolated) / ("cloud-drive.exe" if os.name == "nt" else "cloud-drive")
        shutil.copy(WORK / "target" / os.environ.get("PROFILE", "debug") / binary.name, binary)
        exercise(binary)
