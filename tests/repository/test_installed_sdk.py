"""The installed Kits preview must never download, export or switch sources."""
from contextlib import redirect_stdout
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.repository import collect, windows_sdk as sdk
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

    def test_unknown_copy_scope_is_a_hard_stop_even_when_online(self):
        with patch.object(collect, "_archive", side_effect=AssertionError("download")):
            for offline in (False, True):
                with self.assertRaisesRegex(ValueError, "许可") as error:
                    sdk.collect(self.dest, self.kits, offline, origin="installed", version=OLD)
                self.assertNotIsInstance(error.exception, collect.MissingResource)
                self.assertIn(OLD, str(error.exception))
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
