# Stack Check

A read-only health check for a self-hosted Docker stack: the Docker host itself, **Immich**, **Jellyfin**
and the ***arr** apps. It finds what's quietly broken, explains each fix, and tells you whether the next
image update has breaking changes (**Stack Radar**).

**Your keys never leave your house.** API keys live in your `.env` and are only used on this machine.
Docker is reached through an allowlist proxy that only lets read-only calls through. You see exactly
what would be sent before anything leaves, and media titles, indexers, paths, hostnames and usernames
are dropped while collecting, so they can't leak later ([tests](tests/test_stack.py) enforce this).

## What it checks
- **Docker:** crash-looping, unhealthy, OOM-killed and crashed containers; images over 6 months old; Immich on a
  floating tag; apps with Docker socket access; privileged containers; database ports open to the network;
  missing healthchecks; reclaimable space
- **Immich:** ML container down, failed/stuck/paused job queues, storage over 80%, database dumps off or stale
- **Jellyfin:** pending restart, failed scheduled tasks, broken or duplicate plugins, CPU-only transcoding
- **Sonarr/Radarr/Lidarr/Prowlarr/Readarr:** every built-in health check rewritten as a plain fix, inaccessible root
  folders, low disk, stuck queue items, missing backups
- **Stack Radar:** running version vs GitHub releases, with breaking-change notes for the releases in between

## Install
```bash
mkdir stack-check && cd stack-check
curl -fsSLO https://raw.githubusercontent.com/dmzickus/ha-healthcheck/main/stack_check/docker-compose.yml
curl -fsSLO https://raw.githubusercontent.com/dmzickus/ha-healthcheck/main/stack_check/docker-compose.caretaker.yml
curl -fsSL https://raw.githubusercontent.com/dmzickus/ha-healthcheck/main/stack_check/.env.example -o .env
sed -i "s/^DOCKER_GID=.*/DOCKER_GID=$(stat -c %g /var/run/docker.sock)/" .env
nano .env                 # fill in the apps you run, leave the rest blank
docker compose up -d      # then open http://<host>:8099
```
Press **Run check**, read the preview, then **Send** for the full report, or download the free offline report.

One-shot, no UI: `docker compose run --rm stack-check python3 -m stackcheck.main` writes `out/payload.json`
(exactly what would be sent) and `out/basic-report.md`.

## Caretaker (fixes you approve)
Set `CARETAKER_KEY` in `.env` and start with the override file, which lets the proxy allow container restarts
(and, only if `STACK_ALLOW_PRUNE=1`, deleting dangling images):
```bash
docker compose -f docker-compose.yml -f docker-compose.caretaker.yml up -d
```
Each week you get an email with proposed fixes: restart an unhealthy or crashed container (never Jellyfin while
someone's watching), retry failed Immich jobs once ML is back, re-run failed Jellyfin tasks, take an *arr backup,
prune old images. Nothing runs until you press Approve, and each fix is re-checked right before it runs.

## Notes
- Uses [wollomatic/socket-proxy](https://github.com/wollomatic/socket-proxy), not tecnativa's: tecnativa's
  `ALLOW_RESTARTS` still needs `POST=1`, which would also allow creating containers.
- Tested API shapes: Immich 1.x/2.x (`/api/jobs` and `/api/queues`), Jellyfin 10.10/10.11, Sonarr v4, Radarr v5,
  Lidarr/Prowlarr v1/v2.
- Tests: `python -m pytest stack_check/tests` and `node --test worker/test/*.test.mjs`.
