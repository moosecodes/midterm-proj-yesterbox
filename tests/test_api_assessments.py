"""Contract tests for read-only AI inbox assessments. No real API calls."""
import os
import unittest
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient

from api.main import app, gmail_client


class AssessmentApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.env = patch.dict(os.environ, {
            "YESTERBOX_API_KEY": "local-test-key",
            "YESTERBOX_MULTIUSER": "0",
        })
        self.env.start()
        app.dependency_overrides[gmail_client] = lambda: object()
        self.df = pd.DataFrame([{
            "email_id": "msg-1", "body": "PRIVATE MESSAGE",
            "sender": "Alice", "subject": "Private Subject",
        }]).set_index("email_id")
        self.headers = {"X-API-Key": "local-test-key"}

    def tearDown(self):
        app.dependency_overrides.clear()
        self.env.stop()

    def test_authentication_required(self):
        self.assertEqual(self.client.get("/api/v1/inbox/assessments").status_code, 401)

    def test_success_excludes_email_body(self):
        assessment = {
            "category": "Routine Updates & Check-ins", "priority": "low",
            "needs_reply": False, "summary": "General update",
            "recommended_action": "No action required", "deadline": None,
        }
        with patch("api.main.assessment_reader", return_value=("owner@example.org", self.df, {"msg-1": assessment})), patch(
            "email_assessment.validate_assessment", return_value=assessment
        ):
            response = self.client.get("/api/v1/inbox/assessments", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["assessed"], 1)
        self.assertNotIn("PRIVATE MESSAGE", response.text)
        self.assertNotIn("Private Subject", response.text)

    def test_failed_assessment_is_reported_not_approved(self):
        with patch("api.main.assessment_reader", return_value=("owner@example.org", self.df, {})):
            response = self.client.get("/api/v1/inbox/assessments", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["failed"], 1)
        self.assertEqual(response.json()["assessments"], [])

    def test_internal_errors_not_exposed(self):
        with patch("api.main.assessment_reader", side_effect=RuntimeError("SECRET EMAIL")):
            response = self.client.get("/api/v1/inbox/assessments", headers=self.headers)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("SECRET EMAIL", response.text)


if __name__ == "__main__":
    unittest.main()
