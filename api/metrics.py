"""Read-only, account-scoped operational metrics from existing Yesterbox jobs.

No email content, result bodies, tokens, or raw exception messages are returned.
Durations measure enqueue -> completion (not model execution time).
"""
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import math
from fastapi import APIRouter, Depends, HTTPException
from api.tenant import current_user
from api.jobs import _db

router = APIRouter(prefix='/api/v2', tags=['observability'])
MAX_SCAN = 1000
# Every fixed code the worker, queue or disconnect flow can store. Anything
# else is reported as "other" rather than echoed from the database.
SAFE_ERROR_CODES = frozenset({
    'assessment_failed', 'worker_interrupted', 'retry_exhausted', 'temporary_failure',
    'google_not_connected', 'google_connection_invalid', 'google_credentials_unavailable',
    'google_authorization_expired', 'google_access_denied', 'google_permissions_missing',
    'google_disconnected',
    'ai_budget_exceeded', 'ai_budget_unavailable',
})

def _dt(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, AttributeError):
        return None

def _percentile(values, fraction):
    if not values:
        return None
    sorted_values = sorted(values)
    index = math.ceil(len(sorted_values) * fraction) - 1
    return round(sorted_values[max(0, index)], 2)

def summarize_jobs(rows, *, now=None):
    """Return bounded, content-free metrics. Accepts dicts or sqlite3.Row objects."""
    now = now or datetime.now(timezone.utc)
    items = [dict(row) for row in rows]
    counts = Counter(row['status'] for row in items)
    final = [row for row in items if row['status'] in ('completed', 'failed')]
    durations = []
    errors = Counter()
    assessed = 0
    failed_assessments = 0
    for row in items:
        if row['status'] == 'failed' and row.get('error_code'):
            # Only known, safe internal codes; do not echo arbitrary DB error strings.
            known = SAFE_ERROR_CODES
            code = row['error_code'] if row['error_code'] in known else 'other'
            errors[code] += 1
        if row['status'] == 'completed':
            start, end = _dt(row.get('created_at')), _dt(row.get('updated_at'))
            if start and end and end >= start:
                durations.append((end - start).total_seconds())
            try:
                result = json.loads(row['result_json'] or '{}')
                if isinstance(result, dict):
                    assessed += max(0, int(result.get('assessed') or 0))
                    failed_assessments += max(0, int(result.get('failed') or 0))
            except (ValueError, TypeError, json.JSONDecodeError):
                pass
    last_day = now - timedelta(hours=24)
    recent = [row for row in items if (_dt(row.get('created_at')) or datetime.min.replace(tzinfo=timezone.utc)) >= last_day]
    n = len(final)
    return {
        'sample_size': len(items), 'sample_limit': MAX_SCAN, 'sample_truncated': len(items) >= MAX_SCAN,
        'status_counts': {key: counts.get(key, 0) for key in ('queued', 'running', 'completed', 'failed')},
        'terminal_jobs': n, 'failure_rate': round(counts['failed'] / n, 4) if n else None,
        'last_24h_jobs': len(recent),
        'last_24h_failed': sum(row['status'] == 'failed' for row in recent),
        'retrying_or_retried': sum(int(row.get('attempts') or 0) > 1 for row in items),
        'total_assessed_messages': assessed, 'total_failed_messages': failed_assessments,
        'end_to_end_seconds': {'p50': _percentile(durations, .50), 'p95': _percentile(durations, .95), 'count': len(durations)},
        'safe_error_codes': dict(errors),
        'token_usage': {'status': 'no_recorded_calls', 'scope': 'instrumented_calls_only', 'calls': 0, 'prompt_tokens': 0, 'completion_tokens': 0, 'priced_calls': 0, 'estimated_usd': None, 'fully_priced': False, 'by_operation': []},
    }

@router.get('/metrics')
def metrics(user_id: str = Depends(current_user)):
    if not user_id:
        raise HTTPException(401, 'Not authenticated')
    with _db() as db:
        rows = db.execute('''SELECT status, attempts, error_code, created_at, updated_at, result_json
            FROM jobs WHERE owner_id=? ORDER BY created_at DESC, id DESC LIMIT ?''',
            (user_id, MAX_SCAN)).fetchall()
    from api.usage import summarize_owner
    report = summarize_jobs(rows)
    report["token_usage"] = summarize_owner(user_id)
    return report

def install_metrics(app):
    app.include_router(router)
