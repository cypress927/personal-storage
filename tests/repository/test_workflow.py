"""Exercise actual CLI boundaries in a tiny copy, no global toolchain or network."""
import hashlib
import os
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import repo
from tools.repository import audit, delivery, packages, profiles, reports, prepare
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

    def full(self, code=0, change=None, proof=None, replay=False):
        def compile_action(args):
            profile = profiles.read(self.root)
            self.assertEqual((args.ui, args.real, args.offline, args.jobs), (True, "all", True, 3))
            packages.deploy_many(self.root, profile["name"], profiles.available_components())
            if change:
                change()
            args.module_results = [dict(id=m.id, status="passed") for m in repo.suites.preset(True, "all", True)]
            versions = dict(target=profiles.target(), browser_session="browser-" + "a"*16,
                            bindings=["private"], suite_session="suite-abc")
            reports.record(self.root, args, {}, profile, versions, code)
            return code

        def observe(root, scratch, command, summary):
            self.assertEqual(Path(command[-1]), scratch)
            with patch.object(sys, "argv", ["-c", command[-1]]), patch.dict(os.environ):
                result = audit.worker()
            if replay:
                path = scratch / "result.json"
                old = json.loads(path.read_text(encoding="utf-8"))
                old["audit"]["id"] = "0" * 32
                path.write_text(json.dumps(old), encoding="utf-8")
            summary.update(status="passed", controls=1, covered=sorted(backend.required()), missing=[])
            summary.update(proof or {})
            return result

        args = repo.parse(["test", "--full", "--jobs", "3"])
        _, backend = audit.backend()
        with patch.object(reports, "host_info", return_value={"target": profiles.target()}), \
                patch.object(repo, "ROOT", self.root), patch.object(repo, "WORK", self.root / ".work"), \
                patch.object(repo, "compile_action", side_effect=compile_action), \
                patch.object(backend, "run", side_effect=observe):
            return delivery.full_test(self.root, args)

    def test_full_rejects_failed_or_incomplete_audit_even_if_all_modules_passed(self):
        self.prepare()
        self.assertEqual(self.full(), 0)
        for proof in (dict(status="not_run"), dict(status="failed"), dict(controls=0), dict(covered=[]),
                      dict(missing=["未观察到"]), dict(method="unrelated")):
            with self.subTest(proof=proof), self.assertRaisesRegex(ValueError, "读取审计"):
                self.full(proof=proof)
            result = reports.latest(self.root, profiles.FULL)
            self.assertNotEqual(result["status"], 0)
            self.assertNotEqual(result["audit"]["status"], "passed")
            self.assertTrue(all(row["status"] == "passed" for row in result["modules"]))
            self.assertFalse(delivery.status(self.root)["canExport"])
            self.assertFalse(set(result) & {"bindings", "suite_session", "browser_session"})
            self.assertFalse(list((self.root / ".work/tmp").iterdir()))
        with self.assertRaisesRegex(ValueError, "本次全面测试"):
            self.full(replay=True)
        self.assertFalse(delivery.status(self.root)["canExport"])

    def test_audit_start_failure_revokes_old_pass_and_keeps_diagnostic(self):
        self.prepare()
        self.full()
        _, observer = audit.backend()
        with patch.object(observer, "run", side_effect=ValueError("缺少工具")), self.assertRaisesRegex(ValueError, "缺少工具"):
            delivery.full_test(self.root, repo.parse(["test", "--full"]))
        self.assertEqual(reports.latest(self.root)["audit"]["status"], "failed")
        self.assertFalse(delivery.status(self.root)["canExport"])
        self.assertFalse(list((self.root / ".work/tmp").iterdir()))
        self.assertEqual(self.full(130), 130)
        self.assertEqual(reports.latest(self.root)["status"], 130)
        self.assertFalse(delivery.status(self.root)["canExport"])
        self.assertEqual(self.full(), 0)

    def test_export_checks_current_audit_again(self):
        key = self.prepare()
        self.full()
        record = profiles.current(self.root)["qualification"]
        self.assertEqual(record.pop("audit")["status"], "passed")
        profiles.qualify(self.root, key, record)
        self.assertFalse(delivery.status(self.root)["canExport"])
        with self.assertRaisesRegex(ValueError, "读取审计"):
            delivery.export(self.root, "legacy")

    def test_no_partial_export_or_mixing_or_local_qualification_from_import(self):
        key = self.prepare()
        original = self.root / "resources/packages" / (key + ".zip")
        self.assertFalse((self.root / "resources/exports").exists())
        for args in (["env", "save", "mix", "--set", "rust=system"],
                     ["env", "use", key], ["env", "reset"], ["clean-cache"],
                     ["pack", "purge", key, "--yes"], ["pack", "remove", key, "--yes"],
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
            proof = json.loads(archive.read("validation.json"))["audit"]
            self.assertEqual(proof["status"], "passed")
            self.assertNotIn(str(self.root), archive.read("validation.json").decode())
        self.cli("pack", "import", str(dest), "--sha256", "0" * 64, success=False)
        self.assertEqual(profiles.active(self.root), key)
        self.assertTrue(delivery.status(self.root)["canExport"])
        for attempt in range(2):
            self.cli("pack", "import", str(dest), "--sha256", checksum)
            selected = profiles.read(self.root)
            self.assertEqual(set(selected["sources"].values()), {checksum})
            self.assertEqual(selected["network"], "offline")
            state = delivery.status(self.root)
            self.assertEqual((state["kind"], state["name"]), ("imported", "distribution.zip"))
            self.assertEqual(state["files"], ["resources/exports/distribution.zip"])
            self.assertFalse(state["canExport"])
            self.assertFalse(original.exists())
            self.assertFalse(packages.deployment(self.root, checksum).exists())
            file = packages.deploy(self.root, checksum, "rust") / "input"
            self.assertEqual(file.read_bytes(), b"rust1")
            if attempt == 0:
                file.write_bytes(b"corrupt")
        self.cli("pack", "export", "repack", success=False)
        self.assertEqual(self.full(), 0)
        self.assertFalse(delivery.status(self.root)["canExport"])
        self.cli("pack", "export", "repack", success=False)
        self.prepare()
        self.assertEqual(delivery.status(self.root)["kind"], "local")
        self.assertFalse(delivery.status(self.root)["canExport"])
        self.assertNotIn(checksum, packages.list_packs(self.root))
        self.assertEqual(hashlib.sha256(dest.read_bytes()).hexdigest(), checksum)

    def test_reacquisition_preserves_legacy_zip_and_requires_fresh_full_test(self):
        key = self.prepare()
        profiles.activate(self.root, key)  # No ownership record from an earlier version.
        self.assertEqual(self.full(), 0)
        self.assertEqual(self.prepare(), key)
        self.assertFalse(delivery.status(self.root)["canExport"])
        self.prepare("new")
        self.assertIn(key, packages.list_packs(self.root))

    def test_failed_activation_preserves_selection_and_pass_without_orphan_archives(self):
        key = self.prepare()
        self.full()
        previous = profiles.current(self.root)
        for revision in ("1", "2"):
            with patch.object(profiles, "activate", side_effect=PermissionError("busy")):
                with self.assertRaisesRegex(PermissionError, "busy"):
                    self.prepare(revision)
            self.assertEqual(profiles.current(self.root), previous)
            self.assertTrue(delivery.status(self.root)["canExport"])
            self.assertEqual(list(packages.list_packs(self.root)), [key])
        self.prepare("2")
        self.assertFalse(delivery.status(self.root)["canExport"])
        final = self.prepare("3")
        self.assertEqual(list(packages.list_packs(self.root)), [final])

    def test_only_successful_full_test_qualifies_exact_source_and_environment(self):
        key = self.prepare()
        self.assertEqual(self.full(), 0)
        another = self.prepare("2")
        self.assertNotEqual(key, another)
        self.assertFalse(delivery.status(self.root)["canExport"])
        self.assertEqual(self.full(), 0)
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
        with self.assertRaises(KeyboardInterrupt), patch.object(audit, "execute", side_effect=KeyboardInterrupt):
            delivery.full_test(self.root, repo.parse(["test", "--full"]))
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
        with self.assertRaisesRegex(ValueError, "rust.*input.*重新获取"):
            delivery.export(self.root, "release")
        self.assertEqual(self.prepare(), key)
        self.assertFalse(file.exists())
        self.assertFalse(delivery.status(self.root)["canExport"])
        self.full()
        original = delivery.export(self.root, "release")
        with self.assertRaisesRegex(ValueError, "展开文件"):
            self.full(change=lambda: file.write_bytes(b"broken"))
        self.assertEqual(reports.latest(self.root, profiles.FULL)["status"], 1)
        self.assertFalse(delivery.status(self.root)["canExport"])
        self.assertEqual(self.prepare(), key)
        self.full()
        with self.assertRaisesRegex(ValueError, "同名"):
            delivery.export(self.root, "release")
        self.assertTrue(original.is_file())
        (self.root / "Cargo.lock").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Cargo.lock"):
            delivery.export(self.root, "changed")
        self.assertIn("Cargo.lock", self.cli("pack", "import", str(original), success=False))
        self.assertEqual(profiles.active(self.root), key)
        self.prepare()
        self.assertEqual(delivery.status(self.root)["kind"], "local")

    def test_mismatched_platform_missing_component_and_swapped_evidence(self):
        key = self.prepare()
        self.full()
        first = delivery.export(self.root, "first")
        metadata = packages.inspect_pack(self.root, key)
        self.prepare("other")
        self.full()
        other = delivery.export(self.root, "other")
        bad = self.root / "bad.zip"
        with zipfile.ZipFile(first) as source, zipfile.ZipFile(other) as second, zipfile.ZipFile(bad, "w") as out:
            for name in source.namelist():
                out.writestr(name, (second if name == "validation.json" else source).read(name))
        self.assertIn("材料不一致", self.cli("pack", "import", str(bad), success=False))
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
        self.assertEqual(delivery.status(self.root)["kind"], "invalid")
        self.prepare()
        self.assertEqual(delivery.status(self.root)["kind"], "local")
