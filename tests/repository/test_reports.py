"""Verification results are limited to the scope and inputs that actually ran."""
import copy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import repo
from tools.repository import bundles, environment, packages, profiles, reports, windows_sdk


class ReportsTests(unittest.TestCase):
    def setUp(self):
        work = Path(__file__).resolve().parents[2] / ".work"
        work.mkdir(exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=work, prefix="report-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / ".work").mkdir()
        (self.root / "Cargo.lock").write_text("locked")
        (self.root / "src").mkdir()
        self.file = self.root / "src/main.rs"
        self.file.write_text("fn main() {}")
        self.profile = profiles.system()
        self.profile["name"] = "private-name"
        self.args = SimpleNamespace(action="build", offline=True)
        self.versions = {
            "rustc": "rustc 1.90.0 (abcd12345 2025-09-01)\nhost: test\nprivate: /Users/name/token",
            "cargo": "cargo 1.90.0 (abcd12345 2025-09-01)",
            "target": profiles.target(),
            "unrelated": "token",
        }
        self.env = dict(os.environ, PRIVATE_TOKEN="token")
        self.latest = self.root / ".local/reports/latest.json"
        probe = patch.object(reports, "probe", return_value="15.1.0")
        probe.start()
        self.addCleanup(probe.stop)

    def record(self, code=0):
        reports.record(self.root, self.args, self.env, self.profile, self.versions, code)

    def test_scopes_and_failed_retry(self):
        self.record()
        self.assertIn("build", reports.compare(self.root, self.profile, self.versions))
        self.args = SimpleNamespace(action="test", ui=True, offline=False)
        self.versions.update(node="v22.1.0", playwright={"version": "1.60.0", "path": "/Users/name"},
                             browser={"revision": "1500", "version": "150.0.0.0"})
        self.record()
        data = reports.evidence(self.root, self.profile)
        self.assertEqual(set(data["source_runs"]), {"build", "test --ui"})
        self.assertFalse(data["package_tested"])
        self.assertEqual(data["source_runs"]["test --ui"]["tools"]["browser_revision"], "1500")
        self.record(101)
        self.assertEqual(json.loads(self.latest.read_text())["status"], 101)
        self.assertEqual(set(reports.evidence(self.root, self.profile)["source_runs"]), {"build"})
        self.assertIn("失败", reports.compare(self.root, self.profile, self.versions))

    def test_no_secrets_or_absolute_paths(self):
        self.record()
        for text in (self.latest.read_text(), json.dumps(reports.evidence(self.root, self.profile))):
            for secret in ("token", "/Users/name", "private-name", str(self.root)):
                self.assertNotIn(secret, text)
        self.args.network_mode = "ask"
        self.args.network_granted = True
        self.record()
        self.assertEqual(json.loads(self.latest.read_text())["network"], "approved")

    def test_real_test_modes_have_distinct_results_and_requirements(self):
        self.args = SimpleNamespace(action="test", ui=True, real="media")
        for mode in ("media", "vision", "webdav", "all"):
            self.args.ui = mode != "webdav"
            self.args.real = mode
            self.record()
        runs = reports.evidence(self.root, self.profile)["source_runs"]
        self.assertEqual(set(runs), {"test --ui --real media", "test --ui --real vision",
                                     "test --real webdav", "test --ui --real all"})
        changed = copy.deepcopy(self.profile)
        changed["sources"]["rclone"] = "off"
        self.assertEqual(set(reports.evidence(self.root, changed)["source_runs"]),
                         {"test --ui --real media", "test --ui --real vision"})

    def test_line_endings_only_normalize_text_inputs(self):
        lock = self.root / "Cargo.lock"
        binary = self.file.with_suffix(".gz")
        for path in (self.file, lock, binary):
            path.write_bytes(b"one\r\ntwo\r\n")
        self.record()
        for path in (self.file, lock):
            path.write_bytes(b"one\ntwo\n")
        self.assertIn("build", reports.evidence(self.root, self.profile)["source_runs"])
        binary.write_bytes(b"one\ntwo\n")
        self.assertIn("源码", reports.compare(self.root, self.profile, self.versions))
        self.assertNotIn("Cargo.lock", reports.compare(self.root, self.profile, self.versions))
        lock.write_bytes(b"one\rtwo\n")
        self.assertIn("Cargo.lock", reports.compare(self.root, self.profile, self.versions))

    def test_fingerprint_and_scope(self):
        self.record()
        changed = copy.deepcopy(self.profile)
        changed["sources"]["clip"] = "off"
        self.assertIn("build", reports.evidence(self.root, changed)["source_runs"])
        changed["sources"]["rust"] = "f" * 64
        self.assertFalse(reports.evidence(self.root, changed)["source_runs"])
        self.assertIn("来源", reports.compare(self.root, changed, self.versions))
        self.versions["cargo"] = "cargo 1.91.0"
        self.assertIn("cargo", reports.compare(self.root, self.profile, self.versions))
        self.assertFalse(reports.evidence(self.root, self.profile, self.versions)["source_runs"])
        self.file.write_text("changed")
        self.assertIn("源码", reports.compare(self.root, self.profile, self.versions))
        self.assertFalse(reports.evidence(self.root, self.profile)["source_runs"])
        (self.root / "Cargo.lock").write_text("unlocked")
        self.assertIn("Cargo.lock", reports.compare(self.root, self.profile, self.versions))

    def test_report_revision_matches_the_selected_git_environment(self):
        self.env = {"PATH": str(self.root / "tools")}
        with patch.object(reports.vcs, "revision", return_value="unknown") as revision:
            self.record()
            reports.compare(self.root, self.profile, self.versions, self.env)
            reports.evidence(self.root, self.profile, self.versions, self.env)
        self.assertEqual(revision.call_count, 3)
        for call in revision.call_args_list:
            self.assertEqual(call.args, (self.root, self.env))

    def test_windows_versions_only_from_observed_values(self):
        with patch.object(reports.platform, "system", return_value="Windows"):
            self.env.update(WindowsSDKVersion="10.0.22621.0\\", VCToolsVersion="14.41.34120")
            self.record()
            host = json.loads(self.latest.read_text())["host"]
            self.assertEqual(host["sdk"], "10.0.22621.0")
            self.assertEqual(host["msvc"], "14.41.34120")
            self.env = {k.upper(): v for k, v in self.env.items()}
            self.record()
            self.assertEqual(json.loads(self.latest.read_text())["host"], host)
            self.env = {}
            self.record()
            self.assertEqual(json.loads(self.latest.read_text())["host"]["sdk"], "unknown")

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_repack_uses_verified_versions_and_only_complete_scopes(self, *_):
        key = "e" * 64
        parts = profiles.build_parts() + profiles.UI
        self.profile["sources"].update(dict.fromkeys(parts, key))
        self.env.update(VCTOOLSVERSION="14.52.37025", WINDOWSSDKVERSION=windows_sdk.VERSION,
                        CLOUD_DRIVE_SDK_VERSION=windows_sdk.NUGET)
        self.record()
        self.args = SimpleNamespace(action="test", offline=True, ui=True)
        self.record()
        details = {part: {} for part in parts}
        details.update({"windows-sdk": windows_sdk.metadata(), "msvc": {"version": "14.52.37025"},
                        "rust": {"version": "1.90.0"}, "browser": {"revision": "1234"},
                        "playwright": {"revision": "1234"}})
        (self.root / ".work/tmp").mkdir()
        source = self.root / "src"

        def export(name, selected, **shell):
            args = repo.parse(["pack", "export", name, "--components", ",".join(selected), "--offline"])
            paths = dict.fromkeys(selected, source)
            with patch.object(profiles, "read", return_value=copy.deepcopy(self.profile)), \
                    patch.object(profiles, "resolve", return_value=(paths, details)), \
                    patch.object(environment, "bind"), \
                    patch.object(windows_sdk, "msvc_root", side_effect=AssertionError("discovery")), \
                    patch.object(windows_sdk, "system_sdk", side_effect=AssertionError("discovery")):
                bundles.export(self.root, shell, args, lambda *args, **kwargs: None)
            package = packages.import_pack(self.root, self.root / f"resources/exports/{name}.zip")
            return packages.inspect_pack(self.root, package)["evidence"]

        for result in (export("plain", parts),
                       export("developer", parts, VCTOOLSVERSION="14.40.00000", WINDOWSSDKVERSION="10.0.19041.0")):
            self.assertFalse(result["package_tested"])
            self.assertEqual(result["host"]["sdk"], windows_sdk.VERSION)
            self.assertEqual(result["host"]["sdk_nuget"], windows_sdk.NUGET)
            self.assertEqual(result["host"]["msvc"], "14.52.37025")
            self.assertEqual(set(result["source_runs"]), {"build", "test --ui"})
            self.assertEqual(result["sources"]["windows-sdk"], key)
        self.assertEqual(set(export("build", profiles.build_parts())["source_runs"]), {"build"})
        for part, field in (("msvc", "sdk"), ("windows-sdk", "msvc")):
            single = export(part, [part], VCTOOLSVERSION="14.52.37025", WINDOWSSDKVERSION=windows_sdk.VERSION)
            self.assertFalse(single["source_runs"])
            self.assertEqual(single["host"][field], "unknown")
        details["msvc"]["version"] = "14.51.00000"
        self.assertFalse(export("different", parts)["source_runs"])

    @patch("platform.system", return_value="Darwin")
    def test_selected_apple_tools_are_recorded_without_host_sdk_probe(self, _):
        self.env.update(SDKROOT=str(self.root / "private-sdk"), CLOUD_DRIVE_SDK_VERSION="27.3")
        self.profile["sources"].update(clt="a" * 64, **{"macos-sdk": "b" * 64})
        self.record()
        record = json.loads(self.latest.read_text())
        self.assertEqual(record["host"]["sdk"], "27.3")
        self.assertFalse(any("xcrun" in call.args for call in reports.probe.call_args_list))
        for name in ("clt", "macos-sdk"):
            self.assertEqual(record["sources"][name], self.profile["sources"][name])
            changed = copy.deepcopy(self.profile)
            changed["sources"][name] = "system"
            self.assertIn("来源", reports.compare(self.root, changed, self.versions, self.env))
        self.assertNotIn("private-sdk", self.latest.read_text())

    @patch("platform.system", return_value="Darwin")
    def test_explicit_sdk_never_falls_back_to_the_host_version(self, _):
        sdk = self.root / "MacOSX.sdk"
        self.env.pop("CLOUD_DRIVE_SDK_VERSION", None)
        self.env["SDKROOT"] = str(sdk)
        self.assertEqual(reports.host_info(self.root, self.env)["sdk"], "unknown")
        versioned = self.root / "MacOSX26.0.sdk"
        versioned.mkdir()
        (versioned / "SDKSettings.json").write_text('{"CanonicalName":"macosx26.0","Version":"26.0"}')
        try:
            sdk.symlink_to(versioned.name, target_is_directory=True)
        except OSError:
            self.skipTest("需要创建 SDK 目录别名的权限")
        self.assertEqual(reports.host_info(self.root, self.env)["sdk"], "26.0")
        self.assertFalse(any("xcrun" in call.args for call in reports.probe.call_args_list))

    def test_unreadable_report_and_fetch_do_not_become_verification(self):
        self.args.action = "fetch"
        self.record()
        self.assertFalse(reports.evidence(self.root, self.profile)["source_runs"])
        self.latest.write_text("{")
        self.assertIn("未验证", reports.compare(self.root, self.profile, self.versions))
