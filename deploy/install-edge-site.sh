#!/usr/bin/env bash
# Install deploy/yesterbox.caddy as /opt/caddy-sites/yesterbox.caddy for the
# droplet edge (droplet-edge, /opt/edge), then validate and reload its Caddy.
# If either step fails, the previous file is put back.
#
#   deploy/install-edge-site.sh
#
# deploy-production.sh runs this after every deploy; you can also run it by
# hand (at cutover, for example). Run it as the deploy user: it calls sudo for
# Docker itself, and /opt/caddy-sites belongs to the deploy user.
#
# It does nothing, and says so, while:
#   - /opt/edge does not exist yet (Yesterbox's own edge still serves the site);
#   - the installed file already matches deploy/yesterbox.caddy;
#   - Yesterbox's own edge is running (it must never see the file; see below);
#   - the edge container is not running (nothing could validate the file).
set -Eeuo pipefail

EDGE_CONTAINER="${YESTERBOX_EDGE_CONTAINER:-edge-caddy-1}"
EDGE_DIR="${YESTERBOX_EDGE_DIR:-/opt/edge}"
SITES_DIR="${YESTERBOX_SITES_DIR:-/opt/caddy-sites}"
# Yesterbox's own edge (the `edge` Compose service) imports SITES_DIR too, so
# it must never see this file: it would then define the domain twice and fail
# to reload or restart, taking every site on the droplet down with it.
LEGACY_EDGE_CONTAINER="${YESTERBOX_LEGACY_EDGE_CONTAINER:-deploy-edge-1}"

cd "$(dirname "$0")/.."
SITE_SRC="deploy/yesterbox.caddy"
SITE_FILE="$SITES_DIR/yesterbox.caddy"
CADDY_CONFIG="/etc/caddy/Caddyfile"

echo "==> Edge site file"

if [[ ! -d "$EDGE_DIR" ]]; then
  echo "Skipping: $EDGE_DIR does not exist yet, so $SITE_FILE is not installed."
  exit 0
fi

if cmp -s "$SITE_SRC" "$SITE_FILE"; then
  echo "$SITE_FILE is up to date."
  exit 0
fi

running() {
  [[ -n "$(sudo docker ps --quiet --filter "name=^/$1\$" --filter status=running)" ]]
}

if running "$LEGACY_EDGE_CONTAINER"; then
  echo "Skipping: $LEGACY_EDGE_CONTAINER (Yesterbox's own edge) is running and imports $SITES_DIR,"
  echo "          so installing $SITE_FILE would break it. See docs/DEPLOYMENT.md, Cutover."
  exit 0
fi

if ! running "$EDGE_CONTAINER"; then
  echo "Skipping: $EDGE_CONTAINER is not running, so $SITE_FILE could not be validated."
  echo "          Start the edge, then run deploy/install-edge-site.sh."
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

if ! sudo docker exec "$EDGE_CONTAINER" caddy validate --config "$CADDY_CONFIG"; then
  echo "ERROR: The edge rejected the new site file."
  restore
  exit 1
fi

if ! sudo docker exec "$EDGE_CONTAINER" caddy reload --config "$CADDY_CONFIG"; then
  echo "ERROR: The edge could not reload. It is still running its previous config."
  restore
  exit 1
fi

[[ -z "$backup" ]] || rm -f "$backup"
echo "Installed $SITE_FILE and reloaded $EDGE_CONTAINER."
