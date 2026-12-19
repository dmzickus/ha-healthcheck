"""Stack Caretaker: weekly check, proposed fixes, apply only what the owner approves.

Same safety model as the HA add-on:
- Only a small whitelist of fix types exists, and this side decides what *could* be fixed.
- Targets (container ids, task ids) stay on this machine; the server sees titles + action ids.
- The server can only approve ids this side proposed. Before running, we collect fresh data and
  only run the fix if the same action still comes out of the planner.
Docker permissions come from wollomatic/socket-proxy allowlists (method + path regex). Read-only by
default; restarts need -allowPOST for /containers/<id>/restart only; pruning needs /images/prune too
and is off unless STACK_ALLOW_PRUNE=1. (tecnativa's proxy can't do this: its ALLOW_RESTARTS still
requires POST=1, which also allows creating containers.)
"""
import hashlib
import json
import os
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import catalog
from .analyze import GB, _days
from .http import docker, request

CHECK_EVERY = timedelta(days=7)
POLL_EVERY = 15 * 60
NEVER_RESTART = {"socket proxy", "Stack Check"}
TYPES = {
    "restart_container": {"risk": "none", "reversible": False},
    "retry_immich_jobs": {"risk": "none", "reversible": False},
    "run_jellyfin_task": {"risk": "none", "reversible": False},
    "arr_backup": {"risk": "none", "reversible": False},
    "prune_images": {"risk": "low", "reversible": False},
}
STATE = Path(os.environ.get("CARETAKER_STATE", "/out/caretaker.json"))


def _now():
    return datetime.now(timezone.utc)


def _aid(kind, target) -> str:
    return hashlib.sha256(json.dumps([kind, target], sort_keys=True).encode()).hexdigest()[:12]


def _act(kind, title, why, target):
    return {"id": _aid(kind, target), "type": kind, "title": title, "why": why, "target": target, **TYPES[kind]}


def public(a: dict) -> dict:
    return {k: a[k] for k in ("id", "type", "title", "why", "risk", "reversible")}


# ---------- planning (pure) ----------
def plan(raw: dict, now: datetime | None = None, allow_prune: bool | None = None) -> list[dict]:
    now = now or _now()
    allow_prune = os.environ.get("STACK_ALLOW_PRUNE") == "1" if allow_prune is None else allow_prune
    acts = []
    dk = raw.get("docker") or {}
    streams = (raw.get("jellyfin") or {}).get("active_streams") or 0
    for c in dk.get("containers") or []:
        lab = catalog.label(c.get("image"), c.get("name"))
        if lab in NEVER_RESTART:
            continue
        bad = c.get("health") == "unhealthy" or (
            c.get("state") == "exited" and (c.get("exit_code") or 0) not in (0, 137, 143) and c.get("restart_policy") not in ("no", "", None))
        if not bad:
            continue
        if lab == "Jellyfin" and streams:
            continue  # never cut someone's movie off; next check will offer it again
        why = "It's failing its healthcheck." if c.get("health") == "unhealthy" else "It stopped with an error and didn't come back."
        acts.append(_act("restart_container", f"Restart {lab}", why + " A restart is the usual first fix; nothing is deleted.",
                         {"id": c["id"], "label": lab}))

    q = (raw.get("immich") or {}).get("queues") or {}
    failed = sorted(k for k, v in q.items() if (v.get("failed") or 0) > 0)
    ml_down = any(catalog.label(c.get("image")) == "Immich ML" and (c.get("state") != "running" or c.get("health") == "unhealthy")
                  for c in dk.get("containers") or [])
    if failed and not ml_down:
        n = sum(q[k]["failed"] for k in failed)
        acts.append(_act("retry_immich_jobs", f"Retry {n} failed Immich jobs",
                         "Re-runs the failed queues for items that are missing their output (" + ", ".join(failed[:5]) + ").",
                         {"queues": failed}))

    tasks = [t for t in (raw.get("jellyfin") or {}).get("tasks") or [] if t.get("last_status") in ("Failed", "Aborted") and not t.get("hidden")]
    if tasks:
        acts.append(_act("run_jellyfin_task", f"Re-run {len(tasks)} failed Jellyfin task{'s' if len(tasks) > 1 else ''}",
                         ", ".join(t["name"] for t in tasks[:5]) + ". If it fails again, the report explains the likely cause.",
                         {"task_ids": sorted(t["id"] for t in tasks)}))

    for app, a in sorted((raw.get("arr") or {}).items()):
        if not a.get("version"):
            continue
        b = a.get("backups") or []
        age = _days(b[0], now) if b else None
        if not b or (age is not None and age > 14):
            acts.append(_act("arr_backup", f"Back up {app.capitalize()} now",
                             f"Its newest built-in backup is {'missing' if not b else f'{age} days old'}.", {"app": app}))

    if allow_prune and ((dk.get("df") or {}).get("dangling_bytes") or 0) > 2 * GB:
        size = dk["df"]["dangling_bytes"] / GB
        acts.append(_act("prune_images", f"Delete {size:.1f} GB of old images",
                         "Removes untagged image layers no container uses. Volumes and running images are never touched.", {}))
    return acts


# ---------- execution ----------
def _arr_env(app):
    return os.environ.get(f"{app.upper()}_URL", "").rstrip("/"), os.environ.get(f"{app.upper()}_API_KEY", "")


def execute(a: dict, fresh: dict) -> dict:
    """Run one approved action if the planner still proposes it on fresh data."""
    if a["id"] not in {x["id"] for x in plan(fresh)}:
        return {"ok": True, "changed": 0, "error": "no longer needed"}
    t = a["target"]
    try:
        if a["type"] == "restart_container":
            docker(f"/containers/{t['id']}/restart", method="POST", query={"t": "20"}, timeout=90)
            return {"ok": True, "changed": 1}
        if a["type"] == "retry_immich_jobs":
            base, key = os.environ["IMMICH_URL"].rstrip("/"), os.environ["IMMICH_API_KEY"]
            done = 0
            for name in t["queues"]:
                for path in (f"/api/jobs/{name}", f"/api/queues/{name}"):
                    try:
                        request(base + path, {"x-api-key": key}, method="PUT", body={"command": "start", "force": False})
                        done += 1
                        break
                    except Exception:
                        continue
            return {"ok": done > 0, "changed": done, "error": None if done else "Immich refused the job command"}
        if a["type"] == "run_jellyfin_task":
            base, key = os.environ["JELLYFIN_URL"].rstrip("/"), os.environ["JELLYFIN_API_KEY"]
            for tid in t["task_ids"]:
                request(f"{base}/ScheduledTasks/Running/{tid}", {"X-Emby-Token": key}, method="POST")
            return {"ok": True, "changed": len(t["task_ids"])}
        if a["type"] == "arr_backup":
            from .collect.arr import APPS
            base, key = _arr_env(t["app"])
            request(f"{base}/api/{APPS[t['app']]}/command", {"X-Api-Key": key}, method="POST", body={"name": "Backup"})
            return {"ok": True, "changed": 1}
        if a["type"] == "prune_images":
            r = docker("/images/prune", method="POST", query={"filters": json.dumps({"dangling": ["true"]})})
            return {"ok": True, "changed": len((r or {}).get("ImagesDeleted") or [])}
    except Exception as e:
        return {"ok": False, "changed": 0, "error": str(e)[:200]}
    return {"ok": False, "changed": 0, "error": "unknown action"}


# ---------- state + server ----------
def load() -> dict:
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {"actions": [], "log": []}


def save(st: dict):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, indent=2))


def api(path: str, key: str, body=None):
    server = os.environ.get("SERVER_URL", "https://check.spotty-connection.fun").rstrip("/")
    from . import VERSION
    return request(server + path, {"Authorization": f"Bearer {key}", "X-Stack-Version": VERSION},
                   method="POST" if body is not None else "GET", body=body, timeout=30)


def run_check(key: str | None, raw: dict | None = None) -> dict:
    from .collect import collect
    from .payload import build
    raw = raw or collect()
    payload = build(raw)
    acts = plan(raw)
    st = load()
    st.update(actions=acts, last_check=_now().isoformat(timespec="seconds"), score=payload["analysis"]["score"], check_id=None)
    if key:
        r = api("/api/caretaker/checkin", key, {**payload, "actions": [public(a) for a in acts]})
        st["check_id"] = r.get("check_id")
    save(st)
    return st


def apply(ids: list[str], key: str | None, source: str) -> list[dict]:
    """Run approved ids. Ids not in our own last plan are ignored."""
    from .collect import collect
    st = load()
    mine = {a["id"]: a for a in st.get("actions") or []}
    todo = [mine[i] for i in ids if i in mine]
    if not todo:
        return []
    fresh = collect(with_radar=False)
    results = []
    for a in todo:
        res = execute(a, fresh)
        st.setdefault("log", []).append({"at": _now().isoformat(timespec="seconds"), "title": a["title"], "source": source, **res})
        results.append({"id": a["id"], **res})
    st["actions"] = [a for a in st["actions"] if a["id"] not in {r["id"] for r in results if r["ok"]}]
    st["log"] = st["log"][-100:]
    save(st)
    if key and st.get("check_id"):
        try:
            api("/api/caretaker/result", key, {"check_id": st["check_id"], "results": results})
        except Exception:
            traceback.print_exc()
    return results


def loop(key: str):
    if not key:
        raise SystemExit("Set CARETAKER_KEY (from your welcome email) to run Caretaker.")
    print("Caretaker running: weekly check, approvals polled every 15 minutes.")
    while True:
        try:
            st = load()
            last = st.get("last_check")
            if not last or _now() - datetime.fromisoformat(last) > CHECK_EVERY:
                st = run_check(key)
                print(f"Weekly check sent: score {st['score']}, {len(st['actions'])} fixes proposed.")
            elif st.get("check_id") and st.get("actions"):
                ok = api(f"/api/caretaker/approved?check={st['check_id']}", key).get("approved", [])
                if ok:
                    for r in apply(ok, key, "email"):
                        print("applied", r)
        except Exception:
            traceback.print_exc()
        time.sleep(POLL_EVERY)
