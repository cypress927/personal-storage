"""A Windows x64 delivery always includes both installed native toolsets."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.repository import collect, packages, profiles, windows_msvc
from tools.repository.paths import directory


@patch("platform.machine", return_value="AMD64")
@patch("platform.system", return_value="Windows")
class MsvcProfileTests(unittest.TestCase):
    def setUp(self):
        work = directory(Path(__file__).resolve().parents[2], ".work", create=True)
        temp = tempfile.TemporaryDirectory(dir=work, prefix="工具 组 ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_windows_requires_both_native_components(self, *_):
        for part in profiles.WINDOWS:
            self.assertIn(part, profiles.build_parts())
            self.assertIn(part, profiles.available_components())
            incomplete = {name: {} for name in profiles.available_components() if name != part}
            with self.assertRaisesRegex(ValueError, part):
                profiles.check_environment(self.root, {"environment": 1, "target": profiles.target(),
                                           "components": incomplete}, importing=True)
        for system, arch in (("Windows", "ARM64"), ("Darwin", "arm64"), ("Linux", "x86_64")):
            with patch("platform.system", return_value=system), patch("platform.machine", return_value=arch):
                self.assertFalse(set(profiles.WINDOWS).intersection(profiles.available_components()))
                for part in profiles.WINDOWS:
                    with self.assertRaisesRegex(ValueError, "Windows x64"):
                        profiles.check_platform([part])

    def test_missing_msvc_cannot_trigger_network_or_retry_another_source(self, *_):
        dest = directory(self.root, "empty", create=True)
        env = {}
        with patch.object(windows_msvc, "collect", side_effect=collect.MissingResource("missing")) as extract, \
                patch.object(collect, "urlopen", side_effect=AssertionError("network")), \
                self.assertRaises(collect.MissingResource):
            collect.collect("msvc", self.root, dest, env, profiles.target(), offline=False)
        extract.assert_called_once_with(dest, None, env)

    def test_mixing_msvc_and_sdk_sources_is_rejected_before_deployment(self, *_):
        for other in ("system", "b" * 64):
            sources = {"msvc": "a" * 64, "windows-sdk": other}
            with patch.object(packages, "inspect_pack", side_effect=AssertionError("mixed parts")), \
                    self.assertRaisesRegex(ValueError, "一个完整环境"):
                profiles.resolve(self.root, sources, profiles.WINDOWS)

    def test_packaged_msvc_uses_the_verified_copy_without_host_fallback(self, *_):
        source = directory(self.root, "msvc", create=True)
        (source / "MSVC.txt").write_bytes(b"keep")
        detail = {"version": "14.52.37025"}
        meta = {"target": profiles.target(), "components": {"msvc": detail}}
        key = packages.create(self.root, {"msvc": source}, meta).stem
        deployed = packages.deployment(self.root, key) / "msvc"
        with patch.object(windows_msvc, "verify_package") as check, \
                patch.object(windows_msvc, "collect", side_effect=AssertionError("host fallback")):
            paths, _ = profiles.resolve(self.root, {"msvc": key}, ["msvc"])
            check.assert_called_once_with(deployed, detail)
            self.assertEqual((paths["msvc"] / "MSVC.txt").read_bytes(), b"keep")
            check.side_effect = ValueError("损坏")
            with self.assertRaisesRegex(ValueError, "msvc.*损坏"):
                profiles.resolve(self.root, {"msvc": key}, ["msvc"])
