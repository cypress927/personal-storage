"""Exercise the archive boundary in a throwaway repository, with no build tools."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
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
