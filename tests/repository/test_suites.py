"""Module scope, material isolation and limits on what a retry may execute."""
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import repo
from tools.repository import environment, real, suites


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
        self.assertEqual(suites.parts(args.modules), ("rust", "cargo", "v8"))
        self.assertEqual(suites.parts(suites.select(["repo", "docs"])), ())
        self.assertEqual(suites.parts(suites.select(["repo-ui"])), ("node", "playwright", "browser"))
        self.assertEqual(suites.parts(suites.select(["fmt"])), ("rust",))
        self.assertEqual(suites.materials(suites.select(["visual-models"])), ("ffmpeg", "clip"))
        self.assertEqual(suites.materials(suites.select(["speech"])), ("speech",))
        self.assertEqual([m["id"] for m in suites.catalog()], list(suites.BY_ID))

    def test_full_covers_every_scenario_once_but_selecting_all_is_still_local(self):
        full = suites.preset(True, "all", True)
        covered = [key for m in full for key in m.covers]
        self.assertCountEqual([m.id for m in full] + covered, suites.BY_ID.keys())
        self.assertCountEqual(suites.parts(full), ("rust", "cargo", "v8", "node", "playwright", "browser",
                                                "ffmpeg", "speech", "rclone", "faces", "clip", "fixtures"))
        self.assertNotIn("decode", {m.id for m in suites.preset(True, "all", False)})
        args = repo.parse(["test", "--only", *suites.BY_ID])
        self.assertEqual(args.modules, full)
        self.assertFalse(args.full)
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
            versions = environment.preflight(self.root, args, {}, prepare, suite=True)
        self.assertEqual((versions, args.problems), ({}, {}))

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

    def test_missing_material_is_local_to_its_consumers_and_never_downloaded(self):
        args = repo.parse(["test", "--only", "visual-models", "docs", "repo", "--offline"])
        with patch.object(real.assets, "local_source", return_value=None), \
                patch.object(real.assets.subprocess, "run", side_effect=AssertionError("download")):
            problems = real.stage(self.root, {}, args, self.root, args.modules, strict=False)
        self.assertEqual(list(problems), ["visual-models"])
        self.assertIn("ffmpeg", problems["visual-models"])
        self.assertIn("clip", problems["visual-models"])

    def test_retry_is_local_revalidates_ids_and_restores_build_dependency(self):
        def attempt(*rows):
            suites.record_results(self.root, [dict(id=key, status=state) for key, state in rows])

        with self.assertRaisesRegex(ValueError, "没有"):
            suites.retry_ids(self.root)
        attempt(("repo", "failed"))
        attempt(("build", "passed"), ("library", "failed"), ("jobs", "blocked"), ("docs", "stopped"))
        args = repo.parse(["test", "--failed", "--jobs", "1"])
        with patch.object(repo, "ROOT", self.root), patch.object(repo, "WORK", self.root / ".work"), \
                patch.object(repo, "compile_action", return_value=0):
            self.assertEqual(repo.run_action(args), 0)
        self.assertEqual([m.id for m in args.modules], ["build", "library", "jobs"])
        attempt(("/tmp/execute", "failed"))
        with self.assertRaisesRegex(ValueError, "有效的测试模块"):
            suites.retry_ids(self.root)
        attempt(("library", "passed"))
        with self.assertRaisesRegex(ValueError, "没有失败"):
            suites.retry_ids(self.root)
