"""Synthetic FileTracker logs keep Windows audit and retry behavior testable on other hosts."""
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools.repository import packages, profiles, reports
from tools.repository.paths import directory


ROOT = Path(__file__).resolve().parents[2]


class WindowsAuditTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", sys.path.copy()):
            module = runpy.run_path(str(ROOT / "tests/windows_isolated.py"))
        self.tracked, self.audit = module["tracked"], module["audit"]
        self.canonical = module["canonical"]
        self.control = module["check_control"]
        temp = tempfile.TemporaryDirectory(dir=directory(ROOT, ".work", create=True))
        self.addCleanup(temp.cleanup)
        self.logs = Path(temp.name)
        self.sources = {name: letter * 64 for name, letter in zip(
            ("windows-sdk", "rust", "msvc", "node", "playwright", "browser"), "abcdef")}
        self.record = {"sources": self.sources, "host": {"sdk": "10.0.28000.0", "msvc": "14.52.37025"},
                       "tools": {"browser_revision": "1234"}, "browser_session": "browser-c0ffeeccff00aabb"}
        self.browser = str(ROOT / ".work/tmp" / self.record["browser_session"])
        self.roots = {key: str(packages.deployment(ROOT, value) / key) for key, value in self.sources.items()}
        sdk = self.roots["windows-sdk"]
        vc = self.roots["msvc"] + r"\VC\Tools\MSVC\14.52.37025"
        self.local = r"C:\Program Files\Visual Studio\VC"
        self.rc = f'#Command: "{sdk}\\bin\\10.0.28000.0\\x64\\rc.exe" /nologo probe.rc'
        self.cl = f'#Command: "{vc}\\bin\\Hostx64\\x64\\cl.exe" /c probe.cpp'
        self.link = f'#Command: "{vc}\\bin\\Hostx64\\x64\\link.exe" /nologo'
        self.headers = [sdk + r"\Include\10.0.28000.0\um\windows.h", sdk + r"\Include\10.0.28000.0\ucrt\stdio.h",
                        vc + r"\include\vector", vc + r"\include\vcruntime.h"]
        self.libs = [vc + r"\lib\x64\libcmt.lib", sdk + r"\Lib\10.0.28000.0\um\x64\kernel32.lib",
                     sdk + r"\Lib\10.0.28000.0\ucrt\x64\ucrt.lib"]
        self.std = self.roots["rust"] + r"\lib\rustlib\x86_64-pc-windows-msvc\lib\libstd-abc.rlib"
        self.app = r"C:\src\cloud_drive.abc.o"
        self.cargo = '#Command: "' + self.roots["rust"] + r'\bin\cargo.exe" '
        self.log("rc", self.rc, r"C:\src\probe.rc")
        self.log("cl", self.cl, r"C:\src\probe.cpp", *self.headers)
        self.log("link", self.link, r"C:\src\probe.obj", *self.libs)

    def log(self, tool, *lines, suffix=1):
        path = self.logs / f"python-{tool}.read.{suffix}.tlog"
        path.write_text("\n".join(lines), encoding="utf-16")
        return path

    def check(self, action="build", **kw):
        return self.audit(self.logs, [self.local], self.record, action, **kw)

    def cold(self):
        self.log("rustc", '#Command: "' + self.roots["rust"] + r'\bin\rustc.exe" --crate-name probe', self.std)
        self.log("rustc.123-link", self.link, *self.libs, self.std, r"C:\src\probe.abc.rcgu.o")
        self.log("cargo", self.cargo + "build --release", str(ROOT / "Cargo.toml"), str(ROOT / "Cargo.lock"))
        self.log("cargo-rustc.456-link", self.link, *self.libs, self.std, self.app)

    def test_short_drive_maps_only_the_same_checkout(self):
        with patch.dict(self.canonical.__globals__, SHORT_ROOT="Y:\\S 分\\", REAL_ROOT="C:\\WORK\\S 分\\"):
            self.assertEqual(self.canonical(r"Y:\S 分\tools\rc.exe"), self.canonical(r"C:\work\S 分\tools\rc.exe"))
            for other in (r"Y:\S 分2\tools\rc.exe", r"Y:\S 分\..\tools\rc.exe"):
                self.assertNotEqual(self.canonical(other), self.canonical(r"C:\work\S 分\tools\rc.exe"))

    def test_link_evidence_does_not_span_threads_or_command_headers(self):
        self.cold()
        self.check()
        tool = "cargo-rustc.456-link"
        self.log(tool, self.link, *self.libs, self.std)
        extra = self.log(tool, self.link, self.app, suffix=2)
        with self.assertRaisesRegex(ValueError, "项目链接"):
            self.check()
        extra.unlink()
        self.log(tool, self.link, *self.libs, self.std, self.link, self.app)
        with self.assertRaisesRegex(ValueError, "项目链接"):
            self.check()
        self.log(tool, self.link, *self.libs, self.std, self.app)
        self.check()

    def test_missing_command_cannot_inherit_an_image_in_either_order(self):
        self.cold()
        for first, second in ((1, 2), (2, 1)):
            with self.subTest(first=first):
                self.log("cargo-rustc.456-link", self.link, suffix=first)
                self.log("cargo-rustc.456-link", *self.libs, self.std, self.app, suffix=second)
                with self.assertRaises(ValueError):
                    self.check()

    def test_real_paths_are_required_for_compiler_and_resource_tool(self):
        self.cold()
        for tool, fake, inputs, genuine in (
                ("rc", r"#Command: X:\other\rc.exe", [r"C:\src\probe.rc"], self.rc),
                ("cl", r"#Command: X:\other\cl.exe", [r"C:\src\probe.cpp", *self.headers], self.cl)):
            self.log(tool, fake, *inputs)
            with self.assertRaises(ValueError):
                self.check()
            self.log(tool, genuine, *inputs)
        self.log("cl", self.cl, *self.headers[:-1], self.cl, self.headers[-1])
        with self.assertRaises(ValueError):
            self.check()

    def test_arguments_diagnostics_and_prefix_aliases_do_not_prove_a_read(self):
        self.cold()
        self.log("link", self.link + " " + self.libs[1], "warning " + self.libs[1], r"C:\src\probe.obj",
                 self.libs[0], self.libs[2], self.libs[1].replace(r"\Lib", r"\..\other\Lib"))
        with self.assertRaisesRegex(ValueError, "C\\+\\+"):
            self.check()
        self.log("link", self.link, r"C:\src\probe.obj", *(p.lower() for p in self.libs))
        self.log("rustc-extra", "#Command: cl.exe " + self.local)
        self.check()
        for bad in ("\\\\?\\" + self.local.lower() + r"\include\Vector",
                    f'#Command: "{self.local}\\bin\\link.exe" /nologo'):
            self.log("rustc-extra", bad)
            with self.assertRaisesRegex(ValueError, "本机来源"):
                self.check()

    def test_exact_paths_bind_versions_and_architecture_to_one_invocation(self):
        self.cold()
        for original, wrong in (("14.52.37025", "14.50.31001"), ("Hostx64", "Other")):
            self.log("cl", self.cl.replace(original, wrong), r"C:\src\probe.cpp", *self.headers)
            with self.subTest(path=wrong), self.assertRaises(ValueError):
                self.check()
        self.log("cl", self.cl, r"C:\src\probe.cpp", *self.headers)
        self.log("rc", self.rc.replace("10.0.28000.0", "10.0.26100.0"), r"C:\src\probe.rc")
        with self.assertRaises(ValueError):
            self.check()
        self.log("rc", self.rc, r"C:\src\probe.rc")
        self.log("cargo-rustc.456-link", self.link, *self.libs[:2], self.std, self.app,
                 self.libs[2].replace("10.0.28000.0", "10.0.26100.0"))
        with self.assertRaisesRegex(ValueError, "项目链接"):
            self.check()

    def test_build_requires_each_link_to_use_its_own_sdk_and_msvc(self):
        self.cold()
        for index in range(len(self.libs)):
            libs = self.libs.copy()
            libs.pop(index)
            self.log("cargo-rustc.12-link", self.link, *self.libs, self.std)
            self.log("cargo-rustc.456-link", self.link, *libs, self.std, self.app)
            with self.assertRaisesRegex(ValueError, "项目链接"):
                self.check()
        self.log("cargo-rustc.456-link", self.link, *self.libs, self.std, self.app)
        self.log("link", self.link, r"C:\src\probe.obj", self.libs[0].replace("libcmt", "msvcrt"), *self.libs[1:])
        with self.assertRaisesRegex(ValueError, "libcmt.lib"):
            self.check()

    def test_browser_session_required_for_ui_tests_only(self):
        session = self.record.pop("browser_session")
        with self.assertRaisesRegex(ValueError, "Chromium 运行目录"):
            self.check("test", ui=True)
        self.cold()
        self.log("node", f'#Command: "{self.roots["node"]}\\bin\\node.exe" -e',
                 self.roots["playwright"] + r"\playwright\index.js")
        result = self.check("doctor", ui=True)
        self.assertIn("Chromium", result["unobserved"])
        for bad in ("", None, 1, session.upper(), session[:-1], session + "a", "../" + session, session + r"\.."):
            self.record["browser_session"] = bad
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Chromium 运行目录"):
                self.check("test", ui=True)
        self.record["browser_session"] = session
        self.record["tools"]["browser_revision"] = r"1234\..\other"
        with self.assertRaisesRegex(ValueError, "Chromium 修订号"):
            self.check("test", ui=True)

    def test_cached_test_and_ui_require_actual_cargo_node_playwright_and_chromium(self):
        with self.assertRaises(ValueError):
            self.check("test")
        self.log("cargo.1", self.cargo + "build --release", str(ROOT / "Cargo.toml"), str(ROOT / "Cargo.lock"))
        self.log("cargo", self.cargo + "test --release", str(ROOT / "Cargo.toml"), str(ROOT / "Cargo.lock"))
        result = self.check("test")
        self.assertIn("项目链接", result["unobserved"])
        with self.assertRaises(ValueError):
            self.check("test", ui=True)
        node = self.roots["node"] + r"\bin\node.exe"
        browser = self.browser + r"\chromium_headless_shell-1234\chrome-headless-shell-win64"
        for n, name in enumerate(("ui.cjs", "media_ui.cjs", "visual_ui.cjs")):
            option = " --skip-layout" if name == "ui.cjs" else ""
            self.log(f"node.{n}", f'#Command: "{node}" tests/{name}{option}', str(ROOT / "tests" / name),
                     self.roots["playwright"] + r"\playwright\index.js")
        with self.assertRaisesRegex(ValueError, "Chromium"):
            self.check("test", ui=True)
        child = self.log("node.1-chrome-headless-shell.987")
        child.write_bytes(b"")
        with self.assertRaises(ValueError):
            self.check("test", ui=True)
        def launch(n, location):
            return self.log(f"node.{n}-chrome-headless-shell",
                            f'#Command: "{location}\\chrome-headless-shell.exe" --headless',
                            location + r"\icudtl.dat")

        other_browser = browser.replace("shell-1234", "shell-5678")
        launch(77, browser)
        for n in range(3):
            launch(n, other_browser)
        with self.assertRaisesRegex(ValueError, "Chromium"):
            self.check("test", ui=True)
        launch(0, browser)
        launch(1, browser)
        with self.assertRaisesRegex(ValueError, "visual_ui.cjs"):
            self.check("test", ui=True)
        launch(2, browser)
        result = self.check("test", ui=True)
        self.assertIn("Chromium 空片段 1 个", result["unobserved"])
        for root in (self.roots["browser"], str(ROOT / ".work/tmp/browser-ffffffffffffffff")):
            launch(2, browser.replace(self.browser, root))
            with self.subTest(root=root), self.assertRaisesRegex(ValueError, "visual_ui.cjs"):
                self.check("test", ui=True)
        self.log("node.2-chrome-headless-shell", f'#Command: "{browser}\\chrome-headless-shell.exe"',
                 other_browser + r"\icudtl.dat")
        with self.assertRaisesRegex(ValueError, "visual_ui.cjs"):
            self.check("test", ui=True)
        launch(2, browser)
        truncated = self.log("cargo-rustc.456-link")
        truncated.write_bytes(b"")
        with self.assertRaises(ValueError):
            self.check("test", ui=True)
        truncated.unlink()
        child.write_text(r"C:\other\file", encoding="utf-16")
        with self.assertRaises(ValueError):
            self.check("test", ui=True)
        child.unlink()
        other = self.log("node.33-chrome-headless-shell.987")
        other.write_bytes(b"")
        with self.assertRaises(ValueError):
            self.check("test", ui=True)
        other.unlink()
        launch(1, other_browser)
        with self.assertRaisesRegex(ValueError, "Chromium"):
            self.check("test", ui=True)

    def test_browser_from_unrelated_parent_never_fills_another_task(self):
        self.log("cargo.1", self.cargo + "build --release", str(ROOT / "Cargo.toml"), str(ROOT / "Cargo.lock"))
        self.log("cargo.2", self.cargo + "test --release", str(ROOT / "Cargo.toml"), str(ROOT / "Cargo.lock"))
        browser = self.browser + r"\chromium_headless_shell-1234\chrome-headless-shell-win64"
        for n, name in enumerate(("ui.cjs", "media_ui.cjs", "visual_ui.cjs")):
            parent = "node" if not n else f"node.{n}"
            self.log(parent, f'#Command: "{self.roots["node"]}\\bin\\node.exe" tests/{name}',
                     str(ROOT / "tests" / name), self.roots["playwright"] + r"\playwright\index.js")
            if n == 2:
                parent = "node.77"
            self.log(parent + "-chrome-headless-shell", f'#Command: "{browser}\\chrome-headless-shell.exe"',
                     browser + r"\icudtl.dat")
        with self.assertRaisesRegex(ValueError, "visual_ui.cjs"):
            self.check("test", ui=True)
        self.log("node.2-chrome-headless-shell", f'#Command: "{browser}\\chrome-headless-shell.exe"',
                 browser + r"\icudtl.dat")
        self.assertEqual("passed", self.check("test", ui=True)["status"])
        legacy = self.browser + r"\chromium_headless_shell-1234\chrome-win"
        self.log("node.1-headless_shell", r'#Command: "C:\other\headless_shell.exe"', r"C:\other\icudtl.dat")
        with self.assertRaisesRegex(ValueError, "media_ui.cjs"):
            self.check("test", ui=True)
        self.log("node.1-chrome-headless-shell").unlink()
        self.log("node.1-headless_shell", f'#Command: "{legacy}\\headless_shell.exe"', legacy + r"\icudtl.dat")
        self.log("node.1-headless_shell.987").write_bytes(b"")
        self.assertEqual("passed", self.check("test", ui=True)["status"])

    def test_orphan_read_before_the_first_header_is_not_discarded(self):
        self.cold()
        self.log("rc", r"C:\other\orphan.rc", self.rc, r"C:\src\probe.rc")
        with self.assertRaises(ValueError):
            self.check()

    def test_corrupt_log_or_missing_log_stops_the_run(self):
        self.cold()
        # A Chromium child may leave a BOM-only file; it must contribute no evidence.
        self.log("node-chrome-headless-shell")
        self.check()
        self.log("link", self.link, suffix=7).write_bytes(b"\xff\xfe\x00")
        with self.assertRaises(ValueError):
            self.check()
        with tempfile.TemporaryDirectory(dir=self.logs) as empty:
            with self.assertRaises(ValueError):
                self.audit(Path(empty), [], self.record, "doctor")

    def test_control_requires_one_child_reading_all_the_known_files(self):
        command = f'#Command: "{sys.executable}" -S -c'
        files = [r"C:\known\vector", r"C:\known\libcmt.lib"]
        self.log("python", command, files[0], command, files[1])
        with self.assertRaises(ValueError):
            self.control(self.logs, files)
        self.log("python", command, *files)
        self.control(self.logs, files)

    def test_tracker_diagnostic_rejects_zero_exit(self):
        with patch("subprocess.Popen") as start, patch.object(sys, "stdout", SimpleNamespace(buffer=io.BytesIO())):
            process = start.return_value.__enter__.return_value
            process.stdout = [b"Tracker : error FTK2009 missing path\n"]
            process.returncode = 0
            with self.assertRaisesRegex(ValueError, "跟踪记录不完整"):
                self.tracked([], {})


class AuditReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=directory(ROOT, ".work", create=True))
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "Cargo.lock").write_text("locked")
        self.args = SimpleNamespace(action="build", offline=True)
        self.profile = profiles.system()
        self.result = {"status": "failed", "covered": ["资源编译"], "missing": ["项目链接"],
                       "unobserved": [], "controls": 5, "private": str(self.root)}
        for method, value in (("host_info", {}), ("probe", "")):
            mock = patch.object(reports, method, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def build(self, args):
        reports.record(self.root, args, {}, self.profile, {}, 0)
        return 0

    def test_build_success_and_failed_audit_remain_distinct(self):
        run, _ = reports.begin_audit(self.root, "build")
        with patch.dict(os.environ, CLOUD_DRIVE_AUDIT_RUN=run):
            reports.operation(self.root, self.args, self.build)
        reports.finish_audit(self.root, run, self.result)
        latest = reports.latest(self.root)
        self.assertEqual(latest["status"], 0)
        self.assertEqual(latest["audit"]["status"], "failed")
        self.assertEqual(latest["audit"]["missing"], ["项目链接"])
        self.assertNotIn("private", json.dumps(latest))
        self.assertEqual(latest["source"]["lock"], reports._source(self.root, None)["lock"])
        reports.operation(self.root, self.args, self.build)
        with self.assertRaises(ValueError):
            reports.finish_audit(self.root, run, self.result)
        self.assertEqual(reports.latest(self.root)["audit"]["status"], "not_run")

    def test_preflight_control_failure_and_old_reports(self):
        reports.operation(self.root, self.args, self.build)
        folder = self.root / ".local/reports"
        path = folder / "latest.json"
        old = json.loads(path.read_text(encoding="utf-8"))
        old.pop("audit")
        path.write_text(json.dumps(old), encoding="utf-8")
        self.assertEqual(reports.latest(self.root)["audit"]["status"], "unknown")
        run, _ = reports.begin_audit(self.root, "doctor --ui")
        reports.finish_audit(self.root, run, self.result)
        attempt = reports.latest(self.root)
        self.assertEqual(attempt["scope"], "doctor --ui")
        self.assertIsNone(attempt["status"])
        self.assertEqual(attempt["audit"]["status"], "failed")
        with self.assertRaises(ValueError):
            reports.operation(self.root, self.args, lambda args: int("preflight failed"))
        self.assertNotEqual(reports.latest(self.root)["status"], 0)
        self.assertEqual(reports.latest(self.root)["phase"], "preflight")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), old)

    def test_preflight_keeps_only_observed_versions_and_active_sources(self):
        def inspect(args):
            args.observed_host = {"sdk": "10.0.123.0"}
            args.observed_versions = {"cargo": "cargo 1.90.0", "unknown": "private",
                                      "rustc": "rustc 1.90.0\npath: /private"}
            return 0 if args.action == "doctor" else 1
        for action in ("doctor", "build"):
            self.args.action = action
            reports.operation(self.root, self.args, inspect)
            record = reports.latest(self.root)
            self.assertEqual(record["scope"], action)
            self.assertEqual(record["host"]["sdk"], "10.0.123.0")
            self.assertEqual(record["tools"]["cargo"], "1.90.0")
            self.assertEqual(record["sources"]["rust"], "system")
            self.assertNotIn("private", json.dumps(record))
            self.assertEqual(record["source"]["lock"], reports._source(self.root, None)["lock"])

    def test_failed_selection_cannot_show_an_earlier_succeeded_build(self):
        reports.operation(self.root, self.args, self.build)
        (self.root / ".local/settings.json").write_text('{"active":"lost"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            reports.begin_audit(self.root, "build")
        latest = reports.latest(self.root)
        self.assertIsNone(latest["status"])
        self.assertEqual(latest["audit"]["status"], "failed")
