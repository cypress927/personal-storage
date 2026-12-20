"""Verification results are limited to the scope and inputs that actually ran."""
import copy
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import re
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

    def test_failed_preflight_and_previous_execution_are_both_visible(self):
        self.record()
        completed = reports.latest(self.root)
        with self.assertRaises(ValueError):
            reports.operation(self.root, self.args, lambda args: int("preflight"))
        self.assertEqual(reports.latest(self.root)["status"], 1)
        message = reports.compare(self.root, self.profile, self.versions)
        self.assertIn("预检失败", message)
        self.assertIn(completed["time"], message)
        self.assertIn("命令通过", message)
        self.assertEqual(reports.latest(self.root, "build"), completed)

    def test_doctor_does_not_hide_last_build_failure(self):
        self.record(101)
        reports.operation(self.root, SimpleNamespace(action="doctor"), lambda args: 0)
        message = reports.compare(self.root, self.profile, self.versions)
        self.assertIn("env report --scope build", message)
        self.assertIn("101", message)
        self.assertEqual(reports.latest(self.root)["scope"], "doctor")
        self.assertEqual(reports.latest(self.root, "build")["status"], 101)

    def test_scope_query_menu_retry_and_interleaved_operations(self):
        self.args = SimpleNamespace(action="test", ui=True, audit={"status": "incomplete"})
        self.record()
        ui = reports.latest(self.root)
        self.assertIn('env report --scope "test --ui"', reports.compare(self.root, self.profile, self.versions))
        self.args = SimpleNamespace(action="build")
        self.record(101)
        reports.operation(self.root, SimpleNamespace(action="test", ui=True), lambda args: 1)
        message = reports.compare(self.root, self.profile, self.versions)
        self.assertIn("预检失败", message)
        self.assertIn(reports.summary(ui), message)
        self.assertIn("读取审计证据不足", message)
        with patch("builtins.input", side_effect=["8", "2"]), redirect_stdout(io.StringIO()):
            plan = repo.commands.profile_plan(self.root, repo.choose)
        self.assertEqual(plan, ["env", "report", "--scope", "test --ui"])
        with redirect_stdout(io.StringIO()) as output:
            args = repo.parse(plan)
            args.interactive = False
            profiles.run(self.root, args)
        self.assertEqual(json.loads(output.getvalue()), ui)
        self.assertEqual(reports.latest(self.root, "build")["status"], 101)
        self.record()
        self.assertEqual(reports.latest(self.root), reports.latest(self.root, "build"))
        self.assertEqual(reports.latest(self.root)["status"], 0)
        self.assertEqual(reports.latest(self.root, "test --ui"), ui)
        with self.assertRaisesRegex(ValueError, "已有范围"):
            reports.latest(self.root, "test")

    def test_report_write_failure_cannot_create_a_passing_preflight_or_keep_stale_evidence(self):
        save = reports.save_json

        def execute(args):
            self.record(101)
            return 101

        def fail_one(path, result):
            if path.name == failed:
                raise OSError("read-only")
            save(path, result)

        for failed in ("latest.json", "scopes.json"):
            with self.subTest(failed=failed):
                self.record()
                with patch.object(reports, "save_json", side_effect=fail_one), redirect_stderr(io.StringIO()) as warning:
                    self.assertEqual(reports.operation(self.root, self.args, execute), 101)
                self.assertIn("read-only", warning.getvalue())
                self.assertNotIn("phase", reports.latest(self.root))
                self.assertEqual(reports.latest(self.root, "build")["status"], 101)
                reports.operation(self.root, SimpleNamespace(action="doctor"), lambda args: 0)
                self.assertIn("101", reports.compare(self.root, self.profile, self.versions))
                self.assertFalse(reports.evidence(self.root, self.profile)["source_runs"])
        with patch.object(reports, "save_json", side_effect=OSError("full")), redirect_stderr(io.StringIO()) as warning:
            self.assertEqual(reports.operation(self.root, self.args, execute), 101)
        self.assertIn("旧报告不代表本次结果", warning.getvalue())
        self.assertNotIn("无法记录本次预检", warning.getvalue())

    def test_scope_query_tracks_only_the_audited_execution(self):
        run, _ = reports.begin_audit(self.root, "build")
        with patch.dict(os.environ, CLOUD_DRIVE_AUDIT_RUN=run):
            reports.operation(self.root, self.args, lambda args: self.record() or 0)
        outcome = {"status": "failed", "controls": 3, "covered": [], "missing": ["项目链接"], "unobserved": []}
        reports.finish_audit(self.root, run, outcome)
        result = reports.latest(self.root, "build")
        self.assertEqual(result["status"], 0)
        self.assertEqual(result["audit"]["id"], run)
        self.assertIn("命令通过 · 读取审计失败", reports.compare(self.root, self.profile, self.versions))
        reports.operation(self.root, SimpleNamespace(action="doctor"), lambda args: 0)
        self.assertEqual(reports.latest(self.root, "build"), result)
        with self.assertRaises(ValueError):
            reports.finish_audit(self.root, run, outcome)
        self.assertEqual(reports.latest(self.root, "build"), result)

    def test_final_audit_survives_one_failed_write_and_a_later_doctor(self):
        save = reports.save_json

        def fail_one(path, result):
            if path.name == failed:
                raise PermissionError("busy")
            save(path, result)

        for failed in ("latest.json", "scopes.json"):
            with self.subTest(failed=failed):
                run, _ = reports.begin_audit(self.root, "build")
                with patch.dict(os.environ, CLOUD_DRIVE_AUDIT_RUN=run):
                    reports.operation(self.root, self.args, lambda args: self.record() or 0)
                outcome = {"status": "failed", "controls": 3, "covered": [], "missing": ["项目链接"], "unobserved": []}
                with patch.object(reports, "save_json", side_effect=fail_one), redirect_stderr(io.StringIO()) as warning:
                    reports.finish_audit(self.root, run, outcome)
                self.assertIn("busy", warning.getvalue())
                final = reports.latest(self.root)
                self.assertEqual(final["status"], 0)
                self.assertEqual(final["audit"]["status"], "failed")
                self.assertEqual(reports.latest(self.root, "build"), final)
                reports.operation(self.root, SimpleNamespace(action="doctor"), lambda args: 0)
                self.assertEqual(reports.latest(self.root, "build"), final)
                self.assertIn("读取审计失败", reports.compare(self.root, self.profile, self.versions))
                self.assertEqual(reports.evidence(self.root, self.profile)["source_runs"]["build"]["audit"], "failed")

    def test_changed_inputs_cannot_certify_either_version_even_if_restored(self):
        self.args = SimpleNamespace(action="test", ui=True, offline=True)

        def execute(args):
            path.write_text("changed after compilation")
            self.record()
            return 0

        for path, audited in ((self.file, False), (self.root / "Cargo.lock", True)):
            with self.subTest(path=path):
                original = path.read_bytes()
                before = reports._source(self.root, self.env)
                run = reports.begin_audit(self.root, "test --ui")[0] if audited else ""
                with patch.dict(os.environ, CLOUD_DRIVE_AUDIT_RUN=run), redirect_stderr(io.StringIO()) as warning:
                    self.assertEqual(reports.operation(self.root, self.args, execute), 0)
                if audited:
                    reports.finish_audit(self.root, run, {"status": "passed", "controls": 3,
                                                        "covered": [], "missing": [], "unobserved": []})
                self.assertIn("请重新验证", warning.getvalue())
                result = reports.latest(self.root, "test --ui")
                self.assertEqual(result["status"], 0)
                self.assertEqual(result["audit"]["status"], "passed" if audited else "not_run")
                self.assertEqual(result["source"], before)
                self.assertEqual(result["source_after"], reports._source(self.root, self.env))
                self.assertFalse(reports.evidence(self.root, self.profile)["source_runs"])
                path.write_bytes(original)
                self.assertIn("请重新验证", reports.compare(self.root, self.profile, self.versions))
                self.assertFalse(reports.evidence(self.root, self.profile)["source_runs"])
                reports.operation(self.root, self.args, lambda args: self.record() or 0)
                self.assertIn("test --ui", reports.evidence(self.root, self.profile)["source_runs"])

    def test_audit_rechecks_checkout_before_starting_the_child(self):
        run, _ = reports.begin_audit(self.root, "build")
        self.file.write_text("changed during Tracker controls")
        with patch.dict(os.environ, CLOUD_DRIVE_AUDIT_RUN=run), redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "请重新审计"):
                reports.operation(self.root, self.args, lambda args: self.fail("must not run"))
        result = reports.latest(self.root)
        self.assertEqual(result["phase"], "preflight")
        self.assertEqual(result["status"], 1)
        self.assertEqual(result["audit"]["id"], run)
        self.assertFalse(reports.scopes(self.root))

    def test_unavailable_or_changed_fingerprint_only_invalidates_its_own_scope(self):
        self.record()
        self.args = SimpleNamespace(action="test")
        after = reports._source(self.root, self.env)
        for before in (PermissionError("busy"), dict(after, revision="1" * 40)):
            with self.subTest(before=before), patch.object(reports, "_source", side_effect=[before, after]), \
                    redirect_stderr(io.StringIO()) as warning:
                self.assertEqual(reports.operation(self.root, self.args, lambda args: self.record() or 0), 0)
                self.assertIn("请重新验证", warning.getvalue())
            self.assertEqual(reports.latest(self.root)["status"], 0)
            self.assertIn("请重新验证", reports.compare(self.root, self.profile, self.versions))
            self.assertEqual(set(reports.evidence(self.root, self.profile)["source_runs"]), {"build"})

    def test_recover_unreadable_latest_without_losing_other_scopes(self):
        self.record(101)
        self.latest.write_text("{")
        self.args = SimpleNamespace(action="test", ui=True)
        with redirect_stderr(io.StringIO()) as warning:
            self.record()
        self.assertIn("latest.json", warning.getvalue())
        self.assertEqual(reports.latest(self.root, "build")["status"], 101)
        self.assertEqual(reports.latest(self.root, "test --ui")["status"], 0)

    def test_each_embedded_license_invalidates_evidence(self):
        for name in ("web/VUE-LICENSE", "web/LUCIDE-LICENSE", "web/ocr/LICENSE.md", "web/ocr/CORE-LICENSE",
                     "tools/licenses/rusty-v8-LICENSE", "tools/licenses/V8-LICENSE"):
            with self.subTest(name=name):
                path = self.root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"original\r\n")
                self.record()
                path.write_bytes(b"original\n")
                self.assertIn("build", reports.evidence(self.root, self.profile)["source_runs"])
                path.write_bytes(b"changed\n")
                self.assertFalse(reports.evidence(self.root, self.profile)["source_runs"])
                path.unlink()
                self.assertFalse(reports.evidence(self.root, self.profile)["source_runs"])

    def test_source_covers_literal_rust_includes_and_web_bundles(self):
        # Check the actual input list without hashing the full checkout in each test.
        root = Path(__file__).resolve().parents[2]
        inputs = {"str": set(), "bytes": set()}
        for source in (root / "src").rglob("*.rs"):
            code = source.read_text(encoding="utf-8")
            for kind, name in re.findall(r'include_(str|bytes)!\(\s*"([^"]+)"\s*\)', code):
                inputs[kind].add((source.parent / name).resolve().relative_to(root))
            for bundle in re.findall(r"bundle!\((.*?)\)", code, re.S):
                inputs["str"].update(Path("web") / name for name in re.findall(r'"([^"]*)"', bundle)[1:])
        self.assertIn(Path("web/VUE-LICENSE"), inputs["str"])
        self.assertIn(Path("web/app.js"), inputs["str"])
        self.assertIn(Path("web/ocr/eng.traineddata.gz"), inputs["bytes"])
        for name in inputs["str"] | inputs["bytes"]:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        with patch.object(reports, "text_digest", return_value="00" * 32) as text, \
                patch.object(reports, "digest", return_value="00" * 32) as binary:
            reports._source(self.root, self.env)
        for kind, mock in (("str", text), ("bytes", binary)):
            covered = {call.args[0].relative_to(self.root) for call in mock.call_args_list}
            self.assertFalse(inputs[kind] - covered)

    def test_generated_caches_and_user_files_are_not_build_inputs(self):
        self.record()
        for name in (".work/generated.rs", "data/config.json", "resources/model.json", "dist/debug.js",
                     "tools/__pycache__/test.py", "web/node_modules/vendor.js", "tests/.cache/input.json"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("local")
        self.assertIn("build", reports.evidence(self.root, self.profile)["source_runs"])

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
            self.env["CLOUD_DRIVE_SDK_SOURCE"] = "installed"
            self.assertNotIn("sdk_source", reports.host_info(self.root, self.env))

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_repack_uses_verified_versions_and_only_complete_scopes(self, *_):
        key = "e" * 64
        parts = profiles.build_parts() + profiles.UI
        self.profile["sources"].update(dict.fromkeys(parts, key))
        # The outer test runner can itself be using a packaged installed SDK.
        self.env = dict(VCTOOLSVERSION="14.52.37025", WINDOWSSDKVERSION=windows_sdk.VERSION,
                        CLOUD_DRIVE_SDK_BIN=str(self.root), CLOUD_DRIVE_SDK_SOURCE="official",
                        CLOUD_DRIVE_SDK_VERSION=windows_sdk.NUGET)
        self.record()
        self.args = SimpleNamespace(action="test", offline=True, ui=True)
        self.record()
        # Earlier reports had only the NuGet servicing revision on official SDKs.
        scopes = self.latest.with_name("scopes.json")
        saved = json.loads(scopes.read_text(encoding="utf-8"))
        del saved["build"]["host"]["sdk_source"]
        scopes.write_text(json.dumps(saved), encoding="utf-8")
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
                    patch.object(packages, "component_index", return_value={}), \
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
            self.assertEqual(result["host"]["sdk_source"], "official")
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

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_repacking_installed_kit_preserves_origin_even_with_same_directory_version(self, *_):
        parts = profiles.build_parts()
        self.profile["sources"].update(dict.fromkeys(parts, "a" * 64))
        self.env = dict(VCTOOLSVERSION="14.52.37025", WINDOWSSDKVERSION=windows_sdk.VERSION,
                        CLOUD_DRIVE_SDK_BIN=str(self.root), CLOUD_DRIVE_SDK_SOURCE="installed")
        self.record()
        details = {part: {} for part in parts}
        details.update({"windows-sdk": {"source": "installed", "version": windows_sdk.VERSION},
                        "msvc": {"version": self.env["VCTOOLSVERSION"]}})
        shell = dict(self.env, CLOUD_DRIVE_SDK_VERSION=windows_sdk.NUGET, CLOUD_DRIVE_SDK_SOURCE="official",
                     WINDOWSSDKVERSION="10.0.19041.0")
        result = reports.evidence(self.root, self.profile, env=shell, components=details)
        self.assertIn("build", result["source_runs"])
        self.assertEqual(result["host"]["sdk_source"], "installed")
        self.assertEqual(result["host"]["sdk"], windows_sdk.VERSION)
        self.assertNotIn("sdk_nuget", result["host"])
        details["windows-sdk"] = windows_sdk.metadata()
        self.assertFalse(reports.evidence(self.root, self.profile, components=details)["source_runs"])
        self.env = shell | {"WINDOWSSDKVERSION": windows_sdk.VERSION}
        self.record()
        details["windows-sdk"] = {"source": "installed", "version": windows_sdk.VERSION}
        self.assertFalse(reports.evidence(self.root, self.profile, components=details)["source_runs"])
        result = reports.evidence(self.root, self.profile, env=shell, components={"msvc": details["msvc"]})
        self.assertNotIn("sdk_source", result["host"])
        self.assertNotIn("sdk_nuget", result["host"])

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
