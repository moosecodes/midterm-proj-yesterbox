"""The inbox view lists inbox messages 25 at a time, metadata only, with no date filter."""
import unittest
from unittest.mock import Mock, patch

import pandas as pd
from fastapi.testclient import TestClient

from api.main import app, gmail_client
from gmail_fetch import INBOX_PAGE_SIZE, LISTING_HEADERS, fetch_inbox_listing


def message(mid, subject):
    return {
        "id": mid, "threadId": f"t-{mid}", "internalDate": "1764201600000",
        "payload": {"headers": [
            {"name": "From", "value": "A <a@example.org>"},
            {"name": "Subject", "value": subject},
        ]},
    }


def gmail(list_result, gets=(), total=0):
    service = Mock()
    messages = service.users.return_value.messages.return_value
    messages.list.return_value.execute.return_value = list_result
    messages.get.return_value.execute.side_effect = list(gets)
    service.users.return_value.labels.return_value.get.return_value.execute.return_value = {
        "messagesTotal": total}
    return service, messages


class InboxListingTests(unittest.TestCase):
    def test_fetches_one_page_of_25_without_a_date_query_or_bodies(self):
        service, messages = gmail(
            {"messages": [{"id": "m1"}, {"id": "m2"}], "nextPageToken": "p2"},
            [message("m1", "Old"), message("m2", "Older")], total=1234)

        frame, next_token, total = fetch_inbox_listing(service, page_token="p1")

        self.assertEqual(INBOX_PAGE_SIZE, 25)
        self.assertEqual(list(frame.index), ["m1", "m2"])
        self.assertEqual(list(frame["subject"]), ["Old", "Older"])
        self.assertNotIn("body", frame.columns)
        self.assertEqual((next_token, total), ("p2", 1234))
        messages.list.assert_called_once_with(
            userId="me", labelIds=["INBOX"], maxResults=25, pageToken="p1")
        for call in messages.get.call_args_list:
            self.assertEqual(call.kwargs["format"], "metadata")
            self.assertEqual(call.kwargs["metadataHeaders"], LISTING_HEADERS)

    def test_last_page_has_no_next_token(self):
        service, _ = gmail({})
        frame, next_token, total = fetch_inbox_listing(service)
        self.assertTrue(frame.empty)
        self.assertIsNone(next_token)
        self.assertEqual(total, 0)


class InboxPaginationApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[gmail_client] = lambda: object()
        self.env = patch.dict("os.environ", {"YESTERBOX_API_KEY": "test-local-key",
                                             "YESTERBOX_MULTIUSER": "0"})
        self.env.start()

    def tearDown(self):
        app.dependency_overrides.clear()
        self.env.stop()

    def test_passes_page_token_and_returns_next(self):
        df = pd.DataFrame([{"email_id": "m1", "date_received": "11/01/2026",
                            "sender": "s", "subject": "x"}]).set_index("email_id")
        with patch("api.main.inbox_listing", return_value=(df, "next-2", 120)) as fetch, patch(
            "legacy.gmail_auth.get_gmail_profile", return_value={"emailAddress": "o@example.org"}
        ):
            r = self.client.get("/api/v1/inbox?page_token=tok-1",
                                headers={"x-api-key": "test-local-key"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual((body["count"], body["total"], body["next_page_token"]), (1, 120, "next-2"))
        self.assertEqual(fetch.call_args.args[1], "tok-1")

    def test_rejects_malformed_page_token(self):
        r = self.client.get("/api/v1/inbox?page_token=a%20b",
                            headers={"x-api-key": "test-local-key"})
        self.assertEqual(r.status_code, 422)


if __name__ == "__main__":
    unittest.main()
