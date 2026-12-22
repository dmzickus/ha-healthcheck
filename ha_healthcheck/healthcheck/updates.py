"""Update Radar for custom integrations and dashboard cards: "Will this update break my setup?"

Everything is read from Home Assistant on this machine: the Marketplace's list (HACS before 2026.11),
the update entities and the release notes Home Assistant fetches itself. The verdict is code
(update_rules.py) and is worked out here. The one thing downloaded is a public list of release
summaries, the same file for everybody, so nothing about which projects are installed is sent.
Read-only: this module installs nothing and calls no services.
"""
import json
import os
import re
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import update_rules as R

SEEN_FILE = Path(os.environ.get("UPDATES_SEEN", "/data/updates_seen.json"))
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
SHARED_TTL = 3600
MAX_SHARED = 4_000_000
PAID = {"alerts", "order", "install"}          # Caretaker's side of the split, once it's switched on
_shared: dict = {"at": 0.0, "data": None}
_lock = threading.Lock()


# ---------- free / paid switch ----------
def entitled(feature: str, shared: dict | None, subscribed: bool) -> bool:
    """The list and its verdicts are free, always. The rest is free too until the server turns the
    split on (UPDATE_RADAR_PAID); security warnings never sit behind it."""
    return feature not in PAID or not (shared or {}).get("paid_split") or subscribed


# ---------- the shared list (public release notes, same for everyone) ----------
def clean_shared(b) -> dict | None:
    """Known keys and sizes only. It's our own server, but the text started as someone's release notes."""
    if not isinstance(b, dict) or not isinstance(b.get("projects"), dict):
        return None
    out = {}
    for repo, p in list(b["projects"].items())[:2000]:
        if not REPO.match(str(repo)) or not isinstance(p, dict) or not isinstance(p.get("versions"), list):
            continue
        vs = []
        for v in p["versions"][:12]:
            if not isinstance(v, dict) or not isinstance(v.get("v"), str) or not v["v"]:
                continue
            vs.append({"v": v["v"][:60], "published": _when(v.get("published")), "usable": v.get("usable") is True,
                       "breaking": v.get("breaking") is True, "summary": str(v.get("summary") or "")[:240],
                       "min_ha": v["min_ha"] if re.fullmatch(r"20\d\d\.\d{1,2}(\.\d{1,2})?", str(v.get("min_ha") or "")) else None})
        out[repo.lower()] = vs
    return {"projects": out, "paid_split": b.get("paid_split") is True}


def fetch_shared() -> dict | None:
    """A plain GET of the whole list: no key, no project names, nothing about this setup."""
    from .caretaker import VERSION
    from .send import server_url
    with _lock:
        if _shared["data"] and time.time() - _shared["at"] < SHARED_TTL:
            return _shared["data"]
        req = urllib.request.Request(server_url() + "/api/radar/projects", headers={"User-Agent": f"ha-healthcheck/{VERSION}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read(MAX_SHARED + 1)
            data = clean_shared(json.loads(raw)) if len(raw) <= MAX_SHARED else None
        except (OSError, ValueError):
            data = None
        if data:
            _shared.update(at=time.time(), data=data)
        return data or _shared["data"]


# ---------- reading Home Assistant ----------
def read_ha(ha) -> dict:
    """The installed community projects, the ones dropped from the store, and the update entities."""
    for store in ("marketplace", "hacs"):
        repos, removed = ha.ws_many([{"type": f"{store}/repositories/list"}, {"type": f"{store}/repositories/removed"}])
        if isinstance(repos, list):
            break
    else:
        repos, removed, store = None, None, None
    cfg = ha.get("/api/config") or {}
    states = [s for s in ha.get("/api/states") or [] if isinstance(s, dict) and str(s.get("entity_id", "")).startswith("update.")]
    return {"store": store, "ha_version": cfg.get("version"),
            "repos": None if repos is None else [r for r in repos if isinstance(r, dict) and r.get("installed")],
            "removed": [r for r in removed or [] if isinstance(r, dict)], "states": states}


def _when(v) -> float | None:
    try:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v) if v > 1e9 else None
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


def notes_text(result) -> str | None:
    """What update/release_notes answers: {"release_notes", "messages"} on current Home Assistant, plain text on older ones."""
    if isinstance(result, dict):
        result = result.get("release_notes")
    return result if isinstance(result, str) else None


def _entity_for(full_name: str, states: list) -> dict | None:
    want = f"https://github.com/{full_name}".lower()
    for s in states:
        url = str((s.get("attributes") or {}).get("release_url") or "").lower()
        if url == want or url.startswith(want + "/releases/tag/"):
            return s
    return None


# ---------- how long a version has been out ----------
def load_seen(path: Path | None = None) -> dict:
    try:
        got = json.loads((path or SEEN_FILE).read_text())
        return got if isinstance(got, dict) and isinstance(got.get("seen"), dict) else {}
    except (OSError, ValueError):
        return {}


def note_seen(repos: list, now: float, path: Path | None = None) -> dict:
    """Remember when each offered version first showed up here. Stays on this machine."""
    st = load_seen(path)
    first_run = not st
    old, seen = st.get("seen") or {}, {}
    for r in repos:
        name, v = str(r.get("full_name")), str(r.get("available_version") or "")
        prev = old.get(name) if isinstance(old.get(name), dict) else {}
        # On the first run nobody knows how long these were waiting: 0 = "was already here".
        at = prev.get("at") if prev.get("v") == v and isinstance(prev.get("at"), (int, float)) else (0 if first_run else now)
        seen[name] = {"v": v, "at": at}
    st = {"since": st.get("since") if isinstance(st.get("since"), (int, float)) else now, "seen": seen}
    p = path or SEEN_FILE
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(st))
        tmp.replace(p)
    except OSError as e:
        print(f"[updates] couldn't remember versions: {e!r}", flush=True)
    return st


def age_days(repo: dict, published: float | None, st: dict, now: float) -> float | None:
    """Days the offered version has been out, never a guess in the risky direction. None = can't tell."""
    if published:
        return max(0.0, (now - published) / 86400)
    first = ((st.get("seen") or {}).get(str(repo.get("full_name"))) or {}).get("at", 0)
    here = (now - (first or st.get("since") or now)) / 86400      # it has been offered here at least this long
    if here >= R.FRESH_DAYS:
        return here
    if first:                                                     # it appeared after we started looking
        return max(0.0, here)
    changed = _when(repo.get("last_updated"))
    idle = (now - changed) / 86400 if changed else None
    return idle if idle is not None and idle >= R.FRESH_DAYS else None


# ---------- putting it together ----------
def _shared_facts(vs: list, installed: str, latest: str) -> tuple:
    """Shared versions after `installed` up to `latest`, and whether that run has no holes."""
    names = [v["v"] for v in vs]
    if latest not in names:
        return [], False
    run = vs[names.index(latest):]
    names = names[names.index(latest):]
    if installed in names:
        return run[:names.index(installed)], True
    return [v for v in run if R.cmp_versions(v["v"], installed) == 1], False


def assess(repo: dict, notes_text, shared: dict | None, removed: dict, st: dict, ha_version, now: float) -> dict:
    """One community project with an update waiting -> a row for the list. Pure."""
    name, inst, latest = str(repo.get("full_name")), str(repo.get("installed_version") or ""), str(repo.get("available_version") or "")
    commits = bool(re.fullmatch(r"[0-9a-f]{7,40}", latest))
    vs, whole = _shared_facts(((shared or {}).get("projects") or {}).get(name.lower()) or [], inst, latest)
    published = next((v["published"] for v in vs if v["v"] == latest), None)
    facts = {v["v"]: {"usable": v["usable"], "breaking": ["a breaking change"] if v["breaking"] else [], "min_ha": v["min_ha"]} for v in vs}
    changed = _when(repo.get("last_updated"))
    can = repo.get("can_install", repo.get("can_download"))
    d = R.decide({
        "installed": inst, "latest": latest, "notes": R.split_notes(notes_text, latest, inst) if notes_text else {},
        "complete": R.has_every_section(notes_text, latest) or whole, "facts": facts, "ha_version": ha_version,
        "min_ha": repo.get("homeassistant"), "can_install": can if isinstance(can, bool) else None,
        "age_days": age_days(repo, published, st, now), "idle_days": (now - changed) / 86400 if changed else None,
        "removed": removed.get(name.lower()), "pending_restart": repo.get("status") == "pending-restart", "commits": commits})
    ok_name = bool(REPO.match(name))
    return {"repo": name, "name": str(repo.get("name") or name)[:120], "category": repo.get("category"),
            "installed": inst, "latest": latest, "domain": repo.get("domain"), **d,
            "changes": [{"v": v["v"], "text": v["summary"]} for v in vs if v["summary"]][:4],
            "url": (f"https://github.com/{name}/commits" if commits else f"https://github.com/{name}/releases") if ok_name else None}


def check(ha, *, fetch=None, now: float | None = None, seen_path: Path | None = None, subscribed: bool | None = None) -> dict:
    """The whole list, worked out on this machine."""
    now = now or time.time()
    data = read_ha(ha)
    if data["repos"] is None:
        return {"error": "No Marketplace (or HACS) found in Home Assistant.", "updates": [], "warnings": [], "installed": 0}
    try:
        shared = (fetch or fetch_shared)()
    except Exception as e:      # no internet: verdicts still work from Home Assistant's own notes
        print(f"[updates] shared list unavailable: {e!r}", flush=True)
        shared = None
    st = note_seen(data["repos"], now, seen_path)
    removed = {str(r.get("repository") or "").lower(): {"type": r.get("removal_type"), "reason": r.get("reason")} for r in data["removed"]}
    pending, entities, skipped = [], [], 0
    for r in data["repos"]:
        ent = _entity_for(str(r.get("full_name")), data["states"])
        if ent and ent.get("state") == "on":
            pending.append(r)
            entities.append(ent["entity_id"])
        elif r.get("pending_upgrade") and ent and (ent.get("attributes") or {}).get("skipped_version"):
            skipped += 1
        elif r.get("pending_upgrade") and not ent:      # its update entity is disabled: still worth listing
            pending.append(r)
            entities.append(None)
    ask = [e for e in entities if e]
    got = dict(zip(ask, ha.ws_many([{"type": "update/release_notes", "entity_id": e} for e in ask]) if ask else []))
    rows = []
    for r, e in zip(pending, entities):
        notes = notes_text(got.get(e))
        try:
            rows.append({**assess(r, notes, shared, removed, st, data["ha_version"], now), "entity_id": e})
        except Exception as x:   # one odd project must not hide the others, and never reads as Safe
            print(f"[updates] {r.get('full_name')}: {x!r}", flush=True)
            why = "Couldn't check this one."
            rows.append({"repo": str(r.get("full_name")), "name": str(r.get("name") or r.get("full_name")), "category": r.get("category"),
                         "installed": str(r.get("installed_version")), "latest": str(r.get("available_version")), "entity_id": e,
                         "verdict": R.READ, "label": R.LABEL[R.READ], "why": why, "reasons": [{"level": R.READ, "code": "error", "text": why}],
                         "quotes": [], "changes": [], "url": None, "min_ha": None, "domain": r.get("domain")})
    rank = {R.WAIT: 0, R.READ: 1, R.SAFE: 2}
    rows.sort(key=lambda x: (x["reasons"][0]["code"] != "security", rank[x["verdict"]], x["name"].lower()))
    warnings = []
    waiting = {x["repo"] for x in rows}
    for r in data["repos"]:
        changed = _when(r.get("last_updated"))
        for w in R.standing({"removed": removed.get(str(r.get("full_name")).lower()), "pending_restart": r.get("status") == "pending-restart",
                             "idle_days": (now - changed) / 86400 if changed else None}):
            if str(r.get("full_name")) not in waiting:
                warnings.append({"repo": str(r.get("full_name")), "name": str(r.get("name") or r.get("full_name"))[:120], **w})
    if subscribed is None:
        subscribed = bool(os.environ.get("CARETAKER_KEY", "").strip())
    return {"updates": rows, "warnings": warnings, "installed": len(data["repos"]), "skipped": skipped, "summaries": bool(shared),
            "order": R.update_order(rows) if entitled("order", shared, subscribed) else None, "ha_version": data["ha_version"]}


def remember(ha=None) -> None:
    """Twice a day, with the release alerts: note which versions are on offer so their age is known. Local only."""
    if ha is None:
        from .agent_tools import HA
        ha = HA()
    data = read_ha(ha)
    if data["repos"] is not None:
        note_seen(data["repos"], time.time())
