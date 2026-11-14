"""Private, local SQLite cache for *validated* Yesterbox email assessments.

Only the AI assessment is stored (not the email body or OAuth credentials).
The key includes a hash of the relevant Gmail message content, mailbox,
model, prompt-version, and local date to avoid stale/reused assessments.
"""

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
import sqlite3
import time
from zoneinfo import ZoneInfo

from email_assessment import validate_assessment


# Bump whenever the prompt or the text shown to the model changes.
CACHE_VERSION = "unified-assessment-prompt-2026-11-12-v3"
DEFAULT_PATH = Path(__file__).resolve().parent / ".yesterbox_cache" / "assessments.sqlite3"
LOCAL_TZ = ZoneInfo("America/Chicago")


def assessment_cache_key(message_id, row, mailbox, model, *, day=None, version=CACHE_VERSION):
    """Hash the relevant inputs; the database never stores raw email text."""
    if day is None:
        day = datetime.now(LOCAL_TZ).date().isoformat()
    else:
        day = str(day)
    values = {
        "mailbox": str(mailbox).lower().strip(),
        "message_id": str(message_id),
        "model": str(model),
        "prompt_version": version,
        "local_date": day,
        "sender": str(row.get("sender", "")),
        "recipient": str(row.get("main_recipient", "")),
        "subject": str(row.get("subject", "")),
        "body": str(row.get("body", "")),
        "date_received": str(row.get("date_received", "")),
        "thread_id": str(row.get("gmail_thread_id", "")),
    }
    canonical = json.dumps(values, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class AssessmentCache:
    """SQLite backed, validated cache. Instantiate once per run; close afterward."""

    def __init__(self, mailbox, path=DEFAULT_PATH, *, day=None, model=None):
        self.mailbox = mailbox
        self.day = day or datetime.now(LOCAL_TZ).date().isoformat()
        if model is None:
            from yesterbox_model import configured_model
            model = configured_model()
        self.model = model
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Tighten permissions on a pre-existing cache directory too.
        if os.name == "posix":
            self.path.parent.chmod(0o700)
        self.db = sqlite3.connect(str(self.path), timeout=5)
        try:
            if os.name == "posix":
                self.path.chmod(0o600)
            with self.db:
                self.db.execute("""CREATE TABLE IF NOT EXISTS assessments (
                    cache_key TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    created_utc INTEGER NOT NULL
                )""")
                # Old per-day records are not useful indefinitely.
                self.db.execute(
                    "DELETE FROM assessments WHERE created_utc < ?",
                    (int(time.time()) - 14 * 86400,),
                )
        except Exception:
            self.db.close()
            raise

    def _key(self, message_id, row):
        return assessment_cache_key(
            message_id, row, self.mailbox, self.model, day=self.day,
        )

    def get(self, message_id, row):
        key = self._key(message_id, row)
        found = self.db.execute(
            "SELECT payload FROM assessments WHERE cache_key = ?", (key,)
        ).fetchone()
        if found is None:
            return None
        try:
            return validate_assessment(json.loads(found[0]))
        except (ValueError, TypeError, json.JSONDecodeError):
            with self.db:
                self.db.execute("DELETE FROM assessments WHERE cache_key = ?", (key,))
            return None

    def put(self, message_id, row, assessment):
        valid = validate_assessment(assessment)
        payload = json.dumps(valid, ensure_ascii=False, sort_keys=True)
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO assessments (cache_key, payload, created_utc) "
                "VALUES (?, ?, ?)",
                (self._key(message_id, row), payload, int(time.time())),
            )

    def close(self):
        self.db.close()
