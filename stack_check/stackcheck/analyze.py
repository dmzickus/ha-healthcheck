"""Raw stack facts -> scored findings. Pure functions, no network.

Rule: findings are built only from counts, versions, known labels and fixed text. Never
interpolate free text from the apps (container names, paths, messages) into a finding.
"""
import re
from datetime import datetime, timezone

from . import catalog
from .arr_health import rewrite

SEV_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
GB = 1024 ** 3


def _plural(title: str) -> str:
    """'1 container(s)' -> '1 container', '3 indexer(s)' -> '3 indexers' (titles carry one count)."""
    m = re.search(r"\b(\d+)\b", title)
    return title.replace("(s)", "" if m and m.group(1) == "1" else "s")


def _f(sev, title, detail, fix, area):
    return {"severity": sev, "title": _plural(title), "detail": detail, "fix": fix, "area": area}


def _ts(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, timezone.utc)
    try:
        # Docker uses nanoseconds, .NET 7 digits: drop the fraction, keep any offset.
        s = re.sub(r"\.\d+", "", str(v).strip()).replace("Z", "+00:00")
        d = datetime.fromisoformat(s)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _days(ts, now):
    d = _ts(ts)
    return None if d is None or d.year < 2000 else (now - d).days


def _names(labels, n=6):
    labels = sorted(set(labels))
    return ", ".join(labels[:n]) + (f" and {len(labels) - n} more" if len(labels) > n else "")


def _gb(b):
    return f"{b / GB:.1f} GB"


# ---------------------------------------------------------------- docker
def docker_findings(dk: dict, now) -> list:
    out = []
    cs = dk.get("containers") or []
    if dk.get("errors") and not cs:
        return [_f("high", "Couldn't read Docker", "Stack Check got no answer from the Docker API, so containers weren't checked.",
                   "Check the socket-proxy container is running and DOCKER_GID in .env matches `stat -c %g /var/run/docker.sock`, then run again.",
                   "setup")]
    lab = {c["id"]: catalog.label(c.get("image"), c.get("name")) for c in cs}
    images = dk.get("images") or {}

    restarting = [lab[c["id"]] for c in cs if c.get("state") == "restarting" or (c.get("state") == "running" and c.get("restart_count", 0) >= 5)]
    if restarting:
        out.append(_f("high", f"{len(restarting)} container(s) crash-looping", _names(restarting),
                      "Check `docker logs <container> --tail 100`. Common causes: a bad config value, a missing volume, or a dependency that isn't up yet (add depends_on with condition: service_healthy).",
                      "containers"))
    unhealthy = [lab[c["id"]] for c in cs if c.get("health") == "unhealthy"]
    if unhealthy:
        out.append(_f("high", f"{len(unhealthy)} container(s) failing healthchecks", _names(unhealthy),
                      "`docker inspect --format '{{json .State.Health}}' <container>` shows the failing probe. A restart often clears it; if it comes back, the logs say why.",
                      "containers"))
    oom = [lab[c["id"]] for c in cs if c.get("oom_killed")]
    if oom:
        out.append(_f("high", f"{len(oom)} container(s) killed for running out of memory", _names(oom),
                      "Raise mem_limit for it (or remove the limit), or find what's leaking. OOM kills during imports or scans corrupt databases.",
                      "containers"))
    crashed = [lab[c["id"]] for c in cs if c.get("state") == "exited" and (c.get("exit_code") or 0) not in (0, 137, 143)
               and c.get("restart_policy") not in ("no", "", None)]
    if crashed:
        out.append(_f("high", f"{len(crashed)} container(s) stopped with an error", _names(crashed),
                      "They have a restart policy but are down. `docker logs` shows the last error; `docker compose up -d` brings them back once fixed.",
                      "containers"))

    old = []
    latest_pinned = []
    for c in cs:
        L = lab[c["id"]]
        img = images.get(c.get("image_id")) or {}
        age = _days(img.get("created"), now)
        if age is not None and age > 180 and not L.startswith("custom app"):
            old.append(f"{L} ({age // 30} mo)")
        if L in catalog.PIN_THESE and catalog.tag(c.get("image")) in ("latest", "release"):
            latest_pinned.append(L)
    if old:
        out.append(_f("low", f"{len(old)} image(s) older than 6 months", _names(old, 8),
                      "Old images miss security and bug fixes. Check each app's release notes (see Stack Radar below), then `docker compose pull && docker compose up -d`.",
                      "updates"))
    if latest_pinned:
        out.append(_f("medium", "Immich runs on a floating tag", _names(latest_pinned),
                      "Immich ships breaking changes often and the server, ML and database must match. Pin IMMICH_VERSION to a specific release (e.g. v2.x.y) and update deliberately.",
                      "updates"))

    sock = [lab[c["id"]] for c in cs if c.get("docker_sock") and lab[c["id"]] not in catalog.SOCK_OK]
    if sock:
        out.append(_f("medium", f"{len(sock)} app(s) can control Docker", _names(sock),
                      "Mounting docker.sock gives root on the host. Remove it, or put a docker-socket-proxy in front with only the permissions the app needs.",
                      "security"))
    rw_sock = [lab[c["id"]] for c in cs if c.get("docker_sock_rw") and lab[c["id"]] in catalog.SOCK_OK and lab[c["id"]] != "socket proxy"]
    if rw_sock:
        out.append(_f("low", f"{len(rw_sock)} tool(s) have read-write Docker access", _names(rw_sock),
                      "Fine if you use them to manage containers. If they only watch, switch to a read-only socket proxy.",
                      "security"))
    priv = [lab[c["id"]] for c in cs if c.get("privileged") and lab[c["id"]] not in ("Home Assistant", "socket proxy")]
    if priv:
        out.append(_f("medium", f"{len(priv)} container(s) running privileged", _names(priv),
                      "privileged: true disables isolation. For GPU transcoding, pass just the device (devices: - /dev/dri:/dev/dri) instead.",
                      "security"))
    db = []
    for c in cs:
        for p in c.get("ports") or []:
            if p.get("container") in catalog.DB_PORTS and p.get("host_ip") in ("0.0.0.0", "::", "", None):
                db.append(f"{catalog.DB_PORTS[p['container']]} ({lab[c['id']]})")
    if db:
        out.append(_f("high", f"{len(db)} database/API port(s) open to the whole network", _names(db),
                      "Apps reach their database over the compose network, so the port doesn't need publishing. Delete the ports: entry, or bind it to 127.0.0.1.",
                      "security"))
    long_running = [lab[c["id"]] for c in cs if c.get("state") == "running" and not c.get("has_healthcheck")
                    and not lab[c["id"]].startswith("custom app")]
    if len(long_running) >= 5:
        out.append(_f("low", f"{len(long_running)} services have no healthcheck", _names(long_running, 8),
                      "Without one, Docker (and Caretaker) can't tell a hung app from a working one. Add a healthcheck: block that curls the app's status URL.",
                      "containers"))

    df = dk.get("df") or {}
    junk = []
    if (df.get("dangling_bytes") or 0) > 2 * GB:
        junk.append(f"{_gb(df['dangling_bytes'])} of old images")
    if (df.get("build_cache_bytes") or 0) > 5 * GB:
        junk.append(f"{_gb(df['build_cache_bytes'])} of build cache")
    if (df.get("unused_volume_bytes") or 0) > 1 * GB:
        junk.append(f"{df['unused_volumes']} unused volume(s), {_gb(df['unused_volume_bytes'])}")
    if junk:
        out.append(_f("low", "Docker is holding space you can reclaim", "; ".join(junk),
                      "`docker image prune` for old images, `docker builder prune` for build cache. Check unused volumes with `docker volume ls -f dangling=true` before removing: they can hold data.",
                      "cleanup"))
    return out


# ---------------------------------------------------------------- immich
def immich_findings(im: dict, dk: dict, now) -> list:
    out = []
    if im.get("errors") and not im.get("version"):
        return [_f("high", "Couldn't reach Immich", "No answer from its API, so Immich wasn't checked.",
                   "Check IMMICH_URL (use the container name if Stack Check shares its network) and that IMMICH_API_KEY belongs to an admin.",
                   "setup")]
    ml = [c for c in (dk.get("containers") or []) if catalog.label(c.get("image")) == "Immich ML"]
    if ml and any(c.get("state") != "running" or c.get("health") == "unhealthy" for c in ml):
        out.append(_f("high", "Immich machine learning is down",
                      "Smart search, face recognition and duplicate detection stop working, and their jobs pile up as failed.",
                      "Restart the immich_machine_learning container and check its logs; it often runs out of memory on first model download.",
                      "immich"))
    q = im.get("queues") or {}
    failed = {k: v.get("failed", 0) for k, v in q.items() if (v.get("failed") or 0) > 0}
    if failed:
        tot = sum(failed.values())
        out.append(_f("medium" if tot < 500 else "high", f"{tot} failed Immich jobs",
                      ", ".join(f"{k}: {v}" for k, v in sorted(failed.items(), key=lambda kv: -kv[1])[:6]),
                      "Administration > Jobs: run the failed queues again ('Missing'). Failures in thumbnail or metadata jobs usually mean unreadable files or the ML container was down.",
                      "immich"))
    stuck = [k for k, v in q.items() if (v.get("waiting") or 0) > 1000 and not v.get("active") and not v.get("paused")]
    if stuck:
        out.append(_f("medium", f"{len(stuck)} Immich queue(s) stuck", ", ".join(stuck),
                      "Lots waiting, nothing running. Restart immich_server; if it persists, check Redis/Valkey is healthy.",
                      "immich"))
    paused = [k for k, v in q.items() if v.get("paused")]
    if paused:
        out.append(_f("low", f"{len(paused)} Immich queue(s) paused", ", ".join(paused),
                      "Resume them in Administration > Jobs unless you paused them on purpose.", "immich"))
    pct = (im.get("storage") or {}).get("percent")
    if pct is not None and pct >= 80:
        out.append(_f("high" if pct >= 90 else "medium", f"Photo storage {pct:.0f}% full",
                      "Uploads fail and the database can corrupt when the disk fills.",
                      "Free space or move UPLOAD_LOCATION to a bigger disk; check Administration > Storage Template isn't duplicating files.",
                      "immich"))
    dumps = im.get("dumps")
    dbb = im.get("db_backup") or {}
    if dumps is not None:
        age = _days(dumps.get("newest"), now)
        if not dumps.get("count"):
            out.append(_f("critical", "No Immich database backups found",
                          "Your photos are files, but albums, faces, edits and metadata live in the database.",
                          "Administration > Settings > Backup Settings: enable database dumps, and copy the backups folder off this machine.",
                          "backups"))
        elif age is not None and age > 3:
            out.append(_f("high", f"Newest Immich database backup is {age} days old", "Dumps should run daily.",
                          "Check Backup Settings is enabled and the server was running at the scheduled time.", "backups"))
    elif dbb.get("enabled") is False:
        out.append(_f("critical", "Immich database backups are turned off",
                      "Albums, faces and metadata would be lost with the database.",
                      "Administration > Settings > Backup Settings: enable database dumps, then copy them off this machine.",
                      "backups"))
    return out


# ---------------------------------------------------------------- jellyfin
def jellyfin_findings(jf: dict) -> list:
    out = []
    if jf.get("errors") and not jf.get("version"):
        return [_f("high", "Couldn't reach Jellyfin", "No answer from its API, so Jellyfin wasn't checked.",
                   "Check JELLYFIN_URL and create an API key in Dashboard > API Keys.", "setup")]
    if jf.get("pending_restart"):
        out.append(_f("medium", "Jellyfin is waiting for a restart", "Plugin or setting changes don't apply until it restarts.",
                      "Restart the jellyfin container when nobody is watching.", "jellyfin"))
    failed = [t["name"] for t in jf.get("tasks") or [] if t.get("last_status") in ("Failed", "Aborted") and not t.get("hidden")]
    if failed:
        out.append(_f("medium", f"{len(failed)} Jellyfin scheduled task(s) failed last run", _names(failed),
                      "Dashboard > Scheduled Tasks, run it again and check Dashboard > Logs. Library scan failures are usually a missing mount or permissions.",
                      "jellyfin"))
    bad = [f"{p['name']} ({p['status']})" for p in jf.get("plugins") or [] if p.get("status") in ("Malfunctioned", "NotSupported")]
    if bad:
        out.append(_f("high", f"{len(bad)} Jellyfin plugin(s) broken", _names(bad),
                      "Update or uninstall them in Dashboard > Plugins. A broken plugin can stop playback or scans after an upgrade.",
                      "jellyfin"))
    sup = [p["name"] for p in jf.get("plugins") or [] if p.get("status") == "Superceded"]
    if sup:
        out.append(_f("low", f"{len(sup)} old plugin version(s) left installed", _names(sup),
                      "Remove the superseded copies in Dashboard > Plugins; duplicates confuse the plugin loader.", "jellyfin"))
    if jf.get("hw_accel") in (None, "none", "None", ""):
        out.append(_f("low", "Jellyfin transcodes on the CPU", "Hardware acceleration is off.",
                      "If the host has an Intel/AMD iGPU or NVIDIA card, pass the device to the container and pick QSV/VAAPI/NVENC in Dashboard > Playback.",
                      "jellyfin"))
    return out


# ---------------------------------------------------------------- arr
def arr_findings(arr: dict, now) -> list:
    out = []
    low_disk = []
    for app, a in arr.items():
        name = app.capitalize()
        if a.get("errors") and not a.get("version"):
            out.append(_f("high", f"Couldn't reach {name}", "Stack Check got no answer from its API.",
                          f"Check the {name} container is running and the URL/API key in Stack Check's .env.", "arr"))
            continue
        for h in a.get("health") or []:
            title, fix = rewrite(app, h.get("source") or "", h.get("count") or 1)
            sev = "high" if h.get("type") == "error" else "medium" if h.get("type") == "warning" else "low"
            if h.get("source") == "UpdateCheck":
                sev = "low"
            out.append(_f(sev, f"{name}: {title}", f"{name} health check ({h.get('type')}).", fix, "arr"))
        bad_roots = sum(1 for r in a.get("root_folders") or [] if not r.get("accessible"))
        flagged = any(h.get("source") == "RootFolderCheck" for h in a.get("health") or [])
        if bad_roots and not flagged:
            out.append(_f("high", f"{name}: {bad_roots} root folder(s) not accessible", "Imports to it will fail.",
                          "The volume isn't mounted or the container user can't write to it. Check the compose volumes and PUID/PGID.",
                          "arr"))
        for d in a.get("disks") or []:
            free = d["free"] / d["total"] if d.get("total") else 1
            if free < 0.2:
                low_disk.append((free, d["total"], name))
        qs = (a.get("queue") or {}).get("status") or {}
        stuck = (qs.get("warning") or 0) + (qs.get("error") or 0)
        if stuck >= 3:
            out.append(_f("medium" if stuck < 20 else "high", f"{name}: {stuck} downloads stuck in the queue",
                          f"{qs.get('warning', 0)} warning, {qs.get('error', 0)} error.",
                          f"Activity > Queue in {name}. Usually an import blocked by a path mismatch or a sample/unsupported file; fix the cause, then remove and blocklist the rest. Cleanuparr can automate this.",
                          "arr"))
        b = a.get("backups") or []
        age = _days(b[0], now) if b else None
        if not b or (age is not None and age > 14):
            out.append(_f("medium", f"{name}: no recent built-in backup",
                          f"Last backup: {'never' if not b else f'{age} days ago'}.",
                          "System > Backup > Backup Now, and make sure the Backups folder in its config volume is copied off this machine.",
                          "backups"))
    seen = set()
    for free, total, name in sorted(low_disk):
        if total in seen:
            continue
        seen.add(total)
        sev = "critical" if free < 0.05 else "high" if free < 0.1 else "medium"
        out.append(_f(sev, f"Media disk {free * 100:.0f}% free ({_gb(total)})", f"Reported by {name}.",
                      "Downloads and imports fail when it fills. Delete watched or unwanted media, tighten quality profiles, or add a disk.",
                      "storage"))
    return out


# ---------------------------------------------------------------- radar
def radar_findings(radar: dict) -> list:
    out = []
    for app, r in (radar or {}).items():
        if r.get("verdict") == "read_first":
            out.append(_f("medium", f"{app}: {r['behind']} release(s) behind, with breaking changes",
                          f"Running {r['running']}, latest {r['latest']}. Breaking changes in {', '.join(r['breaking_in'][:4])}.",
                          "Read the breaking changes in Stack Radar below before pulling the new image.", "updates"))
        elif r.get("verdict") == "behind" and r.get("behind", 0) >= 3:
            out.append(_f("low", f"{app}: {r['behind']} releases behind", f"Running {r['running']}, latest {r['latest']}.",
                          "No breaking changes flagged. Pull the new image when convenient.", "updates"))
    return out


def analyze(raw: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    dk = raw.get("docker") or {}
    findings = docker_findings(dk, now)
    if raw.get("immich"):
        findings += immich_findings(raw["immich"], dk, now)
    if raw.get("jellyfin"):
        findings += jellyfin_findings(raw["jellyfin"])
    if raw.get("arr"):
        findings += arr_findings(raw["arr"], now)
    findings += radar_findings(raw.get("radar") or {})
    findings.sort(key=lambda f: SEV_ORDER[f["severity"]])

    weights = {"critical": (20, 60), "high": (6, 36), "medium": (3, 18), "low": (1, 6)}
    penalty = sum(min(cap, w * sum(1 for f in findings if f["severity"] == sev)) for sev, (w, cap) in weights.items())
    cs = dk.get("containers") or []
    services = {}
    for key in ("immich", "jellyfin"):
        if (raw.get(key) or {}).get("version"):
            services[key] = raw[key]["version"]
    for app, a in (raw.get("arr") or {}).items():
        if a.get("version"):
            services[app] = a["version"]
    return {
        "score": max(0, 100 - penalty),
        "container_count": len(cs),
        "running_count": sum(1 for c in cs if c.get("state") == "running"),
        "unhealthy_count": sum(1 for c in cs if c.get("health") == "unhealthy"),
        "services": services,
        "docker_version": (dk.get("info") or {}).get("server_version"),
        "findings": findings,
    }
