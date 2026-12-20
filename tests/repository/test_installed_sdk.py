"""An installed SDK travels intact without downloads or host discovery."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.repository import collect, packages, profiles, windows_sdk as sdk
from tools.repository.paths import directory


ROOT = Path(__file__).resolve().parents[2]
PE = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0\x64\x86"
OLD, NEW = "10.0.9999.0", "10.0.26100.0"


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


class InstalledSdkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=directory(ROOT, ".work", create=True))
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.kits = self.root / "安装 Windows Kits/10"
        self.dest = self.root / "windows-sdk"
        self.dest.mkdir()
        for version in (OLD, NEW):
            for path in sdk.SDK_FILES:
                write(self.kits / path.replace(sdk.VERSION, version), PE)
            for name in ("sdk_license.rtf", "sdk_third_party_notices.rtf"):
                write(self.kits / "Licenses" / version / name, b"terms")
        for module, method in ((collect, "urlopen"), (sdk, "msvc_root")):
            dependency = patch.object(module, method, side_effect=AssertionError(method))
            dependency.start()
            self.addCleanup(dependency.stop)

    def test_runtime_data_stops_sdk_export_before_copy_or_publication(self):
        import repo
        from tools.repository import bundles

        original = self.kits / "Testing/data/objects/example"
        write(original, b"private")
        write(self.root / "Cargo.lock", b"lock")
        archive = self.root / "resources/exports/kit.zip"
        with patch.object(profiles, "target", return_value="x86_64-pc-windows-msvc"), \
                patch.object(bundles.vcs, "revision", return_value="test"), redirect_stdout(io.StringIO()):
            args = repo.parse(["pack", "export", "kit", "--offline", "--components", "windows-sdk",
                               "--sdk-source", "installed", "--input", f"windows-sdk={self.kits}"])
            with self.assertRaisesRegex(ValueError, "运行数据"):
                bundles.export(self.root, {"PATH": ""}, args, None)
            self.assertFalse(archive.exists())
            self.assertFalse(list((self.root / ".work/tmp").iterdir()))
            self.assertEqual(original.read_bytes(), b"private")
            with self.assertRaisesRegex(ValueError, "运行数据"):
                sdk.check_installed(self.kits, NEW, {})
            (self.kits / "Testing/data").rename(self.kits / "excluded")
            bundles.export(self.root, {"PATH": ""}, args, None)
            self.assertTrue(archive.is_file())

    def test_preview_honors_explicit_root_version_and_numeric_order(self):
        env = {"WINDOWSSDKDIR": "invalid", "WINDOWSSDKVERSION": "10.0.111.0\\"}
        with patch.object(sdk, "_kits_root", side_effect=AssertionError("host Kits")), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(sdk.installed_sdk(self.kits, OLD, env), (self.kits, OLD))
            self.assertEqual(sdk.installed_sdk(self.kits, env=env), (self.kits, NEW))
        for field in (str(self.kits), OLD, NEW, "x64", "Include", "Lib", "bin", "sdk_license.rtf"):
            self.assertIn(field, output.getvalue())
        self.assertNotIn(sdk.NUGET, output.getvalue())
        env = {"WINDOWSSDKDIR": str(self.kits), "WINDOWSSDKVERSION": OLD + "\\"}
        self.assertEqual(sdk.installed_sdk(env=env), (self.kits, OLD))

    def test_optional_file_list_shows_extras_without_copying(self):
        extra = ("Debuggers/x64/local-settings.ini", "Testing/results/build-log.txt",
                 f"Include/{NEW}/um/personal.txt")
        for path in extra:
            write(self.kits / path, b"private")
        with redirect_stdout(io.StringIO()) as output:
            sdk.check_installed(self.kits, NEW, {}, show_files=True)
        for path in extra:
            self.assertIn(path + " · 7 字节", output.getvalue())
        self.assertNotIn(f"Include/{OLD}/um/", output.getvalue())
        self.assertFalse(list(self.dest.iterdir()))

    def test_complete_selected_kit_survives_source_removal_and_explicit_redeployment(self):
        shared = ("SDKManifest.xml", "DesignTime/CommonConfiguration/test.props",
                  "bin/10.0.14393.0/x86/GenXBF.dll", "bin/10.0.17134.0/x64/genxbf.dll",
                  "Redist/D3D/x86/tool.dll",
                  "Catalogs/test.cat", "Remote/x64/工具.cab", "UnionMetadata/Facade/Windows.winmd")
        for path in shared:
            write(self.kits / path, b"shared")
        for version in (OLD, NEW):
            for name in ("Include/{}/winrt/optional.h", "Lib/{}/um/arm64/test.lib", "bin/{}/x86/help.txt",
                         "References/{}/test.xml", "Source/{}/ucrt/test.c", "Extension SDKs/WindowsDesktop/{}/test"):
                write(self.kits / name.format(version), version.encode())
        write(self.kits / "personal.txt", b"private")
        write(self.kits / "Include/private/notes.txt", b"private")
        write(self.kits / "unrelated/secret.txt", b"private")
        with patch.object(collect, "_archive", side_effect=AssertionError("download")):
            info = sdk.collect(self.dest, self.kits, False, origin="installed", version=OLD)
        self.assertEqual((info["source"], info["version"]), ("installed", OLD))
        self.assertNotIn("nuget", info)
        self.assertEqual(sdk.packaged_sdk(self.dest), (OLD, "installed"))
        expected = {p.relative_to(self.kits).as_posix(): p.read_bytes()
                    for p in self.kits.rglob("*") if p.is_file() and
                    (OLD in p.parts or p.relative_to(self.kits).as_posix() in shared)}
        self.assertEqual(len(expected), info["files"])
        actual = {p.relative_to(self.dest).as_posix(): p.read_bytes() for p in self.dest.rglob("*")
                  if p.is_file() and p.name != ".installed-sdk.json"}
        self.assertEqual(expected, actual)
        meta = {"target": profiles.target(), "components": {"windows-sdk": info}}
        archive = packages.create(self.root, {"windows-sdk": self.dest}, meta, "local")
        receiver = self.root / "离线 副本"
        receiver.mkdir()
        key = packages.import_pack(receiver, archive)
        for p in self.kits.rglob("*"):
            if p.is_file():
                p.unlink()
        with patch.object(sdk, "_kits_root", side_effect=AssertionError("discovery")):
            deployed = packages.deploy(receiver, key, "windows-sdk")
            sdk.verify_package(deployed, info)
            dll = deployed / f"bin/{OLD}/x64/rcdll.dll"
            dll.unlink()
            with self.assertRaisesRegex(ValueError, "rcdll.dll"):
                sdk.verify_package(deployed, info)
            with self.assertRaisesRegex(ValueError, "windows-sdk.*pack purge"):
                packages.deploy(receiver, key, "windows-sdk")
            self.assertFalse(dll.exists())
            packages.purge(receiver, key)
            packages.deploy(receiver, key, "windows-sdk")
            self.assertEqual(dll.read_bytes(), PE)
            sdk.verify_package(deployed, info)

    def test_identity_not_inferred_from_host_or_untrusted_metadata(self):
        info = sdk.collect(self.dest, self.kits, True, origin="installed")
        for edit in ({"version": OLD}, {"source": "official"}, {"nuget": sdk.NUGET}, {"files": 1}):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                sdk.verify_package(self.dest, dict(info, **edit))
        marker = self.dest / ".installed-sdk.json"
        marker.write_text(json.dumps(dict(info, version="../" + NEW)))
        with self.assertRaises(ValueError):
            sdk.packaged_sdk(self.dest)
        marker.unlink()
        with self.assertRaises(ValueError):
            sdk.verify_package(self.dest, info)

    def test_packaged_kit_checks_scope_and_notice_contents(self):
        info = sdk.collect(self.dest, self.kits, True, origin="installed")
        extra = self.dest / "Include" / OLD / "other.h"
        write(extra, b"other")
        with self.assertRaisesRegex(ValueError, "范围"):
            sdk.verify_package(self.dest, info)
        extra.unlink()
        write(self.dest / "Licenses" / NEW / "sdk_license.rtf", b"other")
        with self.assertRaisesRegex(ValueError, "声明"):
            sdk.verify_package(self.dest, info)

    def test_platform_must_match_selected_version_and_hidden_material_stops_copy(self):
        platform = self.kits / "Platforms/UAP" / NEW / "Platform.xml"
        write(platform, f'<ApplicationPlatform version="{OLD}" />'.encode())
        with self.assertRaisesRegex(ValueError, "版本不一致"):
            sdk.collect(self.dest, self.kits, True, origin="installed")
        write(platform, f'<ApplicationPlatform version="{NEW}" />'.encode())
        write(self.kits / "Include" / NEW / ".private", b"secret")
        with self.assertRaisesRegex(ValueError, "隐藏"):
            sdk.collect(self.dest, self.kits, True, origin="installed")
        self.assertFalse(list(self.dest.iterdir()))

    def test_unrelated_version_and_reparse_point_inside_shared_material(self):
        write(self.kits / "DesignTime/ok", b"ok")
        try:
            (self.kits / "DesignTime/extra").symlink_to(self.root, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("此 Windows 账号无创建符号链接权限")
            raise
        with self.assertRaisesRegex(ValueError, "链接"):
            sdk.collect(self.dest, self.kits, True, origin="installed")
        self.assertFalse(list(self.dest.iterdir()))

    def test_incomplete_chosen_or_latest_kit_does_not_select_another(self):
        (self.kits / f"bin/{NEW}/x64/rcdll.dll").unlink()
        for version in (None, NEW):
            with self.assertRaisesRegex(ValueError, "rcdll.dll"):
                sdk.installed_sdk(self.kits, version)
        self.assertEqual(sdk.installed_sdk(self.kits, OLD), (self.kits, OLD))
        (self.kits / f"Licenses/{OLD}/sdk_license.rtf").unlink()
        with self.assertRaisesRegex(ValueError, "sdk_license.rtf"):
            sdk.collect(self.dest, self.kits, False, origin="installed", version=OLD)
        self.assertFalse(list(self.dest.iterdir()))

    def test_reject_unknown_sources_unsafe_paths_and_wrong_architecture(self):
        for version in ("", "10.0.123.0", "../" + OLD, OLD + "/extra"):
            with self.assertRaisesRegex(ValueError, "SDK"):
                sdk.installed_sdk(self.kits, version)
        with self.assertRaisesRegex(ValueError, "SDK"):
            sdk.installed_sdk(self.kits / ".." / "10", NEW)
        write(self.kits / f"bin/{NEW}/x64/mt.exe", PE[:-2] + b"\x4c\x01")
        with self.assertRaisesRegex(ValueError, "mt.exe.*x64"):
            sdk.installed_sdk(self.kits, NEW)
        for origin, version in (("other", None), ("official", OLD)):
            with self.assertRaises(ValueError):
                sdk.collect(self.dest, None, False, origin=origin, version=version)

    def test_explicit_official_directory_lists_all_missing_inputs_without_retry(self):
        with self.assertRaises(ValueError) as error:
            sdk.collect(self.dest, self.kits, False, origin="official")
        self.assertNotIsInstance(error.exception, collect.MissingResource)
        for field in (*sdk.SHA256, str(self.kits)):
            self.assertIn(field, str(error.exception))
        self.assertFalse(list(self.dest.iterdir()))

    def test_directory_alias_cannot_substitute_another_version(self):
        headers = self.kits / "Include"
        (headers / OLD).rename(self.root / "original")
        try:
            (headers / OLD).symlink_to(headers / NEW, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("此 Windows 账号无创建符号链接权限")
            raise
        with self.assertRaisesRegex(ValueError, "链接"):
            sdk.check_installed(self.kits, OLD, {})
        self.assertFalse(list(self.dest.iterdir()))

    def test_legacy_official_package_still_requires_every_digest_and_origin(self):
        for name in sdk.SDK_FILES:
            write(self.dest / name, PE)
        digests = {name: hashlib.sha256(name.encode()).hexdigest() for name in sdk.SHA256}
        for name in digests:
            write(self.dest / "offline" / name, name.encode())
        with patch.object(sdk, "SHA256", digests):
            current = sdk.metadata()
            self.assertEqual(current["source"], "official")
            legacy = dict(current)
            del legacy["source"]
            for info in (legacy, current):
                sdk.verify_package(self.dest, info)
            for origin in ("installed", "current", None):
                with self.assertRaisesRegex(ValueError, "来源"):
                    sdk.verify_package(self.dest, dict(current, source=origin))
            (self.dest / "offline/sdk_license.rtf").unlink()
            with self.assertRaisesRegex(ValueError, "sdk_license.rtf"):
                sdk.verify_package(self.dest, legacy)
