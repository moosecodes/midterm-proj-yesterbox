"""Start local Yesterbox API/worker with exactly the same .env configuration.

Usage: python tools/start_local.py api|worker
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tools.check_local_setup import check


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in ("api", "worker"):
        raise SystemExit("Usage: python tools/start_local.py api|worker")
    role = sys.argv[1]
    os.chdir(ROOT)
    if check(role) != 0:
        raise SystemExit(1)
    args = (
        [sys.executable, "-m", "uvicorn", "api.main:app", "--host", "127.0.0.1", "--port", "8000", "--no-access-log"]
        if role == "api"
        else [sys.executable, "-m", "api.worker", "--poll", "--tenant", "--interval", "5"]
    )
    sys.stdout.flush()
    os.execv(sys.executable, args)


if __name__ == "__main__":
    main()
