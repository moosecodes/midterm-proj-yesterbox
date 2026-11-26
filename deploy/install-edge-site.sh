#!/usr/bin/env bash
# Install deploy/yesterbox.caddy as /opt/caddy-sites/yesterbox.caddy for the
# droplet edge (droplet-edge, /opt/edge), then validate and reload its Caddy.
# If either step fails, the previous file is put back.
#
#   deploy/install-edge-site.sh
#
# deploy-production.sh runs this after every deploy. Run it as the deploy user:
# it calls sudo for Docker itself, and /opt/caddy-sites belongs to the deploy
# user.
#
# It only acts while the edge container is running. Before that, the cutover
# (droplet-edge's scripts/cutover.sh --site .../deploy/yesterbox.caddy)
# installs the file itself, so no deploy installs it while Yesterbox's old edge
# serves the domain: that edge imports /opt/caddy-sites too, and would fail
# with "ambiguous site definition" if it saw the domain twice.
set -Eeuo pipefail

EDGE_CONTAINER="${YESTERBOX_EDGE_CONTAINER:-edge-caddy-1}"
SITES_DIR="${YESTERBOX_SITES_DIR:-/opt/caddy-sites}"
# Yesterbox's old edge. Never install while it runs (see above).
LEGACY_EDGE_CONTAINER="${YESTERBOX_LEGACY_EDGE_CONTAINER:-deploy-edge-1}"

cd "$(dirname "$0")/.."
SITE_SRC="deploy/yesterbox.caddy"
SITE_FILE="$SITES_DIR/yesterbox.caddy"
CADDY_ARGS=(--config /etc/caddy/Caddyfile --adapter caddyfile)

echo "==> Edge site file"

running() {
  [[ -n "$(sudo docker ps --quiet --filter "name=^/$1\$" --filter status=running)" ]]
}

if ! running "$EDGE_CONTAINER"; then
  echo "Skipping: $EDGE_CONTAINER is not running, so $SITE_FILE is not installed."
  exit 0
fi

if running "$LEGACY_EDGE_CONTAINER"; then
  echo "Skipping: $LEGACY_EDGE_CONTAINER (Yesterbox's old edge) is running and imports $SITES_DIR."
  exit 0
fi

if cmp -s "$SITE_SRC" "$SITE_FILE"; then
  echo "$SITE_FILE is up to date."
  exit 0
fi

backup=""
if [[ -f "$SITE_FILE" ]]; then
  backup="$(mktemp)"
  cp -p "$SITE_FILE" "$backup"
fi

restore() {
  if [[ -n "$backup" ]]; then
    cp -p "$backup" "$SITE_FILE"
    rm -f "$backup"
    echo "Restored the previous $SITE_FILE."
  else
    rm -f "$SITE_FILE"
    echo "Removed $SITE_FILE."
  fi
}

echo "Installing $SITE_FILE"
install -m 644 "$SITE_SRC" "$SITE_FILE"

if ! sudo docker exec "$EDGE_CONTAINER" caddy validate "${CADDY_ARGS[@]}"; then
  echo "ERROR: The edge rejected the new site file."
  restore
  exit 1
fi

if ! sudo docker exec "$EDGE_CONTAINER" caddy reload "${CADDY_ARGS[@]}"; then
  echo "ERROR: The edge could not reload. It is still running its previous config."
  restore
  exit 1
fi

[[ -z "$backup" ]] || rm -f "$backup"
echo "Installed $SITE_FILE and reloaded $EDGE_CONTAINER."
