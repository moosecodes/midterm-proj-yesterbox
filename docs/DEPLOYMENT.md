# Deployment

Yesterbox runs on the `yesterbox-prod-01` droplet from the git checkout at
`/opt/yesterbox/app`, using `deploy/compose.production.yaml` (Compose project
`deploy`). Other apps share the droplet: Talent Match
(`talent.moosecodes.net`) and the RAG chatbot (`rag-chatbot.moosecodes.net`).

## Layout

The public ports belong to a separate edge, not to Yesterbox.

```text
Internet ──80/443──> droplet edge: Caddy, network_mode: host
                     (droplet-edge repo, /opt/edge, container edge-caddy-1)
                     imports /opt/caddy-sites/*.caddy, one file per app
                       │
                       │  yesterbox.caddy: reverse_proxy 127.0.0.1:8080
                       ▼
                     Yesterbox `web` (Caddy, plain HTTP, 127.0.0.1:8080 -> :80)
                     front end from /srv; /api/*, /auth/*, /health, /ready ->
                       ▼
                     Yesterbox `api` (uvicorn :8000)        `worker`
```

| What | Where |
| --- | --- |
| Edge site file (source) | `deploy/yesterbox.caddy`, a literal domain, `yesterbox.moosecodes.net` |
| Edge site file (installed) | `/opt/caddy-sites/yesterbox.caddy`, by `deploy/install-edge-site.sh` |
| Web server config | `deploy/web.Caddyfile`, baked into the `web` image (`deploy/Dockerfile.web`) |
| Web port | `127.0.0.1:8080` on the host, never on a public address |
| Trusted proxy IPs | `web` is `172.30.77.11` on the `frontend` network; the API's `--forwarded-allow-ips` lists it |

### Why the headers survive two proxies

The API rate-limits and audits by `request.client.host`, and its CSRF check
compares the browser's `Origin` with `request.base_url`. Uvicorn fills both from
`X-Forwarded-For` and `X-Forwarded-Proto`, but only for requests from an IP in
`--forwarded-allow-ips`. The chain keeps them correct:

1. The droplet edge terminates TLS, discards any `X-Forwarded-For` the client
   sent, and sets `X-Forwarded-For: <client>` and `X-Forwarded-Proto: https`.
2. `web` receives that through Docker's port proxy, from the `frontend` network
   gateway (`172.30.77.1`). `trusted_proxies static private_ranges` makes it
   keep the edge's headers (an untrusted peer's are replaced), and
   `trusted_proxies_strict` reads `X-Forwarded-For` right to left.
3. `web` sends the API exactly one address
   (`header_up X-Forwarded-For {client_ip}`). Without that, Caddy would append
   the gateway, and uvicorn would report `172.30.77.1` as every user's address,
   putting everyone in one rate-limit bucket.

Port 8080 is bound to loopback, so only processes on the droplet can reach
`web` and set those headers.

### Images

Nothing is built on the droplet. When a push to `main` passes the Python,
React and API image jobs, the `publish-images` job in
`.github/workflows/ci.yml` builds two images, checks them and pushes them to
GitHub Container Registry, tagged with the full commit SHA:

- `ghcr.io/moosecodes/midterm-proj-yesterbox/api` (used by `api` and `worker`)
- `ghcr.io/moosecodes/midterm-proj-yesterbox/web`

The deploy script pulls the images for the commit it deploys and tags them
`yesterbox-api:production` and `yesterbox-web:production`, the names in the
Compose file. If either image is missing, it stops before replacing anything.

The droplet needs no registry login while both packages are public. They hold
only code from this public repository; secrets stay in `.env.production.local`
and the mounted credentials file. If a package is private, either make it
public in its GitHub package settings or run `sudo docker login ghcr.io` once
with a token that has only `read:packages`.

### Deploying

Wait for the commit's CI run to pass. Then run as the deploy user on the droplet, from `main`:

```bash
cd /opt/yesterbox/app
git fetch origin main && git merge --ff-only origin/main
deploy/deploy-production.sh
```

The first two lines are only needed when the deploy script itself changes, but
they are always safe. The script merges `origin/main` too, but it keeps running
the copy of itself it started with, so a new version only takes effect on the
following run.

> **The first deploy after the move to CI-built images must include the first
> two lines.** The older script would stop the worker and then fail, because
> the new Compose file has nothing to build.

The script pulls the images, replaces `api` and `web`, restarts the worker, checks
`http://127.0.0.1:8080/health`, runs `deploy/install-edge-site.sh`, and checks
`https://<domain>/health`. Before changing anything it stops if the domain in
`deploy/yesterbox.caddy` differs from `YESTERBOX_DOMAIN`, or if Yesterbox's
former edge, `deploy-edge-1`, is still running. The API trusts only `web`, so
it must not be deployed until the cutover is done.

`install-edge-site.sh` runs only while `edge-caddy-1` (the droplet edge) is
running; otherwise it prints a message and skips. When the edge is running and
`deploy/yesterbox.caddy` differs from `/opt/caddy-sites/yesterbox.caddy`, it
installs the file, runs `caddy validate` and `caddy reload` in `edge-caddy-1`,
and puts the previous file back if either fails. The container name is the
`EDGE_CONTAINER` variable at the top of the script. It changes no other file
in `/opt/caddy-sites`.

No deploy installed the file before the cutover. Yesterbox's old edge
(`deploy-edge-1`) imported `/opt/caddy-sites/*.caddy` too and already served
the domain, so a second copy would have made it fail with `ambiguous site
definition`, taking every site on the droplet down with it.

## Moving the edge out of Yesterbox

This happened in two phases, so the other apps kept working throughout. Both
are in `main` once phase 2 is merged; the steps below are kept for the record.

- **Phase 1** (`edge-phase-1`) adds `web`, `deploy/web.Caddyfile`,
  `deploy/yesterbox.caddy` and `deploy/install-edge-site.sh`. Yesterbox's own
  `edge` service is unchanged and still serves all three domains. The API
  trusts both `172.30.77.10` (edge) and `172.30.77.11` (web).
- **Phase 2** (`edge-phase-2`) removes the `edge` service, its ports and
  mounts, `deploy/Caddyfile` and `deploy/Dockerfile.edge`. The API trusts only
  `web`. The `frontend` network and its `172.30.77.0/24` subnet stay, because
  Talent Match and the RAG chatbot publish on its gateway, `172.30.77.1`.

Phase 2 leaves `deploy-edge-1` and its certificate volume alone. Nothing here
runs `docker compose down -v` or a volume prune. The cutover reads the volume's
name from the old container, and droplet-edge's README says when to remove
both.

## Cutover

The cutover is run from the droplet-edge repo. Follow **One-time cutover from
the Yesterbox edge** in its README (`/opt/edge/README.md` on the droplet). The
order is:

1. Deploy Yesterbox phase 1 (see Deploying above), then check
   `curl -s 127.0.0.1:8080/health` on the droplet.
2. Run droplet-edge's `deploy/deploy.sh`. It installs `/opt/edge` without
   starting the new edge.
3. Run `sudo bash /opt/edge/scripts/cutover.sh --site
   /opt/yesterbox/app/deploy/yesterbox.caddy`. The cutover installs Yesterbox's
   site file itself, from exactly that path.
4. Deploy Yesterbox phase 2 (see Deploying above). Fast-forward the checkout
   first: the phase 1 script refuses to run once `edge-caddy-1` is running.

> **Warning: never redeploy phase 1 after the cutover.** Phase 1 still defines
> Yesterbox's own `edge` service, so deploying it would try to start the old
> edge on ports 80/443, which the droplet edge now owns. The phase 1 deploy
> script refuses to run while `edge-caddy-1` is running. Don't get around that
> by running `docker compose up` by hand.

## Rollback

**Before the cutover (only phase 1 deployed).** Nothing outside Yesterbox has
changed, and the old edge still serves everything. To remove phase 1, run
`git revert --no-edit 8fd0f18..edge-phase-1` on `main` and push. Then deploy
as usual and run `sudo docker rm -f deploy-web-1`.

**After the cutover, before phase 2.** Use the rollback in droplet-edge's
README. It stops the new edge, removes `/opt/caddy-sites/yesterbox.caddy`, and
restarts `deploy-edge-1`.

**After phase 2.** Rolling back to Yesterbox's old edge is no longer possible,
for two reasons:

- `deploy-edge-1` mounts `deploy/Caddyfile` from the checkout, and phase 2
  deletes that file.
- The API no longer trusts the old edge's IP, `172.30.77.10`. Behind it, the
  API would see the wrong client IPs and `http` instead of `https`, and every
  CSRF-checked request would fail.

Fix problems forward on the droplet edge or in `web`.
