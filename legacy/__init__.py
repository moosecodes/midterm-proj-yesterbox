"""Single-user and tooling code kept for local use.

The multi-user web app signs people in through api/web_auth.py and does not
depend on this folder for that. gmail_auth is only the desktop OAuth flow and
the fallback for the API-key routes; check_for_sending_code is the no-send guard.
"""
