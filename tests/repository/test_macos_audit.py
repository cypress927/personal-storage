"""Replay macOS tool checks without requiring a second sandbox inside the full suite."""
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools.repository import environment, macos_audit, profiles


class MacAuditTests(unittest.TestCase):
    def test_control_rejects_a_readable_file(self):
        with self.assertRaisesRegex(ValueError, "隔离未生效"):
            macos_audit.control(__file__)

    def test_clang_and_module_success_alone_cannot_prove_rust_or_cargo(self):
        root = Path(__file__).resolve().parents[2]
        paths = {part: root / "selected" / part for part in profiles.BUILD}
        child = {"CARGO_HOME": str(root / "selected"), "RUSTY_V8_ARCHIVE": str(paths["v8"] / "file.gz")}

        def metadata(base):
            return json.dumps(dict(packages=[dict(manifest_path=str(folder / "Cargo.toml"))
                                             for folder in (root, base / "crate")]))

        with patch.object(macos_audit, "program_path"), patch.object(environment, "probe") as probe:
            probe.return_value = str(root / "outside")
            with self.assertRaisesRegex(ValueError, "Rust"):
                macos_audit.check_bindings(root, child, paths)
            probe.side_effect = [str(paths["rust"]), metadata(root / "other")]
            with self.assertRaisesRegex(ValueError, "Cargo"):
                macos_audit.check_bindings(root, child, paths)
            probe.side_effect = [str(paths["rust"]), metadata(paths["cargo"])]
            self.assertIn("Cargo 依赖源码", macos_audit.check_bindings(root, child, paths))

    def test_v8_must_actually_read_the_selected_archive(self):
        work = Path(__file__).resolve().parents[2] / ".work"
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as name:
            build = Path(name)
            log = build / "v8/abc/run/stdout"
            log.parent.mkdir(parents=True)
            selected = build / "selected"
            log.write_text(f"static lib URL: {selected / 'v8.a.gz'}", encoding="utf-8")
            self.assertFalse(macos_audit.v8_reads(build, selected))
            log.write_text(f"Detected GZIP archive: {selected / 'v8.a.gz'}", encoding="utf-8")
            self.assertTrue(macos_audit.v8_reads(build, selected))
            other = build / "v8-abc/output"
            other.parent.mkdir()
            other.write_text("Detected GZIP archive: /other/v8.a.gz", encoding="utf-8")
            self.assertFalse(macos_audit.v8_reads(build, selected))

    def test_missing_session_or_incomplete_bindings_do_not_pass(self):
        root = Path(__file__).resolve().parents[2]
        result = dict(scope=profiles.FULL, status=0, bindings=["V8 静态库"])
        summary = {}
        with patch.object(macos_audit, "isolation", return_value=(["sandbox"], {})), \
                patch.object(macos_audit.subprocess, "run", return_value=SimpleNamespace(returncode=0)), \
                patch.object(macos_audit, "load", return_value=result):
            with self.assertRaisesRegex(ValueError, "缺少"):
                macos_audit.run(root, root, ["worker"], summary)
        self.assertEqual(summary["status"], "incomplete")
        self.assertIn("本轮 Chromium", summary["missing"])
        self.assertIn("Cargo 依赖源码", summary["missing"])
