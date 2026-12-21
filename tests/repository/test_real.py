"""Plan opt-in integration tests without using personal media, models or helpers."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import repo
from tools import media, rclone
from tools.repository import assets, environment, real, suites


class RealMaterialTests(unittest.TestCase):
    def setUp(self):
        work = Path(__file__).resolve().parents[2] / ".work"
        work.mkdir(exist_ok=True)
        scratch = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.base = self.root / "本次测试 assets"
        self.base.mkdir()
        self.env = {"PATH": "selected", "PROFILE": "release"}
        self.python = [sys.executable, "-B"]

    def plan(self, name, expected, *, full=False):
        args = SimpleNamespace(offline=full)
        modules = suites.preset(True, name, full)
        with patch.object(assets, "stage") as stage, patch.object(real, "fixtures") as samples, \
                patch.object(environment, "executable", side_effect=lambda env, name: name):
            real.stage(self.root, self.env, args, self.base, modules)
            commands = [task.command for task in suites.tasks(modules, self.env, self.base, full)
                        if suites.BY_ID[task.id].group == suites.REAL_GROUP]
        self.assertCountEqual([c.args[2] for c in stage.call_args_list],
                              [part for part in expected if part != "fixtures"])
        for call in stage.call_args_list:
            self.assertEqual(call.args, (self.root, self.env, call.args[2], self.base))
            self.assertEqual(call.kwargs, dict(cache=True, offline=full))
        if "fixtures" in expected:
            samples.assert_called_once_with(self.root, self.base, full)
        else:
            samples.assert_not_called()
        if name != "webdav":
            self.assertEqual(self.env["CLOUD_DRIVE_TEST_ASSETS"], str(self.base))
        return commands

    def test_media_only_uses_generated_examples(self):
        commands = self.plan("media", ["faces", "clip", "ffmpeg"])
        self.assertEqual(commands, [
            [*self.python, "tests/video.py", "--models"],
            [*self.python, "tests/visual.py", "--models"],
            ["node", "tests/visual_ui.cjs", "--real"],
        ])
        self.assertNotIn("CLOUD_DRIVE_TEST_RCLONE", self.env)

    def test_vision_uses_selected_samples(self):
        self.env["ENGINE"] = "webkit"
        commands = self.plan("vision", ["ffmpeg", "faces", "clip", "fixtures"])
        portrait = str(self.base / "astronaut.png")
        self.assertIn(["node", "tests/vision.cjs", portrait, str(self.base / "chelsea.png")], commands)
        self.assertIn([*self.python, "tests/video.py", "--models", "--portrait", portrait], commands)
        self.assertEqual(self.env["ENGINE"], "chromium")
        self.assertEqual(len(commands), 2)

    def test_webdav_does_not_require_node_or_media(self):
        commands = self.plan("webdav", ["rclone"])
        self.assertEqual(commands, [[*self.python, "tests/remote_webdav.py"]])
        executable = "rclone.exe" if os.name == "nt" else "rclone"
        self.assertEqual(self.env["CLOUD_DRIVE_TEST_RCLONE"], str(self.base / "helpers" / executable))

    def test_all_combines_overlapping_video_passes(self):
        commands = self.plan("all", ["ffmpeg", "faces", "clip", "fixtures", "rclone", "speech"])
        self.assertEqual(len(commands), 6)
        self.assertTrue(any("whisper-cli" in cmd[0] for cmd in commands))
        video, = [cmd for cmd in commands if "tests/video.py" in cmd]
        self.assertIn("--models", video)
        self.assertIn("--portrait", video)

    def test_full_uses_staged_speech_and_ignored_decoder_checks(self):
        commands = self.plan("all", ["ffmpeg", "faces", "clip", "fixtures", "rclone", "speech"], full=True)
        speech, = [cmd for cmd in commands if "whisper-cli" in cmd[0]]
        self.assertIn(str(self.base / "helpers/ggml-base.bin"), speech)
        self.assertIn(str(self.base / "silence.wav"), speech)
        self.assertGreater((self.base / "silence.wav").stat().st_size, 32000)
        cargo, = [cmd for cmd in commands if cmd[0] == "cargo"]
        for flag in ("--offline", "--ignored", "video::tests::real_visual_scan", "video::tests::real_decoding"):
            self.assertIn(flag, cargo)

    def test_selected_decoder_respects_the_same_network_mode_as_cargo(self):
        with patch.object(environment, "executable", side_effect=lambda env, name: name):
            for offline in (False, True):
                task, = suites.tasks(suites.select(["decode"]), self.env, self.base, offline)
                self.assertEqual("--offline" in task.command, offline)
                self.assertIn("--locked", task.command)

    def test_missing_materials_block_only_affected_modules_unless_strict(self):
        modules = suites.select(["docs", "vision", "webdav"])
        with patch.object(assets.subprocess, "run", side_effect=AssertionError("unexpected command")), \
                patch.object(real, "urlopen", side_effect=AssertionError("unexpected download")):
            args = SimpleNamespace(offline=True)
            with self.assertRaisesRegex(ValueError, "astronaut.png"):
                real.stage(self.root, self.env, args, self.base, modules)
            self.assertNotIn("CLOUD_DRIVE_TEST_ASSETS", self.env)
            missing = real.stage(self.root, self.env, args, self.base, modules, strict=False)
        self.assertEqual(set(missing), {"webdav", "vision"})
        self.assertIn("rclone", missing["webdav"])
        self.assertIn("clip", missing["vision"])
        self.assertFalse((self.root / ".work").exists())

    def test_download_cache_has_only_pinned_samples_and_can_be_reused_offline(self):
        cache = self.root / ".work/vision"
        cache.mkdir(parents=True)
        (cache / "astronaut.png").write_bytes(b"a")
        (cache / "private.png").write_bytes(b"private")
        url = "https://raw.githubusercontent.com/scikit-image/scikit-image/v0.25.2/skimage/data/chelsea.png"
        download = io.BytesIO(b"c")
        download.geturl = lambda: url
        sums = {name: hashlib.sha256(name[0].encode()).hexdigest() for name in real.SAMPLE_DIGESTS}
        with patch.dict(real.SAMPLE_DIGESTS, sums), patch.object(real, "urlopen", return_value=download) as net:
            real.fixtures(self.root, self.base, False)
            self.assertEqual({p.name: p.read_bytes() for p in self.base.iterdir()},
                             {"astronaut.png": b"a", "chelsea.png": b"c"})
            real.fixtures(self.root, self.base, True)
            net.assert_called_once_with(url, timeout=60)
        self.assertEqual((cache / "chelsea.png").read_bytes(), b"c")

    def test_modified_sample_never_reaches_test_or_replaces_cache(self):
        download = io.BytesIO(b"modified")
        download.geturl = lambda: real.SAMPLE_URL + "astronaut.png"
        with patch.object(real, "urlopen", return_value=download) as net:
            with self.assertRaisesRegex(ValueError, "astronaut.png"):
                real.fixtures(self.root, self.base, False)
            cache = self.root / ".work/vision"
            self.assertFalse(list(cache.iterdir()))
            (cache / "astronaut.png").write_bytes(b"private")
            with self.assertRaisesRegex(ValueError, "astronaut.png"):
                real.fixtures(self.root, self.base, False)
            net.assert_called_once()
        self.assertFalse(list(self.base.iterdir()))

    def test_offline_model_install_reuses_local_models_and_leaves_unrelated_files_alone(self):
        (self.root / ".work/tmp").mkdir(parents=True)
        tools = self.root / "tools"
        tools.mkdir()
        shutil.copy(Path(media.__file__).with_name("models.py"), tools)
        (tools / "model-sources.json").write_text("{}")
        (tools / "models.json").write_text(json.dumps([{
            "pack": "clip", "name": "clip.onnx", "size": 4, "sha256": hashlib.sha256(b"clip").hexdigest()
        }]))
        source = self.root / "models"
        source.mkdir()
        (source / "clip.onnx").write_bytes(b"clip")
        (source / "private.onnx").write_bytes(b"private")
        args = SimpleNamespace(command="install", pack="clip", dist=True, offline=True)
        self.assertEqual(assets.models(self.root, dict(os.environ), args), 0)
        dest = self.root / "dist/models"
        self.assertEqual({p.name: p.read_bytes() for p in dest.iterdir()}, {"clip.onnx": b"clip"})
        (source / "clip.onnx").unlink()
        assets.stage(self.root, dict(os.environ), "clip", self.base, offline=True, cache=True)
        self.assertEqual((self.base / "models/clip.onnx").read_bytes(), b"clip")

    def test_visual_install_repairs_only_missing_files_from_mixed_local_sources(self):
        (self.root / ".work/tmp").mkdir(parents=True)
        tools = self.root / "tools"
        tools.mkdir()
        shutil.copy(Path(media.__file__).with_name("models.py"), tools)
        (tools / "model-sources.json").write_text("{}")
        (tools / "models.json").write_text(json.dumps([
            dict(pack="faces", name=name, size=len(name), sha256=hashlib.sha256(name.encode()).hexdigest())
            for name in ("first", "second", "third")
        ]))
        dest = self.root / "dist/models"
        for folder, name in [(dest, "first"), (self.root / "models", "second"),
                             (self.root / ".work/media/models", "third")]:
            folder.mkdir(parents=True)
            (folder / name).write_bytes(name.encode())
        (dest / "second").write_bytes(b"broken")
        original = (dest / "first").stat().st_mtime_ns
        args = SimpleNamespace(command="install", pack="faces", dist=True, offline=True)
        for _ in range(2):
            self.assertEqual(assets.models(self.root, dict(os.environ), args), 0)
            self.assertEqual((dest / "first").stat().st_mtime_ns, original)
            for name in ("first", "second", "third"):
                self.assertEqual((dest / name).read_bytes(), name.encode())

    def test_default_models_target_dist_and_only_install_tools_when_requested(self):
        dest = self.root / "dist"
        with patch.object(media, "speech_model") as speech, \
                patch.object(assets, "install_helper", return_value=0) as install, \
                patch.object(assets.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            for options in ([], ["install", "all", "--dist"]):
                args = repo.parse(["models", *options])
                self.assertEqual(assets.models(self.root, self.env, args), 0)
                self.assertEqual(run.call_args.args[0], [*self.python, "tools/models.py", "install", "all", "--dist"])
                speech.assert_called_with(dest, check=False, offline=False)
                install.assert_not_called()
            args = repo.parse(["models", "--offline", "--with-tools"])
            self.assertEqual(assets.models(self.root, self.env, args), 0)
            self.assertIn("--offline", run.call_args.args[0])
            speech.assert_called_with(dest, check=False, offline=True)
            self.assertEqual([call.args[2:] for call in install.call_args_list],
                             [(dest, part, True) for part in ("ffmpeg", "speech", "rclone")])
            run.reset_mock()
            install.reset_mock()
            args = repo.parse(["models", "verify", "--with-tools"])
            self.assertEqual(assets.models(self.root, self.env, args), 0)
            self.assertEqual([call.args[0] for call in run.call_args_list], [
                [*self.python, "tools/models.py", "verify", "all", "--dist"],
                *[assets.command(dest, part, check=True) for part in ("ffmpeg", "speech", "rclone")]])
            speech.assert_called_with(dest, check=True, offline=False)
            install.assert_not_called()
            self.assertFalse(dest.exists())
            run.reset_mock()
            args = repo.parse(["models", "install", "speech", "--root"])
            self.assertEqual(assets.models(self.root, self.env, args), 0)
            speech.assert_called_with(self.root, check=False, offline=False)
            run.assert_not_called()

    def test_models_propagate_failures_before_starting_more_work(self):
        args = repo.parse(["models", "--with-tools"])
        with patch.object(media, "speech_model") as speech, \
                patch.object(assets, "install_helper", return_value=8) as install, \
                patch.object(assets.subprocess, "run", return_value=SimpleNamespace(returncode=7)) as run:
            self.assertEqual(assets.models(self.root, self.env, args), 7)
            speech.assert_not_called()
            install.assert_not_called()
            run.return_value.returncode = 0
            self.assertEqual(assets.models(self.root, self.env, args), 8)
            install.assert_called_once()

    def test_windows_speech_cmake_uses_path_then_visual_studio(self):
        vs = self.root / "Visual Studio"
        exe = vs / "Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin/cmake.exe"
        exe.parent.mkdir(parents=True)
        exe.touch(mode=0o755)
        env = {"PATH": "", "PROGRAMFILES(X86)": str(self.root)}
        query = self.root / "Microsoft Visual Studio/Installer/vswhere.exe"
        query.parent.mkdir(parents=True)
        query.touch()
        with patch.object(media.platform, "system", return_value="Windows"), \
                patch.object(media.subprocess, "run", return_value=SimpleNamespace(
                    returncode=0, stdout=str(vs).encode("utf-8-sig"))) as probe:
            with patch.object(media, "program_path", return_value="on PATH"):
                self.assertEqual(media.speech_cmake(env), "on PATH")
            vc = vs / "VC/Tools/MSVC/14.52.37025"
            self.assertEqual(media.speech_cmake(dict(env, VCTOOLSINSTALLDIR=str(vc))), str(exe))
            self.assertEqual(media.speech_cmake(dict(env, VSINSTALLDIR=str(vs))), str(exe))
            probe.assert_not_called()
            self.assertEqual(media.speech_cmake(env), str(exe))
            probe.assert_called_once()
            exe.unlink()
            with self.assertRaisesRegex(ValueError, "Visual Studio Installer"):
                media.speech_cmake(env)

    def test_helper_install_reuses_cached_files_and_preserves_unrelated_data(self):
        try:
            checksum = rclone.package()[1]
        except ValueError:
            self.skipTest("平台没有固定版本助手")
        (self.root / ".work/tmp").mkdir(parents=True)
        tools = self.root / "tools"
        tools.mkdir()
        shutil.copy(rclone.__file__, tools)
        cache = self.root / ".work/media/helpers"
        cache.mkdir(parents=True)
        helper = cache / ("rclone.exe" if os.name == "nt" else "rclone")
        helper.write_bytes(b"fixture")
        helper.chmod(0o755)
        record = f"{checksum} {hashlib.sha256(b'fixture').hexdigest()}\n"
        (cache / "rclone.sha256").write_bytes(record.encode())
        (cache / "other").write_bytes(b"private")
        args = SimpleNamespace(action="helper", directory=self.root / "dist", install=True,
                               from_archive=None, offline=True)
        env = dict(os.environ)
        self.assertEqual(assets.helper(self.root, env, args), 0)
        target = args.directory / "helpers"
        self.assertEqual({p.name for p in target.iterdir()}, {helper.name, "rclone.sha256"})
        self.assertEqual((target / helper.name).read_bytes(), b"fixture")
        with patch.object(assets, "stage", side_effect=AssertionError("unexpected reinstall")):
            self.assertEqual(assets.helper(self.root, env, args), 0)
