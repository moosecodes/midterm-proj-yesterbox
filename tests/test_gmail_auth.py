"""Offline OAuth regression tests. No external services or actual tokens."""
import ast
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]


def load_function(name, namespace):
    path = ROOT / 'legacy' / 'gmail_auth.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    code = compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), str(path), 'exec')
    env = dict(namespace)
    exec(code, env)
    return env[name]


class AuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.tokens = self.root / 'token.json'
        self.client = self.root / 'credentials.json'
        self.refresh_error = type('RefreshError', (Exception,), {})
        self.saved = []
        self.flow = Mock()
        self.flow.from_client_secrets_file.return_value.run_local_server.return_value = Mock(valid=True)
        self.credentials_factory = Mock()
        self.creds = Mock(valid=True, expired=False, refresh_token='synthetic-refresh')
        self.credentials_factory.from_authorized_user_file.return_value = self.creds

    def auth(self):
        return load_function('authenticate_gmail', {
            'Path': Path, 'DEFAULT_TOKEN_FILE': self.tokens,
            'DEFAULT_CREDENTIALS_FILE': self.client,
            'Credentials': self.credentials_factory,
            'SCOPES': ['fake.readonly', 'fake.compose'],
            'Request': lambda: object(),
            'RefreshError': self.refresh_error,
            'save_token': lambda credentials, path: self.saved.append((credentials, path)),
            'InstalledAppFlow': self.flow,
        })

    def test_valid_token_reused_without_browser_or_save(self):
        self.tokens.write_text('{}')
        self.assertIs(self.auth()(interactive=False), self.creds)
        self.flow.from_client_secrets_file.assert_not_called()
        self.assertFalse(self.saved)

    def test_expired_token_refreshes_and_persists(self):
        self.tokens.write_text('{}')
        self.creds.valid = False
        self.creds.expired = True
        self.creds.refresh.side_effect = lambda request: setattr(self.creds, 'valid', True)
        self.assertIs(self.auth()(interactive=False), self.creds)
        self.creds.refresh.assert_called_once()
        self.assertEqual(self.saved, [(self.creds, self.tokens)])
        self.flow.from_client_secrets_file.assert_not_called()

    def test_revoked_token_fails_closed_when_noninteractive(self):
        self.tokens.write_text('{}')
        self.creds.valid = False
        self.creds.expired = True
        self.creds.refresh.side_effect = self.refresh_error('revoked')
        with self.assertRaisesRegex(RuntimeError, 'Interactive authentication is disabled'):
            self.auth()(interactive=False)
        self.flow.from_client_secrets_file.assert_not_called()
        self.assertFalse(self.saved)

    def test_revoked_token_allows_explicit_reauthorization(self):
        self.tokens.write_text('{}')
        self.creds.valid = False
        self.creds.expired = True
        self.creds.refresh.side_effect = self.refresh_error('revoked')
        result = self.auth()(interactive=True)
        self.assertIs(result, self.flow.from_client_secrets_file.return_value.run_local_server.return_value)
        self.assertEqual(self.saved, [(result, self.tokens)])
        self.flow.from_client_secrets_file.assert_called_once()

    def test_missing_token_noninteractive_never_launches_browser(self):
        with self.assertRaisesRegex(RuntimeError, 'Interactive authentication is disabled'):
            self.auth()(interactive=False)
        self.credentials_factory.from_authorized_user_file.assert_not_called()
        self.flow.from_client_secrets_file.assert_not_called()

    def test_separate_account_paths_dont_share_tokens(self):
        a = self.root / 'alice.json'
        b = self.root / 'bob.json'
        a.write_text('{}')
        b.write_text('{}')
        alice, bob = Mock(valid=True), Mock(valid=True)
        self.credentials_factory.from_authorized_user_file.side_effect = [alice, bob]
        auth = self.auth()
        self.assertIs(auth(token_path=a, interactive=False), alice)
        self.assertIs(auth(token_path=b, interactive=False), bob)
        paths = [call.args[0] for call in self.credentials_factory.from_authorized_user_file.call_args_list]
        self.assertEqual(paths, [str(a), str(b)])

    @unittest.skipUnless(os.name == 'posix', 'POSIX file permissions')
    def test_save_token_uses_owner_only_permissions_and_atomic_replace(self):
        save = load_function('save_token', {
            'Path': Path, 'tempfile': tempfile, 'os': os,
        })
        self.tokens.write_text('older')
        os.chmod(self.tokens, 0o644)
        token = Mock()
        token.to_json.return_value = json.dumps({'token': 'fake', 'refresh_token': 'not-real'})
        save(token, self.tokens)
        self.assertEqual(json.loads(self.tokens.read_text())['token'], 'fake')
        self.assertEqual(self.tokens.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.root.glob('.oauth-*.tmp')), [])

    def test_save_token_cleans_up_if_serialization_fails(self):
        save = load_function('save_token', {'Path': Path, 'tempfile': tempfile, 'os': os})
        token = Mock()
        token.to_json.side_effect = ValueError('synthetic failure')
        with self.assertRaises(ValueError):
            save(token, self.tokens)
        self.assertFalse(self.tokens.exists())
        self.assertEqual(list(self.root.glob('.oauth-*.tmp')), [])

    def test_get_service_passes_explicit_credentials(self):
        credentials, client = object(), object()
        auth = Mock(return_value=credentials)
        create = Mock(return_value=client)
        get = load_function('get_gmail_service', {
            'authenticate_gmail': auth,
            'create_gmail_service': create,
        })
        result = get(token_path=self.tokens, credentials_path=self.client, interactive=False)
        self.assertIs(result, client)
        auth.assert_called_once_with(token_path=self.tokens, credentials_path=self.client, interactive=False)
        create.assert_called_once_with(credentials)


if __name__ == '__main__':
    unittest.main()
