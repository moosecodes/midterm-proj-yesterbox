"""Shared test isolation.

Every test gets private, empty SQLite locations and a placeholder OpenAI key,
so the suite never reads or writes a developer's real .yesterbox_cache/ and
never needs real credentials. Tests that care about a specific store still
set their own path; this only replaces the defaults.
"""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# yesterbox_ai refuses to import without a key. Set before any test module is
# collected; an already-exported value is left alone, and a real key in .env
# can never be picked up because load_dotenv does not override the environment.
os.environ.setdefault("OPENAI_API_KEY", "sk-test-placeholder-not-real")

_STORES = ("JOBS", "ACCOUNTS", "USAGE", "DRAFT_LEDGER", "SESSIONS",
           "OAUTH_STATE", "SECURITY", "WORKER_STATE")


@pytest.fixture(autouse=True)
def _isolated_stores(monkeypatch, tmp_path_factory):
    base = tmp_path_factory.mktemp("stores")
    for name in _STORES:
        monkeypatch.setenv(f"YESTERBOX_{name}_DB", str(base / f"{name.lower()}.sqlite3"))


@pytest.fixture(scope="session", autouse=True)
def _no_writes_into_the_repository():
    """Fail the run if any test created files in the real cache directory."""
    cache = ROOT / ".yesterbox_cache"
    before = {p: p.stat().st_mtime_ns for p in cache.rglob("*")} if cache.exists() else {}
    yield
    after = {p: p.stat().st_mtime_ns for p in cache.rglob("*")} if cache.exists() else {}
    changed = sorted(str(p.relative_to(ROOT)) for p in after if before.get(p) != after[p])
    assert not changed, f"Tests wrote into the real cache directory: {changed}"
