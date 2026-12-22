"""Turn raw diagnostics into scored findings. Pure functions, no network."""
from collections import Counter, defaultdict
from datetime import datetime, timezone

from .broken_refs import summary as refs_summary

SEV_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def _f(sev, title, detail, fix, area, key=None):
    # key: the same problem keeps the same key between checks (history.py). payload.build() removes it.
    return {"severity": sev, "title": title, "detail": detail, "fix": fix, "area": area, "key": key or area}


def _label(e: dict) -> str:
    """Integration display name; fall back to the domain when the title was redacted (e.g. an email)."""
    t = (e.get("title") or "").strip()
    d = e.get("domain") or "unknown integration"
    return d if (not t or "<" in t) else t


def _kinds(d: dict) -> list[str]:
    """Which checks really ran, so a failed lookup is never mistaken for a fix (history.py)."""
    have = lambda *ks: all(d.get(k) is not None for k in ks)  # noqa: E731
    out = {"notification", "log", "updates", "automation_errors", "backup_unknown"}
    if have("config_entries"):
        out |= {"integration"}
    if have("config_entries", "entity_registry"):
        out |= {"unavailable", "orphans"}
    if have("repairs"):
        out |= {"repair"}
    if isinstance(d.get("backup_info"), dict):
        out |= {"backup"}
    if d.get("broken_refs"):
        out |= {"refs_logic", "refs_dash"}
    return sorted(out)


def analyze(d: dict) -> dict:
    findings = []
    states = d.get("states") or []
    entries = d.get("config_entries") or []
    registry = d.get("entity_registry") or []
    by_id = {s["entity_id"]: s for s in states}
    entry_by_id = {e["entry_id"]: e for e in entries}

    # 1. Integrations that failed to load
    for e in entries:
        st = e.get("state")
        if st in ("setup_error", "setup_retry", "migration_error", "failed_unload"):
            findings.append(_f(
                "high", f"Integration not loading: {_label(e)}",
                f"{e['domain']} is in state '{st}'" + (f": {e.get('reason')}" if e.get("reason") else ""),
                "Open Settings > Devices & services, check the device is powered and reachable, then reload or reconfigure it.",
                "integrations", f"integration:{e['entry_id']}"))

    # 2. Unavailable entities grouped by integration
    unav_by_entry = defaultdict(list)
    for r in registry:
        if r.get("disabled_by"):
            continue
        s = by_id.get(r["entity_id"])
        if s and s["state"] == "unavailable":
            unav_by_entry[r.get("config_entry_id")].append(r["entity_id"])
    total_unav = sum(len(v) for v in unav_by_entry.values())
    for eid, ents in sorted(unav_by_entry.items(), key=lambda kv: -len(kv[1])):
        if len(ents) < 3:
            continue
        e = entry_by_id.get(eid, {})
        name = _label(e) if e else "unknown integration"
        sev = "high" if len(ents) >= 20 else "medium"
        findings.append(_f(
            sev, f"{len(ents)} unavailable entities from {name}",
            "Examples: " + ", ".join(ents[:5]),
            "If the device is gone, remove it; if it moved IP, update or rediscover it; if it's asleep or unplugged, disable the entities you don't use.",
            "devices", f"unavailable:{eid}"))

    # 3. Orphaned registry entries (integration removed, entity left behind)
    orphans = [r["entity_id"] for r in registry if r.get("config_entry_id") and r["config_entry_id"] not in entry_by_id]
    if orphans:
        findings.append(_f("low", f"{len(orphans)} orphaned entities", "Examples: " + ", ".join(orphans[:5]),
                           "Delete them from Settings > Entities (filter by 'Not provided').", "cleanup", "orphans"))

    # 4. Automations/scripts that failed to set up
    broken = [s["entity_id"] for s in states if s["entity_id"].split(".")[0] in ("automation", "script") and s["state"] == "unavailable"]
    if broken:
        findings.append(_f("high", f"{len(broken)} automation(s)/script(s) disabled by errors", ", ".join(broken[:10]),
                           "Open each one; it usually references a deleted device or entity. Replace device_id targets with entity_id.",
                           "automations", "automation_errors"))

    # 4b. Automations, scripts and dashboards that name something that doesn't exist (broken_refs.py)
    refs = d.get("broken_refs")
    if refs:
        logic = [i for i in refs["items"] if i["kind"] != "dashboard"]
        dash = [i for i in refs["items"] if i["kind"] == "dashboard"]
        if logic:
            one = len(logic) == 1
            findings.append(_f("medium", f"{len(logic)} automation{'' if one else 's'} or script{'' if one else 's'} "
                               f"use{'s' if one else ''} something that no longer exists",
                               refs_summary(logic),
                               "Open each one and pick the new entity, device or action, or delete the step. They usually break "
                               "when something is renamed, replaced or removed.", "automations", "refs_logic"))
        if dash:
            n = sum(len(i["missing"]) for i in dash)
            findings.append(_f("low", f"{n} missing item{'' if n == 1 else 's'} on {len(dash)} dashboard{'' if len(dash) == 1 else 's'}",
                               refs_summary(dash),
                               "Edit the dashboard and point those cards at the right entity, or remove them.",
                               "dashboards", "refs_dash"))

    # 5. Repairs
    for r in (d.get("repairs") or {}).get("issues", []) if isinstance(d.get("repairs"), dict) else (d.get("repairs") or []):
        if r.get("ignored"):
            continue
        findings.append(_f("medium" if r.get("severity") != "error" else "high",
                           f"Repair issue: {r.get('domain')} / {r.get('translation_key') or r.get('issue_id')}",
                           f"breaks in version: {r.get('breaks_in_ha_version') or 'n/a'}",
                           "Settings > System > Repairs.", "repairs", f"repair:{r.get('domain')}.{r.get('issue_id')}"))

    # 6. Persistent notifications that signal real problems
    for n in d.get("notifications") or []:
        if n.get("notification_id") == "invalid_config" or "could not be set up" in (n.get("message") or ""):
            findings.append(_f("high", "Configuration errors at startup", n.get("message", "")[:300],
                               "Run a configuration check and fix the listed integration's YAML.", "config", f"notification:{n.get('notification_id')}"))

    # 7. Log noise: top repeating warnings/errors
    log = d.get("system_log") or []
    noisy = sorted(log, key=lambda x: -(x.get("count") or 0))[:5]
    for item in noisy:
        if (item.get("count") or 0) >= 50:
            msg = item.get("message")
            msg = msg[0] if isinstance(msg, list) else msg
            findings.append(_f("medium", f"Log spam from {item.get('name')} ({item['count']}x)", str(msg)[:200],
                               "Usually an offline device being polled. Fix the device or remove the integration; log spam also bloats the database.",
                               "logs", f"log:{item.get('name')}"))

    # 8. Backups
    bi = d.get("backup_info")
    last = bi.get("last_completed_automatic_backup") if isinstance(bi, dict) else None
    if not isinstance(bi, dict):
        # The lookup failed. That says nothing about the backups, so it must not cost points.
        findings.append({**_f("low", "Couldn't check your backups", "Home Assistant didn't answer when asked about backups.",
                              "Run the check again. If it keeps happening, look at Settings > System > Backups yourself.",
                              "backups", "backup_unknown"), "scored": False})
    elif not last:
        findings.append(_f("critical", "No automatic backups", "Home Assistant has never completed an automatic backup.",
                           "Settings > System > Backups > set up automatic backups, with at least one off-device location.", "backups", "backup:none"))
    else:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(last)).days
        if age > 7:
            findings.append(_f("high", f"Last backup is {age} days old", last, "Check backup schedule and storage.", "backups", "backup:old"))
        offsite = any(set((b.get("agents") or {}).keys()) - {"hassio.local", "backup.local"} for b in bi.get("backups", []))
        if not offsite:
            findings.append(_f("high", "Backups only stored on the same device",
                               "If the SD card / disk dies, the backups die with it.",
                               "Add a network share, cloud, or Nabu Casa location to automatic backups.", "backups", "backup:offsite"))

    # 9. Pending updates
    pending = [s["entity_id"] for s in states if s["entity_id"].startswith("update.") and s["state"] == "on"]
    if pending:
        findings.append(_f("low", f"{len(pending)} updates pending", ", ".join(pending[:8]),
                           "Read release notes for breaking changes, then update.", "updates", "updates"))

    findings.sort(key=lambda f: SEV_ORDER[f["severity"]])
    domains = Counter(s["entity_id"].split(".")[0] for s in states)
    # Per-severity caps so a big install with lots of small problems doesn't flatline at 0.
    weights = {"critical": (20, 60), "high": (6, 36), "medium": (3, 18), "low": (1, 6)}
    penalty = 0
    for sev, (w, cap) in weights.items():
        penalty += min(cap, w * sum(1 for f in findings if f["severity"] == sev and f.pop("scored", True)))
    score = max(0, 100 - penalty)
    return {
        "version": (d.get("config") or {}).get("version"),
        "entity_count": len(states),
        "unavailable_count": total_unav,
        "integration_count": len(entries),
        "automation_count": domains.get("automation", 0),
        "score": score,
        "findings": findings,
        "kinds": _kinds(d),
    }
