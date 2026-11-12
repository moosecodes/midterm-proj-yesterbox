#!/usr/bin/env bash
# Local, offline-first release gate. Does not deploy or enable account deletion.
set -Eeuo pipefail
cd "$(dirname "$0")/.."

if [[ $# -gt 1 ]] || { [[ $# -eq 1 ]] && [[ "$1" != "--with-browser" ]]; }; then
  echo 'Usage: bash tools/verify_release_candidate.sh [--with-browser]' >&2
  exit 2
fi

echo '[1/6] Checking complete release source tree'
python3 -m tools.release_readiness

echo '[2/6] Running Python regression suite'
python3 -m pytest tests/ -q

echo '[3/6] Checking supplemental Gmail no-send contract'
python3 check_for_sending_code.py

echo '[4/6] Running locked frontend tests and production build'
(
  cd frontend
  npm ci
  npm test
  npm run test:ui
  npm run build
  if [[ "${1:-}" == '--with-browser' ]]; then
    npm run test:e2e
  fi
)

echo '[5/6] Building production API image and checking imports'
docker build -f deploy/Dockerfile -t yesterbox-release-check .
docker run --rm --entrypoint python yesterbox-release-check -c \
  "import boto3, tools.deletion_registry, tools.offsite_deletion_registry, tools.offline_deletion_checkpoint, tools.deletion_approval; print('API runtime imports: PASS')"

echo '[6/6] Checking local diff formatting'
git diff --check

echo 'LOCAL RELEASE GATES: PASS. Production OAuth, AI model evaluation, backup/restore and deployment still require explicit verification.'
