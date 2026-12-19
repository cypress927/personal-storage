"""Fixtures contain real aliases, never files from the installed SDK."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from tools.repository import apple_sdk
from tools.repository.paths import directory


ROOT = Path(__file__).resolve().parents[2]


class AppleSDKTests(unittest.TestCase):
    def setUp(self):
        folder = directory(ROOT, ".work", create=True)
        temp = tempfile.TemporaryDirectory(dir=folder)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.sdk = self.root / "MacOSX27.3.sdk"
        self.dest = self.root / "payload"
        self.dest.mkdir()
        self.framework = "System/Library/Frameworks/CoreFoundation.framework"
        self.write("SDKSettings.json", json.dumps({"Version": "27.3", "CanonicalName": "macosx27.3"}))
        for name in ("usr/include/stdio.h", "usr/include/c++/v1/vector", "usr/lib/libSystem.B.tbd",
                     "usr/lib/libc++.1.tbd", self.framework + "/Versions/A/CoreFoundation.tbd",
                     self.framework + "/Versions/A/Headers/CoreFoundation.h"):
            self.write(name, "ok")
        self.alias("usr/lib/libSystem.tbd", "libSystem.B.tbd")
        self.alias("usr/lib/libc++.tbd", "libc++.1.tbd")
        self.alias(self.framework + "/Versions/Current", "A", True)
        self.alias(self.framework + "/Headers", "Versions/Current/Headers", True)
        self.alias(self.framework + "/CoreFoundation.tbd", "Versions/Current/CoreFoundation.tbd")

    def write(self, name, content):
        file = self.sdk / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

    def alias(self, name, target, folder=False):
        try:
            (self.sdk / name).symlink_to(target, target_is_directory=folder)
        except OSError as exc:
            if os.name == "nt" and getattr(exc, "winerror", 0) == 1314:
                self.skipTest("需要创建符号链接的权限")
            raise

    def test_export_materializes_sdk_local_aliases_only(self):
        self.write("usr/share/man/unused", "unused")
        self.write("private", "unrelated")
        self.write("usr/include/ruby/ruby.h", "ok")
        self.alias("usr/include/ruby/ruby", ".", True)
        self.alias("usr/include/nested", "../lib/libSystem.tbd")
        alias = self.root / "MacOSX.sdk"
        alias.symlink_to(self.sdk.name, target_is_directory=True)
        metadata = apple_sdk.collect(self.dest, alias)
        sdk = self.dest / "MacOSX.sdk"
        self.assertEqual(metadata["version"], "27.3")
        self.assertEqual(apple_sdk.version(sdk), "27.3")
        self.assertFalse(any(path.is_symlink() for path in sdk.rglob("*")))
        self.assertFalse((sdk / "private").exists())
        self.assertFalse((sdk / "usr/share").exists())
        self.assertFalse((sdk / "usr/include/ruby/ruby").exists())
        self.assertTrue((sdk / "usr/include/ruby/ruby.h").is_file())
        self.assertTrue((sdk / self.framework / "Headers/CoreFoundation.h").is_file())
        self.assertEqual((sdk / "usr/include/nested").read_bytes(), b"ok")
        (sdk / "usr/lib/libSystem.tbd").unlink()
        with self.assertRaises(ValueError):
            apple_sdk.version(sdk)

    def test_nested_alias_cannot_redirect_to_an_external_parent(self):
        self.write("private/file", "unrelated")
        self.alias("private/parent", "../..", True)
        self.alias("usr/include/alias", "../../private/parent/secret")
        (self.root / "secret").write_bytes(b"do not copy")
        with self.assertRaisesRegex(ValueError, "越界"):
            apple_sdk.collect(self.dest, self.sdk)
        self.assertFalse((self.dest / "MacOSX.sdk/usr/include/alias").exists())

    def test_cannot_follow_absolute_traversing_or_repeated_alias(self):
        secret = self.root / "secret"
        secret.write_bytes(b"do not copy")
        for target in (str(secret), "../../../secret", "bad", "missing", "../include"):
            with self.subTest(target=target), tempfile.TemporaryDirectory(dir=self.root) as dest:
                self.alias("usr/include/bad", target)
                with self.assertRaises(ValueError):
                    apple_sdk.collect(Path(dest), self.sdk)
                (self.sdk / "usr/include/bad").unlink()
                self.assertFalse(any(f.read_bytes() == secret.read_bytes()
                                     for f in Path(dest).rglob("*") if f.is_file()))

    def test_refuses_sdk_path_redirect_and_incorrect_platform(self):
        bad = self.root / "MacOSX.sdk"
        bad.symlink_to(self.sdk, target_is_directory=True)
        with self.assertRaises(ValueError):
            apple_sdk.collect(self.dest, bad)
        self.write("SDKSettings.json", json.dumps({"Version": "27.3", "CanonicalName": "iphoneos27.3"}))
        with self.assertRaises(ValueError):
            apple_sdk.collect(self.dest, self.sdk)
