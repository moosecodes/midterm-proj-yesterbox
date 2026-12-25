"""Put a tentative hold on the owner's calendar, only when they ask for it.

Google Calendar has no draft events. A hold is an event with status
"tentative": it blocks the time, has no guests and notifies nobody. Each email
gets at most one, because the event ID is derived from the account and message.
"""
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from api import calendar_availability, local_drafts
from api.calendar_scopes import CALENDAR_EVENT_SCOPES
from api.reply_availability import HORIZON, held_sentence
from api.tenant import current_user
from api.web_auth import require_csrf

router = APIRouter(prefix="/api/v2/calendar", tags=["calendar"])
LOG = logging.getLogger("yesterbox.calendar_holds")


class HoldRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    message_id: str = Field(pattern=r"^[a-fA-F0-9]{8,32}$")
    title: str = Field(min_length=1, max_length=200)
    start: AwareDatetime
    duration_minutes: int = Field(ge=5, le=480)


def _event_id(user_id, message_id):
    # Google allows only the characters a-v and 0-9.
    return "hold" + hashlib.sha256(f"{user_id}|{message_id}".encode()).hexdigest()


def _google(operation):
    """Run one Google call; every failure except 404/409/410 is an HTTPException."""
    try:
        return operation.execute(num_retries=0)
    except RefreshError as exc:
        raise HTTPException(403, "Sign in with Google again to reconnect Calendar") from exc
    except HttpError as exc:
        status = int(exc.resp.status)
        if status in (404, 409, 410):
            raise
        if status in (401, 403):
            raise HTTPException(403, "Google did not allow adding the hold. Sign in with Google "
                                     "again and allow Calendar event access") from exc
        raise HTTPException(502, "Google Calendar is unavailable; try again") from exc
    except Exception as exc:
        raise HTTPException(502, "Google Calendar did not confirm the hold; try again. "
                                 "It will not be added twice") from exc


def _find(service, event_id):
    """The event, including one the owner deleted (status "cancelled"), or None."""
    try:
        return _google(service.events().get(calendarId="primary", eventId=event_id))
    except HttpError:
        return None


def _summary(event):
    """What the app keeps and shows about a hold, or None if it is unusable."""
    try:
        start = datetime.fromisoformat(event["start"]["dateTime"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(event["end"]["dateTime"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None  # For example, changed to an all-day event in Google Calendar.
    if start.utcoffset() is None or end.utcoffset() is None:
        return None
    link = str(event.get("htmlLink") or "")
    safe = link.startswith(("https://www.google.com/calendar/", "https://calendar.google.com/"))
    return {"title": str(event.get("summary") or "Hold"), "start": start.isoformat(),
            "end": end.isoformat(), "link": link if safe else None}


def _service(user_id):
    return calendar_availability.calendar_service(user_id, CALENDAR_EVENT_SCOPES)


def refresh(user_id, message_id, hold):
    """The stored hold with its event as it is now in Google, or None if it is gone."""
    event = _find(_service(user_id), _event_id(user_id, message_id))
    summary = _summary(event) if event and event.get("status") != "cancelled" else None
    if summary is None:
        return None
    return {**hold, "event": summary, "sentence": held_sentence(
        datetime.fromisoformat(summary["start"]), hold["time_zone"], hold["prefix"])}


@router.post("/holds")
def add_hold(payload: HoldRequest, request: Request, user_id: str = Depends(current_user)):
    require_csrf(request)
    try:
        draft = local_drafts.load(user_id, payload.message_id)
    except Exception as exc:
        raise HTTPException(503, "Unable to read working reply") from exc
    hold = draft and draft["hold"]
    if not hold:
        raise HTTPException(404, "This reply has no meeting time to hold; generate it again")

    now = datetime.now(timezone.utc)
    start = payload.start.astimezone(timezone.utc)
    end = start + timedelta(minutes=payload.duration_minutes)
    if not now < start < now + HORIZON:
        raise HTTPException(422, "Choose a time in the future")

    service = _service(user_id)
    event_id = _event_id(user_id, payload.message_id)
    event = _find(service, event_id)
    created = event is None or event.get("status") == "cancelled"
    if created:
        # The reply may have been generated a while ago. Check the time again.
        if calendar_availability.query_availability(
                user_id, calendar_availability.AvailabilityRequest(
                    start=start, end=end, duration_minutes=payload.duration_minutes))["busy"]:
            raise HTTPException(409, "You are no longer free at that time; choose another")
        zone = ZoneInfo(hold["time_zone"])
        body = {
            "id": event_id, "summary": payload.title, "status": "tentative",
            "description": "Tentative hold added from Yesterbox. No one has been invited.",
            "start": {"dateTime": start.astimezone(zone).isoformat(), "timeZone": zone.key},
            "end": {"dateTime": end.astimezone(zone).isoformat(), "timeZone": zone.key},
        }
        try:
            # An ID stays taken after its event is deleted, so bring that event back.
            operation = (service.events().insert(calendarId="primary", body=body, sendUpdates="none")
                         if event is None else service.events().update(
                             calendarId="primary", eventId=event_id, body=body, sendUpdates="none"))
            event = _google(operation)
        except HttpError as exc:
            # Added by a simultaneous click, or an old ID that cannot be reused.
            event = _find(service, event_id)
            if not event or event.get("status") == "cancelled":
                raise HTTPException(502, "Google Calendar did not add the hold; "
                                         "add it in Google Calendar instead") from exc
            created = False

    summary = _summary(event)
    if summary is None:
        raise HTTPException(409, "This hold was changed in Google Calendar; edit it there")
    previous = hold["sentence"]
    hold = {**hold, "event": summary, "sentence": held_sentence(
        datetime.fromisoformat(summary["start"]), hold["time_zone"], hold["prefix"])}
    try:
        local_drafts.set_hold(user_id, payload.message_id, hold)
    except Exception as exc:
        # The event exists; a later click finds it again by its ID.
        LOG.warning("hold_not_recorded error_type=%s", type(exc).__name__)
    return {"message_id": payload.message_id, "created": created, "hold": hold,
            "previous_sentence": previous}
