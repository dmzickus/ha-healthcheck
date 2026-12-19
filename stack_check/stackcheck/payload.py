"""What leaves the customer's network: findings, counts, versions, public release notes. Nothing else."""
from datetime import datetime, timezone

from .analyze import analyze
from .redact import scrub

SCHEMA = 1


def build(raw: dict) -> dict:
    a = scrub(analyze(raw))
    radar = {app: {k: v for k, v in r.items() if k in ("running", "latest", "behind", "verdict", "breaking_in", "notes", "url")}
             for app, r in (raw.get("radar") or {}).items()}
    return {
        "schema": SCHEMA,
        "kind": "stack",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "analysis": a,
        "stack_radar": scrub(radar),
        "coverage": {
            "docker": bool((raw.get("docker") or {}).get("containers")),
            "immich": bool((raw.get("immich") or {}).get("version")),
            "jellyfin": bool((raw.get("jellyfin") or {}).get("version")),
            "arr": sorted(k for k, v in (raw.get("arr") or {}).items() if v.get("version")),
        },
    }


def basic_report(payload: dict) -> str:
    a = payload["analysis"]
    lines = ["# Stack Check (basic, offline)", "",
             f"**Score: {a['score']}/100** · {a['running_count']}/{a['container_count']} containers running · "
             f"{a['unhealthy_count']} unhealthy", ""]
    if a.get("services"):
        lines += ["Versions: " + ", ".join(f"{k} {v}" for k, v in a["services"].items()), ""]
    for sev, label in (("critical", "Fix now"), ("high", "Fix first"), ("medium", "Worth fixing"), ("low", "Housekeeping")):
        items = [f for f in a["findings"] if f["severity"] == sev]
        if items:
            lines += [f"## {label}", ""]
            for f in items:
                lines += [f"### {f['title']}", f["detail"], "", f"**Fix:** {f['fix']}", ""]
    radar = payload.get("stack_radar") or {}
    if radar:
        lines += ["## Stack Radar", ""]
        for app, r in radar.items():
            v = r.get("verdict")
            if v == "current":
                lines.append(f"- **{app}** {r['running']}: up to date")
            elif v == "behind":
                lines.append(f"- **{app}** {r['running']} → {r['latest']}: {r['behind']} behind, no breaking changes flagged")
            elif v == "read_first":
                lines.append(f"- **{app}** {r['running']} → {r['latest']}: **read first**")
                for ver, notes in (r.get("notes") or {}).items():
                    lines += [f"  - {ver}: " + n for n in notes]
            else:
                lines.append(f"- **{app}** {r.get('running')}: couldn't check releases")
        lines.append("")
    if not a["findings"]:
        lines += ["Nothing to fix. Nice.", ""]
    return "\n".join(lines)
