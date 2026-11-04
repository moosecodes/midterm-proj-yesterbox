#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if ! command -v uv >/dev/null 2>&1; then
  echo "uv is required. Install it first: https://docs.astral.sh/uv/getting-started/installation/" >&2
  exit 1
fi
uv pip compile --python-version 3.11 --python-platform x86_64-manylinux_2_17 \
  --output-file requirements-ci.lock requirements-ci.in
printf '\nGenerated requirements-ci.lock; review and commit it.\n'
