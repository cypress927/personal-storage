"""Only synthetic, private sources. No external downloads or host compilers."""

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools.repository import collect, environment, packages, profiles
from tools.repository.paths import directory


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class CollectionTests(unittest.TestCase):
    def setUp(self):
        work = directory(Path(__file__).resolve().parents[2], ".work", create=True)
        temp = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dest = self.root / "payload"
        self.dest.mkdir()
        self.target = "aarch64-apple-darwin"
        self.modules = self.root / "node_modules"
        self.env = {"CLOUD_DRIVE_PLAYWRIGHT": str(self.modules / "playwright")}
        no_network = patch.object(collect, "urlopen", side_effect=AssertionError("network"))
        no_network.start()
        self.addCleanup(no_network.stop)

    def collect(self, kind, source=None):
        return collect.collect(kind, self.root, self.dest, self.env, self.target, True, source)

    def playwright(self):
        for name in ("playwright", "playwright-core", "unused"):
            pkg = {"name": name, "version": "1.62.1"}
            if name == "playwright":
                pkg["dependencies"] = {"playwright-core": "1.62.1"}
                pkg["optionalDependencies"] = {"optional": "3"}
            write(self.modules / name / "package.json", json.dumps(pkg))
        write(self.modules / "playwright-core/browsers.json",
              '{"browsers":[{"name":"chromium-headless-shell","revision":"1234","browserVersion":"33"}]}')

    def test_playwright_explicit_selection_only_includes_deps(self):
        self.playwright()
        write(self.modules / "playwright/.npmrc", "secret")
        write(self.modules / "playwright/node_modules/unused/private", "secret")
        info = self.collect("playwright")
        self.assertEqual(info["revision"], "1234")
        self.assertEqual({p.name for p in self.dest.iterdir()}, {"playwright", "playwright-core"})
        self.assertFalse((self.dest / "playwright/.npmrc").exists())
        self.assertFalse((self.dest / "playwright/node_modules/unused").exists())
        self.assertEqual(info, collect.playwright_info(self.root, {}, self.dest))

    def test_selected_directories_and_installer_entries_cannot_block_cleanup(self):
        self.playwright()
        write(self.modules / "unused/data/objects/example", "not selected")
        selected = self.modules / "playwright/data/objects/example"
        write(selected, "keep")
        with self.assertRaisesRegex(ValueError, "运行数据"):
            self.collect("playwright")
        self.assertFalse((self.dest / "playwright/data/objects").exists())
        self.assertEqual(selected.read_text(), "keep")

        archive = self.root / "example.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("example/lib/data/STAGING/file", b"private")
            bundle.writestr("example/bin/tool", b"tool")
        with self.assertRaisesRegex(ValueError, "运行数据"):
            collect._unpack(archive, self.dest, lambda name: name)
        self.assertFalse((self.dest / "lib/data/STAGING").exists())
        collect._unpack(archive, self.dest, lambda name: name if name.startswith("bin/") else None)
        self.assertEqual((self.dest / "bin/tool").read_bytes(), b"tool")

    def test_playwright_mismatched_core(self):
        self.playwright()
        write(self.modules / "playwright-core/package.json", '{"name":"playwright-core","version":"1.62.0"}')
        with self.assertRaisesRegex(ValueError, "playwright-core"):
            self.collect("playwright", self.modules)

    def test_browser_requires_matching_revision_and_omits_user_cache(self):
        self.playwright()
        cache = self.root / "browsers"
        self.env["PLAYWRIGHT_BROWSERS_PATH"] = str(cache)
        write(cache / "chromium_headless_shell-13/headless_shell", "old")
        write(cache / ".links/user", "secret")
        with self.assertRaisesRegex(ValueError, "1234"):
            collect.browser_info(self.root, self.env)
        with self.assertRaises(collect.MissingResource):
            self.collect("browser")
        with self.assertRaises(ValueError) as explicit:
            self.collect("browser", cache)
        self.assertNotIsInstance(explicit.exception, collect.MissingResource)
        shell = "chromium_headless_shell-1234"
        write(cache / shell / "chrome/headless_shell", "shell")
        write(cache / shell / "DEPENDENCIES_VALIDATED", "user")
        self.assertEqual(self.collect("browser")["revision"], "1234")
        self.assertEqual([p.name for p in self.dest.iterdir()], [shell])
        self.assertFalse((self.dest / shell / "DEPENDENCIES_VALIDATED").exists())

    def test_browser_omits_only_windows_shell_runtime_logs_without_changing_the_cache(self):
        self.playwright()
        cache = self.root / "browsers"
        shell = Path("chromium_headless_shell-1234")
        logs = ("chrome-headless-shell-win64/debug.log", "Chrome-Win/DEBUG.LOG")
        keep = ("chrome-headless-shell-win64/chrome-headless-shell.exe", "Chrome-Win/headless_shell.exe",
                "debug.log", "other/debug.log", "sub/chrome-win/debug.log", "chrome-win64/debug.log",
                "chrome-headless-shell-win64/debug.log.bak")
        for name in logs + keep:
            write(cache / shell / name, name)
        self.collect("browser", cache)
        for name in logs:
            self.assertFalse((self.dest / shell / name).exists(), name)
            self.assertEqual((cache / shell / name).read_text(), name)
        for name in keep:
            self.assertEqual((self.dest / shell / name).read_text(), name)

    def test_system_browser_runs_in_a_private_directory_without_changing_cache(self):
        self.playwright()
        cache = self.root / "browsers"
        self.env["PLAYWRIGHT_BROWSERS_PATH"] = str(cache)
        shell = Path("chromium_headless_shell-1234/chrome-headless-shell-win64")
        write(cache / shell / "chrome-headless-shell.exe", "binary")
        write(cache / shell / "debug.log", "before")
        versions = {"browser": collect.browser_info(self.root, self.env)}
        with environment.browser_session(self.root, profiles.system(), self.env, versions) as child:
            stage = Path(child["PLAYWRIGHT_BROWSERS_PATH"])
            self.assertFalse((stage / shell / "debug.log").exists())
            write(stage / shell / "debug.log", "during")
        self.assertFalse(stage.exists())
        self.assertEqual((cache / shell / "debug.log").read_text(), "before")

    def test_online_browser_retry_reclaims_download_even_when_cache_becomes_available(self):
        self.playwright()
        write(self.modules / "playwright/cli.js", "fixture")
        cache = self.root / "browsers"
        self.env["PLAYWRIGHT_BROWSERS_PATH"] = str(cache)
        shell = Path("chromium_headless_shell-1234/headless_shell")
        tmp = self.root / ".work/tmp"
        self.env.update(TMPDIR=str(tmp), TMP=str(tmp), TEMP=str(tmp))
        unrelated = tmp / "other" / shell
        write(unrelated, "keep")
        remove = shutil.rmtree

        def busy(folder, *args, **kwargs):
            if any(Path(folder).rglob("headless_shell")):
                raise PermissionError("busy")
            remove(folder, *args, **kwargs)

        def download(root, env, args):
            for key in ("TMPDIR", "TMP", "TEMP"):
                write(Path(env[key]) / f"{key}.zip", "partial")
            write(Path(env["PLAYWRIGHT_BROWSERS_PATH"]) / shell, "download")

        def export():
            with packages.staging(self.root, "bundle") as stage:
                dest = stage / "browser"
                dest.mkdir()
                collect.collect("browser", self.root, dest, self.env, self.target, False)
                return (dest / shell).read_text(encoding="utf-8")

        with patch.object(collect, "_run", side_effect=download) as install:
            with patch.object(shutil, "rmtree", busy), self.assertRaisesRegex(PermissionError, "重试 env prepare"):
                export()
            write(cache / shell, "cached")
            self.assertEqual(export(), "cached")
            install.assert_called_once()
        self.assertEqual(set(self.root.rglob("headless_shell")), {cache / shell, unrelated})
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "keep")
        self.assertFalse(list(tmp.rglob("*.zip")))

    def installer(self, malicious=False):
        title = f"rust-1.90.0-{self.target}"
        archive = self.root / (title + ".tar.xz")
        with tarfile.open(archive, "w:xz") as bundle:
            for name in ("rustc/bin/rustc", "rustc/bin/rustdoc", "cargo/bin/cargo", "install.sh",
                         "rustfmt-preview/bin/rustfmt", "clippy-preview/bin/cargo-clippy",
                         "rustfmt-preview/bin/cargo-fmt", "clippy-preview/bin/clippy-driver",
                         f"rust-std-{self.target}/lib/rustlib/{self.target}/lib/libstd.rlib",
                         "rustc/bin/../../outside" if malicious else "README"):
                if "/bin/" in name and ".." not in name:
                    name += collect.EXE
                item = tarfile.TarInfo(title + "/" + name)
                item.size = 3
                item.mode = 0o755
                bundle.addfile(item, io.BytesIO(b"abc"))
        write(Path(str(archive) + ".sha256"), digest(archive))
        return archive

    def test_rust_offline_installer(self):
        archive = self.installer()
        meta = self.collect("rust", archive)
        self.assertEqual(meta["version"], "1.90.0")
        self.assertEqual((self.dest / ("bin/rustc" + collect.EXE)).read_bytes(), b"abc")
        self.assertFalse((self.dest / "install.sh").exists())
        self.assertEqual(digest(self.dest / "offline" / archive.name), digest(archive))

    def test_invalid_installer(self):
        archive = self.installer(malicious=True)
        with self.assertRaises(ValueError):
            self.collect("rust", archive)
        self.assertFalse((self.root / "outside").exists())

    def test_rejects_wrong_installer_digest_before_extraction(self):
        archive = self.installer()
        archive.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.collect("rust", archive)
        self.assertFalse((self.dest / "bin").exists())

    def test_rust_download_uses_host_release_and_installed_checksum(self):
        archive = self.installer()
        sysroot = self.root / "sysroot"
        write(sysroot / ("bin/rustc" + collect.EXE), "mock")
        url = "https://static.rust-lang.org/dist/2026-01-01/" + archive.name
        write(sysroot / "lib/rustlib/multirust-channel-manifest.toml",
              f'[pkg.rust.target.{self.target}]\nxz_hash = "{digest(archive)}"\nxz_url = "{url}"')
        response = io.BytesIO(archive.read_bytes())
        response.geturl = lambda: url
        with patch.object(collect, "_run", side_effect=[str(sysroot), f"host: {self.target}\nrelease: 1.90.0"]), \
                patch.object(collect, "urlopen", return_value=response) as download:
            meta = collect.collect("rust", self.root, self.dest, {}, self.target, False)
            download.assert_called_once_with(url, timeout=120)
            self.assertEqual(meta["archive"], archive.name)

    def test_node_archive_includes_npm_without_global_modules(self):
        title = "node-v22.0.0"
        names = {"node_modules/npm/package.json": '{"version":"10.0.0"}',
                 "node_modules/npm/bin/npm-cli.js": "npm",
                 "node_modules/npm/bin/npx-cli.js": "npx",
                 "node_modules/unrelated/config": "secret"}
        if os.name == "nt":
            self.target = "x86_64-pc-windows-msvc"
            title += "-win-x64"
            archive = self.root / (title + ".zip")
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr(title + "/node.exe", "node")
                for key, value in names.items():
                    bundle.writestr(title + "/" + key, value)
        else:
            title += "-darwin-arm64"
            archive = self.root / (title + ".tar.xz")
            entries = {"lib/" + path: value for path, value in names.items()}
            entries["bin/node"] = "node"
            with tarfile.open(archive, "w:xz") as bundle:
                for key, value in entries.items():
                    member = tarfile.TarInfo(title + "/" + key)
                    member.size = len(value)
                    bundle.addfile(member, io.BytesIO(value.encode()))
        write(Path(str(archive) + ".sha256"), digest(archive))
        self.assertEqual(self.collect("node", archive), {"version": "22.0.0", "npm": "10.0.0"})
        self.assertTrue((self.dest / "bin" / ("npm.cmd" if os.name == "nt" else "npm")).is_file())
        self.assertFalse((self.dest / "lib/node_modules/unrelated").exists())

    def test_cargo_vendor_requires_matching_lock_and_no_extra_files(self):
        packages = self.root / "vendor"
        crate = packages / "sample-1.0.0"
        lock = '[[package]]\nname = "sample"\nversion = "1.0.0"\n' \
               'source = "registry+https://github.com/rust-lang/crates.io-index"\nchecksum = "' + "a"*64 + '"\n'
        write(self.root / "Cargo.lock", lock)
        write(crate / "Cargo.toml", "[package]")
        write(crate / ".cargo-checksum.json", json.dumps(
            {"package": "a"*64, "files": {"Cargo.toml": digest(crate / "Cargo.toml")}}))
        write(crate / "user", "secret")
        write(packages / "another/user", "secret")
        (self.root / "Cargo.lock").write_bytes(lock.replace("\n", "\r\n").encode())
        info = self.collect("cargo", packages)
        self.assertEqual(info["lock"], hashlib.sha256(lock.encode()).hexdigest())
        self.assertEqual(info["lock_format"], "lf-v1")
        self.assertFalse((self.dest / "sample-1.0.0/user").exists())
        self.assertFalse((self.dest / "another").exists())
        self.assertTrue((self.dest / "sample-1.0.0/Cargo.toml").exists())
        write(crate / "Cargo.toml", "changed")
        self.dest = self.root / "again"
        self.dest.mkdir()
        with self.assertRaisesRegex(ValueError, "Cargo.toml"):
            self.collect("cargo", packages)

    def test_cargo_no_fetch_when_offline(self):
        write(self.root / "Cargo.lock", "")
        compiler = self.root / ("cargo" + collect.EXE)
        write(compiler, "fake")
        compiler.chmod(0o755)
        self.env["PATH"] = str(self.root)
        with patch("subprocess.run") as run:
            run.return_value.returncode = 1
            run.return_value.stderr = "offline mode"
            with self.assertRaisesRegex(collect.MissingResource, "cargo|Cargo"):
                self.collect("cargo")
            self.assertIn("--offline", run.call_args[0][0])
            self.assertEqual(list(self.dest.iterdir()), [])

    def test_rust_missing_receipt_leaves_empty_destination_for_retry(self):
        sysroot = self.root / "sysroot"
        write(sysroot / ("bin/rustc" + collect.EXE), "mock")
        write(sysroot / "lib/rustlib" / ("manifest-rustc-" + self.target), "file:bin/rustc")
        with patch.object(collect, "_run", side_effect=[str(sysroot), f"host: {self.target}\nrelease: 1.90.0"]):
            with self.assertRaisesRegex(collect.MissingResource, "cargo"):
                self.collect("rust")
        self.assertEqual(list(self.dest.iterdir()), [])
