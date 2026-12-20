"""Exercise collection without a compiler, Visual Studio or an actual bundle."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.repository import windows_msvc as msvc, windows_sdk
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
        for name in (*windows_sdk.VC_FILES, *msvc.REQUIRED):
            write(self.vc / name, PE)
        for name in ("clui.dll", "linkui.dll", "cvtresui.dll"):
            write(self.tools / "2052" / name, PE)

    def test_collection_is_limited_to_x64_and_notices(self):
        for name in ("include/nested/example.hpp", "lib/x64/example.lib", "bin/Hostx64/x64/extra.dll"):
            write(self.vc / name)
        for name in ("lib/arm64", "bin/Hostx86/x64"):
            write(self.vc / name / "private")
        write(self.vs / "Licenses/2052/ThirdPartyNotices.txt", b"copyright")
        write(self.vs / "Licenses/2052/Redist.txt", b"redist")
        write(self.vs / "Licenses/2052/private")
        write(self.vs / "private")
        env = {"PATH": "not a compiler"}
        with patch.object(windows_sdk, "msvc_root", return_value=self.vc) as discover:
            info = msvc.collect(self.dest, None, env)
        discover.assert_called_once_with(env)
        self.assertEqual(info, {"version": "14.52.37025"})
        vc = msvc.verify_package(self.dest, info)
        self.assertEqual(vc, self.dest / "VC/Tools/MSVC/14.52.37025")
        self.assertEqual((vc / "include/nested/example.hpp").read_bytes(), b"file")
        self.assertEqual((vc / "lib/x64/example.lib").read_bytes(), b"file")
        self.assertEqual((vc / "bin/Hostx64/x64/extra.dll").read_bytes(), b"file")
        self.assertEqual((self.dest / "Licenses/2052/ThirdPartyNotices.txt").read_bytes(), b"copyright")
        self.assertEqual((self.dest / "Licenses/2052/Redist.txt").read_bytes(), b"redist")
        self.assertFalse(list(self.dest.rglob("private")))
        self.assertIn("license-terms/", (self.dest / "MSVC.txt").read_text(encoding="utf-8"))

    def test_explicit_toolset_never_uses_another_installation(self):
        detached = self.vc.rename(self.root / self.vc.name)
        write(self.root / "Licenses/2052/ThirdPartyNotices.txt", b"unrelated")
        write(detached / "LICENSE.txt", b"same install")
        with patch.object(windows_sdk, "msvc_root", side_effect=AssertionError("fallback")):
            with self.assertRaisesRegex(ValueError, "版本目录"):
                msvc.collect(self.dest, self.vc, {})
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
