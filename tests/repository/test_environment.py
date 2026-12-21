"""Only temporary profiles, packages and publication targets."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import repo
from tools.repository import environment, profiles, packages


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        repo.ensure(repo.WORK)
        temp = tempfile.TemporaryDirectory(dir=repo.WORK)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / ".work").mkdir()
        self.folder = self.root / "models"
        self.folder.mkdir()
        (self.folder / "face").write_bytes(b"model")

    def pack(self):
        archive = packages.create(self.root, {"faces": self.folder}, {
            "components": {"faces": {"version": "1"}}, "target": "any"
        }, "demo")
        return packages.import_pack(self.root, archive)

    def test_playwright_deploys_both_modules_in_one_private_node_modules(self):
        for name in ("playwright", "playwright-core"):
            (self.folder / name).mkdir()
            (self.folder / name / "index.js").write_bytes(b"selected")
        meta = {"components": {"playwright": {}}, "target": "any"}
        key = packages.create(self.root, {"playwright": self.folder}, meta).stem
        path = packages.deploy(self.root, key, "playwright")
        self.assertEqual(path, packages.deployment(self.root, key) / "node_modules")
        old = path.with_name("playwright")
        path.rename(old)
        self.assertEqual(packages.deploy(self.root, key, "playwright"), path)
        self.assertFalse(old.exists())
        packages.check_snapshot(self.root, key, require_deployed=True)
        env = {"CLOUD_DRIVE_PLAYWRIGHT": str(path / "playwright")}
        main, core = path / "playwright/index.js", path / "playwright-core/index.js"
        environment.check_playwright(env, [main, core])
        outside = self.root / ".work/node_modules/playwright-core/index.js"
        for observed in ([main, outside], [main, core, outside]):
            with self.assertRaisesRegex(ValueError, "playwright-core"):
                environment.check_playwright(env, observed)
        core.write_bytes(b"unexpected")
        with self.assertRaisesRegex(ValueError, "playwright-core"):
            packages.check_snapshot(self.root, key, require_deployed=True)

    def test_partial_package_cannot_be_activated(self):
        key = self.pack()
        with self.assertRaisesRegex(ValueError, "完整环境"):
            profiles.read(self.root, key)
        self.assertEqual(profiles.active(self.root), "system")

    @patch("platform.system", return_value="Darwin")
    def test_apple_parts_require_one_complete_source(self, _):
        self.assertEqual(profiles.build_parts(), profiles.BUILD + profiles.APPLE)
        with self.assertRaisesRegex(ValueError, "一个完整环境"):
            profiles.resolve(self.root, {"clt": self.pack(), "macos-sdk": "system"}, profiles.APPLE)

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_non_apple_targets_never_resolve_apple_parts(self, *_):
        self.assertEqual(profiles.build_parts(), profiles.BUILD + ("windows-sdk", "msvc"))
        with self.assertRaisesRegex(ValueError, "macOS"):
            profiles.resolve(self.root, profiles.system()["sources"], ["clt"])

    def test_link_failure_explains_missing_sdk_and_cleans_probe(self):
        with patch.object(environment, "executable", return_value="rustc"), \
                patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, stderr=b"linker failure")):
            with self.assertRaisesRegex(ValueError, "SDK.*linker failure"):
                environment.link_probe(self.root, {"TMPDIR": str(self.root / ".work")})
        self.assertFalse(list((self.root / ".work").iterdir()))

    def test_invalid_override_never_changes_active_choice(self):
        profiles.activate(self.root, "system")
        for value in ("rust=1234", "oops=off", "cargo=../local", "../../path"):
            with self.assertRaises(ValueError):
                profiles.read(self.root, value)
            self.assertEqual(profiles.active(self.root), "system")
        (self.root / ".local/settings.json").write_bytes(b"{")
        profiles.activate(self.root, "system")
        self.assertEqual(profiles.read(self.root)["name"], "system")

    def test_symlink_cannot_redirect_settings(self):
        outside = self.root / "private"
        outside.mkdir()
        try:
            (self.root / ".local").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("需要创建符号链接的权限")
        with self.assertRaises(ValueError):
            profiles.activate(self.root, "system")
        self.assertFalse(list(outside.iterdir()))

    def test_preflight_failure_preserves_previous_release(self):
        for filename in ("repo.py", "Cargo.lock", "Cargo.toml", "tools/v8.json"):
            path = self.root / filename
            path.parent.mkdir(exist_ok=True)
            shutil.copyfile(repo.ROOT / filename, path)
        shutil.copytree(repo.ROOT / "tools/repository", self.root / "tools/repository")
        executable = self.root / "dist" / repo.PROGRAM
        executable.parent.mkdir()
        executable.write_bytes(b"old")
        env = dict(os.environ, PATH="", RUSTUP_HOME=str(self.root), CARGO_HOME=str(self.root))
        result = subprocess.run([sys.executable, "-B", "repo.py", "build", "--offline"],
                                cwd=self.root, env=env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"Traceback", result.stderr)
        self.assertEqual(executable.read_bytes(), b"old")

    def test_cargo_legacy_line_endings_and_real_lock_changes(self):
        import hashlib
        lf = b'version = "1"\nchecksum = "abc"\n'
        crlf = lf.replace(b"\n", b"\r\n")
        lock = self.root / "Cargo.lock"
        for n, (packed, checkout) in enumerate(((lf, crlf), (crlf, lf))):
            record = {"lock": hashlib.sha256(packed).hexdigest()}
            meta = {"target": profiles.target(), "components": {"cargo": record}}
            path = packages.create(self.root, {"cargo": self.folder}, meta, f"vendor{n}")
            key = packages.import_pack(self.root, path)
            lock.write_bytes(checkout)
            selected = {"cargo": key}
            paths, _ = profiles.resolve(self.root, selected, ["cargo"])
            self.assertTrue(paths["cargo"].exists())
            for changed in (lf.replace(b"1", b"2"), lf.replace(b"abc", b"xyz"), lf.rstrip()):
                lock.write_bytes(changed)
                with patch.object(packages, "deploy_many", side_effect=AssertionError("late")), \
                        self.assertRaisesRegex(ValueError, "Cargo.lock"):
                    profiles.resolve(self.root, selected, ["cargo"])

    def browser(self):
        shell = Path("chromium_headless_shell-1234/chrome-headless-shell-win64")
        binary = shell / "chrome-headless-shell.exe"
        (self.folder / shell).mkdir(parents=True)
        (self.folder / binary).write_bytes(b"binary")
        versions = {"browser": {"revision": "1234"}}
        key = packages.create(self.root, {"browser": self.folder}, {
            "components": dict(versions), "target": profiles.target()
        }).stem
        base = packages.deploy(self.root, key, "browser")
        return key, base, binary, versions

    def test_browser_runtime_writes_never_change_tested_or_exported_files(self):
        key, base, binary, versions = self.browser()
        env = {"PLAYWRIGHT_BROWSERS_PATH": str(base)}
        args = (self.root, {"name": key}, env, versions)
        initial = packages.check_snapshot(self.root, key, require_deployed=True)
        for fail in (False, True):
            try:
                with environment.browser_session(*args) as child:
                    cache = Path(child["PLAYWRIGHT_BROWSERS_PATH"])
                    self.assertEqual(cache, self.root / ".work/tmp" / versions["browser_session"])
                    self.assertFalse((cache / binary).samefile(base / binary))
                    self.assertEqual((cache / binary).read_bytes(), b"binary")
                    (cache / binary).write_bytes(b"runtime change")
                    (cache / binary.parent / "debug.log").write_bytes(b"run log")
                    (cache / binary.parent.parent / "DEPENDENCIES_VALIDATED").touch()
                    if fail:
                        raise InterruptedError("stopped")
            except InterruptedError as exc:
                self.assertTrue(fail)
                self.assertEqual(str(exc), "stopped")
            self.assertFalse(cache.exists())
            self.assertEqual(env["PLAYWRIGHT_BROWSERS_PATH"], str(base))
            self.assertEqual(packages.check_snapshot(self.root, key, require_deployed=True), initial)
        # A log added to the actual deployment still invalidates the environment.
        log = base / binary.parent / "debug.log"
        log.write_bytes(b"outsider")
        with self.assertRaisesRegex(ValueError, "debug.log"):
            packages.check_snapshot(self.root, key)
        self.assertEqual(log.read_bytes(), b"outsider")

    def test_browser_busy_on_cleanup_is_reclaimed_when_retried(self):
        key, base, binary, versions = self.browser()
        args = (self.root, {"name": key}, {"PLAYWRIGHT_BROWSERS_PATH": str(base)}, versions)
        with patch.object(packages, "_discard", side_effect=PermissionError("busy")):
            with self.assertRaisesRegex(PermissionError, "重试 浏览器测试"):
                with environment.browser_session(*args) as child:
                    cache = Path(child["PLAYWRIGHT_BROWSERS_PATH"])
                    (cache / binary.parent / "debug.log").touch()
        self.assertTrue(cache.exists())
        with environment.browser_session(*args) as child:
            self.assertFalse(cache.exists())
            self.assertFalse((Path(child["PLAYWRIGHT_BROWSERS_PATH"]) / binary.parent / "debug.log").exists())
        self.assertFalse(list((self.root / ".work/tmp").iterdir()))

    def test_without_browser_no_runtime_directory(self):
        env = {}
        with environment.browser_session(self.root, profiles.system(), env, {}) as session:
            self.assertIs(session, env)
        self.assertFalse((self.root / ".work/tmp").exists())
