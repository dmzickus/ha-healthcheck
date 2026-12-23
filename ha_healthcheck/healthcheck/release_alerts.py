"""Release alerts: when a new Home Assistant release is out, say right in Home Assistant which of its
breaking changes touch this setup. Free, on by default, off with the add-on's `release_alerts` option.

Privacy: twice a day the add-on downloads the public release list (GET /api/radar/bundle: release
notes only) and matches it here, on this machine (radar_verdicts.py). Nothing about the setup is sent.
The only write is one persistent notification, replaced for each new release and dismissed once
Home Assistant is updated past it.
"""
import json
import os
import random
import re
import time
import traceback
import urllib.request
from pathlib import Path

from . import radar_facts
from .radar_verdicts import verdicts, vkey

NOTIFICATION_ID = "ha_healthcheck_release"
STATE_FILE = Path(os.environ.get("RELEASE_ALERTS_STATE", "/data/release_alerts.json"))
CHECK_EVERY = 12 * 3600
SITE = "https://check.spotty-connection.fun"


# ---------- I/O (swapped out in tests) ----------
def fetch_bundle() -> dict | None:
    """Public release data. A plain GET: no setup data, no key."""
    from .caretaker import VERSION
    from .send import server_url
    req = urllib.request.Request(server_url() + "/api/radar/bundle", headers={"User-Agent": f"ha-healthcheck/{VERSION}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        b = json.loads(r.read())
    return b if isinstance(b, dict) and isinstance(b.get("versions"), dict) else None


def installed_version() -> str | None:
    from .collect import _rest, connection
    base, _, token = connection()
    cfg = _rest(base, token, "/api/config")
    return cfg.get("version") if isinstance(cfg, dict) else None


def notify(title: str, message: str):
    from .collect import rest_post
    rest_post("/api/services/persistent_notification/create",
              {"notification_id": NOTIFICATION_ID, "title": title, "message": message})


def dismiss():
    from .collect import rest_post
    rest_post("/api/services/persistent_notification/dismiss", {"notification_id": NOTIFICATION_ID})


def collect_section() -> dict:
    from .collect import collect
    return radar_facts.section(collect())


def load(path: Path | None = None) -> dict:
    try:
        got = json.loads((path or STATE_FILE).read_text())
        return got if isinstance(got, dict) else {}
    except Exception:
        return {}


def save(st: dict, path: Path | None = None):
    p = path or STATE_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2))
    tmp.replace(p)


# ---------- logic ----------
def target(bundle: dict, installed: str | None) -> str | None:
    """Newest *stable* release newer than what's installed (betas never trigger an alert)."""
    if not installed:
        return None
    newer = [v for v, rel in (bundle.get("versions") or {}).items()
             if isinstance(rel, dict) and rel.get("channel", "stable") == "stable" and vkey(v) > vkey(installed)]
    return max(newer, key=vkey) if newer else None


_URL = re.compile(r"(?i)\b(?:https?://|ftp://|www\.)\S+")
_MD = re.compile(r"([\\`*_{}\[\]()#+!|~])")


def _plain(s) -> str:
    """Release-note text as inert Markdown: no links, no HTML, no formatting tricks."""
    t = _URL.sub("(link removed)", str(s or "")).replace("<", "‹").replace(">", "›")
    return _MD.sub(r"\\\1", t).replace("\n", " ")


def compose(r: dict, subscribed: bool = False, caretaker_open: bool = False) -> tuple[str, str]:
    by = {k: [x for x in r["rows"] if x["verdict"] == k] for k in ("action", "check", "cosmetic", "clear")}
    act, chk = by["action"], by["check"]
    plural = lambda n, w: f"{n} {w}{'' if n == 1 else 's'}"  # noqa: E731
    if act:
        head = f"**{plural(len(act), 'change')} will break something in your setup. Fix {'it' if len(act) == 1 else 'them'} first.**"
    elif chk:
        head = "**Probably safe.** Look at the flagged items first."
    else:
        head = "**Safe to update.** None of the breaking changes need anything from you."
    clear = f"; {len(by['clear'])} of those don't apply to you" if by["clear"] else ""
    lines = [head, "", f"{r['total']} breaking changes since your {_plain(r['from'])}; "
             f"{len(r['rows'])} touch integrations you use{clear}."]
    for label, rows, cap in (("Fix before updating", act, 8), ("Take a look", chk, 6)):
        if not rows:
            continue
        lines += ["", f"**{label} ({len(rows)})**"]
        for x in rows[:cap]:
            where = ", ".join(f"`{str(f.get('file', '')).replace('`', '')}{':' + str(f['line']) if f.get('line') else ''}`"
                              for f in x["findings"][:3])
            lines.append(f"- **{_plain(x['title'])}** ({_plain(x['version'])}): {_plain(x['summary'])} *{_plain(x['why'])}*"
                         + (f" {where}" if where else ""))
        if len(rows) > cap:
            lines.append(f"- and {len(rows) - cap} more")
    if by["cosmetic"]:
        lines += ["", f"Plus {plural(len(by['cosmetic']), 'cosmetic change')} (names or device pages)."]
    lines += ["", f"Every change in {r['to']}, one sentence each: {SITE}/updates/{r['to']}"]
    if (act or chk) and caretaker_open and not subscribed:
        lines.append(f"Want your setup looked after every week? Caretaker checks it and applies the fixes you approve: {SITE}/#caretaker")
    lines += ["", "_Matched on this device; nothing about your setup was sent. "
                  "Turn these off in the add-on's Configuration tab (Release alerts)._"]
    return f"Before you update to Home Assistant {r['to']}", "\n".join(lines)


def check_once(*, fetch=fetch_bundle, version=installed_version, section=collect_section,
               send=notify, clear=dismiss, state_path: Path | None = None, subscribed: bool | None = None,
               now: float | None = None) -> str:
    """One pass. Returns what happened (for logs and tests). Failures leave state untouched."""
    st = load(state_path)
    installed = version()
    if not installed:
        return "no-version"
    told = st.get("notified_version")
    if told and vkey(installed) >= vkey(told) and not st.get("dismissed"):
        clear()   # they updated past what we warned about
        st["dismissed"] = True
        save(st, state_path)
    bundle = fetch()
    if not bundle:
        return "no-data"
    v = target(bundle, installed)
    if not v:
        return "up-to-date"
    if told == v:
        return "already-told"
    upto = {k: rel for k, rel in bundle["versions"].items() if vkey(k) <= vkey(v)}
    r = verdicts(section(), {"latest": v, "versions": upto})
    if not r:
        return "no-verdicts"
    if subscribed is None:
        subscribed = bool(os.environ.get("CARETAKER_KEY"))
    title, msg = compose(r, subscribed=subscribed, caretaker_open=bundle.get("caretaker_open") is True)
    send(title, msg)
    counts = {k: sum(1 for x in r["rows"] if x["verdict"] == k) for k in ("action", "check")}
    st.update(notified_version=v, dismissed=False, at=int(now or time.time()), counts=counts)
    save(st, state_path)
    print(f"[release-alerts] {v}: told Home Assistant ({counts['action']} fix first, {counts['check']} take a look)", flush=True)
    return "notified"


def loop():
    """Background thread. First pass a few minutes after start (let Core settle), then every ~12 h."""
    time.sleep(random.uniform(180, 900))
    while True:
        try:
            if os.environ.get("RELEASE_ALERTS", "1") == "1":
                check_once()
        except Exception:
            traceback.print_exc()
        try:
            from .updates import remember, watch
            if os.environ.get("UPDATE_ALERTS", "1") == "1":
                watch()         # says so when an update's verdict changes (updates.py)
            else:
                remember()      # only note which versions are on offer; stays here
        except Exception as e:
            print(f"[updates] couldn't look at the Marketplace: {e!r}", flush=True)
        time.sleep(CHECK_EVERY + random.uniform(0, 1800))
