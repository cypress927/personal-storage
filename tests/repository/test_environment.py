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

    def action(self, *args):
        with redirect_stdout(io.StringIO()):
            return profiles.run(self.root, repo.parse(["env", *args]))

    def test_profile_switch_clone_offline_reset_and_delete_are_separate(self):
        key = self.pack()
        self.action("save", "离线", "--package", key[:12], "--use")
        self.assertEqual(profiles.read(self.root)["sources"]["faces"], key)
        self.assertEqual(profiles.read(self.root)["sources"]["rust"], "off")
        self.action("save", "混合", "--base", "离线", "--set", "rust=system", "--use")
        mixed = profiles.read(self.root)
        self.assertEqual(mixed["network"], "offline")
        self.assertEqual(mixed["sources"]["rust"], "system")
        with self.assertRaises(ValueError):
            self.action("delete", "混合", "--yes")
        self.action("reset")
        self.assertEqual(profiles.read(self.root)["name"], "system")
        self.action("delete", "混合", "--yes")
        self.assertEqual(profiles.references(self.root, key), ["离线"])
        self.action("delete", "离线", "--yes")
        self.assertTrue(packages.inspect_pack(self.root, key))

    def test_repeating_a_save_preserves_the_same_selection(self):
        key = self.pack()
        for _ in range(2):
            self.action("save", "portable", "--package", key, "--use")
        with self.assertRaises(ValueError):
            self.action("save", "portable", "--set", "faces=off")
        self.assertEqual(profiles.read(self.root)["sources"]["faces"], key)

    def test_link_failure_explains_missing_sdk_and_cleans_probe(self):
        with patch.object(environment, "executable", return_value="rustc"), \
                patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, stderr=b"linker failure")):
            with self.assertRaisesRegex(ValueError, "SDK.*linker failure"):
                environment.link_probe(self.root, {"TMPDIR": str(self.root / ".work")})
        self.assertFalse(list((self.root / ".work").iterdir()))

    def test_invalid_override_never_changes_active_choice(self):
        self.action("save", "old", "--use")
        for value in ("rust=1234", "oops=off", "cargo=../local", "rust=off=bad"):
            with self.assertRaises(ValueError):
                self.action("save", "old", "--replace", "--set", value)
        self.assertEqual(profiles.read(self.root)["sources"]["rust"], "system")
        with self.assertRaises(ValueError):
            self.action("save", "../../path")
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
            self.action("save", "test")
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

    def test_missing_optional_source_does_not_affect_rust(self):
        key = self.pack()
        self.action("save", "test", "--set", "faces=" + key, "--use")
        packages.remove(self.root, key)
        sources = profiles.read(self.root)["sources"]
        self.assertEqual(profiles.resolve(self.root, sources, ("rust",)), ({}, {}))
        with self.assertRaises(ValueError):
            profiles.resolve(self.root, sources, ("faces",))
