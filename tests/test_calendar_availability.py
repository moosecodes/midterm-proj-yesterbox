"""Offline calendar access, interval and failure-boundary tests."""
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from api import calendar_availability as calendar


def window(**kwargs):
    return calendar.AvailabilityRequest(**{
        "start": "2026-11-16T09:00:00-06:00", "end": "2026-11-16T12:00:00-06:00",
        "duration_minutes": 30, **kwargs,
    })


def service(calendars=None, periods=None):
    mock = MagicMock()
    mock.calendarList.return_value.list.return_value.execute.return_value = {
        "items": calendars if calendars is not None else [
            {"id": "personal", "accessRole": "owner"},
            {"id": "work", "accessRole": "owner"},
            {"id": "shared", "accessRole": "reader"},
        ],
    }
    mock.freebusy.return_value.query.return_value.execute.return_value = {"calendars": periods or {
        "personal": {"busy": [{"start": "2026-11-16T15:30:00Z", "end": "2026-11-16T16:30:00Z"}]},
        "work": {"busy": [{"start": "2026-11-16T16:00:00Z", "end": "2026-11-16T17:00:00Z"}]},
    }}
    return mock


def test_merges_owned_calendars_across_timezones_and_filters_duration():
    mock = service()
    result = calendar.availability(mock, window())
    assert result['calendar_count'] == 2
    assert len(result['busy']) == 1
    assert result['available'] == [
        {'start': '2026-11-16T09:00:00-06:00', 'end': '2026-11-16T15:30:00+00:00'},
        {'start': '2026-11-16T17:00:00+00:00', 'end': '2026-11-16T12:00:00-06:00'},
    ]
    body = mock.freebusy.return_value.query.call_args.kwargs['body']
    assert body['items'] == [{'id': 'personal'}, {'id': 'work'}]
    result = calendar.availability(mock, window(duration_minutes=60))
    assert len(result['available']) == 1


@pytest.mark.parametrize('periods', [
    {'personal': {'busy': []}},
    {'personal': {'busy': []}, 'work': {'errors': [{'reason': 'internalError'}]}},
    {'personal': {'busy': []}, 'work': {'busy': [{'start': 'bad', 'end': 'bad'}]}},
])
def test_incomplete_response_never_claims_available(periods):
    with pytest.raises(HTTPException) as exc:
        calendar.availability(service(periods=periods), window())
    assert exc.value.status_code == 502


def test_empty_calendar_list_is_unknown_not_free():
    with pytest.raises(HTTPException) as exc:
        calendar.availability(service(calendars=[]), window())
    assert exc.value.status_code == 409


def test_pagination_and_hidden_owned_calendars():
    mock = service()
    mock.calendarList.return_value.list.return_value.execute.side_effect = [
        {'items': [{'id': 'personal', 'accessRole': 'owner'}], 'nextPageToken': 'next'},
        {'items': [{'id': 'work', 'accessRole': 'owner', 'hidden': True}]},
    ]
    assert calendar.availability(mock, window())['calendar_count'] == 2
    assert mock.calendarList.return_value.list.call_args.kwargs['pageToken'] == 'next'
    assert mock.calendarList.return_value.list.call_args.kwargs['showHidden'] is True


@pytest.mark.parametrize('values', [
    {'start': '2026-11-16T09:00:00'}, {'end': '2026-11-15T09:00:00Z'},
    {'end': '2026-12-30T09:00:00Z'}, {'duration_minutes': 0}, {'duration_minutes': 480},
])
def test_rejects_invalid_windows(values):
    with pytest.raises(ValidationError):
        window(**values)


def test_more_than_fifty_calendars_fails_instead_of_partial_results():
    with pytest.raises(HTTPException) as exc:
        calendar.availability(service(calendars=[{'id': str(i), 'accessRole': 'owner'} for i in range(51)]), window())
    assert exc.value.status_code == 422


def test_old_credentials_require_reconsent(monkeypatch):
    monkeypatch.setattr(calendar, 'load_credentials', lambda user: '{"scopes": []}')
    with pytest.raises(HTTPException) as exc:
        calendar.calendar_service('account-a')
    assert exc.value.status_code == 403


def test_route_requires_session_csrf_and_uses_only_session_identity(monkeypatch):
    app = FastAPI()
    app.include_router(calendar.router)
    client = TestClient(app)
    data = {'start': '2026-11-16T09:00:00-06:00', 'end': '2026-11-16T12:00:00-06:00'}
    assert client.post('/api/v2/calendar/availability', json=data).status_code == 401
    app.dependency_overrides[calendar.current_user] = lambda: 'account-a'
    def reject(request):
        raise HTTPException(403, 'CSRF required')
    monkeypatch.setattr(calendar, 'require_csrf', reject)
    assert client.post('/api/v2/calendar/availability', json=data).status_code == 403
    monkeypatch.setattr(calendar, 'require_csrf', lambda request: None)
    seen = []
    def scoped_service(user_id):
        seen.append(user_id)
        return service()
    monkeypatch.setattr(calendar, 'calendar_service', scoped_service)
    response = client.post('/api/v2/calendar/availability?user_id=account-b', json={**data, 'user_id': 'account-b'})
    assert response.status_code == 200
    assert seen == ['account-a']
