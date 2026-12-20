"""Component inclusion and Rust acquisition have independent controls."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import repo
from tools.repository import bundles, collect, commands, profiles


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
    def test_sdk_menu_matches_explicit_sources_and_cancellation(self, *_):
        for option, origin, prompt in (("2", "installed", ["D:/Kits 10", "10.0.26100.0"]),
                                        ("3", "official", ["D:/NuGet"])):
            choices = ["4", "13", "", option, *prompt]
            if origin == "official":
                choices += ["sdk", "1", "1", "1"]
            with patch("builtins.input", side_effect=choices), redirect_stdout(io.StringIO()) as output:
                args = repo.parse(commands.export_plan(repo.choose))
            self.assertEqual(args.sdk_source, origin)
            self.assertIn("--sdk-source " + origin, output.getvalue())
            self.assertEqual(args.input, ["windows-sdk=" + prompt[0]])
            self.assertEqual(args.sdk_version, prompt[1] if option == "2" else None)
            self.assertEqual(args.name, None if origin == "installed" else "sdk")
            self.assertEqual(bundles.select_parts(args)[0], ["windows-sdk"])
        with patch("builtins.input", side_effect=["4", "13", "", "0"]), redirect_stdout(io.StringIO()):
            self.assertEqual(commands.export_plan(repo.choose), [])

    @patch("platform.machine", return_value="AMD64")
    @patch("platform.system", return_value="Windows")
    def test_sdk_source_does_not_override_selection_or_network(self, *_):
        for flags in (("--components", "rust", "--sdk-source", "official"),
                      ("--components", "windows-sdk", "--sdk-version", "10.0.26100.0"),
                      ("--components", "windows-sdk", "--sdk-source", "installed", "--sdk-version", "../bin")):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                bundles.select_parts(self.args(*flags))
        args = self.args("--scope", "ui", "--include", "windows-sdk", "--sdk-source", "installed", "--online")
        with patch.object(collect, "urlopen", side_effect=AssertionError("network")), \
                patch.object(profiles, "resolve", side_effect=AssertionError("other components")), \
                patch("tools.repository.windows_sdk.check_installed", side_effect=ValueError("许可范围"), create=True), \
                self.assertRaisesRegex(ValueError, "许可范围"), redirect_stdout(io.StringIO()):
            bundles.export(repo.ROOT, {}, args, None)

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
