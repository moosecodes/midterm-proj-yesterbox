#!/usr/bin/env bash
# Deploy the current origin/main to production.
#
#   deploy/deploy-production.sh --dry-run   run every read-only check, change nothing
#   deploy/deploy-production.sh             deploy
#
# Nothing is built here. CI builds the images for every commit on main and
# pushes them to GHCR; this script pulls the ones for the commit it deploys.
#
# Run it as the deploy user, not with sudo: it calls sudo for Docker itself.
#
# The script owns the worker's lifecycle: a running worker is stopped before
# the API is replaced and started again afterwards, on the new image. A job
# that was in flight is not lost: its lease expires and the queue retries it.
set -Eeuo pipefail

cd "$(dirname "$0")/.."

COMPOSE_FILE="deploy/compose.production.yaml"
ENV_FILE=".env.production.local"
# Where CI's publish job pushes the images, tagged with the full commit SHA.
IMAGE_REPO="ghcr.io/moosecodes/midterm-proj-yesterbox"
# The web service's loopback address (its ports: entry in the Compose file).
WEB_URL="http://127.0.0.1:8080"
# Yesterbox's site block for the droplet edge; installed by install-edge-site.sh.
EDGE_SITE="deploy/yesterbox.caddy"
# Yesterbox's former edge container. See the check below.
OLD_EDGE_CONTAINER="deploy-edge-1"

if [[ $# -gt 1 ]] || { [[ $# -eq 1 ]] && [[ "$1" != "--dry-run" ]]; }; then
  echo "Usage: $0 [--dry-run]"
  exit 2
fi

DRY_RUN=false
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=true

if [[ "$(id -u)" -eq 0 ]]; then
  echo "ERROR: Run this as the deploy user, not with sudo or as root."
  echo "       The script uses sudo for Docker itself, and git needs the deploy user's SSH key."
  exit 1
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

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: Missing production environment file."
  exit 1
fi

COMPOSE=(
  sudo docker compose
  --env-file "$ENV_FILE"
  -f "$COMPOSE_FILE"
)

service_running() {
  local services
  services=$("${COMPOSE[@]}" ps --status running --services "$1") || {
    echo "ERROR: Could not determine $1 status." >&2
    exit 1
  }
  grep -qx "$1" <<< "$services"
}

echo "==> Validating Docker Compose"
"${COMPOSE[@]}" config --quiet

# The domain comes from YESTERBOX_DOMAIN (via the API's YESTERBOX_FRONTEND_URL).
# The edge site file spells it out, so the two must agree.
DOMAIN=$("${COMPOSE[@]}" config --format json | python3 -c '
import json, sys
from urllib.parse import urlsplit
config = json.load(sys.stdin)
print(urlsplit(config["services"]["api"]["environment"]["YESTERBOX_FRONTEND_URL"]).hostname or "")
')
SITE_DOMAIN=$(python3 - "$EDGE_SITE" <<'PY'
import re, sys
for line in open(sys.argv[1]):
    match = re.match(r'\s*([^\s#{(][^\s{]*)\s*\{', line)
    if match:
        print(match.group(1))
        break
PY
)
if [[ -z "$DOMAIN" || "$DOMAIN" != "$SITE_DOMAIN" ]]; then
  echo "ERROR: $EDGE_SITE serves '${SITE_DOMAIN}', but YESTERBOX_DOMAIN is '${DOMAIN}'."
  echo "       Make them match before deploying."
  exit 1
fi

# The API trusts only the web service for X-Forwarded-*. If Yesterbox's former
# edge is still serving the domain, the cutover hasn't happened yet: behind that
# edge the API would see wrong client IPs and http, and CSRF checks would fail.
if [[ -n "$(sudo docker ps --quiet --filter "name=^/$OLD_EDGE_CONTAINER\$" --filter status=running)" ]]; then
  echo "ERROR: $OLD_EDGE_CONTAINER (Yesterbox's former edge) is still running."
  echo "       Run the droplet-edge cutover first (docs/DEPLOYMENT.md, Cutover)."
  exit 1
fi

echo "==> Checking worker state"
if service_running worker; then
  worker_was_running=true
  echo "Worker is running: it will be stopped before the API is replaced, then restarted."
else
  worker_was_running=false
  echo "Worker is not running: it will be started after the API is healthy."
fi

if [[ "$DRY_RUN" == "true" ]]; then
  echo "==> Dry run completed. No deployment performed."
  echo "A real run would: fetch and fast-forward main, pull its api and web images,"
  echo "stop the worker if running, replace api and web, wait for API health,"
  echo "start the worker, check web on $WEB_URL, install the edge site file"
  echo "(once /opt/edge exists), and check https://$DOMAIN/health."
  exit 0
fi

worker_stopped_by_script=false
on_exit() {
  local status=$?
  if [[ "$status" -ne 0 && "$worker_stopped_by_script" == "true" ]]; then
    echo "ERROR: Deployment failed AFTER the worker was stopped. The worker is NOT running."
    echo "       Fix the problem, then rerun this script or start it with:"
    echo "       ${COMPOSE[*]} up -d --no-deps worker"
  fi
}
trap on_exit EXIT

echo "==> Fetching latest main"
git fetch origin main

echo "==> Fast-forwarding main"
git merge --ff-only origin/main

echo "==> Validating Docker Compose for the fetched revision"
"${COMPOSE[@]}" config --quiet

# Pull both images before tagging either, so a missing one changes nothing.
REVISION=$(git rev-parse HEAD)
echo "==> Pulling production images for $REVISION"
for name in api web; do
  if ! sudo docker pull "$IMAGE_REPO/$name:$REVISION"; then
    echo "ERROR: Could not pull $IMAGE_REPO/$name:$REVISION. Nothing was replaced."
    echo "       Check that the CI run for this commit has finished and passed, and that"
    echo "       the package is public (or that root on this server is logged in to ghcr.io)."
    exit 1
  fi
done
for name in api web; do
  sudo docker tag "$IMAGE_REPO/$name:$REVISION" "yesterbox-$name:production"
  # Drop only the registry tag, so 'docker image prune' can clear old releases.
  sudo docker rmi "$IMAGE_REPO/$name:$REVISION" >/dev/null
done

if [[ "$worker_was_running" == "true" ]]; then
  echo "==> Stopping worker"
  "${COMPOSE[@]}" stop --timeout 30 worker
  worker_stopped_by_script=true
fi

echo "==> Deploying API and frontend"
"${COMPOSE[@]}" up -d --no-build --no-deps api web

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

echo "==> Starting worker"
"${COMPOSE[@]}" up -d --no-build --no-deps worker

worker_up=false
for attempt in {1..10}; do
  if service_running worker; then
    worker_up=true
    break
  fi
  sleep 2
done

if [[ "$worker_up" != "true" ]]; then
  echo "ERROR: Worker did not stay running. Check its logs (preflight failures stop it)."
  "${COMPOSE[@]}" ps -a
  worker_stopped_by_script=true
  exit 1
fi
worker_stopped_by_script=false

echo "==> Checking web service on $WEB_URL"
curl --fail --silent --show-error \
  --retry 10 \
  --retry-delay 2 \
  --retry-all-errors \
  "$WEB_URL/health" >/dev/null

deploy/install-edge-site.sh

echo "==> Checking HTTPS endpoint"
curl --fail --silent --show-error \
  --retry 5 \
  --retry-delay 2 \
  "https://$DOMAIN/health" >/dev/null

echo "==> Checking web container"
if ! service_running web; then
  echo "ERROR: Web container is not running."
  "${COMPOSE[@]}" ps -a
  exit 1
fi

echo "==> Checking containers"
"${COMPOSE[@]}" ps -a

echo "==> Deployment successful"
git log -1 --oneline
