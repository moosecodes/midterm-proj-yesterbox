"""Offline tests for the Yesterbox mode menu and report dispatch.

No Gmail/OpenAI modules are imported: the launcher uses lazy imports.
"""

import importlib.util
import io
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("yesterbox_test_launcher", ROOT / "yesterbox.py")
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class LauncherReportingTests(unittest.TestCase):
    def test_all_modes_registered(self):
        self.assertEqual(set(launcher.WORKFLOWS), {
            "single", "batch", "preview", "executive", "deadline", "final"
        })

    def test_menu_can_select_every_new_report(self):
        for option, expected in (("4", "executive"), ("5", "deadline"), ("6", "final")):
            with self.subTest(option=option), patch("builtins.input", return_value=option):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(launcher.select_workflow(), expected)

    def test_old_menu_numbers_unchanged(self):
        for option, expected in (("1", "single"), ("2", "batch"), ("3", "preview")):
            with self.subTest(option=option), patch("builtins.input", return_value=option):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(launcher.select_workflow(), expected)

    def test_executive_and_final_get_clean_argv(self):
        for mode in ("executive", "final"):
            mock_main = Mock()
            with self.subTest(mode=mode), patch.object(
                launcher.importlib, "import_module",
                return_value=SimpleNamespace(main=mock_main),
            ) as imported:
                with redirect_stdout(io.StringIO()):
                    self.assertTrue(launcher.run_workflow(mode))
                imported.assert_called_once_with(launcher.WORKFLOWS[mode][1])
                mock_main.assert_called_once_with([])

    def test_deadline_and_existing_modes_keep_no_arg_main(self):
        for mode in ("single", "batch", "preview", "deadline"):
            mock_main = Mock()
            with self.subTest(mode=mode), patch.object(
                launcher.importlib, "import_module",
                return_value=SimpleNamespace(main=mock_main),
            ):
                with redirect_stdout(io.StringIO()):
                    self.assertTrue(launcher.run_workflow(mode))
                mock_main.assert_called_once_with()

    def test_mode_flag_skips_prompt(self):
        mock_main = Mock()
        with patch.object(launcher, "select_workflow") as chooser, patch.object(
            launcher.importlib, "import_module",
            return_value=SimpleNamespace(main=mock_main),
        ):
            with redirect_stdout(io.StringIO()):
                launcher.main(["--mode", "final"])
        chooser.assert_not_called()
        mock_main.assert_called_once_with([])

    def test_missing_workflow_has_clear_message(self):
        error = ModuleNotFoundError("missing")
        error.name = "yesterbox_deadline_report"
        with patch.object(launcher.importlib, "import_module", side_effect=error):
            output = io.StringIO()
            with redirect_stdout(output):
                result = launcher.run_workflow("deadline")
        self.assertFalse(result)
        self.assertIn("Missing workflow file: yesterbox_deadline_report.py", output.getvalue())

    def test_missing_dependency_is_not_misdiagnosed(self):
        error = ModuleNotFoundError("missing")
        error.name = "some_library"
        with patch.object(launcher.importlib, "import_module", side_effect=error):
            with redirect_stdout(io.StringIO()):
                with self.assertRaises(ModuleNotFoundError):
                    launcher.run_workflow("deadline")


if __name__ == "__main__":
    unittest.main()
