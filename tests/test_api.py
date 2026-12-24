"""Offline FastAPI contract tests: never touch live Gmail or OpenAI."""
import os
import unittest
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient
from api.main import app, gmail_client


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.env = patch.dict(os.environ, {
            "YESTERBOX_API_KEY": "test-local-key",
            "YESTERBOX_MULTIUSER": "0",
        })
        self.env.start()

    def tearDown(self):
        app.dependency_overrides.clear()
        self.env.stop()

    def test_health(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_inbox_requires_key(self):
        self.assertEqual(self.client.get("/api/v1/inbox").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/inbox", headers={"x-api-key": "wrong"}).status_code, 401)

    def test_inbox_fails_closed_without_configuration(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.client.get("/api/v1/inbox", headers={"x-api-key": "test-local-key"}).status_code, 503)

    def test_inbox_uses_injected_service_and_excludes_body(self):
        service = object()
        app.dependency_overrides[gmail_client] = lambda: service
        df = pd.DataFrame([{
            "email_id": "msg-1", "date_received": "11/01/2026",
            "sender": "Sender <sender@example.org>", "subject": "Hello",
            "body": "PRIVATE BODY", "gmail_thread_id": "thread-1",
        }]).set_index("email_id")
        with patch("api.main.inbox_listing", return_value=(df, None, 1)) as fetch, patch(
            "legacy.gmail_auth.get_gmail_profile", return_value={"emailAddress": "owner@example.org"}
        ):
            response = self.client.get("/api/v1/inbox", headers={"x-api-key": "test-local-key"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)
        self.assertNotIn("PRIVATE BODY", response.text)
        fetch.assert_called_once_with(service, None)

    def test_inbox_failure_hides_upstream_details(self):
        app.dependency_overrides[gmail_client] = lambda: object()
        with patch("legacy.gmail_auth.get_gmail_profile", side_effect=Exception("SECRET TOKEN")):
            response = self.client.get("/api/v1/inbox", headers={"x-api-key": "test-local-key"})
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("SECRET TOKEN", response.text)


if __name__ == "__main__":
    unittest.main()
