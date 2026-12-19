"""Exercise actual CLI boundaries in a tiny copy, no global toolchain or network."""
import hashlib
import json
import os
from contextlib import redirect_stdout
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import repo
from tools.repository import environment, packages, profiles


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        output = redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)
        repo.ensure(repo.WORK)
        scratch = tempfile.TemporaryDirectory(dir=repo.WORK)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        for file in ("repo.py", "tools/__init__.py", "tools/models.py", "tools/model-sources.json"):
            dest = self.root / file
            dest.parent.mkdir(exist_ok=True)
            shutil.copyfile(repo.ROOT / file, dest)
        shutil.copytree(repo.ROOT / "tools/repository", self.root / "tools/repository")
        (self.root / "Cargo.lock").write_bytes(b"lock")
        (self.root / "models").mkdir()
        self.items = []
        for part in ("faces", "clip"):
            payload = part.encode("ascii")
            (self.root / "models" / part).write_bytes(payload)
            self.items.append(dict(name=part, pack=part, size=len(payload), sha256=hashlib.sha256(payload).hexdigest()))
        (self.root / "tools/models.json").write_text(json.dumps(self.items), encoding="utf-8")
        (self.root / "models/password").write_bytes(b"private")

    def cli(self, *args, success=True):
        run = subprocess.run([sys.executable, "-B", "repo.py", *args], cwd=self.root,
                             env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                             stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8")
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(run.returncode == 0, success, run.stdout + run.stderr)
        return run.stdout + run.stderr

    def create_pack(self, part):
        self.cli("pack", "export", part, "--components", part, "--offline")
        archive = self.root / "resources/exports" / (part + ".zip")
        key = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.cli("pack", "import", str(archive), "--sha256", key)
        archive.unlink()
        return key

    def test_mixed_export_survives_deleting_all_inputs_and_work(self):
        first, second = [self.create_pack(k) for k in ("faces", "clip")]
        self.cli("env", "save", "two", "--package", first, "--set", "clip=" + second, "--use")
        self.cli("pack", "remove", first, "--yes", success=False)
        self.cli("pack", "export", "combined", "--components", "faces,clip", "--offline")
        self.cli("env", "reset")
        self.cli("env", "delete", "two", "--yes")
        for key in (first, second):
            self.cli("pack", "remove", key, "--yes")
        self.cli("pack", "import", "resources/exports/combined.zip")
        key, = packages.list_packs(self.root)
        self.cli("env", "save", "portable", "--package", key, "--use")
        shutil.rmtree(self.root / "models")
        shutil.rmtree(self.root / ".work")
        self.cli("models", "install", "--dist", "--offline")
        self.cli("models", "verify", "all", "--dist")
        self.assertEqual(sorted(f.name for f in (self.root / "dist/models").iterdir()), ["clip", "faces"])
        files = packages.deploy(self.root, key, "faces") / "models"
        self.assertFalse((files / "password").exists())
        self.cli("pack", "purge", key, "--yes")
        self.assertFalse(files.exists())
        self.cli("clean-cache")
        self.cli("clean")
        self.cli("models", "install", "faces", "--dist")
        self.assertTrue(files.exists())
        self.assertEqual(profiles.active(self.root), "portable")

    def test_lock_and_platform_fail_before_any_deployment(self):
        name = "cargo"
        for part in ("cargo", "rust"):
            archive = packages.create(self.root, {part: self.root / "models"},
                                      {"components": {part: {"lock": "old"}}, "target": "wrong"}, part)
            key = packages.import_pack(self.root, archive)
            self.cli("env", "save", name, "--package", key, "--replace", "--use")
            args = profiles.read(self.root)
            with self.assertRaisesRegex(ValueError, "Cargo.lock" if part == "cargo" else "不兼容"):
                profiles.resolve(self.root, args["sources"], [part])
            self.assertFalse((self.root / ".work/environments").exists())

    def test_if_network_is_denied_do_not_prompt_or_download(self):
        self.cli("env", "save", "ask", "--network", "ask", "--use")
        with patch("builtins.input", side_effect=AssertionError("unexpected prompt")), \
                patch.dict(os.environ, CARGO_NET_OFFLINE="false"):
            for flags in ([], ["--offline"]):
                args = repo.parse(["build", *flags])
                args.interactive = bool(flags)
                environment.choose_profile(self.root, args)
                self.assertFalse(environment.permission(args, "cargo"))
            self.cli("env", "save", "closed", "--network", "offline", "--use")
            args = repo.parse(["fetch", "--online"])
            environment.choose_profile(self.root, args)
            self.assertFalse(environment.permission(args, "cargo"))

    def test_ui_menu_can_create_and_recover_a_profile(self):
        with patch("builtins.input", side_effect=["3", "mix", "1", "1", "1"]):
            args = repo.commands.profile_plan(self.root, repo.choose)
        self.cli(*args)
        self.assertEqual(profiles.active(self.root), "mix")
        with patch("builtins.input", side_effect=["5", "1"]):
            self.cli(*repo.commands.profile_plan(self.root, repo.choose))
        self.assertEqual(profiles.active(self.root), "system")
