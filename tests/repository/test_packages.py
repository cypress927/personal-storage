"""Exercise the archive boundary in a throwaway repository, with no build tools."""
import hashlib
import json
import os
from pathlib import Path
import stat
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

    @unittest.skipIf(os.name == "nt", "Creating symlinks requires special Windows privileges")
    def test_protected_paths(self):
        secret = self.root / "secret"
        secret.write_bytes(b"never touch")
        (self.parts["rust"] / "evil").symlink_to(secret)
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
        (self.root / ".work" / "environments").rename(self.root / "outside")
        (self.root / ".work" / "environments").symlink_to(self.root / "outside", target_is_directory=True)
        with self.assertRaises(ValueError):
            packages.purge(self.root, digest)
        self.assertEqual(secret.read_bytes(), b"never touch")
