"""Module scope, material isolation and limits on what a retry may execute."""
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import repo
from tools.repository import delivery, environment, profiles, real, reports, suites


class SuiteTests(unittest.TestCase):
    def setUp(self):
        repo.ensure(repo.WORK)
        folder = tempfile.TemporaryDirectory(dir=repo.WORK)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        out = redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def test_selection_is_canonical_and_expands_only_real_dependencies(self):
        args = repo.parse(["test", "--only", "search", "library", "search", "--jobs", "1"])
        self.assertEqual([m.id for m in args.modules], ["build", "library", "search"])
        self.assertEqual(suites.parts(args.modules), profiles.build_parts())
        self.assertEqual(suites.parts(suites.select(["repo", "docs"])), ())
        self.assertEqual(suites.parts(suites.select(["repo-ui"])), profiles.UI)
        self.assertEqual(suites.parts(suites.select(["fmt"])), ("rust",))
        self.assertEqual(suites.materials(suites.select(["visual-models"])), ("ffmpeg", "clip"))
        self.assertEqual(suites.materials(suites.select(["speech"])), ("speech",))
        self.assertEqual([m["id"] for m in suites.catalog()], list(suites.BY_ID))

    def test_full_covers_every_scenario_once_but_selecting_all_is_still_local(self):
        full = suites.preset(True, "all", True)
        covered = [key for m in full for key in m.covers]
        self.assertCountEqual([m.id for m in full] + covered, suites.BY_ID.keys())
        self.assertCountEqual(suites.parts(full), profiles.available_components())
        self.assertNotIn("decode", {m.id for m in suites.preset(True, "all", False)})
        args = repo.parse(["test", "--only", *suites.BY_ID])
        self.assertEqual(args.modules, full)
        self.assertFalse(args.full)
        self.assertEqual(reports._scope(args), "test --only")
        self.assertFalse(any(m.assets or "browser" in m.resources for m in suites.preset(False, None, False)))

    def test_invalid_selection_never_enters_repository_lock(self):
        for opts in (["--only"], ["--only", "../build"], ["--failed", "--ui"], ["--full", "--failed"],
                     ["--list", "--only", "repo"], ["--only", "docs", "--filter", "a"],
                     ["--jobs", "3"], ["--only", "docs", "--jobs", "0"], ["--all", "--jobs", "9"]):
            with self.subTest(opts=opts), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                repo.parse(["test", *opts])
        with patch.object(repo, "repository_lock", side_effect=AssertionError("lock")):
            self.assertEqual(repo.execute(["test", "--list"]), 0)

    def test_python_modules_never_probe_rust_or_browser_or_v8(self):
        args = repo.parse(["test", "--only", "docs", "repo"])
        with patch.object(environment, "required_tools", side_effect=AssertionError("probe")):
            prepare = Mock(side_effect=AssertionError("V8"))
            profile, versions = environment.preflight(self.root, args, {}, prepare, suite=True)
        self.assertEqual((profile["name"], versions, args.problems), ("system", {}, {}))

    def test_failed_browser_preflight_does_not_block_other_selected_modules(self):
        args = repo.parse(["test", "--only", "repo-ui", "docs", "repo"])
        with patch.object(environment, "required_tools", side_effect=ValueError("no browser")):
            environment.preflight(self.root, args, {}, None, suite=True)
        self.assertEqual(args.problems, {"repo-ui": "no browser"})

    def test_v8_failure_does_not_block_formatting(self):
        args = repo.parse(["test", "--only", "fmt", "library", "--only", "docs"])
        self.assertEqual(args.only, ["fmt", "library", "docs"])
        with patch.object(environment, "required_tools", return_value={}), patch.object(environment, "bind_build"):
            prepare = Mock(side_effect=ValueError("V8"))
            environment.preflight(self.root, args, {}, prepare, suite=True)
        self.assertEqual(args.problems, {"build": "V8"})

    def test_missing_windows_clippy_executable_only_affects_clippy(self):
        def lookup(env, name):
            if name == "cargo-clippy":
                raise FileNotFoundError(name)
            return name

        issues = {}
        with patch.object(environment, "executable", side_effect=lookup), patch.object(
                environment, "probe", return_value="rustc 1.0.0\nhost: x86_64-pc-windows-msvc"):
            versions = environment.required_tools(self.root, {}, True, False, problems=issues)
        self.assertEqual(list(issues), ["clippy"])
        self.assertIn("cargo", versions)

    def test_sdk_failure_does_not_block_formatting(self):
        args = repo.parse(["test", "--only", "fmt", "library"])
        with patch.object(environment, "required_tools", return_value={}), patch.object(
                environment, "bind_build", side_effect=ValueError("SDK")):
            environment.preflight(self.root, args, {"PATH": ""}, None, suite=True)
        self.assertEqual(args.problems, {"build": "SDK"})

    def test_missing_material_is_local_to_its_consumers_and_never_downloaded(self):
        args = repo.parse(["test", "--only", "visual-models", "docs", "repo"])
        with patch.object(real.assets, "local_source", return_value=None), \
                patch.object(real.assets, "collect", side_effect=AssertionError("download")):
            problems = real.stage(self.root, {}, args, self.root, args.modules, strict=False)
        self.assertEqual(list(problems), ["visual-models"])
        self.assertIn("ffmpeg", problems["visual-models"])
        self.assertIn("clip", problems["visual-models"])

    def test_retry_is_local_revalidates_ids_and_restores_build_dependency(self):
        def attempt(scope, time, rows):
            reports.publish_execution(self.root, dict(scope=scope, time=time, status=1, environment="system",
                                      modules=[dict(id=key, status=state) for key, state in rows]))

        with self.assertRaisesRegex(ValueError, "没有"):
            reports.retry_ids(self.root, "system")
        attempt("test --only", "01", [("repo", "failed")])
        attempt("test --full", "02", [("build", "passed"), ("library", "failed"), ("jobs", "blocked"),
                                      ("docs", "stopped")])
        args = repo.parse(["test", "--failed", "--jobs", "1"])
        with patch.object(repo, "ROOT", self.root), patch.object(repo, "WORK", self.root / ".work"), \
                patch.object(reports, "operation", return_value=0), \
                patch.object(delivery, "full_test", side_effect=AssertionError("qualification")):
            self.assertEqual(repo.run_action(args), 0)
        self.assertEqual([m.id for m in args.modules], ["build", "library", "jobs"])
        self.assertEqual(reports._scope(args), "test --only")
        with self.assertRaisesRegex(ValueError, "其他环境"):
            reports.retry_ids(self.root, "another")
        attempt("test --only", "03", [("/tmp/execute", "failed")])
        with self.assertRaisesRegex(ValueError, "有效的测试模块"):
            reports.retry_ids(self.root, "system")
        attempt("test --only", "04", [("library", "passed")])
        with self.assertRaisesRegex(ValueError, "没有失败"):
            reports.retry_ids(self.root, "system")

    def test_partial_rows_or_a_stopped_module_cannot_qualify_even_on_exit_zero(self):
        rows = [dict(id=m.id, status="passed") for m in suites.preset(True, "all", True)]
        for partial in (rows[1:], rows[:-1] + [dict(rows[-1], status="stopped")], []):
            with self.assertRaisesRegex(ValueError, "未全部通过"):
                delivery._finish_test(self.root, "x", {"modules": partial})
