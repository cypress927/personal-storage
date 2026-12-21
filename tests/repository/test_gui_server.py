"""The local browser may start exactly one allowlisted repo.py command."""
import http.client
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from tools.repository import gui_server


class CommandTests(unittest.TestCase):
    def test_output_status_follows_dist_and_recovers_after_a_path_error(self):
        work = Path(__file__).resolve().parents[2] / ".work"
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as folder:
            root = Path(folder)
            state = gui_server._status(root)
            self.assertFalse(state["built"])
            self.assertFalse(state["warning"])
            output = Path(state["program"])
            self.assertEqual(output.parent, root / "dist")
            output.parent.touch()
            self.assertIn("构建产物", gui_server._status(root)["warning"])
            output.parent.unlink()
            output.parent.mkdir()
            output.touch()
            state = gui_server._status(root)
            self.assertTrue(state["built"])
            self.assertFalse(state["warning"])

    def test_browser_maps_to_cli(self):
        for action, values, command in (
            ("build", {}, ["build"]),
            ("doctor", {}, ["doctor"]),
            ("fetch", {}, ["fetch"]),
            ("models", {}, ["models"]),
            ("verify-models", {}, ["models", "verify"]),
            ("models", {"withTools": True}, ["models", "--with-tools"]),
            ("verify-models", {"withTools": True}, ["models", "verify", "--with-tools"]),
            ("full", {}, ["test", "--full"]),
            ("full", {"jobs": 1}, ["test", "--full", "--jobs", "1"]),
            ("test", {"suite": "only", "modules": ["library", "search", "library"], "jobs": 8},
             ["test", "--only", "library", "search", "--jobs", "8"]),
            ("test", {"suite": "only", "modules": ["docs"]}, ["test", "--only", "docs"]),
            ("test", {"suite": "rust"}, ["test"]),
            ("test", {"suite": "rust", "filter": "upload::"}, ["test", "--filter", "upload::"]),
            ("test", {"suite": "check"}, ["check"]),
            ("test", {"suite": "ui"}, ["test", "--ui"]),
            ("test", {"suite": "all", "jobs": 3}, ["test", "--all", "--jobs", "3"]),
            ("test", {"suite": "all"}, ["test", "--all"]),
            ("clean", {"confirmed": True}, ["clean"]),
        ):
            with self.subTest(action=action):
                self.assertEqual(gui_server.command(action, values), command)

    def test_reject_unknown_operations_and_unsafe_parameters(self):
        for action, values in (
            ("shell", {}), ("build", {"args": ["--help"]}), ("build", {"active": "system"}),
            ("models", {"directory": "../"}), ("doctor", {"args": ["--help"]}), ("fetch", {"args": []}),
            ("verify-models", {"directory": "../"}),
            ("models", {"withTools": 1}), ("verify-models", {"withTools": "true"}),
            ("test", {"suite": "rust", "filter": "--ignored"}), ("test", {"suite": "all", "filter": "abc"}),
            ("test", {"suite": "only", "modules": ["docs", "--full"]}),
            ("test", {"suite": "only", "modules": []}), ("test", {"suite": "only", "modules": "docs"}),
            ("test", {"suite": "only", "modules": [42]}), ("test", {"suite": "rust", "jobs": 2}),
            ("test", {"suite": "check", "jobs": 1}), ("test", {"suite": "ui", "jobs": -1}),
            ("test", {"suite": "all", "jobs": "2"}), ("full", {"jobs": True}), ("full", {"jobs": 9}),
            ("full", {"modules": ["docs"]}), ("full", {"jobs": 0}),
            ("test", {"suite": "full"}), ("import", {"path": "x.zip"}), ("prepare", {}), ("export", {"name": "x"}),
            ("clean", {}), ("clean", {"confirmed": 1}),
        ):
            with self.subTest(action=action, values=values), self.assertRaises(ValueError):
                gui_server.command(action, values)


class RejectedPostTests(unittest.TestCase):
    """Check what is still unread at close, even on hosts that deliver the 403."""

    def rejected(self, status, body, *, path="/api/run", headers=None, length=None):
        origin = "http://127.0.0.1:12345"
        server = Mock(authority="127.0.0.1:12345", origin=origin, token="test")
        fields = {"Host": server.authority, "Origin": origin, "Authorization": "Bearer test",
                  "Content-Type": "application/json", "Content-Length": len(body) if length is None else length}
        fields.update(headers or {})
        head = f"POST {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in fields.items()) + "\r\n"
        output = io.BytesIO()

        class FragmentedInput(io.BytesIO):
            def read1(stream, size):
                # A slow sender must not hold up the rejection itself.
                self.assertIn(b"\r\n\r\n", output.getvalue())
                return super().read1(min(size, 4096))

        class Handler(gui_server.Handler):
            def setup(self):
                self.connection = Mock()
                self.rfile = FragmentedInput(head.encode() + body)
                self.wfile = output

            def finish(self):
                self.unread = self.rfile.read()
                self.response = self.wfile.getvalue()
                super().finish()

        handler = Handler(None, ("127.0.0.1", 1), server)
        server.session.submit.assert_not_called()
        self.assertEqual(handler.response.split(maxsplit=2)[1], str(status).encode())
        return handler.unread

    def test_early_rejections_consume_the_declared_body(self):
        for status, options in ((403, {"headers": {"Authorization": ""}}),
                                (403, {"headers": {"Origin": ""}}),
                                (403, {"headers": {"Host": "example.com"}}),
                                (404, {"path": "/unknown"}),
                                (400, {"headers": {"Content-Type": "text/plain"}})):
            with self.subTest(options=options):
                self.assertEqual(self.rejected(status, b"{}extra", length=2, **options), b"extra")
        self.assertEqual(self.rejected(413, b"x" * 20000), b"")

    def test_oversized_and_ambiguous_bodies_are_bounded(self):
        self.assertEqual(self.rejected(413, b"x" * (64 * 1024) + b"extra"), b"extra")
        self.assertEqual(self.rejected(400, b"{}", headers={"Transfer-Encoding": "chunked"}), b"{}")

    def test_slow_sender_cannot_extend_the_discard_deadline(self):
        with patch.object(gui_server, "time") as clock:
            clock.monotonic.side_effect = [0, 0.1, 0.6]
            unread = self.rejected(403, b"x" * 4096 + b"late", headers={"Authorization": ""})
        self.assertEqual(unread, b"late")

    def test_short_read_cannot_submit_even_a_valid_json_prefix(self):
        body = b'{"id":"1","action":"build"}'
        self.assertEqual(self.rejected(400, body, length=len(body) + 1), b"")


class ServerTests(unittest.TestCase):
    def setUp(self):
        work = Path(__file__).resolve().parents[2] / ".work"
        work.mkdir(exist_ok=True)
        sandbox = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        gui = self.root / "tools/repository/gui"
        gui.mkdir(parents=True)
        for name in ("index.html", "app.css", "app.js", "tests.js"):
            (gui / name).write_text(name, encoding="utf-8")
        (self.root / "repo.py").write_text("""
import json, os, sys, time
from pathlib import Path
assert Path(os.environ["TMPDIR"]) == Path.cwd() / ".work/tmp"
with open("calls", "a") as stream:
    print(*sys.argv[1:], file=stream)
if sys.argv[1:3] == ["test", "--only"]:
    prefix = os.environ["CLOUD_DRIVE_TEST_EVENTS"]
    marker = Path(os.environ["CLOUD_DRIVE_TEST_STOP"])
    assert not marker.exists() and marker.parent.parent == Path(os.environ["TMPDIR"])
    def send(key, **event):
        print(prefix + json.dumps(dict(id=key, **event), ensure_ascii=False))
    def status(key, value):
        send(key, label=key, status=value, seconds=2.5, code=None, reason="")
    status("docs", "waiting")
    status("repo", "waiting")
    status("docs", "running")
    if Path("interrupt").exists():
        print("进程意外退出")
        sys.exit(7)
    for index in range(100):
        send("docs", log="文" * 500)
    send("docs", log="最后一行")
    print("已开始")
    for _ in range(500):
        if marker.exists():
            break
        time.sleep(.01)
    assert marker.exists()
    status("repo", "stopped")
    status("docs", "passed")
    print("停止完成")
    sys.exit(130)
elif sys.argv[1] == "build":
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
        status = patch.object(gui_server, "_status", return_value={"built": False})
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
        self.assertEqual(self.request("/tests.js"), "tests.js")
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
        self.request("/api/run", {"id": "1", "action": "build", "active": "system"}, 400)
        self.request("/api/run", {"id": "1", "action": "models", "directory": "data"}, 400)
        self.assertFalse((self.root / "calls").exists())

    def test_test_events_and_stop_are_bound_to_current_task(self):
        run = {"action": "test", "id": "one", "suite": "only", "modules": ["docs", "repo"]}
        stop = {"id": "one", "action": "stop"}
        self.request("/api/run", stop, 409)
        self.request("/api/run", run)
        job = self.wait_for_job(False)
        self.assertNotIn("最后一行", job["log"])
        docs, repo = job["modules"]
        self.assertEqual((docs["status"], repo["status"]), ("running", "waiting"))
        self.assertEqual(docs["seconds"], 2.5)
        self.assertTrue(docs["truncated"])
        self.assertEqual(len(docs["log"]), gui_server.MODULE_LOG_LIMIT)
        self.assertTrue(docs["log"].endswith("最后一行"))
        self.assertFalse(repo["log"])
        self.request("/api/run", dict(stop, id="other"), 409)
        self.request("/api/run", dict(stop, path="stop"), 400)
        self.assertTrue(self.request("/api/run", stop)["job"]["stopping"])
        self.assertTrue(self.request("/api/run", stop)["job"]["stopping"])
        done = self.wait_for_job()
        self.assertEqual(done["status"], "stopped")
        self.assertEqual([row["status"] for row in done["modules"]], ["passed", "stopped"])
        self.assertEqual(self.request("/api/run", stop)["job"], done)
        self.assertEqual(self.request("/api/run", run)["job"], done)
        self.assertEqual(list((self.root / ".work/tmp").iterdir()), [])
        self.request("/api/run", {"id": "three", "action": "doctor"})
        self.request("/api/run", stop, 409)
        self.request("/api/run", dict(stop, id="three"), 409)
        self.assertNotIn("modules", self.wait_for_job())
        self.assertEqual((self.root / "calls").read_text().splitlines(), ["test --only docs repo", "doctor"])

    def test_interrupted_cli_leaves_no_modules_running(self):
        (self.root / "interrupt").touch()
        self.request("/api/run", {"id": "one", "action": "test", "suite": "only", "modules": ["docs", "repo"]})
        done = self.wait_for_job()
        self.assertEqual((done["status"], done["code"]), ("failed", 7))
        self.assertIn("进程意外退出", done["log"])
        for row in done["modules"]:
            self.assertEqual(row["status"], "failed")
            self.assertIn("提前结束", row["reason"])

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
        self.assertIn("读取失败", stale["warning"])
        self.status.side_effect = None
        self.assertEqual(self.request("/api/refresh", {})["state"], {"built": False})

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
