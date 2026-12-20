"""Windows SDK opt-in, offline collection and child-only MSVC selection."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import repo
from tools.repository import bundles, commands, environment, packages, profiles, reports, windows_sdk as sdk


@patch("platform.machine", return_value="AMD64")
@patch("platform.system", return_value="Windows")
class WindowsSdkTests(unittest.TestCase):
    def setUp(self):
        repo.ensure(repo.WORK)
        temp = tempfile.TemporaryDirectory(prefix="微软 SDK ", dir=repo.WORK)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dest = self.root / "windows-sdk"
        self.dest.mkdir()
        self.vc = self.root / "VC/Tools/MSVC/14.52.37025"

    def test_selection_and_old_profiles(self, *_):
        for scope in profiles.SCOPES:
            args = repo.parse(["pack", "export", "plain", "--scope", scope])
            self.assertNotIn("windows-sdk", bundles.select_parts(args)[0])
        with patch("builtins.input", side_effect=["4", "13", "", "1", "sdk", "1", "1", "1"]), \
                redirect_stdout(io.StringIO()) as output:
            args = repo.parse(commands.export_plan(repo.choose))
        self.assertIn("Windows SDK", output.getvalue())
        self.assertNotIn("Apple", output.getvalue())
        self.assertEqual(bundles.select_parts(args)[0], ["windows-sdk"])
        profile = profiles.from_package("a" * 64, profiles.BUILD)
        self.assertEqual(profile["sources"].pop("windows-sdk"), "system")
        self.assertEqual(profile["sources"].pop("msvc"), "system")
        profile.update(name="old")
        path = self.root / ".local/profiles/old.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(profile), encoding="utf-8")
        sources = profiles.read(self.root, "old")["sources"]
        self.assertEqual(sources["windows-sdk"], "system")
        with self.assertRaisesRegex(ValueError, "未启用 windows-sdk"):
            profiles.resolve(self.root, {"windows-sdk": "off"}, ["windows-sdk"])
        for system, arch in (("Linux", "AMD64"), ("Darwin", "arm64"), ("Windows", "ARM64")):
            with patch("platform.system", return_value=system), patch("platform.machine", return_value=arch):
                self.assertNotIn("windows-sdk", profiles.available_components())
                with self.assertRaisesRegex(ValueError, "Windows x64"):
                    profiles.pairs(["windows-sdk=path"])

    def test_no_implicit_download_or_local_kits_fallback(self, *_):
        args = repo.parse(["pack", "export", "sdk", "--components", "windows-sdk", "--offline"])
        args.ask = False
        with patch("tools.repository.collect.urlopen") as download:
            for source in (None, self.root):
                with self.assertRaisesRegex(ValueError, "windows-sdk|nupkg|sdk_license"):
                    bundles.tool(self.root, {}, args, "windows-sdk", self.dest, source)
            download.assert_not_called()

    def test_only_locked_archives_and_license_are_used(self, *_):
        sources = {}
        for name in sdk.SHA256:
            path = self.root / name
            if name.endswith(".rtf"):
                path.write_bytes(b"terms")
            else:
                with zipfile.ZipFile(path, "w") as archive:
                    archive.writestr("other/install.ps1", b"ignored")
                    archive.writestr("c/um/x64/kernel32.Lib" if ".x64." in name else
                                     f"c/Include/{sdk.VERSION}/um/Windows.h", b"kit")
            sources[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        with patch.object(sdk, "SHA256", sources), patch.object(sdk, "check_layout"):
            info = sdk.collect(self.dest, self.root, offline=True)
            self.assertEqual(info["nuget"], sdk.NUGET)
            self.assertTrue((self.dest / f"Lib/{sdk.VERSION}/um/x64/kernel32.Lib").is_file())
            self.assertFalse(any(self.dest.rglob("*.ps1")))
            for name in sources:
                self.assertEqual((self.dest / "offline" / name).read_bytes(), (self.root / name).read_bytes())
            (self.root / next(iter(sources))).write_bytes(b"wrong")
            (self.root / "bad").mkdir()
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                sdk.collect(self.root / "bad", self.root, offline=True)

    def test_binding_replaces_developer_shell_and_target_overrides(self, *_):
        old = self.root / "kits"
        retained = self.root / "kits-other"
        search = os.pathsep.join([f'"{old / "bin"}"', str(retained), "."])
        env = dict(PATH=search, WINDOWSSDKDIR=str(old), VCTOOLSINSTALLDIR=str(self.vc),
                   WINDOWSSDKVERSION="10.0.1.0\\", INCLUDE="outside", LIB="outside", LIBPATH="outside",
                   CL="/Ioutside", LINK="/LIBPATH:outside", CC_X86_64_PC_WINDOWS_MSVC="outside",
                   CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER="outside")
        for base, names in ((self.dest, sdk.SDK_FILES), (self.vc, sdk.VC_FILES)):
            for name in names:
                path = base / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
        sdk.bind(self.dest, env)
        self.assertEqual(env["PATH"].split(os.pathsep), [str(self.vc / sdk.BIN),
                         str(self.dest / "bin" / sdk.VERSION / "x64"), str(retained)])
        self.assertNotIn("outside", env.values())
        for key in ("CC", "CXX", "AR", sdk.LINKER):
            self.assertIn(self.vc, Path(env[key]).parents)
        self.assertEqual(env["VSCMD_ARG_TGT_ARCH"], "x64")
        self.assertEqual(env["WINDOWSSDKDIR"], str(self.dest) + "\\")
        self.assertIn(str(self.dest / "Include" / sdk.VERSION / "ucrt"), env["INCLUDE"])
        self.assertIn(str(self.dest / "Lib" / sdk.VERSION / "um/x64"), env["LIB"])
        host = reports.host_info(self.root, env)
        self.assertEqual(host["sdk"], sdk.VERSION)
        self.assertEqual(host["sdk_nuget"], sdk.NUGET)
        self.assertEqual(host["sdk_source"], "official")
        self.assertEqual(host["msvc"], self.vc.name)
        self.assertNotIn(str(self.root), json.dumps(host))
        (self.dest / "bin" / sdk.VERSION / "x64/rcdll.dll").unlink()
        with self.assertRaisesRegex(ValueError, "rcdll.dll"):
            environment.bind_build(self.root, env, {"windows-sdk": self.dest})

    def test_wrong_target_is_rejected_before_deployment(self, *_):
        with self.assertRaisesRegex(ValueError, "主机目标"):
            environment.check_target({"msvc": self.vc}, {"target": "x86_64-pc-windows-gnu"})
        (self.dest / "file").touch()
        path = packages.create(self.root, {"windows-sdk": self.dest}, {
            "target": "aarch64-pc-windows-msvc", "components": {"windows-sdk": {}}}, "sdk")
        key = packages.import_pack(self.root, path)
        with self.assertRaisesRegex(ValueError, "不兼容"):
            profiles.resolve(self.root, {"windows-sdk": key}, ["windows-sdk"])
        self.assertFalse((self.root / ".work/environments").exists())

    def test_packaged_msvc_and_sdk_do_not_search_host_or_keep_old_paths(self, *_):
        existing = self.root / "System VS"
        env = dict(PATH=os.pathsep.join([str(existing / "VC/bin"), str(self.root / "python")]),
                   VSINSTALLDIR=str(existing), VCTOOLSINSTALLDIR=str(existing / "VC"),
                   WINDOWSSDKDIR="invalid", WINDOWSSDKVERSION="10.0.1.0", VCTOOLSREDISTDIR="old")
        for name in sdk.SDK_FILES:
            f = self.dest / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.touch()
        with patch.object(sdk, "msvc_root", side_effect=AssertionError), \
                patch.object(sdk, "system_sdk", side_effect=AssertionError), \
                patch("tools.repository.windows_msvc.packaged_root", return_value=self.vc), \
                patch.object(sdk, "check") as check:
            environment.bind_build(self.root, env, {"windows-sdk": self.dest, "msvc": self.root})
        check.assert_called_once_with(env)
        self.assertNotIn(str(existing), env["PATH"])
        self.assertNotIn("VSINSTALLDIR", env)
        self.assertNotIn("VCTOOLSREDISTDIR", env)
        self.assertTrue(env[sdk.LINKER].startswith(str(self.vc)))
        self.assertTrue(env["CC"].startswith(str(self.vc)))
        self.assertTrue(env["AR"].startswith(str(self.vc)))
        self.assertEqual(env["VCTOOLSVERSION"], self.vc.name)
        self.assertEqual(env["CLOUD_DRIVE_SDK_VERSION"], sdk.NUGET)

    def test_installed_package_replaces_every_developer_sdk_path(self, *_):
        version = "10.0.26100.0"
        stale = self.root / "other Kits"
        env = dict(PATH=str(stale / "bin"), WindowsSdkDir=str(stale),
                   WindowsSDKVersion=sdk.VERSION, UniversalCRTSdkDir=str(stale), WindowsLibPath=str(stale),
                   CLOUD_DRIVE_SDK_VERSION=sdk.NUGET, CLOUD_DRIVE_SDK_SOURCE="official")
        with patch.object(sdk, "msvc_root", side_effect=AssertionError), \
                patch.object(sdk, "system_sdk", side_effect=AssertionError), \
                patch.object(sdk, "packaged_sdk", return_value=(version, "installed")) as selected, \
                patch("tools.repository.windows_msvc.packaged_root", return_value=self.vc), \
                patch.object(sdk, "check"):
            environment.bind_build(self.root, env, {"windows-sdk": self.dest, "msvc": self.root})
        selected.assert_called_once_with(self.dest)
        self.assertNotIn(str(stale), str(env))
        self.assertNotIn(sdk.VERSION, str(env))
        self.assertNotIn("CLOUD_DRIVE_SDK_VERSION", env)
        for key in ("WINDOWSSDKDIR", "UNIVERSALCRTSDKDIR"):
            self.assertEqual(env[key], str(self.dest) + "\\")
        for key in ("WINDOWSSDKVERSION", "WINDOWSSDKLIBVERSION"):
            self.assertEqual(env[key], version + "\\")
        self.assertEqual(env["UCRTVERSION"], version)
        self.assertEqual(env["WINDOWSSDKVERBINPATH"], str(self.dest / "bin" / version) + "\\")
        self.assertEqual(env["WINDOWSLIBPATH"], env["LIBPATH"].partition(os.pathsep)[2])
        for key in ("INCLUDE", "LIB", "LIBPATH"):
            for path in env[key].split(os.pathsep)[1:]:
                self.assertIn(self.dest, Path(path).parents)
                self.assertIn(version, Path(path).parts)
        for key in ("RC", "MT"):
            self.assertEqual(Path(env[key]), self.dest / "bin" / version / "x64" / (key.lower() + ".exe"))
        host = reports.host_info(self.root, env)
        self.assertEqual(host["sdk"], version)
        self.assertEqual(host["sdk_source"], "installed")
        self.assertNotIn("sdk_nuget", host)

    def test_unbound_system_environment_does_not_inherit_package_identity(self, *_):
        stale = dict(CLOUD_DRIVE_SDK_SOURCE="installed", CLOUD_DRIVE_SDK_BIN=str(self.dest),
                     CLOUD_DRIVE_SDK_VERSION=sdk.NUGET)
        with patch.object(repo, "WORK", self.root), patch.dict(os.environ, stale):
            env = repo.build_environment()
            self.assertFalse(stale.keys() & env.keys())
            host = reports.host_info(self.root, env)
            self.assertNotIn("sdk_source", host)
            self.assertNotIn("sdk_nuget", host)

    def test_msvc_only_selects_complete_system_sdk_without_fabricating_nuget_version(self, *_):
        env = dict(PATH="", WINDOWSSDKDIR=str(self.dest), CLOUD_DRIVE_SDK_VERSION="stale")
        version = "10.0.26100.0"
        for name in sdk.SDK_FILES:
            f = self.dest / name.replace(sdk.VERSION, version)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.touch()
        (self.dest / "Include/10.0.99999.0").mkdir()
        self.assertEqual(sdk.system_sdk(env), (self.dest, version))
        with patch.object(sdk, "msvc_root", side_effect=AssertionError), \
                patch("tools.repository.windows_msvc.packaged_root", return_value=self.vc), \
                patch.object(sdk, "check"):
            environment.bind_build(self.root, env, {"msvc": self.root})
        self.assertNotIn("CLOUD_DRIVE_SDK_VERSION", env)
        self.assertEqual(env["WINDOWSSDKVERSION"], version + "\\")
        self.assertIn(version, env["LIB"])
        self.assertIn(str(self.vc), env["INCLUDE"])
        self.assertIn(version, env["RC"])
        self.assertNotIn("sdk_nuget", reports.host_info(self.root, env))
        self.assertEqual(reports.host_info(self.root, env)["sdk_source"], "system")
        for invalid in ("10.0.99999.0", "../10.0.26100.0"):
            with self.assertRaisesRegex(ValueError, "SDK"):
                sdk.system_sdk(dict(env, WINDOWSSDKVERSION=invalid))

    def test_static_crt_and_linker_are_shared_by_cargo_and_the_rust_probe(self, *_):
        env = {"TMPDIR": str(self.root)}
        environment.bind_build(self.root, env, {})
        self.assertEqual(env[environment.MSVC_FLAGS], "-Ctarget-feature=+crt-static")
        env[sdk.LINKER] = str(self.vc / sdk.BIN / "link.exe")
        with patch.object(environment, "executable", return_value="rustc"), \
                patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run:
            environment.link_probe(self.root, env)
        self.assertIn("linker=" + env[sdk.LINKER], run.call_args.args[0])
        self.assertIn(env[environment.MSVC_FLAGS], run.call_args.args[0])

    def test_incomplete_native_tools_stop_before_clean_even_with_a_system_toolchain(self, *_):
        (self.dest / "empty").touch()
        archive = packages.create(self.root, {"windows-sdk": self.dest, "msvc": self.dest}, {
            "target": profiles.target(), "components": {"windows-sdk": sdk.metadata(), "msvc": {}}}, "broken")
        key = packages.import_pack(self.root, archive)
        old = self.root / "dist" / repo.PROGRAM
        old.parent.mkdir()
        old.write_bytes(b"previous release")
        with patch.object(repo, "ROOT", self.root), patch.object(repo, "WORK", self.root / ".work"), \
                patch.object(repo, "TARGET", self.root / ".work/target"), patch.object(repo, "DIST", old.parent), \
                patch.object(repo, "clean") as clean, patch("subprocess.run") as run:
            for component, message in (("windows-sdk", "windows-sdk.*Windows.h"), ("msvc", "msvc.*工具组版本")):
                args = repo.parse(["env", "save", component, "--set", component + "=" + key, "--use"])
                profiles.run(self.root, args)
                with self.subTest(component=component), self.assertRaisesRegex(ValueError, message):
                    repo.compile_action(repo.parse(["build", "--offline"]))
            clean.assert_not_called()
            run.assert_not_called()
        self.assertEqual(old.read_bytes(), b"previous release")

    def test_same_native_directory_does_not_certify_a_different_servicing_release(self, *_):
        info = dict(sdk.metadata(), nuget="10.0.28000.1")
        with self.assertRaisesRegex(ValueError, "版本"):
            sdk.verify_package(self.dest, info)
        (self.dest / "offline").mkdir()
        (self.dest / "offline/sdk_license.rtf").write_bytes(b"wrong license")
        with patch.object(sdk, "check_layout"), self.assertRaisesRegex(ValueError, "校验失败"):
            sdk.verify_package(self.dest, sdk.metadata())

    def test_windows_lookup_ignores_cwd_and_prefers_the_pinned_executable(self, *_):
        from tools.repository.paths import program_path
        for folder in (self.root, self.dest):
            program = folder / ("rustc.exe" if os.name == "nt" else "rustc")
            program.touch()
            program.chmod(0o755)
        env = {"PATH": os.pathsep.join((".", str(self.dest), str(self.root)))}
        self.assertEqual(Path(program_path(env, "rustc")).parent, self.dest)
