"""Exercise collection and real ZIP contents without Visual Studio."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools.repository import packages, windows_msvc as msvc, windows_sdk
from tools.repository.paths import directory


ROOT = Path(__file__).resolve().parents[2]
PE = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0\x64\x86"


def write(path, contents=b"file"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(contents)
    return path


class MsvcCollectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=directory(ROOT, ".work", create=True))
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dest = self.root / "msvc"
        self.dest.mkdir()
        self.vs = self.root / "生成工具 x64"
        self.vc = self.vs / "VC/Tools/MSVC/14.52.37025"
        self.tools = self.vc / msvc.BIN
        self.toolset(self.vc)

    @staticmethod
    def toolset(vc):
        for name in (*windows_sdk.VC_FILES, *msvc.REQUIRED):
            write(vc / name, PE)
        for name in ("clui.dll", "linkui.dll", "cvtresui.dll"):
            write(vc / msvc.BIN / "2052" / name, PE)

    def test_local_files_are_absent_from_stage_index_and_zip(self):
        extras = ("include/local-settings.ini", "include/private.h", "include/personal",
                  "include/nested/example.hpp", "lib/x64/example.lib", "lib/x64/log.txt",
                  f"{msvc.BIN}/extra.dll", f"{msvc.BIN}/build.log", f"{msvc.BIN}/2052/manual.pdf")
        for name in extras:
            write(self.vc / name, name.encode())
        info = msvc.collect(self.dest, self.vc, {})
        vc = msvc.verify_package(self.dest, info)
        archive = packages.create(self.root, {"msvc": self.dest}, {
            "target": "x86_64-pc-windows-msvc", "components": {"msvc": info}}, "msvc")
        with zipfile.ZipFile(archive) as bundle:
            contents = json.loads(bundle.read("contents.json"))["msvc"]
            for name in extras:
                with self.subTest(name=name):
                    self.assertFalse((vc / name).exists())
                    self.assertNotIn((vc / name).relative_to(self.dest).as_posix(), contents)
                    self.assertNotIn("objects/" + hashlib.sha256(name.encode()).hexdigest(), bundle.namelist())
                    self.assertEqual((self.vc / name).read_bytes(), name.encode())

    def test_collection_is_limited_to_x64_and_notices(self):
        for name in ("include/cstddef", "lib/x64/msvcrt.lib"):
            write(self.vc / name)
        for name in ("lib/arm64", "bin/Hostx86/x64"):
            write(self.vc / name / "private")
        write(self.vs / "Licenses/2052/ThirdPartyNotices.txt", b"copyright")
        write(self.vs / "Licenses/2052/Redist.txt", b"redist")
        write(self.vs / "Licenses/2052/private")
        write(self.vs / "private")
        env = {"PATH": "not a compiler"}
        with patch.object(windows_sdk, "msvc_root", return_value=self.vc) as discover, \
                redirect_stdout(io.StringIO()) as output:
            info = msvc.collect(self.dest, None, env)
        discover.assert_called_once_with(env)
        self.assertEqual(info, {"version": "14.52.37025"})
        vc = msvc.verify_package(self.dest, info)
        self.assertEqual(vc, self.dest / "VC/Tools/MSVC/14.52.37025")
        self.assertEqual((vc / "include/cstddef").read_bytes(), b"file")
        self.assertEqual((vc / "lib/x64/msvcrt.lib").read_bytes(), b"file")
        self.assertEqual((vc / "include/vector").read_bytes(), PE)
        self.assertEqual((vc / msvc.BIN / "2052/clui.dll").read_bytes(), PE)
        self.assertEqual((self.dest / "Licenses/2052/ThirdPartyNotices.txt").read_bytes(), b"copyright")
        self.assertEqual((self.dest / "Licenses/2052/Redist.txt").read_bytes(), b"redist")
        self.assertFalse(list(self.dest.rglob("private")))
        self.assertIn("license-terms/", (self.dest / "MSVC.txt").read_text(encoding="utf-8"))
        self.assertIn(str(self.vc), output.getvalue())
        self.assertIn(str(self.vs / "Licenses/2052/Redist.txt"), output.getvalue())
        self.assertIn("个文件", output.getvalue())
        self.assertIn("字节", output.getvalue())

    def test_explicit_standard_layout_does_not_authorize_parent_notices(self):
        write(self.vs / "Licenses/2052/ThirdPartyNotices.txt", b"unrelated")
        write(self.vc / "ThirdPartyNotices.txt", b"local")
        msvc.collect(self.dest, self.vc, {})
        self.assertEqual((self.dest / "Licenses/ThirdPartyNotices.txt").read_bytes(), b"local")
        self.assertFalse((self.dest / "Licenses/2052").exists())

    def test_explicit_toolset_never_uses_another_installation(self):
        detached = self.root / self.vc.name
        self.toolset(detached)
        write(self.root / "Licenses/2052/ThirdPartyNotices.txt", b"unrelated")
        write(detached / "LICENSE.txt", b"same install")
        with patch.object(windows_sdk, "msvc_root", side_effect=AssertionError("fallback")):
            with self.assertRaisesRegex(ValueError, "版本目录"):
                msvc.collect(self.dest, self.vc.with_name("14.99.99999"), {})
            info = msvc.collect(self.dest, detached, {})
        self.assertTrue(msvc.verify_package(self.dest, info).is_dir())
        self.assertFalse((self.dest / "Licenses/2052").exists())
        self.assertEqual((self.dest / "Licenses/LICENSE.txt").read_bytes(), b"same install")

    def test_ambiguous_mismatched_and_incomplete_reuse_fails(self):
        info = msvc.collect(self.dest, self.vc, {})
        vc = msvc.packaged_root(self.dest)
        with self.assertRaisesRegex(ValueError, "清单版本"):
            msvc.verify_package(self.dest, {"version": "../14.52.37025"})
        other = vc.parent / "14.51.12345"
        other.mkdir()
        with self.assertRaisesRegex(ValueError, "一个工具组"):
            msvc.packaged_root(self.dest)
        other.rmdir()
        (self.dest / "MSVC.txt").unlink()
        with self.assertRaisesRegex(ValueError, "MSVC.txt"):
            msvc.verify_package(self.dest, info)
        (vc / msvc.BIN / "msvcp140.dll").unlink()
        with self.assertRaisesRegex(ValueError, "msvcp140.dll"):
            msvc.packaged_root(self.dest)

    def test_repack_preserves_prior_verified_files_without_collecting_again(self):
        info = msvc.collect(self.dest, self.vc, {})
        old = msvc.packaged_root(self.dest) / msvc.BIN / "dumpbin.exe"
        write(old, PE)
        metadata = {"target": "x86_64-pc-windows-msvc", "components": {"msvc": info}}
        original = packages.create(self.root, {"msvc": self.dest}, metadata, "old")
        deployed = packages.deploy(self.root, packages.import_pack(self.root, original), "msvc")
        with patch.object(msvc, "_plan", side_effect=AssertionError("fresh collection")):
            verified = msvc.verify_package(deployed, info)
            self.assertEqual((verified / msvc.BIN / "dumpbin.exe").read_bytes(), PE)
            repack = packages.create(self.root, {"msvc": deployed}, metadata, "again")
        with zipfile.ZipFile(original) as first, zipfile.ZipFile(repack) as second:
            self.assertEqual(first.read("contents.json"), second.read("contents.json"))

    def test_missing_runtime_wrong_machine_and_inconsistent_locales(self):
        for name in ("vcruntime140.dll", "2052/linkui.dll", "c1xx.dll"):
            with self.subTest(name=name):
                file = self.tools / name
                file.unlink()
                with self.assertRaisesRegex(ValueError, file.name):
                    msvc.collect(self.dest, self.vc, {})
                write(file, PE)
        write(self.tools / "cl.exe", PE[:-2] + b"\x4c\x01")
        with self.assertRaisesRegex(ValueError, "cl.exe.*x64"):
            msvc.collect(self.dest, self.vc, {})
        self.assertFalse(list(self.dest.iterdir()))

    def test_no_cross_component_programs_in_the_msvc_search_path(self):
        for name in ("Cargo.exe", "rc.EXE", "node.cmd"):
            with self.subTest(name=name):
                shadow = write(self.tools / name, PE)
                with self.assertRaisesRegex(ValueError, "同名"):
                    msvc.collect(self.dest, self.vc, {})
                shadow.unlink()
        self.assertFalse(list(self.dest.iterdir()))

    def test_hidden_content_and_links_cannot_enter_the_bundle(self):
        private = write(self.vc / "include/.credentials", b"secret")
        with self.assertRaisesRegex(ValueError, "隐藏"):
            msvc.collect(self.dest, self.vc, {})
        self.assertFalse(list(self.dest.rglob(".credentials")))
        private.unlink()
        outside = write(self.root / "private")
        try:
            (self.vc / "include/alias.h").symlink_to(outside)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("此 Windows 账号无创建符号链接权限")
            raise
        target = directory(self.root, "safe", create=True)
        with self.assertRaisesRegex(ValueError, "链接"):
            msvc.collect(target, self.vc, {})
        self.assertEqual(outside.read_bytes(), b"file")
        self.assertFalse(list(target.rglob("alias.h")))
        (self.vc / "include/alias.h").unlink()
        folder = directory(self.root, "unrelated", create=True)
        write(folder / "vector", b"private")
        (self.vc / "include/nested").symlink_to(folder, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "链接"):
            msvc.collect(target, self.vc, {})
        self.assertFalse(list(target.iterdir()))
        self.assertEqual((folder / "vector").read_bytes(), b"private")
