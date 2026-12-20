"""Opt-in Windows toolset selection, independent of the SDK and the host."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import repo
from tools.repository import bundles, collect, commands, environment, packages, profiles, windows_msvc


@patch("platform.machine", return_value="AMD64")
@patch("platform.system", return_value="Windows")
class MsvcProfileTests(unittest.TestCase):
    def setUp(self):
        repo.ensure(repo.WORK)
        temp = tempfile.TemporaryDirectory(dir=repo.WORK, prefix="工具 组 ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "Cargo.lock").write_bytes(b"locked")
        self.base = self.root / "tools"
        self.version = Path("VC/Tools/MSVC/14.52.37025")
        self.source = self.base / self.version
        self.source.mkdir(parents=True)

    def test_menu_matches_explicit_input_and_never_changes_presets(self, *_):
        for scope in profiles.SCOPES:
            args = repo.parse(["pack", "export", "default", "--scope", scope])
            self.assertNotIn("msvc", bundles.select_parts(args)[0])
        choices = ["4", "14", "", "2", str(self.source), "tools", "1", "1"]
        with patch("builtins.input", side_effect=choices), redirect_stdout(io.StringIO()) as output:
            args = repo.parse(commands.export_plan(repo.choose))
        self.assertIn("Visual Studio 许可", output.getvalue())
        self.assertRegex(output.getvalue(), r"14 \[ +\] msvc")
        self.assertEqual(bundles.select_parts(args), (["msvc"], {"msvc": self.source}))
        self.assertTrue(args.offline)
        for system, arch in (("Windows", "ARM64"), ("Darwin", "arm64"), ("Linux", "x86_64")):
            with patch("platform.system", return_value=system), patch("platform.machine", return_value=arch):
                self.assertNotIn("msvc", profiles.available_components())
                with self.assertRaisesRegex(ValueError, "Windows x64"):
                    bundles.select_parts(args)
                with self.assertRaisesRegex(ValueError, "Windows x64"):
                    profiles.pairs(["msvc=system"])

    def test_missing_msvc_cannot_trigger_network_or_retry_another_source(self, *_):
        args = repo.parse(["pack", "export", "tools", "--components", "msvc", "--online"])
        dest = self.root / "empty"
        dest.mkdir()
        env = {}
        for source in (self.source, None):
            with patch.object(windows_msvc, "collect", side_effect=collect.MissingResource("missing")) as extract, \
                    patch.object(environment, "permission", side_effect=AssertionError("network")), \
                    self.assertRaises(collect.MissingResource):
                bundles.tool(self.root, env, args, "msvc", dest, source)
            extract.assert_called_once_with(dest, source, env)

    def test_sdk_only_profile_keeps_its_choice_and_uses_host_msvc(self, *_):
        sdk = "a" * 64
        profile = dict(profiles.from_package(sdk, ("windows-sdk",)), name="old")
        del profile["sources"]["msvc"]
        path = self.root / ".local/profiles/old.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(profile), encoding="utf-8")
        sources = profiles.read(self.root, "old")["sources"]
        self.assertEqual(sources["windows-sdk"], sdk)
        self.assertEqual(sources["msvc"], "system")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), profile)
        with patch("builtins.input", side_effect=["4", "1", "16", "2", "1", "2"]), \
                redirect_stdout(io.StringIO()) as output:
            profiles.run(self.root, repo.parse(commands.profile_plan(self.root, repo.choose)))
        self.assertIn("16. msvc · system", output.getvalue())
        edited = profiles.read(self.root, "old")["sources"]
        self.assertEqual(edited["windows-sdk"], sdk)
        self.assertEqual(edited["msvc"], "off")
        with self.assertRaisesRegex(ValueError, "未启用 msvc"):
            profiles.resolve(self.root, edited, ["msvc"])
        del sources["windows-sdk"]
        path.write_text(json.dumps(dict(profile, sources=sources)), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "格式异常"):
            profiles.read(self.root, "old")

    def test_import_and_repack_use_the_verified_component_without_host_tools(self, *_):
        (self.source / windows_msvc.BIN).mkdir(parents=True)
        (self.source / windows_msvc.BIN / "cl.exe").write_bytes(b"synthetic")
        (self.base / "MSVC.txt").write_bytes(b"keep")
        detail = {"version": self.source.name}
        meta = {"target": profiles.target(), "components": {"msvc": detail}}
        archive = packages.create(self.root, {"msvc": self.base}, meta, "tools")
        with redirect_stdout(io.StringIO()) as output:
            bundles.run(self.root, {}, repo.parse(["pack", "import", str(archive)]), None)
        key, = packages.list_packs(self.root)
        self.assertIn("--set msvc=" + key[:12], output.getvalue())
        profiles.run(self.root, repo.parse(["env", "save", "mix", "--set", "msvc=" + key, "--use"]))
        sources = profiles.read(self.root)["sources"]
        self.assertEqual(sources["windows-sdk"], "system")
        args = repo.parse(["pack", "export", "again", "--components", "msvc", "--offline"])
        deployed = packages.deployment(self.root, key) / "msvc"
        with patch.object(windows_msvc, "verify_package", return_value=deployed / self.version) as check, \
                patch.object(windows_msvc, "collect", side_effect=AssertionError("unexpected host fallback")):
            bundles.export(self.root, {}, args, None)
            check.assert_called_once_with(deployed, detail)
            check.side_effect = ValueError("损坏")
            with self.assertRaisesRegex(ValueError, "msvc.*损坏"):
                profiles.resolve(self.root, sources, profiles.WINDOWS)
        repacked = packages.import_pack(self.root, self.root / "resources/exports/again.zip")
        copy = packages.deploy(self.root, repacked, "msvc")
        self.assertEqual((copy / "MSVC.txt").read_bytes(), b"keep")
        self.assertEqual((copy / self.version / windows_msvc.BIN / "cl.exe").read_bytes(), b"synthetic")
