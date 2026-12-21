"""Exercise a private copy of repo.py. Never invokes Cargo or the real clean."""
import base64
import hashlib
import json
from contextlib import redirect_stdout
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


REPO = Path(__file__).resolve().parents[1]
WORK = REPO / ".work"
sys.path.insert(0, str(REPO))


def write(path, content=b"keep"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        # Mock CLI choices independently of the outer test runner's policy.
        network = patch.dict(os.environ, CARGO_NET_OFFLINE="false")
        network.start()
        self.addCleanup(network.stop)
        WORK.mkdir(exist_ok=True)
        info = WORK.lstat()
        if (not stat.S_ISDIR(info.st_mode) or os.path.ismount(WORK)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            self.fail("测试目录必须是项目内的普通目录")
        scratch = tempfile.TemporaryDirectory(prefix="repo-check-", dir=WORK)
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)
        self.root = self.scratch / "云盘 build"
        self.root.mkdir()
        self.script = self.root / "repo.py"
        shutil.copyfile(REPO / "repo.py", self.script)
        shutil.copytree(REPO / "tools/repository", self.root / "tools/repository")
        shutil.copyfile(REPO / "tools/__init__.py", self.root / "tools/__init__.py")
        # The script must derive all paths from its copy, even from another cwd.
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.scratch)
        spec = importlib.util.spec_from_file_location("isolated_repo", self.script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.repo = module
        for name, value in (("check_browser", {}), ("executable", None)):
            mock = patch.object(module.environment, name, return_value=value)
            method = mock.start()
            if name == "executable":
                method.side_effect = lambda env, program: program
            self.addCleanup(mock.stop)
        self.assertEqual(module.ROOT, self.root)
        self.assertEqual(module.WORK, self.root / ".work")
        self.assertEqual(module.TARGET, module.WORK / "target")
        self.assertEqual(module.DIST, self.root / "dist")
        self.assertIn(module.PROGRAM, ("cloud-drive", "cloud-drive.exe"))
        self.output = module.DIST / module.PROGRAM
        self.stale = module.TARGET / "debug" / "old-artifact"
        self.protected = [
            write(self.root / module.PROGRAM, b"running"),
            write(self.root / "data/state/drive.sqlite3"),
            write(module.WORK / "cargo/registry/cache/fixture"),
            write(module.DIST / "data/state/drive.sqlite3"),
            write(module.DIST / "data/objects/object"),
            write(module.DIST / "other.txt"),
            write(self.scratch / "data/private"),
        ]

    def tearDown(self):
        for path in self.protected:
            self.assertEqual(path.read_bytes(), b"running" if path == self.protected[0] else b"keep")

    def invoke(self, *args, compiler=None):
        with patch.object(sys, "argv", [str(self.script), *args]), redirect_stdout(io.StringIO()), \
                patch.object(self.repo.subprocess, "run", side_effect=compiler) as run:
            def execute(root, env, task, log):
                return run(task.command, cwd=root, env=env).returncode

            try:
                with patch.object(self.repo.runner, "execute_task", execute):
                    return self.repo.main()
            finally:
                if compiler is None:
                    run.assert_not_called()
                elif args and (args[0] == "verify" or "--all" in args or "--ui" in args or "--only" in args):
                    run.assert_called()
                else:
                    run.assert_called_once()

    def fake_compiler(self, exit_code=0):
        def compile_local(cmd, *, cwd, env, **kwargs):
            self.assertEqual(Path(cwd), self.root)
            self.assertIn("build", cmd)
            self.assertIn("--offline", cmd)
            self.assertFalse(self.stale.exists(), "旧编译结果必须在开始编译前清除")
            self.assertEqual(env.get("CARGO_HOME"), os.environ.get("CARGO_HOME"))
            self.assertEqual(Path(env["CARGO_TARGET_DIR"]), self.repo.TARGET)
            for key in ("TMP", "TEMP", "TMPDIR", "CLANG_MODULE_CACHE_PATH"):
                self.assertTrue(Path(env[key]).resolve().is_relative_to(self.repo.WORK))
            profile = "release" if "--release" in cmd else "debug"
            # Leave a partial output even when compilation fails. It must
            # never be copied to dist, even if the file looks executable.
            binary = self.repo.TARGET / profile / self.repo.PROGRAM
            write(binary, b"partial" if exit_code else profile.encode())
            return subprocess.CompletedProcess(cmd, exit_code)
        return compile_local

    def test_clean_is_repeatable(self):
        write(self.stale)
        write(self.output)
        self.protected.append(write(self.root / "models/clip.onnx"))
        self.protected.append(write(self.root / "dist/helpers/whisper-cli.sha256"))
        for _ in range(2):
            self.assertEqual(self.invoke("clean"), 0)
            self.assertFalse(self.repo.TARGET.exists())
            self.assertFalse(self.output.exists())

    def test_clean_all_uses_known_resources_only_and_can_be_repeated(self):
        write(self.root / "tools/models.json", (REPO / "tools/models.json").read_bytes())
        obsolete = [write(self.output), write(self.stale)]
        for folder in [self.root, self.repo.WORK / "media"]:
            for name in ("clip.onnx", "face-LICENSE", "ggml-base.bin"):
                obsolete.append(write(folder / "models" / name))
            self.protected.append(write(folder / "models/my-weights.onnx"))
        for folder in [self.repo.DIST, self.repo.WORK / "media"]:
            obsolete.append(write(folder / "helpers/ffmpeg.sha256"))
            obsolete.append(write(folder / "helpers" / ("rclone.exe" if os.name == "nt" else "rclone")))
            self.protected.append(write(folder / "helpers/user-file"))
        obsolete.append(write(self.repo.WORK / "vision/astronaut.png"))
        self.protected.append(write(self.repo.WORK / "vision/me.jpg"))
        self.protected.append(write(self.repo.DIST / "models/clip.onnx"))
        for _ in range(2):
            self.assertEqual(self.invoke("clean", "--all"), 0)
            self.assertFalse(any(path.exists() for path in obsolete))

    def test_clean_all_validates_resources_before_removing_anything(self):
        write(self.root / "tools/models.json", (REPO / "tools/models.json").read_bytes())
        self.protected.extend([write(self.stale), write(self.output), write(self.root / "models/clip.onnx")])
        foreign = self.scratch / "elsewhere"
        self.protected.append(write(foreign / "astronaut.png"))
        self.symlink_if_allowed(self.repo.WORK / "vision", foreign)
        with self.assertRaises(ValueError):
            self.invoke("clean", "--all")

    def test_interactive_entry_never_holds_lock_while_waiting(self):
        write(self.stale)
        write(self.output)
        with patch("builtins.input", return_value="0"), \
                patch.object(self.repo, "repository_lock", side_effect=AssertionError("unexpected lock")):
            self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.stale.read_bytes(), b"keep")
        self.assertEqual(self.output.read_bytes(), b"keep")

    def test_build_only_publishes_program_without_prompt_or_models(self):
        self.protected.append(write(self.root / "models/clip.onnx"))
        with patch("builtins.input", side_effect=AssertionError("子命令不应等待输入")):
            self.assertEqual(self.invoke("build", "--offline", compiler=self.fake_compiler()), 0)
        self.assertTrue(self.output.is_file())
        self.assertFalse((self.repo.DIST / "models").exists())
        self.assertFalse((self.repo.DIST / "helpers").exists())

    def test_local_build_ignores_old_environment_settings_and_preserves_private_files(self):
        self.protected.append(write(self.root / ".local/settings.json"))
        self.protected.append(write(self.root / "resources/packages/broken.zip"))
        self.assertEqual(self.invoke("build", "--offline", compiler=self.fake_compiler()), 0)

    def test_native_build_uses_one_cargo_command_and_the_callers_toolchain(self):
        write(self.root / "Cargo.lock", b'[[package]]\nname = "v8"\nversion = "1"\n')
        settings = dict(CARGO_HOME=str(self.scratch / "cargo-home"), RUSTUP_TOOLCHAIN="nightly",
                        RUSTUP_HOME=str(self.scratch / "rustup"), RUSTY_V8_MIRROR="https://mirror.invalid",
                        HOME=str(self.scratch), PATH=str(self.scratch / "bin"))
        for args, expected, profile in (([], ["cargo", "build", "--release"], "release"),
                                        (["--debug"], ["cargo", "build"], "debug")):
            clang = write(self.repo.WORK / "cache/clang/stale")
            def compile_local(cmd, *, cwd, env):
                self.assertEqual(cmd, expected)
                self.assertFalse(clang.exists())
                self.assertEqual({key: env.get(key) for key in settings}, settings)
                self.assertFalse(self.stale.exists())
                self.assertEqual(self.output.read_bytes(), b"old")
                write(self.repo.TARGET / profile / self.repo.PROGRAM, b"new")
                return subprocess.CompletedProcess(cmd, 0)

            write(self.stale)
            write(self.output, b"old")
            with self.subTest(args=args), patch.dict(os.environ, settings):
                self.assertEqual(self.invoke("build", *args, compiler=compile_local), 0)
                self.assertEqual(self.output.read_bytes(), b"new")

    def test_full_requires_real_materials_before_cleanup(self):
        self.protected.extend([write(self.output), write(self.stale)])
        with patch.object(self.repo, "docs"), \
                patch.object(self.repo.real, "stage", side_effect=ValueError("missing")) as stage, \
                self.assertRaisesRegex(ValueError, "missing"):
            self.invoke("test", "--full", "--offline")
        self.assertTrue(stage.call_args.kwargs["strict"])
        self.assertEqual(stage.call_args.args[4], self.repo.suites.preset(True, "all", True))

    def test_rust_filter_only_runs_selected_tests(self):
        def run(cmd, **kwargs):
            self.assertEqual(cmd, ["cargo", "test", "--locked", "--offline", "--", "upload::"])
            return subprocess.CompletedProcess(cmd, 0)

        self.assertEqual(self.invoke("test", "--offline", "--filter", "upload::", compiler=run), 0)

    def test_offline_model_installation_verifies_every_file_before_replacement(self):
        tool = write(self.root / "tools/models.py", (REPO / "tools/models.py").read_bytes())
        write(tool.with_name("model-sources.json"), b"{}")
        good = hashlib.sha256(b"good").hexdigest()
        resources = [{"name": name, "pack": "faces", "sha256": good, "size": 4}
                     for name in ("first", "second")]
        write(tool.with_name("models.json"), json.dumps(resources).encode())
        dest = self.repo.DIST / "models"
        self.protected.append(write(dest / "unrelated"))
        current = write(dest / "first", b"old!")
        source = self.root / "models"
        self.protected.append(write(source / "unrelated"))
        write(source / "first", b"good")
        bad = write(source / "second", b"bad!")
        cmd = [sys.executable, "-B", str(tool), "install", "faces", "--dist", "--from-dir", str(source)]
        failed = subprocess.run(cmd, cwd=self.scratch, capture_output=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(current.read_bytes(), b"old!")
        self.assertFalse((dest / "second").exists())
        bad.write_bytes(b"good")
        for _ in range(2):
            subprocess.run(cmd, cwd=self.scratch, capture_output=True, check=True)
            self.assertEqual(current.read_bytes(), b"good")
            self.assertEqual((dest / "second").read_bytes(), b"good")
        self.assertFalse(any(self.repo.WORK.glob("models-*")))

    def test_clean_only_removes_intermediates_and_validates_both_trees_first(self):
        self.protected.extend(write(p) for p in (
            self.repo.DIST / "models/clip.onnx",
            self.repo.WORK / "environments/active/sdk", self.root / "resources/exports/keep.zip",
            self.repo.WORK / "home/Library/Preferences/sample", self.repo.WORK / "cargo/config.toml"))
        cache = self.repo.WORK / "cache/clang"
        guard = write(cache / "data/state/drive.sqlite3")
        write(self.stale)
        for action in ("clean", "build"):
            with self.assertRaises(ValueError):
                self.invoke(action)
            self.assertEqual(guard.read_bytes(), b"keep")
            self.assertEqual(self.stale.read_bytes(), b"keep")
        shutil.rmtree(guard.parent.parent)
        write(cache / "module-cache")
        for _ in range(2):
            self.assertEqual(self.invoke("clean"), 0)
            self.assertFalse(self.repo.TARGET.exists())
            self.assertFalse(cache.exists())

    def test_dev_cargo_passes_arguments_through_without_toolchain_selection(self):
        write(self.output)
        for cmd in (["cargo", "clippy", "--offline", "--", "-D", "warnings"],
                    ["cargo", "+stable", "--frozen", "test", "clean"]):
            with self.subTest(cmd=cmd), patch.dict(os.environ, RUSTUP_TOOLCHAIN="nightly"), \
                 patch.object(self.repo.subprocess, "run") as run:
                run.return_value.returncode = 0
                self.assertEqual(self.repo.development_cargo(cmd), 0)
                env = run.call_args.kwargs["env"]
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0], cmd)
                self.assertEqual(env["RUSTUP_TOOLCHAIN"], "nightly")
        self.assertEqual(self.output.read_bytes(), b"keep")

    @unittest.skipIf(os.name == "nt", "dev 是 Unix 开发脚本")
    def test_dev_cargo_guards_cleanup_and_shares_repository_lock(self):
        # Exercise the actual shell dispatcher with a stub, never the host's Cargo.
        dev = write(self.root / "dev", (REPO / "dev").read_bytes())
        cargo = write(self.scratch / ".cargo/bin/cargo", b'#!/bin/sh\necho "stub cargo $@"\n')
        cargo.chmod(0o755)
        # Reuse the running interpreter. /usr/bin/python3 is an xcrun shim on
        # macOS, which cannot bootstrap Python with an isolated DEVELOPER_DIR.
        (cargo.parent / "python3").symlink_to(sys.executable)
        env = dict(os.environ, PATH=str(cargo.parent) + os.pathsep + os.environ["PATH"],
                   HOME=str(self.scratch), CARGO_HOME=str(cargo.parent.parent),
                   RUSTUP_HOME=str(self.scratch / "rustup"), PYTHONIOENCODING="utf-8")

        def invoke(*args):
            return subprocess.run(["sh", str(dev), "cargo", *args], cwd=self.scratch, env=env,
                                  capture_output=True, encoding="utf-8", timeout=10)

        write(self.output)
        database = write(self.repo.TARGET / "debug/data/state/drive.sqlite3")
        for args in (["clean"], ["+stable", "--offline", "clean", "-p", "cloud-drive"],
                     ["+nightly", "-vZ", "unstable-options", "-C", ".", "clean"],
                     ["--color", "never", "--config", "net.offline=true", "clean"]):
            with self.subTest(args=args):
                result = invoke(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(str(database.parent.parent), result.stderr)
                self.assertNotIn("stub cargo", result.stdout)
                self.assertEqual(self.output.read_bytes(), b"keep")
                self.assertEqual(database.read_bytes(), b"keep")
        shutil.rmtree(database.parent.parent)
        for args in (["clean", "--target-dir", "data"], ["--config=build.target-dir='data'", "clean"]):
            result = invoke(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("stub cargo", result.stdout)
        result = invoke("+stable", "clean", "-p", "cloud-drive")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("stub cargo +stable clean -p cloud-drive", result.stdout)
        self.assertEqual(self.output.read_bytes(), b"keep")
        with self.repo.repository_lock():
            result = invoke("+stable", "fmt", "--check")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("锁", result.stderr)
            self.assertNotIn("stub cargo", result.stdout)
        result = invoke("run", "--", "clean")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(".work/target/", result.stderr)
        self.assertIn("stub cargo run -- clean", result.stdout)

    def test_fetch_and_check_invoke_only_the_requested_command(self):
        for args, expected in ((["fetch"], ["cargo", "fetch"]),
                               (["check"], ["cargo", "check", "--locked", "--all-targets"])):
            def run(cmd, **kwargs):
                self.assertEqual(cmd, expected)
                return subprocess.CompletedProcess(cmd, 0)

            with self.subTest(args=args):
                self.assertEqual(self.invoke(*args, compiler=run), 0)

    def test_busy_repository_refuses_to_clean_or_build(self):
        write(self.stale)
        write(self.output)
        with (self.repo.WORK / "repo.lock").open("a+b") as guard:
            self.repo.lock(guard)
            for action in ("clean", "build"):
                with self.assertRaises(ValueError):
                    self.invoke(action)
                self.assertEqual(self.stale.read_bytes(), b"keep")
                self.assertEqual(self.output.read_bytes(), b"keep")
        self.assertEqual(self.invoke("clean"), 0)

    def test_build_always_cleans_before_compilation(self):
        write(self.output, b"old")
        for options, result in (([], b"release"), (["--debug"], b"debug"), ([], b"release")):
            write(self.stale)
            status = self.invoke("build", "--offline", *options, compiler=self.fake_compiler())
            self.assertEqual(status, 0)
            self.assertEqual(self.output.read_bytes(), result)

    def test_failed_compile_never_publishes_and_retry_succeeds(self):
        write(self.stale)
        write(self.output, b"old")
        status = self.invoke("build", "--offline", compiler=self.fake_compiler(42))
        self.assertEqual(status, 42)
        self.assertEqual(self.output.read_bytes(), b"old")
        self.assertEqual(self.invoke("build", "--offline", compiler=self.fake_compiler()), 0)
        self.assertEqual(self.output.read_bytes(), b"release")

    def test_failed_publication_removes_staging_file(self):
        with patch.object(self.repo.os, "replace", side_effect=PermissionError("模拟发布失败")):
            with self.assertRaises(PermissionError):
                self.invoke("build", "--offline", compiler=self.fake_compiler())
        self.assertFalse(self.output.exists())
        self.assertEqual(list((self.repo.WORK / "tmp").iterdir()), [])

    def test_missing_binary_cannot_be_published(self):
        def no_binary(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0)

        write(self.output, b"old")
        with self.assertRaises((FileNotFoundError, ValueError)):
            self.invoke("build", "--offline", compiler=no_binary)
        self.assertEqual(self.output.read_bytes(), b"old")
        self.assertEqual(list((self.repo.WORK / "tmp").iterdir()), [])

    def copy_docs(self):
        files = ["Cargo.toml", "Cargo.lock", "README.md", "README.en.md", "web/index.html", "tools/design.py",
                 "docs/网盘设计方案.md", "docs/构建.md", "docs/design.css"]
        files.extend(path.relative_to(REPO) for path in (REPO / "docs").glob("*.svg"))
        for name in files:
            write(self.root / name, (REPO / name).read_bytes())
        manifest = (self.root / "Cargo.toml").read_text(encoding="utf-8")
        self.version = re.search(r'^version\s*=\s*"([^"]+)"', manifest, re.M)[1]
        return self.root / "docs/网盘设计方案.html"

    def test_docs_are_repeatable_and_self_contained(self):
        output = self.copy_docs()
        with self.assertRaises(ValueError):
            self.invoke("docs", "--check")
        self.assertFalse(output.exists())
        self.assertEqual(self.invoke("docs"), 0)
        html = output.read_text(encoding="utf-8")
        self.assertTrue(f"本机版 {self.version}" in html)
        images = re.findall(r'<img\b[^>]*\bsrc="([^"]+)"', html)
        expected = {path.read_text(encoding="utf-8") for path in output.parent.glob("*.svg")}
        self.assertGreater(len(expected), 0)
        self.assertEqual(len(images), len(expected))
        for image in images:
            prefix, encoded = image.split(",", 1)
            self.assertEqual(prefix, "data:image/svg+xml;base64")
            svg = base64.b64decode(encoded, validate=True).decode("utf-8")
            self.assertTrue(svg in expected, "内嵌插图与原图不一致")
            expected.remove(svg)
        with patch.object(self.repo.os, "replace") as replace:
            self.assertEqual(self.invoke("docs"), 0)
            self.assertEqual(self.invoke("docs", "--check"), 0)
            replace.assert_not_called()
        write(output, b"stale")
        with self.assertRaises(ValueError):
            self.invoke("docs", "--check")
        self.assertEqual(output.read_bytes(), b"stale")
        self.assertEqual(self.invoke("docs"), 0)
        self.assertTrue(output.read_text(encoding="utf-8") == html)

    def test_docs_reject_version_mismatch(self):
        output = self.copy_docs()
        self.assertEqual(self.invoke("docs"), 0)
        original = output.read_bytes()
        for name in ("README.md", "README.en.md", "web/index.html", "docs/网盘设计方案.md", "docs/构建.md"):
            with self.subTest(name=name):
                path = self.root / name
                text = path.read_text(encoding="utf-8")
                try:
                    changed = text.replace(self.version, self.version + "-rc.1")
                    path.write_text(changed, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        self.invoke("docs")
                    self.assertTrue(output.read_bytes() == original)
                finally:
                    path.write_text(text, encoding="utf-8")

    def test_lockfile_mismatch_stops_before_docs_write_or_verify_cleanup(self):
        output = self.copy_docs()
        self.assertEqual(self.invoke("docs"), 0)
        original = output.read_bytes()
        write(self.stale)
        write(self.output)
        lock = self.root / "Cargo.lock"
        header = f'name = "cloud-drive"\nversion = "{self.version}"'
        text = lock.read_text(encoding="utf-8")
        self.assertIn(header, text)
        lock.write_text(text.replace(header, header[:-1] + '-rc.1"'), encoding="utf-8")
        for args in (["docs"], ["docs", "--check"], ["verify", "--offline"], ["test", "--all"]):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, r"Cargo\.lock.*cloud-drive"):
                self.invoke(*args)
        self.assertEqual(output.read_bytes(), original)
        self.assertEqual(self.stale.read_bytes(), b"keep")
        self.assertEqual(self.output.read_bytes(), b"keep")

    def test_default_test_only_runs_rust(self):
        self.protected.extend([write(self.stale), write(self.output)])

        def process(cmd, *, cwd, env):
            self.assertEqual(cmd, ["cargo", "test", "--locked", "--offline"])
            return subprocess.CompletedProcess(cmd, 0)

        self.assertEqual(self.invoke("test", "--offline", compiler=process), 0)

    def test_all_reuses_build_tree_and_never_publishes(self):
        self.protected.extend([write(self.stale), write(self.output)])
        binary = self.repo.TARGET / "release" / self.repo.PROGRAM
        for options, failure in (
            (["--all", "--offline"], None),
            (["--ui"], None),
            (["--all", "--ui", "--offline"], "tests/ops.py"),
            (["--all"], "build"),
        ):
            commands = []
            write(binary, b"previous")

            def process(cmd, *, cwd, env):
                self.assertEqual(Path(cwd), self.root)
                self.assertEqual(env["PROFILE"], "release")
                self.assertEqual(Path(env["CARGO_TARGET_DIR"]), self.repo.TARGET)
                self.assertNotIn("PYTHONOPTIMIZE", env)
                self.assertEqual(self.output.read_bytes(), b"keep")
                self.assertEqual(self.stale.read_bytes(), b"keep")
                commands.append(cmd)
                if cmd[0] == "cargo" and cmd[1] != "fmt":
                    self.assertIn("--release", cmd)
                    self.assertIn("--locked", cmd)
                    self.assertEqual("--offline" in cmd, "--offline" in options)
                if cmd[:2] == ["cargo", "build"]:
                    self.assertEqual(binary.read_bytes(), b"previous")
                    write(binary, b"rebuilt")
                if cmd[0] != "cargo" and cmd[-1] != "tests/repo_check.py" and "-c" not in cmd:
                    self.assertEqual(binary.read_bytes(), b"rebuilt")
                return subprocess.CompletedProcess(cmd, 32 if failure in cmd else 0)

            with self.subTest(options=options), patch.dict(os.environ, PYTHONOPTIMIZE="2"), \
                    patch.object(self.repo, "checked_version"):
                self.assertEqual(self.invoke("test", *options, compiler=process), 32 if failure else 0)
                self.assertIn([sys.executable, "-B", "-c", "import repo; repo.docs(True)"], commands)
                self.assertEqual(self.output.read_bytes(), b"keep")
                self.assertEqual([cmd[1] for cmd in commands if cmd[0] == "cargo"],
                                 ["fmt", "build", "clippy", "test"])
                self.assertIn(["cargo", "fmt", "--check"], commands)
                scripts = [cmd[2] for cmd in commands if cmd[:2] == [sys.executable, "-B"] and cmd[2] != "-c"]
                if failure == "build":
                    # An old executable is never a fallback for a failed build.
                    self.assertEqual(scripts, ["tests/repo_check.py"])
                    continue
                self.assertCountEqual(scripts, [f"tests/{name}.py" for name in (
                    "repo_check", "smoke", "smoke", "smoke", "library", "collections_check", "photos",
                    "live", "media_sources", "video", "visual", "ops", "ops", "ops", "jobs", "background",
                    "models_check", "remote_files", "remote_site")])
                self.assertEqual(["node", "tests/ui.cjs", "--skip-layout"] in commands, "--ui" in options)
                self.assertEqual(["node", "tests/ui.cjs", "--layout-only"] in commands, "--ui" in options)
                self.assertEqual(["node", "tests/media_ui.cjs"] in commands, "--ui" in options)
                self.assertEqual(["node", "tests/visual_ui.cjs"] in commands, "--ui" in options)

    def test_incremental_test_rejects_profile_linked_to_dist(self):
        self.protected.append(write(self.output))
        self.repo.TARGET.mkdir()
        self.symlink_if_allowed(self.repo.TARGET / "release", self.repo.DIST)
        with patch.object(self.repo, "checked_version"), self.assertRaisesRegex(ValueError, "链接"):
            self.invoke("test", "--all")

    def test_verify_publishes_only_after_tests_pass(self):
        output = self.copy_docs()
        write(self.stale)
        write(self.output, b"old")
        write(output, b"stale")
        with self.assertRaises(ValueError):
            self.invoke("verify", "--offline")
        self.assertTrue(self.stale.exists())
        self.assertEqual(self.output.read_bytes(), b"old")
        self.assertEqual(self.invoke("docs"), 0)
        for failure in (32, 0):
            commands = []

            def process(cmd, *, cwd, env):
                self.assertEqual(Path(cwd), self.root)
                self.assertEqual(env["PROFILE"], "release")
                self.assertNotIn("PYTHONOPTIMIZE", env)
                self.assertEqual(self.output.read_bytes(), b"old")
                commands.append(cmd)
                if cmd[:2] == ["cargo", "build"]:
                    return self.fake_compiler()(cmd, cwd=cwd, env=env)
                return subprocess.CompletedProcess(cmd, failure if "tests/ops.py" in cmd else 0)

            with patch.dict(os.environ, PYTHONOPTIMIZE="2"):
                self.assertEqual(self.invoke("verify", "--offline", "--ui", compiler=process), failure)
            self.assertTrue(any(cmd[:2] == ["cargo", "build"] for cmd in commands))
            if failure:
                self.assertTrue(any("tests/ops.py" in cmd for cmd in commands))
                self.assertIn(["node", "tests/visual_ui.cjs"], commands)
                self.assertEqual(self.output.read_bytes(), b"old")
            else:
                self.assertCountEqual([c for c in commands if c[0] == "node"], [
                    ["node", "tests/ui.cjs", "--skip-layout"], ["node", "tests/ui.cjs", "--layout-only"],
                    ["node", "tests/media_ui.cjs"], ["node", "tests/visual_ui.cjs"]])
                self.assertEqual(self.output.read_bytes(), b"release")

    def test_nested_data_aborts_before_any_removal(self):
        write(self.stale)
        write(self.output)
        database = write(self.repo.TARGET / "debug/nested/data/state/drive.sqlite3")
        for action in ("clean", "build"):
            with self.assertRaises(ValueError):
                self.invoke(action)
            for path in (self.output, self.stale, database):
                self.assertEqual(path.read_bytes(), b"keep")

    def symlink_if_allowed(self, path, destination):
        try:
            path.symlink_to(destination, target_is_directory=destination.is_dir())
        except OSError as error:
            if os.name == "nt" and getattr(error, "winerror", 0) == 1314:
                self.skipTest("此 Windows 账号无创建符号链接权限")
            raise

    def test_linked_binary_cannot_be_published(self):
        def linked_binary(cmd, **kwargs):
            binary = self.repo.TARGET / "release" / self.repo.PROGRAM
            binary.parent.mkdir(parents=True, exist_ok=True)
            self.symlink_if_allowed(binary, self.protected[0])
            return subprocess.CompletedProcess(cmd, 0)

        with self.assertRaises(ValueError):
            self.invoke("build", "--offline", compiler=linked_binary)
        self.assertFalse(self.output.exists())

    def test_links_cannot_redirect_clean(self):
        write(self.stale)
        write(self.output)
        redirect = self.scratch / "external"
        sentinel = write(redirect / self.repo.PROGRAM)
        targets = [
            (self.repo.TARGET / "nested", redirect),
            (self.repo.TARGET / "file", sentinel),
            (self.repo.WORK / "cache", redirect),
            (self.output, sentinel),
            (self.repo.DIST, redirect),
            (self.repo.TARGET, redirect),
            (self.repo.WORK, redirect),
        ]
        for path, destination in targets:
            with self.subTest(path=path):
                old = path.with_name(path.name + "-safe")
                if path.exists():
                    path.rename(old)
                try:
                    self.symlink_if_allowed(path, destination)
                    with self.assertRaises(ValueError):
                        self.invoke("build" if path in (self.output, self.repo.DIST) else "clean")
                    self.assertTrue(path.is_symlink())
                    self.assertEqual(sentinel.read_bytes(), b"keep")
                finally:
                    if path.is_symlink():
                        path.unlink()
                    if old.exists():
                        old.rename(path)
                self.assertEqual(self.stale.read_bytes(), b"keep")
                self.assertEqual(self.output.read_bytes(), b"keep")


def load_tests(loader, tests, pattern):
    tests.addTests(loader.discover(str(REPO / "tests/repository"), pattern="test_*.py"))
    return tests


if __name__ == "__main__":
    unittest.main(verbosity=2, buffer=True)
