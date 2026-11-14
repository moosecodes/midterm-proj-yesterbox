#!/usr/bin/env bash
# Regenerate the pinned dependency sets used by CI and the production image.
#   requirements-ci.lock  runtime + test + lint tools (GitHub Actions)
#   requirements.lock     runtime only (deploy/Dockerfile)
# Run after changing any requirements*.txt / requirements-ci.in file, or to
# pass --upgrade to take dependency updates deliberately. Review the diff and
# commit both files.
set -euo pipefail
cd "$(dirname "$0")/.."
if ! command -v uv >/dev/null 2>&1; then
  echo "uv is required. Install it first: https://docs.astral.sh/uv/getting-started/installation/" >&2
  exit 1
fi
TARGET=(--python-version 3.11 --python-platform x86_64-manylinux_2_17 --no-header)
# Runtime first; CI is then constrained to it, so CI always tests exactly the
# versions the production image installs.
uv pip compile "${TARGET[@]}" "$@" --output-file requirements.lock \
  requirements.txt requirements-api.txt requirements-auth.txt \
  requirements-web-auth.txt requirements-offsite-registry.txt
uv pip compile "${TARGET[@]}" "$@" --constraint requirements.lock \
  --output-file requirements-ci.lock requirements-ci.in
printf '\nGenerated requirements-ci.lock and requirements.lock; review and commit them.\n'
