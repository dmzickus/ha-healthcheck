"""Immich: version, job queues, storage, DB-dump backups. Needs an admin API key (stays local).

Immich renamed some endpoints over time (jobs -> queues in 2.x), so every call tries the newer
path first and falls back. Nothing about assets, people or albums is read.
"""
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from ..http import request


def _get(base, key, *paths):
    last = None
    for p in paths:
        try:
            return request(base + p, {"x-api-key": key})
        except Exception as e:
            last = e
    raise last


def _queues(base, key) -> dict:
    """Return {queue_name: {active, waiting, failed, delayed, paused}} whatever the API shape."""
    try:
        data = _get(base, key, "/api/queues")
        if isinstance(data, list):  # 2.x: [{name, statistics:{...}, isPaused}]
            return {q.get("name"): {**(q.get("statistics") or {}), "paused": q.get("isPaused", False)} for q in data}
    except Exception:
        pass
    data = _get(base, key, "/api/jobs")  # 1.x/early 2.x: {name: {jobCounts, queueStatus}}
    out = {}
    for name, q in (data or {}).items():
        counts = q.get("jobCounts") or {}
        out[name] = {**counts, "paused": (q.get("queueStatus") or {}).get("isPaused", False) or counts.get("paused", 0) > 0}
    return out


def collect() -> dict | None:
    base = os.environ.get("IMMICH_URL", "").rstrip("/")
    key = os.environ.get("IMMICH_API_KEY", "")
    if not base or not key:
        return None
    out: dict = {"errors": []}
    try:
        v = _get(base, key, "/api/server/version")
        out["version"] = f"{v['major']}.{v['minor']}.{v['patch']}"
    except Exception as e:
        out["errors"].append(f"version: {e}")
    try:
        out["queues"] = _queues(base, key)
    except Exception as e:
        out["errors"].append(f"queues: {e}")
    try:
        s = _get(base, key, "/api/server/storage")
        out["storage"] = {"percent": s.get("diskUsagePercentage"), "size": s.get("diskSizeRaw"), "used": s.get("diskUseRaw")}
    except Exception as e:
        out["errors"].append(f"storage: {e}")
    try:
        cfg = _get(base, key, "/api/system-config")
        db = ((cfg.get("backup") or {}).get("database") or {})
        out["db_backup"] = {"enabled": db.get("enabled"), "keep": db.get("keepLastAmount")}
    except Exception as e:
        out["errors"].append(f"system-config: {e}")
    # Optional: the dump folder mounted read-only, to confirm dumps are actually landing.
    bdir = os.environ.get("IMMICH_BACKUPS_DIR")
    if bdir and Path(bdir).is_dir():
        dumps = [p for p in Path(bdir).iterdir() if re.match(r"immich-db-backup-.*\.sql(\.gz)?$", p.name)]
        newest = max((p.stat().st_mtime for p in dumps), default=None)
        out["dumps"] = {"count": len(dumps),
                        "newest": datetime.fromtimestamp(newest, timezone.utc).isoformat() if newest else None}
    return out
