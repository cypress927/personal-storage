"""Developer preparation must find missing inputs before copying a native SDK."""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from tools import media
from tools.repository import assets, collect, environment, prepare, profiles, windows_msvc, windows_sdk
from tools.repository.paths import directory


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def modules(base, version="1.62.1"):
    for name in ("playwright", "playwright-core"):
        pkg = {"name": name, "version": version}
        if name == "playwright":
            pkg["dependencies"] = {"playwright-core": version}
        write(base / name / "package.json", json.dumps(pkg))
    write(base / "playwright-core/browsers.json",
          '{"browsers":[{"name":"chromium-headless-shell","revision":"1234","browserVersion":"151"}]}')


class PreparationTests(unittest.TestCase):
    def setUp(self):
        work = directory(Path(__file__).resolve().parents[2], ".work", create=True)
        scratch = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name) / "仓库 copy"
        self.stage = directory(Path(scratch.name), "仓库 copy", ".work", "stage", create=True)
        self.env = {"PATH": "", "HOME": str(self.root / ".work/home"),
                    "LOCALAPPDATA": str(self.root / ".work/cache")}
        self.runtime = Mock(side_effect=environment.MissingRuntime("需要 V8"))
        self.net = self.mock(prepare, "urlopen", side_effect=AssertionError("network"))

    def mock(self, target, name, **kwargs):
        patcher = patch.object(target, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_offline_collects_problems_before_any_copies_or_network(self):
        self.mock(profiles, "target", return_value="x86_64-pc-windows-msvc")
        self.mock(windows_sdk, "installed_sdk", side_effect=ValueError("Windows SDK 未安装"))
        self.mock(windows_sdk, "msvc_root", side_effect=ValueError("MSVC 未安装"))
        self.mock(environment, "required_tools", side_effect=ValueError("rustc"))
        self.mock(collect, "_run", side_effect=ValueError("node"))
        self.mock(assets, "check", return_value=False)
        capture = self.mock(collect, "collect")
        with self.assertRaises(ValueError) as error:
            prepare.collect_all(self.root, self.env, self.stage, True, self.runtime)
        for detail in ("Windows SDK", "MSVC", "rustc", "node", "Playwright", "1.62.1", "Chromium",
                       "astronaut.png", "chelsea.png", "V8", *profiles.MEDIA):
            self.assertIn(detail, str(error.exception))
        self.assertFalse(list(self.stage.iterdir()))
        self.net.assert_not_called()
        capture.assert_not_called()

    def visual_studio_cmake(self):
        self.mock(profiles, "target", return_value="x86_64-pc-windows-msvc")
        vs = self.root / "Microsoft Visual Studio/18/Community"
        vc = vs / "VC/Tools/MSVC/14.52.37025"
        for name in windows_sdk.VC_FILES:
            write(vc / name, "MSVC")
        write(vs / "VC/Auxiliary/Build/Microsoft.VCToolsVersion.default.txt", vc.name)
        cmake = vs / "Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin/cmake.exe"
        write(cmake, "CMake")
        cmake.chmod(0o755)
        return vs, vc, cmake

    def test_windows_preflight_finds_visual_studio_cmake_outside_path(self):
        vs, _, cmake = self.visual_studio_cmake()
        self.env["PROGRAMFILES(X86)"] = str(self.root)
        write(self.root / "Microsoft Visual Studio/Installer/vswhere.exe", "vswhere")
        self.mock(windows_sdk.subprocess, "run", return_value=Mock(returncode=0, stdout=str(vs).encode()))
        target = profiles.target()
        self.mock(environment, "required_tools", return_value={"target": target, "rustc": "release: 1.100.1"})
        self.mock(collect, "_run", return_value="24.22.3 win32 x64")
        self.mock(assets, "local_source", return_value=None)
        self.mock(windows_sdk, "installed_sdk", return_value=(self.root / "Kit", "10.0.26100.0"))
        self.mock(windows_msvc, "_plan")
        before = self.env.copy()
        prepare._preflight(self.root, self.env, target, False, self.runtime)
        self.assertEqual(self.env, before)
        self.assertEqual(Path(environment.speech_cmake(self.env)), cmake)
        cmake.unlink()
        with self.assertRaisesRegex(ValueError, "用于 Windows 的 C\\+\\+ CMake 工具"):
            prepare._preflight(self.root, self.env, target, False, self.runtime)
        # An already verified helper needs no build tools.
        with patch.object(assets, "local_source", return_value=self.root):
            prepare._preflight(self.root, self.env, target, False, self.runtime)

    def test_speech_configure_and_build_use_absolute_cmake_from_selected_vs(self):
        _, vc, cmake = self.visual_studio_cmake()
        self.env["VCTOOLSINSTALLDIR"] = str(vc)
        self.mock(media, "fetch")
        self.mock(media.tarfile, "open")
        run = self.mock(media.subprocess, "run")
        write(self.stage / "build/bin/Release/whisper-cli.exe", "built")
        with patch.dict(os.environ, self.env):
            media.compile_speech(self.stage, Path("whisper-cli.exe"), Mock())
        self.assertEqual([call.args[0][:2] for call in run.call_args_list],
                         [[str(cmake), "-S"], [str(cmake), "--build"]])

    def test_cmake_on_path_wins_without_querying_visual_studio(self):
        self.mock(profiles, "target", return_value="x86_64-pc-windows-msvc")
        self.mock(windows_sdk, "msvc_root", side_effect=AssertionError("unexpected VS probe"))
        cmake = self.root / "bin" / ("cmake.exe" if os.name == "nt" else "cmake")
        write(cmake, "CMake")
        cmake.chmod(0o755)
        self.env["PATH"] = str(cmake.parent)
        self.assertEqual(environment.speech_cmake(self.env), str(cmake))

    def test_install_exact_playwright_in_scratch_without_global_or_project_settings(self):
        node = self.stage / "node"
        cli = node / "lib/node_modules/npm/bin/npm-cli.js"
        write(cli, "npm")
        self.env.update(NPM_CONFIG_PREFIX="global", npm_config_cache="outside", NODE_PATH="external")
        dest = directory(self.stage, "playwright", create=True)

        def install(root, env, command):
            self.assertTrue(root.is_relative_to(self.stage))
            self.assertEqual(command[:3], ["node", str(cli), "install"])
            self.assertIn("playwright@1.62.1", command)
            self.assertIn("--ignore-scripts", command)
            self.assertIn("--no-save", command)
            self.assertNotIn("NPM_CONFIG_PREFIX", env)
            self.assertNotIn("NODE_PATH", env)
            self.assertTrue(Path(env["npm_config_cache"]).is_relative_to(self.root / ".work"))
            modules(root / "node_modules")
            write(root / "node_modules/other/private", "secret")

        self.mock(collect, "_run", side_effect=install)
        result = prepare._install_playwright(self.root, self.env, node, dest)
        self.assertEqual(result["revision"], "1234")
        self.assertEqual({p.name for p in dest.iterdir()}, {"playwright", "playwright-core"})
        self.assertEqual(set(self.stage.iterdir()), {node, dest})
        self.assertFalse((self.root / "node_modules").exists())

    def test_fixtures_are_pinned_and_unrelated_files_stay_out(self):
        dest = directory(self.stage, "fixtures", create=True)
        cache = directory(self.root, ".work", "vision", create=True)
        write(cache / "astronaut.png", "a")
        write(cache / "private.png", "private")
        url = "https://raw.githubusercontent.com/scikit-image/scikit-image/v0.25.2/skimage/data/chelsea.png"
        download = io.BytesIO(b"c")
        download.geturl = lambda: url
        self.net.side_effect = None
        self.net.return_value = download
        sums = {name: hashlib.sha256(name[0].encode()).hexdigest() for name in assets.SAMPLES}
        with patch.dict(assets.SAMPLE_DIGESTS, sums):
            prepare._fixtures(self.root, dest, False)
        self.assertEqual(self.net.call_args.args[0], url)
        self.assertEqual({p.name: p.read_bytes() for p in dest.iterdir()},
                         {"astronaut.png": b"a", "chelsea.png": b"c"})
        self.assertFalse((cache / "chelsea.png").exists())

    def test_modified_local_sample_prevents_offline_copy(self):
        write(self.root / ".work/vision/astronaut.png", "private")
        with self.assertRaisesRegex(ValueError, "astronaut.png"):
            prepare._fixtures(self.root, self.stage, True)
        self.assertFalse(list(self.stage.iterdir()))
        self.net.assert_not_called()

    def test_local_playwright_must_match_before_it_can_be_reused(self):
        source = self.root / ".work/node_modules"
        modules(source, "1.61.0")
        with self.assertRaisesRegex(ValueError, "1.62.1"):
            prepare._modules(self.root, self.env, True)
        self.assertIsNone(prepare._modules(self.root, self.env, False))
        modules(source)
        self.assertEqual(prepare._modules(self.root, self.env, False), source)
        self.assertEqual(prepare._modules(self.root, self.env, True), source)

    def test_wrong_download_digest_is_never_accepted(self):
        download = io.BytesIO(b"unexpected image")
        download.geturl = lambda: self.net.call_args.args[0]
        self.net.side_effect = None
        self.net.return_value = download
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            prepare._fixtures(self.root, self.stage, False)

    def test_online_failure_before_native_copy_then_complete_retry(self):
        self.mock(profiles, "target", return_value="x86_64-pc-windows-msvc")
        sources = dict.fromkeys(profiles.MEDIA + ("playwright",))
        sources["windows-sdk"] = (self.root / "Kit", "10.0.26100.0")
        self.mock(prepare, "_preflight", return_value=sources)
        self.mock(environment, "bind")
        write(self.root / "tools/v8.json", '{"version":"1.2.3"}')
        v8 = self.root / ".work/v8.gz"
        write(v8, "test")
        order = []

        def runtime(env, offline, target):
            self.assertFalse(offline)
            order.append("v8")
            env.update(RUSTY_V8_ARCHIVE=str(v8), CLOUD_DRIVE_V8_FILENAME=v8.name)

        def capture(part, root, dest, env, target, offline, source):
            order.append(part)
            if part == "rust":
                self.assertTrue(offline)
            if part == "browser":
                return {"revision": "1234"}
            return {"version": "test"}

        def asset(root, env, args, part, dest, source):
            order.append(part)
            return {"version": "test"}

        sdk = self.mock(windows_sdk, "collect", return_value={"version": "10.0.26100.0"})
        self.mock(collect, "collect", side_effect=capture)
        self.mock(assets, "collect", side_effect=asset)
        self.mock(prepare, "_fixtures", return_value={"version": "test"})
        install = self.mock(prepare, "_install_playwright", side_effect=ValueError("npm"))
        before = self.env.copy()
        with self.assertRaisesRegex(ValueError, "npm"):
            prepare.collect_all(self.root, self.env, self.stage, False, runtime)
        self.assertEqual(order, ["node"])
        sdk.assert_not_called()
        install.side_effect = None
        install.return_value = {"version": "1.62.1", "revision": "1234"}
        new = directory(self.stage.parent, "retry", create=True)
        parts, components = prepare.collect_all(self.root, self.env, new, False, runtime)
        self.assertEqual(set(parts), set(profiles.available_components()))
        self.assertEqual(set(components), set(parts))
        self.assertEqual(order[-1], "msvc")
        self.assertTrue(all(p.parent == new for p in parts.values()))
        self.assertEqual(sdk.call_args.kwargs["origin"], "installed")
        self.assertEqual(sdk.call_args.kwargs["version"], "10.0.26100.0")
        self.assertEqual(self.env, before)
