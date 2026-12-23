"""Update Radar for everything Home Assistant can update: "Will this update break my setup?"

Custom integrations and cards, apps, ESPHome devices, device firmware, Home Assistant itself, its OS and Supervisor.

Everything is read from Home Assistant on this machine: the Marketplace's list (HACS before 2026.11),
the update entities and the release notes Home Assistant fetches itself. The verdict is code
(update_rules.py) and is worked out here. The one thing downloaded is a public list of release
summaries and ESPHome breaking changes, the same file for everybody, so nothing about what is installed is sent.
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

import yaml

from . import update_rules as R
from .radar_checks import Loader

SEEN_FILE = Path(os.environ.get("UPDATES_SEEN", "/data/updates_seen.json"))
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
SHARED_TTL = 3600
MAX_SHARED = 4_000_000
CORE, SUPERVISOR, OS, ESPHOME = "home-assistant/core", "home-assistant/supervisor", "home-assistant/operating-system", "esphome/esphome"
ESPHOME_APP = "5c53de3b_esphome"
SYSTEM = {"home_assistant_core": "core", "home_assistant_os": "os", "home_assistant_supervisor": "supervisor"}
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
                       "breaking": v.get("breaking") is True, "security": v.get("security") is True, "summary": str(v.get("summary") or "")[:240],
                       "min_ha": v["min_ha"] if re.fullmatch(r"20\d\d\.\d{1,2}(\.\d{1,2})?", str(v.get("min_ha") or "")) else None})
        out[repo.lower()] = vs
    esp = {}
    for month, items in list((b.get("esphome") if isinstance(b.get("esphome"), dict) else {}).items())[:60]:
        if re.fullmatch(r"20\d\d\.\d{1,2}", str(month)) and isinstance(items, list):
            esp[str(month)] = [{"c": [str(c)[:60] for c in x["c"][:20]], "t": str(x.get("t") or "")[:160]}
                               for x in items[:200] if isinstance(x, dict) and isinstance(x.get("c"), list)]
    return {"projects": out, "esphome": esp, "paid_split": b.get("paid_split") is True}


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
    registry, devices = ha.ws_many([{"type": "config/entity_registry/list"}, {"type": "config/device_registry/list"}])
    slugs = {_app_slug(x.get("unique_id")) for x in registry or [] if isinstance(x, dict) and x.get("platform") == "hassio"
             and str(x.get("entity_id")).startswith("update.")} - SYSTEM.keys()
    cfg = ha.get("/api/config") or {}
    states = [s for s in ha.get("/api/states") or [] if isinstance(s, dict) and str(s.get("entity_id", "")).startswith("update.")]
    return {"store": store, "ha_version": cfg.get("version"),
            "repos": None if repos is None else [r for r in repos if isinstance(r, dict) and r.get("installed")],
            "removed": [r for r in removed or [] if isinstance(r, dict)], "states": states,
            "registry": {x["entity_id"]: x for x in registry or [] if isinstance(x, dict) and x.get("entity_id")},
            "devices": {x["id"]: x for x in devices or [] if isinstance(x, dict) and x.get("id")}, "apps": read_apps(slugs)}


def _app_slug(unique_id) -> str:
    return str(unique_id or "").removesuffix("_version_latest").removesuffix("_update")


def read_apps(slugs) -> list:
    """Facts about installed apps, one /addons/<slug>/info each: the Supervisor refuses the whole list ("/addons")
    to an app with normal rights, and asking for more rights isn't worth it. Nothing leaves the machine."""
    from .collect import _supervisor
    out = []
    for s in sorted(slugs)[:80]:
        if re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,80}", s):
            got = _supervisor(f"/addons/{s}/info")
            if isinstance(got, dict):
                out.append({**{k: got.get(k) for k in ("name", "url", "homeassistant", "stage", "detached", "available")}, "slug": s})
    return out


def others(data: dict) -> list[dict]:
    """Every update entity that isn't a community project, as one item per app, system part, or kind of device."""
    out, groups = [], {}
    community = {s["entity_id"] for r in data["repos"] or [] for s in [_entity_for(str(r.get("full_name")), data["states"])] if s}
    apps = {str(a.get("slug")): a for a in data["apps"]}
    for s in data["states"]:
        e, at = s["entity_id"], s.get("attributes") or {}
        reg = data["registry"].get(e) or {}
        plat, uid = reg.get("platform"), str(reg.get("unique_id") or "")
        if plat in ("marketplace", "hacs") or e in community:
            continue
        base = {"entity_ids": [e], "on": s.get("state") == "on", "skipped": bool(at.get("skipped_version")) and s.get("state") == "off",
                "installed": str(at.get("installed_version") or ""), "latest": str(at.get("latest_version") or ""),
                "url": at.get("release_url") if str(at.get("release_url") or "").startswith("https://") else None,
                "summary": str(at.get("release_summary") or ""),
                "updated": s.get("last_updated")}          # its offered version hasn't changed since then
        if plat == "hassio":
            slug = _app_slug(uid)
            part = SYSTEM.get(slug)
            if part:
                out.append({**base, "kind": part, "key": part, "name": {"core": "Home Assistant", "os": "Home Assistant OS", "supervisor": "Supervisor"}[part]})
            else:
                a = apps.get(slug) or {}
                out.append({**base, "kind": "app", "key": f"app:{slug}", "name": str(at.get("title") or a.get("name") or slug), "slug": slug, "app": a,
                            "url": base["url"] or next((u for u in str(a.get("url") or "").split() if u.startswith("https://")), None)})
            continue
        dev = data["devices"].get(reg.get("device_id")) or {}
        label = " ".join(str(dev.get(k) or "") for k in ("manufacturer", "model")).strip()
        if at.get("title") == "ESPHome" and "esphome.io/changelog" in str(base["url"]):
            name = str(dev.get("name_by_user") or dev.get("name") or at.get("friendly_name") or e)
            out.append({**base, "kind": "esphome", "key": f"esphome:{e}", "name": name, "node": str(dev.get("name") or "")})
            continue
        label = label or str(at.get("title") or at.get("friendly_name") or e)
        g = groups.setdefault((label, base["installed"], base["latest"], base["on"]), {**base, "kind": "device", "name": label, "entity_ids": [],
                                                                                      "key": f"device:{label}"})
        g["entity_ids"].append(e)
    return out + list(groups.values())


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


def note_seen(items: list, now: float, path: Path | None = None) -> dict:
    """items: (kind, key, offered version). Remember when each version first showed up here. Stays on this machine."""
    st = load_seen(path)
    since = st.get("since")
    since = {"custom": since} if isinstance(since, (int, float)) else since if isinstance(since, dict) else {}
    old, seen = st.get("seen") or {}, {}
    for kind, key, v in items:
        prev = old.get(key) if isinstance(old.get(key), dict) else {}
        # The first time a kind is looked at, nobody knows how long its updates were waiting: 0 = "was already here".
        at = prev.get("at") if prev.get("v") == v and isinstance(prev.get("at"), (int, float)) else (0 if kind not in since else now)
        seen[key] = {"v": v, "at": at}
    st = {"since": {**{k: now for k, _, _ in items}, **since}, "seen": seen}
    p = path or SEEN_FILE
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(st))
        tmp.replace(p)
    except OSError as e:
        print(f"[updates] couldn't remember versions: {e!r}", flush=True)
    return st


def seen_items(data: dict, rest: list) -> list:
    return [("custom", str(r.get("full_name")), str(r.get("available_version") or "")) for r in data["repos"] or []] + \
        [(x["kind"], x["key"], x["latest"]) for x in rest if x["latest"]]


def age_days(kind: str, key: str, last_updated, published: float | None, st: dict, now: float, offered=None) -> tuple:
    """(days the offered version has been out, True if that's only since it was offered here). None = can't tell.
    Never a guess in the risky direction."""
    if published:
        return max(0.0, (now - published) / 86400), False
    first = ((st.get("seen") or {}).get(key) or {}).get("at", 0)
    since = st.get("since")
    since = since.get(kind) if isinstance(since, dict) else since
    offered = _when(offered)
    here = (now - min(first or since or now, offered or now)) / 86400      # it has been offered here at least this long
    if here >= R.FRESH_DAYS:
        return here, True
    if first:                                                     # it appeared after we started looking
        return max(0.0, here), True
    changed = _when(last_updated)
    idle = (now - changed) / 86400 if changed else None
    return (idle if idle is not None and idle >= R.FRESH_DAYS else None), False


# ---------- ESPHome: which breaking changes touch this device ----------
def esphome_components(config_dir: str | None) -> dict:
    """{device name: set of components, or None if its YAML pulls in parts we can't see}. Read here, never sent."""
    out = {}
    folder = Path(config_dir or "/nonexistent") / "esphome"
    for f in sorted(folder.glob("*.y*ml"))[:200] if folder.is_dir() else []:
        if f.name.startswith("secrets"):
            continue
        try:
            doc = yaml.load(f.read_text(encoding="utf-8"), Loader=Loader)
        except (yaml.YAMLError, OSError, UnicodeDecodeError):
            continue
        if not isinstance(doc, dict) or not isinstance(doc.get("esphome"), dict):
            continue
        subs = {k: v for k, v in (doc.get("substitutions") or {}).items() if isinstance(v, str)} if isinstance(doc.get("substitutions"), dict) else {}
        name = re.sub(r"\$\{?(\w+)\}?", lambda m: subs.get(m.group(1), m.group(0)), str(doc["esphome"].get("name") or f.stem))
        used = {str(k).lower() for k in doc if k != "__line__"}
        for v in doc.values():
            for x in v if isinstance(v, list) else [v]:
                if isinstance(x, dict) and isinstance(x.get("platform"), str):
                    used.add(x["platform"].lower())
        out[name.lower().replace("_", "-")] = None if "packages" in doc or "<<" in doc else used
    return out


def esphome_changes(item: dict, shared: dict | None, comps: dict) -> tuple:
    """(reasons, facts, quotes, summary line) for one ESPHome device."""
    months = (shared or {}).get("esphome") or {}
    old, new = R.vtuple(item["installed"])[:2], R.vtuple(item["latest"])[:2]
    need = [m for m in months if old < R.vtuple(m) <= new] if len(old) == 2 and len(new) == 2 else []
    if len(old) == 2 and old == new:
        return [], {"usable": True, "breaking": [], "min_ha": None}, [], "A patch release: fixes only, no listed breaking changes."
    have = {R.vtuple(m) for m in months}
    y, m, missing = old[0] if old else 0, old[1] if len(old) == 2 else 0, not need
    while need and (y, m) < new:                                  # every month in between must be there
        y, m = (y, m + 1) if m < 12 else (y + 1, 1)
        missing = missing or (y, m) not in have
    if missing:
        return [], {"usable": False, "breaking": [], "min_ha": None}, [], None
    changes = [(mo, c) for mo in sorted(need, key=R.vtuple) for c in months[mo]]
    slug = re.sub(r"[ _]+", "-", item.get("node") or item["name"]).lower()
    used = comps.get(slug, "unknown")
    if used == "unknown" or used is None:
        if not changes:
            return [], {"usable": True, "breaking": [], "min_ha": None}, [], None
        why = "its YAML loads packages from elsewhere" if used is None else "its YAML wasn't found here"
        return [(R.READ, "breaking", f"ESPHome lists {len(changes)} breaking changes on the way, and {why}, so they couldn't be matched.")], \
            {"usable": True, "breaking": [], "min_ha": None}, [], None
    hit = [(mo, c) for mo, c in changes if "core" in c["c"] or used & {x.lower() for x in c["c"]}]
    quotes = [f"{mo} [{', '.join(c['c'][:3])}]: {c['t']}" for mo, c in hit[:6]]
    if hit:
        return [(R.READ, "breaking", f"{len(hit)} of {len(changes)} breaking changes are in parts this device uses.")], \
            {"usable": True, "breaking": [], "min_ha": None}, quotes, None
    return [], {"usable": True, "breaking": [], "min_ha": None}, [], f"{len(changes)} breaking changes on the way, none in parts this device uses."


# ---------- Home Assistant itself ----------
def core_changes(ha, item: dict) -> tuple:
    """The release's breaking changes matched to this setup (radar_verdicts.py), as reasons."""
    from .agent_tools import _radar
    old, new = R.vtuple(item["installed"])[:2], R.vtuple(item["latest"])[:2]
    if old and old == new:
        return [], {"usable": True, "breaking": [], "min_ha": None}, [], "A patch release: fixes only."
    try:
        r = _radar(ha, item["latest"], from_version=item["installed"])
    except Exception as e:
        print(f"[updates] Update Radar: {e!r}", flush=True)
        r = None
    if not r or R.vtuple(r["to"])[:2] != new:
        return [], {"usable": False, "breaking": [], "min_ha": None}, [], None
    rows = [x for x in r["rows"] if x["verdict"] in ("action", "check")]
    fix = sum(x["verdict"] == "action" for x in rows)
    ok = {"usable": True, "breaking": [], "min_ha": None}
    if rows:
        text = f"{fix} breaking changes hit your setup; fix them first." if fix > 1 else "1 breaking change hits your setup; fix it first." if fix \
            else f"{len(rows)} of {r['total']} breaking changes may touch your setup."
        return [(R.READ, "breaking", text)], ok, [f"{x['version']} {x['title']}: {x['why']}"[:240] for x in rows[:6]], None
    return [], ok, [], f"{r['total']} breaking changes on the way, none that need you."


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
    facts = {v["v"]: {"usable": v["usable"], "breaking": ["a breaking change"] if v["breaking"] else [], "min_ha": v["min_ha"], "security": v["security"]} for v in vs}
    changed = _when(repo.get("last_updated"))
    can = repo.get("can_install", repo.get("can_download"))
    age, seen_here = age_days("custom", name, repo.get("last_updated"), published, st, now)
    d = R.decide({
        "installed": inst, "latest": latest, "notes": R.split_notes(notes_text, latest, inst) if notes_text else {},
        "complete": R.has_every_section(notes_text, latest) or whole, "facts": facts, "ha_version": ha_version,
        "min_ha": repo.get("homeassistant"), "can_install": can if isinstance(can, bool) else None,
        "age_days": age, "first_seen": seen_here, "idle_days": (now - changed) / 86400 if changed else None,
        "removed": removed.get(name.lower()), "pending_restart": repo.get("status") == "pending-restart", "commits": commits})
    ok_name = bool(REPO.match(name))
    return {"repo": name, "name": str(repo.get("name") or name)[:120], "category": repo.get("category"),
            "installed": inst, "latest": latest, "domain": repo.get("domain"), **d,
            "changes": [{"v": v["v"], "text": v["summary"]} for v in vs if v["summary"]][:4],
            "url": (f"https://github.com/{name}/commits" if commits else f"https://github.com/{name}/releases") if ok_name else None}


def _facts(vs: list) -> dict:
    return {v["v"]: {"usable": v["usable"], "breaking": ["a breaking change"] if v["breaking"] else [], "min_ha": v["min_ha"], "security": v["security"]} for v in vs}


def assess_other(ha, x: dict, notes_text_, shared: dict | None, st: dict, ha_version, comps: dict, now: float) -> dict:
    """An app, ESPHome device, device firmware or part of Home Assistant with an update waiting -> a row."""
    kind, inst, latest = x["kind"], x["installed"], x["latest"]
    if kind == "app" and x.get("slug") == ESPHOME_APP:      # same version numbers as ESPHome itself, so its date is known
        published = next((v["published"] for v in ((shared or {}).get("projects") or {}).get(ESPHOME, []) if v["v"] == latest), None)
    else:
        published = None
    repo = {"core": CORE, "os": OS, "supervisor": SUPERVISOR, "esphome": ESPHOME}.get(kind)
    vs, whole = _shared_facts(((shared or {}).get("projects") or {}).get(repo) or [], inst, latest) if repo else ([], False)
    published = published or next((v["published"] for v in vs if v["v"] == latest), None)
    age, seen_here = age_days(kind, x["key"], None, published, st, now, x.get("updated"))
    item = {"installed": inst, "latest": latest, "ha_version": ha_version, "age_days": age, "first_seen": seen_here, "age_optional": True,
            "notes": {}, "facts": {}, "complete": True, "extra": [], "official": bool(repo)}
    quotes, ok_text, url, extra_info = [], None, x.get("url"), None
    if kind in ("core", "esphome"):
        why, fact, quotes, ok_text = core_changes(ha, x) if kind == "core" else esphome_changes(x, shared, comps)
        if kind == "core":                      # the same advice "Known problems" gives, so the page never disagrees with itself
            try:
                from . import known_bugs
                advice = known_bugs.check(ha).get("advice")
            except Exception as e:
                print(f"[updates] known problems: {e!r}", flush=True)
                advice = None
            why = why + ([(R.WAIT, "reports", str(advice)[:240])] if advice else [])
        item.update(extra=why, facts={latest: {**fact, "security": any(v["security"] for v in vs)}})
        url = f"https://www.home-assistant.io/changelogs/core-{'.'.join(map(str, R.vtuple(latest)[:2]))}/" if kind == "core" else "https://esphome.io/changelog/"
    elif kind in ("os", "supervisor"):
        item.update(facts=_facts(vs), complete=whole)
        url = f"https://github.com/{repo}/releases"
    elif kind == "app":
        a = x.get("app") or {}
        notes, whole = R.split_changelog(notes_text_, latest, inst)
        item.update(notes=notes, complete=whole, min_ha=a.get("homeassistant"), can_install=False if a.get("available") is False else None,
                    official=str(x.get("slug") or "").startswith("core_"))
        if a.get("detached"):
            item["extra"].append((R.READ, "removed", "Its app store repository is gone, so it won't get fixes anymore."))
        if a.get("stage") in ("experimental", "deprecated"):
            item["extra"].append((R.READ, "stage", f"The app is marked {a['stage']}."))
    else:
        text = notes_text_ or x.get("summary") or ""
        item.update(notes={latest: text} if text.strip() else {}, no_major=True)
        if re.fullmatch(r"0[xX][0-9a-fA-F]+", inst) and re.fullmatch(r"0[xX][0-9a-fA-F]+", latest):     # Zigbee builds: compare as numbers
            a, b = (f"0.{int(v, 16) >> 16}.{int(v, 16) & 0xffff}" for v in (inst, latest))
            item.update(installed=a, latest=b, notes={b: text} if text.strip() else {})
        extra_info = "Firmware usually can't be put back. Keep the device powered while it installs."
    d = R.decide(item)
    if item["latest"] != latest:            # say the version the way Home Assistant shows it
        say = lambda t: t.replace(item["latest"], latest).replace(item["installed"], inst)  # noqa: E731
        d["why"], d["quotes"] = say(d["why"]), [say(q) for q in d["quotes"]]
        d["reasons"] = [{**r, "text": say(r["text"])} for r in d["reasons"]]
    if ok_text and d["verdict"] == R.SAFE:
        d["why"] = d["reasons"][0]["text"] = ok_text
    n = len(x["entity_ids"])
    return {"repo": x["key"], "name": x["name"][:120] + (f" ({n} devices)" if n > 1 else ""), "category": kind, "domain": None, **d,
            "installed": inst, "latest": latest, "quotes": quotes or d["quotes"], "info": extra_info or d["info"],
            "changes": [{"v": v["v"], "text": v["summary"]} for v in vs if v["summary"]][:4] if kind in ("os", "supervisor") else [],
            "url": url, "entity_id": x["entity_ids"][0], "entity_ids": x["entity_ids"]}


def _failed(key, name, category, inst, latest, entity_ids, error) -> dict:
    """One odd item must not hide the others, and never reads as Safe."""
    print(f"[updates] {key}: {error!r}", flush=True)
    why = "Couldn't check this one."
    return {"repo": key, "name": name, "category": category, "installed": inst, "latest": latest, "entity_id": (entity_ids or [None])[0],
            "entity_ids": entity_ids, "verdict": R.READ, "label": R.LABEL[R.READ], "why": why, "reasons": [{"level": R.READ, "code": "error", "text": why}],
            "quotes": [], "changes": [], "url": None, "min_ha": None, "domain": None, "info": None}


def config_dir() -> str | None:
    return os.environ.get("CONFIG_DIR") or ("/homeassistant" if os.path.isdir("/homeassistant") else None)


def check(ha, *, fetch=None, now: float | None = None, seen_path: Path | None = None, subscribed: bool | None = None) -> dict:
    """The whole list, worked out on this machine."""
    now = now or time.time()
    data = read_ha(ha)
    rest = others(data)
    if data["repos"] is None and not rest:
        return {"error": "Home Assistant didn't list any updates.", "updates": [], "warnings": [], "installed": 0}
    try:
        shared = (fetch or fetch_shared)()
    except Exception as e:      # no internet: verdicts still work from Home Assistant's own notes
        print(f"[updates] shared list unavailable: {e!r}", flush=True)
        shared = None
    st = note_seen(seen_items(data, rest), now, seen_path)
    removed = {str(r.get("repository") or "").lower(): {"type": r.get("removal_type"), "reason": r.get("reason")} for r in data["removed"]}
    pending, entities, skipped = [], [], sum(x["skipped"] for x in rest)
    for r in data["repos"] or []:
        ent = _entity_for(str(r.get("full_name")), data["states"])
        if ent and ent.get("state") == "on":
            pending.append(r)
            entities.append(ent["entity_id"])
        elif r.get("pending_upgrade") and ent and (ent.get("attributes") or {}).get("skipped_version"):
            skipped += 1
        elif r.get("pending_upgrade") and not ent:      # its update entity is disabled: still worth listing
            pending.append(r)
            entities.append(None)
    waiting = [x for x in rest if x["on"]]
    ask = [e for e in entities if e] + [x["entity_ids"][0] for x in waiting if x["kind"] in ("app", "device")]
    got = dict(zip(ask, ha.ws_many([{"type": "update/release_notes", "entity_id": e} for e in ask]) if ask else []))
    rows = []
    for r, e in zip(pending, entities):
        try:
            rows.append({**assess(r, notes_text(got.get(e)), shared, removed, st, data["ha_version"], now), "entity_id": e, "entity_ids": [e] if e else []})
        except Exception as x:
            rows.append(_failed(str(r.get("full_name")), str(r.get("name") or r.get("full_name")), r.get("category"), str(r.get("installed_version")),
                                str(r.get("available_version")), [e] if e else [], x))
    comps = esphome_components(config_dir()) if any(x["kind"] == "esphome" for x in waiting) else {}
    for x in waiting:
        try:
            rows.append(assess_other(ha, x, notes_text(got.get(x["entity_ids"][0])), shared, st, data["ha_version"], comps, now))
        except Exception as err:
            rows.append(_failed(x["key"], x["name"], x["kind"], x["installed"], x["latest"], x["entity_ids"], err))
    rank = {R.WAIT: 0, R.READ: 1, R.SAFE: 2}
    rows.sort(key=lambda x: (x["reasons"][0]["code"] not in ("security", "security_fix"), rank[x["verdict"]], x["name"].lower()))
    warnings = []
    listed = {x["repo"] for x in rows}
    for r in data["repos"] or []:
        changed = _when(r.get("last_updated"))
        for w in R.standing({"removed": removed.get(str(r.get("full_name")).lower()), "pending_restart": r.get("status") == "pending-restart",
                             "idle_days": (now - changed) / 86400 if changed else None}):
            if str(r.get("full_name")) not in listed:
                warnings.append({"repo": str(r.get("full_name")), "name": str(r.get("name") or r.get("full_name"))[:120], **w})
    for a in data["apps"]:
        if a.get("detached") and f"app:{a.get('slug')}" not in listed:
            warnings.append({"repo": f"app:{a.get('slug')}", "name": str(a.get("name") or a.get("slug"))[:120], "code": "removed",
                             "text": "Its app store repository is gone, so it won't get updates."})
    if subscribed is None:
        subscribed = bool(os.environ.get("CARETAKER_KEY", "").strip())
    return {"updates": rows, "warnings": warnings, "installed": len(data["repos"] or []) + sum(len(x["entity_ids"]) for x in rest), "skipped": skipped,
            "summaries": bool(shared), "order": R.update_order(rows) if entitled("order", shared, subscribed) else None,
            "alerts": entitled("alerts", shared, subscribed), "ha_version": data["ha_version"]}


# ---------- a sensor automations can ask: may this be installed without a look? ----------
SENSOR = "sensor.health_check_updates"
RECHECK = 6 * 3600
MAX_LISTED = 40                 # keeps the attributes under the recorder's 16 KB; the rest reads as "not checked"


def sensor_state(result: dict, now: float | None = None) -> dict:
    """One line per waiting update entity: e(ntity), v(ersion), ok, why. `ok` says nothing about age; that's for the automation."""
    rows = []
    for r in result["updates"]:
        bad = flags(r)
        rows += [{"e": e, "v": r["latest"], "ok": not bad, "why": bad[0]["text"][:160] if bad else ""} for e in r.get("entity_ids") or [] if e]
    return {"state": sum(not x["ok"] for x in rows),
            "attributes": {"friendly_name": "Updates to look at first", "icon": "mdi:update", "unit_of_measurement": "updates",
                           "checked": datetime.fromtimestamp(now or time.time(), timezone.utc).isoformat(timespec="seconds"), "updates": rows[:MAX_LISTED]}}


def tick(st: dict, *, ha=None, post=None, watcher=None, now=None, checker=None) -> bool:
    """Every few minutes: one local request to see what's waiting. Only when that changed, the sensor is gone (Home Assistant
    restarted) or six hours passed is everything checked again. True if it was."""
    now = now or time.time()
    if ha is None:
        from .agent_tools import HA
        ha = HA()
    states = [s for s in ha.get("/api/states") or [] if isinstance(s, dict)]
    if not states:
        return False
    waiting = sorted((s["entity_id"], str((s.get("attributes") or {}).get("latest_version"))) for s in states
                     if str(s.get("entity_id")).startswith("update.") and s.get("state") == "on")
    there = any(s.get("entity_id") == SENSOR for s in states)
    if there and st.get("waiting") == waiting and now - st.get("at", 0) < RECHECK:
        return False
    result = (checker or check)(ha)
    if result.get("error") and waiting:
        return False                                  # no answer: leave the old sensor to go stale, never publish "all clear"
    (post or ha.post)(f"/api/states/{SENSOR}", sensor_state(result, now))
    st.update(waiting=waiting, at=now)
    (watcher or (lambda r: watch(result=r)))(result)
    return True


def loop(every: float = 300):
    time.sleep(60)
    st: dict = {}
    while True:
        try:
            tick(st)
        except Exception as e:      # usually Home Assistant restarting; the next round tries again
            print(f"[updates] couldn't refresh: {e!r}", flush=True)
        time.sleep(every)


# ---------- alerts: tell Home Assistant when a verdict changes ----------
ALERT_ID = "ha_healthcheck_updates"
ALERT_FILE = Path(os.environ.get("UPDATES_ALERTS", "/data/updates_alerts.json"))


SECURITY_EVENT = "ha_healthcheck_security_update"


def flags(row: dict) -> list:
    """The reasons someone should look before installing: anything beyond its age, a security fix, or what the project
    itself is like. Firmware almost never has notes, so that alone isn't one (it would flag every update)."""
    skip = {"new", "age", "security_fix", "ok", "stage", "abandoned"} | ({"no_notes"} if row.get("category") == "device" else set())
    return [x for x in row["reasons"] if x["code"] not in skip]


def security_signal(row: dict) -> dict | None:
    """What an automation needs to act on a waiting update whose notes mention a security fix, or None.
    Only a hint: notes are untrusted, so this never installs anything. `official` is True for Home Assistant's own
    apps only, and comes from the Supervisor's slug, never from the notes. `clean` is False when anything else needs a look."""
    if not row.get("security") or row.get("category") in ("core", "os", "supervisor"):
        return None                                   # those have their own release rhythm and alerts
    if any(x["level"] == R.WAIT and x["code"] != "new" for x in row["reasons"]):
        return None                                   # pulled, older than yours, or needs a newer Home Assistant
    other = flags(row)
    ids = [e for e in row.get("entity_ids") or [] if e][:40]
    return {"entity_ids": ids, "name": row["name"], "version": row["latest"], "official": row["repo"].startswith("app:core_"),
            "clean": not other, "why": other[0]["text"][:240] if other else ""} if ids else None


def watch(ha=None, *, result: dict | None = None, send=None, clear=None, fire=None, path: Path | None = None) -> str:
    """Runs after every check. Speaks up when an update you're waiting on changes verdict, or a project is pulled for security.
    New updates alone stay quiet, unless their notes mention a security fix: that's said once per version, and an
    event is fired inside Home Assistant for automations. The first run only takes notes of verdicts."""
    from .release_alerts import _plain
    if send is None or clear is None or fire is None:
        from .collect import rest_post
        fire = fire or (lambda data: rest_post(f"/api/events/{SECURITY_EVENT}", data))
        send = send or (lambda title, msg: rest_post("/api/services/persistent_notification/create",
                                                     {"notification_id": ALERT_ID, "title": title, "message": msg}))
        clear = clear or (lambda: rest_post("/api/services/persistent_notification/dismiss", {"notification_id": ALERT_ID}))
    if result is None:
        if ha is None:
            from .agent_tools import HA
            ha = HA()
        result = check(ha)
    if result.get("error"):
        return "no-data"
    p = path or ALERT_FILE
    try:
        old = json.loads(p.read_text())
        old = old if isinstance(old, dict) and isinstance(old.get("rows"), dict) else None
    except (OSError, ValueError):
        old = None
    rows = {r["repo"]: {"v": r["latest"], "verdict": r["verdict"]} for r in result["updates"]}
    danger = sorted({w["repo"] for w in result["warnings"] if w["code"] == "security"} |
                    {r["repo"] for r in result["updates"] if any(x["code"] == "security" for x in r["reasons"])})
    names = {x["repo"]: x["name"] for x in result["warnings"] + result["updates"]}
    lines = [f"**{_plain(names[k])}** was pulled from the Marketplace as a security risk. Look into removing it."
             for k in danger if k not in (old or {}).get("danger", [])]
    had = (old or {}).get("security")
    had, fixes = had if isinstance(had, dict) else {}, {}
    for r in result["updates"]:
        signal = security_signal(r)
        if signal:
            fixes[r["repo"]] = r["latest"]
            if had.get(r["repo"]) != r["latest"]:
                fire(signal)
                lines.append(f"**{_plain(r['name'])}** {_plain(r['latest'])}: its notes mention a security fix, so don't leave it too long.")
    if old and result.get("alerts"):
        for r in result["updates"]:
            was = old["rows"].get(r["repo"]) or {}
            if was.get("v") == r["latest"] and was.get("verdict") != r["verdict"] and was.get("verdict") in R.LABEL:
                lines.append(f"**{_plain(r['name'])}** {_plain(r['latest'])}: {R.LABEL[was['verdict']]} → **{r['label']}**. {_plain(r['why'])}")
    told = bool((old or {}).get("told"))
    if lines:
        send("Update Radar", "\n".join(f"- {x}" for x in lines[:12]) + "\n\n_Checked on this device. Open Health Check for the full list. "
             "Turn these off in the app's Configuration tab (Update alerts)._")
        told = True
    elif told and not rows and not danger:
        clear()
        told = False
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"rows": rows, "danger": danger, "security": fixes, "told": told}))
    tmp.replace(p)
    return "notified" if lines else "quiet"


def remember(ha=None) -> None:
    """Twice a day, with the release alerts: note which versions are on offer so their age is known. Local only."""
    if ha is None:
        from .agent_tools import HA
        ha = HA()
    data = read_ha(ha)
    note_seen(seen_items(data, others(data)), time.time())
