"""Known bugs: what other people reported about the integrations you use, for the release you run or
the one waiting. The server's list is public GitHub data and the same for everyone; matching happens here,
so nothing about this setup is sent. A report isn't proof of a bug, and the wording says so.
"""
import json
import re
import urllib.request

MANY = 3        # open "it worked before the update" reports before we suggest waiting
SHOW = 3
# Every install runs these, whether or not they're in the list of integrations.
ALWAYS = {"automation", "backup", "recorder", "script"}
BAD = {"setup_error", "setup_retry", "migration_error", "failed_unload"}
MINOR = re.compile(r"(20\d\d)\.(\d{1,2})")
MAX = 1_500_000


def minor(v) -> str | None:
    m = MINOR.match(str(v or ""))
    return f"{m[1]}.{int(m[2])}" if m else None


def clean(b) -> dict | None:
    """Known keys and sizes only. Titles were typed by strangers and are only ever shown as text."""
    if not isinstance(b, dict) or not isinstance(b.get("versions"), dict):
        return None
    out = {}
    for v, doms in list(b["versions"].items())[:4]:
        if not MINOR.fullmatch(str(v)) or not isinstance(doms, dict):
            continue
        out[v] = {}
        for d, r in list(doms.items())[:1500]:
            if not re.fullmatch(r"[a-z][a-z0-9_]{1,60}", str(d)) or not isinstance(r, dict):
                continue
            num = lambda k: r[k] if isinstance(r.get(k), int) and 0 <= r[k] < 100000 else 0  # noqa: E731,B023
            reps = [{"n": x["n"], "title": str(x.get("title") or "")[:140], "version": str(x.get("version") or "")[:12],
                     "regression": x.get("regression") is True}
                    for x in (r.get("open") if isinstance(r.get("open"), list) else [])[:10]
                    if isinstance(x, dict) and type(x.get("n")) is int and 0 < x["n"] < 10**8]
            out[v][d] = {"open": reps, "total": max(num("total"), len(reps)), "regressions": num("regressions"), "closed": num("closed")}
    return {"versions": out, "generated": str(b.get("generated") or "")[:30]}


def fetch() -> dict | None:
    from .caretaker import VERSION
    from .send import server_url
    req = urllib.request.Request(server_url() + "/api/radar/bugs", headers={"User-Agent": f"ha-healthcheck/{VERSION}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read(MAX + 1)
        return clean(json.loads(raw)) if len(raw) <= MAX else None
    except (OSError, ValueError):
        return None


def match(bugs: dict | None, installed, offered, entries: list, manifests: list | None = None) -> dict:
    """Pure. offered = the Core version waiting to be installed, or None."""
    target = offered or installed
    v = minor(target)
    have = ((bugs or {}).get("versions") or {}).get(v)
    base = {"version": v, "waiting": bool(offered), "rows": [], "advice": None}
    if have is None:
        return {**base, "error": f"No reports collected for {v or 'your version'} yet."}
    nice = {m["domain"]: m["name"][:60] for m in manifests or [] if isinstance(m, dict) and isinstance(m.get("domain"), str) and isinstance(m.get("name"), str)}
    names, failing = {d: d.replace("_", " ").capitalize() for d in ALWAYS}, set()
    for e in entries or []:
        if isinstance(e, dict) and isinstance(e.get("domain"), str) and not e.get("disabled_by"):
            names.setdefault(e["domain"], nice.get(e["domain"]) or e["domain"].replace("_", " "))
            if e.get("state") in BAD:
                failing.add(e["domain"])
    rows = []
    for d, name in names.items():
        r = have.get(d)
        if not r or not r["open"]:
            continue
        n, reg = r["total"], r["regressions"]
        text = f"{n} open report{'' if n == 1 else 's'}"
        if reg:
            text += f", {'all' if reg == n else reg} saying it worked before an update" if n > 1 else ", saying it worked before an update"
        rows.append({"domain": d, "name": name, "text": text, "total": n, "regressions": reg, "closed": r["closed"],
                     "failing": d in failing, "many": reg >= MANY,
                     "reports": [{"title": x["title"], "version": x["version"], "regression": x["regression"],
                                  "url": f"https://github.com/home-assistant/core/issues/{x['n']}"} for x in r["open"][:SHOW]]})
    rows.sort(key=lambda r: (not r["failing"], not r["many"], -r["regressions"], -r["total"], r["domain"]))
    many = [r["name"] for r in rows if r["many"]]
    if many and offered:
        base["advice"] = f"Several people say {' and '.join(many[:3])} broke after updating. Waiting for the next patch is the careful choice."
    return {**base, "rows": rows, "quiet": len(names) - len(rows), "generated": (bugs or {}).get("generated")}


def check(ha, get=None) -> dict:
    cfg = ha.get("/api/config") or {}
    offered = None
    for s in ha.get("/api/states") or []:
        a = (s or {}).get("attributes") or {}
        if str(s.get("entity_id", "")).startswith("update.") and a.get("title") == "Home Assistant Core" and s.get("state") == "on":
            offered = a.get("latest_version")
    bugs = (get or fetch)()
    if not bugs:
        return {"error": "Couldn't download the list of reports. Try again later.", "rows": []}
    return match(bugs, cfg.get("version"), offered, ha.ws({"type": "config_entries/get"}) or [],
                 ha.ws({"type": "manifest/list"}))
