"""Read-only, account-scoped availability. Never reads event bodies or writes events.

Tentative holds are added by api.calendar_holds.
"""
import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError
from pydantic import AwareDatetime, BaseModel, Field, model_validator

from api.account_store import CredentialDecryptionError, CredentialStoreError, load_credentials
from api.tenant import current_user
from api.web_auth import require_csrf

from api.calendar_scopes import CALENDAR_SCOPES

router = APIRouter(prefix="/api/v2/calendar", tags=["calendar"])


class AvailabilityRequest(BaseModel):
    start: AwareDatetime
    end: AwareDatetime
    duration_minutes: int = Field(default=30, ge=5, le=480)

    @model_validator(mode="after")
    def validate_window(self):
        if not timedelta(0) < self.end - self.start <= timedelta(days=14):
            raise ValueError("Choose an increasing time range of at most 14 days")
        if self.end - self.start < timedelta(minutes=self.duration_minutes):
            raise ValueError("Time range must be at least the meeting duration")
        return self


def calendar_service(user_id, scopes=CALENDAR_SCOPES):
    try:
        payload = load_credentials(user_id)
        if not payload:
            raise HTTPException(403, "Connect Google to check availability")
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        info = json.loads(payload)
        # Older tokens must never silently appear to have calendar access.
        if not set(scopes).issubset(set(info.get("scopes") or [])):
            raise HTTPException(
                403, "Sign in with Google again and allow Calendar "
                + ("availability" if scopes == CALENDAR_SCOPES else "event") + " access")
        credentials = Credentials.from_authorized_user_info(info)
        return build("calendar", "v3", credentials=credentials, cache_discovery=False)
    except HTTPException:
        raise
    except (CredentialDecryptionError, CredentialStoreError) as exc:
        raise HTTPException(503, "Google credential storage unavailable") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(409, "Reconnect Google to check availability") from exc


def availability(service, payload):
    calendars = []
    token = None
    while True:
        page = service.calendarList().list(
            minAccessRole="owner", showHidden=True, maxResults=250, pageToken=token,
        ).execute()
        calendars.extend(item["id"] for item in page.get("items", [])
                         if item.get("accessRole") == "owner" and not item.get("deleted"))
        if len(calendars) > 50:
            raise HTTPException(422, "More than 50 owned calendars; availability cannot be checked completely")
        token = page.get("nextPageToken")
        if not token:
            break
    calendars = list(dict.fromkeys(calendars))
    if not calendars:
        raise HTTPException(409, "No owned Google calendars found; availability is unknown")
    result = service.freebusy().query(body={
        "timeMin": payload.start.isoformat(), "timeMax": payload.end.isoformat(),
        "items": [{"id": ident} for ident in calendars],
    }).execute()
    busy = []
    try:
        for ident in calendars:
            calendar = result.get("calendars", {}).get(ident)
            if not isinstance(calendar, dict) or calendar.get("errors") or "busy" not in calendar:
                raise ValueError("Incomplete free/busy response")
            for period in calendar["busy"]:
                start = datetime.fromisoformat(period["start"].replace("Z", "+00:00"))
                end = datetime.fromisoformat(period["end"].replace("Z", "+00:00"))
                if start.utcoffset() is None or end.utcoffset() is None or end <= start:
                    raise ValueError("Invalid busy period")
                start, end = max(start, payload.start), min(end, payload.end)
                if start < end:
                    busy.append((start, end))
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(502, "Calendar availability is incomplete; no availability can be confirmed") from exc
    merged = []
    for start, end in sorted(busy):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    free = []
    cursor = payload.start
    for start, end in merged + [(payload.end, payload.end)]:
        if start - cursor >= timedelta(minutes=payload.duration_minutes):
            free.append((cursor, start))
        cursor = max(cursor, end)
    def periods(values):
        return [{"start": start.isoformat(), "end": end.isoformat()} for start, end in values]
    return {"checked_at": datetime.now(timezone.utc).isoformat(),
            "calendar_count": len(calendars), "start": payload.start.isoformat(),
            "end": payload.end.isoformat(), "duration_minutes": payload.duration_minutes,
            "busy": periods(merged), "available": periods(free[:20]),
            "more_available": len(free) > 20}


def query_availability(user_id, payload):
    """availability() for an account; every failure is an HTTPException."""
    try:
        return availability(calendar_service(user_id), payload)
    except RefreshError as exc:
        raise HTTPException(403, "Sign in with Google again to reconnect Calendar") from exc
    except HttpError as exc:
        if exc.resp.status in (401, 403):
            raise HTTPException(403, "Allow Calendar permissions and enable Google Calendar API for this app") from exc
        raise HTTPException(502, "Google Calendar is unavailable; try again") from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, "Unable to check calendar availability") from exc


@router.post("/availability")
def check_availability(payload: AvailabilityRequest, request: Request,
                       user_id: str = Depends(current_user)):
    require_csrf(request)
    return query_availability(user_id, payload)
