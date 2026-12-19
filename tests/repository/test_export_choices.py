"""Component inclusion and Rust acquisition have independent controls."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import repo
from tools.repository import bundles, collect, commands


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
