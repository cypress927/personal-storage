"""Exercise speech model installation without downloading or compiling a helper."""
import hashlib
from http.client import IncompleteRead
import io
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools import media, models
from tools.repository.paths import directory


def response(payload):
    stream = io.BytesIO(payload)
    stream.geturl = lambda: models.SPEECH["url"]
    return stream


class SpeechModelTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=directory(models.ROOT, ".work", create=True))
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.dist = self.root / "dist"
        self.model = self.dist / "models/ggml-base.bin"
        self.payload = b"speech model"
        tools = directory(self.root, "tools", create=True)
        (tools / "models.json").write_text("[]", encoding="utf-8")
        opener = Mock()
        self.fetch = opener.return_value.open
        for override in (
            patch.object(models, "ROOT", self.root),
            patch.dict(models.SPEECH, size=len(self.payload), sha256=hashlib.sha256(self.payload).hexdigest()),
            patch.object(models, "build_opener", opener),
            patch.object(media, "ROOT", self.root),
            patch.object(media, "build_opener", opener),
        ):
            override.start()
            self.addCleanup(override.stop)

    def command(self, action="install", *, directory=None, offline=False):
        args = ["tools/models.py", action, "speech"]
        args.extend(["--directory", str(directory)] if directory else ["--dist"])
        if offline:
            args.append("--offline")
        with patch.object(sys, "argv", args):
            models.run()

    def test_check_reads_only_destination_and_offline_can_reuse_local_copy(self):
        cache = self.root / ".work/media/models/ggml-base.bin"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b"damaged")
        source = self.root / "models/ggml-base.bin"
        source.parent.mkdir()
        source.write_bytes(self.payload)
        with self.assertRaisesRegex(ValueError, "ggml-base.bin"):
            self.command("verify")
        self.assertFalse(self.dist.exists())
        self.command(offline=True)
        self.assertEqual(self.model.read_bytes(), self.payload)
        self.assertEqual(cache.read_bytes(), b"damaged")
        self.assertFalse((self.dist / "helpers").exists())
        with patch.object(models, "stage") as stage:
            self.command("verify")
            self.command()
            stage.assert_not_called()
        self.model.write_bytes(self.payload.upper())
        source.unlink()
        cache.write_bytes(self.payload)
        self.command(offline=True)
        self.assertEqual(self.model.read_bytes(), self.payload)
        self.fetch.assert_not_called()

    def test_temporary_suite_reuses_model_without_downloading_twice(self):
        cache = directory(self.root, ".work", "media", create=True)
        self.fetch.return_value = response(self.payload)
        self.command(directory=cache)
        for index in (1, 2):
            suite = self.root / f"suite-{index}"
            suite.mkdir()
            self.command(directory=suite, offline=index == 2)
            self.assertEqual((suite / "models/ggml-base.bin").read_bytes(), self.payload)
            self.assertEqual((cache / "models/ggml-base.bin").read_bytes(), self.payload)
        self.fetch.assert_called_once_with(models.SPEECH["url"], timeout=90)
        self.assertFalse(self.dist.exists())
        self.assertFalse((self.root / "models").exists())

    def test_failure_preserves_installed_files_and_retry_downloads_only_model(self):
        self.model.parent.mkdir(parents=True)
        self.model.write_bytes(b"old")
        existing = self.model.with_name("clip.onnx")
        existing.write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "--offline"):
            self.command(offline=True)
        self.fetch.assert_not_called()
        self.fetch.side_effect = [IncompleteRead(b"short"), response(b"short"),
                                  response(self.payload.upper()), response(self.payload)]
        for error, message in ((IncompleteRead, "IncompleteRead"), (ValueError, "不完整"), (ValueError, "SHA-256")):
            with self.assertRaisesRegex(error, message):
                self.command()
            self.assertEqual(self.model.read_bytes(), b"old")
            self.assertCountEqual(self.model.parent.iterdir(), [existing, self.model])
            self.assertFalse(list((self.root / ".work").iterdir()))
        with patch.object(media, "speech_cmake") as cmake:
            self.command()
            cmake.assert_not_called()
        self.assertEqual([call.args[0] for call in self.fetch.call_args_list], [models.SPEECH["url"]] * 4)
        self.assertEqual(self.model.read_bytes(), self.payload)
        self.assertEqual(existing.read_bytes(), b"keep")

    def symlink(self, path, target):
        try:
            path.symlink_to(target, target_is_directory=target.is_dir())
        except OSError as error:
            if os.name == "nt" and getattr(error, "winerror", 0) == 1314:
                self.skipTest("此 Windows 账号无创建符号链接权限")
            raise

    def test_rejects_traversal_and_linked_sources_or_destinations(self):
        self.model.parent.mkdir(parents=True)
        with self.assertRaises(ValueError):
            self.command(directory=self.dist / ".." / "dist")
        other = self.root / "outside"
        other.mkdir()
        sentinel = other / self.model.name
        sentinel.write_bytes(self.payload)
        for path, target in ((self.model, sentinel), (self.root / ".work", other),
                             (self.root / "models", other)):
            self.symlink(path, target)
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "链接"):
                self.command()
            path.unlink()
        self.assertEqual(sentinel.read_bytes(), self.payload)
        self.fetch.assert_not_called()

    def test_rechecks_destination_before_replacement(self):
        outside = self.root / "outside"
        outside.mkdir()

        def redirect_during_download(*args, **kwargs):
            self.dist.mkdir()
            self.symlink(self.model.parent, outside)
            return response(self.payload)

        self.fetch.side_effect = redirect_during_download
        with self.assertRaisesRegex(ValueError, "链接"):
            self.command()
        self.assertFalse(list(outside.iterdir()))
        self.assertFalse(list((self.root / ".work").iterdir()))

    def test_helper_build_never_requests_model(self):
        self.fetch.return_value = io.BytesIO(b"source")
        args = SimpleNamespace(from_archive=None)
        with patch.object(media, "speech_cmake", return_value="cmake"), \
                patch.object(media, "SOURCE_SHA", hashlib.sha256(b"source").hexdigest()):
            staged = self.root / "staging"
            staged.mkdir()
            # Stop at extraction to verify the downloads without compiling anything.
            with self.assertRaises(media.tarfile.ReadError):
                media.compile_speech(staged, self.dist / "helpers/whisper-cli", args)
            self.assertFalse((staged / self.model.name).exists())
        self.fetch.assert_called_once_with(media.SOURCE_URL, timeout=90)

    def test_helper_install_and_recheck_do_not_require_or_install_model(self):
        args = SimpleNamespace(check=False, speech=True, from_archive=None)

        def compile_fixture(staged, exe, args):
            (staged / exe.name).write_bytes(b"whisper")

        with patch.object(media, "compile_speech", side_effect=compile_fixture) as compile_tool:
            media.install(self.dist, args)
            media.install(self.dist, args)
            args.check = True
            media.install(self.dist, args)
        compile_tool.assert_called_once()
        self.assertFalse(self.model.parent.exists())
        exe = "whisper-cli.exe" if os.name == "nt" else "whisper-cli"
        self.assertCountEqual((p.name for p in (self.dist / "helpers").iterdir()),
                              [exe, "whisper-cli.sha256"])
        self.fetch.assert_not_called()
