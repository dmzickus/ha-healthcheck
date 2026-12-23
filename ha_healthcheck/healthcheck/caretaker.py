"""Caretaker: weekly check, proposed fixes, apply only what the owner approves.

Safety model
- The add-on decides what *could* be fixed (plan). Only a small whitelist of action types exists.
- Targets (entry ids, entity lists) stay on this machine. The server sees titles and action ids.
- The server can only answer "approved" for an action id this add-on proposed. It can't add actions.
- Before executing, the add-on collects fresh data and re-checks the action's precondition.
- Every change is logged locally, with an undo for anything reversible.
- Nothing that something else uses (automation, script, scene, helper, dashboard) is removed or disabled.
- Remote (email) approvals are capped per day, so one bad email can't cascade.
- The server can pause fixes or turn off a fix type for everyone (kill switch). It can only
  restrict: a policy can never add or widen an action.
- Requires Home Assistant 2025.1+; older versions get no proposals at all.
"""
import hashlib
import json
import os
import threading
import time
import traceback
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .payload import build
from .redact import scrub

VERSION = "0.13.1"       # keep in sync with config.yaml (tested)
DEAD_DAYS = 14          # unavailable this long before we offer to disable
MAX_PER_ACTION = 25     # blast radius per fix
MAX_REMOTE_PER_DAY = 5  # fixes applied from email approvals per 24h
MIN_HA = (2025, 1)
CHECK_EVERY = timedelta(days=7)
POLL_EVERY = int(os.environ.get("CARETAKER_POLL_SECONDS", 15 * 60))

def _ver(v) -> tuple:
    """HA's YYYY.M[.P...] as (YYYY, M); anything else is (0, 0), which the gate refuses."""
    if not isinstance(v, str):
        return (0, 0)
    parts = v.split(".")
    try:
        return (int(parts[0]), int("".join(c for c in parts[1] if c.isdigit()) or "x")) if len(parts) >= 2 else (0, 0)
    except Exception:
        return (0, 0)


def _semver(v) -> tuple:
    parts = (str(v).split(".") + ["0", "0", "0"])[:3]
    try:
        return tuple(int("".join(c for c in x if c.isdigit()) or 0) for x in parts)
    except Exception:
        return (0, 0, 0)


TYPES = {
    "create_backup": {"risk": "none", "reversible": False},
    "reload_integration": {"risk": "none", "reversible": False},
    "remove_orphans": {"risk": "low", "reversible": False},
    "disable_dead_entities": {"risk": "low", "reversible": True},
}


def _now():
    return datetime.now(timezone.utc)


def _aid(kind: str, target) -> str:
    return hashlib.sha256(json.dumps([kind, target], sort_keys=True).encode()).hexdigest()[:12]


def _act(kind, title, why, target):
    return {"id": _aid(kind, target), "type": kind, "title": title, "why": why, "target": target, **TYPES[kind]}


def _parse(ts):
    if not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return None


# ---------- planning (pure) ----------
def _rows(v, key):
    """Keep only dicts with a string `key`. HA response shapes can change between versions."""
    return [x for x in v if isinstance(x, dict) and isinstance(x.get(key), str)] if isinstance(v, list) else []


def _clean(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    out = dict(raw)
    out["states"] = _rows(raw.get("states"), "entity_id")
    out["config_entries"] = _rows(raw.get("config_entries"), "entry_id")
    out["entity_registry"] = _rows(raw.get("entity_registry"), "entity_id")
    out["system_log"] = [x for x in raw.get("system_log") or [] if isinstance(x, dict)] if isinstance(raw.get("system_log"), list) else []
    bi = raw.get("backup_info")
    out["backup_info"] = bi if isinstance(bi, dict) else None
    r = raw.get("references")
    out["references"] = r if isinstance(r, dict) else None
    if out["references"] is None:
        out.pop("references")
    for s in out["states"]:
        if not isinstance(s.get("attributes"), dict):
            s["attributes"] = {}
    return out


def plan(raw: dict, now: datetime | None = None, seen: dict | None = None) -> list[dict]:
    """seen: entity_id -> when Caretaker first saw it unavailable (survives HA restarts,
    which reset last_changed). Without it, fall back to last_changed."""
    now = now or _now()
    raw = _clean(raw)
    seen = seen if isinstance(seen, dict) else (None if seen is None else {})
    acts = []
    if _ver(((raw.get("config") or {}) if isinstance(raw.get("config"), dict) else {}).get("version")) < MIN_HA:
        return []  # unknown or too old: never propose writes
    states = {s["entity_id"]: s for s in raw.get("states") or []}
    entries = {e["entry_id"]: e for e in raw.get("config_entries") or []}
    registry = raw.get("entity_registry") or []

    # Backups: stale or missing -> make one now with the owner's automatic settings.
    last = _parse((raw.get("backup_info") or {}).get("last_completed_automatic_backup") or "")
    if raw.get("backup_info") is not None and (not last or now - last > timedelta(days=7)):
        acts.append(_act("create_backup", "Make a backup now",
                         "Your last automatic backup is missing or more than a week old. This uses your automatic-backup "
                         "settings, so it counts toward how many backups you keep (the oldest may be replaced).", {}))

    # Integrations stuck retrying: a reload often clears it after a device comes back.
    for eid, e in entries.items():
        if e.get("state") in ("setup_retry", "setup_error"):
            name = e.get("title") or e.get("domain")
            acts.append(_act("reload_integration", f"Reload {name}",
                             f"It's stuck in '{e['state']}'. A reload retries setup; nothing is deleted.",
                             {"entry_id": eid, "name": name}))

    # Orphans: the integration is gone, or it's loaded but no longer provides the entity
    # ("Not provided" in the UI, restored: true). Skip entities of integrations that are still
    # starting or retrying, since those are restored temporarily.
    orphans = set()
    for r in registry:
        ce = r.get("config_entry_id")
        if ce and ce not in entries:
            orphans.add(r["entity_id"])
    for eid, s in states.items():
        if s.get("state") == "unavailable" and (s.get("attributes") or {}).get("restored"):
            ce = next((r.get("config_entry_id") for r in registry if r["entity_id"] == eid), None)
            if not ce or ce not in entries or entries[ce].get("state") == "loaded":
                orphans.add(eid)
    # Keep anything still used somewhere, and anything whose integration is logging problems
    # (it may be about to come back).
    refs = raw.get("references")
    noisy = _noisy_domains(raw)
    reg = {r["entity_id"]: r for r in registry}
    def keep(e):
        if refs is None and raw.get("_live"):
            return True  # live run without a reference check: never offer removals
        if (refs or {}).get(e):
            return True
        ce = (reg.get(e) or {}).get("config_entry_id")
        return ce in entries and entries[ce].get("domain") in noisy
    kept = sorted(e for e in orphans if keep(e))
    orphans = sorted(e for e in orphans if e not in kept)[:MAX_PER_ACTION]
    if orphans:
        acts.append(_act("remove_orphans", f"Remove {len(orphans)} entities that no longer exist",
                         "Their integration doesn't provide them anymore (shown as 'Not provided') and nothing uses them. "
                         "If one comes back, Home Assistant re-adds it. Examples: " + ", ".join(orphans[:4])
                         + (f". Kept {len(kept)} that are still used or whose integration is logging errors." if kept else ""),
                         {"entity_ids": orphans}))

    # Long-dead entities, grouped by integration. Disabling is reversible.
    dead: dict[str, list[str]] = {}
    for r in registry:
        if r.get("disabled_by") or r.get("config_entry_id") not in entries:
            continue
        s = states.get(r["entity_id"])
        if not s or s.get("state") != "unavailable":
            continue
        if (s.get("attributes") or {}).get("restored"):
            continue  # handled as an orphan above
        since = _parse((seen or {}).get(r["entity_id"]) or ("" if seen is not None else s.get("last_changed") or ""))
        if since and now - since >= timedelta(days=DEAD_DAYS):
            if (refs is None and raw.get("_live")) or (refs or {}).get(r["entity_id"]):
                continue  # still used somewhere (or we couldn't check): leave it visible
            dead.setdefault(r["config_entry_id"], []).append(r["entity_id"])
    for eid, ents in dead.items():
        ents = sorted(ents)[:MAX_PER_ACTION]
        name = entries[eid].get("title") or entries[eid].get("domain")
        acts.append(_act("disable_dead_entities", f"Disable {len(ents)} dead entities from {name}",
                         f"Unavailable for {DEAD_DAYS}+ days. Disabling hides them and stops polling; you can undo it. "
                         "Examples: " + ", ".join(ents[:4]),
                         {"entry_id": eid, "entity_ids": ents}))
    return acts


def _noisy_domains(raw: dict) -> set:
    out = set()
    for item in _clean(raw)["system_log"]:
        src = item.get("source")
        src = src[0] if isinstance(src, list) else src or ""
        if "components/" in src:
            out.add(src.split("components/")[1].split("/")[0])
        ints = item.get("integrations")
        out.update(i for i in ints if isinstance(i, str)) if isinstance(ints, list) else None
    return out


def candidates(raw: dict, seen: dict | None = None) -> list[str]:
    """Entities the planner would remove or disable before reference/log checks."""
    r = dict(raw, references={}, system_log=[])
    r.pop("_live", None)
    out = []
    for a in plan(r, seen=seen if seen is not None else {}):
        if a["type"] in ("remove_orphans", "disable_dead_entities"):
            out += a["target"]["entity_ids"]
    return sorted(set(out))


orphan_candidates = candidates  # old name


def public(a: dict) -> dict:
    """What the server is allowed to see about an action."""
    return scrub({k: a[k] for k in ("id", "type", "title", "why", "risk", "reversible")})


# ---------- server policy (can only restrict) ----------
def blocked(a: dict, policy: dict | None) -> str | None:
    """Why the server's policy blocks this action right now, if it does."""
    p = policy if isinstance(policy, dict) else {}
    if p.get("paused"):
        return p.get("reason") or "Caretaker fixes are paused for maintenance"
    if a.get("type") in (p.get("disabled_types") or []):
        return "This kind of fix is temporarily turned off"
    if p.get("min_version") and _semver(VERSION) < _semver(p["min_version"]):
        return f"Update the add-on to {p['min_version']} or newer to apply fixes"
    return None


def merge_policy(st: dict, got) -> None:
    if isinstance(got, dict):
        st["policy"] = {"paused": bool(got.get("paused")), "reason": str(got.get("reason") or "")[:200] or None,
                        "disabled_types": [t for t in got.get("disabled_types") or [] if isinstance(t, str)][:10],
                        "min_version": str(got["min_version"])[:20] if got.get("min_version") else None}


def remote_today(st: dict) -> int:
    cut = _now() - timedelta(days=1)
    return sum(1 for l in st["log"] if l.get("by") != "sidebar" and l.get("changed") and (_parse(l.get("at")) or cut) > cut)


# ---------- executing (writes) ----------
def still_valid(a: dict, raw: dict, seen: dict | None = None) -> list[str] | bool:
    """Re-check against fresh data. Returns the subset of targets still eligible (or True/False)."""
    fresh = {x["id"]: x for x in plan(raw, seen=seen)}
    if a["type"] in ("create_backup", "reload_integration"):
        return a["id"] in fresh or any(x["type"] == a["type"] and x["target"] == a["target"] for x in fresh.values())
    pool = {e for x in fresh.values() if x["type"] == a["type"] for e in x["target"]["entity_ids"]}
    return [e for e in a["target"]["entity_ids"] if e in pool]


def execute(a: dict, raw: dict, ws=None, post=None, seen: dict | None = None) -> dict:
    if a["type"] not in TYPES:
        return {"ok": False, "error": "unknown action type"}
    if ws is None or post is None:
        from .collect import rest_post, ws_command
        ws, post = ws or ws_command, post or rest_post
    ok = still_valid(a, raw, seen)
    if not ok:
        return {"ok": False, "error": "no longer needed"}
    t, done = a["type"], []
    try:
        if t == "create_backup":
            ws({"type": "backup/generate_with_automatic_settings"})
            done.append("backup")
        elif t == "reload_integration":
            post(f"/api/config/config_entries/entry/{a['target']['entry_id']}/reload")
            done.append(a["target"]["entry_id"])
        elif t == "remove_orphans":
            for e in ok:
                ws({"type": "config/entity_registry/remove", "entity_id": e})
                done.append(e)
        else:  # disable_dead_entities
            for e in ok:
                ws({"type": "config/entity_registry/update", "entity_id": e, "disabled_by": "user"})
                done.append(e)
    except Exception as e:
        # Record exactly what did change so it can be undone; the rest stays proposed.
        res = {"ok": False, "changed": len(done), "error": str(e)[:200] or type(e).__name__}
        if t == "disable_dead_entities" and done:
            res["undo"] = {"type": "enable_entities", "entity_ids": done}
        return res
    res = {"ok": True, "changed": len(done), "undo": None}
    if t == "disable_dead_entities":
        res["undo"] = {"type": "enable_entities", "entity_ids": done}
    return res


def undo(u: dict, ws=None):
    if ws is None:
        from .collect import ws_command as ws
    for e in u["entity_ids"]:
        ws({"type": "config/entity_registry/update", "entity_id": e, "disabled_by": None})


# ---------- state + server ----------
STATE_FILE = Path(os.environ.get("CARETAKER_STATE", "/data/caretaker.json"))


def load() -> dict:
    st = {"last_check": None, "check_id": None, "actions": [], "log": [], "seen": {}, "synced": True}
    try:
        got = json.loads(STATE_FILE.read_text())
        if isinstance(got, dict):
            st.update({k: v for k, v in got.items() if k not in ("actions", "log", "seen") or isinstance(v, type(st[k]))})
    except Exception:
        pass
    return st


def save(st: dict):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    st["log"] = st["log"][-200:]
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2))
    tmp.replace(STATE_FILE)  # atomic: a crash mid-write can't corrupt the state


def api(path: str, key: str, body=None):
    from .send import server_url
    req = urllib.request.Request(
        server_url() + path, method="POST" if body is not None else "GET",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": f"ha-healthcheck/{VERSION}", "X-Addon-Version": VERSION},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


LOCK = threading.Lock()


def run_check(key: str | None, raw: dict | None = None) -> dict:
    """Collect, plan, store locally, report findings + public actions to the server."""
    if raw is None:
        from .collect import collect, references
        raw = collect()
        raw["_live"] = True
        try:
            raw["references"] = references(candidates(raw, load().get("seen")))
        except Exception:
            traceback.print_exc()  # without references, the planner refuses removals and disables
    with LOCK:
        st = load()
        payload = build(raw)
        now = _now().isoformat(timespec="seconds")
        unav = {x["entity_id"] for x in raw.get("states") or [] if x.get("state") == "unavailable"}
        seen = {e: t for e, t in (st.get("seen") or {}).items() if e in unav}
        seen.update({e: now for e in unav if e not in seen})
        st["seen"] = seen
        acts = plan(raw, seen=seen)
        # Keep the previous check_id until a new check-in succeeds: approvals from the last email
        # still need polling, and action ids are stable, so they still match the new plan.
        st.update(last_check=now, actions=acts, score=payload["analysis"]["score"])
        if raw.get("_live"):
            from .status import publish_score
            publish_score(payload["analysis"]["score"], len(payload["analysis"].get("findings") or []))
        save(st)  # local plan first: the sidebar works even if the server is down
        if key:
            try:
                r = api("/api/caretaker/checkin", key, {**payload, "actions": [public(a) for a in acts]})
                st.update(check_id=r.get("check_id"), synced=True, last_error=None)
                merge_policy(st, r.get("policy"))
            except Exception as e:
                busy = getattr(e, "code", None) == 429
                st.update(synced=False, last_error="server busy, retrying" if busy else f"check-in failed: {str(e)[:150]}")  # loop retries
            save(st)
        return st


def apply(ids: list[str], key: str | None, source: str, raw: dict | None = None) -> list[dict]:
    """Execute approved action ids. Ids not in our own plan are ignored."""
    if raw is None:
        from .collect import collect, references
        raw = collect()
        raw["_live"] = True
        try:
            raw["references"] = references(candidates(raw, load().get("seen")))
        except Exception:
            traceback.print_exc()
    results = []
    with LOCK:
        st = load()
        mine = {a["id"]: a for a in st["actions"]}
        for aid in ids:
            a = mine.get(aid)
            if not a:
                continue
            why = blocked(a, st.get("policy"))
            if not why and source != "sidebar" and remote_today(st) >= MAX_REMOTE_PER_DAY:
                why = "daily limit for email approvals reached; it will apply tomorrow"
            if why:
                results.append({"id": aid, "ok": False, "changed": 0, "error": why, "deferred": True})
                continue
            try:
                res = execute(a, raw, seen=st.get("seen"))
            except Exception as e:
                res = {"ok": False, "error": str(e)[:200]}
            st["log"].append({"at": _now().isoformat(timespec="seconds"), "id": aid, "title": a["title"], "by": source,
                              "ok": res.get("ok", False), "changed": res.get("changed", 0), "error": res.get("error"), "undo": res.get("undo")})
            if res.get("ok"):
                st["actions"] = [x for x in st["actions"] if x["id"] != aid]
            results.append({"id": aid, "ok": res.get("ok", False), "changed": res.get("changed", 0), "error": res.get("error")})
        save(st)
    sent = [r for r in results if not r.get("deferred")]
    if key and st.get("check_id") and sent:
        try:
            api("/api/caretaker/result", key, {"check_id": st["check_id"], "results": sent})
        except Exception:
            traceback.print_exc()
    return results


def _weekly_agent(key: str):
    """The weekly look-over: the agent prepares a plan (never runs it) and the owner gets a short note."""
    try:
        from . import agent
        s = agent.investigate(key, "weekly", "Weekly look-over: anything that should be fixed or cleaned up?")
        plan = (s or {}).get("plan") or {}
        steps = sum(1 for x in plan.get("steps", []) if x.get("status") == "pending")
        if steps:
            from .collect import rest_post
            rest_post("/api/services/persistent_notification/create", {
                "notification_id": "ha_healthcheck_weekly", "title": "Caretaker's weekly look-over",
                "message": f"{plan.get('summary') or ''}\n\n{steps} step{'s' if steps != 1 else ''} ready for you to approve. "
                           "Open **Health Check** in the sidebar. Nothing changes until you approve it."})
    except RuntimeError:
        pass   # busy, or a plan is already waiting for the owner
    except Exception:
        traceback.print_exc()


def loop(key: str):
    """Background thread: weekly check, poll approvals every 15 minutes."""
    while True:
        try:
            st = load()
            last = _parse(st.get("last_check") or "")
            if not last or _now() - last >= CHECK_EVERY or not st.get("synced", True):
                weekly = not last or _now() - last >= CHECK_EVERY
                st = run_check(key)
                if weekly and last:   # not on the very first start: the owner hasn't seen the app yet
                    _weekly_agent(key)
            if st.get("check_id") and st.get("actions"):
                got = api(f"/api/caretaker/approved?check={st['check_id']}", key) or {}
                got = got if isinstance(got, dict) else {}
                if "policy" in got:
                    with LOCK:
                        s2 = load()
                        merge_policy(s2, got["policy"])
                        save(s2)
                ok = got.get("approved")
                ok = [i for i in ok if isinstance(i, str) and len(i) == 12] if isinstance(ok, list) else []
                if ok:
                    apply(ok, key, "email")
        except Exception:
            traceback.print_exc()
        time.sleep(POLL_EVERY)
