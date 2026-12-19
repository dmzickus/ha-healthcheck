# Stack Check: spec (draft)

**Working name.** This is the self-hosted stack version of the HA Health Check: it gives the same read-only,
explained report for a Docker host running Immich, Jellyfin and the arr apps. It uses the same privacy
promise (keys stay in your house, you preview what's sent) and the same backend, and it plugs into Caretaker.

Status: v0.1 built 2026-12-18 (all four phases in code; see [stack_check/README.md](../stack_check/README.md)). Changes from this spec: the proxy is wollomatic/socket-proxy, not tecnativa (tecnativa's restart permission needs POST=1).

## What it's for
Uptime monitors answer "is it up?". Stack Check answers "what's quietly broken, what's about to bite me,
and what do I do about it?". It's a one-off report, a weekly check on Caretaker, and later fixes you approve.

## Install shape
The HA add-on can't see another machine's Docker, so Stack Check ships as a **standalone container** that
runs on the host:

```yaml
services:
  socket-proxy:            # read-only Docker API; a :ro mount on docker.sock does NOT limit API calls
    image: tecnativa/docker-socket-proxy
    environment: { CONTAINERS: 1, IMAGES: 1, INFO: 1, SYSTEM: 1, POST: 0 }
    volumes: [ /var/run/docker.sock:/var/run/docker.sock:ro ]
  stack-check:
    image: ghcr.io/dmzickus/stack-check
    env_file: .env         # service URLs + API keys, read locally, never sent
    environment: { DOCKER_HOST: tcp://socket-proxy:2375 }
    ports: [ "8099:8099" ] # same preview / send / download UI as the add-on
    volumes: [ ./out:/out ]
```

Every service is optional. The collector checks whatever is configured in `.env`, plus Docker.

## v1 checks (read-only)

**Docker host** (via the socket proxy)
- Containers that are restarting, unhealthy, exited unexpectedly, or have a high `RestartCount`
- Images running unchanged for more than 6 months; `:latest` on apps that publish breaking releases (Immich)
- Disk: `/system/df` totals, dangling images, unused volumes, and build cache worth pruning
- Exposure: ports bound to `0.0.0.0`, `privileged: true`, `docker.sock` mounted into app containers
- No healthcheck defined on long-running services

**Immich**
- Version behind the latest release (Immich ships breaking changes often, so this feeds Stack Radar)
- Job queues with failed or stuck jobs (thumbnails, metadata, ML, transcoding)
- Machine-learning container unreachable from the server
- Automatic DB dumps: enabled and recent (needs the backups folder mounted read-only; skip the check if it isn't)
- Storage usage trend

**Jellyfin**
- Version behind; scheduled tasks whose last result was Failed (library scan, chapter images, plugin updates)
- Plugins outdated or waiting for a restart
- Hardware transcoding configured but failing (from recent logs)

**Sonarr / Radarr / Lidarr / Prowlarr**
- The app's own `/health` issues, rewritten into plain fixes (download client unreachable, root folder missing, indexer failing)
- Queue items stuck in warning or import-pending (counts only)
- Disk space on root folders; built-in backups present and recent
- Version behind

API facts to verify while building (they change between releases): Immich job/queue endpoints and the
admin key scopes; Jellyfin's API key header; Lidarr and Prowlarr use `/api/v1`, Sonarr and Radarr `/api/v3`.

## Privacy rules (stricter than the HA version)
What gets sent is versions, counts, finding text, image repo names (public anyway) and a score.
**These are never sent:**
- Media titles, library names, album or person names, Immich asset data
- Indexer names or URLs, download client hosts, tracker anything
- Usernames, API keys, internal hostnames or IPs, full paths. Paths are reduced to a role such as "media root" or "downloads"
- Custom container names, unless they match a known image. Otherwise they're hashed.

The preview screen shows the exact payload before **Send**, same as the add-on. The redaction tests have to
include a fixture full of titles and indexer names, and assert that none of them reach the payload.

## Code layout
```
stack_check/                 # new package next to ha_healthcheck/
  collect/docker.py immich.py jellyfin.py arr.py
  analyze.py                 # same finding shape as HA: {severity,title,detail,fix,area}; same score caps
  redact.py                  # wraps healthcheck.redact + the stack rules above
  payload.py                 # {"schema": 1, "kind": "stack", ...}
  web.py                     # reuse the add-on's preview UI
  tests/fixtures/            # one healthy stack, one messy stack, one "titles everywhere" stack
worker/src/index.js          # /api/submit accepts kind=stack; separate report prompt; same KV + Stripe flow
```
Shared code (redact, scoring, UI) should move to a common module once both products use it. Until then, import it, don't copy it.

## Phases
1. **Validate (before building much):** run a hand-written collector against Dylan's own stack, render one
   sample report, and post it for feedback. Build phase 2 only if people want it.
2. **v1 report:** the checks above, standalone container, free summary + paid full report on the existing Worker.
3. **Stack Radar:** the Update Radar idea applied to images. Watch Immich, Jellyfin and arr GitHub releases,
   parse breaking changes, and match them against the running version (from the image tag or the
   `org.opencontainers.image.version` label). Output: "safe to pull" / "read this first".
4. **Caretaker for stacks:** approved fixes only: restart an unhealthy container, prune dangling images,
   trigger an arr backup, retry failed Immich jobs or Jellyfin tasks. This needs `POST: 1` on the socket proxy,
   but only for the restart endpoint (`CONTAINERS` + `ALLOW_RESTARTS`), and it's opt-in. Same rules as the HA
   Caretaker: the server can only approve fix IDs the collector proposed, and each fix is re-checked just before it runs.

## Out of scope for v1
Plex (it can come later), SMART and drive health (Scrutiny already does it well), Proxmox/Unraid/TrueNAS
host APIs, and Kubernetes.
