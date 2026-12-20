"""Only temporary profiles, packages and publication targets."""
from contextlib import redirect_stdout
from pathlib import Path
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import repo
from tools.repository import commands, environment, profiles, packages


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

    @patch("platform.system", return_value="Darwin")
    def test_older_profiles_and_packs_use_existing_native_tools(self, _):
        key = self.pack()
        self.action("save", "portable", "--package", key)
        path = self.root / ".local/profiles/portable.json"
        old = json.loads(path.read_text(encoding="utf-8"))
        old.pop("version")
        for k in profiles.NATIVE:
            old["sources"].pop(k, None)
        path.write_text(json.dumps(old), encoding="utf-8")
        profile = profiles.read(self.root, "portable")
        self.assertEqual(profiles.build_parts(), profiles.BUILD + ("clt", "macos-sdk"))
        for k in ("clt", "macos-sdk"):
            self.assertEqual(profile["sources"][k], "system")
            self.assertIn(k, profiles.summary(profile))
        self.action("save", "portable", "--package", key)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), old)
        self.action("save", "copy", "--base", "portable", "--set", "clt=off")
        with self.assertRaisesRegex(ValueError, "未启用 clt"):
            profiles.resolve(self.root, profiles.read(self.root, "copy")["sources"], ["clt"])

    @patch("platform.system", return_value="Darwin")
    def test_apple_parts_follow_explicit_sources_and_target_checks(self, _):
        def pack(part, target):
            path = packages.create(self.root, {part: self.folder}, {
                "components": {part: {"version": "1"}}, "target": target
            }, part)
            return packages.import_pack(self.root, path)

        compiler = pack("clt", profiles.target())
        sdk = pack("macos-sdk", "wrong-architecture")
        self.action("save", "hybrid", "--package", compiler, "--use")
        sources = profiles.read(self.root)["sources"]
        self.assertEqual(sources["macos-sdk"], "system")
        self.assertEqual(sources["clt"], compiler)
        self.assertEqual(set(profiles.resolve(self.root, sources, ["clt", "macos-sdk"])[0]), {"clt"})
        self.action("save", "hybrid", "--replace", "--set", "macos-sdk=" + sdk)
        with self.assertRaisesRegex(ValueError, "不兼容"):
            profiles.resolve(self.root, profiles.read(self.root)["sources"], ["macos-sdk"])

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_non_apple_targets_never_resolve_apple_parts(self, *_):
        self.assertEqual(profiles.build_parts(), profiles.BUILD + ("windows-sdk", "msvc"))
        with self.assertRaisesRegex(ValueError, "macOS"):
            self.action("save", "win", "--set", "macos-sdk=system")
        with self.assertRaisesRegex(ValueError, "macOS"):
            profiles.resolve(self.root, profiles.system()["sources"], ["clt"])

    @patch("platform.system", return_value="Darwin")
    def test_profile_menu_shows_and_edits_the_same_native_component(self, _):
        self.action("save", "demo", "--package", self.pack())
        # The JSON file has sorted keys. Menu positions must follow the displayed order.
        with patch("builtins.input", side_effect=["4", "1", "16", "2", "1", "2"]), \
                redirect_stdout(io.StringIO()) as output:
            argv = commands.profile_plan(self.root, repo.choose)
        self.assertIn("15. clt · system", output.getvalue())
        self.assertIn("16. macos-sdk · system", output.getvalue())
        self.action(*argv[1:])
        sources = profiles.read(self.root, "demo")["sources"]
        self.assertEqual(sources["clt"], "system")
        self.assertEqual(sources["macos-sdk"], "off")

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

    def test_missing_optional_source_does_not_affect_rust(self):
        key = self.pack()
        self.action("save", "test", "--set", "faces=" + key, "--use")
        packages.remove(self.root, key)
        sources = profiles.read(self.root)["sources"]
        self.assertEqual(profiles.resolve(self.root, sources, ("rust",)), ({}, {}))
        with self.assertRaises(ValueError):
            profiles.resolve(self.root, sources, ("faces",))
