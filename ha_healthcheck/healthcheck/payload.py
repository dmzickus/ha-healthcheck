"""Build what leaves the customer's network: findings only, never raw state or tokens."""
from datetime import datetime, timezone

from .analyze import analyze
from .broken_refs import scan as scan_refs
from .radar_facts import section as radar_section, shareable
from .redact import people_from_states, scrub

SCHEMA = 1


def build(raw: dict) -> dict:
    return build_local(raw)[0]


def build_local(raw: dict) -> tuple[dict, dict]:
    """(what would be sent, this check's entry for the local history). The entry never leaves the machine."""
    people_from_states(raw.get("states"))
    # Looked up with the real ids (scrubbing changes them), and the configs themselves go no further.
    raw = dict(raw)
    raw["broken_refs"] = scan_refs(raw, raw.pop("ref_configs", None))
    analysis = analyze(scrub(raw))
    # Belt and braces: scrub the findings text again in case a message slipped through.
    analysis = scrub(analysis)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    kinds = analysis.pop("kinds")
    entry = {"at": now, "score": analysis["score"], "kinds": kinds,
             "findings": {f.pop("key"): f["title"] for f in analysis["findings"]}}
    return {
        "schema": SCHEMA,
        "generated_at": now,
        "analysis": analysis,
        # Facts + config-check findings for the Update Radar report. Anonymous by design.
        "update_radar": scrub(shareable(radar_section(raw))),
    }, entry


def basic_report(payload: dict) -> str:
    """Offline Markdown report, no server involved."""
    a = payload["analysis"]
    lines = ["# Home Assistant Health Check (basic, offline)", "",
             f"**Score: {a['score']}/100** · HA {a['version']} · {a['entity_count']} entities · "
             f"{a['integration_count']} integrations · {a['unavailable_count']} unavailable", ""]
    for sev, label in (("critical", "Fix now"), ("high", "Fix first"), ("medium", "Worth fixing"), ("low", "Housekeeping")):
        items = [f for f in a["findings"] if f["severity"] == sev]
        if items:
            lines += [f"## {label}", ""]
            for f in items:
                lines += [f"### {f['title']}", f["detail"], "", f"**Fix:** {f['fix']}", ""]
    return "\n".join(lines)
