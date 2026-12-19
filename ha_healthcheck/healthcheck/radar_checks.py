# Vendored from dmzickus/update-radar radar/checks.py. Keep in sync (edit there, copy here).
"""Deterministic config checks for specific breaking changes.

Each check reads the user's YAML config (locally, inside the collector) and
returns findings with file + line, so the report can say "this exact line
breaks" instead of "this integration changed".

Checks are keyed by (version, title) of a breaking-change item. New checks
get added per release; Claude drafts them, a human reviews.
"""
import os
import re

import json

import yaml


class Loader(yaml.SafeLoader):
    """SafeLoader that tolerates HA tags (!include, !secret, ...) and keeps line numbers."""


def _tag(loader, suffix, node):
    return None


Loader.add_multi_constructor("!", _tag)


def _construct_mapping(loader, node, deep=False):
    m = yaml.SafeLoader.construct_mapping(loader, node, deep=deep)
    m["__line__"] = node.start_mark.line + 1
    return m


Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def load_all(root: str) -> dict[str, object]:
    docs = {}
    # UI dashboards live in .storage/lovelace*; read only those (other .storage files hold secrets).
    storage = os.path.join(root, ".storage")
    if os.path.isdir(storage):
        for f in os.listdir(storage):
            if f.startswith("lovelace") and not f.startswith("lovelace_resources"):
                try:
                    docs[f"dashboards/{f}"] = json.load(open(os.path.join(storage, f), encoding="utf-8"))
                except (ValueError, OSError):
                    pass
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("custom_components", "www", "node_modules")]
        for f in files:
            path = os.path.join(dirpath, f)
            if f.endswith(".json"):
                try:
                    docs[os.path.relpath(path, root)] = json.load(open(path, encoding="utf-8"))
                except (ValueError, UnicodeDecodeError):
                    pass
            elif f.endswith((".yaml", ".yml")) and f != "secrets.yaml":
                path = os.path.join(dirpath, f)
                try:
                    docs[os.path.relpath(path, root)] = yaml.load(open(path, encoding="utf-8"), Loader=Loader)
                except yaml.YAMLError:
                    pass
    return docs


def walk(node, path=()):
    if isinstance(node, dict):
        yield node, path
        for k, v in node.items():
            yield from walk(v, path + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk(v, path + (i,))


def _finding(file, node, msg):
    return {"file": file, "line": node.get("__line__") if isinstance(node, dict) else None, "detail": msg}


def check_sun_offset(docs):
    """2026.11 Calendar and Sun: offset without offset_type flips meaning."""
    out = []
    for f, doc in docs.items():
        for n, _ in walk(doc):
            kind = n.get("trigger") or n.get("platform")
            if kind in ("sun", "calendar") and "offset" in n and "offset_type" not in n:
                out.append(_finding(f, n, f"{kind} trigger with offset {n['offset']!r} and no offset_type: it now fires on the other side of the event. Flip the sign."))
    return out


def check_state_condition_for(docs):
    """2026.10 State conditions: `for` + attribute / list of states / state from entity now fails validation."""
    out = []
    for f, doc in docs.items():
        for n, _ in walk(doc):
            if n.get("condition") == "state" and "for" in n:
                st = n.get("state")
                bad = []
                if "attribute" in n:
                    bad.append("an attribute")
                if isinstance(st, list) and len(st) > 1:
                    bad.append("a list of states")
                if isinstance(st, str) and re.match(r"^[a-z_]+\.[a-z0-9_]+$", st):
                    bad.append("another entity's state")
                if bad:
                    out.append(_finding(f, n, "state condition uses `for` together with " + " and ".join(bad) + ": config check now fails."))
    return out


def check_mqtt_unique_id(docs):
    """2026.11 MQTT: entities without unique_id no longer get a device."""
    out = []
    for f, doc in docs.items():
        for n, path in walk(doc):
            in_mqtt = f.startswith("mqtt") or "mqtt" in path
            if in_mqtt and "state_topic" in n or in_mqtt and "command_topic" in n:
                if "unique_id" not in n and "device" in n:
                    out.append(_finding(f, n, f"MQTT entity {n.get('name', '?')!r} has a device block but no unique_id: its device will no longer be created."))
    return out


def check_mqtt_publish_manual(docs):
    """2026.10 MQTT: mqtt.publish needs admin when a non-admin user calls it.

    Automations that publish on their own trigger have no user context and are
    fine, so only scripts (started by people) and dashboard buttons are flagged.
    """
    out = []
    for f, doc in docs.items():
        is_script = bool(re.search(r"scripts\.ya?ml$", f))
        is_dash = f.startswith("dashboards")
        if not (is_script or is_dash):
            continue
        for n, _ in walk(doc):
            if "mqtt.publish" in (n.get("action"), n.get("service"), n.get("perform_action")):
                where = "dashboard button" if is_dash else "script"
                out.append(_finding(f, n, f"{where} calls mqtt.publish: a non-admin user (e.g. a roommate) pressing it now gets 'Unauthorized'."))
    return out


def check_alert_card_color(docs):
    """2026.11 Alert card: `color` renamed to `alert_color`."""
    out = []
    for f, doc in docs.items():
        for n, _ in walk(doc):
            if n.get("type") == "alert" and "color" in n:
                out.append(_finding(f, n, "Alert card uses `color`: rename it to `alert_color`."))
    return out


CHECKS = {
    ("2026.11", "Calendar and Sun"): check_sun_offset,
    ("2026.10", "State conditions"): check_state_condition_for,
    ("2026.11", "MQTT"): check_mqtt_unique_id,
    ("2026.10", "MQTT"): check_mqtt_publish_manual,
    ("2026.11", "Alert card"): check_alert_card_color,
}
