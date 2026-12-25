"""Tentative calendar holds: explicit, checked, never duplicated. Offline."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from googleapiclient.errors import HttpError
from httplib2 import Response
from pydantic import ValidationError

from api import calendar_holds as ch, draft_review, local_drafts, reply_availability as ra
from api.calendar_scopes import CALENDAR_EVENT_SCOPES

MESSAGE = "18abcdef0123456"
START = (datetime.now(timezone.utc) + timedelta(days=3)).replace(hour=21, minute=0, second=0, microsecond=0)
HOLD = {"title": "Hold: Budget with Sam", "minutes": 30, "time_zone": "America/Chicago",
        "options": [], "sentence": "I'm available then.", "prefix": "", "event": None}


def http_error(status):
    return HttpError(Response({"status": status}), b"{}")


class Google:
    """A calendar that behaves like Google's for one event ID at a time."""

    def __init__(self):
        self.stored, self.calls, self.fail = {}, [], None

    def events(self):
        return self

    def _operation(self, name, action):
        def execute(**_kwargs):
            self.calls.append(name)
            if self.fail and name != "get":
                raise self.fail
            return action()
        return SimpleNamespace(execute=execute)

    def get(self, calendarId, eventId):
        def action():
            if eventId not in self.stored:
                raise http_error(404)
            return self.stored[eventId]
        return self._operation("get", action)

    def _save(self, body, kwargs):
        assert kwargs == {"calendarId": "primary", "sendUpdates": "none"}
        self.stored[body["id"]] = {**body, "htmlLink": "https://www.google.com/calendar/event?eid=1"}
        return self.stored[body["id"]]

    def insert(self, body, **kwargs):
        def action():
            if body["id"] in self.stored:
                raise http_error(409)
            return self._save(body, kwargs)
        return self._operation("insert", action)

    def update(self, eventId, body, **kwargs):
        return self._operation("update", lambda: self._save(body, kwargs))


@pytest.fixture
def google(monkeypatch, tmp_path):
    monkeypatch.setenv("YESTERBOX_DRAFT_LEDGER_DB", str(tmp_path / "ledger.sqlite3"))
    monkeypatch.setenv("YESTERBOX_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    fake = Google()
    fake.busy, fake.scopes = [], []

    def service(user_id, scopes):
        fake.scopes.append(scopes)
        return fake

    monkeypatch.setattr(ch.calendar_availability, "calendar_service", service)
    monkeypatch.setattr(ch.calendar_availability, "query_availability", lambda user, payload: {"busy": fake.busy})
    monkeypatch.setattr(ch, "require_csrf", lambda request: None)
    local_drafts.replace_generated("u1", MESSAGE, "sam@example.org", "Re: Budget", "I'm available then.", hold=HOLD)
    return fake


def add(user="u1", **changes):
    return ch.add_hold(ch.HoldRequest(**{"message_id": MESSAGE, "title": "Hold: Budget", "start": START,
                                         "duration_minutes": 30, **changes}), SimpleNamespace(), user)


def only_event(google):
    assert len(google.stored) == 1
    return next(iter(google.stored.values()))


def test_adds_a_tentative_event_without_guests(google):
    result = add()
    event = only_event(google)
    assert event["status"] == "tentative" and event["summary"] == "Hold: Budget"
    assert "attendees" not in event and event["start"]["timeZone"] == "America/Chicago"
    assert datetime.fromisoformat(event["end"]["dateTime"]) - START == timedelta(minutes=30)
    assert set(event["id"]) <= set("abcdefghijklmnopqrstuv0123456789")
    assert google.scopes == [CALENDAR_EVENT_SCOPES]
    assert result["created"] and result["previous_sentence"] == "I'm available then."
    assert "have penciled that in" in result["hold"]["sentence"]
    stored = local_drafts.load("u1", MESSAGE)
    assert stored["hold"] == result["hold"]
    assert (stored["body"], stored["revision"]) == ("I'm available then.", 1)


def test_second_click_returns_the_same_hold(google):
    add()
    google.busy = [{"start": "x", "end": "y"}]  # the hold itself now blocks the time
    again = add(title="Other", start=START + timedelta(hours=1))
    assert again["created"] is False and again["hold"]["event"]["title"] == "Hold: Budget"
    assert google.calls.count("insert") == 1 and only_event(google)["summary"] == "Hold: Budget"


def test_lost_response_then_retry_does_not_duplicate(google):
    google.fail = TimeoutError()
    with pytest.raises(HTTPException) as exc:
        add()
    assert exc.value.status_code == 502 and "not be added twice" in exc.value.detail
    google.fail = None
    google._save({"id": ch._event_id("u1", MESSAGE), "summary": "Saved after all",
                  "start": {"dateTime": START.isoformat()},
                  "end": {"dateTime": (START + timedelta(minutes=30)).isoformat()}},
                 {"calendarId": "primary", "sendUpdates": "none"})
    assert add()["created"] is False
    assert len(google.stored) == 1


def test_deleted_hold_can_be_added_again(google):
    add()
    only_event(google)["status"] = "cancelled"
    assert add()["created"] is True
    assert google.calls[-1] == "update" and only_event(google)["status"] == "tentative"


def test_busy_time_adds_nothing(google):
    google.busy = [{"start": START.isoformat(), "end": START.isoformat()}]
    with pytest.raises(HTTPException) as exc:
        add()
    assert exc.value.status_code == 409 and google.stored == {}


@pytest.mark.parametrize("status, expected", [(403, 403), (401, 403), (500, 502)])
def test_google_refusals_leave_the_reply_unchanged(google, status, expected):
    google.fail = http_error(status)
    with pytest.raises(HTTPException) as exc:
        add()
    assert exc.value.status_code == expected
    assert local_drafts.load("u1", MESSAGE)["hold"]["event"] is None


def test_needs_the_owners_own_reply_and_a_future_time(google):
    for kwargs, status in (({"user": "u2"}, 404), ({"message_id": "abcdef0123"}, 404),
                           ({"start": datetime(2020, 1, 1, tzinfo=timezone.utc)}, 422),
                           ({"start": START + timedelta(days=500)}, 422)):
        with pytest.raises(HTTPException) as exc:
            add(**kwargs)
        assert exc.value.status_code == status
    assert google.calls == []
    for bad in ({"title": "  "}, {"start": "2027-01-07T15:00"}, {"duration_minutes": 1}, {"message_id": "../x"}):
        with pytest.raises(ValidationError):
            add(**bad)


def test_requires_csrf(google, monkeypatch):
    def refuse(request):
        raise HTTPException(403, "CSRF")
    monkeypatch.setattr(ch, "require_csrf", refuse)
    with pytest.raises(HTTPException):
        add()
    assert google.calls == []


def test_missing_event_permission_asks_to_sign_in(monkeypatch):
    from api import calendar_availability as ca
    from api.calendar_scopes import CALENDAR_SCOPES
    monkeypatch.setattr(ca, "load_credentials", lambda user: json.dumps({"scopes": CALENDAR_SCOPES}))
    with pytest.raises(HTTPException) as exc:
        ca.calendar_service("u1", CALENDAR_EVENT_SCOPES)
    assert exc.value.status_code == 403 and "Calendar event access" in exc.value.detail


def test_untrusted_link_is_dropped():
    event = {"start": {"dateTime": START.isoformat()}, "end": {"dateTime": START.isoformat()},
             "htmlLink": "javascript:alert(1)"}
    assert ch._summary(event)["link"] is None


def test_editing_the_reply_keeps_the_hold(google):
    add()
    local_drafts.update_body("u1", MESSAGE, "Edited", 1)
    assert local_drafts.load("u1", MESSAGE)["hold"]["event"]


# --- Suggestions and regenerating -----------------------------------------

def suggest(monkeypatch, windows, busy=(), previous=None, **extra):
    from api.reply_planning import ReplyPlan
    plan = ReplyPlan.model_validate({"requests": [{
        "request": "Meet", "kind": "scheduling", "status": "needs_owner_input", "owner_input_needed": "x"}]})
    item = ra.SchedulingRequest(request_id="R1", check_calendar=True, windows=windows, **extra)
    monkeypatch.setattr(ra, "read_scheduling_requests", lambda *args: {"R1": item})
    monkeypatch.setattr(ra.calendar_availability, "query_availability", lambda user, payload: {"busy": [
        {"start": s.isoformat(), "end": e.isoformat()} for s, e in busy]})
    now = datetime(2027, 1, 4, 14, tzinfo=timezone.utc)
    return ra.availability_answers("u1", "email", plan, received=now, now=now, time_zone="America/Chicago",
                                   message_id=MESSAGE, title="Hold: Budget with Sam", previous_hold=previous)


def test_one_period_suggests_its_first_free_time(monkeypatch):
    window = {"date_from": "2027-01-05", "time_from": "15:00", "time_to": "17:00"}
    busy = [(datetime(2027, 1, 5, 21, tzinfo=timezone.utc), datetime(2027, 1, 5, 22, tzinfo=timezone.utc))]
    answers, status, hold = suggest(monkeypatch, [window], busy, duration_minutes=45)
    assert answers["R1"] == hold["sentence"] == (
        "I'm available on Tuesday, January 5 at 4:00 PM CST. Let me know if another time suits you better.")
    assert status == "used" and hold["event"] is None and hold["minutes"] == 45
    assert hold["options"] == [{"start": "2027-01-05T22:00:00+00:00", "end": "2027-01-05T22:45:00+00:00"}]


def test_declined_time_stays_declined_once_another_is_held(monkeypatch):
    window = {"date_from": "2027-01-05", "time_from": "10:00", "exact": True}
    busy = [(datetime(2027, 1, 5, 16, tzinfo=timezone.utc), datetime(2027, 1, 5, 17, tzinfo=timezone.utc))]
    _, _, hold = suggest(monkeypatch, [window], busy)
    assert [o["start"] for o in hold["options"]] == ["2027-01-05T15:00:00+00:00", "2027-01-05T17:00:00+00:00"]
    text = ra.held_sentence(datetime(2027, 1, 5, 17, tzinfo=timezone.utc), hold["time_zone"], hold["prefix"])
    assert text.startswith("I'm not available on Tuesday, January 5 at 10:00 AM CST. I'm available on Tuesday, "
                           "January 5 at 11:00 AM CST and have penciled that in.")


def test_no_free_time_suggests_no_hold(monkeypatch):
    always = [(datetime(2027, 1, 1, tzinfo=timezone.utc), datetime(2027, 3, 1, tzinfo=timezone.utc))]
    assert suggest(monkeypatch, [], always)[2] is None


def test_regenerating_refers_to_the_hold_where_it_is_now(google, monkeypatch):
    held = add()["hold"]
    moved = datetime(2027, 1, 6, 16, tzinfo=timezone.utc)
    only_event(google).update(start={"dateTime": moved.isoformat()},
                              end={"dateTime": (moved + timedelta(minutes=30)).isoformat()})
    answers, status, hold = suggest(monkeypatch, [{"date_from": "2027-01-05"}], previous=held)
    assert "Wednesday, January 6 at 10:00 AM CST and have penciled that in" in answers["R1"]
    assert status == "used" and hold["event"]["start"] == moved.isoformat()


def test_regenerating_after_the_hold_was_deleted_suggests_again(google, monkeypatch):
    held = add()["hold"]
    only_event(google)["status"] = "cancelled"
    answers, _, hold = suggest(monkeypatch, [{"date_from": "2027-01-05"}], previous=held)
    assert "penciled" not in answers["R1"] and hold["event"] is None


def test_unreadable_calendar_keeps_the_hold_but_does_not_claim_it(google, monkeypatch):
    held = add()["hold"]
    def down(*args):
        raise HTTPException(502, "down")
    monkeypatch.setattr(ch.calendar_availability, "calendar_service", down)
    assert suggest(monkeypatch, [{"date_from": "2027-01-05"}], previous=held) == ({}, "unavailable", held)


def test_hold_title_comes_from_the_subject_and_sender():
    title = draft_review._hold_title({"subject": "Re: RE: Budget", "sender_name": "Sam\n Lee", "to": "s@example.org"})
    assert title == "Hold: Budget with Sam Lee"
    assert draft_review._hold_title({"subject": "", "to": "s@example.org"}) == "Hold: Meeting with s@example.org"
