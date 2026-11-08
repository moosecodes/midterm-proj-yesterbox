#!/usr/bin/env bash
set -Eeuo pipefail

cd "$(dirname "$0")/.."

COMPOSE_FILE="deploy/compose.production.yaml"
ENV_FILE=".env.production.local"

if [[ $# -gt 1 ]] || { [[ $# -eq 1 ]] && [[ "$1" != "--dry-run" ]]; }; then
  echo "Usage: $0 [--dry-run]"
  exit 2
fi

echo "==> Checking production environment"

if [[ "$(git branch --show-current)" != "main" ]]; then
  echo "ERROR: Production deployment must run from main."
  exit 1
fi

if [[ -n "$(git status --porcelain)" ]]; then
  echo "ERROR: Git working tree is not clean."
  exit 1
fi

if [[ "${1:-}" == "--dry-run" ]]; then
  echo "==> Dry run completed. No deployment performed."
  exit 0
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: Missing production environment file."
  exit 1
fi

COMPOSE=(
  sudo docker compose
  --env-file "$ENV_FILE"
  -f "$COMPOSE_FILE"
)

echo "==> Checking worker state"
worker_services=$("${COMPOSE[@]}" ps --status running --services worker) || {
  echo "ERROR: Could not determine production worker status."
  exit 1
}

if grep -qx worker <<< "$worker_services"; then
  echo "ERROR: Production worker is running. Investigate before deploying."
  exit 1
fi

echo "==> Fetching latest main"
git fetch origin main

echo "==> Fast-forwarding main"
git merge --ff-only origin/main

echo "==> Validating Docker Compose"
"${COMPOSE[@]}" config --quiet

echo "==> Building production images"
"${COMPOSE[@]}" build api edge

echo "==> Deploying API and frontend"
"${COMPOSE[@]}" up -d --no-build --no-deps api edge

echo "==> Waiting for API health"

healthy=false

for attempt in {1..30}; do
  status=$("${COMPOSE[@]}" ps --format json api | python3 -c '
import json, sys
data = json.load(sys.stdin)
if isinstance(data, list):
    data = data[0] if data else {}
print(data.get("Health", ""))
' 2>/dev/null || true)

  if [[ "$status" == "healthy" ]]; then
    healthy=true
    break
  fi

  sleep 2
done

if [[ "$healthy" != "true" ]]; then
  echo "ERROR: API did not become healthy."
  "${COMPOSE[@]}" ps -a
  exit 1
fi

echo "==> Checking HTTPS endpoint"
DOMAIN=$("${COMPOSE[@]}" config --format json | python3 -c '
import json, sys
config = json.load(sys.stdin)
print(config["services"]["edge"]["environment"]["YESTERBOX_DOMAIN"])
')
DOMAIN="https://${DOMAIN}"
curl --fail --silent --show-error \
  --retry 5 \
  --retry-delay 2 \
  "$DOMAIN/health" >/dev/null

echo "==> Checking edge container"
edge_services=$("${COMPOSE[@]}" ps --status running --services edge) || {
  echo "ERROR: Could not determine edge container status."
  exit 1
}

if ! grep -qx edge <<< "$edge_services"; then
  echo "ERROR: Edge container is not running."
  "${COMPOSE[@]}" ps -a
  exit 1
fi

echo "==> Checking containers"
"${COMPOSE[@]}" ps -a

echo "==> Deployment successful"
git log -1 --oneline
