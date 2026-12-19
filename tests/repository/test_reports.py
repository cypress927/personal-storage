"""Verification results are limited to the scope and inputs that actually ran."""
import copy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools.repository import profiles, reports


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

    def test_unreadable_report_and_fetch_do_not_become_verification(self):
        self.args.action = "fetch"
        self.record()
        self.assertFalse(reports.evidence(self.root, self.profile)["source_runs"])
        self.latest.write_text("{")
        self.assertIn("未验证", reports.compare(self.root, self.profile, self.versions))
