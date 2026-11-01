"""Offline tests for explicit OAuth and Gmail dependency injection."""
import ast
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]


def function_from(filename, name, namespace):
    path = ROOT / filename
    tree = ast.parse(path.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    env = dict(namespace)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), str(path), "exec"), env)
    return env[name]


class AuthInjectionTests(unittest.TestCase):
    def test_auth_module_has_no_import_time_network_calls(self):
        tree = ast.parse((ROOT / "gmail_auth.py").read_text())
        self.assertFalse(any(isinstance(n, ast.Assign) and any(isinstance(x, ast.Name) and x.id == "service" for x in n.targets) for n in tree.body))
        self.assertFalse(any(isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) for n in tree.body))

    def test_noninteractive_missing_token_fails_closed(self):
        class FakeCredentials:
            @staticmethod
            def from_authorized_user_file(*args):
                raise AssertionError("No token file should be read")
        with tempfile.TemporaryDirectory() as temp:
            f = function_from("gmail_auth.py", "authenticate_gmail", {
                "Path": Path, "DEFAULT_TOKEN_FILE": Path(temp) / "token.json",
                "DEFAULT_CREDENTIALS_FILE": Path(temp) / "client.json",
                "Credentials": FakeCredentials, "SCOPES": ["test"]
            })
            with self.assertRaisesRegex(RuntimeError, "Interactive authentication is disabled"):
                f(interactive=False)

    def test_explicit_service_is_not_replaced(self):
        supplied = Mock()
        expected = Mock()
        supplied.users.return_value.messages.return_value.list.return_value.execute.return_value = {"messages": []}
        func = function_from("gmail_fetch.py", "fetch_emails", {
            "get_gmail_service": lambda: self.fail("default service must not be loaded"),
            "get_date_bounds": lambda: (Mock(timestamp=lambda: 1), Mock(timestamp=lambda: 2)),
            "pd": __import__("pandas"),
        })
        result = func(gmail_service=supplied)
        supplied.users.return_value.messages.return_value.list.assert_called_once()
        self.assertTrue(result.empty)

    def test_all_remaining_workflows_can_accept_service(self):
        for file in ("yesterbox_batch_review.py", "yesterbox_batch_preview.py", "yesterbox_deadline_report.py", "yesterbox_final_report.py"):
            with self.subTest(file=file):
                tree = ast.parse((ROOT / file).read_text())
                main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
                self.assertIn("gmail_service", [arg.arg for arg in main.args.args])
                self.assertNotIn("from gmail_auth import service", (ROOT / file).read_text())


if __name__ == "__main__":
    unittest.main()
