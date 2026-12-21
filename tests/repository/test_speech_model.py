"""Exercise speech model installation without downloading or compiling a helper."""
import hashlib
from http.client import IncompleteRead
import io
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools import media, models
from tools.repository.paths import directory


def response(payload):
    stream = io.BytesIO(payload)
    stream.geturl = lambda: media.MODEL_URL
    return stream


class SpeechModelTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=directory(media.ROOT, ".work", create=True))
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.dist = self.root / "dist"
        self.model = self.dist / "helpers/ggml-base.bin"
        self.payload = b"speech model"
        settings = patch.multiple(media, ROOT=self.root, MODEL_SIZE=len(self.payload),
                                  MODEL_SHA=hashlib.sha256(self.payload).hexdigest())
        settings.start()
        self.addCleanup(settings.stop)
        opener = Mock()
        self.fetch = opener.return_value.open
        for module in (media, models):
            network = patch.object(module, "build_opener", opener)
            network.start()
            self.addCleanup(network.stop)

    def test_check_reads_only_destination_and_offline_can_reuse_local_copy(self):
        cache = self.root / ".work/media/helpers/ggml-base.bin"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b"damaged")
        source = self.root / "helpers/ggml-base.bin"
        source.parent.mkdir()
        source.write_bytes(self.payload)
        with self.assertRaisesRegex(ValueError, "ggml-base.bin"):
            media.speech_model(self.dist, check=True)
        self.assertFalse(self.dist.exists())
        media.speech_model(self.dist, offline=True)
        self.assertEqual(self.model.read_bytes(), self.payload)
        self.assertEqual(cache.read_bytes(), b"damaged")
        with patch.object(media, "fetch") as copy:
            media.speech_model(self.dist, check=True)
            media.speech_model(self.dist)
            copy.assert_not_called()
        self.model.write_bytes(self.payload.upper())
        cache.write_bytes(self.payload)
        with patch.object(media, "stage_model", wraps=media.stage_model) as install:
            media.speech_model(self.dist, offline=True)
            self.assertEqual(install.call_args.args[1], cache)
        self.assertEqual(self.model.read_bytes(), self.payload)
        self.fetch.assert_not_called()

    def test_failure_preserves_installed_files_and_retry_downloads_only_model(self):
        self.model.parent.mkdir(parents=True)
        self.model.write_bytes(b"old")
        helper = self.model.with_name("whisper-cli")
        helper.write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "--offline"):
            media.speech_model(self.dist, offline=True)
        self.fetch.assert_not_called()
        self.fetch.side_effect = [IncompleteRead(b"short"), response(b"short"),
                                  response(self.payload.upper()), response(self.payload)]
        for message in ("中断", "不完整", "SHA-256"):
            with self.assertRaisesRegex(ValueError, message):
                media.speech_model(self.dist)
            self.assertEqual(self.model.read_bytes(), b"old")
            self.assertCountEqual(self.model.parent.iterdir(), [helper, self.model])
            self.assertFalse(list((self.root / ".work").iterdir()))
        with patch.object(media, "speech_cmake") as cmake:
            media.speech_model(self.dist)
            cmake.assert_not_called()
        self.assertEqual([call.args[0] for call in self.fetch.call_args_list], [media.MODEL_URL] * 4)
        self.assertEqual(self.model.read_bytes(), self.payload)
        self.assertEqual(helper.read_bytes(), b"keep")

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
            media.speech_model(self.dist / ".." / "dist")
        other = self.root / "outside"
        other.mkdir()
        sentinel = other / self.model.name
        sentinel.write_bytes(self.payload)
        for path, target in ((self.model, sentinel), (self.root / ".work", other),
                             (self.root / "helpers", other)):
            self.symlink(path, target)
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "链接"):
                media.speech_model(self.dist)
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
            media.speech_model(self.dist)
        self.assertFalse(list(outside.iterdir()))
        self.assertFalse(list((self.root / ".work").iterdir()))

    def test_helper_build_reuses_dist_model_unless_explicitly_overridden(self):
        self.model.parent.mkdir(parents=True)
        self.model.write_bytes(self.payload)
        exe = self.root / ".work/media/helpers/whisper-cli"
        exe.parent.mkdir(parents=True)
        archive = self.root / "source.tar.gz"
        archive.write_bytes(b"source")
        self.fetch.return_value = io.BytesIO(archive.read_bytes())
        args = SimpleNamespace(from_archive=None, from_model=None)
        with patch.object(media, "speech_cmake", return_value="cmake"), \
                patch.object(media, "SOURCE_SHA", hashlib.sha256(archive.read_bytes()).hexdigest()):
            staged = self.root / "staging"
            staged.mkdir()
            # Stop at extraction, after both inputs have been obtained.
            with self.assertRaises(media.tarfile.ReadError):
                media.compile_speech(staged, exe, args)
            self.assertEqual((staged / self.model.name).read_bytes(), self.payload)
            args.from_archive = archive
            args.from_model = self.root / "explicit.bin"
            args.from_model.write_bytes(b"wrong")
            manual = self.root / "manual"
            manual.mkdir()
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                media.compile_speech(manual, exe, args)
        self.fetch.assert_called_once_with(media.SOURCE_URL, timeout=90)
