"""Exercise the archive boundary in a throwaway repository, with no build tools."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo, ZIP_STORED

from tools.repository import packages


class PackageTests(unittest.TestCase):
    def setUp(self):
        work = Path(__file__).resolve().parents[2] / ".work"
        work.mkdir(exist_ok=True)
        sandbox = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.parts = {key: self.root / key for key in ("rust", "v8")}
        for folder in self.parts.values():
            folder.mkdir()
            (folder / "许可证").write_bytes(b"same")
        binary = self.parts["rust"] / "compiler"
        binary.write_bytes(b"rust")
        binary.chmod(0o755)
        self.details = {"components": {"rust": {"version": "1"}, "v8": {}}, "target": "local"}
        self.path = self.export()

    def export(self):
        return packages.create(self.root, self.parts, self.details, "测试-1.2")

    def changed(self, *, contents=None, data=None, extra=None, version=1):
        output = self.root / "test.zip"
        with ZipFile(self.path) as src, ZipFile(output, "w") as dst:
            for name in src.namelist():
                buf = src.read(name)
                if name == "manifest.json":
                    buf = json.dumps({**json.loads(buf), "version": version}).encode()
                if name == "contents.json" and contents:
                    index = json.loads(buf)
                    contents(index["rust"])
                    buf = json.dumps(index).encode()
                if name.startswith("objects/") and data is not None:
                    buf = data
                dst.writestr(name, buf)
            if extra:
                dst.writestr(extra, b"")
        return output

    def test_lifecycle(self):
        before = self.path.stat().st_mtime_ns
        self.assertEqual(self.path, self.export())
        self.assertEqual(self.path.stat().st_mtime_ns, before)
        with ZipFile(self.path) as archive:
            self.assertEqual(len([s for s in archive.namelist() if s.startswith("objects/")]), 2)
        digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.assertEqual(digest, packages.import_pack(self.root, self.path, expected=digest))
        self.assertEqual(digest, packages.import_pack(self.root, self.path))
        self.assertEqual({digest: self.details}, packages.list_packs(self.root))
        self.assertEqual(self.details, packages.inspect_pack(self.root, digest, verify=True))
        self.path.unlink()
        deployed = packages.deploy_many(self.root, digest, ["rust", "v8"])
        self.assertEqual(deployed["rust"] / "compiler", packages.deploy(self.root, digest, "rust") / "compiler")
        if os.name != "nt":
            self.assertTrue(os.access(deployed["rust"] / "compiler", os.X_OK))
        (deployed["rust"] / "许可证").write_bytes(b"oops")
        (deployed["rust"] / "extra").write_bytes(b"unexpected")
        self.assertEqual((deployed["v8"] / "许可证").read_bytes(), b"same")
        with self.assertRaisesRegex(ValueError, "rust/extra.*重新获取"):
            packages.deploy(self.root, digest, "rust")
        self.assertEqual((deployed["rust"] / "extra").read_bytes(), b"unexpected")
        packages.refresh_deployment(self.root, digest)
        packages.refresh_deployment(self.root, digest)
        self.assertFalse(deployed["rust"].exists())
        self.assertTrue(packages.deploy(self.root, digest, "v8").exists())
        packages.remove(self.root, digest)
        packages.remove(self.root, digest)
        self.assertFalse(packages.list_packs(self.root))
        with self.assertRaises(ValueError):
            packages.deploy(self.root, digest, "v8")

    def test_reacquire_reports_each_changed_path_without_accepting_or_fixing_it(self):
        key = packages.import_pack(self.root, self.path)
        for name, payload, reason in [
            ("compiler", b"evil", "内容"),
            ("许可证", None, "缺少"),
            (".DS_Store", b"extra", "新增"),
            ("DEPENDENCIES_VALIDATED", b"", "新增"),
        ]:
            with self.subTest(name=name):
                component = packages.deploy(self.root, key, "rust")
                path = component / name
                if payload is None:
                    path.unlink()
                else:
                    path.write_bytes(payload)
                for check in (lambda: packages.deploy(self.root, key, "rust"),
                              lambda: packages.check_snapshot(self.root, key)):
                    with self.assertRaises(ValueError) as failure:
                        check()
                    error = str(failure.exception)
                    self.assertIn(f"rust/{name}", error)
                    self.assertIn(reason, error)
                    self.assertIn("重新获取", error)
                    self.assertIn("重新导入", error)
                    self.assertNotIn("purge", error)
                    self.assertEqual(path.read_bytes() if path.exists() else None, payload)
                self.assertEqual(packages.import_pack(self.root, self.path), key)
                packages.refresh_deployment(self.root, key)
                self.assertFalse(component.exists())
                restored = packages.deploy(self.root, key, "rust")
                self.assertEqual((restored / "compiler").read_bytes(), b"rust")
                self.assertEqual((restored / "许可证").read_bytes(), b"same")
                packages.check_snapshot(self.root, key)

    def test_managed_inputs_cannot_become_sources_lost_on_refresh(self):
        key = packages.import_pack(self.root, self.path)
        backup = self.path.read_bytes()
        deployed = packages.deploy(self.root, key, "rust")
        for folder in (deployed, self.root / ".work/pending", self.root / "resources/packages"):
            source = folder / "keep.zip"
            source.write_bytes(backup)
            with self.subTest(path=source), self.assertRaisesRegex(ValueError, "另存"):
                packages.import_pack(self.root, source)
            self.assertEqual(source.read_bytes(), backup)
        self.assertEqual(self.path.read_bytes(), backup)

    def test_remove_does_not_unlink_an_unrelated_replacement_even_with_the_same_name(self):
        key = packages.import_pack(self.root, self.path)
        deployed = packages.deploy(self.root, key, "rust")
        stored = self.root / "resources/packages" / (key + ".zip")
        stored.write_bytes(b"personal")
        with self.assertRaisesRegex(ValueError, "保留"):
            packages.remove(self.root, key)
        self.assertEqual(stored.read_bytes(), b"personal")
        self.assertEqual((deployed / "compiler").read_bytes(), b"rust")
        self.assertEqual(packages.import_pack(self.root, self.path), key)
        packages.remove(self.root, key)
        self.assertFalse(stored.exists())
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), key)

    def test_remove_keeps_a_package_replaced_during_hashing(self):
        key = packages.import_pack(self.root, self.path)
        stored = self.root / "resources/packages" / (key + ".zip")
        replacement = self.root / "personal.zip"
        replacement.write_bytes(b"personal")
        digest = packages._hash

        def replace_after_read(path):
            result = digest(path)
            replacement.replace(path)
            return result

        with patch.object(packages, "_hash", side_effect=replace_after_read), self.assertRaisesRegex(ValueError, "保留"):
            packages.remove(self.root, key)
        self.assertEqual(stored.read_bytes(), b"personal")

    def test_refresh_does_not_move_a_deployment_with_a_conflicting_owner(self):
        key = packages.import_pack(self.root, self.path)
        component = packages.deploy(self.root, key, "rust")
        (component.parent / ".package.json").write_text(json.dumps({"sha256": "0" * 64}))
        with self.assertRaisesRegex(ValueError, "归属"):
            packages.refresh_deployment(self.root, key)
        self.assertEqual((component / "compiler").read_bytes(), b"rust")

    def test_duplicate_import_and_export_retry_reclaims_held_archives(self):
        key = packages.import_pack(self.root, self.path)
        for operation in (lambda: packages.import_pack(self.root, self.path), self.export):
            with patch.object(packages, "_discard", side_effect=PermissionError("busy")):
                with self.assertRaisesRegex(PermissionError, "重试 pack"):
                    operation()
            operation()
        packages.refresh_deployment(self.root, key)
        packages.remove(self.root, key)
        self.assertEqual([], list((self.root / ".work").rglob("*.zip")))

    @unittest.skipUnless(os.name == "nt", "Windows 暂存文件占用")
    def test_held_archive_retries_only_after_releasing_handle(self):
        key = packages.import_pack(self.root, self.path)
        original = self.path.read_bytes()
        discard = packages._discard
        for name, operation in (("import", lambda: packages.import_pack(self.root, self.path)),
                                ("export", self.export)):
            def hold(folder):
                handle = (folder / (name + ".zip")).open("rb")
                handles.append(handle)
                discard(folder)

            handles = []
            try:
                with patch.object(packages, "_discard", side_effect=hold):
                    with self.assertRaisesRegex(PermissionError, f"重试 pack {name}"):
                        operation()
                with self.assertRaisesRegex(PermissionError, f"重试 pack {name}"):
                    operation()
                self.assertEqual(original, handles[0].read())
            finally:
                for handle in handles:
                    handle.close()
            operation()
            self.assertEqual([], list((self.root / ".work/tmp").iterdir()))
            self.assertEqual(original, self.path.read_bytes())
            self.assertEqual(self.details, packages.inspect_pack(self.root, key, verify=True))

    def test_crashed_stages_recovered_separately_after_restart(self):
        # Process exit bypasses context manager cleanup. No known SHA yet.
        tmp = self.root / ".work/tmp"
        unmarked = tmp / "import-0123456789abcdef"
        unmarked.mkdir()
        unrelated = unmarked / "import.zip"
        unrelated.write_bytes(b"untouched")
        for kind in ("import", "export", "bundle"):
            code = ("import os,sys; from pathlib import Path; from tools.repository import packages\n"
                    "with packages.staging(Path(sys.argv[1]), sys.argv[2]) as folder:\n"
                    "    (folder / (sys.argv[2]+'.zip')).write_bytes(b'partial')\n"
                    "    os._exit(6)")
            result = subprocess.run([sys.executable, "-B", "-c", code, self.root, kind],
                                    cwd=Path(__file__).resolve().parents[2])
            self.assertEqual(result.returncode, 6)
        self.assertEqual(4, len(list(tmp.rglob("*.zip"))))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            packages.import_pack(self.root, self.path, expected="0" * 64)
        self.assertEqual([unrelated], list(tmp.rglob("import.zip")))
        self.assertEqual(3, len(list(tmp.rglob("*.zip"))))
        original = self.path.read_bytes()
        (self.parts["rust"] / "compiler").write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "同名"):
            self.export()
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(2, len(list(tmp.rglob("*.zip"))))
        with packages.staging(self.root, "bundle") as stage:
            self.assertFalse(list(stage.iterdir()))
        self.assertEqual([unrelated], list(tmp.rglob("*.zip")))
        self.assertEqual(b"untouched", unrelated.read_bytes())

    def test_stage_owner_required_even_after_publication(self):
        with patch.object(packages, "_discard", side_effect=PermissionError("busy")):
            with self.assertRaisesRegex(PermissionError, "已发布"):
                packages.import_pack(self.root, self.path)
        key, = packages.list_packs(self.root)
        self.assertEqual(self.details, packages.inspect_pack(self.root, key, verify=True))
        record = self.root / ".work/tmp/.pack-import.json"
        owner = json.loads(record.read_text(encoding="utf-8"))
        folder = record.parent / owner["name"]
        sentinel = folder / "import.zip"
        sentinel.write_bytes(b"untouched")
        for changed in (dict(owner, inode=owner["inode"]+1), dict(owner, name="../secret")):
            record.write_text(json.dumps(changed), encoding="utf-8")
            with self.assertRaises(ValueError):
                packages.import_pack(self.root, self.path)
            self.assertEqual(sentinel.read_bytes(), b"untouched")
        record.write_text(json.dumps(owner), encoding="utf-8")
        unknown = folder / "other"
        unknown.write_bytes(b"private")
        with self.assertRaisesRegex(ValueError, "未知文件"):
            packages.import_pack(self.root, self.path)
        self.assertEqual(unknown.read_bytes(), b"private")
        unknown.unlink()
        self.assertEqual(packages.import_pack(self.root, self.path), key)
        self.assertFalse(folder.exists() or record.exists())

    def test_staged_copy_selected_as_input_must_be_saved_before_retry(self):
        key = packages.import_pack(self.root, self.path)
        with patch.object(packages, "_discard", side_effect=PermissionError("busy")), self.assertRaises(PermissionError):
            packages.import_pack(self.root, self.path)
        staged, = (self.root / ".work/tmp").rglob("import.zip")
        with self.assertRaisesRegex(ValueError, "另存"):
            packages.import_pack(self.root, staged)
        self.assertEqual(self.path.read_bytes(), staged.read_bytes())
        self.assertEqual(key, packages.import_pack(self.root, self.path))
        self.assertFalse(staged.exists())

    def test_bundle_collection_is_reclaimed_on_next_prepare(self):
        tmp = self.root / ".work/tmp"
        with patch.object(packages, "_discard", side_effect=PermissionError("busy")):
            with self.assertRaisesRegex(PermissionError, "重试 env prepare"):
                with packages.staging(self.root, "bundle") as stage:
                    (stage / "collected").write_bytes(b"fixture")
        self.assertEqual(1, len(list(tmp.rglob("collected"))))
        with packages.staging(self.root, "bundle"):
            self.assertFalse(list(tmp.rglob("collected")))
        self.assertFalse(list(tmp.iterdir()))

    @unittest.skipUnless(os.name == "posix", "POSIX 目录权限")
    def test_read_only_component_directory_can_be_refreshed_on_posix(self):
        key = packages.import_pack(self.root, self.path)
        component = packages.deploy(self.root, key, "rust")
        outside = self.root / "other"
        outside.write_bytes(b"outside")
        os.link(outside, component / "hardlink")
        before = outside.stat().st_mode
        component.chmod(0o555)
        try:
            packages.refresh_deployment(self.root, key)
            packages.refresh_deployment(self.root, key)
            self.assertFalse(component.exists())
            self.assertEqual(before, outside.stat().st_mode)
            self.assertEqual(b"outside", outside.read_bytes())
            self.assertTrue(packages.deploy(self.root, key, "rust").is_dir())
            packages.remove(self.root, key)
        finally:
            old = packages._pending(self.root, key)[0] / "old/rust"
            for folder in (component, old):
                if folder.is_dir():
                    folder.chmod(0o755)

    def test_posix_cleanup_adds_owner_write_only_to_directories(self):
        folder = self.root / "retired"
        nested = folder / "nested"
        nested.mkdir(parents=True)
        leaf = nested / "read-only"
        leaf.write_bytes(b"fixture")
        leaf.chmod(0o444)
        nested.chmod(0o555)
        try:
            with patch.object(packages, "os", wraps=os) as platform, patch.object(packages.shutil, "rmtree"):
                platform.name = "posix"
                packages._discard(folder)
            self.assertTrue(nested.stat().st_mode & stat.S_IWUSR)
            self.assertFalse(leaf.stat().st_mode & stat.S_IWUSR)
        finally:
            nested.chmod(0o755)
            leaf.chmod(0o644)

    def test_refresh_retry_reclaims_files_already_moved(self):
        key = packages.import_pack(self.root, self.path)
        packages.deploy(self.root, key, "rust")
        with patch.object(packages, "_discard", side_effect=PermissionError("busy")):
            with self.assertRaises(PermissionError):
                packages.refresh_deployment(self.root, key)
        self.assertFalse(packages.deployment(self.root, key).exists())
        self.assertTrue(list((self.root / ".work").rglob("compiler")))
        # Retry from a different process without in-memory knowledge of the move.
        subprocess.run([sys.executable, "-B", "-c",
                        "import sys; from pathlib import Path; from tools.repository import packages; "
                        "packages.refresh_deployment(Path(sys.argv[1]), sys.argv[2])", self.root, key],
                       cwd=Path(__file__).resolve().parents[2], check=True)
        packages.refresh_deployment(self.root, key)
        self.assertEqual([], list((self.root / ".work").rglob("compiler")))
        self.assertEqual(self.details, packages.inspect_pack(self.root, key, verify=True))

    def test_partial_removal_preserves_original_and_other_owners(self):
        key = packages.import_pack(self.root, self.path)
        packages.deploy(self.root, key, "rust")
        export = self.path.read_bytes()
        (self.parts["rust"] / "compiler").write_bytes(b"other")
        second = packages.import_pack(self.root, packages.create(self.root, self.parts, self.details, "other"))
        other = packages.deploy(self.root, second, "rust") / "compiler"
        user = self.root / ".work/tmp/personal"
        user.write_bytes(b"keep")

        def interrupted(folder):
            (folder / ".package.json").unlink(missing_ok=True)
            (folder / "rust/许可证").unlink()
            raise PermissionError("busy")

        with patch.object(packages, "_discard", side_effect=interrupted), self.assertRaises(PermissionError):
            packages.remove(self.root, key)
        self.assertEqual(self.details, packages.inspect_pack(self.root, key, verify=True))
        slot, owner = packages._pending(self.root, key)
        self.assertTrue((slot / "old/rust/compiler").is_file())
        packages.remove(self.root, key)
        self.assertFalse(slot.exists() or owner.exists())
        self.assertNotIn(key, packages.list_packs(self.root))
        self.assertEqual(self.path.read_bytes(), export)
        self.assertEqual(other.read_bytes(), b"other")
        self.assertEqual(user.read_bytes(), b"keep")

    def test_damaged_component_stops_until_refresh_then_publish_can_be_retried(self):
        key = packages.import_pack(self.root, self.path)
        binary = packages.deploy(self.root, key, "rust") / "compiler"
        binary.write_bytes(b"stale")
        with patch.object(packages, "_unpack", side_effect=AssertionError("automatic repair")):
            with self.assertRaisesRegex(ValueError, "rust/compiler.*重新获取"):
                packages.deploy(self.root, key, "rust")
        self.assertEqual(binary.read_bytes(), b"stale")
        packages.refresh_deployment(self.root, key)
        with patch.object(packages, "_move", side_effect=PermissionError("publish")), self.assertRaises(PermissionError):
            packages.deploy(self.root, key, "rust")
        self.assertFalse(binary.exists())
        slot, owner = packages._pending(self.root, key)
        self.assertFalse(slot.exists() or owner.exists())
        packages.deploy(self.root, key, "rust")
        self.assertEqual(binary.read_bytes(), b"rust")

    def test_unowned_recovery_path_and_wrong_digest_block_cleanup(self):
        key = packages.import_pack(self.root, self.path)
        slot, marker = packages._pending(self.root, key, create=True)
        slot.mkdir()
        for owner in (None, {"sha256": key[:20] + "f" * 44, "component": None}):
            if owner:
                marker.write_text(json.dumps(owner))
            with self.assertRaisesRegex(ValueError, "归属"):
                packages.remove(self.root, key)
            self.assertTrue(slot.is_dir())
            self.assertEqual(self.details, packages.inspect_pack(self.root, key, verify=True))

    def test_moved_ownership_marker_must_not_contradict_pending_record(self):
        key = packages.import_pack(self.root, self.path)
        packages.deploy(self.root, key, "rust")
        with patch.object(packages, "_discard", side_effect=PermissionError("busy")), self.assertRaises(PermissionError):
            packages.refresh_deployment(self.root, key)
        slot, record = packages._pending(self.root, key)
        marker = slot / "old/.package.json"
        marker.write_text(json.dumps({"sha256": "0" * 64}))
        with self.assertRaisesRegex(ValueError, "归属"):
            packages.refresh_deployment(self.root, key)
        self.assertEqual(b"rust", (slot / "old/rust/compiler").read_bytes())
        # The marker itself may already have been removed in a partial refresh.
        marker.unlink()
        packages.refresh_deployment(self.root, key)
        self.assertFalse(slot.exists() or record.exists())

    def test_pending_slot_must_have_been_created_by_this_exchange(self):
        key = packages.import_pack(self.root, self.path)
        packages.deploy(self.root, key, "rust")
        slot, record = packages._pending(self.root, key)
        save = packages.save_json
        other = slot / "old/external"

        def conflict(path, value):
            save(path, value)
            other.parent.mkdir(parents=True)
            other.write_bytes(b"other")

        with patch.object(packages, "save_json", side_effect=conflict), self.assertRaises(FileExistsError):
            packages.refresh_deployment(self.root, key)
        with self.assertRaisesRegex(ValueError, "归属"):
            packages.refresh_deployment(self.root, key)
        self.assertFalse(record.exists())
        self.assertEqual(b"other", other.read_bytes())

    def test_short_lock_and_abandoned_staging_are_recoverable(self):
        key = packages.import_pack(self.root, self.path)
        base = packages.deployment(self.root, key, create=True)
        slot, marker = packages._pending(self.root, key, create=True)
        marker.write_text(json.dumps({"sha256": key, "component": "rust"}))
        (slot / "new").mkdir(parents=True)
        (slot / "new/partial").write_bytes(b"incomplete")
        replace = os.replace
        busy = PermissionError("busy")
        busy.winerror = 32
        blocked = []

        def brief_lock(src, dst):
            if dst == base / "rust" and not blocked:
                blocked.append(True)
                raise busy
            return replace(src, dst)

        with patch.object(os, "replace", side_effect=brief_lock):
            result = packages.deploy(self.root, key, "rust")
        self.assertTrue(blocked)
        self.assertEqual((result / "compiler").read_bytes(), b"rust")
        self.assertFalse(slot.exists() or marker.exists())

    def test_marker_failure_never_publishes_or_adopts_an_unmarked_folder(self):
        key = packages.import_pack(self.root, self.path)
        with patch.object(packages, "save_json", side_effect=PermissionError("marker")), self.assertRaises(PermissionError):
            packages.deploy(self.root, key, "rust")
        base = packages.deployment(self.root, key)
        self.assertFalse(base.exists())
        base.mkdir()
        with self.assertRaisesRegex(ValueError, "归属"):
            packages.deploy(self.root, key, "rust")
        self.assertFalse(list(base.iterdir()))
        base.rmdir()
        self.assertTrue(packages.deploy(self.root, key, "rust").exists())

    def test_partial_preflight_keeps_damaged_material_separate(self):
        key = packages.import_pack(self.root, self.path)
        compiler = packages.deploy(self.root, key, "rust") / "compiler"
        compiler.write_bytes(b"damaged")
        problems = {}
        paths = packages.deploy_many(self.root, key, ["rust", "v8"], problems=problems)
        self.assertEqual(list(problems), ["rust"])
        self.assertEqual(list(paths), ["v8"])
        self.assertEqual(compiler.read_bytes(), b"damaged")
        with self.assertRaisesRegex(ValueError, "展开文件"):
            packages.deploy_many(self.root, key, ["rust", "v8"])

    def test_broken_original_cannot_be_used_even_with_deployment_and_can_be_repaired(self):
        digest = packages.import_pack(self.root, self.path)
        packages.deploy(self.root, digest, "v8")
        original = self.root / "resources" / "packages" / (digest + ".zip")
        original.write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            packages.deploy(self.root, digest, "v8")
        self.assertEqual(digest, packages.import_pack(self.root, self.path))
        self.assertEqual(self.details, packages.inspect_pack(self.root, digest, verify=True))

    def test_no_replacing_exports_or_accepting_unknown_input(self):
        old = self.path.read_bytes()
        (self.parts["rust"] / "compiler").write_bytes(b"new")
        with self.assertRaises(ValueError):
            self.export()
        self.assertEqual(old, self.path.read_bytes())
        with self.assertRaises(ValueError):
            packages.create(self.root, self.parts, {"components": {}}, "missing")
        with self.assertRaises(ValueError):
            packages.import_pack(self.root, self.path, expected="0" * 64)
        for name in ("../file", "C:my", "NUL.log", "full.", "a\\b", "."):
            with self.subTest(name=name), self.assertRaises(ValueError):
                packages.create(self.root, self.parts, self.details, name)
        with self.assertRaises(ValueError):
            packages.remove(self.root, "../../outside")
        self.assertFalse(packages.list_packs(self.root))

    def test_invalid_archives_never_published(self):
        for args in ({"data": b"evil"}, {"extra": "../file"}, {"version": 2}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                packages.import_pack(self.root, self.changed(**args))
        for name in ("../x", "/", "a//b", "a/./b", "CON .js", "NUL.exe", "COM¹.txt", "C:\\b",
                     "a:b", "driver.", "driver ", "a\0b", "compiler/x", "Compiler", "compiler/X/y"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                packages.import_pack(self.root, self.changed(contents=lambda i: i.update({name: i["compiler"]})))
        self.assertFalse(packages.list_packs(self.root))

    def test_runtime_data_cannot_enter_an_archive_or_be_deleted_from_a_deployment(self):
        key = packages.import_pack(self.root, self.path)
        deployed = packages.deploy(self.root, key, "rust")
        source = self.parts["rust"] / "nested/Data/OBJECTS/item"
        private = deployed / "nested/Data/OBJECTS/item"
        for path in (source, private):
            path.parent.mkdir(parents=True)
            path.write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "运行数据"):
            packages.create(self.root, self.parts, self.details, "blocked")
        self.assertFalse((self.path.parent / "blocked.zip").exists())
        for op in (lambda: packages.deploy(self.root, key, "rust"), lambda: packages.refresh_deployment(self.root, key)):
            with self.assertRaisesRegex(ValueError, "运行数据"):
                op()
        self.assertEqual(source.read_bytes(), b"keep")
        self.assertEqual(private.read_bytes(), b"keep")

    def test_import_rejects_protected_directories_but_allows_similarly_named_files(self):
        for sub in ("state", "Objects", "STAGING", "backups"):
            name = f"kit/DATA/{sub}/example"
            archive = self.changed(contents=lambda i: i.update({name: i["compiler"]}))
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "运行数据"):
                packages.import_pack(self.root, archive)
        self.assertFalse(packages.list_packs(self.root))
        archive = self.changed(contents=lambda i: i.update({"data/objects": i["compiler"],
                                                           "data/examples/state/ok": i["compiler"]}))
        key = packages.import_pack(self.root, archive)
        dest = packages.deploy(self.root, key, "rust")
        self.assertEqual((dest / "data/objects").read_bytes(), b"rust")
        packages.refresh_deployment(self.root, key)

    def test_resource_limits(self):
        with patch.object(packages, "MAX_BYTES", 10):
            with self.assertRaises(ValueError):
                packages.import_pack(self.root, self.path)
        self.assertFalse(packages.list_packs(self.root))

    def test_zip_links_and_duplicate_entries_rejected(self):
        path = self.root / "bad.zip"
        with ZipFile(self.path) as src, ZipFile(path, "w") as dst:
            for name in src.namelist():
                item = ZipInfo(name)
                item.external_attr = (stat.S_IFLNK | 0o777) << 16
                dst.writestr(item, src.read(name))
        with self.assertRaises(ValueError):
            packages.import_pack(self.root, path)
        with self.assertWarns(UserWarning), ZipFile(self.path, "a") as archive:
            archive.writestr("manifest.json", archive.read("manifest.json"))
        with self.assertRaises(ValueError):
            packages.import_pack(self.root, self.path)
        self.assertFalse(packages.list_packs(self.root))

    def test_large_precompressed_asset_and_interrupted_deployment(self):
        payload = b"archive" * 200000
        (self.parts["v8"] / "library.gz").write_bytes(payload)
        path = packages.create(self.root, self.parts, self.details, "large")
        digest = packages.import_pack(self.root, path)
        with ZipFile(path) as archive:
            obj = archive.getinfo("objects/" + hashlib.sha256(payload).hexdigest())
            self.assertEqual(obj.compress_type, ZIP_STORED)
        dest = packages.deploy(self.root, digest, "v8") / "library.gz"
        self.assertEqual(dest.read_bytes(), payload)
        packages.refresh_deployment(self.root, digest)
        with patch.object(packages, "_unpack", side_effect=OSError("interruption")):
            with self.assertRaises(OSError):
                packages.deploy(self.root, digest, "v8")
        self.assertFalse(dest.exists())
        self.assertFalse(list((self.root / ".work" / "tmp").iterdir()))
        packages.deploy(self.root, digest, "v8")
        self.assertEqual(dest.read_bytes(), payload)

    def test_protected_paths(self):
        secret = self.root / "secret"
        secret.write_bytes(b"never touch")
        try:
            (self.parts["rust"] / "evil").symlink_to(secret)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("此 Windows 账号无创建符号链接权限")
            raise
        with self.assertRaises(ValueError):
            self.export()
        digest = packages.import_pack(self.root, self.path)
        target = packages.deploy(self.root, digest, "rust")
        (target / "compiler").unlink()
        (target / "compiler").symlink_to(secret)
        with self.assertRaises(ValueError):
            packages.refresh_deployment(self.root, digest)
        with self.assertRaises(ValueError):
            packages.deploy(self.root, digest, "rust")
        self.assertEqual(secret.read_bytes(), b"never touch")
        other = self.root / "other"
        (other / ".work").mkdir(parents=True)
        (other / ".work/environments").symlink_to(self.root / ".work/environments", target_is_directory=True)
        with self.assertRaises(ValueError):
            packages.refresh_deployment(other, digest)
        self.assertEqual(secret.read_bytes(), b"never touch")

    @unittest.skipUnless(os.name == "nt", "Windows 目录联接")
    def test_junction_cannot_redirect_deployment_or_refresh(self):
        digest = packages.import_pack(self.root, self.path)
        # Deploy outside the checkout from the start. Moving a just-written
        # directory can fail while a Windows indexer still holds a handle.
        other = self.root / "other"
        other.mkdir()
        packages.import_pack(other, self.path)
        rust = packages.deploy(other, digest, "rust")
        base = self.root / ".work/environments"
        cmd = Path(os.environ["SystemRoot"]) / "System32/cmd.exe"
        subprocess.run([cmd, "/d", "/c", "mklink", "/j", r".work\environments", r"other\.work\environments"],
                       cwd=self.root, capture_output=True, check=True)
        self.assertTrue(base.samefile(other / ".work/environments"))
        with self.assertRaisesRegex(ValueError, "重解析点"):
            packages.refresh_deployment(self.root, digest)
        with self.assertRaisesRegex(ValueError, "重解析点"):
            packages.deploy(self.root, digest, "rust")
        self.assertEqual((rust / "compiler").read_bytes(), b"rust")

    def test_short_paths_check_full_ownership_and_leave_unmarked_legacy_directories(self):
        key = packages.import_pack(self.root, self.path)
        deployed = packages.deploy(self.root, key, "rust")
        prefix = deployed.parent.name
        self.assertLess(len(prefix), len(key))
        conflict = prefix + ("0" if key[-1] != "0" else "1") * (len(key) - len(prefix))
        with self.assertRaisesRegex(ValueError, "归属"):
            packages.deployment(self.root, conflict, create=True)
        with self.assertRaisesRegex(ValueError, "归属"):
            packages.refresh_deployment(self.root, conflict)
        self.assertEqual((deployed / "compiler").read_bytes(), b"rust")
        old = self.root / ".work/environments" / key
        old.mkdir()
        (old / "personal").write_bytes(b"keep")
        packages.refresh_deployment(self.root, key)
        self.assertFalse(deployed.exists())
        self.assertEqual((old / "personal").read_bytes(), b"keep")

    @unittest.skipUnless(os.name == "nt", "Windows 文件占用和只读属性")
    def test_handle_held_after_move_blocks_remove_until_release(self):
        key = packages.import_pack(self.root, self.path)
        packages.deploy(self.root, key, "rust")
        discard = packages._discard

        def hold_handle(folder):
            with (folder / "rust/compiler").open("rb"):
                discard(folder)

        with patch.object(packages, "_discard", side_effect=hold_handle), self.assertRaises(PermissionError):
            packages.remove(self.root, key)
        self.assertEqual(self.details, packages.inspect_pack(self.root, key, verify=True))
        self.assertFalse(packages.deployment(self.root, key).exists())
        packages.remove(self.root, key)
        self.assertFalse(list((self.root / ".work").rglob("compiler")))
        self.assertTrue(self.path.exists())
        self.assertFalse(packages.list_packs(self.root))

    @unittest.skipUnless(os.name == "nt", "Windows 文件占用和只读属性")
    def test_busy_deployment_can_be_retried_and_read_only_files_refreshed(self):
        digest = packages.import_pack(self.root, self.path)
        binary = packages.deploy(self.root, digest, "rust") / "compiler"
        binary.write_bytes(b"bad")
        with binary.open("rb"), self.assertRaisesRegex(ValueError, "rust/compiler.*重新获取"):
            packages.deploy(self.root, digest, "rust")
        self.assertEqual(binary.read_bytes(), b"bad")
        packages.refresh_deployment(self.root, digest)
        packages.deploy(self.root, digest, "rust")
        self.assertEqual(binary.read_bytes(), b"rust")
        binary.chmod(stat.S_IREAD)
        binary.parent.chmod(stat.S_IREAD)
        packages.refresh_deployment(self.root, digest)
        self.assertFalse(binary.exists())
        self.assertEqual(packages.inspect_pack(self.root, digest, verify=True), self.details)

    def test_never_clear_read_only_flag_on_an_external_hard_link(self):
        digest = packages.import_pack(self.root, self.path)
        binary = packages.deploy(self.root, digest, "rust") / "compiler"
        external = self.root / "external"
        external.write_bytes(b"private")
        binary.unlink()
        os.link(external, binary)
        external.chmod(stat.S_IREAD)
        with self.assertRaisesRegex(ValueError, "硬链接"):
            packages.deploy(self.root, digest, "rust")
        with self.assertRaisesRegex(ValueError, "硬链接"):
            packages.refresh_deployment(self.root, digest)
        self.assertEqual(external.read_bytes(), b"private")
        self.assertFalse(external.stat().st_mode & stat.S_IWRITE)
