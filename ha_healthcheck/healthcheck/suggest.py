"""Ideas for your setup: groups, scripts and automations this home looks ready for.

Plain rules, no AI, nothing sent. It reads what Home Assistant already knows (areas, sensors, automations and
the last 10 days of on/off history) and suggests only things nothing covers yet. Each idea carries YAML to
paste, or, with Caretaker+, a request the agent turns into a plan the owner approves. "Not for me" is remembered.
"""
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

import yaml

from .broken_refs import extract, fetch as fetch_refs

DISMISSED = Path(os.environ.get("SUGGEST_STATE", "/data/suggest.json"))
DAYS = 10
MAX_IDEAS = 8
MAX_HISTORY = 80
TOGETHER_SECS, TOGETHER_MIN, TOGETHER_SHARE = 45, 5, 0.7
ROUTINE_DAYS, ROUTINE_WINDOW = 6, 15          # on 6+ different days, within 15 minutes either side
SWITCHABLE = ("light.", "switch.", "fan.", "media_player.")
ALARM = {"moisture": "water leak", "smoke": "smoke", "gas": "gas", "carbon_monoxide": "carbon monoxide"}
OPENING = {"door", "window", "garage_door", "opening"}
MOTION = {"motion", "occupancy", "presence"}
NOT_ROOM_LIGHT = {"humidifier", "fan", "climate", "media_player", "vacuum", "camera", "lock", "cover", "siren"}
LOGIC_ELSEWHERE = {"nodered", "pyscript", "appdaemon"}


# ---------- reading Home Assistant ----------
def read(ha, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    states = [s for s in ha.get("/api/states") or [] if isinstance(s, dict) and isinstance(s.get("entity_id"), str)]
    reg, dev, areas, entries, services = ha.ws_many([
        {"type": "config/entity_registry/list"}, {"type": "config/device_registry/list"}, {"type": "config/area_registry/list"},
        {"type": "config_entries/get"}, {"type": "get_services"}])
    # Automations that are switched off count too: someone already made one and decided against it.
    refs = fetch_refs(ha.ws_many, [{**s, "state": "on"} if s["entity_id"].startswith("automation.") else s for s in states]) or {}
    d = {"states": states, "registry": reg or [], "devices": dev or [], "areas": areas or [], "entries": entries or [],
         "services": services or {}, "configs": refs.get("configs") or {}, "dashboards": refs.get("dashboards") or {}}
    want = [e for e in history_wanted(d)][:MAX_HISTORY]
    d["history"] = []
    if want:
        start = (now - timedelta(days=DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        d["history"] = ha.get(f"/api/history/period/{start}?filter_entity_id={','.join(want)}&end_time={now.strftime('%Y-%m-%dT%H:%M:%SZ')}"
                              "&minimal_response&no_attributes&significant_changes_only=0") or []
    d["tz"] = (ha.get("/api/config") or {}).get("time_zone")
    return d


class Home:
    """Lookups shared by the rules."""

    def __init__(self, d: dict):
        self.states = {s["entity_id"]: s for s in d["states"]}
        self.reg = {r["entity_id"]: r for r in d["registry"] if isinstance(r, dict) and r.get("entity_id")}
        self.dev = {x.get("id"): x for x in d["devices"] if isinstance(x, dict)}
        self.area_names = {a.get("area_id"): a.get("name") or a.get("area_id") for a in d["areas"] if isinstance(a, dict)}
        self.on_device: dict = {}
        for e, r in self.reg.items():
            if r.get("device_id"):
                self.on_device.setdefault(r["device_id"], set()).add(e)
        self.groups = {}
        for e, s in self.states.items():
            m = (s.get("attributes") or {}).get("entity_id")
            if isinstance(m, list) and m and not e.startswith("scene."):
                self.groups[e] = {x for x in m if isinstance(x, str)}
        self.members = set().union(*self.groups.values()) if self.groups else set()
        self.uses = [self._uses(c) for c in d["configs"].values() if c]
        self.uses += [({x for x in (s.get("attributes") or {}).get("entity_id") or []}, "") for e, s in self.states.items() if e.startswith("scene.")]
        self.used = set().union(*[u for u, _ in self.uses]) if self.uses else set()
        self.text = "\n".join(t for _, t in self.uses)
        self.elsewhere = bool(LOGIC_ELSEWHERE & ({e.get("domain") for e in d["entries"] if isinstance(e, dict)} | set(d["services"])))

    def _uses(self, cfg) -> tuple[set, str]:
        """Every entity a config can touch: named, inside a group, or reached through a device, area, floor or label."""
        x = extract(cfg)
        got = set(x["entities"]) | set(x["maybe"])
        by_id = {r.get("id"): e for e, r in self.reg.items()}
        got |= {by_id[e] for e in got if e in by_id}
        for dv in x["devices"]:
            got |= self.on_device.get(dv, set())
        txt = json.dumps(cfg, default=str)
        areas = {a for a in self.area_names if a and re.search(rf'"{re.escape(str(a))}"', txt)}
        if '"floor_id"' in txt or '"label_id"' in txt:
            areas = set(self.area_names)
        if areas:
            got |= {e for e in self.reg if self.area(e) in areas}
        for _ in range(3):
            got |= set().union(*[self.groups[g] for g in got if g in self.groups] or [set()])
        return got, txt

    def area(self, e: str):
        r = self.reg.get(e) or {}
        return r.get("area_id") or (self.dev.get(r.get("device_id")) or {}).get("area_id")

    def ok(self, e: str) -> bool:
        """A real, working thing people see: not hidden, disabled, a setting, or offline."""
        r, s = self.reg.get(e) or {}, self.states.get(e) or {}
        # Making a group offers to hide its members, so a hidden light inside a group is still a light in the room.
        hidden = r.get("hidden_by") and not (e.startswith("light.") and e in self.members)
        return (s.get("state") not in (None, "unavailable", "unknown") and not r.get("disabled_by") and not hidden
                and not r.get("entity_category"))

    def cls(self, e: str):
        return ((self.states.get(e) or {}).get("attributes") or {}).get("device_class")

    def name(self, e: str) -> str:
        return str(((self.states.get(e) or {}).get("attributes") or {}).get("friendly_name") or e)

    def room_light(self, e: str) -> bool:
        if not e.startswith("light.") or e in self.groups or not self.ok(e):
            return False
        sibs = self.on_device.get((self.reg.get(e) or {}).get("device_id"), set())
        return not any(x.split(".")[0] in NOT_ROOM_LIGHT for x in sibs)

    def lights_in(self, area) -> list:
        return sorted(e for e in self.states if self.area(e) == area and self.room_light(e)) if area else []


def history_wanted(d: dict) -> list:
    h = Home({**d, "configs": {}})
    return sorted(e for e in h.states if e.startswith(SWITCHABLE) and h.ok(e) and e not in h.groups
                  and (not e.startswith("light.") or h.room_light(e)))


# ---------- the rules ----------
def _idea(kind, what, title, why, config=None, how=None, ask=None, order=5):
    return {"id": hashlib.sha256(f"{kind}|{'|'.join(sorted(what))}".encode()).hexdigest()[:12], "kind": kind, "title": title, "why": why,
            "yaml": yaml.safe_dump(config, sort_keys=False, allow_unicode=True) if config else None, "how": how, "ask": ask, "order": order}


def _list(names: list, n: int = 4) -> str:
    names = list(names)
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:n]) + f" and {len(names) - n} more" if len(names) > n else ", ".join(names[:-1]) + " and " + names[-1]


def _tell(title: str, message: str) -> dict:
    return {"action": "persistent_notification.create", "data": {"title": title, "message": message}}


PHONE = " It notifies inside Home Assistant; to reach your phone, swap that action for your phone's notify action."


def alarms(h: Home):
    for dc, word in ALARM.items():
        es = sorted(e for e in h.states if e.startswith("binary_sensor.") and h.cls(e) == dc and h.ok(e) and e not in h.used)
        if es:
            yield _idea("alarm", es, f"Get told about a {word} alarm" if dc != "moisture" else "Get told about a water leak",
                        f"No automation uses {_list([h.name(e) for e in es])}.{PHONE}",
                        {"alias": f"{word.capitalize()} alert", "mode": "parallel",
                         "triggers": [{"trigger": "state", "entity_id": es, "from": "off", "to": "on"}],
                         "actions": [_tell(f"{word.capitalize()} detected", "{{ trigger.to_state.name }}")]},
                        ask=f"Make an automation that notifies me right away when any of these detect a {word}: {', '.join(es)}.", order=0)


def motion_lights(h: Home):
    by_area: dict = {}
    for e in h.states:
        if e.startswith("binary_sensor.") and h.cls(e) in MOTION and h.ok(e) and h.area(e):
            dev = (h.reg.get(e) or {}).get("device_id")
            if not any(x.startswith(("camera.", "device_tracker.")) for x in h.on_device.get(dev, ())):
                by_area.setdefault(h.area(e), []).append(e)
    for area, es in sorted(by_area.items()):
        lights = h.lights_in(area)
        if not lights or any(e in h.used for e in es):      # any sensor in the room already does something
            continue
        room, es = h.area_names.get(area, area), sorted(es)
        yield _idea("motion", es, f"Motion lights in {room}",
                    f"{_list([h.name(e) for e in es])} {'is' if len(es) == 1 else 'are'} there, but no automation uses {'it' if len(es) == 1 else 'them'}. "
                    "This turns the lights on with motion and off 5 minutes after it stops.",
                    {"alias": f"{room} motion lights", "mode": "restart",
                     "triggers": [{"trigger": "state", "entity_id": es, "to": "on"}],
                     "actions": [{"action": "light.turn_on", "target": {"entity_id": lights}},
                                 {"wait_template": "{{ " + " and ".join(f"is_state('{e}', 'off')" for e in es) + " }}"},
                                 {"delay": {"minutes": 5}}, {"action": "light.turn_off", "target": {"entity_id": lights}}]},
                    ask=f"Make a motion light automation for {room}: when {', '.join(es)} detects motion turn on {', '.join(lights)}, "
                        "and turn them off 5 minutes after motion stops.", order=2)


def left_open(h: Home):
    es = sorted(e for e in h.states if e.startswith("binary_sensor.") and h.cls(e) in OPENING and h.ok(e))
    seen, pick = set(), []
    for e in es:                                   # one per device: some sensors show up twice
        dv = (h.reg.get(e) or {}).get("device_id") or e
        if dv not in seen:
            seen.add(dv)
            pick.append(e)
    free = [e for e in pick if not ({e} | h.on_device.get((h.reg.get(e) or {}).get("device_id"), set())) & h.used]
    if free:
        yield _idea("open", free, "Know when a door or window is left open",
                    f"No automation uses {_list([h.name(e) for e in free])}. This tells you when {'it' if len(free) == 1 else 'one'} stays open for 10 minutes.{PHONE}",
                    {"alias": "Left open alert", "mode": "parallel",
                     "triggers": [{"trigger": "state", "entity_id": free, "to": "on", "for": {"minutes": 10}}],
                     "actions": [_tell("Left open", "{{ trigger.to_state.name }} has been open for 10 minutes")]},
                    ask=f"Make an automation that notifies me when any of these stay open for 10 minutes: {', '.join(free)}.", order=3)


def batteries(h: Home):
    es = sorted(e for e in h.states if e.startswith("sensor.") and h.cls(e) == "battery" and (h.reg.get(e) or {}).get("platform") != "mobile_app"
                and re.fullmatch(r"\d+(\.\d+)?", str(h.states[e].get("state"))) and not (h.reg.get(e) or {}).get("disabled_by"))
    if len(es) < 3 or set(es) & h.used or re.search(r"batter(y|ies)", h.text, re.I):
        return
    low = [e for e in es if float(h.states[e]["state"]) < 20]
    yield _idea("battery", ["all"], "Get a warning before batteries die",
                f"You have {len(es)} battery devices and nothing watches them." + (f" {_list([h.name(e) for e in low])} is already under 20%." if len(low) == 1 else
                f" {len(low)} are already under 20%." if low else "") + PHONE,
                {"alias": "Low battery warning", "mode": "parallel",
                 "triggers": [{"trigger": "numeric_state", "entity_id": es, "below": 15}],
                 "conditions": ["{{ trigger.from_state.state not in ['unavailable', 'unknown'] }}"],
                 "actions": [_tell("Low battery", "{{ trigger.to_state.name }} is at {{ trigger.to_state.state }}%")]},
                ask=f"Make an automation that notifies me when any of these batteries drops below 15%: {', '.join(es)}.", order=4)


def nobody_home(h: Home):
    people = sorted(e for e in h.states if e.startswith("person.") and ((h.states[e].get("attributes") or {}).get("device_trackers")
                                                                         or (h.states[e].get("attributes") or {}).get("source")))
    blind = sorted(e for e in h.states if e.startswith("person.") and e not in people)
    lights = sorted(e for e in h.states if h.room_light(e))
    if not people or len(lights) < 2 or re.search(r"person\.|device_tracker\.|zone\.home|not_home|left_home", h.text):
        return
    yield _idea("away", ["home"], "Turn the lights off when everyone leaves",
                f"Home Assistant knows when {'you are' if len(people) == 1 else 'people are'} home, but no automation uses it."
                + (f" Careful: {_list([h.name(e) for e in blind])} {'has' if len(blind) == 1 else 'have'} no phone set up, so the lights "
                   "would go off on them." if blind else ""),
                {"alias": "Everyone left: lights off", "mode": "single",
                 "triggers": [{"trigger": "numeric_state", "entity_id": "zone.home", "below": 1, "for": {"minutes": 5}}],
                 "actions": [{"action": "light.turn_off", "target": {"entity_id": lights}}]},
                ask=f"Make an automation that turns off {', '.join(lights)} when nobody has been home for 5 minutes.", order=4)


def light_groups(h: Home):
    for area, room in sorted(h.area_names.items(), key=lambda x: str(x[1])):
        ls = h.lights_in(area)
        devs = {(h.reg.get(e) or {}).get("device_id") or e for e in ls}
        if len(devs) < 2 or any(len(set(ls) & m) >= 2 for g, m in h.groups.items() if g.startswith("light.")):
            continue
        yield _idea("group", ls, f"Group the {len(ls)} lights in {room}",
                    f"{_list([h.name(e) for e in ls])} have no group. One group gives you a single light for dashboards, voice and automations.",
                    how="Settings > Devices & services > Helpers > Create helper > Group > Light group, then pick: " + ", ".join(ls), order=5)


COMBINE = {"temperature": "temperature", "humidity": "humidity", "carbon_dioxide": "CO2"}


def combine(h: Home):
    """Several sensors measuring the same thing in one room -> one average. Many doors -> one "anything open?"."""
    averaged = {h.cls(e) for e in h.states if (h.reg.get(e) or {}).get("platform") in ("min_max", "statistics")}
    for area, room in sorted(h.area_names.items(), key=lambda x: str(x[1])):
        for dc, word in COMBINE.items():
            es = sorted(e for e in h.states if e.startswith("sensor.") and h.cls(e) == dc and h.area(e) == area and h.ok(e) and e not in h.groups
                        and re.fullmatch(r"-?\d+(\.\d+)?", str(h.states[e].get("state"))))
            es = [e for e in es if (h.reg.get(e) or {}).get("platform") not in ("min_max", "group", "statistics", "template")]
            if dc in averaged or len({(h.reg.get(e) or {}).get("device_id") or e for e in es}) < 2 or any(len(set(es) & m) >= 2 for m in h.groups.values()):
                continue
            yield _idea("combine", es, f"One {word} reading for {room}",
                        f"{_list([h.name(e) for e in es])} {'both' if len(es) == 2 else 'all'} measure it. An average is steadier for automations and simpler on a dashboard.",
                        how="Settings > Devices & services > Helpers > Create helper > Combine the state of several sensors, choose Arithmetic mean, then pick: "
                            + ", ".join(es), order=5)
    doors = sorted(e for e in h.states if e.startswith("binary_sensor.") and h.cls(e) in OPENING and h.ok(e) and e not in h.groups)
    if len({(h.reg.get(e) or {}).get("device_id") or e for e in doors}) >= 3 and not any(len(set(doors) & m) >= 2 for m in h.groups.values()):
        yield _idea("combine", ["doors"], "One sensor for \"is anything open?\"",
                    f"You have {len(doors)} door and window sensors. A group is open when any of them is, which is handy before bed or when leaving.",
                    how="Settings > Devices & services > Helpers > Create helper > Group > Binary sensor group, then pick: " + ", ".join(doors), order=5)


# What a person wants to see for a room, in this order. Cards are built in, so they work on every install.
SHOW_DOMAINS = ("light.", "climate.", "fan.", "humidifier.", "cover.", "lock.", "media_player.", "vacuum.", "switch.")
SHOW_CLASSES = ("temperature", "humidity", "carbon_dioxide", "motion", "occupancy", "door", "window")


def layouts(d: dict, h: Home):
    """A ready-made dashboard section for a room that's on none of the hand-made dashboards."""
    made = {k: c for k, c in (d.get("dashboards") or {}).items() if isinstance(c, dict) and c.get("views")}
    if not made:
        return
    shown = set().union(*[extract(c)["entities"] for c in made.values()])
    for _ in range(3):
        shown |= set().union(*[h.groups[g] for g in shown if g in h.groups] or [set()])
    txt = json.dumps(made, default=str)
    for area, room in sorted(h.area_names.items(), key=lambda x: str(x[1])):
        if re.search(rf'"area(_id)?": \[?"{re.escape(str(area))}"', txt):
            continue
        here = [e for e in h.states if h.area(e) == area and h.ok(e)]
        pick = [e for p in SHOW_DOMAINS for e in sorted(here) if e.startswith(p) and (p != "light." or e in h.groups or h.room_light(e))]
        pick += [e for c in SHOW_CLASSES for e in sorted(here) if e.startswith(("sensor.", "binary_sensor.")) and h.cls(e) == c]
        grouped = set().union(*[h.groups[g] for g in pick if g in h.groups] or [set()])
        pick = [e for e in pick if e not in grouped]
        if len(pick) < 3 or any(e in shown for e in pick):
            continue
        tiles = []
        for e in pick[:10]:
            c = {"type": "tile", "entity": e}
            if e.startswith("light."):
                c["features"] = [{"type": "light-brightness"}]
            tiles.append(c)
        yield _idea("layout", [str(area)], f"A dashboard section for {room}",
                    f"Nothing from {room} is on your dashboards. This puts {len(tiles)} things from it in one section.",
                    {"type": "grid", "cards": [{"type": "heading", "heading": room}] + tiles},
                    ask=f"Add a view for {room} to my dashboard with tiles for {', '.join(pick[:10])}.", order=6)


def _flips(d: dict, h: Home) -> dict:
    """{entity: [(timestamp, 'on'|'off')]}, only real changes between on and off (not coming back from offline)."""
    out = {}
    for rows in d.get("history") or []:
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            continue
        e, prev, got = rows[0].get("entity_id"), None, []
        for r in rows:
            s = r.get("state") if isinstance(r, dict) else None
            if e and e.startswith("media_player.") and s not in (None, "unavailable", "unknown"):
                s = "off" if s in ("off", "standby") else "on"
            if s in ("on", "off") and prev in ("on", "off") and s != prev:
                try:
                    got.append((datetime.fromisoformat(str(r.get("last_changed")).replace("Z", "+00:00")).timestamp(), s))
                except ValueError:
                    pass
            prev = s
        if e in h.states and got:
            out[e] = got
    return out


def together(d: dict, h: Home, flips: dict):
    """Things switched off by hand at about the same time, again and again."""
    off = {e: [t for t, s in v if s == "off"] for e, v in flips.items()}
    off = {e: v for e, v in off.items() if TOGETHER_MIN <= len(v) <= DAYS * 8}
    names, links = sorted(off), {}
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if any(a in u and b in u for u, _ in h.uses) or any(a in m and b in m for m in h.groups.values()):
                continue
            da, db = (h.reg.get(a) or {}).get("device_id"), (h.reg.get(b) or {}).get("device_id")
            if da and da == db:
                continue
            hits = sum(any(abs(t - u) <= TOGETHER_SECS for u in off[b]) for t in off[a])
            if hits >= TOGETHER_MIN and hits / max(len(off[a]), len(off[b])) >= TOGETHER_SHARE:
                links.setdefault(a, {})[b] = hits
                links.setdefault(b, {})[a] = hits
    left = set(links)
    while left:
        a = max(left, key=lambda e: (len(links[e]), e))
        team = [a]
        for b in sorted(links[a], key=lambda b: -links[a][b]):
            if b in left and len(team) < 6 and all(b in links[c] for c in team):
                team.append(b)
        left -= set(team)
        if len(team) < 2:
            continue
        n = min(links[x][y] for x in team for y in team if x != y)
        team.sort()
        yield _idea("together", team, f"One button for {_list([h.name(e) for e in team])}",
                    f"In the last {DAYS} days they were switched off within a minute of each other {n} times. A script does it in one tap or one voice command.",
                    {"alias": "All off: " + _list([h.name(e) for e in team]), "sequence": [{"action": "homeassistant.turn_off", "target": {"entity_id": team}}]},
                    ask=f"Make a script that turns off {', '.join(team)} together.", order=1)


def routine(d: dict, h: Home, flips: dict):
    """Switched on by hand at about the same time most days."""
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(d.get("tz") or "UTC")
    except Exception:
        tz = timezone.utc
    for e, v in sorted(flips.items()):
        ons = [datetime.fromtimestamp(t, tz) for t, s in v if s == "on"]
        if e in h.used or e.startswith("media_player.") or not ROUTINE_DAYS <= len(ons) <= DAYS * 2:
            continue
        mins = [(x.hour * 60 + x.minute, x.date()) for x in ons]
        best = max((sorted((m, day) for m, day in mins if abs(m - c) <= ROUTINE_WINDOW) for c, _ in mins), key=lambda g: len({x for _, x in g}))
        days = len({x for _, x in best})
        if days < ROUTINE_DAYS:
            continue
        at = int(5 * round(median(m for m, _ in best) / 5)) % 1440
        clock = f"{at // 60:02d}:{at % 60:02d}"
        yield _idea("routine", [e], f"Turn on {h.name(e)} at {(at // 60 - 1) % 12 + 1}:{at % 60:02d} {'am' if at < 720 else 'pm'}",
                    f"It was switched on around then on {days} of the last {DAYS} days, and no automation does it.",
                    {"alias": f"{h.name(e)} on at {clock}", "mode": "single", "triggers": [{"trigger": "time", "at": clock + ":00"}],
                     "actions": [{"action": "homeassistant.turn_on", "target": {"entity_id": e}}]},
                    ask=f"Make an automation that turns on {e} at {clock} every day.", order=1)


def ideas(d: dict, dismissed=()) -> dict:
    h = Home(d)
    flips = _flips(d, h)
    rules = [lambda: light_groups(h), lambda: together(d, h, flips), lambda: combine(h), lambda: layouts(d, h)]
    if not h.elsewhere:        # with Node-RED and friends we can't see what's already automated
        rules += [lambda: alarms(h), lambda: motion_lights(h), lambda: left_open(h), lambda: batteries(h), lambda: nobody_home(h),
                  lambda: routine(d, h, flips)]
    out = []
    for r in rules:
        try:
            out += list(r())
        except Exception as x:      # one odd entity must not hide the other ideas
            print(f"[suggest] a rule failed: {x!r}", flush=True)
    kept = sorted((i for i in out if i["id"] not in set(dismissed)), key=lambda i: (i["order"], i["title"]))
    return {"ideas": [{k: v for k, v in i.items() if k != "order"} for i in kept[:MAX_IDEAS]], "more": max(0, len(kept) - MAX_IDEAS),
            "hidden": len(out) - len(kept), "elsewhere": h.elsewhere}


# ---------- "Not for me" ----------
def load_dismissed(path: Path | None = None) -> list:
    try:
        got = json.loads((path or DISMISSED).read_text())
        return [x for x in got if isinstance(x, str)] if isinstance(got, list) else []
    except (OSError, ValueError):
        return []


def dismiss(idea_id, path: Path | None = None) -> None:
    """An id hides that idea; None brings every hidden idea back."""
    p = path or DISMISSED
    if idea_id is not None and not re.fullmatch(r"[0-9a-f]{12}", str(idea_id)):
        raise ValueError("bad idea id")
    now = [] if idea_id is None else (load_dismissed(p) + [idea_id])[-500:]
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(now))
    tmp.replace(p)


def check(ha) -> dict:
    return ideas(read(ha), load_dismissed())
