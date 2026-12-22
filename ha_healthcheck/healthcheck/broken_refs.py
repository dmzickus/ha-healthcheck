"""Find automations, scripts and dashboards that point at things that no longer exist.

Read-only and local: Home Assistant hands over each loaded config, this file looks up every entity, device
and action it names, and only the ids that are missing (never the configs) end up in a finding.

Deliberately careful, because a false alarm costs more trust than a missed one:
- names built at run time ("sensor." ~ room) are skipped, and so are steps switched off in the editor
- automations that are turned off and hidden dashboard views are skipped
- nothing is reported while Home Assistant is still starting, or if a lookup failed
"""
import difflib
import re

ID = re.compile(r"[a-z][a-z0-9_]*\.[a-z0-9_]+")
HEX = re.compile(r"[0-9a-f]{32}")
ENTITY_KEYS = {"entity_id", "entity", "entities", "snapshot_entities", "camera_image", "camera_entity"}
ACTION_KEYS = {"action", "service", "perform_action"}
SKIP_KEYS = {"event_data", "alias", "description", "title", "name", "message"}
# {{ states('x.y') }}, is_state("x.y", ...), and [[[ states['x.y'] ]]] in cards. The id must be the whole
# literal, and not glued to something else with ~ or +.
_Q = r"""(['"])([a-z][a-z0-9_]*\.[a-z0-9_]+)\1(?!\s*[~+%])"""
TPL_CALL = re.compile(r"\b(?:states|is_state|state_attr|is_state_attr|has_value|expand|state_translated)\s*[(\[]\s*" + _Q)
TPL_DOT = re.compile(r"(?<![\w.'\"])states\.([a-z][a-z0-9_]*)\.([a-z0-9_]+)")
# This app publishes these itself; after a Home Assistant restart they come back a moment later.
OWN = {"sensor.caretaker_status", "sensor.health_check_score"}
BAD_ENTRY = {"setup_error", "setup_retry", "migration_error", "failed_unload", "setup_in_progress", "not_loaded"}
MAX_CONFIGS = 1500


def _rows(v, key):
    return [x for x in v if isinstance(x, dict) and isinstance(x.get(key), str)] if isinstance(v, list) else []


def _is_template(s: str) -> bool:
    return "{{" in s or "{%" in s or "[[[" in s


def _from_template(s: str) -> set:
    out = {m.group(2) for m in TPL_CALL.finditer(s)}
    for m in TPL_DOT.finditer(s):
        out.add(f"{m.group(1)}.{m.group(2)}")
    return {e for e in out if not e.endswith("_")}


def extract(cfg) -> dict:
    """Everything a config names outright: {'entities', 'devices', 'actions', 'scenes', 'dynamic_scenes'}."""
    out = {"entities": set(), "devices": set(), "actions": set(), "scenes": set(), "dynamic_scenes": False, "maybe": set()}

    def ids(v):
        if isinstance(v, str):
            if _is_template(v):
                out["entities"].update(_from_template(v))
                return
            for part in v.split(","):
                part = part.strip()
                if ID.fullmatch(part) or HEX.fullmatch(part):
                    out["entities"].add(part)
        elif isinstance(v, list):
            for x in v:
                ids(x) if isinstance(x, str) else walk(x, False)
        elif isinstance(v, dict):
            for k, x in v.items():          # scene.apply style: {light.a: on, light.b: {...}}
                if isinstance(k, str) and ID.fullmatch(k):
                    out["entities"].add(k)
            walk(v, False)

    def walk(n, blueprint):
        if isinstance(n, list):
            for x in n:
                walk(x, blueprint)
        elif isinstance(n, str):
            if _is_template(n):
                out["entities"].update(_from_template(n))
            elif blueprint and ID.fullmatch(n):
                out["maybe"].add(n)         # a blueprint input: could be an entity or an action
        elif isinstance(n, dict):
            if n.get("enabled") is False or n.get("visible") in (False, []):   # a view hidden from everyone
                return
            for k, v in n.items():
                if k in SKIP_KEYS and not (isinstance(v, str) and _is_template(v)):
                    continue
                if k in ENTITY_KEYS:
                    ids(v)
                elif k == "device_id":
                    for x in v if isinstance(v, list) else [v]:
                        if isinstance(x, str) and HEX.fullmatch(x):
                            out["devices"].add(x)
                elif k in ACTION_KEYS and isinstance(v, str):
                    if ID.fullmatch(v):
                        out["actions"].add(v)
                elif k == "scene_id" and isinstance(v, str):   # scene.create makes scenes at run time
                    if _is_template(v):
                        out["dynamic_scenes"] = True
                    else:
                        out["scenes"].add("scene." + v)
                else:
                    if k == "scene" and isinstance(v, str) and ID.fullmatch(v):
                        out["entities"].add(v)
                    walk(v, blueprint or k == "use_blueprint")

    walk(cfg, False)
    return out


def fetch(ws_many, states) -> dict | None:
    """Read the loaded configs. ws_many(cmds) -> results, None for each one that failed."""
    autos = [s["entity_id"] for s in _rows(states, "entity_id")
             if s["entity_id"].startswith("automation.") and s.get("state") != "off"]
    scripts = [s["entity_id"] for s in _rows(states, "entity_id") if s["entity_id"].startswith("script.")]
    items = (autos + scripts)[:MAX_CONFIGS]
    cmds = [{"type": "config/device_registry/list"}, {"type": "get_services"}, {"type": "lovelace/dashboards/list"}]
    cmds += [{"type": e.split(".")[0] + "/config", "entity_id": e} for e in items]
    res = ws_many(cmds)
    dashes = [None] + [d["url_path"] for d in _rows(res[2], "url_path")]
    dcfg = ws_many([{"type": "lovelace/config", **({"url_path": u} if u else {})} for u in dashes])
    return {
        "devices": res[0], "services": res[1],
        "configs": {e: r.get("config") for e, r in zip(items, res[3:]) if isinstance(r, dict)},
        "dashboards": {u or "default": c for u, c in zip(dashes, dcfg) if isinstance(c, dict)},
    }


def _singular(s: str) -> str:
    return re.sub(r"s(?=_|$)", "", s)


def _guess(eid: str, known_by_domain: dict) -> str | None:
    """A likely new name after a rename. Only a close match, and only if there's exactly one."""
    dom, obj = eid.split(".", 1)
    pool = known_by_domain.get(dom, [])
    again = [o for o in pool if re.fullmatch(re.escape(obj) + r"_\d", o)]   # re-added devices come back as name_2
    if again:
        return f"{dom}.{again[0]}" if len(again) == 1 else None
    near = [o for o in difflib.get_close_matches(obj, pool, n=5, cutoff=0.88)
            if re.findall(r"\d+", o) == re.findall(r"\d+", obj)          # lamp_1 is not a renamed lamp_2
            and _singular(o) != _singular(obj)]                           # nor kitchen_light the kitchen_lights group
    return f"{dom}.{near[0]}" if len(near) == 1 else None


def scan(raw: dict, refs: dict | None) -> dict | None:
    """{'checked': n, 'items': [{'where', 'kind', 'missing': [{'id', 'why', 'guess'}]}]}, or None if it can't tell."""
    if not isinstance(refs, dict) or not isinstance(refs.get("devices"), list) or not isinstance(refs.get("services"), dict):
        return None
    if (raw.get("config") or {}).get("state", "RUNNING") != "RUNNING":
        return None
    states, reg = _rows(raw.get("states"), "entity_id"), _rows(raw.get("entity_registry"), "entity_id")
    if not states or not reg:
        return None
    configs = {**(refs.get("configs") or {})}
    found = {w: extract(c) for w, c in configs.items() if c}
    dash = {w: extract(c) for w, c in (refs.get("dashboards") or {}).items()}

    live = {s["entity_id"] for s in states} | OWN
    disabled = {r["entity_id"] for r in reg if r.get("disabled_by")}
    known = live | {r["entity_id"] for r in reg}
    reg_ids = {r.get("id") for r in reg}
    devices = {d.get("id") for d in refs["devices"] if isinstance(d, dict)}
    services = {f"{d}.{s}" for d, v in refs["services"].items() if isinstance(v, dict) for s in v}
    domains = {e.split(".")[0] for e in known} | {"light", "switch", "sensor", "binary_sensor", "climate", "cover", "fan", "lock"}
    known |= {s for x in found.values() for s in x["scenes"]}
    any_dynamic = any(x["dynamic_scenes"] for x in found.values())
    down = {e.get("domain") for e in _rows(raw.get("config_entries"), "domain")
            if e.get("state") in BAD_ENTRY and not e.get("disabled_by")}
    by_domain: dict = {}
    for e in live:
        d, o = e.split(".", 1)
        by_domain.setdefault(d, []).append(o)

    def missing(x):
        out, picked = [], 0
        ents = x["entities"] | {m for m in x["maybe"] if m.split(".")[0] in domains and m not in services}
        for e in sorted(ents):
            if HEX.fullmatch(e):
                if e not in reg_ids:
                    picked += 1
            elif e in disabled and e not in live:
                out.append({"id": e, "why": "disabled", "guess": None})
            elif e not in known and not (e.startswith("scene.") and any_dynamic):
                out.append({"id": e, "why": "gone", "guess": _guess(e, by_domain)})
        if picked:   # device triggers/actions store an internal id, so there's no name left to show
            out.append({"id": f"{picked} removed entit{'ies' if picked > 1 else 'y'} (picked by device)", "why": "gone", "guess": None})
        gone_dev = sum(1 for d in x["devices"] if d not in devices)
        if gone_dev:
            out.append({"id": f"{gone_dev} removed device{'s' if gone_dev > 1 else ''}", "why": "gone", "guess": None})
        for a in sorted(x["actions"]):
            d = a.split(".")[0]
            # An integration that's down right now takes its actions with it; that's reported on its own.
            if a not in services and d not in down and not (d in ("notify", "tts") and down):
                out.append({"id": f"action {a}", "why": "gone", "guess": None})
        return out

    items = [{"where": w, "kind": w.split(".")[0], "missing": m} for w, x in found.items() if (m := missing(x))]
    items += [{"where": w, "kind": "dashboard", "missing": m} for w, x in dash.items() if (m := missing(x))]
    items.sort(key=lambda i: (-len(i["missing"]), i["where"]))
    return {"checked": len(found) + len(dash), "items": items}


def summary(items: list[dict], budget: int = 560) -> str:
    """As many whole lines as fit; the report server keeps 600 characters of a finding's detail."""
    out, used = [], 0
    for n, i in enumerate(items):
        s = line(i)
        if out and used + len(s) > budget - 20:
            return "; ".join(out) + f"; and {len(items) - n} more"
        out.append(s)
        used += len(s) + 2
    return "; ".join(out)


def line(item: dict, limit: int = 4) -> str:
    bits = [m["id"] + (" (disabled)" if m["why"] == "disabled" else "") + (f" (now {m['guess']}?)" if m["guess"] else "")
            for m in item["missing"]]
    more = f" and {len(bits) - limit} more" if len(bits) > limit else ""
    return f"{item['where']} → {', '.join(bits[:limit])}{more}"
