"""Sonarr / Radarr / Lidarr / Prowlarr / Readarr health. API keys stay local.

Privacy: titles, indexer names, download clients and paths are dropped HERE, at collection time,
so they can't leak later. Health messages are reduced to their check name plus a count of the
items they list ("Indexers unavailable: a, b" -> 2).
"""
import os
from collections import Counter

from ..http import request

APPS = {"sonarr": "v3", "radarr": "v3", "lidarr": "v1", "prowlarr": "v1", "readarr": "v1"}
NO_LIBRARY = {"prowlarr"}


def _items(msg: str) -> int:
    """How many things a health message lists after its colon."""
    if ":" not in (msg or ""):
        return 1
    tail = msg.split(":", 1)[1]
    return max(1, len([p for p in tail.split(",") if p.strip()]))


def _one(app: str, base: str, key: str) -> dict:
    api = f"{base}/api/{APPS[app]}"
    h = {"X-Api-Key": key}
    out: dict = {"errors": []}
    try:
        s = request(api + "/system/status", h)
        out["version"] = s.get("version")
    except Exception as e:
        out["errors"].append(f"status: {e}")
        return out
    try:
        out["health"] = [{"source": x.get("source"), "type": x.get("type"), "count": _items(x.get("message", ""))}
                         for x in request(api + "/health", h) or []]
    except Exception as e:
        out["errors"].append(f"health: {e}")
    if app not in NO_LIBRARY:
        try:
            seen = set()
            disks = []
            for d in request(api + "/diskspace", h) or []:
                sig = (d.get("totalSpace"), d.get("freeSpace"))
                if not d.get("totalSpace") or sig in seen:
                    continue  # same filesystem reported under several paths
                seen.add(sig)
                disks.append({"free": d["freeSpace"], "total": d["totalSpace"]})
            out["disks"] = disks
        except Exception as e:
            out["errors"].append(f"diskspace: {e}")
        try:
            out["root_folders"] = [{"accessible": r.get("accessible", True), "free": r.get("freeSpace")}
                                   for r in request(api + "/rootfolder", h) or []]
        except Exception as e:
            out["errors"].append(f"rootfolder: {e}")
        try:
            q = request(api + "/queue?pageSize=500", h, timeout=30)
            recs = q.get("records", []) if isinstance(q, dict) else (q or [])
            out["queue"] = {
                "total": len(recs),
                "status": dict(Counter((r.get("trackedDownloadStatus") or "ok").lower() for r in recs)),
                "state": dict(Counter((r.get("trackedDownloadState") or "unknown") for r in recs)),
            }
        except Exception as e:
            out["errors"].append(f"queue: {e}")
    try:
        out["backups"] = sorted((b.get("time") for b in request(api + "/system/backup", h) or [] if b.get("time")), reverse=True)[:3]
    except Exception as e:
        out["errors"].append(f"backup: {e}")
    return out


def collect() -> dict:
    out = {}
    for app in APPS:
        base = os.environ.get(f"{app.upper()}_URL", "").rstrip("/")
        key = os.environ.get(f"{app.upper()}_API_KEY", "")
        if base and key:
            out[app] = _one(app, base, key)
    return out
