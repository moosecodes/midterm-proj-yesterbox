"""Offline, read-only local Yesterbox configuration diagnostics.

Usage: python tools/check_local_setup.py [--role api|worker|all]
Never prints secrets, OAuth payloads, user IDs, or email content.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent


def check(role: str = "all", env_path: Path | None = None) -> int:
    env_path = env_path or ROOT / ".env"
    errors: list[str] = []
    warnings: list[str] = []

    if not env_path.is_file():
        print("FAIL: Local .env file not found. Create it outside version control.")
        return 1
    try:
        from dotenv import load_dotenv
    except ImportError:
        print("FAIL: python-dotenv missing. Install the project's Python requirements.")
        return 1
    # Override exported values to prevent iTerm/VS Code shells using stale keys.
    load_dotenv(dotenv_path=env_path, override=True)
    print(f"Config: {env_path.name} (file values take precedence over shell values)")

    def required(name: str, minimum: int = 1) -> str:
        val = os.getenv(name, "")
        if len(val) < minimum:
            errors.append(f"{name}: missing or shorter than {minimum} characters")
        return val

    if os.getenv("YESTERBOX_MULTIUSER") != "1":
        errors.append("YESTERBOX_MULTIUSER: set to 1 for browser OAuth + tenant worker")
    if os.getenv("YESTERBOX_ENV") == "production":
        errors.append("YESTERBOX_ENV=production: do not use local startup scripts with production configuration")
    secret = required("YESTERBOX_SESSION_SECRET", 32)
    salt = os.getenv("YESTERBOX_AUDIT_SALT") or secret
    if len(salt) < 32:
        errors.append("YESTERBOX_AUDIT_SALT / session secret: needs 32+ characters")
    key = required("YESTERBOX_TOKEN_ENCRYPTION_KEY")
    try:
        from cryptography.fernet import Fernet
        cipher = Fernet(key.encode("ascii")) if key else None
    except (ImportError, ValueError, TypeError, UnicodeError):
        cipher = None
        errors.append("YESTERBOX_TOKEN_ENCRYPTION_KEY: invalid Fernet key or cryptography missing")
    required("OPENAI_API_KEY")
    for module in ("fastapi", "googleapiclient", "openai"):
        try:
            __import__(module)
        except ImportError:
            errors.append(f"Dependency missing: {module}")

    def url_check(name: str, default: str, expected_port: int | None = None) -> None:
        value = os.getenv(name, default)
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            errors.append(f"{name}: invalid URL")
        elif expected_port and (parsed.hostname not in ("localhost", "127.0.0.1") or parsed.port != expected_port):
            warnings.append(f"{name}: differs from expected local localhost:{expected_port} setup")

    url_check("YESTERBOX_FRONTEND_ORIGIN", "http://127.0.0.1:5173", 5173)
    url_check("YESTERBOX_FRONTEND_URL", "http://127.0.0.1:5173/", 5173)
    url_check("YESTERBOX_GOOGLE_REDIRECT_URI", "http://127.0.0.1:8000/auth/callback", 8000)
    client = Path(os.getenv("YESTERBOX_GOOGLE_WEB_CLIENT_FILE", "credentials-web.json"))
    if not client.is_absolute():
        client = ROOT / client
    if not client.is_file():
        errors.append("Google OAuth web client JSON file not found")
    else:
        try:
            config = json.loads(client.read_text())
            if "web" not in config:
                errors.append("Google OAuth file must contain web client configuration")
        except (OSError, ValueError):
            errors.append("Google OAuth client JSON cannot be parsed")

    db_path = Path(os.getenv("YESTERBOX_ACCOUNTS_DB") or ROOT / ".yesterbox_cache" / "accounts.sqlite3")
    if not db_path.is_absolute():
        db_path = ROOT / db_path
    if db_path.is_symlink():
        errors.append("Accounts database is a symlink; refusing to inspect")
    elif not db_path.exists():
        warnings.append("Accounts database absent; it will be created on first authenticated login")
    elif not cipher:
        warnings.append("Credential decryption skipped because encryption key is invalid")
    else:
        try:
            with sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True, timeout=2) as con:
                blobs = con.execute("SELECT encrypted_json FROM google_credentials").fetchall()
            passed = 0
            for (blob,) in blobs:
                try:
                    cipher.decrypt(blob)
                    passed += 1
                except Exception:
                    pass
            print(f"Google credentials: {passed}/{len(blobs)} records decryptable")
            if blobs and passed < len(blobs):
                errors.append("One or more stored Google credentials cannot be decrypted; restore original key or recover account safely")
            if not blobs:
                warnings.append("No connected Google credentials yet; complete browser OAuth before assessments")
        except (sqlite3.Error, OSError):
            errors.append("Accounts database cannot be read safely")

    if role in ("worker", "all"):
        job_path = Path(os.getenv("YESTERBOX_JOBS_DB") or ROOT / ".yesterbox_cache" / "api_jobs.sqlite3")
        if not job_path.is_absolute():
            job_path = ROOT / job_path
        if job_path.is_symlink():
            errors.append("Jobs database is a symlink")
        elif not job_path.exists():
            warnings.append("Jobs database absent; it will be created when an assessment is queued")

    for warning in warnings:
        print(f"WARN: {warning}")
    for error in errors:
        print(f"FAIL: {error}")
    if errors:
        print(f"Preflight FAILED ({len(errors)} issue(s)); server/worker will not start")
        return 1
    print("Preflight PASSED (offline checks only; network/API access not verified)")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=("api", "worker", "all"), default="all")
    args = parser.parse_args()
    raise SystemExit(check(args.role))


if __name__ == "__main__":
    main()
