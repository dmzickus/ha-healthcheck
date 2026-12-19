"""Jellyfin: version, pending restart, scheduled task results, plugin status. API key stays local.
Library names, users and items are never read."""
import os

from ..http import request


def collect() -> dict | None:
    base = os.environ.get("JELLYFIN_URL", "").rstrip("/")
    key = os.environ.get("JELLYFIN_API_KEY", "")
    if not base or not key:
        return None
    h = {"Authorization": f'MediaBrowser Token="{key}"', "X-Emby-Token": key}
    out: dict = {"errors": []}
    try:
        i = request(base + "/System/Info", h)
        out.update(version=i.get("Version"), pending_restart=i.get("HasPendingRestart"),
                   update_available=i.get("HasUpdateAvailable"))
    except Exception as e:
        out["errors"].append(f"info: {e}")
    try:
        out["tasks"] = [{
            "id": t.get("Id"), "key": t.get("Key"), "name": t.get("Name"), "category": t.get("Category"),
            "state": t.get("State"), "hidden": t.get("IsHidden"),
            "last_status": (t.get("LastExecutionResult") or {}).get("Status"),
            "last_end": (t.get("LastExecutionResult") or {}).get("EndTimeUtc"),
        } for t in request(base + "/ScheduledTasks", h) or []]
    except Exception as e:
        out["errors"].append(f"tasks: {e}")
    try:
        out["plugins"] = [{"name": p.get("Name"), "version": p.get("Version"), "status": p.get("Status")}
                          for p in request(base + "/Plugins", h) or []]
    except Exception as e:
        out["errors"].append(f"plugins: {e}")
    try:
        enc = request(base + "/System/Configuration/encoding", h)
        out["hw_accel"] = enc.get("HardwareAccelerationType")
    except Exception as e:
        out["errors"].append(f"encoding: {e}")
    try:
        out["active_streams"] = sum(1 for s in request(base + "/Sessions", h) or [] if s.get("NowPlayingItem"))
    except Exception as e:
        out["errors"].append(f"sessions: {e}")
    return out
