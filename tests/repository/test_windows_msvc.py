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

import repo
from tools.repository import bundles, commands, packages, profiles, windows_msvc as msvc, windows_sdk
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
        for name in msvc.HEADERS:
            if not (vc / "include" / name).exists():
                write(vc / "include" / name)
        for name in ("clui.dll", "linkui.dll", "cvtresui.dll"):
            write(vc / msvc.BIN / "2052" / name, PE)

    def test_unknown_version_cannot_silently_drop_a_new_dependency(self):
        other = self.vc.with_name("14.53.99999")
        self.toolset(other)
        write(other / "include/vector", b"#include <__msvc_vector_helper.hpp>")
        write(other / "include/__msvc_vector_helper.hpp")
        with self.assertRaisesRegex(ValueError, "14.53.99999.*清单.*14.52.37025.*本机.*包"):
            msvc.collect(self.dest, other, {})
        self.assertFalse(list(self.dest.iterdir()))

    def test_reviewed_version_requires_the_full_header_list(self):
        write(self.vc / "include/vector", b"#include <xmemory>")
        (self.vc / "include/xmemory").unlink()
        with self.assertRaisesRegex(ValueError, "include/xmemory"):
            msvc.collect(self.dest, self.vc, {})
        self.assertFalse(list(self.dest.iterdir()))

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
        index = {p.relative_to(self.dest).as_posix(): {"size": p.stat().st_size}
                 for p in self.dest.rglob("*") if p.is_file()}
        self.assertFalse(msvc.extra_files(index))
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

    def old_package(self, other=0):
        write(self.root / "Cargo.lock")
        info = msvc.collect(self.dest, self.vc, {})
        extra = write(msvc.packaged_root(self.dest) / "include/local-settings.ini", b"private")
        for i in range(other):
            write(extra.with_name(f"config-{i}.ini"))
        metadata = {"target": profiles.target(), "components": {"msvc": info}}
        original = packages.create(self.root, {"msvc": self.dest}, metadata, "old")
        key = packages.import_pack(self.root, original)
        profiles.run(self.root, repo.parse(["env", "save", "old", "--package", key, "--use"]))
        return key, extra.relative_to(self.dest).as_posix()

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_reuse_with_extra_files_requires_informed_consent_before_export(self, *_):
        key, name = self.old_package()
        args = repo.parse(["pack", "export", "renew", "--components", "msvc", "--offline"])
        with patch("builtins.input", side_effect=AssertionError("non-interactive")), \
                redirect_stdout(io.StringIO()) as output, self.assertRaisesRegex(ValueError, "--reuse-msvc"):
            bundles.export(self.root, {}, args, None)
        for message in (key, "原样复用", "清单外 1 个文件", "7 字节", name):
            self.assertIn(message, output.getvalue())
        self.assertFalse((self.root / "resources/exports/renew.zip").exists())
        self.assertEqual(profiles.read(self.root)["sources"]["msvc"], key)
        packages.inspect_pack(self.root, key, verify=True)

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_menu_can_recollect_without_reading_a_lost_package(self, *_):
        key, _ = self.old_package()
        (self.root / "resources/packages" / (key + ".zip")).unlink()
        choices = ["3", "4", "14", "", "1", "2", "fresh", "1", "1"]
        with patch("builtins.input", side_effect=choices), redirect_stdout(io.StringIO()), \
                patch.object(bundles, "review_msvc", side_effect=AssertionError("read old package")):
            args = repo.parse(commands.package_plan(self.root, repo.choose))
            self.assertEqual(args.msvc_source, "installed")
            with patch.object(windows_sdk, "msvc_root", return_value=self.vc):
                bundles.export(self.root, {}, args, None)
        self.assertTrue((self.root / "resources/exports/fresh.zip").is_file())
        self.assertEqual(profiles.read(self.root)["sources"]["msvc"], key)
        with patch("builtins.input", side_effect=[*choices[:5], "1", "0"]), redirect_stdout(io.StringIO()) as output:
            self.assertFalse(commands.package_plan(self.root, repo.choose))
        self.assertIn("未找到资源包", output.getvalue())

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_menu_inspection_cancel_reuse_and_recollection_are_temporary(self, *_):
        key, name = self.old_package(other=5)
        original = profiles.read(self.root)
        index = packages.component_index(self.root, key, "msvc")
        exports = self.root / "resources/exports"

        def menu(*answers):
            choices = ["3", "4", "14", "", "1", *answers]
            with patch("builtins.input", side_effect=choices), redirect_stdout(io.StringIO()) as output:
                argv = commands.package_plan(self.root, repo.choose)
            self.assertIn(key, output.getvalue())
            if answers[0] != "2":
                self.assertIn("清单外 6 个文件，共 27 字节", output.getvalue())
            if answers[0] == "1":
                self.assertIn("--msvc-extras", output.getvalue())
            return argv, output.getvalue()

        argv, message = menu("3", "0")
        self.assertFalse(argv)
        self.assertIn(name, message)
        self.assertFalse(menu("1", "cancelled", "1", "0")[0])
        self.assertEqual(list(exports.iterdir()), [exports / "old.zip"])
        self.assertFalse((packages.deployment(self.root, key) / "msvc").exists())
        with redirect_stdout(io.StringIO()) as output:
            bundles.run(self.root, {}, repo.parse(["pack", "show", key, "--msvc-extras"]), None)
        self.assertIn(name, output.getvalue())

        argv, message = menu("1", "retained", "1", "1")
        self.assertLess(message.index("清单外 6"), message.index("确认导出"))
        self.assertEqual(repo.parse(argv).reuse_msvc, key)
        with patch.object(windows_sdk, "msvc_root", side_effect=AssertionError("unexpected discovery")):
            bundles.export(self.root, {}, repo.parse(argv), None)
        kept = packages.import_pack(self.root, exports / "retained.zip")
        self.assertEqual(packages.component_index(self.root, kept, "msvc"), index)

        write(self.vc / "include/local-settings.ini", b"private")
        argv, _ = menu("2", "filtered", "1", "1")
        self.assertEqual(repo.parse(argv).msvc_source, "installed")
        with patch.object(windows_sdk, "msvc_root", return_value=self.vc) as discover:
            bundles.export(self.root, {}, repo.parse(argv), None)
        discover.assert_called_once()
        fresh = packages.import_pack(self.root, exports / "filtered.zip")
        files = packages.component_index(self.root, fresh, "msvc")
        self.assertNotIn(name, files)
        self.assertFalse(msvc.extra_files(files))
        with zipfile.ZipFile(exports / "filtered.zip") as archive:
            self.assertNotIn("objects/" + hashlib.sha256(b"private").hexdigest(), archive.namelist())
        self.assertEqual(profiles.read(self.root), original)
        self.assertEqual(packages.component_index(self.root, key, "msvc"), index)
        packages.inspect_pack(self.root, key, verify=True)

        # An earlier confirmation cannot authorize another package.
        args = repo.parse(["pack", "export", "wrong", "--components", "msvc", "--reuse-msvc", fresh])
        with self.assertRaisesRegex(ValueError, "不一致"):
            bundles.export(self.root, {}, args, None)
        self.assertFalse((exports / "wrong.zip").exists())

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
