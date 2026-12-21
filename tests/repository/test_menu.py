"""Exercise the terminal prompts without running a build, download or cleanup."""
from contextlib import redirect_stdout
import io
import os
import unittest
from unittest.mock import Mock, call, patch

from tools.repository import menu


class MenuTests(unittest.TestCase):
    def session(self, lines, *results, tty=False, term="xterm"):
        source = io.StringIO(lines)
        output = io.StringIO()
        source.isatty = output.isatty = lambda: tty
        execute = Mock(side_effect=results or None, return_value=0)
        with patch("sys.stdin", source), redirect_stdout(output), \
                patch.dict(os.environ, TERM=term):
            self.assertEqual(menu.run(execute, "cloud-drive.exe"), 0)
        return execute.call_args_list, output.getvalue()

    def test_build_reuses_command_and_redraws_only_after_acknowledgement(self):
        calls, log = self.session("1\n\n0\n", tty=True)
        self.assertEqual(calls, [call(["build"])])
        self.assertIn("dist/cloud-drive.exe", log)
        self.assertIn("完成", log.partition("\x1b[2J")[0])
        self.assertEqual(log.count("\x1b[2J"), 1)
        self.assertNotIn("\x1b", self.session("1\n\n0\n")[1])
        self.assertNotIn("\x1b", self.session("1\n\n0\n", tty=True, term="dumb")[1])

    def test_clean_requires_confirmation_for_either_scope(self):
        for choice, args in (("1", ["clean"]), ("2", ["clean", "--all"])):
            with self.subTest(choice=choice):
                start = "2\n" + choice + "\n"
                for answer in ("", "\n", "0\n", "no\n", "1\n"):
                    self.assertEqual(self.session(start + answer)[0], [])
                calls, log = self.session(start + "Y\n")
                self.assertEqual(calls, [call(args)])
                self.assertIn("data/", log)
                self.assertIn("dist/models/", log)
                self.assertIn("保留", log)

    def test_models_and_modules_use_the_cli_catalogues_and_comma_selection(self):
        for start, listing, action, selection in (
            ("3\n", ["models", "list"], ["models", "pull"], "faces,clip"),
            ("3\n", ["models", "list"], ["models", "pull"], "all"),
            ("4\n5\n", ["test", "--list"], ["test", "--only"], "files,trash"),
        ):
            with self.subTest(selection=selection):
                self.assertEqual(self.session(start + selection + "\n")[0],
                                 [call(listing), call([*action, selection])])
                for cancel in ("", "\n", "0\n", "--help\n", "\x1b[0m\n"):
                    self.assertEqual(self.session(start + cancel)[0], [call(listing)])
                self.assertEqual(self.session(start + selection + "\n", 1)[0], [call(listing)])

    def test_test_presets_have_no_unrelated_steps(self):
        for number, flag in ((1, "--core"), (2, "--models"), (3, "--all"), (4, "--full"), (6, "--failed")):
            self.assertEqual(self.session(f"4\n{number}\n")[0], [call(["test", flag])])

    def test_failure_never_exits_the_menu_or_retries_without_input(self):
        for failure in (2, OSError("busy"), ValueError("invalid"), SystemExit(2), KeyboardInterrupt()):
            with self.subTest(failure=failure):
                calls, log = self.session("1\nr\n0\n", failure, 0)
                self.assertEqual(calls, [call(["build"])] * 2)
                self.assertIn("重试", log)
                self.assertIn("完成", log)
                self.assertEqual(self.session("1\n", failure)[0], [call(["build"])])

    def test_invalid_menu_input_and_eof_never_select_an_action(self):
        for lines in ("", "\n", "9\n0\n", "2\n0\n", "4\n\n", "clean --all\n"):
            self.assertEqual(self.session(lines)[0], [])
