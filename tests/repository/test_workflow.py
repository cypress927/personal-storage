"""Exercise actual CLI boundaries in a tiny copy, no global toolchain or network."""
import hashlib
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
import zipfile

import repo
from tools.repository import delivery, packages, profiles, reports, prepare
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
        for file in ("repo.py", "tools/__init__.py"):
            dest = self.root / file
            dest.parent.mkdir(exist_ok=True)
            shutil.copyfile(repo.ROOT / file, dest)
        shutil.copytree(repo.ROOT / "tools/repository", self.root / "tools/repository")
        (self.root / "Cargo.lock").write_bytes(b"lock")

    def cli(self, *args, success=True):
        run = subprocess.run([sys.executable, "-B", "repo.py", *args], cwd=self.root,
                             env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                             stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8")
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(run.returncode == 0, success, run.stdout + run.stderr)
        return run.stdout + run.stderr

    def prepare(self, revision="1"):
        def collect(root, env, stage, offline, runtime):
            folders, details = {}, {}
            for part in profiles.available_components():
                folder = folders[part] = stage / part
                folder.mkdir()
                (folder / "input").write_text(part + revision)
                details[part] = {"version": revision, "revision": "1234"}
            details["cargo"].update(lock_info(root / "Cargo.lock"))
            return folders, details

        with patch.object(prepare, "collect_all", side_effect=collect):
            delivery.prepare_environment(self.root, {}, True, None)
        return profiles.active(self.root)

    def full(self, code=0, change=None):
        def compile_action(args):
            profile = profiles.read(self.root)
            self.assertEqual((args.ui, args.real, args.offline), (True, "all", True))
            packages.deploy_many(self.root, profile["name"], profiles.available_components())
            if change:
                change()
            args.module_results = [dict(id=m.id, status="passed") for m in repo.suites.preset(True, "all", True)]
            reports.record(self.root, args, {}, profile, {"target": profiles.target()}, code)
            return code

        args = repo.parse(["test", "--full"])
        with patch.object(reports, "host_info", return_value={"target": profiles.target()}):
            return delivery.full_test(self.root, args, compile_action)

    def test_no_partial_export_or_mixing_or_local_qualification_from_import(self):
        key = self.prepare()
        original = self.root / "resources/packages" / (key + ".zip")
        self.assertFalse((self.root / "resources/exports").exists())
        for args in (["env", "save", "mix", "--set", "rust=system"],
                     ["pack", "export", "partial", "--components", "cargo"],
                     ["pack", "export", "partial", "--online"], ["test", "--full", "--filter", "upload"],
                     ["test", "--full", "--profile", "system"]):
            self.cli(*args, success=False)
        self.assertIn("全面测试", self.cli("pack", "import", str(original), success=False))
        self.assertIn("全面测试", self.cli("pack", "export", "early", success=False))
        self.assertEqual(self.full(), 0)
        self.assertTrue(delivery.status(self.root)["canExport"])
        self.cli("pack", "export", "distribution.zip")
        dest = self.root / "resources/exports/distribution.zip"
        checksum = hashlib.sha256(dest.read_bytes()).hexdigest()
        self.cli("pack", "export", "distribution")
        self.assertEqual(hashlib.sha256(dest.read_bytes()).hexdigest(), checksum)
        with zipfile.ZipFile(dest) as archive, zipfile.ZipFile(original) as source:
            self.assertEqual(set(archive.namelist()) - set(source.namelist()), {"validation.json"})
            for name in source.namelist():
                self.assertEqual(source.read(name), archive.read(name))
            self.assertNotIn(str(self.root), archive.read("validation.json").decode())
        self.cli("env", "reset")
        self.cli("pack", "import", str(dest), "--sha256", "0" * 64, success=False)
        self.assertEqual(profiles.active(self.root), "system")
        for _ in range(2):
            self.cli("pack", "import", str(dest), "--sha256", checksum)
            selected = profiles.read(self.root)
            self.assertEqual(set(selected["sources"].values()), {checksum})
            self.assertEqual(selected["network"], "offline")
            self.assertFalse(delivery.status(self.root)["canExport"])
        self.cli("pack", "remove", checksum, "--yes", success=False)
        self.cli("pack", "export", "repack", success=False)
        self.assertEqual(self.full(), 0)
        self.assertFalse(delivery.status(self.root)["canExport"])
        self.cli("env", "use", key[:12])
        self.cli("pack", "remove", checksum, "--yes")
        self.assertTrue(dest.exists())
        self.assertTrue(delivery.status(self.root)["canExport"])

    def test_only_successful_full_test_qualifies_exact_source_and_environment(self):
        key = self.prepare()
        self.assertEqual(self.full(), 0)
        another = self.prepare("2")
        self.assertNotEqual(key, another)
        self.assertFalse(delivery.status(self.root)["canExport"])
        profiles.activate(self.root, key)
        for extra in ([], ["--all"], ["--ui"], ["--real", "all"]):
            args = repo.parse(["test", *extra])
            with patch.object(reports, "host_info", return_value={}):
                reports.record(self.root, args, {}, profiles.read(self.root), {}, 0)
            self.assertTrue(delivery.status(self.root)["canExport"])
        self.assertEqual(self.full(101), 101)
        self.assertFalse(delivery.status(self.root)["canExport"])
        self.assertEqual(self.full(), 0)
        source = self.root / "tests/example.py"
        source.parent.mkdir()
        source.write_bytes(b"new test")
        with self.assertRaisesRegex(ValueError, "源码"):
            delivery.export(self.root, "different")
        with self.assertRaisesRegex(ValueError, "结果未能确认"):
            self.full(change=lambda: source.write_bytes(b"changed"))
        source.unlink()
        self.assertFalse(delivery.status(self.root)["canExport"])
        self.assertEqual(self.full(), 0)
        with self.assertRaises(KeyboardInterrupt):
            delivery.full_test(self.root, repo.parse(["test", "--full"]),
                               lambda args: (_ for _ in ()).throw(KeyboardInterrupt()))
        self.assertFalse(delivery.status(self.root)["canExport"])

    def test_stop_during_final_recheck_revokes_previous_pass(self):
        self.prepare()
        self.assertEqual(self.full(), 0)
        self.assertTrue(delivery.status(self.root)["canExport"])
        marker = self.root / "stop"
        with patch.dict(os.environ, CLOUD_DRIVE_TEST_STOP=str(marker)):
            self.assertEqual(self.full(change=marker.touch), 130)
        self.assertFalse(delivery.status(self.root)["canExport"])
        self.assertEqual(reports.latest(self.root, profiles.FULL)["status"], 130)
        self.assertIn("已停止", reports.summary(reports.latest(self.root)))

    def test_tampered_deployment_or_lock_cannot_pass_and_retries_are_safe(self):
        key = self.prepare()
        self.full()
        file = packages.deployment(self.root, key) / "rust/input"
        file.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "purge"):
            delivery.export(self.root, "release")
        self.cli("pack", "purge", key, "--yes")
        self.assertFalse(file.exists())
        original = delivery.export(self.root, "release")
        with self.assertRaisesRegex(ValueError, "展开文件"):
            self.full(change=lambda: file.write_bytes(b"broken"))
        self.assertEqual(reports.latest(self.root, profiles.FULL)["status"], 1)
        self.assertFalse(delivery.status(self.root)["canExport"])
        self.cli("pack", "purge", key, "--yes")
        self.full()
        with self.assertRaisesRegex(ValueError, "同名"):
            delivery.export(self.root, "release")
        self.assertTrue(original.is_file())
        (self.root / "Cargo.lock").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Cargo.lock"):
            delivery.export(self.root, "changed")
        self.assertIn("Cargo.lock", self.cli("pack", "import", str(original), success=False))
        self.assertEqual(profiles.active(self.root), key)
        self.cli("env", "reset")

    def test_mismatched_platform_missing_component_and_swapped_evidence(self):
        key = self.prepare()
        self.full()
        first = delivery.export(self.root, "first")
        self.prepare("other")
        self.full()
        other = delivery.export(self.root, "other")
        bad = self.root / "bad.zip"
        with zipfile.ZipFile(first) as source, zipfile.ZipFile(other) as second, zipfile.ZipFile(bad, "w") as out:
            for name in source.namelist():
                out.writestr(name, (second if name == "validation.json" else source).read(name))
        self.assertIn("材料不一致", self.cli("pack", "import", str(bad), success=False))
        metadata = packages.inspect_pack(self.root, key)
        with self.assertRaisesRegex(ValueError, "平台"):
            profiles.check_environment(self.root, dict(metadata, target="other"))
        del metadata["components"]["speech"]
        with self.assertRaisesRegex(ValueError, "speech"):
            profiles.check_environment(self.root, metadata)

    def test_preparation_failure_keeps_active_selection_and_no_partial_output(self):
        key = self.prepare()
        with patch.object(prepare, "collect_all", side_effect=ValueError("Playwright")):
            with self.assertRaisesRegex(ValueError, "Playwright"):
                delivery.prepare_environment(self.root, {}, True, None)
        self.assertEqual(profiles.active(self.root), key)
        self.assertEqual(list(packages.list_packs(self.root)), [key])
        self.assertFalse(list((self.root / ".work/tmp").iterdir()))
        (self.root / ".local/settings.json").write_bytes(b"{")
        self.assertTrue(delivery.status(self.root)["warning"])
        self.cli("env", "reset")
        self.assertEqual(profiles.active(self.root), "system")
