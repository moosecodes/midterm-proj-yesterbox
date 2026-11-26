"""Local smoke-check for Yesterbox's Compose deployment; no auth required.

Run it on the droplet. The default URL is the web service on loopback, which
proxies /health and /ready to the API (the API's own port is not published).

Exit codes: 0 = expected health and readiness, 1 = check failed.
This checks only HTTP liveness/readiness, not Google or OpenAI availability.
"""
import argparse
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


def inspect(base_url, timeout=5):
    results = {}
    for path in ("/health", "/ready"):
        try:
            with urlopen(base_url.rstrip("/") + path, timeout=timeout) as res:
                status = res.status
                raw = res.read(4096)
        except HTTPError as exc:
            status = exc.code
            raw = exc.read(4096)
        except (URLError, TimeoutError, OSError) as exc:
            results[path] = {"status": "unreachable", "error_type": type(exc).__name__}
            continue
        try:
            obj = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            obj = {}
        if path == "/ready":
            checks = obj.get("checks") or (obj.get("detail") or {}).get("checks") or {}
            results[path] = {"status": status, "checks": {"jobs_db": checks.get("jobs_db"), "worker": checks.get("worker")}}
        else:
            results[path] = {"status": status}
    return results


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    args = parser.parse_args(argv)
    result = inspect(args.base_url)
    print(json.dumps(result, indent=2))
    is_ready = (result.get("/health", {}).get("status") == 200
                and result.get("/ready", {}).get("status") == 200
                and result.get("/ready", {}).get("checks", {}).get("jobs_db") is True
                and result.get("/ready", {}).get("checks", {}).get("worker") is True)
    return 0 if is_ready else 1


if __name__ == "__main__":
    sys.exit(main())
