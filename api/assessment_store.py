"""Per-account cache of validated email assessments for multi-user mode.

Rows live in the jobs database next to the job results that already hold the
same assessments, carry the authenticated internal owner ID, and are removed
on Google disconnect and account deletion. Email bodies are never stored:
the key is a hash and the payload is the validated assessment JSON only.

The legacy assessment_cache.AssessmentCache has no owner column and is never
used in multi-user mode; this store replaces it there.
"""
import json
import time

from api import jobs
from api.account_store import account_write_scope

RETENTION_SECONDS = 14 * 86400


def _require_owner(owner_id):
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError('Account owner required')
    return owner_id


class OwnerAssessmentCache:
    """Same get/put/close interface as the legacy cache, scoped to one owner."""

    def __init__(self, owner_id, mailbox, *, model=None, day=None):
        from assessment_cache import LOCAL_TZ
        from datetime import datetime

        self.owner_id = _require_owner(owner_id)
        self.mailbox = mailbox
        if model is None:
            from yesterbox_model import configured_model
            model = configured_model()
        self.model = model
        self.day = day or datetime.now(LOCAL_TZ).date().isoformat()
        # Keys include the local date, so older rows can never be read again.
        with account_write_scope(self.owner_id):
            with jobs._db() as con:
                con.execute(
                    'DELETE FROM assessment_cache WHERE owner_id=? AND created_utc<?',
                    (self.owner_id, int(time.time()) - RETENTION_SECONDS))

    def _key(self, message_id, row):
        from assessment_cache import assessment_cache_key
        return assessment_cache_key(message_id, row, self.mailbox, self.model, day=self.day)

    def get(self, message_id, row):
        from email_assessment import validate_assessment
        key = self._key(message_id, row)
        with jobs._db() as con:
            found = con.execute(
                'SELECT payload FROM assessment_cache WHERE owner_id=? AND cache_key=?',
                (self.owner_id, key)).fetchone()
        if found is None:
            return None
        try:
            return validate_assessment(json.loads(found['payload']))
        except (ValueError, TypeError):
            # A stored value that no longer validates is discarded, not trusted.
            with account_write_scope(self.owner_id):
                with jobs._db() as con:
                    con.execute(
                        'DELETE FROM assessment_cache WHERE owner_id=? AND cache_key=?',
                        (self.owner_id, key))
            return None

    def put(self, message_id, row, assessment):
        from email_assessment import validate_assessment
        payload = json.dumps(validate_assessment(assessment), ensure_ascii=False, sort_keys=True)
        # The account scope refuses writes for accounts that are being deleted.
        with account_write_scope(self.owner_id) as accounts:
            # A job that was already running when Google was disconnected must
            # not repopulate the cache that disconnect just cleared.
            if accounts.execute('SELECT 1 FROM google_credentials WHERE user_id=?',
                                (self.owner_id,)).fetchone() is None:
                return False
            with jobs._db() as con:
                con.execute(
                    'INSERT OR REPLACE INTO assessment_cache '
                    '(owner_id,cache_key,payload,created_utc) VALUES (?,?,?,?)',
                    (self.owner_id, self._key(message_id, row), payload, int(time.time())))
        return True

    def close(self):
        """Connections are per call; kept for interface parity with the legacy cache."""


def clear_owner(owner_id) -> int:
    """Remove every cached assessment for one account. Returns rows removed."""
    owner = _require_owner(owner_id)
    with jobs._db() as con:
        return con.execute('DELETE FROM assessment_cache WHERE owner_id=?', (owner,)).rowcount


def count_owner(owner_id) -> int:
    owner = _require_owner(owner_id)
    with jobs._db() as con:
        return con.execute(
            'SELECT COUNT(*) FROM assessment_cache WHERE owner_id=?', (owner,)).fetchone()[0]
