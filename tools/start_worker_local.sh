#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
exec python tools/start_local.py worker
