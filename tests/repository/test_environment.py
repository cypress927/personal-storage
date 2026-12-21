"""Preflight system tools in disposable project directories."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import repo
from tools.repository import environment


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        repo.ensure(repo.WORK)
        temp = tempfile.TemporaryDirectory(dir=repo.WORK)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / ".work").mkdir()

    def test_doctor_only_asks_the_installed_tools_for_versions(self):
        with patch.object(environment, "executable", side_effect=lambda env, name: name), \
                patch.object(environment, "probe", return_value="1.0") as probe, \
                patch.object(repo, "build_environment", return_value={}), patch("builtins.print"):
            self.assertEqual(repo.doctor(repo.parse(["doctor"])), 0)
        self.assertEqual([call.args[2:] for call in probe.call_args_list],
                         [("rustc", "--version"), ("cargo", "--version")])

    def test_missing_cargo_preserves_previous_release(self):
        for filename in ("repo.py", "Cargo.lock", "Cargo.toml"):
            path = self.root / filename
            path.parent.mkdir(exist_ok=True)
            shutil.copyfile(repo.ROOT / filename, path)
        shutil.copytree(repo.ROOT / "tools/repository", self.root / "tools/repository")
        executable = self.root / "dist" / repo.PROGRAM
        executable.parent.mkdir()
        executable.write_bytes(b"old")
        env = dict(os.environ, PATH="", RUSTUP_HOME=str(self.root), CARGO_HOME=str(self.root))
        result = subprocess.run([sys.executable, "-B", "repo.py", "build", "--offline"],
                                cwd=self.root, env=env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"Traceback", result.stderr)
        self.assertEqual(executable.read_bytes(), b"old")

    def test_browser_is_checked_before_a_release_and_uses_the_project_cache(self):
        core = self.root / ".work/node_modules/playwright-core"
        core.mkdir(parents=True)
        package = core / "package.json"
        package.write_text('{"version":"1.62.1","engines":{"node":">=20"}}')
        (core / "browsers.json").write_text(
            '{"browsers":[{"name":"chromium-headless-shell","revision":"1234"}]}')
        cache = self.root / ".work/browser"
        env = {"PLAYWRIGHT_BROWSERS_PATH": ".work/browser"}
        with patch.object(environment, "probe", return_value=str(package)):
            with self.assertRaisesRegex(ValueError, "Chromium"):
                environment.browser_tools(self.root, env, "node", "v20.1.0")
            shell = cache / "chromium_headless_shell-1234"
            shell.mkdir(parents=True)
            (shell / "chrome-headless-shell.exe").touch()
            result = environment.browser_tools(self.root, env, "node", "v20.1.0")
        self.assertEqual(result, {"playwright": "1.62.1", "chromium": "1234"})
        self.assertEqual(env["PLAYWRIGHT_BROWSERS_PATH"], str(cache))
        self.assertIn(str(core.parent), env["NODE_PATH"].split(os.pathsep))
        # A new terminal or a GUI launch does not inherit the installation shell's variables.
        project = self.root / ".work/ms-playwright"
        cache.rename(project)
        with patch.object(environment, "probe", return_value=str(package)):
            fresh = {}
            environment.browser_tools(self.root, fresh, "node", "v20.1.0")
            self.assertEqual(fresh["PLAYWRIGHT_BROWSERS_PATH"], str(project))
            with self.assertRaisesRegex(ValueError, "Chromium"):
                environment.browser_tools(self.root, env, "node", "v20.1.0")
            with self.assertRaisesRegex(ValueError, "Node.js 20"):
                environment.browser_tools(self.root, {}, "node", "v18.0.0")
            (core / "browsers.json").write_text('{"browsers":null}')
            with self.assertRaisesRegex(ValueError, "浏览器清单"):
                environment.browser_tools(self.root, {}, "node", "v20.1.0")
