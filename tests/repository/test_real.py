"""Plan opt-in integration tests without using personal media, models or helpers."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools.repository import environment, real, suites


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
        args = SimpleNamespace(real=name, full=full)
        modules = suites.preset(True, name, full)
        with patch.object(real.assets, "stage") as stage, \
                patch.object(environment, "executable", side_effect=lambda env, name: name):
            real.stage(self.root, self.env, args, self.base, modules)
            commands = [task.command for task in suites.tasks(modules, self.env, self.base, full)
                        if suites.BY_ID[task.id].group == suites.REAL_GROUP]
        stage.assert_called_once()
        root, env, selected, parts, base = stage.call_args.args
        self.assertEqual((root, env, selected, base), (self.root, self.env, args, self.base))
        self.assertCountEqual(parts, expected)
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

    def test_local_real_tests_do_not_download_missing_materials(self):
        args = SimpleNamespace(real="webdav", profile="system")
        with patch.object(real.assets, "local_source", return_value=None), \
                patch.object(real.assets, "collect", side_effect=AssertionError("download")), \
                self.assertRaisesRegex(ValueError, "env prepare"):
            real.stage(self.root, self.env, args, self.base, suites.select(["webdav"]))

    def test_missing_sample_cannot_fall_back_to_a_user_directory(self):
        initial = self.env.copy()
        with patch.object(real.assets, "stage", side_effect=ValueError("fixtures")):
            with self.assertRaisesRegex(ValueError, "fixtures"):
                real.stage(self.root, self.env, SimpleNamespace(real="vision"), self.base, suites.select(["vision"]))
        self.assertEqual(self.env, initial)
