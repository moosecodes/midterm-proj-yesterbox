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

### Deploying

Run as the deploy user on the droplet, from `main`:

```bash
cd /opt/yesterbox/app
git fetch origin main && git merge --ff-only origin/main
deploy/deploy-production.sh
```

The first two lines are only needed when the deploy script itself changes, but
they are always safe. The script merges `origin/main` too, but it keeps running
the copy of itself it started with, so a new version only takes effect on the
following run.

The script builds and replaces `api` and `web`, restarts the worker, checks
`http://127.0.0.1:8080/health`, runs `deploy/install-edge-site.sh`, and checks
`https://<domain>/health`. Before changing anything it stops if the domain in
`deploy/yesterbox.caddy` differs from `YESTERBOX_DOMAIN`.

`install-edge-site.sh` copies `deploy/yesterbox.caddy` to
`/opt/caddy-sites/yesterbox.caddy` when the two differ, runs
`caddy validate` and `caddy reload` in `edge-caddy-1` (the `EDGE_CONTAINER`
variable at the top of the script), and puts the previous file back if either
fails. It skips the install, with a message, while `/opt/edge` does not exist,
while `edge-caddy-1` is not running, or while Yesterbox's own edge
(`deploy-edge-1`) is running. The old edge imports `/opt/caddy-sites` too, and
it fails with `ambiguous site definition` if it sees the domain twice.

It changes no other file in `/opt/caddy-sites`.

## Moving the edge out of Yesterbox

This happens in two phases, so the other apps keep working throughout:

- **Phase 1** (`edge-phase-1`): adds `web`, `deploy/web.Caddyfile`,
  `deploy/yesterbox.caddy` and `deploy/install-edge-site.sh`. Yesterbox's own
  `edge` service is unchanged and still serves all three domains. The API
  trusts both `172.30.77.10` (edge) and `172.30.77.11` (web).
- **Phase 2** (`edge-phase-2`): removes the `edge` service, `deploy/Caddyfile`,
  `deploy/Dockerfile.edge` and the `caddy-data`/`caddy-config` volume
  declarations. The API trusts only `web`. The `frontend` network and its
  `172.30.77.0/24` subnet stay, because Talent Match and the RAG chatbot
  publish on its gateway, `172.30.77.1`.

Phase 2 does not delete the old certificate volume. Removing it from the Compose
file means `docker compose down -v` can no longer touch it. Its name is
**`deploy_caddy-data`** (and `deploy_caddy-config` for Caddy's autosaved
config, which is not needed).

## Cutover

Run the droplet commands as the deploy user. Each step says where to run it.
This assumes `/opt/edge` is a Compose project named `edge` whose Caddy service
is `caddy` (container `edge-caddy-1`) and keeps its data in a volume named
`edge_caddy-data`. Adjust those three names if yours differ.

The old and new edge can't run at the same time, because both need ports 80
and 443. So the new edge starts in the same command that stops the old one
(step 3), and all three sites are down for a few seconds.

### 1. Deploy phase 1

On your machine:

```bash
git switch main
git merge --ff-only edge-phase-1
git push origin main
```

On the droplet:

```bash
cd /opt/yesterbox/app
git fetch origin main && git merge --ff-only origin/main
deploy/deploy-production.sh
curl -fsS http://127.0.0.1:8080/health
```

The deploy prints `Skipping: /opt/edge does not exist yet` (or that
`deploy-edge-1` is running). That is expected: the old edge still serves
Yesterbox.

### 2. Prepare /opt/edge, without starting it

Create the new edge's containers and volume without starting them, copy the
certificates in, and validate its config:

```bash
cd /opt/edge
sudo docker compose create
sudo docker run --rm \
  -v deploy_caddy-data:/from:ro \
  -v edge_caddy-data:/to \
  caddy:2.11.9-alpine sh -c 'cp -a /from/. /to/ && ls /to/caddy/certificates/*/'
sudo docker compose run --rm --no-deps caddy caddy validate --config /etc/caddy/Caddyfile
```

`ls` should list all three domains. Nothing has changed for visitors yet.

### 3. Stop Yesterbox's edge, start the droplet edge

On the droplet:

```bash
sudo docker stop deploy-edge-1 && (cd /opt/edge && sudo docker compose up -d)
cd /opt/yesterbox/app && deploy/install-edge-site.sh
```

The first line is the short outage. Talent Match and the RAG chatbot come back
as soon as the new edge starts. Yesterbox comes back after the second line,
which should end with `Installed /opt/caddy-sites/yesterbox.caddy and reloaded
edge-caddy-1.`

Check all three:

```bash
curl -fsS https://yesterbox.moosecodes.net/health
curl -fsS -o /dev/null -w '%{http_code}\n' https://talent.moosecodes.net/
curl -fsS -o /dev/null -w '%{http_code}\n' https://rag-chatbot.moosecodes.net/
```

### 4. Deploy phase 2

On your machine:

```bash
git switch main
git merge --ff-only edge-phase-2
git push origin main
```

On the droplet:

```bash
cd /opt/yesterbox/app
git fetch origin main && git merge --ff-only origin/main
deploy/deploy-production.sh
```

The pre-merge matters here: the phase 1 script would try to build the `edge`
service, which phase 2 removes. The install step prints
`/opt/caddy-sites/yesterbox.caddy is up to date.` Compose warns that
`deploy-edge-1` is an orphan. Leave it until you no longer need the rollback
below, then remove it with `sudo docker rm deploy-edge-1`.

### 5. Check

```bash
curl -fsS https://yesterbox.moosecodes.net/health
```

Then sign in and sign out in a browser. Signing out is a CSRF-checked POST, so
it fails if the API no longer sees `https` from the proxies.

## Rollback

**Before step 3 (only phase 1 deployed).** Nothing outside Yesterbox has
changed, and the old edge still serves everything. To remove phase 1 as well,
run `git revert --no-edit 8fd0f18..edge-phase-1` on `main` and push. Then run
the droplet commands from step 1, followed by `sudo docker rm -f deploy-web-1`.

**After step 3, before step 4.** Put Yesterbox's edge back:

```bash
cd /opt/edge && sudo docker compose stop
mv /opt/caddy-sites/yesterbox.caddy ~/yesterbox.caddy.rolled-back
sudo docker start deploy-edge-1
```

Move the file before starting `deploy-edge-1`. With it in place, the old edge
fails on `ambiguous site definition` and takes all three sites down. All three
sites are briefly down between the first and last lines.

**After step 4.** `deploy-edge-1` can no longer start, because its
`deploy/Caddyfile` mount is gone from the checkout. Restore phase 1 on `main`
first. On your machine:

```bash
git switch main
git revert --no-edit edge-phase-1..edge-phase-2
git push origin main
```

Then on the droplet:

```bash
cd /opt/edge && sudo docker compose stop
mv /opt/caddy-sites/yesterbox.caddy ~/yesterbox.caddy.rolled-back
cd /opt/yesterbox/app
git fetch origin main && git merge --ff-only origin/main
deploy/deploy-production.sh
```

The deploy recreates `edge` from `deploy/Caddyfile`, reusing
`deploy_caddy-data`, and its install step skips because `deploy-edge-1` is
running. All three sites are down from `compose stop` until the deploy's
`up` step. To shorten that, run `sudo docker compose --env-file
.env.production.local -f deploy/compose.production.yaml up -d --no-deps edge`
right after the merge, then run the deploy.
