"""Only temporary profiles, packages and publication targets."""
from contextlib import redirect_stdout
from pathlib import Path
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import repo
from tools.repository import delivery, environment, profiles, packages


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

    def action(self, *args):
        with redirect_stdout(io.StringIO()):
            return delivery.run(self.root, repo.parse(["env", *args]))

    def test_partial_package_cannot_be_activated(self):
        key = self.pack()
        with self.assertRaisesRegex(ValueError, "完整环境"):
            self.action("use", key)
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
        self.action("reset")
        for value in ("rust=1234", "oops=off", "cargo=../local", "../../path"):
            with self.assertRaises(ValueError):
                self.action("use", value)
            self.assertEqual(profiles.active(self.root), "system")
        (self.root / ".local/settings.json").write_bytes(b"{")
        self.action("reset")
        self.assertEqual(profiles.read(self.root)["name"], "system")

    def test_symlink_cannot_redirect_settings(self):
        outside = self.root / "private"
        outside.mkdir()
        try:
            (self.root / ".local").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("需要创建符号链接的权限")
        with self.assertRaises(ValueError):
            self.action("reset")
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

    def test_browser_marker_cleanup_is_exact_and_runs_after_failure(self):
        base = self.root / "browser"
        marker = base / "chromium_headless_shell-1234/DEPENDENCIES_VALIDATED"
        marker.parent.mkdir(parents=True)
        unknown = marker.with_name("unknown")
        env = {"PLAYWRIGHT_BROWSERS_PATH": str(base)}
        args = ({"name": "a" * 64}, env, {"browser": {"revision": "1234"}})
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "interrupted"):
                with environment.browser_session(*args):
                    marker.touch()
                    unknown.write_bytes(b"keep")
                    raise ValueError("interrupted")
            self.assertFalse(marker.exists())
            self.assertEqual(unknown.read_bytes(), b"keep")
        with self.assertRaisesRegex(ValueError, "标记异常"):
            with environment.browser_session(*args):
                marker.write_bytes(b"keep")
        self.assertEqual(marker.read_bytes(), b"keep")
