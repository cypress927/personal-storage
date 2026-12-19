"""Pinned network helper tests with local ZIPs and simulated HTTPS failures."""
import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request
import zipfile

from tools import rclone
from tools.repository.paths import directory


class RcloneTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=directory(rclone.ROOT, ".work", create=True))
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.name = f"rclone-{rclone.VERSION}-osx-arm64"
        self.exe = self.base / "helpers" / ("rclone.exe" if os.name == "nt" else "rclone")
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr(f"{self.name}/{self.exe.name}", b"helper")
        self.payload = archive.getvalue()
        self.expected = hashlib.sha256(self.payload).hexdigest()
        opener = patch.object(rclone, "build_opener")
        self.fetch = opener.start().return_value.open
        self.addCleanup(opener.stop)

    def invoke(self, *args):
        with patch("sys.argv", ["rclone.py", "--directory", str(self.base), *args]), \
                patch.object(rclone, "package", return_value=(self.name, self.expected)):
            rclone.run()

    def test_fallback_after_forbidden_keeps_version_and_checksum(self):
        self.fetch.side_effect = [HTTPError("", 403, "Forbidden", {}, None), io.BytesIO(self.payload)]
        self.invoke()
        self.invoke("--check")
        self.invoke()
        self.assertEqual([item.args[0] for item in self.fetch.call_args_list], [
            f"https://downloads.rclone.org/{rclone.VERSION}/{self.name}.zip",
            f"https://github.com/rclone/rclone/releases/download/{rclone.VERSION}/{self.name}.zip",
        ])
        self.assertTrue(rclone.verify(self.exe, self.exe.with_suffix(".sha256"), self.expected))

    def test_failed_backup_preserves_existing_helper_and_explains_local_recovery(self):
        self.exe.parent.mkdir()
        self.exe.write_bytes(b"old")
        for failure in (URLError("offline"), io.BytesIO(b"invalid")):
            self.fetch.side_effect = [URLError("offline"), failure]
            with self.assertRaisesRegex(ValueError, "--from-archive"):
                self.invoke()
            self.assertEqual(self.exe.read_bytes(), b"old")
            self.assertEqual(list(self.exe.parent.iterdir()), [self.exe])

    def test_bad_digest_stops_instead_of_retrying(self):
        self.fetch.return_value = io.BytesIO(b"wrong digest")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.invoke()
        self.fetch.assert_called_once()
        self.assertFalse(self.exe.exists())

    def test_explicit_source_never_downloads(self):
        archive = self.base / "test.zip"
        archive.write_bytes(b"damaged")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.invoke("--from-archive", str(archive))
        archive.write_bytes(self.payload)
        self.invoke("--from-archive", str(archive))
        self.fetch.assert_not_called()

    def test_redirect_only_to_exact_https_release_host(self):
        handler = rclone.ReleaseRedirect()
        origin = Request(f"https://github.com/rclone/rclone/releases/download/{rclone.VERSION}/{self.name}.zip")
        target = "https://release-assets.githubusercontent.com/file"
        self.assertEqual(handler.redirect_request(origin, None, 302, "", {}, target).full_url, target)
        for url in ("http://release-assets.githubusercontent.com/file",
                    "https://release-assets.githubusercontent.com.example.com/file",
                    "https://release-assets.githubusercontent.com@wrong.invalid/file",
                    "https://release-assets.githubusercontent.com:8080/file"):
            with self.assertRaises(ValueError):
                handler.redirect_request(origin, None, 302, "", {}, url)
