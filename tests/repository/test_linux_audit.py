"""Replay strace records. This suite itself runs inside the full-test tracer."""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools.repository import linux_audit, packages, profiles
from tools.repository.paths import directory, save_json


def launch(pid, image, *args):
    tail = "".join(f', "{value}"' for value in args)
    return f'{pid}   execve("{image}", ["long argv zero"...{tail}], 0x123 /* 8 vars */) = 0\n'


def read(pid, path, mode="O_RDONLY"):
    return f'{pid}   openat(AT_FDCWD</src>, "relative", {mode}|O_CLOEXEC) = 3<{path}>\n'


class LinuxAuditTests(unittest.TestCase):
    def setUp(self):
        work = directory(Path(__file__).resolve().parents[2], ".work", create=True)
        temp = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.scratch = directory(self.root, ".work", "tmp", create=True)
        self.log = self.scratch / "strace.log"
        self.command = ["python3", "-B", "full-test"]
        self.summary = {"status": "failed", "controls": 0}
        self.record = {"sources": dict.fromkeys(profiles.BASE_COMPONENTS, "a" * 64),
                       "tools": {"browser_revision": "1234"}, "browser_session": "browser-" + "1" * 16,
                       "suite_session": "suite-abcdef"}
        self.base = packages.deployment(self.root, "a" * 64).as_posix()
        root = self.root.as_posix()
        self.browser = f"{root}/.work/tmp/browser-{'1' * 16}/chromium_headless_shell-1234/chrome-linux"
        suite = f"{root}/.work/tmp/suite-abcdef"
        self.leader = launch(10, "/usr/bin/python3")
        self.exit = "10   +++ exited with 0 +++\n"
        self.control = self.leader + launch(11, "/usr/bin/python3") + read(
            11, self.scratch.as_posix() + "/control") + self.exit
        manifest = read(20, root + "/Cargo.toml") + read(20, root + "/Cargo.lock")
        self.events = [
            self.leader, launch(20, self.base + "/rust/bin/cargo", "build"), manifest,
            read(20, self.base + "/cargo/a/Cargo.toml"),
            launch(21, self.base + "/rust/bin/rustc", "--crate-name", "cloud_drive"),
            "21   clone3({flags=CLONE_VM|CLONE_THREAD, ...}, 88) = 22\n",
            read(22, self.base + "/rust/lib/rustlib/x/lib/libstd-abc.rlib"),
            read(22, self.base + "/cargo/example/src/lib.rs"),
            launch(23, root + "/.work/target/release/build/v8-fd/build-script-build"),
            read(23, self.base + "/v8/librusty_v8.a.gz"),
            launch(24, self.base + "/node/bin/node", "tests/ui.cjs"),
            read(24, self.base + "/node_modules/playwright/index.js"),
            read(24, self.base + "/node_modules/playwright-core/lib/index.js"),
            launch(25, self.browser + "/headless_shell"), read(25, self.browser + "/icudtl.dat"),
            launch(26, self.base + "/node/bin/node", "tests/vision.cjs"),
            read(26, suite + "/astronaut.png"), read(26, suite + "/chelsea.png"),
            read(26, suite + "/models/clip.onnx"), read(26, suite + "/models/face_recognition_model-shard1"),
            launch(27, suite + "/helpers/whisper-cli"), read(27, suite + "/helpers/ggml-base.bin"),
            launch(28, suite + "/helpers/ffmpeg"), launch(29, root + "/.work/tmp/t-f432b/network/helpers/rclone"),
            "20   +++ exited with 0 +++\n", launch(20, self.base + "/rust/bin/cargo", "test"), manifest,
            self.exit]

    def check(self, *extra):
        self.log.write_text("".join(extra + tuple(self.events)), encoding="utf-8")
        linux_audit._audit(self.root, self.log, self.record, self.summary)

    def test_full_run_is_once_with_clean_environment_and_transient_logs(self):
        def trace(cmd, *, env, cwd, start_new_session):
            self.assertTrue(start_new_session)
            self.assertEqual(cwd, self.root)
            self.assertEqual(env["PATH"], "/usr/bin:/bin")
            self.assertEqual(env["CLOUD_DRIVE_TEST_EVENTS"], "events")
            self.assertEqual(env["CLOUD_DRIVE_TEST_STOP"], "stop")
            for name in ("LD_PRELOAD", "RUSTC", "NODE_OPTIONS", "PYTHONPATH"):
                self.assertNotIn(name, env)
            self.assertIn("-f", cmd)
            self.assertIn("-y", cmd)
            self.assertEqual(cmd[cmd.index("-s") + 1], "64")
            self.assertFalse(self.log.exists())
            if self.summary["controls"]:
                self.assertEqual(cmd[cmd.index("--") + 1:], self.command)
                save_json(self.scratch / "result.json", self.record)
                self.log.write_text("".join(self.events), encoding="utf-8")
            else:
                self.log.write_text(self.control, encoding="utf-8")
            return SimpleNamespace(returncode=0)

        with patch.dict(os.environ, LD_PRELOAD="/foreign", RUSTC="/foreign", NODE_OPTIONS="bad", PYTHONPATH="bad",
                        CLOUD_DRIVE_TEST_EVENTS="events", CLOUD_DRIVE_TEST_STOP="stop"), \
                patch.object(linux_audit.shutil, "which", return_value="/usr/bin/strace"), \
                patch.object(linux_audit.subprocess, "run", side_effect=trace) as run:
            self.assertEqual(linux_audit.run(self.root, self.scratch, self.command, self.summary), 0)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(self.summary["status"], "passed")
        self.assertEqual(set(self.summary["covered"]), linux_audit.required())
        self.assertFalse(self.log.exists())

    def test_missing_tracer_and_parent_only_control_fail_before_test(self):
        with patch.object(linux_audit.shutil, "which", return_value=None), \
                patch.object(linux_audit.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            with self.assertRaisesRegex(ValueError, "安装"):
                linux_audit.run(self.root, self.scratch, self.command, self.summary)
            run.assert_not_called()
            self.log.write_text(self.control.replace("11   openat", "10   openat"), encoding="utf-8")
            with patch.object(linux_audit.shutil, "which", return_value="/usr/bin/strace"):
                with self.assertRaisesRegex(ValueError, "控制子进程"):
                    linux_audit.run(self.root, self.scratch, self.command, self.summary)
            run.assert_called_once()
        self.assertFalse(self.log.exists())
        self.assertEqual(self.summary["controls"], 0)

    def test_child_failure_preserves_exit_code(self):
        self.log.write_text(self.control, encoding="utf-8")
        with patch.object(linux_audit.shutil, "which", return_value="/usr/bin/strace"), \
                patch.object(linux_audit.subprocess, "run", side_effect=[
                    SimpleNamespace(returncode=0), SimpleNamespace(returncode=17)]):
            self.assertEqual(linux_audit.run(self.root, self.scratch, self.command, self.summary), 17)
        self.assertEqual(self.summary["status"], "failed")

    def test_non_package_inputs_override_valid_evidence(self):
        for event in (launch(110, "/usr/bin/node"), launch(111, "/opt/rust/bin/cargo"),
                      launch(112, self.root.as_posix() + "/.work/tmp8j3bv40x/bin/node"),
                      launch(12, self.browser.replace("1234", "1235") + "/headless_shell"),
                      launch(111, self.root.as_posix() + "/.work/media/helpers/ffmpeg"),
                      read(15, "/home/user/.cargo/registry/a/src/lib.rs"),
                      read(15, "/opt/vendor/extra/src/main.rs"),
                      read(18, "/usr/lib/node_modules/playwright/index.js"),
                      read(24, self.root.as_posix() + "/.work/node_modules/playwright-core/lib/index.js"),
                      read(19, self.base[:-2] + "bb/rust/lib/x.so")):
            with self.subTest(event=event), self.assertRaisesRegex(ValueError, "环境之外"):
                self.check(event)

    def test_allow_native_compiler_repository_fixtures_and_write_only(self):
        work = self.root.as_posix() + "/.work/"
        stub = work + "repo-check-3k32u39e"
        self.events[1:1] = [launch(43, "/usr/bin/cc"), read(43, "/usr/include/stdio.h"),
                            launch(44, stub + "/.cargo/bin/cargo"), read(10, stub + "/node_modules/fake/a"),
                            read(10, work + "tmp/deploy-3815f54/new/rustlib/lib/libstd-dd.rlib"),
                            read(10, work + "tmp8j3bv40x/playwright/index.js"),
                            read(10, work + "report-8j3bv40x/src/main.rs"),
                            read(45, "/other/node_modules/cache", mode="O_WRONLY")]
        self.check()
        self.assertEqual(self.summary["status"], "passed")

    def test_resolved_path_and_escaped_filename(self):
        self.log.write_text(self.leader + read(10, r"/src/\344\272\221 \x50/a.rs") + self.exit,
                            encoding="utf-8")
        self.assertEqual(list(linux_audit._events(self.log))[1][2], "/src/云 P/a.rs")

    def test_package_scoped_cargo_build_directory(self):
        self.events = [event.replace("v8-fd/build-script-build", "v8/0123456789abcdef/out/build_script_build")
                       for event in self.events]
        self.check()
        self.assertIn("V8 静态库", self.summary["covered"])

    def test_session_mismatch_cannot_supply_evidence(self):
        self.record["suite_session"] = "suite-replaced"
        with self.assertRaisesRegex(ValueError, "环境之外"):
            self.check()

    def test_playwright_and_core_must_be_loaded_together(self):
        self.events = [event.replace("24   openat", "26   openat") if "/playwright-core/" in event else event
                       for event in self.events]
        with self.assertRaisesRegex(ValueError, "Node 与 Playwright"):
            self.check()

    def test_preflight_hashes_and_split_invocations_cannot_supply_missing_evidence(self):
        self.events = [event.replace("24   openat", "10   openat").replace("23   openat", "10   openat")
                       for event in self.events]
        self.events[-2] = self.events[-2].replace("20   openat", "42   openat", 1)
        with self.assertRaisesRegex(ValueError, "缺少"):
            self.check()
        self.assertEqual(set(self.summary["missing"]), {"Node 与 Playwright", "V8 静态库", "cargo test"})

    def test_truncated_record_fails_even_after_all_positive_observations(self):
        self.events.pop()
        with self.assertRaisesRegex(ValueError, "不完整"):
            self.check()
        self.assertNotEqual(self.summary["status"], "passed")
