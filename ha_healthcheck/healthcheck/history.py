"""What changed since the last check. Kept on this machine only (/data/history.json), never sent.

Each finding has a stable key (analyze.py), so "23 unavailable entities from Hue" and "4 unavailable
entities from Hue" are the same problem getting better, not one fixed and one new.
"""
import json
import os
from pathlib import Path

KEEP = 20
# Counted since Home Assistant last restarted, so a drop to zero doesn't mean anything was fixed.
VOLATILE = {"log", "notification", "backup_unknown"}


def path() -> Path:
    return Path(os.environ.get("HISTORY_STATE", "/data/history.json"))


def load() -> list[dict]:
    try:
        got = json.loads(path().read_text())
        return [x for x in got if isinstance(x, dict) and isinstance(x.get("findings"), dict)] if isinstance(got, list) else []
    except (OSError, ValueError):
        return []


def _kind(key: str) -> str:
    return key.split(":", 1)[0]


def compare(prev: dict | None, cur: dict) -> dict | None:
    if not prev:
        return None
    a, b = prev["findings"], cur["findings"]
    could, could_before = set(cur.get("kinds") or []), set(prev.get("kinds") or [])
    show = lambda k: _kind(k) not in VOLATILE  # noqa: E731
    added = [k for k in b if k not in a and show(k)]
    return {
        "at": prev.get("at"), "score_before": prev.get("score"), "score": cur.get("score"),
        # Only "fixed" if this check actually looked; a failed lookup isn't a fix.
        "fixed": [a[k] for k in a if k not in b and show(k) and _kind(k) in could],
        "new": [b[k] for k in added if _kind(k) in could_before],
        # The last check didn't look at this, so it may have been wrong all along.
        "first_look": [b[k] for k in added if _kind(k) not in could_before],
        "changed": [{"before": a[k], "after": b[k]} for k in b if k in a and show(k) and a[k] != b[k]],
    }


def record(entry: dict) -> dict | None:
    """Compare with the last check, then remember this one. A broken file never breaks a check."""
    past = load()
    prev = past[-1] if past else None
    diff = compare(prev, entry)
    if prev:   # keep what this check couldn't look at, so it isn't called new next time
        could = set(entry.get("kinds") or [])
        entry = {**entry, "findings": {**{k: v for k, v in prev["findings"].items() if _kind(k) not in could}, **entry["findings"]},
                 "kinds": sorted(could | set(prev.get("kinds") or []))}
    try:
        p = path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps((past + [entry])[-KEEP:]))
        tmp.replace(p)
    except OSError as e:
        print(f"Couldn't save the check history: {e}", flush=True)
    return diff
