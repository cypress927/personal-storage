"""The local browser may start exactly one allowlisted repo.py command."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from tools.repository import gui_server


KEY = "a" * 64


class CommandTests(unittest.TestCase):
    def test_browser_maps_to_cli(self):
        for action, values, command in (
            ("build", {}, ["build"]),
            ("debug", {}, ["build", "--debug"]),
            ("prepare", {}, ["env", "prepare"]),
            ("prepare", {"offline": True}, ["env", "prepare", "--offline"]),
            ("full", {}, ["test", "--full"]),
            ("test", {"suite": "rust"}, ["test"]),
            ("test", {"suite": "rust", "filter": "upload::"}, ["test", "--filter", "upload::"]),
            ("test", {"suite": "check"}, ["check"]),
            ("test", {"suite": "ui"}, ["test", "--ui"]),
            ("test", {"suite": "all"}, ["test", "--all"]),
            ("export", {"name": "测试-1.0"}, ["pack", "export", "测试-1.0"]),
            ("import", {"path": '"C:\\my files\\环境.zip"', "sha256": KEY},
             ["pack", "import", "--sha256", KEY, "--", "C:\\my files\\环境.zip"]),
            ("import", {"path": "--help.zip"}, ["pack", "import", "--", "--help.zip"]),
            ("use", {"key": "system"}, ["env", "use", "system"]),
            ("use", {"key": KEY}, ["env", "use", KEY]),
            ("verify", {"key": KEY}, ["pack", "verify", KEY]),
            ("purge", {"key": KEY, "confirmed": True}, ["pack", "purge", KEY, "--yes"]),
            ("remove", {"key": KEY, "confirmed": True}, ["pack", "remove", KEY, "--yes"]),
            ("clean", {"confirmed": True}, ["clean"]),
            ("clean-cache", {"confirmed": True}, ["clean-cache"]),
            ("git-status", {}, ["git", "status"]),
        ):
            with self.subTest(action=action):
                self.assertEqual(gui_server.command(action, values), command)

    def test_reject_unknown_operations_and_unsafe_parameters(self):
        for action, values in (
            ("shell", {}), ("build", {"args": ["--help"]}), ("prepare", {"offline": "true"}),
            ("test", {"suite": "rust", "filter": "--ignored"}), ("test", {"suite": "all", "filter": "abc"}),
            ("test", {"suite": "full"}), ("import", {"path": 42}), ("import", {"path": "x.zip", "sha256": "xx"}),
            ("use", {"key": "-h"}), ("export", {"name": "../name"}), ("export", {"name": "--help"}),
            ("clean", {}), ("clean-cache", {"confirmed": 1}), ("remove", {"key": KEY}), ("purge", {"key": KEY}),
        ):
            with self.subTest(action=action, values=values), self.assertRaises(ValueError):
                gui_server.command(action, values)


class ServerTests(unittest.TestCase):
    def setUp(self):
        work = Path(__file__).resolve().parents[2] / ".work"
        work.mkdir(exist_ok=True)
        sandbox = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        gui = self.root / "tools/repository/gui"
        gui.mkdir(parents=True)
        for name in ("index.html", "app.css", "app.js"):
            (gui / name).write_text(name, encoding="utf-8")
        (self.root / "repo.py").write_text("""
import os, sys, time
from pathlib import Path
assert Path(os.environ["TMPDIR"]) == Path.cwd() / ".work/tmp"
with open("calls", "a") as stream:
    print(*sys.argv[1:], file=stream)
if sys.argv[1] == "build":
    print("已开始")
    for _ in range(500):
        if Path("resume").exists():
            break
        time.sleep(.01)
    print("完成")
else:
    print("x" * 200000)
    print("测试输出", file=sys.stderr)
    sys.exit(3)
""", encoding="utf-8")
        status = patch.object(gui_server, "_status", return_value={"active": KEY})
        self.status = status.start()
        self.addCleanup(status.stop)
        self.server = gui_server.create_server(self.root)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)
        self.addCleanup((self.root / "resume").touch)
        self.origin, token = self.server.url.split("/#")
        self.headers = {"Origin": self.origin, "Authorization": "Bearer " + token, "Content-Type": "application/json"}

    def request(self, url, body=None, expected=200, **headers):
        client = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        try:
            data = None if body is None else json.dumps(body).encode()
            client.request("GET" if body is None else "POST", url, data, {**self.headers, **headers})
            response = client.getresponse()
            content = response.read()
            self.assertEqual(response.status, expected, content[:200])
            if response.getheader("Content-Type").startswith("application/json"):
                value = json.loads(content)
                if expected >= 400:
                    self.assertTrue(value["error"])
                return value
            return content.decode()
        finally:
            client.close()

    def wait_for_job(self, done=True):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = self.request("/api/state")["job"]
            if job["status"] != "running" or (not done and job["log"]):
                return job
            time.sleep(.02)
        self.fail("GUI job timed out")

    def test_only_loopback_and_known_assets(self):
        self.assertTrue(self.origin.startswith("http://127.0.0.1:"))
        self.assertEqual(self.request("/", Authorization=""), "index.html")
        self.assertEqual(self.request("/app.js"), "app.js")
        self.assertEqual(self.request("/app.css"), "app.css")
        self.request("/../repo.py", expected=404)
        self.request("/api/state", expected=403, Host="example.com")
        self.request("/api/state", expected=403, Authorization="")
        self.request("/api/state", expected=403, Origin="https://example.com")
        self.request("/api/run", {}, 403, Origin="")
        self.request("/api/run", {}, 403, Authorization="")
        self.request("/api/run", {}, 400, **{"Content-Type": "text/plain"})
        self.request("/api/run", {"x": "x" * 20000}, 413)
        self.request("/api/run", [], 400)
        self.request("/api/run", {"id": "1", "action": "shell"}, 400)
        self.request("/api/run", {"id": "1", "action": "build", "active": "system"}, 409)
        self.request("/api/run", {"id": "1", "action": "remove", "key": KEY, "confirmed": True}, 409)
        self.assertFalse((self.root / "calls").exists())

    def test_process_start_failure_is_visible_and_retryable(self):
        with patch.object(gui_server.subprocess, "Popen", side_effect=OSError("启动失败")):
            self.request("/api/run", {"id": "one", "action": "build"})
            failed = self.wait_for_job()
        self.assertEqual(failed["status"], "failed")
        self.assertIn("启动失败", failed["log"])
        (self.root / "resume").touch()
        self.status.side_effect = OSError("读取失败")
        self.request("/api/run", {"id": "two", "action": "build"})
        self.assertEqual(self.wait_for_job()["status"], "success")
        stale = self.request("/api/state")["state"]
        self.assertFalse(stale["canExport"])
        self.assertIn("读取失败", stale["warning"])
        self.status.side_effect = None
        self.assertEqual(self.request("/api/refresh", {})["state"], {"active": KEY})

    def test_refresh_and_replay_never_repeat_a_command(self):
        self.assertIsNone(self.request("/api/state")["job"])
        self.request("/api/state")
        self.assertEqual(self.status.call_count, 1)
        self.request("/api/refresh", {})
        self.assertEqual(self.status.call_count, 2)
        start = {"id": "1", "action": "build"}
        self.request("/api/run", start)
        self.assertEqual(self.wait_for_job(False)["status"], "running")
        self.assertIn("已开始", self.request("/api/run", start)["job"]["log"])
        self.request("/api/run", {"id": "1", "action": "doctor"}, 409)
        self.request("/api/run", {"id": "2", "action": "doctor"}, 409)
        self.request("/api/run", {"id": "3", "action": "exit"}, 409)
        self.request("/api/refresh", {}, 409)
        self.assertEqual(self.status.call_count, 2)
        (self.root / "resume").touch()
        result = self.wait_for_job()
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["code"], 0)
        self.assertIn("完成", result["log"])
        self.assertEqual(self.request("/api/run", start)["job"], result)
        self.request("/api/run", {"id": "2", "action": "doctor"})
        failed = self.wait_for_job()
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["code"], 3)
        self.assertIn("测试输出", failed["log"])
        self.assertLess(len(failed["log"]), 70000)
        self.assertEqual(self.status.call_count, 4)
        self.request("/api/run", start, 409)
        self.assertEqual((self.root / "calls").read_text().splitlines(), ["build", "doctor"])
        self.assertEqual(self.request("/api/run", {"id": "3", "action": "exit"}), {"ok": True})
        self.thread.join(2)
        self.assertFalse(self.thread.is_alive())
