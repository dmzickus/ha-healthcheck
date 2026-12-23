"""Things-went-wrong alerts (Caretaker).

Every hour the add-on takes a small snapshot of the setup and compares it with the last one. When
something newly breaks, it tells the owner in Home Assistant (with real names, since that never leaves
the house) and starts an agent investigation so a plan is ready to approve. The server is only asked
to send a short email, and that email is scrubbed: it names kinds of problems, not devices or people.

Problems watched:
- an integration that was loading fine now fails to (seen on two checks in a row, so restarts don't alert)
- an app that was running stopped (also two checks in a row)
- 10+ more entities of one integration went unavailable since the last check
- no automatic backup in 3 days (only if automatic backups are set up)
- disk over 90% full
- a new repair issue
Each problem alerts once, then stays quiet for 24h (or until it clears and comes back).
"""
import json
import os
import random
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import agent_tools as T

STATE_FILE = Path(os.environ.get("WATCH_STATE", "/data/watch.json"))
EVERY = 3600
COOLDOWN = 24 * 3600
UNAVAILABLE_JUMP = 10
BACKUP_DAYS = 3
DISK_PCT = 90
NOTIFICATION_ID = "ha_healthcheck_caretaker_alert"


def _now():
    return datetime.now(timezone.utc)


def load() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


def save(st: dict):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(STATE_FILE)


def _apps(reg: dict) -> dict:
    """{slug: {"name", "state"}} of the installed apps; {} when the Supervisor can't be asked."""
    from .collect import _supervisor
    out = {}
    for e, x in reg.items():
        slug = str((x or {}).get("unique_id") or "").removesuffix("_version_latest")
        if e.startswith("update.") and x.get("platform") == "hassio" and not slug.startswith("home_assistant_"):
            info = _supervisor(f"/addons/{slug}/info")
            if isinstance(info, dict) and info.get("state"):
                out[slug] = {"name": str(info.get("name") or slug)[:80], "state": info["state"]}
    return out


def snapshot(ha, disk=None) -> dict:
    entries = T._entries(ha)
    reg = T._registry(ha)
    unav = {}
    for eid, s in T._states(ha).items():
        if s.get("state") == "unavailable":
            ce = (reg.get(eid) or {}).get("config_entry_id")
            if ce and not (reg.get(eid) or {}).get("disabled_by"):
                unav[ce] = unav.get(ce, 0) + 1
    b = ha.ws({"type": "backup/info"}) or {}
    repairs = (ha.ws({"type": "repairs/list_issues"}) or {}).get("issues", [])
    return {
        "at": _now().isoformat(timespec="seconds"),
        "entries": {e: {"state": x.get("state"), "title": x.get("title") or x.get("domain")}
                    for e, x in entries.items() if not x.get("disabled_by")},
        "unavailable": unav,
        "apps": _apps(reg),
        "last_auto_backup": b.get("last_completed_automatic_backup"),
        "auto_backups": bool((b.get("backups") or []) or b.get("last_completed_automatic_backup")),
        "repairs": sorted(f"{x.get('domain')}.{x.get('issue_id')}" for x in repairs if not x.get("dismissed_version")),
        "disk_pct": disk,
    }


BAD = {"setup_error", "setup_retry", "failed_unload", "migration_error"}


def problems(prev: dict | None, cur: dict, pending: dict) -> tuple[list[dict], dict]:
    """New problems between two snapshots. pending carries integrations that failed once (need 2 checks)."""
    out, nxt = [], {}
    if not prev:
        return out, nxt
    for e, x in cur["entries"].items():
        was = (prev["entries"].get(e) or {}).get("state")
        if x["state"] in BAD and was not in BAD:
            nxt[e] = True                       # first sighting: wait one more check
        elif x["state"] in BAD and pending.get(e):
            out.append({"key": f"integration:{e}", "kind": "integration",
                        "text": f"{x['title']} stopped working ({x['state'].replace('_', ' ')})"})
        elif x["state"] in BAD and was in BAD:
            pass                                # was already broken before we watched
    for a, x in (cur.get("apps") or {}).items():
        was = ((prev.get("apps") or {}).get(a) or {}).get("state")
        if x["state"] != "started" and was == "started":
            nxt[f"app:{a}"] = True              # may just be updating or restarting: wait one more check
        elif x["state"] != "started" and pending.get(f"app:{a}"):
            out.append({"key": f"app:{a}", "kind": "app", "text": f"The app {x['name']} isn't running anymore"})
    for e, n in cur["unavailable"].items():
        jump = n - prev["unavailable"].get(e, 0)
        if jump >= UNAVAILABLE_JUMP and e not in nxt:
            t = (cur["entries"].get(e) or {}).get("title") or "an integration"
            out.append({"key": f"unavailable:{e}", "kind": "unavailable", "text": f"{jump} entities from {t} went unavailable"})
    if cur["auto_backups"] and cur["last_auto_backup"]:
        try:
            age = _now() - datetime.fromisoformat(str(cur["last_auto_backup"]).replace("Z", "+00:00"))
            if age > timedelta(days=BACKUP_DAYS):
                out.append({"key": "backup", "kind": "backup", "text": f"No automatic backup for {age.days} days"})
        except ValueError:
            pass
    if cur.get("disk_pct") is not None and cur["disk_pct"] >= DISK_PCT:
        out.append({"key": "disk", "kind": "disk", "text": f"Disk is {cur['disk_pct']}% full"})
    for r in sorted(set(cur["repairs"]) - set(prev.get("repairs") or [])):
        out.append({"key": f"repair:{r}", "kind": "repair", "text": f"New repair issue: {r.split('.', 1)[0]}"})
    return out, nxt


def _disk():
    try:
        from .collect import _supervisor
        h = _supervisor("/host/info") or {}
        tot, used = float(h.get("disk_total") or 0), float(h.get("disk_used") or 0)
        return round(used * 100 / tot) if tot else None
    except Exception:
        return None


def notify_local(text: str):
    from .collect import rest_post
    rest_post("/api/services/persistent_notification/create", {
        "notification_id": NOTIFICATION_ID, "title": "Caretaker found a problem",
        "message": text + "\n\nOpen **Health Check** in the sidebar to see the plan. Nothing changes until you approve it."})


def notify_server(key: str, kinds: list[str], steps: int, needs_human: int):
    """Scrubbed email via the server: only problem kinds and counts, never names."""
    from .agent import _post
    _post(key, "/api/agent/notify", {"kinds": sorted(set(kinds)), "steps": steps, "needs_human": needs_human})


def check_once(key: str, *, ha=None, disk=_disk, investigate=None, local=notify_local, server=notify_server, now=None) -> list[dict]:
    ha = ha or T.HA()
    st = load()
    cur = snapshot(ha, disk())
    found, pending = problems(st.get("last"), cur, st.get("pending") or {})
    t = now or time.time()
    told = {k: v for k, v in (st.get("told") or {}).items() if t - v < COOLDOWN}
    # A problem that cleared can alert again when it comes back.
    still = {p["key"] for p in found}
    fresh = [p for p in found if p["key"] not in told]
    st.update(last=cur, pending=pending, told={**{k: v for k, v in told.items() if k in still}, **{p["key"]: t for p in fresh}})
    save(st)
    if not fresh:
        return []
    text = "\n".join(f"- {p['text']}" for p in fresh)
    try:
        local(text)
    except Exception:
        traceback.print_exc()
    steps = needs = 0
    try:
        from . import agent
        s = (investigate or agent.investigate)(key, "alert", "These just went wrong:\n" + text)
        plan = (s or {}).get("plan") or {}
        steps = sum(1 for x in plan.get("steps", []) if x.get("status") == "pending")
        needs = len(plan.get("needs_human") or [])
    except RuntimeError:
        pass   # the agent is already busy; the local notification still went out
    except Exception:
        traceback.print_exc()
    try:
        server(key, [p["kind"] for p in fresh], steps, needs)
    except Exception:
        traceback.print_exc()
    print(f"[watch] alerted: {', '.join(p['key'] for p in fresh)}", flush=True)
    return fresh


def loop(key: str):
    time.sleep(random.uniform(300, 900))
    while True:
        try:
            check_once(key)
        except Exception:
            traceback.print_exc()
        time.sleep(EVERY + random.uniform(0, 300))


def start(key: str):
    threading.Thread(target=loop, args=(key,), daemon=True).start()
