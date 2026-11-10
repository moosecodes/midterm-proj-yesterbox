"""Account-scoped OpenAI token usage ledger. Stores no messages, prompts, or responses.

Only records SDK-reported usage inside an explicit account ownership scope.
Optional price rates are supplied by operator for the model being called.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import os
import re
from pathlib import Path
import sqlite3
from uuid import uuid4

_SCOPE = ContextVar('yesterbox_usage_scope', default=None)
_DB_DEFAULT = Path(__file__).resolve().parent.parent / '.yesterbox_cache' / 'openai_usage.sqlite3'

@contextmanager
def usage_scope(owner_id, *, operation, job_id=None):
    """Tag only calls made for a verified logged-in/queued account."""
    allowed = {'assessment', 'draft_preview'}
    if operation not in allowed:
        raise ValueError('Unknown usage operation')
    value = (str(owner_id), operation, str(job_id) if job_id else None) if owner_id else None
    token = _SCOPE.set(value)
    try:
        yield
    finally:
        _SCOPE.reset(token)


def _db():
    path = Path(os.getenv('YESTERBOX_USAGE_DB', str(_DB_DEFAULT)))
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=20)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA busy_timeout=20000')
    con.execute('''CREATE TABLE IF NOT EXISTS openai_usage (
        id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, operation TEXT NOT NULL,
        job_id TEXT, model TEXT NOT NULL, recorded_at TEXT NOT NULL,
        prompt_tokens INTEGER NOT NULL, completion_tokens INTEGER NOT NULL,
        estimated_usd TEXT
    )''')
    con.execute('CREATE INDEX IF NOT EXISTS idx_usage_owner ON openai_usage (owner_id, recorded_at)')
    con.commit()
    return con


def _price(name):
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return value if value.is_finite() and value >= 0 else None


def _usage_field(usage, key):
    return usage.get(key) if isinstance(usage, dict) else getattr(usage, key, None)


def _matches_priced_model(configured, reported):
    """Accept a dated snapshot only for the explicitly priced model alias.

    Do not use loose startswith matching: a different model family may have
    a different rate even when its name starts with the same text.
    """
    if not configured or not reported:
        return False
    if configured == reported:
        return True
    # Only this known alias has a validated versioned provider naming pattern.
    if configured == 'gpt-4o-mini':
        return re.fullmatch(r'gpt-4o-mini-\d{4}-\d{2}-\d{2}', reported) is not None
    return False


def record_response(response):
    """Best-effort metric only; never block the email workflow on telemetry errors.

    IMPORTANT: Invoke once per actual completion; do not replay responses.
    """
    scope = _SCOPE.get()
    if scope is None:
        return False
    try:
        usage = getattr(response, 'usage', None)
        if usage is None:
            return False
        incoming = _usage_field(usage, 'prompt_tokens')
        outgoing = _usage_field(usage, 'completion_tokens')
        if type(incoming) is not int or type(outgoing) is not int or incoming < 0 or outgoing < 0:
            return False
        model = str(getattr(response, 'model', '') or 'unknown')[:128]
        # Optional operator supplied price *for this model*. If the reported
        # model does not match, record tokens but leave price unavailable.
        priced_model = os.getenv('YESTERBOX_PRICED_MODEL', '')
        pin = _price('YESTERBOX_PRICE_INPUT_PER_1M_USD')
        pout = _price('YESTERBOX_PRICE_OUTPUT_PER_1M_USD')
        cost = None
        if _matches_priced_model(priced_model, model) and pin is not None and pout is not None:
            cost = str((Decimal(incoming) * pin + Decimal(outgoing) * pout) / Decimal(1_000_000))
        owner, operation, job = scope
        from api.account_store import account_write_scope
        with account_write_scope(owner):
            with _db() as con:
                con.execute('''INSERT INTO openai_usage
                (id,owner_id,operation,job_id,model,recorded_at,prompt_tokens,completion_tokens,estimated_usd)
                VALUES (?,?,?,?,?,?,?,?,?)''', (
                    str(uuid4()), owner, operation, job, model,
                    datetime.now(timezone.utc).isoformat(), incoming, outgoing, cost,
                ))
        return True
    except Exception:
        # Avoid raw exceptions that might carry provider metadata.
        return False


def summarize_owner(owner_id):
    """Return aggregate-only counts. No event IDs, email contents, or tokens."""
    with _db() as con:
        rows = con.execute('''SELECT operation, model, COUNT(*) AS calls,
            SUM(prompt_tokens) AS prompt_tokens, SUM(completion_tokens) AS completion_tokens,
            COUNT(estimated_usd) AS priced_calls, SUM(CAST(estimated_usd AS REAL)) AS cost
            FROM openai_usage WHERE owner_id=? GROUP BY operation, model ORDER BY operation, model''',
            (owner_id,)).fetchall()
    details = [dict(r) for r in rows]
    calls = sum(r['calls'] for r in details)
    priced = sum(r['priced_calls'] for r in details)
    return {
        'status': 'tracked' if calls else 'no_recorded_calls',
        'scope': 'instrumented_calls_only',
        'calls': calls,
        'prompt_tokens': sum(r['prompt_tokens'] for r in details),
        'completion_tokens': sum(r['completion_tokens'] for r in details),
        'priced_calls': priced,
        'estimated_usd': round(sum(r['cost'] or 0 for r in details), 6) if priced else None,
        'fully_priced': calls > 0 and calls == priced,
        'by_operation': [{
            'operation': r['operation'], 'model': r['model'], 'calls': r['calls'],
            'prompt_tokens': r['prompt_tokens'], 'completion_tokens': r['completion_tokens'],
            'priced_calls': r['priced_calls'],
            'estimated_usd': round(r['cost'], 6) if r['priced_calls'] else None,
        } for r in details],
    }
