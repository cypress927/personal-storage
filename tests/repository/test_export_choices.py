"""Component selection, acquisition and network policy have independent controls."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import repo
from tools.repository import bundles, collect, commands, packages, profiles, windows_sdk


class ExportChoiceTests(unittest.TestCase):
    def setUp(self):
        repo.ensure(repo.WORK)

    def args(self, *argv):
        return repo.parse(["pack", "export", "test", *argv])

    def test_exclude_does_not_materialize_or_import_hidden_extras(self):
        parts, _ = bundles.select_parts(self.args("--scope", "ui", "--exclude", "rust,browser"))
        self.assertEqual(parts, ["cargo", "v8", "node", "playwright"])
        for flags in (("--exclude", "rust", "--input", "rust=folder"),
                      ("--exclude", "rust,v8,cargo"), ("--exclude", "typo"),
                      ("--components", "clip", "--input", "rust=folder"),
                      ("--components", "cargo", "--rust-source", "installed")):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                bundles.select_parts(self.args(*flags))

    def test_menu_edits_preset_and_explains_final_selection(self):
        with patch("builtins.input", side_effect=["1", "1 3", "", "1", "tiny", "1", "1", "1"]), \
                redirect_stdout(io.StringIO()) as output:
            argv = commands.export_plan(repo.choose)
        self.assertEqual(bundles.select_parts(repo.parse(argv))[0], ["cargo"])
        self.assertIn("最终导出", output.getvalue())

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_msvc_source_options_only_apply_to_selected_and_compatible_inputs(self, *_):
        for flags in (("--components", "rust", "--msvc-source", "installed"),
                      ("--components", "windows-sdk", "--reuse-msvc", "12345678"),
                      ("--components", "msvc", "--reuse-msvc", "12345678", "--input", "msvc=folder")):
            with self.subTest(flags=flags), self.assertRaisesRegex(ValueError, "msvc"):
                bundles.select_parts(self.args(*flags))

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_sdk_menu_matches_explicit_sources_and_cancellation(self, *_):
        for option, origin, prompt in (("2", "installed", ["D:/Kits 10", "10.0.26100.0"]),
                                        ("3", "official", ["D:/NuGet"])):
            choices = ["4", "13", "", option, *prompt, "sdk", "1"]
            choices += ["1"] if origin == "installed" else ["1", "1"]
            with patch("builtins.input", side_effect=choices), redirect_stdout(io.StringIO()) as output:
                args = repo.parse(commands.export_plan(repo.choose))
            self.assertEqual(args.sdk_source, origin)
            self.assertIn("--sdk-source " + origin, output.getvalue())
            self.assertEqual(args.input, ["windows-sdk=" + prompt[0]])
            self.assertEqual(args.sdk_version, prompt[1] if option == "2" else None)
            self.assertEqual(args.name, "sdk")
            self.assertTrue(args.offline)
            self.assertIn("最终导出", output.getvalue())
            self.assertEqual(bundles.select_parts(args)[0], ["windows-sdk"])
        with patch("builtins.input", side_effect=["4", "13", "", "0"]), redirect_stdout(io.StringIO()):
            self.assertEqual(commands.export_plan(repo.choose), [])

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_installed_sdk_menu_composes_with_msvc_and_keeps_final_confirmation(self, *_):
        choices = ["4", "13 14", "", "2", "", "", "1", "native", "2"]
        for confirm in ("0", "1"):
            with patch("builtins.input", side_effect=[*choices, "2", confirm]), \
                    patch.object(windows_sdk, "check_installed") as preview, redirect_stdout(io.StringIO()) as output:
                argv = commands.export_plan(repo.choose)
            preview.assert_called_once_with(None, None, None, show_files=True)
            self.assertIn("完整", output.getvalue())
            self.assertNotIn("缺少可下载", output.getvalue())
            if confirm == "0":
                self.assertEqual(argv, [])
                continue
            args = repo.parse(argv)
            self.assertEqual(bundles.select_parts(args), (["windows-sdk", "msvc"], {}))
            self.assertEqual(args.sdk_source, "installed")
            self.assertTrue(args.with_source and args.offline)
            self.assertEqual(args.name, "native")

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_nameless_installed_preview_is_read_only_and_only_for_the_sdk(self, *_):
        command = ["pack", "export", "--components", "windows-sdk", "--sdk-source", "installed"]
        with patch.object(windows_sdk, "check_installed") as check, \
                patch.object(windows_sdk, "collect", side_effect=AssertionError("collect")), \
                patch.object(packages, "create", side_effect=AssertionError("archive")), \
                redirect_stdout(io.StringIO()) as output:
            bundles.export(repo.ROOT, {}, repo.parse([*command, "--sdk-list"]), None)
        check.assert_called_once_with(None, None, {}, show_files=True)
        self.assertIn("不生成 ZIP", output.getvalue())
        for flags in (["--with-source"], ["--components", "windows-sdk,msvc"]):
            with self.assertRaisesRegex(ValueError, "文件名"):
                bundles.select_parts(repo.parse([*command, *flags]))

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_sdk_source_does_not_override_selection_or_network(self, *_):
        for flags in (("--components", "rust", "--sdk-source", "official"),
                      ("--components", "windows-sdk", "--sdk-version", "10.0.26100.0"),
                      ("--components", "windows-sdk", "--sdk-source", "installed", "--sdk-list"),
                      ("--components", "windows-sdk", "--sdk-source", "installed", "--sdk-version", "../bin")):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                bundles.select_parts(self.args(*flags))
        args = self.args("--scope", "ui", "--include", "windows-sdk", "--sdk-source", "installed", "--online")
        with tempfile.TemporaryDirectory(dir=repo.WORK) as temp, \
                patch.object(collect, "urlopen", side_effect=AssertionError("network")), \
                patch.object(profiles, "resolve", side_effect=AssertionError("other components")), \
                patch.object(windows_sdk, "collect", side_effect=collect.MissingResource("缺少文件")) as gather, \
                redirect_stdout(io.StringIO()):
            root = Path(temp)
            (root / ".work/tmp").mkdir(parents=True)
            (root / "Cargo.lock").write_bytes(b"lock")
            with self.assertRaisesRegex(collect.MissingResource, "缺少文件"):
                bundles.export(root, {}, args, None)
            gather.assert_called_once()
            self.assertFalse(list((root / ".work/tmp").iterdir()))
            self.assertFalse((root / "resources/exports").exists())

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_installed_sdk_export_is_independent_of_active_profile_and_reusable(self, *_):
        with tempfile.TemporaryDirectory(dir=repo.WORK) as temp, redirect_stdout(io.StringIO()), \
                patch.object(collect, "urlopen", side_effect=AssertionError("network")), \
                patch.object(windows_sdk, "msvc_root", side_effect=AssertionError("host MSVC")), \
                patch.object(windows_sdk, "_kits_root", side_effect=AssertionError("host Kits")):
            root = Path(temp)
            (root / ".work/tmp").mkdir(parents=True)
            (root / "Cargo.lock").write_bytes(b"lock")
            kits = root / "本机 Kits"
            version = "10.0.26100.0"
            for relative in (*windows_sdk._sdk_files(version), f"Licenses/{version}/sdk_license.rtf",
                             f"Licenses/{version}/sdk_third_party_notices.rtf"):
                path = kits / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0\x64\x86")

            def export(name, *flags):
                args = repo.parse(["pack", "export", name, "--components", "windows-sdk", *flags])
                bundles.export(root, {}, args, None)
                key = packages.import_pack(root, root / f"resources/exports/{name}.zip")
                return key, packages.inspect_pack(root, key, verify=True)

            profiles.run(root, repo.parse(["env", "save", "closed", "--set", "windows-sdk=off", "--use"]))
            flags = ("--sdk-source", "installed", "--sdk-version", version, "--input", f"windows-sdk={kits}")
            key, original = export("local", *flags, "--online")
            self.assertEqual(profiles.active(root), "closed")
            self.assertEqual(original["components"]["windows-sdk"]["source"], "installed")
            self.assertEqual(original["evidence"]["sources"], {"windows-sdk": "explicit"})
            profiles.run(root, repo.parse(["env", "save", "portable", "--package", key, "--use"]))
            (kits / f"bin/{version}/x64/rc.exe").unlink()
            with self.assertRaisesRegex(ValueError, "rc.exe"):
                export("broken", *flags, "--online")
            self.assertFalse((root / "resources/exports/broken.zip").exists())
            _, reused = export("reuse", "--sdk-source", "current", "--offline")
            self.assertEqual(reused["components"], original["components"])
            self.assertEqual(reused["evidence"]["sources"], {"windows-sdk": key})
            self.assertFalse(reused["evidence"]["package_tested"])

    @patch("platform.system", return_value="Darwin")
    def test_apple_materials_require_explicit_selection(self, _):
        for scope in ("build", "ui", "full"):
            parts, _ = bundles.select_parts(self.args("--scope", scope))
            self.assertFalse(set(parts) & set(profiles.APPLE))
        flags = ["--include", "clt,macos-sdk", "--exclude", "clt"]
        self.assertEqual(bundles.select_parts(self.args(*flags))[0], [*profiles.BUILD, "macos-sdk"])
        extra = self.args("--scope", "ui", "--include", "clt", "--include", "macos-sdk")
        self.assertEqual(bundles.select_parts(extra)[0], [*profiles.SCOPES["ui"], *profiles.APPLE])
        with self.assertRaisesRegex(ValueError, "--components"):
            bundles.select_parts(self.args("--components", "rust", "--include", "clt"))
        with patch("builtins.input", side_effect=["4", "13 14", "", "1", "native", "1", "1", "1"]), \
                redirect_stdout(io.StringIO()) as output:
            argv = commands.export_plan(repo.choose)
        self.assertEqual(bundles.select_parts(repo.parse(argv))[0], ["clt", "macos-sdk"])
        self.assertIn("macOS SDK", output.getvalue())

    @patch("platform.system", return_value="Linux")
    def test_non_apple_menu_and_cli_do_not_offer_apple_binaries(self, _):
        with patch("builtins.input", side_effect=["1", "0"]), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(commands.export_plan(repo.choose), [])
        self.assertNotIn("macos-sdk", output.getvalue())
        with self.assertRaisesRegex(ValueError, "macOS"):
            bundles.select_parts(self.args("--components", "clt"))

    def test_installed_rust_never_implicitly_downloads_even_if_network_permitted(self):
        with tempfile.TemporaryDirectory(dir=repo.WORK) as temp:
            args = self.args("--components", "rust")
            args.offline, args.ask = False, False
            with patch.object(collect, "collect", side_effect=collect.MissingResource("missing")) as capture:
                with self.assertRaises(collect.MissingResource):
                    bundles.tool(repo.ROOT, {}, args, "rust", Path(temp), None)
                capture.assert_called_once()
                self.assertTrue(capture.call_args.args[5])

    def test_official_download_obeys_offline(self):
        args = self.args("--components", "rust", "--rust-source", "official", "--offline")
        with patch.object(collect, "collect") as capture:
            args.ask = False
            with self.assertRaisesRegex(ValueError, "离线"):
                bundles.tool(repo.ROOT, {}, args, "rust", repo.WORK, None)
            capture.assert_not_called()

    def test_export_with_official_request_is_distinct_from_default(self):
        args = self.args("--components", "rust", "--rust-source", "official")
        args.offline = False
        with patch.object(collect, "collect") as capture:
            bundles.tool(repo.ROOT, {}, args, "rust", repo.WORK, None)
            self.assertFalse(capture.call_args.args[5])
