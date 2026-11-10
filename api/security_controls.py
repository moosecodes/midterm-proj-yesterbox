"""Local SQLite-backed request throttling and security metadata audit.

Install via install_security_controls(app) AFTER adding existing routers/middleware.
No URLs, headers, message content, cookies, codes or tokens are persisted.
"""
from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
import sqlite3
import time

from fastapi import Request
from fastapi.responses import JSONResponse

LOG = logging.getLogger(__name__)

# Explicit stable routes only: never audit arbitrary URL paths with secrets.
RULES = {
    ("GET", "/auth/login"): (10, 300, "oauth_login"),
    ("GET", "/auth/callback"): (30, 300, "oauth_callback"),
    ("POST", "/auth/logout"): (20, 300, "logout"),
    ("POST", "/api/v2/jobs/assessments"): (12, 300, "job_create"),
    ("POST", "/api/v2/account/export"): (5, 300, "account_export"),
    ("POST", "/api/v2/account/delete"): (2, 86400, "account_delete"),
}

def _db_path() -> Path:
    return Path(os.getenv("YESTERBOX_SECURITY_DB", ".yesterbox_cache/security.sqlite3"))

def _connect():
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    con = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    if os.name == "posix":
        path.chmod(0o600)
    con.execute("PRAGMA busy_timeout=10000")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("""CREATE TABLE IF NOT EXISTS limits (
        kind TEXT NOT NULL, actor_hash TEXT NOT NULL, window INTEGER NOT NULL,
        count INTEGER NOT NULL, PRIMARY KEY(kind, actor_hash, window)
    )""")
    con.execute("""CREATE TABLE IF NOT EXISTS security_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp INTEGER NOT NULL,
        kind TEXT NOT NULL, status INTEGER NOT NULL, actor_hash TEXT NOT NULL
    )""")
    return con

def _actor(request: Request) -> str:
    # Never trust arbitrary X-Forwarded-For: use only server-trusted client IP.
    ip = request.client.host if request.client else "unknown"
    # HMAC-like keyed hash: a secret salt prevents simple enumeration of IPs.
    secret = os.getenv("YESTERBOX_AUDIT_SALT") or os.getenv("YESTERBOX_SESSION_SECRET")
    if not secret or len(secret) < 32:
        raise RuntimeError("Security audit hashing secret must be configured (32+ chars)")
    import hmac
    return hmac.new(secret.encode(), ip.encode(), hashlib.sha256).hexdigest()

def _take_slot(kind: str, actor: str, limit: int, seconds: int, now: int) -> bool:
    bucket = now // seconds
    with _connect() as con:
        con.execute("BEGIN IMMEDIATE")
        con.execute("""INSERT INTO limits(kind, actor_hash, window, count) VALUES (?, ?, ?, 1)
                    ON CONFLICT(kind, actor_hash, window) DO UPDATE SET count=count+1""",
                    (kind, actor, bucket))
        count = con.execute("SELECT count FROM limits WHERE kind=? AND actor_hash=? AND window=?",
                            (kind, actor, bucket)).fetchone()[0]
        # bounded cleanup, does not affect current window
        con.execute("DELETE FROM limits WHERE window < ?", (bucket - 12,))
    return count <= limit

def _audit(kind: str, status: int, actor: str, now: int):
    with _connect() as con:
        con.execute("INSERT INTO security_events(timestamp, kind, status, actor_hash) VALUES (?, ?, ?, ?)",
                    (now, kind, status, actor))

def install_security_controls(app):
    """Install once on a FastAPI app. Not a substitute for edge-layer limits."""
    if getattr(app.state, "security_controls_installed", False):
        return
    app.state.security_controls_installed = True

    @app.middleware("http")
    async def security_controls(request: Request, call_next):
        rule = RULES.get((request.method, request.url.path))
        if rule is None:
            return await call_next(request)
        limit, seconds, kind = rule
        now = int(time.time())
        try:
            actor = _actor(request)
            allowed = _take_slot(kind, actor, limit, seconds, now)
        except Exception:
            LOG.exception("Security controls unavailable")
            return JSONResponse({"detail": "Security controls unavailable"}, status_code=503)
        if not allowed:
            status = 429
            response = JSONResponse({"detail": "Too many requests"}, status_code=status,
                                    headers={"Retry-After": str(seconds)})
        else:
            response = await call_next(request)
            status = response.status_code
        try:
            _audit(kind, status, actor, now)
        except Exception:
            LOG.exception("Security event audit write failed")
            # The request may already have caused a side effect. Do not claim it failed.
        return response
