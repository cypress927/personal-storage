"""Local Git actions, using only disposable repositories under .work."""
import argparse
import contextlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools.repository import vcs


@unittest.skipUnless(shutil.which("git"), "本机未安装 Git")
class VersionTests(unittest.TestCase):
    def setUp(self):
        work = Path(__file__).resolve().parents[2] / ".work"
        work.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=work, prefix="git-test-")
        self.addCleanup(directory.cleanup)
        here = Path(directory.name)
        self.root = here / "测试 checkout"
        self.root.mkdir()
        (self.root / ".work").mkdir()
        # Never inherit the caller's Git overrides. On Windows a restored empty
        # GIT_CONFIG_VALUE_n may disappear while GIT_CONFIG_COUNT survives.
        clean = {k: v for k, v in os.environ.items()
                 if not k.startswith("GIT_") or k in ("GIT_EXEC_PATH", "GIT_TEMPLATE_DIR")}
        env = patch.dict(os.environ, clean, clear=True, HOME=str(here), GIT_CONFIG_NOSYSTEM="1",
                         GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file",
                         TMPDIR=str(here), TMP=str(here), TEMP=str(here))
        env.start()
        self.addCleanup(env.stop)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "tester")
        self.git("config", "core.autocrlf", "false")
        self.script = self.root / "程序"
        self.script.write_bytes(b"original")
        self.script.chmod(0o755)
        self.git("add", "程序")
        self.git("update-index", "--chmod=+x", "程序")
        self.git("commit", "-qm", "first")
        self.parser = argparse.ArgumentParser()
        vcs.add_parser(self.parser.add_subparsers())
        self.sha = self.git("rev-parse", "HEAD")

    def git(self, *command):
        return subprocess.check_output(["git", *command], cwd=self.root, text=True).strip()

    def action(self, *argv):
        # Keep expected Git diagnostics (e.g. a refused non-fast-forward pull)
        # out of the ordinary project-wide test output.
        run = subprocess.run

        def quiet(*args, **kwargs):
            kwargs.setdefault("stdout", subprocess.PIPE)
            kwargs.setdefault("stderr", subprocess.PIPE)
            return run(*args, **kwargs)

        with contextlib.redirect_stdout(io.StringIO()), patch.object(subprocess, "run", quiet):
            return vcs.run(self.root, self.parser.parse_args(["git", *argv]))

    def test_revision_uses_only_the_supplied_tool_path_and_preserves_it(self):
        selected = self.root / ".work"
        env = {"PATH": str(selected), "GIT_DIR": "ignored"}
        self.assertEqual(vcs.revision(self.root, env), "unknown")
        git = selected / ("git.exe" if os.name == "nt" else "git")
        git.touch(mode=0o755)
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, self.sha.encode())) as run:
            self.assertEqual(vcs.revision(self.root, env), self.sha)
        self.assertEqual(Path(run.call_args.args[0][0]), git)
        self.assertNotIn("GIT_DIR", run.call_args.kwargs["env"])
        self.assertEqual(env, {"PATH": str(selected), "GIT_DIR": "ignored"})

    def test_export_and_snapshot_are_independent_of_user_files(self):
        self.assertEqual(vcs.revision(self.root), self.sha)
        self.assertEqual(vcs.revision(self.root / ".work"), "unknown")
        dest = self.root / ".work" / "source"
        dest.mkdir()
        (self.root / "local.env").write_bytes(b"token")
        self.assertEqual(vcs.snapshot(self.root, dest)["version"], self.sha)
        self.assertEqual(list(dest.iterdir()), [dest / "程序"])
        self.assertEqual((dest / "程序").read_bytes(), b"original")
        if os.name != "nt":
            self.assertTrue(os.access(dest / "程序", os.X_OK))
        self.script.write_bytes(b"private")
        other = self.root / ".work" / "second"
        other.mkdir()
        with self.assertRaises(ValueError):
            vcs.snapshot(self.root, other)
        for _ in range(2):
            self.assertEqual(self.action("export"), 0)
        path = self.root / "resources" / "exports" / f"source-{self.sha}.zip"
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(archive.namelist(), ["程序"])
            self.assertEqual(archive.read("程序"), b"original")
        path.write_bytes(b"user data")
        with self.assertRaises(ValueError):
            self.action("export")
        self.assertEqual(path.read_bytes(), b"user data")

    def test_protected_files_and_refs(self):
        (self.root / "resources").mkdir()
        secret = self.root / "resources" / "bundle"
        secret.write_bytes(b"private")
        self.git("add", "-f", "resources/bundle")
        with self.assertRaises(ValueError):
            self.action("commit", "-m", "wrong")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.sha)
        self.git("commit", "-qm", "manual")
        with self.assertRaises(ValueError):
            self.action("export")
        with self.assertRaises(ValueError):
            self.action("switch", "--", "--discard-changes")
        with self.assertRaises(ValueError):
            self.action("push", "https://example.invalid/private")
        # Deleting the file at the branch tip does not remove it from history.
        secret.unlink()
        self.git("commit", "-qam", "remove")
        self.git("remote", "add", "origin", str(self.root.parent / "not-reached.git"))
        with self.assertRaises(ValueError):
            self.action("push")

    def test_export_rejects_links(self):
        try:
            (self.root / "resources").symlink_to(self.root.parent, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("此 Windows 账号无创建符号链接权限")
            raise
        with self.assertRaises(ValueError):
            self.action("export")
        self.assertFalse((self.root.parent / "exports").exists())
        (self.root / "resources").unlink()
        self.git("config", "core.symlinks", "true")
        (self.root / "unexpected").symlink_to("../outside")
        self.git("add", "unexpected")
        self.git("commit", "-qm", "link")
        with self.assertRaises(ValueError):
            self.action("export")

    def test_switch_commit_merge_and_detach(self):
        self.assertEqual(self.action("create", "codex/example"), 0)
        self.script.write_bytes(b"staged")
        self.git("add", "程序")
        self.script.write_bytes(b"unstaged")
        self.assertEqual(self.action("commit", "-m", "staged only"), 0)
        self.assertEqual(self.git("show", "HEAD:程序"), "staged")
        self.assertEqual(self.script.read_bytes(), b"unstaged")
        self.git("restore", "程序")
        self.assertEqual(self.action("switch", "main"), 0)
        self.assertEqual(self.action("merge", "codex/example"), 0)
        self.assertEqual(self.script.read_bytes(), b"staged")
        self.assertEqual(self.action("detach", self.sha), 0)
        self.assertEqual(vcs.revision(self.root), self.sha)
        self.assertEqual(self.action("switch", "main"), 0)

    def test_remote_is_explicit_same_branch_and_fast_forward_only(self):
        bare = self.root.parent / "remote.git"
        self.git("init", "-q", "--bare", str(bare))
        self.git("remote", "add", "origin", str(bare))
        self.assertEqual(self.action("push"), 0)
        self.assertEqual(self.action("fetch"), 0)
        self.git("branch", "start")
        self.script.write_bytes(b"advance")
        self.git("commit", "-qam", "advance")
        self.assertEqual(self.action("push"), 0)
        self.git("switch", "-q", "start")
        self.git("branch", "-M", "main")
        self.assertEqual(self.action("pull"), 0)
        self.assertEqual(self.script.read_bytes(), b"advance")
        self.script.write_bytes(b"more")
        self.git("commit", "-qam", "more")
        self.assertEqual(self.action("push"), 0)
        self.git("switch", "-qc", "different", "HEAD~1")
        self.git("branch", "-M", "main")
        self.script.write_bytes(b"local")
        self.git("commit", "-qam", "diverged")
        before = vcs.revision(self.root)
        self.assertNotEqual(self.action("pull"), 0)
        self.assertEqual(vcs.revision(self.root), before)
        self.assertEqual(self.script.read_bytes(), b"local")

    def test_stage_explicit_files_and_undo_without_touching_content(self):
        (self.root / "data").mkdir()
        (self.root / "data/secret").write_bytes(b"private")
        self.script.write_bytes(b"pending")
        for name in (".", "../a", "data", "data/secret", "*", "missing"):
            with self.assertRaises(ValueError):
                self.action("stage", name)
        self.assertEqual(self.action("stage", "程序"), 0)
        self.assertEqual(self.git("show", ":程序"), "pending")
        self.assertEqual(self.action("unstage", "程序"), 0)
        self.assertEqual(self.git("show", ":程序"), "original")
        self.assertEqual(self.script.read_bytes(), b"pending")
        self.script.unlink()
        self.assertEqual(self.action("stage", "程序"), 0)
        self.assertEqual(self.git("ls-files"), "")

    def test_menu_confirmation(self):
        self.assertEqual(vcs.plan(lambda *_: "0"), [])
        self.assertEqual(vcs.plan(lambda *_: "1"), ["git", "status"])
        with patch("builtins.input", return_value="origin"):
            self.assertEqual(vcs.plan(unittest.mock.Mock(side_effect=["15", "0"])), [])
            self.assertEqual(vcs.plan(unittest.mock.Mock(side_effect=["15", "1"])), ["git", "push", "origin"])
