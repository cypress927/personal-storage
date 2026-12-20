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
from unittest.mock import Mock, patch
import zipfile

import repo
from tools.repository import commands, environment, packages, profiles
from tools.repository.paths import lock_info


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

    def test_portable_archive_starts_offline_without_a_prior_checkout(self):
        source = self.root / "snapshot"
        source.mkdir()
        for name in ("repo.py", "Cargo.lock"):
            shutil.copyfile(self.root / name, source / name)
        shutil.copytree(self.root / "tools", source / "tools")
        self.cli("env", "save", "mine", "--use")
        components = {part: {} for part in profiles.build_parts()}
        components.update(source={}, cargo=lock_info(source / "Cargo.lock"))
        def make(name):
            folders = dict.fromkeys(components, source)
            return packages.import_pack(self.root, packages.create(
                self.root, folders, {"components": components, "target": profiles.target()}, name))

        key = make("complete")
        args = ["pack", "source", key, "--portable"]
        self.assertEqual(commands.package_plan(self.root, Mock(side_effect=["9", "1", "0"])), [])
        self.assertEqual(commands.package_plan(self.root, Mock(side_effect=["9", "1", "1"])), args)
        self.cli(*args)
        self.cli(*args)
        self.assertEqual(profiles.active(self.root), "mine")
        receiver = self.root / "空 目录"
        with zipfile.ZipFile(self.root / f"resources/exports/portable-from-{key[:16]}.zip") as archive:
            archive.extractall(receiver)
        self.assertEqual(profiles.names(receiver), ["portable"])
        profile = profiles.read(receiver)
        self.assertEqual(profile["network"], "offline")
        for part in profiles.build_parts():
            self.assertEqual(profile["sources"][part], key)
        self.assertFalse((receiver / ".work").exists())
        packages.inspect_pack(receiver, key, verify=True)
        self.assertEqual(subprocess.run([sys.executable, "-B", "repo.py", "env", "show"], cwd=receiver,
                                        capture_output=True).returncode, 0)
        (source / ".local").mkdir()
        (source / ".local/settings.json").write_bytes(b"private")
        self.cli("pack", "source", make("private"), "--portable", success=False)
        (source / ".local/settings.json").unlink()
        (source / "Cargo.lock").write_bytes(b"different")
        self.assertIn("Cargo.lock", self.cli("pack", "source", make("wrong"), "--portable", success=False))
        del components["v8"]
        self.assertIn("v8", self.cli("pack", "source", make("partial"), "--portable", success=False))
        self.assertEqual(len(list((self.root / "resources/exports").glob("portable-from-*.zip"))), 1)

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

    def test_old_vendor_repack_upgrades_fingerprint_and_changed_lock_preserves_release(self):
        lock = b'version = "1.0"\n'
        (self.root / "Cargo.lock").write_bytes(lock)
        legacy = {"lock": hashlib.sha256(lock.replace(b"\n", b"\r\n")).hexdigest()}
        archive = packages.create(self.root, {"cargo": self.root / "models"},
                                  {"components": {"cargo": legacy}, "target": profiles.target()}, "raw")
        key = packages.import_pack(self.root, archive)
        self.cli("env", "save", "local", "--set", "cargo=" + key, "--use")
        self.cli("pack", "export", "portable", "--components", "cargo", "--offline")
        upgraded = packages.import_pack(self.root, self.root / "resources/exports/portable.zip")
        meta = packages.inspect_pack(self.root, upgraded)
        for part in (meta, meta["components"]["cargo"]):
            self.assertEqual(part["lock_format"], "lf-v1")
            self.assertEqual(part["lock"], hashlib.sha256(lock).hexdigest())
        self.cli("env", "save", "new", "--set", "cargo=" + upgraded, "--use")
        (self.root / "Cargo.lock").write_bytes(lock.replace(b"1.0", b"2.0"))
        previous = self.root / "dist" / repo.PROGRAM
        previous.parent.mkdir()
        previous.write_bytes(b"preserve")
        self.assertIn("Cargo.lock", self.cli("build", "--offline", success=False))
        self.assertEqual(previous.read_bytes(), b"preserve")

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

    def test_delete_checks_profile_spelling_and_file_identity(self):
        self.cli("env", "save", "mine", "--use")
        folder = self.root / ".local/profiles"
        other = folder / "MINE.json"
        if other.exists():
            self.cli("env", "delete", "MINE", "--yes", success=False)
        else:
            self.cli("env", "save", "MINE")
            self.cli("env", "delete", "MINE", "--yes")
            self.assertFalse(other.exists())
        self.assertIn("mine", self.cli("env", "show"))
        self.cli("env", "delete", "mine", "--yes", success=False)
        os.link(folder / "mine.json", folder / "alias.json")
        self.cli("env", "delete", "alias", "--yes", success=False)
        self.assertTrue((folder / "alias.json").exists())
        self.cli("env", "reset")
        self.cli("env", "delete", "mine", "--yes")
        self.cli("env", "delete", "mine", "--yes")
        self.assertIn("system", self.cli("env", "show"))

    def test_menu_distinguishes_audit_and_execution_and_preserves_cli_json(self):
        key = self.create_pack("faces")
        self.assertEqual(packages.inspect_pack(self.root, key), json.loads(self.cli("pack", "show", key)))
        folder = self.root / ".local/reports"
        folder.mkdir(parents=True)
        record = {"status": 0, "scope": "build", "audit": {"status": "incomplete"}}
        (folder / "latest.json").write_text(json.dumps(record))
        self.assertEqual(record, json.loads(self.cli("env", "report")))
        result = subprocess.run([sys.executable, "-B", "repo.py"], cwd=self.root,
                                env=dict(os.environ, PYTHONIOENCODING="utf-8", COLUMNS="48"),
                                input="16\n7\n17\n4\n1\n17\n7\n1\n0\n18\n0\n0\n",
                                capture_output=True, encoding="utf-8", check=True)
        self.assertIn("build · 命令通过 · 读取审计证据不足", result.stdout)
        self.assertIn("资源包 " + key, result.stdout)
        self.assertIn("保留原包、方案和导出文件", result.stdout)
        self.assertEqual(2, result.stdout.count("已取消，未执行操作"))
        self.assertEqual("system", profiles.active(self.root))
