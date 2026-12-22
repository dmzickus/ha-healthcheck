"""Update Radar section of the payload: install facts + local config checks.

Facts are anonymous on purpose: booleans, counts, domain names, device classes
and app names. No entity names, device names, user names or values.
The vocabulary matches dmzickus/update-radar radar/facts.py.
"""
import os
from collections import Counter, defaultdict

from . import radar_checks

MULTI_OUTPUT_DOMAINS = {"switch", "light", "cover", "valve", "fan"}
# Device classes that hint at someone's health are never sent, even as anonymous facts.
HEALTH_HINTS = ("blood", "glucose", "heart", "pulse", "insulin", "oxygen_saturation", "body_")


def _shareable_class(dc: str) -> bool:
    return not any(h in dc.lower() for h in HEALTH_HINTS)


def facts(raw: dict) -> dict:
    cfg = raw.get("config") or {}
    states = raw.get("states") or []
    registry = raw.get("entity_registry") or []
    sup = raw.get("supervisor_info") or {}

    install = None
    if sup:
        install = "os" if sup.get("operating_system") or sup.get("hassos") else "supervised"
    elif raw.get("install_type"):
        install = raw["install_type"]

    device_classes = sorted(dc for dc in {s.get("attributes", {}).get("device_class") for s in states} - {None}
                            if _shareable_class(str(dc)))

    per_device = defaultdict(Counter)
    platform_of = {}
    for r in registry:
        dev, dom = r.get("device_id"), r["entity_id"].split(".")[0]
        if dev and dom in MULTI_OUTPUT_DOMAINS and not r.get("disabled_by"):
            per_device[dev][dom] += 1
            platform_of[dev] = r.get("platform")
    multi = sorted({platform_of[d] for d, c in per_device.items() if max(c.values()) >= 2 and platform_of.get(d)})

    manifests = raw.get("manifests")
    custom = None if manifests is None else sorted(m["domain"] for m in manifests if not m.get("is_built_in", True))

    users = raw.get("users")
    non_admin = None if users is None else any(
        u.get("is_active") and not u.get("system_generated") and not u.get("is_owner")
        and "system-admin" not in (u.get("group_ids") or []) for u in users)

    apps = raw.get("apps")
    return {
        "ha_version": cfg.get("version"),
        # Integration domains in use (config entries + loaded components): what changes get matched against.
        "integrations": sorted({e["domain"] for e in raw.get("config_entries") or []}
                               | {c.split(".")[0] for c in cfg.get("components") or []}),
        "install_type": install,
        "country": cfg.get("country"),
        "entity_counts": dict(Counter(s["entity_id"].split(".")[0] for s in states)) if states else None,
        "device_classes": device_classes if states else None,
        "multi_output_devices": multi if registry else None,
        "custom_integrations": custom,
        "non_admin_users": non_admin,
        "apps": None if apps is None else sorted({a.get(k) for a in apps for k in ("name", "slug")} - {None}),
        "yaml_config": raw.get("yaml_config"),
    }


def shareable(sec: dict) -> dict:
    """What may leave this machine. The set of custom integrations can identify someone, so only yes/no goes out,
    and their names are taken out of the integration list. If Home Assistant didn't say which ones are custom,
    no integration names are sent at all."""
    f = dict(sec["facts"])
    custom = f.get("custom_integrations")
    f["integrations"] = [] if custom is None else [d for d in f.get("integrations") or [] if d not in set(custom)]
    f["custom_integrations"] = None if custom is None else bool(custom)
    return {**sec, "facts": f}


def config_checks(config_dir: str | None) -> dict | None:
    """Run Update Radar's YAML/dashboard checks locally. Only file:line + a fixed message leave."""
    if not config_dir or not os.path.isdir(config_dir):
        return None
    docs = radar_checks.load_all(config_dir)
    return {f"{v}|{t}": fn(docs) for (v, t), fn in radar_checks.CHECKS.items()}


def section(raw: dict) -> dict:
    return {"facts": facts(raw), "config_checks": config_checks(raw.get("config_dir"))}
