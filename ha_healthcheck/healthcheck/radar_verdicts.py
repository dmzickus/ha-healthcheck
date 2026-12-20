"""Update Radar verdicts, computed on this machine.

A line-for-line Python copy of the Worker's worker/src/radar.js (evaluate, describe, decide,
verdicts), which is itself a port of dmzickus/update-radar radar/radar.py + ai.py decide() +
facts.py evaluate(). Release alerts use it so a customer's setup is matched locally and nothing
about it is sent. tests/test_release_alerts.py runs this and radar.js on the same inputs and
requires identical output, so edit them together.
"""
import re

CORE_ALWAYS = ["auth", "http", "frontend", "homeassistant", "recorder", "persistent_notification",
               "update", "person", "logbook", "history"]

DESCRIBE = {
    "install_type": "install type", "country": "country", "entity_domain": "{x} entities", "device_class": "{x} sensors",
    "app": "the {x} app", "custom_integrations": "custom integrations", "non_admin_users": "non-admin users",
    "multi_output_device": "multi-outlet {x} devices", "yaml_config": "YAML config",
}


def _int(s) -> int:
    """JS parseInt(s, 10) || 0."""
    m = re.match(r"\s*([+-]?\d+)", s or "")
    return int(m.group(1)) if m else 0


def vkey(v) -> tuple:
    p = _s(v).split(".")
    return (_int(p[0]), _int(p[1] if len(p) > 1 else ""))


def _s(x) -> str:
    """JS String(x) for the values facts hold."""
    if x is True:
        return "true"
    if x is False:
        return "false"
    if x is None:
        return "null"
    return str(x)


def _split2(s: str, sep: str) -> tuple:
    """JS s.split(sep, 2): the first two pieces, the rest dropped."""
    parts = s.split(sep)
    return parts[0], parts[1] if len(parts) > 1 else ""


def evaluate(cond, f: dict):
    cond = _s(cond).strip()
    if "=" in cond:
        k, v = _split2(cond, "=")
        return None if f.get(k) is None else _s(f[k]).lower() == v.lower()
    i = cond.find(":")
    key = cond if i < 0 else cond[:i]
    arg = "" if i < 0 else cond[i + 1:].lower()

    def lst(x):
        return [_s(y).lower() for y in x] if isinstance(x, list) else None

    if key == "entity_domain":
        ec = f.get("entity_counts")
        return None if ec is None else (ec.get(arg) or 0) > 0
    if key == "device_class":
        dl = lst(f.get("device_classes"))
        return None if dl is None else arg in dl
    if key == "app":
        al = lst(f.get("apps"))
        return None if al is None else any(arg in a.replace(" ", "_") or arg in a for a in al)
    if key == "multi_output_device":
        ml = lst(f.get("multi_output_devices"))
        return None if ml is None else arg in ml
    if key == "custom_integrations":
        v = f.get("custom_integrations")
        return None if v is None else (len(v) > 0 if isinstance(v, list) else bool(v))
    if key in ("non_admin_users", "yaml_config"):
        return None if f.get(key) is None else bool(f[key])
    return None


def describe(cond: str) -> str:
    if DESCRIBE.get(cond) and "{x}" not in DESCRIBE[cond]:
        return DESCRIBE[cond]
    if "=" in cond:
        k, v = _split2(cond, "=")
        return f"{DESCRIBE.get(k) or k} {v}"
    i = cond.find(":")
    key, arg = cond[:i], cond[i + 1:].replace("_", " ")   # i == -1 slices like JS slice(0, -1)
    return (DESCRIBE.get(key) or cond).replace("{x}", arg, 1)


def decide(ch: dict, checked: bool, findings, facts: dict) -> tuple:
    kind, action, ai = ch.get("kind") or "", ch.get("action") or "", ch.get("applies_if") or []
    if checked:
        if findings:
            return "action", "Found in your config:"
        return "clear", "Scanned your YAML and dashboards: the pattern this change breaks isn't there."
    if kind == "no_action" or ch.get("no_action"):
        return "clear", "Release notes: migrates automatically, no action needed."
    conds = [c for c in ai if c and c != "unknown"]
    results = [(c, evaluate(c, facts)) for c in conds]
    no = [c for c, v in results if v is False]
    if no:
        c = no[0]
        if "=" in c:
            k, v = _split2(c, "=")
            # JS prints a missing key as "undefined" (a padded condition like " country=us " looks up " country").
            yours = _s(facts[k]) if k in facts else "undefined"
            return "clear", f"Only applies when {describe(k)} is {v}; yours is {yours}."
        return "clear", f"Only applies with {describe(c)}, and your setup has none."
    if not ch.get("summary"):
        return "check", "No summary for this release yet; read the release note."
    if kind == "cosmetic":
        return "cosmetic", "Names or device pages may change; automations keep working."
    if "unknown" in ai or any(v is None for _, v in results):
        return "check", (f"Affects {ch['affects']}. Check whether that's you." if ch.get("affects")
                         else "Couldn't tell automatically; read the release note.")
    if kind == "narrow" and not conds:
        return "check", f"Rare case: {ch.get('affects') or 'see the release note'}."
    have = ", ".join(describe(c) for c in conds)
    if not conds and not ch.get("affects"):
        return "action", "Affects everyone using this integration." + (f" {action}" if action else "")
    return "check", (f"You have {have}, so this may apply" if have else "May apply to you") + \
        (f" ({ch['affects']})." if ch.get("affects") else ".") + (f" {action}" if action else "")


def verdicts(ur: dict, bundle: dict):
    """Customer's update_radar section + release bundle -> rows for every release after their version."""
    if not ur or not isinstance(ur.get("facts"), dict) or not bundle or not isinstance(bundle.get("versions"), dict):
        return None
    f, checks = ur["facts"], ur.get("config_checks") or None
    mine = set(f.get("integrations") or []) | set(CORE_ALWAYS)
    frm = f.get("ha_version") or "0.0"
    versions = sorted((v for v in bundle["versions"] if vkey(v) > vkey(frm)), key=vkey)
    rows = []
    for v in versions:
        for ch in bundle["versions"][v].get("changes") or []:
            hit = [d for d in ch.get("domains") or [] if d in mine]
            if (ch.get("domains") or []) and not hit:
                continue
            key = f"{v}|{ch.get('title')}"
            checked = bool(checks) and key in checks
            findings = checks[key] if checked else None
            verdict, why = decide(ch, checked, findings, f)
            rows.append({"version": v, "title": ch.get("title"), "summary": ch.get("summary") or "", "why": why,
                         "verdict": verdict, "findings": findings or [], "pr": ch.get("pr") or None, "matched": hit})
    latest = versions[-1] if versions else (bundle.get("latest") or frm)
    total = sum(len(bundle["versions"][v].get("changes") or []) for v in versions)
    beta = bundle["versions"][latest].get("channel") == "beta" if versions else False
    return {"from": frm, "to": latest, "total": total, "rows": rows, "beta": beta}
