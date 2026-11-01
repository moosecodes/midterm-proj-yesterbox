"""Credential storage tests: no Gmail network access or real tokens required."""
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet
from api import account_store as store


class AccountStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db_path = Path(self.directory.name) / 'accounts.sqlite3'
        self.key = Fernet.generate_key().decode('ascii')
        self.env = patch.dict(os.environ, {
            'YESTERBOX_ACCOUNTS_DB': str(self.db_path),
            'YESTERBOX_TOKEN_ENCRYPTION_KEY': self.key,
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.directory.cleanup()

    def test_user_identity_reuses_verified_subject(self):
        self.assertEqual(store.get_or_create_user('google-sub-A'),
                         store.get_or_create_user('google-sub-A'))
        self.assertNotEqual(store.get_or_create_user('google-sub-A'),
                            store.get_or_create_user('google-sub-B'))

    def test_credentials_encrypted_at_rest(self):
        user = store.get_or_create_user('sub-A')
        token = '{"refresh_token":"test-synthetic-secret"}'
        store.store_credentials(user, token)
        self.assertEqual(store.load_credentials(user), token)
        with sqlite3.connect(self.db_path) as con:
            payload = con.execute('SELECT encrypted_json FROM google_credentials').fetchone()[0]
        self.assertNotIn(b'test-synthetic-secret', payload)

    def test_users_have_isolated_credentials(self):
        alice = store.get_or_create_user('alice')
        bob = store.get_or_create_user('bob')
        store.store_credentials(alice, '{"account":"alice"}')
        store.store_credentials(bob, '{"account":"bob"}')
        self.assertEqual(store.load_credentials(alice), '{"account":"alice"}')
        self.assertEqual(store.load_credentials(bob), '{"account":"bob"}')
        store.disconnect_google(alice)
        self.assertIsNone(store.load_credentials(alice))
        self.assertIsNotNone(store.load_credentials(bob))

    def test_missing_key_fails_closed(self):
        user = store.get_or_create_user('sub-A')
        with patch.dict(os.environ, {'YESTERBOX_TOKEN_ENCRYPTION_KEY': ''}):
            with self.assertRaises(store.CredentialStoreError):
                store.store_credentials(user, '{"token":"x"}')
            with self.assertRaises(store.CredentialStoreError):
                store.load_credentials(user)

    def test_wrong_key_does_not_decrypt(self):
        user = store.get_or_create_user('sub-A')
        store.store_credentials(user, '{"token":"test"}')
        with patch.dict(os.environ, {'YESTERBOX_TOKEN_ENCRYPTION_KEY': Fernet.generate_key().decode()}):
            with self.assertRaises(store.CredentialStoreError):
                store.load_credentials(user)

    def test_unknown_account_cannot_store_credentials(self):
        with self.assertRaises(store.CredentialStoreError):
            store.store_credentials('not-a-user', '{"token":"test"}')


if __name__ == '__main__':
    unittest.main()
