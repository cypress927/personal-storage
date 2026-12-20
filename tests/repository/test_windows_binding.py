"""An inherited developer shell must not change a package selection."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import repo
from tools.repository import environment, packages, profiles, windows_sdk
from tools.repository.paths import TOOL_DIRS, directory, lock_info, program_path


def executable(folder, name):
    folder.mkdir(exist_ok=True, parents=True)
    target = folder / (name + (".exe" if os.name == "nt" else ""))
    target.touch()
    target.chmod(0o755)
    return target


@patch("platform.machine", return_value="AMD64")
@patch("platform.system", return_value="Windows")
class WindowsBindingTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=directory(repo.ROOT, ".work", create=True))
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name) / "源 码"
        work = directory(self.root.parent, self.root.name, ".work", create=True)
        config = patch.multiple(repo, ROOT=self.root, WORK=work, DIST=self.root / "dist", TARGET=work / "target")
        config.start()
        self.addCleanup(config.stop)
        self.host = self.root.parent / "host bin"
        self.paths = {name: work / name for name in ("rust", "node", "msvc", "windows-sdk")}
        self.vc = self.paths["msvc"] / "VC/Tools/MSVC/14.52.37025"
        self.selected = {}
        for name in ("rustc", "cargo", "rustdoc", "rustfmt", "cargo-fmt", "cargo-clippy", "clippy-driver", "node"):
            executable(self.host, name)
            folder = self.paths["node" if name == "node" else "rust"] / "bin"
            self.selected[name] = executable(folder, name)
        for name in windows_sdk.SDK_FILES:
            path = self.paths["windows-sdk"] / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        sdk_bin = self.paths["windows-sdk"] / "bin" / windows_sdk.VERSION / "x64"
        for name in ("cl", "link", "lib", "rc", "mt"):
            executable(self.host, name)
            folder = sdk_bin if name in ("rc", "mt") else self.vc / windows_sdk.BIN
            self.selected[name] = executable(folder, name)

    def bind(self, env):
        with patch.object(windows_sdk, "msvc_root", side_effect=AssertionError("host MSVC")), \
                patch.object(windows_sdk, "system_sdk", side_effect=AssertionError("host SDK")), \
                patch.object(environment, "_system_rust", side_effect=AssertionError("host Rust")), \
                patch("tools.repository.windows_msvc.packaged_root", return_value=self.vc), \
                patch.object(windows_sdk, "check"):
            environment.bind_build(self.root, env, self.paths, suite=True)

    def test_inherited_root_enclosing_checkout_does_not_remove_selected_bins(self, *_):
        env = {"PATH": f'"{self.host}"', "VCINSTALLDIR": str(self.root)}
        self.bind(env)
        for name, path in self.selected.items():
            with self.subTest(name=name):
                self.assertEqual(Path(program_path(env, name)), path)
                path.unlink()
                with self.assertRaisesRegex(FileNotFoundError, name):
                    program_path(env, name)

    def test_mixed_case_overrides_cannot_change_selected_tools(self, *_):
        self.paths.update({name: repo.WORK / name for name in ("playwright", "browser")})
        overrides = ["CARGO_BUILD_RUSTC", "Rustc_Wrapper", "rUsTfLaGs", "CC_X86_64_PC_WINDOWS_MSVC",
                     "Target_Rc", "MT_x86_64-pc-windows-msvc", "Host_Ar", "Node_Options", "Playwright_Nodejs_Path"]
        env = dict.fromkeys(overrides, "outside")
        env.update(Path=f'"{self.host}"', VcInstallDir=f'"{self.root}"', Rustfmt="outside", Node_Path="outside",
                   Playwright_Browsers_Path="outside", Cargo_Target_x86_64_pc_Windows_msvc_Linker="outside")
        self.bind(env)
        self.assertFalse(set(env).intersection(key.upper() for key in overrides))
        self.assertEqual(env[environment.MSVC_FLAGS], environment.STATIC_CRT)
        self.assertEqual(env[windows_sdk.LINKER], str(self.vc / windows_sdk.BIN / "link.exe"))
        self.assertEqual(env["RUSTFMT"], str(self.selected["rustfmt"]))
        self.assertEqual(env["CLOUD_DRIVE_PLAYWRIGHT"], str(self.paths["playwright"] / "playwright"))
        self.assertEqual(env["NODE_PATH"], str(self.paths["playwright"]))
        self.assertEqual(env["PLAYWRIGHT_BROWSERS_PATH"], str(self.paths["browser"]))
        self.assertNotIn("outside", env.values())

    def test_native_bin_must_not_shadow_an_indirect_rust_tool(self, *_):
        executable(self.vc / windows_sdk.BIN, "clippy-driver")
        with self.assertRaisesRegex(ValueError, "clippy-driver"):
            self.bind({"PATH": str(self.host)})

    def test_cargo_home_plugins_take_precedence_over_path(self, *_):
        for name in ("cargo-fmt", "cargo-clippy"):
            home = repo.WORK / name
            shadow = executable(home / "bin", name)
            env = {"PATH": str(self.host), "CARGO_HOME": str(home)}
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                self.bind(env.copy())
            shadow.unlink()
            self.bind(env)

    def test_doctor_and_preflight_reject_the_same_browser_mismatch(self, *_):
        info = {"browser": {"revision": "1"}}
        versions = {"target": profiles.target(), "browser": {"revision": "2"}}
        with patch.object(profiles, "resolve", return_value=(self.paths, info)), \
                patch.object(environment, "bind_build"), patch.object(repo.reports, "host_info", return_value={}), \
                patch.object(environment, "required_tools", return_value=versions), \
                patch.object(repo, "prepare_runtime", side_effect=AssertionError("late")):
            for action in ("doctor", "test"):
                with self.subTest(action=action), self.assertRaisesRegex(ValueError, "Chromium 修订"):
                    args = repo.parse([action, "--ui"])
                    if action == "doctor":
                        repo.doctor(args)
                    else:
                        environment.preflight(self.root, args, repo.build_environment(), repo.prepare_runtime)

    def test_system_rust_discovery_is_opt_in_and_does_not_leak(self, *_):
        rustup, cargo = self.host / "rustup", self.host / "cargo-home"
        stable = rustup / "toolchains/stable-test/bin"
        stable.mkdir(parents=True)
        inherited = dict.fromkeys(TOOL_DIRS, "stale")
        inherited.update(RUSTUP_HOME=str(rustup), CARGO_HOME=str(cargo), PATH=str(self.host))
        with patch.dict(os.environ, inherited):
            with patch.object(Path, "glob", side_effect=AssertionError("host toolchain scan")):
                env = repo.build_environment()
                self.assertFalse(TOOL_DIRS.keys() & env.keys())
                self.assertEqual(env["PATH"], str(self.host))
                self.bind(env)
                self.assertNotIn(str(stable), env["PATH"])
            env = repo.build_environment()
            environment.bind_build(self.root, env, {})
            self.assertEqual(env["PATH"].split(os.pathsep)[0], str(stable))
            env = repo.build_environment()
            environment.bind_build(self.root, env, {}, toolchain="nightly")
            self.assertEqual(env["PATH"].split(os.pathsep)[0], str(cargo / "bin"))
            self.assertEqual(env["RUSTUP_TOOLCHAIN"], "nightly")
            self.assertTrue(all(os.environ[key] == value for key, value in inherited.items()))

    def test_invalid_native_selection_stops_every_entry_before_cleanup(self, *_):
        repo.DIST.mkdir()
        published = repo.DIST / repo.PROGRAM
        published.write_bytes(b"old")
        lock = self.root / "Cargo.lock"
        lock.write_bytes(b"locked")
        for case, message in (("partial", "msvc"), ("foreign", "平台不匹配"), ("changed", "资源包已变化")):
            parts = {part: {} for part in profiles.available_components()}
            parts["cargo"] = lock_info(lock)
            parts["playwright"] = parts["browser"] = {"revision": "1234"}
            if case == "partial":
                del parts["msvc"]
            meta = {"environment": 1, "target": "foreign" if case == "foreign" else profiles.target(),
                    "components": parts, **lock_info(lock)}
            archive = packages.create(self.root, dict.fromkeys(parts, self.host), meta)
            profiles.activate(self.root, archive.stem)
            if case == "changed":
                with archive.open("ab") as out:
                    out.write(b"changed")
            with patch.object(repo, "docs"), patch.object(repo, "clean", side_effect=AssertionError("cleanup")), \
                    patch.object(environment, "_system_rust", side_effect=AssertionError("fallback")):
                for action in ("doctor", "build", "test", "verify", "cargo"):
                    with self.subTest(case=case, action=action):
                        with self.assertRaisesRegex(ValueError, message):
                            if action == "cargo":
                                repo.development_cargo(["cargo", "build"])
                            else:
                                repo.run_action(repo.parse([action]))
                        self.assertEqual(published.read_bytes(), b"old")
                        self.assertEqual(profiles.active(self.root), archive.stem)

    def test_invalid_active_setting_never_falls_back_silently(self, *_):
        path = self.root / ".local/settings.json"
        path.parent.mkdir()
        for bad in (False, "", "msvc", "off"):
            path.write_text(json.dumps({"active": bad}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "env reset"):
                profiles.read(self.root)
            repo.run_action(repo.parse(["env", "reset"]))
            self.assertEqual(profiles.active(self.root), "system")
