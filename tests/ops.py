"""Run ./dev python3 -B tests/ops.py against a newly built, isolated instance."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
import subprocess
import tempfile
import zipfile

from scenarios import run_scenarios
from support import Client, CONTENT, SCRATCH, instance, server


def reject(binary, *args):
    result = subprocess.run([binary, *args], cwd=binary.parent, input=b"RESET\n",
                            capture_output=True, timeout=10)
    assert result.returncode != 0 and "数据库" in result.stderr.decode(), result


def check_incompatible_database(binary):
    """Neither startup nor offline admin commands may modify a foreign database."""
    root = binary.parent / "data"
    path = root / "state/drive.sqlite3"
    path.parent.mkdir(parents=True)
    unknown = root / "objects/unregistered"
    unknown.parent.mkdir()
    unknown.write_bytes(CONTENT)
    reject(binary, "--port", "0")
    assert not path.exists() and unknown.read_bytes() == CONTENT

    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE users(id INTEGER, name TEXT, admin INTEGER, password TEXT);
            CREATE TABLE sessions(uid INTEGER);
            CREATE TABLE recycle_rules(uid INTEGER);
            INSERT INTO recycle_rules VALUES(22);
        """)
        before = path.read_bytes()
        reject(binary, "--port", "0")
        assert path.read_bytes() == before
        db.executescript("INSERT INTO users VALUES(1,'owner',1,'original');")
    before = path.read_bytes()
    reject(binary, "--reset-owner")
    reject(binary, "--reset-settings")
    assert path.read_bytes() == before and unknown.read_bytes() == CONTENT
    # Only the exact previous schema may acquire the upload intent table.
    with instance("album-upgrade") as exe:
        dbfile = exe.parent / "data/state/drive.sqlite3"
        owner = dict(name="original", password=secrets.token_hex(16))
        with server(exe) as api:
            api.action("setup", **owner)
            album = api.action("photoAlbum", name="原有相册")["id"]
        with closing(sqlite3.connect(dbfile)) as db:
            db.executescript("DROP TABLE upload_albums; CREATE TABLE unexpected(id);")
        reject(exe, "--port", "0")
        with closing(sqlite3.connect(dbfile)) as db:
            assert not db.execute("SELECT 1 FROM sqlite_schema WHERE name='upload_albums'").fetchall()
            db.execute("DROP TABLE unexpected")
        with server(exe) as api:
            api.action("login", **owner)
            assert api.state()["albums"][0]["id"] == album
            api.action("createUpload", name="test.png", size=10, parent=-1, album=album)
            assert api.state()["uploads"][0]["album"] == album
    print("通过：缺失数据库时保留已有对象，拒绝重置未知数据库的密码及配置")


def check_reset_settings(binary):
    root = binary.parent / "data"
    database = root / "state/drive.sqlite3"
    owner = dict(name="owner", password=secrets.token_hex(16))

    def reset(confirm=b"RESET SETTINGS\n"):
        return subprocess.run([binary, "--reset-settings"], cwd=binary.parent,
                              input=confirm, capture_output=True, timeout=10)

    def snapshot():
        with closing(sqlite3.connect(database)) as db:
            return list(db.iterdump())

    reject(binary, "--reset-settings")
    assert not root.exists()
    with server(binary) as api:
        api.action("setup", **owner)
        defaults = api.state()
        content = b"retain this text"
        task = api.action("createUpload", name="note.txt", parent=0, size=len(content))
        api.request(f"/api/part?id={task['id']}&offset=0", content)
        completed = api.action("finishUpload", id=task["id"])
        node = api.action("saveUpload", id=task["id"], rev=completed["rev"])["node"]
        version = api.wait_index(node)["current"]
        api.action("prefs", previous={}, prefs={"recents": True})
        api.action("profileData", field="recent", value=[node], previous={"recents": True})
        api.action("indexPause", category="ocr", paused=True)
        api.action("indexPause", category="geo", paused=True, **{"global": True})
        api.action("adminSettings", settingsRev=defaults["admin"]["settingsRev"],
                   **{**defaults["settings"], "history": False, "documents": False})
        api.action("photoSettings", epoch=defaults["photoSettings"]["epoch"], geo=False, faces=True, visual=False, visualStep=5)
        limits = defaults["background"]["defaults"]
        api.action("indexLimits", previous=limits, limits={**limits, "memory": 512})
        api.action("recycleRule", enabled=True, days=7, rev=0, space="files", confirm=True, include=False)
        api.action("opsSchedule", kind="backup", mode="on", hours=10, keep=2,
                   rev=defaults["admin"]["ops"]["backup"]["rev"])
        archive = root / "backups" / api.action("backup")["name"]
        before = api.state()
        locked = reset()
        assert locked.returncode != 0 and "已运行" in locked.stderr.decode()
        assert api.state()["settings"] == before["settings"]

    # Invalid values make the regular settings page unreachable. Recovery
    # must not require parsing them first, nor use a normal server startup.
    with closing(sqlite3.connect(database)) as db:
        db.executescript("""
            UPDATE settings SET value='broken' WHERE key IN ('rev','ocr','indexLimits');
            UPDATE photo_settings SET thumbs='broken';
        """)
    broken = snapshot()
    cancelled = reset(b"RESET\n")
    assert cancelled.returncode == 0 and "取消" in cancelled.stdout.decode() and snapshot() == broken
    journal = root / "maintenance/restoring"
    journal.mkdir()
    assert reset().returncode != 0 and journal.exists() and snapshot() == broken
    journal.rmdir()
    restored = reset()
    assert restored.returncode == 0 and "暂停" in restored.stdout.decode(), restored
    intact = snapshot()
    assert reset().returncode == 0 and snapshot() == intact
    with server(binary) as api:
        api.action("login", **owner)
        after = api.state()
        assert after["settings"] == defaults["settings"]
        assert after["admin"]["settingsRev"] != before["admin"]["settingsRev"]
        photos = after["photoSettings"]
        assert photos["epoch"] > before["photoSettings"]["epoch"]
        assert photos == {**defaults["photoSettings"], "epoch": photos["epoch"]}
        assert after["background"]["limits"] == limits
        assert after["background"]["mine"] == {"ocr": True}
        assert after["background"]["site"] == {"geo": True, "all": True}
        assert after["user"] == before["user"] and archive.is_file()
        assert after["rule"] == before["rule"]
        assert after["admin"]["ops"]["backup"] == before["admin"]["ops"]["backup"]
        assert api.node(node)["index"] == "ready"
        assert api.request(f"/api/download?version={version}") == content
        api.action("indexPause", category="all", paused=False, **{"global": True})
        assert api.state()["background"]["site"] == {"geo": True}
    print("通过：离线设置重置拒绝运行中、空目录与恢复中实例，支持取消、损坏配置恢复和幂等重试，保留个人资料与索引")


def foreign_backup(source):
    # Recompute the digest so the test reaches the schema check. The underscore
    # in SQLite's reserved sqlite_ prefix must match a literal underscore.
    with zipfile.ZipFile(source) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    key = "state/drive.sqlite3"
    with tempfile.TemporaryDirectory(dir=SCRATCH) as isolated:
        path = Path(isolated) / "copy.sqlite3"
        path.write_bytes(entries[key])
        with closing(sqlite3.connect(path)) as db:
            db.executescript("CREATE TRIGGER sqliteX AFTER DELETE ON sessions BEGIN SELECT 1; END;")
        entries[key] = path.read_bytes()
    manifest = json.loads(entries["manifest.json"])
    manifest["database"] = hashlib.sha256(entries[key]).hexdigest()
    entries["manifest.json"] = json.dumps(manifest).encode()
    target = source.with_name("foreign.zip")
    with zipfile.ZipFile(target, "x") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return target.name


def exercise(binary):
    owner = dict(name="maintenance-owner", password=secrets.token_hex(16))
    member = dict(name="maintenance-guest", password=secrets.token_hex(16))
    data = binary.parent / "data"
    archives = data / "backups"
    work = data / "maintenance/inspecting-backup"
    # A process stopped halfway through writing a fresh database. Another
    # unknown file must still block initialization, preserving all evidence.
    state = data / "state"
    state.mkdir(parents=True)
    scratch = [state / f"drive.sqlite3.initializing{suffix}" for suffix in ("", "-journal")]
    unknown = state / "drive.sqlite3-wal"
    for item in [*scratch, unknown]:
        item.write_bytes(CONTENT)
    reject(binary, "--port", "0")
    assert all(item.read_bytes() == CONTENT for item in [*scratch, unknown])
    unknown.unlink()
    with server(binary) as api:
        assert not any(item.exists() for item in scratch)
        api.action("setup", quota=1000000, **owner)
        print("通过：首次建库中断后可重试，发现其他实例文件则保留现场")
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
        foreign = foreign_backup(archives / manual)
        for action in ("opsCompare", "opsRehearse", "opsUpgradeCheck"):
            error = api.action(action, name=foreign, expected=409)
            assert "数据库结构" in error["error"]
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

    database = data / "state/drive.sqlite3"
    before = database.read_bytes()
    reject(binary, "--restore", foreign)
    assert database.read_bytes() == before and not (data / "maintenance/restoring").exists()
    assert not list((data / "maintenance").glob("previous-*"))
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
    run_scenarios(database=check_incompatible_database, settings=check_reset_settings,
                  maintenance=exercise)
