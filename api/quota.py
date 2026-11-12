"""Fail-closed per-tenant budgets for instrumented OpenAI calls.

The configured prices and usage records are estimates, not provider billing.
Never stores prompts, message content, API credentials, or responses.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4
import os
import sqlite3

from api import usage


class BudgetExceeded(RuntimeError):
    code = 'ai_budget_exceeded'


class BudgetConfigurationError(RuntimeError):
    code = 'ai_budget_unavailable'


def _amount(name):
    raw = os.environ.get(name, '')
    try:
        result = Decimal(raw)
    except (InvalidOperation, ValueError):
        raise BudgetConfigurationError('AI budget configuration unavailable') from None
    if not result.is_finite() or result <= 0:
        raise BudgetConfigurationError('AI budget configuration unavailable')
    return result


def _settings(model):
    env_names = ('YESTERBOX_AI_DAILY_USD', 'YESTERBOX_AI_MONTHLY_USD')
    if not any(name in os.environ for name in env_names):
        if os.getenv('YESTERBOX_AI_QUOTAS_REQUIRED') == '1':
            raise BudgetConfigurationError('AI spending limits are required but not configured')
        return None
    daily, monthly = (_amount(name) for name in env_names)
    if daily > monthly or os.getenv('YESTERBOX_PRICED_MODEL') != model:
        raise BudgetConfigurationError('AI budget configuration unavailable')
    pin = _amount('YESTERBOX_PRICE_INPUT_PER_1M_USD')
    pout = _amount('YESTERBOX_PRICE_OUTPUT_PER_1M_USD')
    return daily, monthly, pin, pout


def _init(db):
    db.execute('''CREATE TABLE IF NOT EXISTS ai_budget_reservations (
        id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, created_at TEXT NOT NULL,
        reserved_usd TEXT NOT NULL, state TEXT NOT NULL
            CHECK(state IN ('reserved','unknown'))
    )''')
    db.execute('CREATE INDEX IF NOT EXISTS idx_budget_owner_time ON ai_budget_reservations (owner_id, created_at)')


def _reserve(owner_id, cost, daily, monthly):
    from api.account_store import account_write_scope
    with account_write_scope(owner_id):
        return _reserve_locked(owner_id, cost, daily, monthly)


def _reserve_locked(owner_id, cost, daily, monthly):
    path = Path(os.getenv('YESTERBOX_USAGE_DB', str(usage._DB_DEFAULT)))
    path.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    today = now.strftime('%Y-%m-%d')
    month = now.strftime('%Y-%m')
    ident = str(uuid4())
    usage._db().close()  # Initialize historical usage schema before write lock.
    with sqlite3.connect(path, timeout=20, isolation_level=None) as db:
        db.execute('PRAGMA busy_timeout=20000')
        db.execute('BEGIN IMMEDIATE')
        try:
            _init(db)
            db.execute('''CREATE TABLE IF NOT EXISTS openai_usage (
                id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, operation TEXT NOT NULL,
                job_id TEXT, model TEXT NOT NULL, recorded_at TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL, completion_tokens INTEGER NOT NULL,
                estimated_usd TEXT)''')
            rows = db.execute('''SELECT recorded_at, estimated_usd FROM openai_usage
                WHERE owner_id=? AND recorded_at>=?''', (owner_id, month)).fetchall()
            if any(r[1] is None for r in rows):
                raise BudgetConfigurationError('Unpriced AI usage prevents budget validation')
            spent_day = sum((Decimal(r[1]) for r in rows if r[0].startswith(today)), Decimal(0))
            spent_month = sum((Decimal(r[1]) for r in rows), Decimal(0))
            pending = db.execute('''SELECT created_at,reserved_usd FROM ai_budget_reservations
                WHERE owner_id=? AND created_at>=?''', (owner_id, month)).fetchall()
            held_day = sum((Decimal(r[1]) for r in pending if r[0].startswith(today)), Decimal(0))
            held_month = sum((Decimal(r[1]) for r in pending), Decimal(0))
            if spent_day + held_day + cost > daily or spent_month + held_month + cost > monthly:
                raise BudgetExceeded('AI spending limit reached')
            db.execute('INSERT INTO ai_budget_reservations VALUES(?,?,?,?,?)',
                       (ident, owner_id, now.isoformat(), str(cost), 'reserved'))
            db.execute('COMMIT')
        except BaseException:
            db.execute('ROLLBACK')
            raise
    return ident


def _finish(ident, *, confirmed):
    path = Path(os.getenv('YESTERBOX_USAGE_DB', str(usage._DB_DEFAULT)))
    with sqlite3.connect(path, timeout=20) as db:
        if confirmed:
            db.execute('DELETE FROM ai_budget_reservations WHERE id=?', (ident,))
        else:
            db.execute("UPDATE ai_budget_reservations SET state='unknown' WHERE id=?", (ident,))


def completion(client, *, model, messages, max_tokens, **kwargs):
    """Reserve before SDK call and record usage before releasing reservation.

    Unknown outcomes retain the full reservation until manually reconciled.
    Budget applies to tenant-scoped requests; legacy local CLI is unchanged.
    """
    if not isinstance(max_tokens, int) or not 1 <= max_tokens <= 4096:
        raise BudgetConfigurationError('Invalid model output ceiling')
    # `max_tokens` here is Yesterbox's own output ceiling (it sizes the budget
    # reservation). The parameter actually sent depends on the model family.
    from yesterbox_model import request_options
    options = request_options(
        model, max_output_tokens=max_tokens, temperature=kwargs.pop('temperature', 0))
    scope = usage._SCOPE.get()
    settings = _settings(model) if scope is not None else None
    if settings is None:
        response = client.chat.completions.create(model=model, messages=messages, **options, **kwargs)
        usage.record_response(response)
        return response
    daily, monthly, pin, pout = settings
    # UTF-8 bytes is an intentionally conservative input token bound for the
    # supported plain text messages, plus message framing overhead.
    if not isinstance(messages, list) or any(not isinstance(m.get('content'), str) for m in messages):
        raise BudgetConfigurationError('Unsupported AI message structure')
    bytes_in = sum(len(m['content'].encode('utf-8')) for m in messages)
    max_input = bytes_in + 256
    reservation = (Decimal(max_input) * pin + Decimal(max_tokens) * pout) / Decimal(1_000_000)
    ident = _reserve(scope[0], reservation, daily, monthly)
    try:
        # Disable automatic SDK retries: their costs cannot be accounted for
        # reliably if the first request succeeds remotely but times out locally.
        safe_client = client.with_options(max_retries=0)
        response = safe_client.chat.completions.create(
            model=model, messages=messages, **options, **kwargs)
    except BaseException:
        _finish(ident, confirmed=False)
        raise
    confirmed = usage.record_response(response)
    _finish(ident, confirmed=confirmed)
    return response
