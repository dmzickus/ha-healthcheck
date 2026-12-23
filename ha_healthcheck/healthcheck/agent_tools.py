"""The Caretaker agent's toolbox.

Read tools run right away and only look. Write tools only run as steps of a plan the owner
approved, and each one has: a precheck (is it still needed and safe?), a preview (what exactly
changes, shown to the owner), run, verify (did it work?), and undo where possible.

There is no shell, no file access, no uninstalling, no users/auth/network changes. The model can
only pick from this list; anything else is refused.
"""
import asyncio
import difflib
import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import yaml

MAX_ENTITIES = 25          # blast radius of one step
RESULT_CHARS = 6000        # per tool result sent to the model
ID_RE = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
OBJ_RE = re.compile(r"^[a-z0-9_]{1,64}$")


class HA:
    """Thin client. Tests pass a fake; the add-on uses the Supervisor proxy."""

    def __init__(self, base=None, ws_url=None, token=None):
        if base is None:
            from .collect import connection
            base, ws_url, token = connection()
        self.base, self.ws_url, self.token = base.rstrip("/"), ws_url, token

    def _req(self, method, path, body=None):
        req = urllib.request.Request(
            self.base + path, method=method, data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                txt = r.read().decode()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise RuntimeError(f"HA {method} {path.split('?')[0]} -> {e.code}") from None
        try:
            return json.loads(txt) if txt else None
        except json.JSONDecodeError:
            return txt

    def get(self, path):
        return self._req("GET", path)

    def post(self, path, body=None):
        return self._req("POST", path, body or {})

    def delete(self, path):
        return self._req("DELETE", path)

    def ws(self, cmd):
        from .collect import _ws_one
        return asyncio.run(_ws_one(self.ws_url, self.token, cmd))

    def ws_many(self, cmds):
        from .collect import _ws_many
        return asyncio.run(_ws_many(self.ws_url, self.token, cmds))


# ---------------- helpers ----------------
def _now():
    return datetime.now(timezone.utc)


def _clip(obj) -> str:
    s = json.dumps(obj, default=str, ensure_ascii=False)
    return s if len(s) <= RESULT_CHARS else s[:RESULT_CHARS] + f"… [cut, {len(s)} chars total]"


def _states(ha):
    return {s["entity_id"]: s for s in ha.get("/api/states") or [] if isinstance(s, dict) and "entity_id" in s}


def _registry(ha):
    return {r["entity_id"]: r for r in ha.ws({"type": "config/entity_registry/list"}) or [] if isinstance(r, dict)}


def _entries(ha):
    return {e["entry_id"]: e for e in ha.ws({"type": "config_entries/get"}) or [] if isinstance(e, dict)}


def _refs(ha, entity_ids):
    """What uses each entity: automations, scripts, scenes, helpers, dashboards."""
    if not entity_ids:
        return {}
    res = ha.ws_many([{"type": "search/related", "item_type": "entity", "item_id": e} for e in entity_ids]
                     + [{"type": "lovelace/dashboards/list"}])
    refs = {}
    for e, r in zip(entity_ids, res):
        used = [k for k in ("automation", "script", "scene", "group") if (r or {}).get(k)]
        if (r or {}).get("entity"):
            used.append("helper")
        if used:
            refs[e] = used
    dashes = [None] + [d.get("url_path") for d in (res[-1] or [])]
    configs = ha.ws_many([{"type": "lovelace/config", **({"url_path": u} if u else {})} for u in dashes])
    blob = json.dumps([c for c in configs if c])
    for e in entity_ids:
        if re.search(r"(?<![\w.])" + re.escape(e) + r"(?!\w)", blob):
            refs.setdefault(e, []).append("dashboard")
    return refs


def _ids(v, name="entity_ids"):
    if not isinstance(v, list) or not v or not all(isinstance(x, str) and ID_RE.match(x) for x in v):
        raise ValueError(f"{name} must be a non-empty list of entity ids")
    if len(v) > MAX_ENTITIES:
        raise ValueError(f"at most {MAX_ENTITIES} entities per step")
    return list(dict.fromkeys(v))


def _eid(v):
    if not isinstance(v, str) or not ID_RE.match(v):
        raise ValueError("entity_id must look like domain.object_id")
    return v


def _yaml(obj) -> str:
    return yaml.safe_dump(obj, sort_keys=False, allow_unicode=True) if obj is not None else ""


def _diff(old, new, name) -> str:
    d = difflib.unified_diff(_yaml(old).splitlines(), _yaml(new).splitlines(), f"{name} (now)", f"{name} (after)", lineterm="")
    return "\n".join(d) or "(no change)"


def _wait(fn, seconds=30, every=2):
    end = time.time() + seconds
    while True:
        got = fn()
        if got or time.time() >= end:
            return got
        time.sleep(every)


# ---------------- read tools ----------------
def t_overview(ha, a):
    from .analyze import analyze
    raw = {"config": ha.get("/api/config"), "states": list(_states(ha).values())}
    raw.update(dict(zip(["config_entries", "entity_registry", "repairs", "system_log", "backup_info"],
                        ha.ws_many([{"type": "config_entries/get"}, {"type": "config/entity_registry/list"},
                                    {"type": "repairs/list_issues"}, {"type": "system_log/list"}, {"type": "backup/info"}]))))
    try:
        from .broken_refs import fetch, scan
        raw["broken_refs"] = scan(raw, fetch(ha.ws_many, raw["states"]))
    except Exception as e:
        print(f"Broken-reference check skipped: {type(e).__name__}", flush=True)
    an = analyze(raw)
    return {"version": an.get("version"), "score": an.get("score"), "entities": an.get("entity_count"),
            "unavailable": an.get("unavailable_count"), "integrations": an.get("integration_count"),
            "findings": [{k: f.get(k) for k in ("severity", "title", "detail")} for f in an.get("findings", [])[:30]]}


def t_list_integrations(ha, a):
    want = a.get("state")
    out = []
    for e in _entries(ha).values():
        if want and e.get("state") != want:
            continue
        out.append({k: e.get(k) for k in ("entry_id", "domain", "title", "state", "reason", "disabled_by")})
    return out[:150]


def t_get_integration(ha, a):
    eid = a.get("entry_id")
    e = _entries(ha).get(eid)
    if not e:
        return {"error": "no such integration"}
    st = _states(ha)
    ents = [r for r in _registry(ha).values() if r.get("config_entry_id") == eid]
    return {"entry": {k: e.get(k) for k in ("entry_id", "domain", "title", "state", "reason", "disabled_by", "source")},
            "entities": [{"entity_id": r["entity_id"], "state": (st.get(r["entity_id"]) or {}).get("state", "not provided"),
                          "disabled_by": r.get("disabled_by")} for r in ents][:80],
            "entity_count": len(ents)}


def t_search_entities(ha, a):
    q = str(a.get("query") or "").lower()
    dom, want = a.get("domain"), a.get("state")
    reg = _registry(ha)
    out = []
    for eid, s in sorted(_states(ha).items()):
        name = str((s.get("attributes") or {}).get("friendly_name") or "")
        if q and q not in eid.lower() and q not in name.lower():
            continue
        if dom and not eid.startswith(dom + "."):
            continue
        if want and s.get("state") != want:
            continue
        r = reg.get(eid) or {}
        out.append({"entity_id": eid, "name": name, "state": s.get("state"), "platform": r.get("platform"),
                    "entry_id": r.get("config_entry_id")})
        if len(out) >= int(a.get("limit") or 40):
            break
    return out


def t_get_entity(ha, a):
    eid = _eid(a.get("entity_id"))
    s = _states(ha).get(eid)
    r = _registry(ha).get(eid)
    if not s and not r:
        return {"error": "no such entity"}
    attrs = {k: v for k, v in ((s or {}).get("attributes") or {}).items() if k not in ("entity_picture",)}
    reg = {k: (r or {}).get(k) for k in ("platform", "config_entry_id", "device_id", "disabled_by", "hidden_by", "name", "area_id")} if r else None
    return {"entity_id": eid, "state": (s or {}).get("state", "not provided"), "last_changed": (s or {}).get("last_changed"),
            "attributes": attrs, "registry": reg, "used_by": _refs(ha, [eid]).get(eid, [])}


def t_references(ha, a):
    return _refs(ha, _ids(a.get("entity_ids")))


def t_list_unavailable(ha, a):
    """Unavailable entities grouped by integration, with how long each has been down."""
    reg, st, entries = _registry(ha), _states(ha), _entries(ha)
    want = a.get("entry_id")
    groups = {}
    for eid, s in st.items():
        if s.get("state") != "unavailable":
            continue
        r = reg.get(eid) or {}
        if r.get("disabled_by"):
            continue
        ent = r.get("config_entry_id")
        if want and ent != want:
            continue
        e = entries.get(ent) or {}
        try:
            days = (_now() - datetime.fromisoformat(str(s.get("last_changed")).replace("Z", "+00:00"))).days
        except Exception:
            days = None
        g = groups.setdefault(ent or "none", {"entry_id": ent, "integration": e.get("title") or e.get("domain") or "(integration removed)",
                                              "integration_state": e.get("state") or "missing", "entities": []})
        g["entities"].append({"entity_id": eid, "days_unavailable": days,
                              "not_provided": bool((s.get("attributes") or {}).get("restored"))})
    out = sorted(groups.values(), key=lambda g: -len(g["entities"]))
    for g in out:
        g["count"] = len(g["entities"])
        g["entities"] = sorted(g["entities"], key=lambda x: -(x["days_unavailable"] or 0))[:40]
    return out[:25]


def t_get_logs(ha, a):
    q = str(a.get("search") or "").lower()
    out = []
    for x in ha.ws({"type": "system_log/list"}) or []:
        text = " ".join(x.get("message") or []) if isinstance(x.get("message"), list) else str(x.get("message") or "")
        if q and q not in (text + " " + str(x.get("name"))).lower():
            continue
        out.append({"level": x.get("level"), "logger": x.get("name"), "count": x.get("count"), "message": text[:400]})
    return out[: int(a.get("limit") or 25)]


def t_get_history(ha, a):
    eid = _eid(a.get("entity_id"))
    hours = max(1, min(int(a.get("hours") or 24), 168))
    start = (_now() - timedelta(hours=hours)).isoformat()
    rows = ha.get(f"/api/history/period/{start}?filter_entity_id={eid}&minimal_response&no_attributes") or [[]]
    rows = rows[0] if rows and isinstance(rows[0], list) else []
    changes = [{"state": r.get("state"), "at": r.get("last_changed")} for r in rows]
    return {"entity_id": eid, "hours": hours, "changes": len(changes), "recent": changes[-25:]}


def t_get_automation(ha, a):
    eid = _eid(a.get("entity_id"))
    s = _states(ha).get(eid) or {}
    aid = (s.get("attributes") or {}).get("id")
    if not aid:
        return {"error": "no editable config (YAML-only or unknown automation)"}
    return {"entity_id": eid, "id": aid, "state": s.get("state"), "config": ha.get(f"/api/config/automation/config/{aid}")}


def t_get_script(ha, a):
    oid = str(a.get("object_id") or "").removeprefix("script.")
    if not OBJ_RE.match(oid):
        return {"error": "object_id must be the part after script."}
    return {"object_id": oid, "config": ha.get(f"/api/config/script/config/{oid}")}


def t_list_repairs(ha, a):
    return [{k: x.get(k) for k in ("domain", "issue_id", "severity", "breaks_in_ha_version", "translation_key")}
            for x in (ha.ws({"type": "repairs/list_issues"}) or {}).get("issues", [])][:50]


def t_list_updates(ha, a):
    return [{"entity_id": e, "title": (s.get("attributes") or {}).get("title"),
             "installed": (s.get("attributes") or {}).get("installed_version"),
             "latest": (s.get("attributes") or {}).get("latest_version")}
            for e, s in _states(ha).items() if e.startswith("update.") and s.get("state") == "on"]


def t_get_backups(ha, a):
    b = ha.ws({"type": "backup/info"}) or {}
    return {"last_completed_automatic_backup": b.get("last_completed_automatic_backup"),
            "backups": [{k: x.get(k) for k in ("date", "name", "size")} for x in (b.get("backups") or [])][-5:]}


SELF_SLUGS = ("ha_healthcheck", "ha_health_check")
SELF_TITLES = ("ha health check",)


def is_self_update(entity_id: str, attrs: dict) -> bool:
    """This app's own update entity (its id comes from the app's name, so match name and title too)."""
    return any(x in entity_id for x in SELF_SLUGS) or str(attrs.get("title") or "").strip().lower() in SELF_TITLES


def _vt(v):
    """Version as a comparable tuple, or None if it doesn't look like one (e.g. a git hash)."""
    nums = re.findall(r"\d+", str(v or "").lstrip("vV").split("-")[0].split("+")[0])
    return tuple(int(x) for x in nums) if nums else None


def _radar(ha, target_version=None, bundle_fn=None, from_version=None):
    """Update Radar verdicts for a Core update, matched on this machine (nothing about the setup is sent)."""
    from . import radar_facts
    from .radar_verdicts import verdicts, vkey
    from .release_alerts import fetch_bundle
    bundle = (bundle_fn or fetch_bundle)()
    if not bundle:
        return None
    raw = {"config": ha.get("/api/config"), "states": list(_states(ha).values())}
    raw.update(dict(zip(["config_entries", "entity_registry"],
                        ha.ws_many([{"type": "config_entries/get"}, {"type": "config/entity_registry/list"}]))))
    sec = radar_facts.section(raw)
    if from_version and isinstance(sec.get("facts"), dict):
        sec["facts"]["ha_version"] = from_version
    if target_version:
        bundle = {**bundle, "versions": {k: v for k, v in bundle["versions"].items() if vkey(k) <= vkey(target_version)}}
    return verdicts(sec, bundle)


def t_get_update_radar(ha, a):
    r = _radar(ha, a.get("version"))
    if not r:
        return {"error": "no release data available right now"}
    by = lambda k: [{"version": x["version"], "title": x["title"], "why": x["why"],  # noqa: E731
                     "where": [f"{f.get('file')}:{f.get('line')}" for f in x["findings"][:3]]} for x in r["rows"] if x["verdict"] == k]
    return {"from": r["from"], "to": r["to"], "breaking_changes": r["total"], "fix_first": by("action"), "take_a_look": by("check"),
            "cosmetic": len(by("cosmetic")), "not_affected": len(by("clear")), **_reports(ha)}


def _reports(ha):
    """Counts only: issue titles are written by strangers and must never reach the model."""
    try:
        from .known_bugs import check
        got = check(ha)
        return {"reports_since_release": {"version": got["version"], "integrations": [
            {k: r[k] for k in ("domain", "total", "regressions", "failing")} for r in got["rows"] if r["regressions"] or r["failing"]][:12]}}
    except Exception:
        return {}


def _health(ha):
    """Snapshot to compare before/after an update."""
    entries = _entries(ha)
    st = _states(ha)
    return {"loaded": sorted(e for e, x in entries.items() if x.get("state") == "loaded"),
            "titles": {e: x.get("title") or x.get("domain") for e, x in entries.items()},
            "unavailable": sum(1 for s in st.values() if s.get("state") == "unavailable"),
            "automations_on": sum(1 for e, s in st.items() if e.startswith("automation.") and s.get("state") == "on")}


# ---------------- write tools ----------------
# Each: check(ha, args) -> (ok, reason, snapshot); preview(args, snap) -> str;
#       run(ha, args, snap) -> undo record or None; verify(ha, args, snap) -> (ok, detail)

def _w_backup():
    def check(ha, a):
        return True, "", None

    def run(ha, a, snap):
        ha.ws({"type": "backup/generate_with_automatic_settings"})
        return None

    def verify(ha, a, snap):
        return True, "backup started"
    return check, (lambda a, s: "Make a backup now with your automatic-backup settings."), run, verify


def _w_reload():
    def check(ha, a):
        e = _entries(ha).get(a.get("entry_id"))
        if not e:
            return False, "integration not found", None
        return True, "", {"title": e.get("title"), "state": e.get("state")}

    def run(ha, a, snap):
        ha.post(f"/api/config/config_entries/entry/{a['entry_id']}/reload")
        return None

    def verify(ha, a, snap):
        e = _wait(lambda: (lambda x: x if x and x.get("state") == "loaded" else None)(_entries(ha).get(a["entry_id"])), 30)
        return (True, "loaded") if e else (False, f"still {(_entries(ha).get(a['entry_id']) or {}).get('state')}")
    return check, (lambda a, s: f"Reload {s['title']} (now {s['state']}). Nothing is deleted."), run, verify


_ENTITY_FIELDS = {"disabled": "disabled_by", "hidden": "hidden_by", "name": "name", "area_id": "area_id"}


def _w_set_entity():
    def check(ha, a):
        ids = _ids(a.get("entity_ids"))
        changes = {k: a[k] for k in _ENTITY_FIELDS if k in a}
        if not changes:
            return False, "nothing to change", None
        if "name" in changes and len(ids) > 1:
            return False, "rename one entity at a time", None
        reg = _registry(ha)
        missing = [e for e in ids if e not in reg]
        if missing:
            return False, f"not in the registry: {', '.join(missing)}", None
        if changes.get("disabled"):
            used = _refs(ha, ids)
            if used:
                return False, "still used: " + "; ".join(f"{e} by {', '.join(u)}" for e, u in used.items()), None
        return True, "", {e: {f: reg[e].get(f) for f in _ENTITY_FIELDS.values()} for e in ids}

    def _payload(a):
        p = {}
        if "disabled" in a:
            p["disabled_by"] = "user" if a["disabled"] else None
        if "hidden" in a:
            p["hidden_by"] = "user" if a["hidden"] else None
        if "name" in a:
            p["name"] = a["name"] or None
        if "area_id" in a:
            p["area_id"] = a["area_id"] or None
        return p

    def preview(a, snap):
        n = len(snap)
        noun = f"{n} entit{'y' if n == 1 else 'ies'}"
        parts = []
        if "disabled" in a:
            parts.append("disable" if a["disabled"] else "re-enable")
        if "hidden" in a:
            parts.append("hide" if a["hidden"] else "unhide")
        if "name" in a:
            parts.append(f"rename to \"{a['name']}\"" if a["name"] else "reset the name")
        if "area_id" in a:
            parts.append(f"move to area {a['area_id']}" if a["area_id"] else "clear the area")
        verb = " and ".join(parts) or "change"
        return f"{verb[0].upper() + verb[1:]} {noun}: " + ", ".join(snap)

    def run(ha, a, snap):
        p = _payload(a)
        done = []
        for e in snap:
            ha.ws({"type": "config/entity_registry/update", "entity_id": e, **p})
            done.append(e)
        return {"tool": "set_entity", "before": {e: snap[e] for e in done}}

    def verify(ha, a, snap):
        reg, p = _registry(ha), _payload(a)
        bad = [e for e in snap if any((reg.get(e) or {}).get(k) != v for k, v in p.items())]
        return (not bad, "applied" if not bad else f"not applied to {', '.join(bad)}")
    return check, preview, run, verify


def _w_remove_orphans():
    def check(ha, a):
        ids = _ids(a.get("entity_ids"))
        reg, st, entries = _registry(ha), _states(ha), _entries(ha)
        bad = []
        for e in ids:
            r, s = reg.get(e), st.get(e) or {}
            orphan = r and (r.get("config_entry_id") not in entries or (s.get("attributes") or {}).get("restored") or e not in st)
            loading = r and (entries.get(r.get("config_entry_id")) or {}).get("state") in ("setup_retry", "setup_in_progress", "not_loaded")
            if not orphan or loading:
                bad.append(e)
        if bad:
            return False, "not orphans (their integration still provides them or is still starting): " + ", ".join(bad), None
        used = _refs(ha, ids)
        if used:
            return False, "still used: " + "; ".join(f"{e} by {', '.join(u)}" for e, u in used.items()), None
        return True, "", {e: reg[e].get("config_entry_id") for e in ids}

    def run(ha, a, snap):
        for e in snap:
            ha.ws({"type": "config/entity_registry/remove", "entity_id": e})
        return None

    def verify(ha, a, snap):
        reg = _registry(ha)
        left = [e for e in snap if e in reg]
        return (not left, "removed" if not left else f"still there: {', '.join(left)}")
    return check, (lambda a, s: f"Remove {len(s)} leftover entities nothing uses (permanent): " + ", ".join(s)), run, verify


def _w_upsert(kind):
    # kind: "automation" | "script"
    def _key(a):
        if kind == "automation":
            k = str(a.get("id") or "")
            if not re.fullmatch(r"[\w-]{1,64}", k):
                raise ValueError("automation id must be letters, digits, - or _")
        else:
            k = str(a.get("object_id") or "").removeprefix("script.")
            if not OBJ_RE.match(k):
                raise ValueError("object_id must be lowercase letters, digits or _")
        return k

    def check(ha, a):
        k = _key(a)
        cfg = a.get("config")
        if not isinstance(cfg, dict) or not cfg:
            return False, "config must be a mapping", None
        need = ("triggers", "trigger") if kind == "automation" else ("sequence",)
        if not any(x in cfg for x in need):
            return False, f"config needs {' or '.join(need)}", None
        old = ha.get(f"/api/config/{kind}/config/{k}")
        return True, "", {"key": k, "old": old if isinstance(old, dict) else None}

    def preview(a, snap):
        verb = "Edit" if snap["old"] else "Create"
        return f"{verb} {kind} {snap['key']}:\n" + _diff(snap["old"], a["config"], f"{kind}/{snap['key']}")

    def run(ha, a, snap):
        res = ha.post(f"/api/config/{kind}/config/{snap['key']}", a["config"])
        if isinstance(res, dict) and res.get("result") not in (None, "ok"):
            raise RuntimeError(str(res)[:200])
        return {"tool": f"upsert_{kind}", "key": snap["key"], "old": snap["old"]}

    def verify(ha, a, snap):
        now = ha.get(f"/api/config/{kind}/config/{snap['key']}")
        if not isinstance(now, dict):
            return False, "config not saved"
        if kind == "automation":
            ent = _wait(lambda: next((e for e, s in _states(ha).items() if e.startswith("automation.")
                                      and (s.get("attributes") or {}).get("id") == snap["key"]
                                      and s.get("state") != "unavailable"), None), 15)
            return (bool(ent), f"{ent} is {_states(ha)[ent]['state']}" if ent else "automation didn't load")
        return True, "saved"
    return check, preview, run, verify


F_SPECIFIC, F_BACKUP = 2, 8      # Home Assistant's UpdateEntityFeature bits


def _radar_row(ha, entity_id):
    """Update Radar's row for this update (anything but Home Assistant itself, which has its own check), or None."""
    from . import updates
    try:
        return next((r for r in updates.check(ha)["updates"] if entity_id in (r.get("entity_ids") or [])), None)
    except Exception as e:
        print(f"[agent] Update Radar couldn't check {entity_id}: {e!r}", flush=True)
        return {"verdict": "read", "label": "Read this first", "why": "Couldn't check the release notes.", "url": None}


def _is_community(row) -> bool:
    """A Marketplace project: those can be put back to an older version."""
    return bool(row) and row.get("category") in ("integration", "plugin", "theme", "template")


def _backup_now(ha, seconds=15 * 60):
    """Make a backup and wait until it's really finished. Raises if it isn't, so nothing gets updated without one."""
    last = lambda: (ha.ws({"type": "backup/info"}) or {}).get("last_completed_automatic_backup")  # noqa: E731
    before = last()
    ha.ws({"type": "backup/generate_with_automatic_settings"})
    if not _wait(lambda: last() not in (None, before), seconds, 5):
        raise RuntimeError("the backup didn't finish, so the update wasn't started")


def _w_install_update():
    """Install one pending update with a backup, then compare health. Core updates must pass Update Radar,
    and so must custom integrations and cards."""
    def check(ha, a):
        eid = _eid(a.get("entity_id"))
        if not eid.startswith("update."):
            return False, "not an update entity", None
        s = _states(ha).get(eid)
        if not s:
            return False, "no such update", None
        at = s.get("attributes") or {}
        if s.get("state") != "on":
            return False, f"already up to date ({at.get('installed_version')})", None
        if is_self_update(eid, at):
            return False, "Caretaker doesn't update itself; update this app from the Apps page", None
        a_now, a_new = _vt(at.get("installed_version")), _vt(at.get("latest_version"))
        if a_now and a_new and a_new < a_now:
            return False, (f"'latest' ({at.get('latest_version')}) is older than what's installed "
                           f"({at.get('installed_version')}); that would be a downgrade, so it's skipped"), None
        if at.get("in_progress"):
            return False, "an install is already running", None
        snap = {"title": at.get("title") or eid, "from": at.get("installed_version"), "to": at.get("latest_version"),
                "core": eid == "update.home_assistant_core_update", "radar": None, "before": _health(ha),
                "summary": str(at.get("release_summary") or "")[:300], "community": None,
                # Marketplace projects and most firmware can't back up on their own: Home Assistant refuses the
                # install if asked. Those get a full backup first instead.
                "own_backup": not isinstance(at.get("supported_features"), int) or bool(at["supported_features"] & F_BACKUP),
                "can_go_back": isinstance(at.get("supported_features"), int) and bool(at["supported_features"] & F_SPECIFIC)}
        if snap["core"]:
            try:
                r = _radar(ha, snap["to"], from_version=snap["from"])
            except Exception as e:
                r, snap["radar_error"] = None, str(e)[:120]
            if r:
                snap["radar"] = {"fix_first": [x["title"] for x in r["rows"] if x["verdict"] == "action"],
                                 "take_a_look": [x["title"] for x in r["rows"] if x["verdict"] == "check"],
                                 "total": r["total"]}
                if snap["radar"]["fix_first"] and not a.get("accept_flagged"):
                    return False, ("Update Radar says these break your setup; fix them first: "
                                   + "; ".join(snap["radar"]["fix_first"][:5])), None
        else:
            snap["community"] = _radar_row(ha, eid)
            c = snap["community"]
            if c and c["verdict"] == "wait" and not a.get("accept_flagged"):
                return False, f"Update Radar says wait: {c['why']}", None
        return True, "", snap

    def preview(a, s):
        lines = [f"Update {s['title']} from {s['from']} to {s['to']}. A backup is made first (it's how you roll back)."]
        if s["summary"]:
            lines.append(f"Release notes: {s['summary']}")
        c = s.get("community")
        if c:
            lines.append(f"Update Radar: {c['label']}. {c['why']}")
            lines += [f"  - from the notes: {q}" for q in (c.get("quotes") or [])[:4]]
            if c.get("url"):
                lines.append(f"Release notes: {c['url']}")
            if c.get("info"):
                lines.append(c["info"])
            if s["can_go_back"] and _is_community(c):
                lines.append(f"Undo puts version {s['from']} back.")
        if s["core"]:
            r = s["radar"]
            if not r:
                lines.append("Update Radar: no release data right now, so breaking changes weren't checked.")
            else:
                lines.append(f"Update Radar: {r['total']} breaking changes, {len(r['fix_first'])} need fixing first, "
                             f"{len(r['take_a_look'])} worth a look.")
                for x in r["take_a_look"][:5]:
                    lines.append(f"  - take a look: {x}")
                for x in r["fix_first"][:5]:
                    lines.append(f"  - flagged (you chose to go ahead): {x}")
            lines.append("Home Assistant restarts during the update (a few minutes).")
        lines.append(f"Afterwards it compares health with now: {len(s['before']['loaded'])} integrations loaded, "
                     f"{s['before']['unavailable']} entities unavailable.")
        return "\n".join(lines)

    def run(ha, a, s):
        if not s["own_backup"]:
            _backup_now(ha)
            ha.post("/api/services/update/install", {"entity_id": a["entity_id"]})
            if _is_community(s["community"]) and s["can_go_back"]:
                return {"tool": "install_update", "entity_id": a["entity_id"], "version": s["from"]}
            return None
        try:
            ha.post("/api/services/update/install", {"entity_id": a["entity_id"], "backup": True})
        except Exception as e:
            # A Core update restarts HA mid-request; a dropped connection here means it started.
            if not s["core"]:
                raise
            print(f"[agent] update request ended early ({e}); assuming the restart began", flush=True)
        return None

    def verify(ha, a, s):
        def installed():
            try:
                at = (_states(ha).get(a["entity_id"]) or {}).get("attributes") or {}
                return at.get("installed_version") == s["to"] and not at.get("in_progress")
            except Exception:
                return False   # HA restarting
        if not _wait(installed, 20 * 60 if s["core"] else 10 * 60, 10):
            return False, f"still not on {s['to']} after waiting; check Settings → System → Updates"
        _wait(lambda: False, 120 if s["core"] else 30, 10)   # let integrations finish starting
        after = _health(ha)
        restart = _is_community(s["community"]) and any(r.get("status") == "pending-restart" and r.get("installed_version") == s["to"]
                                         for r in _store(ha))
        broke = [s["before"]["titles"].get(e, e) for e in s["before"]["loaded"] if e not in after["loaded"]]
        worse = after["unavailable"] - s["before"]["unavailable"]
        if broke or worse > 10:
            why = []
            if broke:
                why.append("stopped loading: " + ", ".join(broke[:6]))
            if worse > 10:
                why.append(f"{worse} more entities unavailable")
            return False, ("updated, but " + "; ".join(why) + ". To roll back: Settings → System → Backups, restore the "
                           "backup made just before this update.")
        if restart:
            return True, (f"{s['to']} is downloaded. Restart Home Assistant to start using it; until then the old version "
                          "keeps running, so this can't tell yet whether the new one works")
        return True, f"on {s['to']}; all {len(s['before']['loaded'])} integrations still load"
    return check, preview, run, verify


def _store(ha):
    for store in ("marketplace", "hacs"):
        got = ha.ws_many([{"type": f"{store}/repositories/list"}])[0]
        if isinstance(got, list):
            return [r for r in got if isinstance(r, dict) and r.get("installed")]
    return []


def _w_dashboard_view():
    """Add or replace one view of a UI-managed (storage) dashboard. Owner sees a diff; undo restores it."""
    def _cfg(ha, url):
        return ha.ws({"type": "lovelace/config", **({"url_path": url} if url else {})})

    def check(ha, a):
        url = a.get("dashboard") or None
        view = a.get("view")
        if url is not None and not re.fullmatch(r"[a-z0-9_-]{1,64}", str(url)):
            return False, "dashboard must be a dashboard url_path (or empty for the default)", None
        if not isinstance(view, dict) or not re.fullmatch(r"[a-z0-9_-]{1,64}", str(view.get("path") or "")):
            return False, "view needs a path (lowercase letters, digits, - or _)", None
        if not isinstance(view.get("cards") or view.get("sections") or [], list):
            return False, "view cards/sections must be a list", None
        try:
            cfg = _cfg(ha, url)
        except Exception as e:
            return False, f"can't read that dashboard ({str(e)[:80]}); it may be YAML-managed", None
        if not isinstance(cfg, dict) or "views" not in cfg:
            return False, "that dashboard isn't UI-managed", None
        old = next((v for v in cfg["views"] if v.get("path") == view["path"]), None)
        return True, "", {"url": url, "config": cfg, "old": old}

    def preview(a, s):
        where = f"dashboard '{s['url']}'" if s["url"] else "the default dashboard"
        verb = "Replace" if s["old"] else "Add"
        return f"{verb} view '{a['view']['path']}' on {where}:\n" + _diff(s["old"], a["view"], f"view/{a['view']['path']}")

    def run(ha, a, s):
        import copy
        new = copy.deepcopy(s["config"])
        views = [v for v in new["views"] if v.get("path") != a["view"]["path"]]
        idx = next((i for i, v in enumerate(new["views"]) if v.get("path") == a["view"]["path"]), len(views))
        views.insert(idx, a["view"])
        new["views"] = views
        ha.ws({"type": "lovelace/config/save", "config": new, **({"url_path": s["url"]} if s["url"] else {})})
        return {"tool": "upsert_dashboard_view", "url": s["url"], "config": s["config"]}

    def verify(ha, a, s):
        cfg = _cfg(ha, s["url"]) or {}
        ok = any(v == a["view"] for v in cfg.get("views", []))
        return ok, "view saved" if ok else "the dashboard didn't keep the view"
    return check, preview, run, verify


def undo(ha, rec):
    """Put back what a step changed. Raises if it can't."""
    t = rec.get("tool")
    if t == "install_update":
        ha.post("/api/services/update/install", {"entity_id": rec["entity_id"], "version": rec["version"]})
    elif t == "set_entity":
        for e, before in rec["before"].items():
            ha.ws({"type": "config/entity_registry/update", "entity_id": e, **before})
    elif t == "upsert_dashboard_view":
        ha.ws({"type": "lovelace/config/save", "config": rec["config"], **({"url_path": rec["url"]} if rec["url"] else {})})
    elif t in ("upsert_automation", "upsert_script"):
        kind = t.split("_", 1)[1]
        if rec.get("old"):
            ha.post(f"/api/config/{kind}/config/{rec['key']}", rec["old"])
        else:
            ha.delete(f"/api/config/{kind}/config/{rec['key']}")
    else:
        raise ValueError("this step can't be undone")


# ---------------- registry ----------------
READ = {
    "get_overview": (t_overview, "Health summary: score, counts, top findings.", {}),
    "list_integrations": (t_list_integrations, "Integrations (config entries); filter by state e.g. setup_retry.", {"state": "str?"}),
    "get_integration": (t_get_integration, "One integration and its entities.", {"entry_id": "str"}),
    "search_entities": (t_search_entities, "Find entities by text, domain or state.", {"query": "str?", "domain": "str?", "state": "str?", "limit": "int?"}),
    "get_entity": (t_get_entity, "One entity: state, attributes, registry, what uses it.", {"entity_id": "str"}),
    "references": (t_references, "What uses these entities (automations, scripts, scenes, helpers, dashboards).", {"entity_ids": "list"}),
    "list_unavailable": (t_list_unavailable, "Unavailable entities grouped by integration, with days down and whether the integration still provides them.", {"entry_id": "str?"}),
    "get_logs": (t_get_logs, "Recent warnings/errors, optionally filtered by text.", {"search": "str?", "limit": "int?"}),
    "get_history": (t_get_history, "State changes of one entity over the last N hours (max 168).", {"entity_id": "str", "hours": "int?"}),
    "get_automation": (t_get_automation, "An automation's config (by its entity id).", {"entity_id": "str"}),
    "get_script": (t_get_script, "A script's config.", {"object_id": "str"}),
    "list_repairs": (t_list_repairs, "Open repair issues.", {}),
    "list_updates": (t_list_updates, "Pending updates.", {}),
    "get_backups": (t_get_backups, "Latest backups.", {}),
    "get_update_radar": (t_get_update_radar, "Breaking changes between the installed Home Assistant and a version (default: latest), matched to this setup.", {"version": "str?"}),
}

WRITE = {
    "create_backup": (_w_backup(), "none", "Make a backup with the owner's automatic-backup settings.", {}),
    "reload_integration": (_w_reload(), "none", "Reload an integration (retries setup; deletes nothing).", {"entry_id": "str"}),
    "set_entity": (_w_set_entity(), "low", "Disable/enable, hide/unhide, rename or move entities. Refuses to disable anything in use.",
                   {"entity_ids": "list", "disabled": "bool?", "hidden": "bool?", "name": "str?", "area_id": "str?"}),
    "remove_orphan_entities": (_w_remove_orphans(), "low", "Delete leftover entities whose integration no longer provides them and nothing uses. Permanent.",
                               {"entity_ids": "list"}),
    "upsert_automation": (_w_upsert("automation"), "medium", "Create or replace an automation (UI-editable, by id). Owner sees a diff.",
                          {"id": "str", "config": "dict"}),
    "upsert_script": (_w_upsert("script"), "medium", "Create or replace a script (by object_id). Owner sees a diff.",
                      {"object_id": "str", "config": "dict"}),
    "upsert_dashboard_view": (_w_dashboard_view(), "medium", "Add or replace one view (by path) of a UI-managed dashboard "
                              "(dashboard = url_path, empty for the default). Owner sees a diff; undo restores the dashboard.",
                              {"dashboard": "str?", "view": "dict"}),
    "install_update": (_w_install_update(), "high", "Install one pending update (update.* entity) with a backup first, then compare health. "
                       "Core updates are refused while Update Radar has fix-first items, and anything else while it says "
                       "Wait, unless accept_flagged is true.",
                       {"entity_id": "str", "accept_flagged": "bool?"}),
}

UNDOABLE = {"set_entity", "upsert_automation", "upsert_script", "upsert_dashboard_view"}
RISK_ORDER = {"none": 0, "low": 1, "medium": 2, "high": 3}


def catalogue() -> dict:
    """What the server's prompt is allowed to offer the model (names + args only)."""
    return {"read": {k: {"about": v[1], "args": v[2]} for k, v in READ.items()},
            "write": {k: {"about": v[2], "risk": v[1], "args": v[3]} for k, v in WRITE.items()}}


def run_read(ha, name, args) -> str:
    fn = READ[name][0]
    try:
        return _clip(fn(ha, args if isinstance(args, dict) else {}))
    except ValueError as e:
        return _clip({"error": str(e)})
    except Exception as e:  # a failing read shouldn't end the investigation
        return _clip({"error": f"{type(e).__name__}: {str(e)[:200]}"})
