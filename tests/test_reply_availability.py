"""Replies state the owner's availability from Google Calendar. Offline: no Google or OpenAI."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from api import quota, reply_availability as ra
from api.draft_review import PreviewRequest
from api.reply_composer import compose_structured_reply
from api.reply_planning import ReplyPlan

CHICAGO = ZoneInfo("America/Chicago")
# Monday, January 4 2027, 8:00 AM in Chicago.
NOW = datetime(2027, 1, 4, 14, tzinfo=timezone.utc)


def local(day, hour, minute=0):
    return datetime(2027, 1, day, hour, minute, tzinfo=CHICAGO)


def plan(*requests):
    return ReplyPlan.model_validate({"requests": [
        {"request": text, "kind": kind, "status": "needs_owner_input", "owner_input_needed": "Owner answer"}
        for text, kind in requests]})


MEETING = plan(("Are you free to meet?", "scheduling"))


@pytest.fixture
def calendar(monkeypatch):
    """Set .busy; .queries records what was asked of Google."""
    state = SimpleNamespace(busy=[], queries=[], error=None)

    def query(user_id, payload):
        state.queries.append((user_id, payload.start, payload.end))
        if state.error:
            raise state.error
        return {"busy": [{"start": s.isoformat(), "end": e.isoformat()} for s, e in state.busy
                         if s < payload.end and e > payload.start]}

    monkeypatch.setattr(ra.calendar_availability, "query_availability", query)
    return state


@pytest.fixture
def model(monkeypatch):
    """Queue model replies in .replies; .messages records everything sent."""
    state = SimpleNamespace(replies=[], messages=[])

    def completion(_client, *, messages, **_kwargs):
        state.messages.append(messages)
        reply = state.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(choices=[SimpleNamespace(
            finish_reason="stop", message=SimpleNamespace(content=json.dumps(reply)))])

    monkeypatch.setattr(quota, "completion", completion)
    return state


def entry(*windows, request_id="R1", **extra):
    return {"request_id": request_id, "check_calendar": True, "windows": list(windows), **extra}


def answer(model, *entries, request_plan=MEETING, **kwargs):
    model.replies.append({"requests": list(entries)})
    return ra.availability_answers("user1", "email text", request_plan, received=NOW,
                                   **{"time_zone": "America/Chicago", "now": NOW, **kwargs})[:2]


def exact(day, clock, end=None):
    return {"date_from": f"2027-01-{day:02}", "date_to": None, "time_from": clock, "time_to": end, "exact": True}


def period(first, last, start=None, end=None):
    return {"date_from": f"2027-01-{first:02}", "date_to": f"2027-01-{last:02}",
            "time_from": start, "time_to": end, "exact": False}


def test_confirms_a_proposed_time_that_is_free(calendar, model):
    answers, status = answer(model, entry(exact(7, "14:00")))
    assert answers == {"R1": "I'm available on Thursday, January 7 at 2:00 PM CST."}
    assert status == "used"
    assert calendar.queries[0][0] == "user1"


def test_declines_a_busy_time_and_offers_the_rest_of_that_day(calendar, model):
    calendar.busy = [(local(7, 13), local(7, 15))]
    answers, _ = answer(model, entry(exact(7, "14:00")))
    assert answers["R1"] == (
        "I'm not available on Thursday, January 7 at 2:00 PM CST. I could instead do Thursday, January 7 "
        "from 9:00 AM to 1:00 PM or 3:00 PM to 5:00 PM CST. Please let me know what works best for you.")


def test_partly_busy_slot_is_not_available(calendar, model):
    calendar.busy = [(local(7, 14, 45), local(7, 15))]
    assert "I'm available on" in answer(model, entry(exact(7, "14:00")))[0]["R1"]
    assert "I'm not available on" in answer(model, entry(exact(7, "14:00"), duration_minutes=60))[0]["R1"]
    assert "I'm not available on" in answer(model, entry(exact(7, "14:00", "15:00")))[0]["R1"]


def test_fully_busy_day_offers_following_weekdays(calendar, model):
    calendar.busy = [(local(8, 0), local(9, 0))]
    text = answer(model, entry(exact(8, "10:00")))[0]["R1"]
    assert "I'm not available on Friday, January 8" in text
    assert "I could instead do Monday, January 11 from 9:00 AM to 5:00 PM CST" in text


def test_several_proposed_times_are_each_answered(calendar, model):
    calendar.busy = [(local(7, 14), local(7, 15))]
    text = answer(model, entry(exact(7, "14:00"), exact(8, "10:00")))[0]["R1"]
    assert text == ("I'm available on Friday, January 8 at 10:00 AM CST. "
                    "I'm not available on Thursday, January 7 at 2:00 PM CST.")


def test_week_offers_weekday_working_hours_for_at_most_three_days(calendar, model):
    calendar.busy = [(local(11, 9), local(11, 17))]
    text = answer(model, entry(period(9, 17)))[0]["R1"]
    assert text == (
        "I'm available Tuesday, January 12 from 9:00 AM to 5:00 PM CST; Wednesday, January 13 from 9:00 AM to "
        "5:00 PM CST; and Thursday, January 14 from 9:00 AM to 5:00 PM CST. Please let me know what works best for you.")


def test_a_named_weekend_day_is_respected(calendar, model):
    assert "I'm available on Saturday, January 9 at 9:00 AM CST." in answer(
        model, entry(period(9, 9, "09:00", "12:00")))[0]["R1"]


def test_open_question_offers_the_next_weekdays(calendar, model):
    text = answer(model, entry())[0]["R1"]
    assert "Tuesday, January 5 from 9:00 AM to 5:00 PM CST" in text


def test_full_calendar_never_claims_free_time(calendar, model):
    calendar.busy = [(local(1, 0), datetime(2027, 3, 1, tzinfo=timezone.utc))]
    assert answer(model, entry())[0]["R1"].startswith("I don't have any openings")
    assert answer(model, entry(period(5, 6)))[0]["R1"] == "I don't have any openings in the time frame you mentioned."


def test_today_starts_from_the_next_half_hour(calendar, model):
    text = answer(model, entry(period(4, 4)), now=NOW + timedelta(hours=4, minutes=10))[0]["R1"]
    assert "Monday, January 4 at 12:30 PM CST" in text


def test_senders_time_zone_is_used_when_stated(calendar, model):
    calendar.busy = [(local(7, 14), local(7, 15))]  # 3 PM Eastern
    assert answer(model, entry(exact(7, "14:00"), time_zone="America/New_York"))[0]["R1"] == (
        "I'm available on Thursday, January 7 at 2:00 PM EST.")
    assert "not available on Thursday, January 7 at 3:00 PM EST" in answer(
        model, entry(exact(7, "15:00"), time_zone="America/New_York"))[0]["R1"]


def test_times_far_ahead_are_checked_on_the_right_dates(calendar, model):
    start = datetime(2027, 2, 25, 10, tzinfo=CHICAGO)
    calendar.busy = [(start, start + timedelta(hours=1))]
    window = {"date_from": "2027-02-25", "time_from": "10:00", "exact": True}
    assert "I'm not available on Thursday, February 25 at 10:00 AM CST" in answer(model, entry(window))[0]["R1"]


def test_past_dates_leave_the_placeholder(calendar, model):
    assert answer(model, entry(exact(1, "14:00"))) == ({}, "unresolved")


@pytest.mark.parametrize("error, status", [
    (HTTPException(403, "consent"), "permission"),
    (HTTPException(502, "incomplete"), "unavailable"),
])
def test_calendar_failure_states_nothing(calendar, model, error, status):
    calendar.error = error
    assert answer(model, entry(exact(7, "14:00"))) == ({}, status)


@pytest.mark.parametrize("bad", [
    entry({"date_from": "someday"}), entry(exact(7, "14:00"), time_zone="Mars/Base"),
    entry(exact(7, "14:00+05:00")),
])
def test_unusable_model_output_states_nothing(calendar, model, bad):
    assert answer(model, bad) == ({}, "unavailable")


def test_budget_errors_are_raised(calendar, model):
    model.replies.append(quota.BudgetExceeded("limit"))
    with pytest.raises(quota.BudgetExceeded):
        ra.availability_answers("user1", "email", MEETING, received=NOW, time_zone="America/Chicago", now=NOW)


def test_no_extra_ai_or_calendar_call_without_a_scheduling_request(calendar, model):
    rate = plan(("What is your hourly rate?", "question"))
    for request_plan, zone in ((rate, "America/Chicago"), (ReplyPlan(requests=[]), "America/Chicago"), (MEETING, None)):
        assert ra.availability_answers(
            "user1", "email", request_plan, received=NOW, time_zone=zone, now=NOW) == ({}, None, None)
    assert model.messages == [] and calendar.queries == []


def test_deadline_question_is_not_answered_from_the_calendar(calendar, model):
    deadline = plan(("What date will the report be ready?", "question"))
    result = answer(model, {"request_id": "R1", "check_calendar": False, "windows": []}, request_plan=deadline)
    assert result == ({}, None) and calendar.queries == []


def test_reply_contains_availability_and_the_model_never_sees_it(calendar, model):
    mixed = plan(("Are you free Thursday at 2 PM?", "scheduling"), ("What is your hourly rate?", "question"))
    availability, _ = answer(model, entry(exact(7, "14:00")), request_plan=mixed)
    good = {"relevant": True, "complete": True, "grounded": True, "failure_reason": "none"}
    model.replies += [
        {"greeting": "Hi Sam,", "closing": "", "answers": [
            {"request_id": "R1", "text": "For Thursday at 2 PM: [CONFIRM AVAILABILITY].",
             "placeholder": "[CONFIRM AVAILABILITY]"},
            {"request_id": "R2", "text": "Hourly rate: [ENTER HOURLY RATE].",
             "placeholder": "[ENTER HOURLY RATE]"}]},
        {"results": [{"request_id": key, **good} for key in ("R1", "R2")]},
    ]
    reply = compose_structured_reply("email text", mixed, availability=availability)
    assert reply == ("Hi Sam,\n\nI'm available on Thursday, January 7 at 2:00 PM CST.\n\n"
                     "Hourly rate: [ENTER HOURLY RATE].")
    assert "I'm available" not in json.dumps(model.messages)


def test_preview_time_zone_is_validated():
    assert PreviewRequest(message_id="a", time_zone="Europe/Paris").time_zone == "Europe/Paris"
    for bad in ("Nowhere/City", "../../etc/passwd", ""):
        with pytest.raises(ValidationError):
            PreviewRequest(message_id="a", time_zone=bad)


@pytest.mark.parametrize("text", ["at 4 PM Eastern?", "at 4pm ET", "16:00 (CET)", "at 4 p.m. PST", "at 4 PM London time"])
def test_a_stated_time_zone_the_model_missed_states_nothing(calendar, model, text):
    def ask(**extra):
        model.replies.append({"requests": [entry(exact(7, "16:00"), **extra)]})
        return ra.availability_answers("user1", f"Can you talk {text}", MEETING, received=NOW,
                                       time_zone="America/Chicago", now=NOW)[:2]
    assert ask() == ({}, "unresolved") and calendar.queries == []
    assert ask(time_zone="America/New_York")[1] == "used"


def test_ordinary_times_do_not_look_like_a_time_zone():
    for text in ("Thursday at 2 PM for lunch", "2pm at the office", "between 2 and 5, estimated", "Friday 10am or Monday"):
        assert not ra._STATED_ZONE.search(text)
