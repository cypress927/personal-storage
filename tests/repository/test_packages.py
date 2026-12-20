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
        self.assertEqual((packages.deploy(self.root, digest, "rust") / "许可证").read_bytes(), b"same")
        self.assertFalse((deployed["rust"] / "extra").exists())
        packages.purge(self.root, digest)
        packages.purge(self.root, digest)
        self.assertFalse(deployed["rust"].exists())
        self.assertTrue(packages.deploy(self.root, digest, "v8").exists())
        packages.remove(self.root, digest)
        packages.remove(self.root, digest)
        self.assertFalse(packages.list_packs(self.root))
        with self.assertRaises(ValueError):
            packages.deploy(self.root, digest, "v8")

    def test_purge_retry_reclaims_files_already_moved(self):
        key = packages.import_pack(self.root, self.path)
        packages.deploy(self.root, key, "rust")
        with patch.object(packages, "_discard", side_effect=PermissionError("busy")):
            with self.assertRaises(PermissionError):
                packages.purge(self.root, key)
        self.assertFalse(packages.deployment(self.root, key).exists())
        self.assertTrue(list((self.root / ".work").rglob("compiler")))
        # Retry from a different process without in-memory knowledge of the move.
        subprocess.run([sys.executable, "-B", "-c",
                        "import sys; from pathlib import Path; from tools.repository import packages; "
                        "packages.purge(Path(sys.argv[1]), sys.argv[2])", self.root, key],
                       cwd=Path(__file__).resolve().parents[2], check=True)
        packages.purge(self.root, key)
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

    def test_repair_rolls_back_until_published_then_reclaims_only_old_files(self):
        key = packages.import_pack(self.root, self.path)
        binary = packages.deploy(self.root, key, "rust") / "compiler"
        binary.write_bytes(b"stale")
        replace = os.replace

        def block_publish(src, dst):
            if src.name == "new" and dst == binary.parent:
                raise PermissionError("publish")
            return replace(src, dst)

        with patch.object(os, "replace", side_effect=block_publish), self.assertRaises(PermissionError):
            packages.deploy(self.root, key, "rust")
        self.assertEqual(binary.read_bytes(), b"stale")
        with patch.object(packages, "_discard", side_effect=PermissionError("busy")), self.assertRaises(PermissionError):
            packages.deploy(self.root, key, "rust")
        self.assertEqual(binary.read_bytes(), b"rust")
        slot, owner = packages._pending(self.root, key)
        self.assertEqual((slot / "old/compiler").read_bytes(), b"stale")
        with patch.object(packages, "_unpack", side_effect=AssertionError("already repaired")):
            packages.deploy(self.root, key, "rust")
        self.assertFalse(slot.exists() or owner.exists())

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
            packages.purge(self.root, key)
        slot, record = packages._pending(self.root, key)
        marker = slot / "old/.package.json"
        marker.write_text(json.dumps({"sha256": "0" * 64}))
        with self.assertRaisesRegex(ValueError, "归属"):
            packages.purge(self.root, key)
        self.assertEqual(b"rust", (slot / "old/rust/compiler").read_bytes())
        # The marker itself may already have been removed in a partial purge.
        marker.unlink()
        packages.purge(self.root, key)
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
            packages.purge(self.root, key)
        with self.assertRaisesRegex(ValueError, "归属"):
            packages.purge(self.root, key)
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

    @unittest.skipUnless(os.name == "nt", "Windows 短部署路径")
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

    def test_large_precompressed_asset_and_interrupted_repair(self):
        payload = b"archive" * 200000
        (self.parts["v8"] / "library.gz").write_bytes(payload)
        path = packages.create(self.root, self.parts, self.details, "large")
        digest = packages.import_pack(self.root, path)
        with ZipFile(path) as archive:
            obj = archive.getinfo("objects/" + hashlib.sha256(payload).hexdigest())
            self.assertEqual(obj.compress_type, ZIP_STORED)
        dest = packages.deploy(self.root, digest, "v8") / "library.gz"
        self.assertEqual(dest.read_bytes(), payload)
        dest.write_bytes(b"stale")
        with patch.object(packages, "_unpack", side_effect=OSError("interruption")):
            with self.assertRaises(OSError):
                packages.deploy(self.root, digest, "v8")
        self.assertEqual(dest.read_bytes(), b"stale")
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
            packages.purge(self.root, digest)
        with self.assertRaises(ValueError):
            packages.deploy(self.root, digest, "rust")
        self.assertEqual(secret.read_bytes(), b"never touch")
        other = self.root / "other"
        (other / ".work").mkdir(parents=True)
        (other / ".work/environments").symlink_to(self.root / ".work/environments", target_is_directory=True)
        with self.assertRaises(ValueError):
            packages.purge(other, digest)
        self.assertEqual(secret.read_bytes(), b"never touch")

    @unittest.skipUnless(os.name == "nt", "Windows 目录联接")
    def test_junction_cannot_redirect_deployment_or_purge(self):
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
            packages.purge(self.root, digest)
        with self.assertRaisesRegex(ValueError, "重解析点"):
            packages.deploy(self.root, digest, "rust")
        self.assertEqual((rust / "compiler").read_bytes(), b"rust")

    @unittest.skipUnless(os.name == "nt", "Windows 短部署路径")
    def test_short_paths_still_check_full_ownership_and_purge_legacy_deployments(self):
        key = packages.import_pack(self.root, self.path)
        deployed = packages.deploy(self.root, key, "rust")
        prefix = deployed.parent.name
        self.assertLess(len(prefix), len(key))
        conflict = prefix + ("0" if key[-1] != "0" else "1") * (len(key) - len(prefix))
        with self.assertRaisesRegex(ValueError, "归属"):
            packages.deployment(self.root, conflict, create=True)
        with self.assertRaisesRegex(ValueError, "归属"):
            packages.purge(self.root, conflict)
        self.assertEqual((deployed / "compiler").read_bytes(), b"rust")
        old = self.root / ".work/environments" / key
        old.mkdir()
        packages.purge(self.root, key)
        self.assertFalse(old.exists() or deployed.exists())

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
    def test_busy_deployment_can_be_retried_and_read_only_files_purged(self):
        digest = packages.import_pack(self.root, self.path)
        binary = packages.deploy(self.root, digest, "rust") / "compiler"
        binary.write_bytes(b"bad")
        with binary.open("rb"), self.assertRaises(PermissionError):
            packages.deploy(self.root, digest, "rust")
        self.assertEqual(binary.read_bytes(), b"bad")
        packages.deploy(self.root, digest, "rust")
        self.assertEqual(binary.read_bytes(), b"rust")
        binary.chmod(stat.S_IREAD)
        binary.parent.chmod(stat.S_IREAD)
        packages.purge(self.root, digest)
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
            packages.purge(self.root, digest)
        self.assertEqual(external.read_bytes(), b"private")
        self.assertFalse(external.stat().st_mode & stat.S_IWRITE)
