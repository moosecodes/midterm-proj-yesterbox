"""Offline safety tests for Step 10B. Does not contact Gmail."""
import base64
from unittest.mock import MagicMock
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _b64(text):
    return base64.urlsafe_b64encode(text.encode()).decode()


def test_prefer_plain_text_and_ignore_attachments():
    from api.message_detail import _body_text, _has_attachments
    payload = {'mimeType': 'multipart/mixed', 'parts': [
        {'mimeType': 'text/html', 'body': {'data': _b64('<script>alert(1)</script><p>HTML</p>')}},
        {'mimeType': 'text/plain', 'body': {'data': _b64('Plain response')}},
        {'mimeType': 'text/plain', 'filename': 'private.txt', 'body': {'data': _b64('secret')}},
    ]}
    assert _body_text(payload) == 'Plain response'
    assert _has_attachments(payload) is True


def test_html_fallback_removes_scripts():
    from api.message_detail import _body_text
    payload = {'mimeType': 'text/html', 'body': {'data': _b64('<h1>Hello</h1><script>SECRET</script><p>world</p>')}}
    body = _body_text(payload)
    assert 'Hello' in body and 'world' in body and 'SECRET' not in body


def test_bad_base64_does_not_leak():
    from api.message_detail import _body_text
    assert _body_text({'mimeType': 'text/plain', 'body': {'data': '#not-base64#'}}) == ''


def test_message_requires_session_and_inbox(monkeypatch):
    from api import message_detail as mod
    app = FastAPI()
    app.include_router(mod.router)
    app.dependency_overrides[mod.current_user] = lambda: 'user-a'
    client = TestClient(app)
    fake = MagicMock()
    fake.users.return_value.messages.return_value.get.return_value.execute.return_value = {
        'labelIds': ['SENT'], 'payload': {'headers': [], 'mimeType': 'text/plain', 'body': {'data': _b64('Sensitive')}}}
    monkeypatch.setattr(mod, 'user_gmail_service', lambda user: fake)
    assert client.get('/api/v2/messages/1234567890abcdef').status_code == 404
    assert client.get('/api/v2/messages/not-a-gmail-id').status_code == 404
    fake.users.return_value.messages.return_value.get.assert_called_once()


def test_text_body_exactly_at_display_limit_is_not_truncated():
    from api.message_detail import _body_text_with_status, _MAX_BODY_CHARS
    body = 'X' * _MAX_BODY_CHARS
    payload = {'mimeType': 'text/plain', 'body': {'data': _b64(body)}}
    assert _body_text_with_status(payload) == (body, False)


def test_text_body_beyond_display_limit_reports_truncation():
    from api.message_detail import _body_text_with_status, _MAX_BODY_CHARS
    body = 'X' * _MAX_BODY_CHARS + 'What is the price?'
    payload = {'mimeType': 'text/plain', 'body': {'data': _b64(body)}}
    result, truncated = _body_text_with_status(payload)
    assert len(result) == _MAX_BODY_CHARS
    assert truncated is True
    assert 'What is the price?' not in result


def test_unreadable_text_body_is_marked_incomplete():
    from api.message_detail import _body_text_with_status
    payload = {'mimeType': 'text/plain', 'body': {'data': '#invalid-base64#'}}
    text, incomplete = _body_text_with_status(payload)
    assert text == ''
    assert incomplete is True
