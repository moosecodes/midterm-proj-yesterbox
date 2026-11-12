#!/usr/bin/env python3
"""Backfill *estimated* OpenAI usage costs, without changing tokens or model IDs.

Offline. Dry-run by default. Run from the repository root, with workers/API stopped
when using --apply. Refuses unknown models or invalid token counts.
"""
import argparse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
import os
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from yesterbox_model import configured_model, matches_model  # noqa: E402


def priced_model():
    """The model the configured prices describe (shell overrides .env)."""
    try:
        from dotenv import dotenv_values
        file_values = dotenv_values('.env')
    except ImportError:
        file_values = {}
    merged = {**file_values, **os.environ}
    return (merged.get('YESTERBOX_PRICED_MODEL') or '').strip() or configured_model(merged)


def positive_decimal(raw, label):
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        raise ValueError(f'{label} is missing or invalid') from None
    if not value.is_finite() or value <= 0:
        raise ValueError(f'{label} must be positive and finite')
    return value


def rates():
    # Load pricing from .env if present; shell overrides file (unlike launchers).
    try:
        from dotenv import dotenv_values
    except ImportError:
        raise ValueError('python-dotenv required; activate the project Python environment') from None
    file_values = dotenv_values('.env')
    def get(name):
        return os.environ.get(name) or file_values.get(name)
    pin = positive_decimal(get('YESTERBOX_PRICE_INPUT_PER_1M_USD'), 'Input price')
    pout = positive_decimal(get('YESTERBOX_PRICE_OUTPUT_PER_1M_USD'), 'Output price')
    return pin, pout


def prepare_rows(db, pin, pout, model_name=None):
    model_name = model_name or priced_model()
    cols = {r[1] for r in db.execute('PRAGMA table_info(openai_usage)')}
    needed = {'id','owner_id','model','recorded_at','prompt_tokens','completion_tokens','estimated_usd'}
    if not needed.issubset(cols):
        raise ValueError('Expected openai_usage schema not found')
    rows = db.execute('''SELECT id, model, prompt_tokens, completion_tokens
                         FROM openai_usage WHERE estimated_usd IS NULL''').fetchall()
    updates = []
    for id_, model, input_tokens, output_tokens in rows:
        if not matches_model(model_name, str(model)):
            # The configured prices are for one model only; never apply them to another.
            raise ValueError(f'Unpriced usage is for {model!r}, but prices are configured for {model_name!r}; refusing migration')
        if not isinstance(input_tokens, int) or isinstance(input_tokens, bool) or input_tokens < 0 or not isinstance(output_tokens, int) or output_tokens < 0:
            raise ValueError('Invalid token totals found; refusing migration')
        amount = (Decimal(input_tokens) * pin + Decimal(output_tokens) * pout) / Decimal(1_000_000)
        updates.append((str(amount), id_))
    return updates


def migrate(path, pin, pout, apply=False):
    if not path.is_file():
        raise ValueError(f'Database does not exist: {path}')
    uri = path.resolve().as_uri() + '?mode=ro'
    with sqlite3.connect(uri, uri=True) as reader:
        updates = prepare_rows(reader, pin, pout)
    print(f'Unpriced records: {len(updates)}')
    print(f'Input price per million: ${pin}; output price per million: ${pout}')
    print(f'Aggregate estimated backfill: ${sum((Decimal(v) for v,_ in updates), Decimal(0))}')
    print('These are estimates, NOT OpenAI invoices or actual charges.')
    if not apply:
        print('DRY RUN: no changes made. Stop API and worker, then rerun with --apply.')
        return
    if not updates:
        print('No updates needed.')
        return
    backup = path.with_name(path.name + '.before-price-backfill-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '.sqlite3')
    if backup.exists():
        raise ValueError('Backup filename collision; rerun after a second')
    with sqlite3.connect(path) as source, sqlite3.connect(backup) as target:
        source.backup(target)
    backup.chmod(0o600)
    print(f'Backup created: {backup}')
    with sqlite3.connect(path, timeout=20, isolation_level=None) as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            current = prepare_rows(db, pin, pout)
            if current != updates:
                raise ValueError('Usage changed since dry-run; no rows modified. Backup retained.')
            for amount, id_ in updates:
                result = db.execute('UPDATE openai_usage SET estimated_usd=? WHERE id=? AND estimated_usd IS NULL', (amount, id_))
                if result.rowcount != 1:
                    raise ValueError('Unexpected concurrent change; no rows modified')
            db.execute('COMMIT')
        except BaseException:
            db.execute('ROLLBACK')
            raise
    print(f'UPDATED {len(updates)} records; token counts and model IDs preserved.')
    print('Reconcile any existing ai_budget_reservations separately; this tool does not touch them.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, help='Usage DB path (default from project api.usage)')
    parser.add_argument('--apply', action='store_true', help='Back up the DB and write calculated estimates')
    args = parser.parse_args()
    try:
        if args.db:
            path = args.db
        else:
            from api import usage
            path = Path(os.environ.get('YESTERBOX_USAGE_DB', str(usage._DB_DEFAULT)))
        pin, pout = rates()
        migrate(path, pin, pout, apply=args.apply)
    except (ValueError, sqlite3.Error, OSError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
