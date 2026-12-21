"""Module scope, material isolation and limits on what a retry may execute."""
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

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
        self.assertEqual(suites.parts(args.modules), ("rust", "cargo"))
        self.assertEqual(suites.parts(suites.select(["repo", "docs"])), ())
        self.assertEqual(suites.parts(suites.select(["layout"])), ("rust", "cargo", "node", "playwright", "browser"))
        self.assertEqual(suites.parts(suites.select(["fmt"])), ("rust", "cargo"))
        self.assertEqual(suites.materials(suites.select(["visual-models"])), ("ffmpeg", "clip"))
        self.assertEqual(suites.materials(suites.select(["speech"])), ("speech", "whisper"))

    def test_only_runs_the_chosen_group_or_explicit_modules(self):
        core = repo.parse(["test", "--core", "--jobs", "2"]).modules
        self.assertEqual([m.id for m in core], ["build", "files", "trash", "library", "collections"])
        self.assertEqual(suites.parts(core), ("rust", "cargo"))
        models = repo.parse(["test", "--models"]).modules
        self.assertEqual([m.id for m in models], ["build", "video-models", "visual-models", "speech"])
        self.assertCountEqual(suites.parts(models), ["rust", "cargo", "ffmpeg", "faces", "clip", "speech", "whisper"])
        self.assertEqual(repo.parse(["test", "--only", "files,trash，library", "collections"]).modules, core)

    def test_full_covers_every_scenario_once_but_selecting_all_is_still_local(self):
        full = suites.preset(True, "all", True)
        covered = [key for m in full for key in m.covers]
        self.assertCountEqual([m.id for m in full] + covered, suites.BY_ID.keys())
        self.assertCountEqual(suites.parts(full), ("rust", "cargo", "node", "playwright", "browser",
                                                "ffmpeg", "speech", "whisper", "rclone", "faces", "clip", "fixtures"))
        self.assertNotIn("decode", {m.id for m in suites.preset(True, "all", False)})
        args = repo.parse(["test", "--only", *suites.BY_ID])
        self.assertEqual(args.modules, full)
        self.assertFalse(args.full)
        self.assertFalse(any(m.assets or "browser" in m.resources for m in suites.preset(False, None, False)))

    def test_invalid_selection_never_enters_repository_lock(self):
        for opts in (["--core", "--models"], ["--models", "--ui"], ["--only", "docs,"],
                     ["--only"], ["--only", "../build"], ["--failed", "--ui"], ["--full", "--failed"],
                     ["--list", "--only", "repo"], ["--only", "docs", "--filter", "a"],
                     ["--jobs", "3"], ["--only", "docs", "--jobs", "0"], ["--all", "--jobs", "9"]):
            with self.subTest(opts=opts), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                repo.parse(["test", *opts])
        with patch.object(repo, "repository_lock", side_effect=AssertionError("lock")):
            self.assertEqual(repo.execute(["test", "--list"]), 0)

    def test_non_browser_modules_have_no_tool_probes(self):
        modules = suites.select(["docs", "repo", "fmt", "library"])
        with patch.object(environment, "probe", side_effect=AssertionError("probe")):
            self.assertEqual(environment.browser_issues(self.root, {}, modules, strict=False), {})

    def test_failed_browser_check_only_blocks_its_consumers_unless_required(self):
        modules = suites.select(["layout", "docs", "repo"])
        with patch.object(environment, "check_browser", side_effect=ValueError("no browser")):
            issues = environment.browser_issues(self.root, {}, modules, strict=False)
            self.assertEqual(issues, {"layout": "no browser"})
            with self.assertRaisesRegex(ValueError, "no browser"):
                environment.browser_issues(self.root, {}, modules, strict=True)

    def test_missing_windows_cargo_executable_only_affects_cargo_tasks(self):
        modules = suites.select(["docs", "clippy"])
        with patch.object(environment, "executable", side_effect=FileNotFoundError("no cargo")):
            tasks = suites.tasks(modules, {}, self.root, False)
        self.assertEqual([(t.id, t.problem) for t in tasks], [("docs", ""), ("clippy", "no cargo")])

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
                patch.object(repo, "run_suite", return_value=0):
            self.assertEqual(repo.run_action(args), 0)
        self.assertEqual([m.id for m in args.modules], ["build", "library", "jobs"])
        attempt(("/tmp/execute", "failed"))
        with self.assertRaisesRegex(ValueError, "有效的测试模块"):
            suites.retry_ids(self.root)
        attempt(("library", "passed"))
        with self.assertRaisesRegex(ValueError, "没有失败"):
            suites.retry_ids(self.root)
