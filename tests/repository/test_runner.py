"""Exercise the repository scheduler with independent processes and a private root."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from tools.repository import runner
from tools.repository.paths import directory


def task(name, *, needs=(), locks=(), script="pass", timeout=30):
    return runner.Task(name, name.title(), [sys.executable, "-B", "-c", script], needs, locks, timeout)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        work = directory(Path(__file__).resolve().parents[2], ".work", create=True)
        sandbox = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.stop = self.root / "stop"
        self.env = dict(os.environ, CLOUD_DRIVE_TEST_STOP=str(self.stop), PYTHONIOENCODING="utf-8")
        self.output = io.StringIO()

    def start(self, *tasks, jobs=2, execute=None):
        with redirect_stdout(self.output):
            code, rows = runner.run(self.root, self.env, list(tasks), jobs, execute=execute)
        self.assertEqual([row["id"] for row in rows], [item.id for item in tasks])
        return code, {row["id"]: row for row in rows}

    def test_invalid_graph_or_limit_launches_nothing(self):
        for tasks in ([task("p"), task("p")], [task("p", needs=("not-selected",))],
                      [task("p", needs=("q",)), task("q", needs=("p",))]):
            with self.subTest(tasks=tasks), self.assertRaises(ValueError):
                self.start(*tasks, execute=lambda *args: self.fail("invalid graph"))
        for jobs in (-1, True, 9, 2.5):
            with self.assertRaises(ValueError):
                self.start(task("p"), jobs=jobs, execute=lambda *args: self.fail("invalid limit"))

    def test_overlap_respects_resource_exclusion_limit_and_dependencies(self):
        barrier = threading.Barrier(2, timeout=5)
        lock = threading.Lock()
        active, done, folders = set(), set(), set()

        def execute(root, env, item, log):
            with lock:
                self.assertEqual(root, self.root)
                self.assertLess(len(active), 2)
                self.assertLessEqual(set(item.requires), done)
                if item.id == "next":
                    self.assertIn("browser", done)
                active.add(item.id)
                folders.add(env["TMPDIR"])
            if item.id in {"browser", "api"}:
                barrier.wait()  # Only succeeds when these actually run together.
            with lock:
                active.remove(item.id)
                done.add(item.id)
            return 0

        tasks = [task("view", needs=("next",)), task("browser", locks=("ui", "heavy")),
                 task("next", locks=("heavy",)), task("api"), task("more")]
        code, rows = self.start(*tasks, execute=execute)
        self.assertEqual(code, 0)
        self.assertEqual(set(rows), done)
        self.assertEqual(len(folders), len(tasks))
        for name in folders:
            self.assertTrue(Path(name).is_relative_to(self.root / ".work"))
            self.assertFalse(Path(name).exists())

    def test_audit_interrupt_requests_stop_and_waits_for_the_child(self):
        original = signal.getsignal(signal.SIGINT)
        with runner.interrupt(self.stop) as stopped:
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
            self.assertTrue(stopped.is_set())
            self.assertTrue(runner.stop_requested(self.env))
        self.assertEqual(signal.getsignal(signal.SIGINT), original)

    def test_serial_and_parallel_fail_the_same_dependents_only(self):
        tasks = [task("final", needs=("api",)), task("build", locks=("cargo",)),
                 task("api", needs=("build",)), task("fmt", locks=("cargo",)), task("docs")]
        for jobs in (1, 0, 3):
            ran = []
            def execute(root, env, item, log):
                ran.append(item.id)
                return 32 if item.id == "build" else 0

            code, rows = self.start(*tasks, jobs=jobs, execute=execute)
            self.assertEqual(code, 32)
            self.assertCountEqual(ran, ("build", "fmt", "docs"))
            self.assertEqual([r["status"] for r in rows.values()],
                             ["blocked", "failed", "blocked", "passed", "passed"])
            self.assertTrue(rows["api"]["reason"])
            self.assertEqual(rows["build"]["code"], 32)
        self.assertIn("Build", self.output.getvalue())
        self.assertIn("5/5", self.output.getvalue())

    def test_preflight_problem_blocks_only_its_own_dependents(self):
        ran = []

        def execute(root, env, item, log):
            ran.append(item.id)
            return 0

        problem = runner.Task("models", "Models", [], problem="缺少样本")
        code, rows = self.start(problem, task("video", needs=("models",)), task("docs"), execute=execute)
        self.assertEqual(code, 1)
        self.assertEqual(ran, ["docs"])
        self.assertEqual(rows["models"]["reason"], problem.problem)
        self.assertEqual(rows["video"]["status"], "blocked")
        self.assertEqual(rows["docs"]["status"], "passed")

    def test_failed_cleanup_does_not_hide_failed_command(self):
        original = tempfile.TemporaryDirectory.cleanup

        def cleanup(directory):
            original(directory)
            raise PermissionError("模拟占用")

        with patch.object(tempfile.TemporaryDirectory, "cleanup", cleanup):
            code, rows = self.start(task("error"), task("pass"),
                                    execute=lambda root, env, item, log: 23 if item.id == "error" else 0)
        self.assertEqual(code, 23)
        self.assertEqual(rows["error"]["code"], 23)
        self.assertEqual(rows["pass"]["status"], "failed")
        self.assertIn("模拟占用", self.output.getvalue())

    def test_instance_left_by_crashed_test_is_inside_module_scratch(self):
        script = self.root / "tests/support.py"
        script.parent.mkdir()
        shutil.copyfile(Path(__file__).resolve().parents[1] / "support.py", script)
        target = self.root / ".work/target/debug"
        target.mkdir(parents=True)
        (target / ("cloud-drive.exe" if os.name == "nt" else "cloud-drive")).write_bytes(b"sample")
        self.env["PROFILE"] = "debug"
        crash = """
import os, runpy
from pathlib import Path
support = runpy.run_path('tests/support.py')
with support['instance']('crash') as exe:
    assert exe.parent.parent == Path(os.environ['TMPDIR']).resolve()
    assert exe.read_bytes() == b'sample'
    os._exit(7)
"""
        code, _ = self.start(task("crash", script=crash))
        self.assertEqual(code, 7, self.output.getvalue())
        self.assertFalse(list((self.root / ".work/tmp").iterdir()))
        self.assertFalse(list((self.root / ".work").glob("crash-*")))
        with patch.dict(os.environ, CLOUD_DRIVE_TEST_TMP="../target"):
            with self.assertRaises(ValueError):
                runpy.run_path(str(script))
        if os.name != "nt":
            (self.root / ".work/tmp/t-link").symlink_to(target, target_is_directory=True)
            with patch.dict(os.environ, CLOUD_DRIVE_TEST_TMP="t-link"):
                with self.assertRaises(ValueError):
                    runpy.run_path(str(script))

    def test_events_have_stable_ids_and_each_log_belongs_to_one_task(self):
        prefix = self.env["CLOUD_DRIVE_TEST_EVENTS"] = "control:"
        text = "测" * 12000
        script = """
import os,sys
assert 'CLOUD_DRIVE_TEST_EVENTS' not in os.environ and 'CLOUD_DRIVE_TEST_STOP' not in os.environ
print('测' * 12000)
print('done',file=sys.stderr)
"""
        code, rows = self.start(task("long", script=script), task("other", script="print('other')"))
        self.assertEqual(code, 0)
        lines = [s for s in self.output.getvalue().splitlines() if s.startswith(prefix)]
        self.assertTrue(lines)
        self.assertLess(max(map(len, lines)), 4096)
        events = [json.loads(line[len(prefix):]) for line in lines]
        for key, row in rows.items():
            self.assertNotIn("log", row)
            states = [e for e in events if e["id"] == key and "status" in e]
            self.assertEqual(states[0]["status"], "waiting")
            self.assertEqual(states[1]["status"], "running")
            self.assertEqual(states[-1], row)
            content = "".join(e["log"] for e in events if "log" in e and e["id"] == key)
            self.assertEqual(content, text + "\ndone\n" if key == "long" else "other\n")

    def test_child_exit_130_does_not_claim_the_user_stopped_the_plan(self):
        code, rows = self.start(task("aborted"), execute=lambda *args: 130)
        self.assertEqual(code, 1)
        self.assertEqual(rows["aborted"]["status"], "failed")
        self.assertEqual(rows["aborted"]["code"], 130)

    def test_stop_before_start_and_during_last_module_never_pass(self):
        self.stop.touch()
        code, rows = self.start(task("noop"), execute=lambda *args: self.fail("already stopped"))
        self.assertEqual(code, 130)
        self.assertEqual(rows["noop"]["status"], "stopped")

        def finish(root, env, item, log):
            self.stop.touch()
            return 0

        for tasks in ([task("only")], [task("first"), task("second")]):
            self.stop.unlink()
            code, rows = self.start(*tasks, jobs=1, execute=finish)
            self.assertEqual(code, 130)
            self.assertEqual(rows[tasks[0].id]["status"], "passed")
            if len(tasks) > 1:
                self.assertEqual(rows["second"]["status"], "stopped")

    def test_interrupt_restores_previous_handler(self):
        original = signal.getsignal(signal.SIGINT)
        def interrupt(root, env, item, log):
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
            return 0

        code, rows = self.start(task("run"), task("next"), jobs=1, execute=interrupt)
        self.assertEqual(code, 130)
        self.assertEqual(rows["next"]["status"], "stopped")
        self.assertIn("测试已停止", self.output.getvalue())
        self.assertIs(original, signal.getsignal(signal.SIGINT))

    def test_timeout_and_launch_error_do_not_block_an_independent_test(self):
        missing = runner.Task("missing", "Missing", [str(self.root / "absent")])
        code, rows = self.start(task("slow", timeout=0.3, script="import time; time.sleep(10)"),
                                missing, task("independent"))
        self.assertEqual(code, 124)
        self.assertIn("超时", rows["slow"]["reason"])
        self.assertEqual(rows["missing"]["status"], "failed")
        self.assertEqual(rows["independent"]["status"], "passed")
        self.assertFalse(list((self.root / ".work/tmp").iterdir()))
