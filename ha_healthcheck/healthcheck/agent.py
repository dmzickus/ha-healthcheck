"""Caretaker agent: investigate -> plan -> owner approves -> execute with verify and undo.

The loop runs here, in the add-on. The server only turns a scrubbed conversation into the next
move ("read these", "here's the plan", "nothing to do"). Real names, IPs and ids never leave:
tokenize.Tokenizer swaps them for <person1>/<ip2> on the way out and back on the way in.

Safety
- The model can only name tools from agent_tools. Unknown tools or made-up tokens are refused.
- Investigation is read-only and capped. Write tools can only appear as plan steps.
- Nothing writes until the owner approves (mode "plan": the whole plan; "step": one at a time;
  "auto_safe": risk-"none" steps run on their own, the rest still wait).
- Before any medium+ step there is a backup. Each step re-checks its precondition right before
  it runs, then verifies. A failed verify undoes that step (if it can) and stops the plan.
- Everything is journaled in /data/agent.json; undoable steps can be undone later from the UI.
"""
import json
import os
import threading
import traceback
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import agent_tools as T
from .tokenize import Tokenizer, household_names

STATE_FILE = Path(os.environ.get("AGENT_STATE", "/data/agent.json"))
MAX_ROUNDS = 12          # model turns per investigation
MAX_READS = 30           # read tool calls per investigation
MAX_STEPS = 10           # steps per plan
MODES = ("plan", "step", "auto_safe")
LOCK = threading.RLock()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------- state ----------
def load() -> dict:
    try:
        st = json.loads(STATE_FILE.read_text())
        if isinstance(st, dict):
            st.setdefault("history", [])
            return st
    except Exception:
        pass
    return {"session": None, "history": []}


def save(st: dict):
    _publish(st.get("session"))
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    st["history"] = st.get("history", [])[-30:]
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1, default=str))
    tmp.replace(STATE_FILE)


_last_pub = {"key": None}


def _publish(sess):
    """Mirror the session into sensor.caretaker_status (only when what it shows changes)."""
    if str(STATE_FILE) != "/data/agent.json":   # tests use a temp state file and have no HA to publish to
        return
    s = sess or {}
    plan = s.get("plan") or {}
    key = (s.get("id"), s.get("status"), tuple(x.get("status") for x in plan.get("steps", [])))
    if key == _last_pub["key"]:
        return
    _last_pub["key"] = key
    from .status import publish_agent
    publish_agent(_public(sess) if sess else None)


def mode() -> str:
    m = os.environ.get("AGENT_MODE", "plan")
    return m if m in MODES else "plan"


# ---------- server ----------
def _server_step(key: str, body: dict) -> dict:
    return _post(key, "/api/agent/step", body)


def _post(key: str, path: str, body: dict) -> dict:
    from .caretaker import VERSION
    from .send import server_url
    req = urllib.request.Request(
        server_url() + path, method="POST", data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "User-Agent": f"ha-healthcheck/{VERSION}", "X-Addon-Version": VERSION})
    try:
        with urllib.request.urlopen(req, timeout=200) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error")
        except Exception:
            msg = None
        raise RuntimeError(msg or f"server said {e.code}") from None


# ---------- plan validation ----------
def _validate_plan(raw_plan: dict, tok: Tokenizer) -> tuple[dict, list[str]]:
    """Turn the model's plan into steps we can run. Returns (plan, problems)."""
    problems = []
    steps = []
    for i, s in enumerate((raw_plan.get("steps") or [])[:MAX_STEPS], 1):
        if not isinstance(s, dict):
            problems.append(f"step {i}: not an object")
            continue
        tool, args = s.get("tool"), s.get("args") if isinstance(s.get("args"), dict) else {}
        if tool not in T.WRITE:
            problems.append(f"step {i}: '{tool}' is not a write tool")
            continue
        made_up = tok.unknown_tokens(args)
        if made_up:
            problems.append(f"step {i}: unknown placeholders {', '.join(sorted(set(made_up)))}")
            continue
        steps.append({"n": len(steps) + 1, "tool": tool, "args_tok": args, "why": str(s.get("why") or "")[:400],
                      "success": str(s.get("success") or "")[:300], "risk": T.WRITE[tool][1],
                      "status": "pending", "preview": None, "result": None, "undo": None})
    plan = {"summary": str(raw_plan.get("summary") or "")[:1200],
            "needs_human": [str(x)[:300] for x in (raw_plan.get("needs_human") or [])][:10],
            "steps": steps}
    return plan, problems


def _prepare(ha, plan: dict, tok: Tokenizer) -> None:
    """Precheck + preview every step now, so the owner sees exactly what would change."""
    for s in plan["steps"]:
        check, preview, _, _ = T.WRITE[s["tool"]][0]
        args = tok.back(s["args_tok"])
        try:
            ok, why, snap = check(ha, args)
        except ValueError as e:
            ok, why, snap = False, str(e), None
        if ok:
            s["preview"] = preview(args, snap)
        else:
            s["status"], s["result"] = "skipped", f"won't run: {why}"


# ---------- built-in safety net ----------
def baseline_steps() -> list[dict]:
    """The classic Caretaker checks (orphans, long-dead entities, reference-checked). The model sometimes
    skips these; we add whatever it didn't cover so routine cleanup is never missed."""
    from . import caretaker as ct
    from .collect import collect, references
    raw = collect()
    raw["_live"] = True
    st = ct.load()
    try:
        raw["references"] = references(ct.candidates(raw, st.get("seen")))
    except Exception:
        traceback.print_exc()
        return []
    out = []
    for a in ct.plan(raw, seen=st.get("seen") or None):
        if a["type"] == "remove_orphans":
            out.append({"tool": "remove_orphan_entities", "args": {"entity_ids": a["target"]["entity_ids"]}, "why": a["why"],
                        "success": "They're gone from the entity list."})
        elif a["type"] == "disable_dead_entities":
            out.append({"tool": "set_entity", "args": {"entity_ids": a["target"]["entity_ids"], "disabled": True}, "why": a["why"],
                        "success": "They're disabled (undo anytime)."})
    return out


def update_steps(ha) -> list[dict]:
    """For the 'update' trigger: one install_update per pending update, Core/OS/Supervisor last.
    Each still goes through install_update's own checks (Radar gate, never itself) before it can run."""
    def downgrade(a):
        now, new = T._vt(a.get("installed_version")), T._vt(a.get("latest_version"))
        return bool(now and new and new < now)
    pend = [(e, (s.get("attributes") or {})) for e, s in T._states(ha).items()
            if e.startswith("update.") and s.get("state") == "on"
            and not T.is_self_update(e, s.get("attributes") or {}) and not downgrade(s.get("attributes") or {})]
    core = ("update.home_assistant_core_update", "update.home_assistant_operating_system_update",
            "update.home_assistant_supervisor_update")
    pend.sort(key=lambda p: (p[0] in core, core.index(p[0]) if p[0] in core else 0, p[0]))
    return [{"tool": "install_update", "args": {"entity_id": e}, "entity_key": e,
             "why": f"{a.get('title') or e}: {a.get('installed_version')} → {a.get('latest_version')}",
             "success": "Installed, and everything that loaded before still loads."} for e, a in pend[:MAX_STEPS]]


def _merge_baseline(plan: dict, extra: list[dict], tok: Tokenizer) -> int:
    covered = {e for s in plan["steps"] for e in (tok.back(s["args_tok"]).get("entity_ids") or [])}
    covered |= {tok.back(s["args_tok"]).get("entity_id") for s in plan["steps"]}
    added = 0
    for b in extra:
        if "entity_key" in b:   # single-entity steps (updates)
            if b["entity_key"] in covered or len(plan["steps"]) >= MAX_STEPS:
                continue
            ids, args = [b["entity_key"]], dict(b["args"])
        else:
            ids = [e for e in b["args"]["entity_ids"] if e not in covered]
            if not ids or len(plan["steps"]) >= MAX_STEPS:
                continue
            args = dict(b["args"], entity_ids=ids)
        plan["steps"].append({"n": len(plan["steps"]) + 1, "tool": b["tool"], "args_tok": tok.out(args),
                              "why": b["why"] + ("" if b["tool"] == "install_update" else " (added by the built-in checks)"),
                              "success": b["success"],
                              "risk": T.WRITE[b["tool"]][1], "status": "pending", "preview": None, "result": None,
                              "undo": None})
        covered.update(ids)
        added += 1
    return added


# ---------- the loop ----------
def _intro(trigger: str, request: str | None, overview: str) -> str:
    t = {"manual": "The owner asked for a look over their setup.",
         "update": "The owner pressed 'Is it safe to update?'. Check pending updates with list_updates and get_update_radar; plan fixes for fix_first items. The updates themselves are added to your plan automatically, Core last.",
         "weekly": "This is the weekly check.",
         "alert": "Something just went wrong."}.get(trigger, "The owner asked for help.")
    ask = f"\nThe owner's request: {request}" if request else ""
    return f"{t}{ask}\nCurrent overview:\n{overview}"


def investigate(key: str, trigger: str = "manual", request: str | None = None, ha=None, step=None, baseline=None) -> dict:
    """Run the read-only investigation until the model returns a plan, a reply (chat), or nothing to do.

    trigger "chat" (Caretaker+) continues the current chat session if there is one, so the owner can ask
    follow-ups; plans proposed in chat are approved the same way as any other plan."""
    ha = ha or T.HA()
    step = step or _server_step
    with LOCK:
        st = load()
        prev = st.get("session") or {}
        cur = prev.get("status")
        if cur in ("investigating", "running"):
            raise RuntimeError("Caretaker is already working on something")
        if cur == "awaiting_approval" and trigger not in ("manual", "chat", "update"):
            # Never replace a plan the owner hasn't answered with an automatic one.
            raise RuntimeError("a plan is waiting for the owner")
        cont = trigger == "chat" and prev.get("trigger") == "chat" and prev.get("msgs") and cur != "awaiting_approval"
        if cont:
            sess = prev
            tok = Tokenizer(household_names(ha.get("/api/states") or []), mapping=sess.get("tokens") or {})
            sess.update(status="investigating", plan=None, message=None, error=None, request=request)
        else:
            tok = Tokenizer(household_names(ha.get("/api/states") or []))
            sess = {"id": uuid.uuid4().hex[:12], "trigger": trigger, "request": request, "started": _now(),
                    "status": "investigating", "mode": mode(), "reads": [], "plan": None, "message": None,
                    "error": None, "tokens": {}, "chat": [], "msgs": []}
        if trigger == "chat" and request:
            sess.setdefault("chat", []).append({"role": "you", "text": tok.text(request), "at": _now()})
        st["session"] = sess
        save(st)
    sid = sess["id"]

    def persist():
        sess["tokens"] = tok.mapping()
        sess["msgs"] = msgs[:1] + msgs[1:][-30:] if len(msgs) > 31 else msgs
        with LOCK:
            st = load()
            st["session"] = sess
            save(st)

    msgs = list(sess.get("msgs") or [])
    try:
        if msgs:
            msgs.append({"role": "user", "content": json.dumps({"owner_says": tok.text(request or "")})})
        else:
            overview = T.run_read(ha, "get_overview", {}) + "\nUnavailable entities by integration:\n" + T.run_read(ha, "list_unavailable", {})
            msgs.append({"role": "user", "content": tok.text(_intro(trigger, request and tok.text(request), overview))})
        reads = 0
        for _ in range(MAX_ROUNDS):
            resp = step(key, {"session": sid, "trigger": trigger, "messages": msgs, "tools": T.catalogue(),
                              "reads_left": MAX_READS - reads})
            kind = resp.get("type")
            if kind == "calls":
                results = []
                for c in (resp.get("calls") or [])[:8]:
                    name, args = c.get("tool"), c.get("args") if isinstance(c.get("args"), dict) else {}
                    if name in T.WRITE:
                        out = json.dumps({"error": "write tools can only be used as plan steps"})
                    elif name not in T.READ:
                        out = json.dumps({"error": f"no tool named {name}"})
                    elif reads >= MAX_READS:
                        out = json.dumps({"error": "read limit reached; make your plan now"})
                    else:
                        reads += 1
                        out = tok.text(T.run_read(ha, name, tok.back(args)))
                        sess["reads"].append({"tool": name, "args": args})
                    results.append({"tool": name, "args": args, "result": out})
                msgs.append({"role": "model", "content": json.dumps({"type": "calls", "calls": resp.get("calls")})})
                msgs.append({"role": "user", "content": json.dumps({"results": results})})
                persist()
                continue
            if kind == "reply" and trigger == "chat":
                text = str(resp.get("message") or "")[:4000]
                msgs.append({"role": "model", "content": json.dumps({"type": "reply", "message": text})})
                sess["chat"].append({"role": "caretaker", "text": text, "at": _now()})
                sess["status"], sess["message"] = "chatting", None
                persist()
                return _public(sess, tok)
            if kind in ("plan", "done"):
                if kind == "done":
                    resp = {"summary": resp.get("message"), "steps": [], "needs_human": []}
                plan, problems = _validate_plan(resp, tok)
                if problems and not plan["steps"]:
                    msgs.append({"role": "model", "content": json.dumps(resp)})
                    msgs.append({"role": "user", "content": json.dumps({"plan_rejected": problems})})
                    continue
                msgs.append({"role": "model", "content": json.dumps({"type": kind, "summary": plan["summary"],
                                                                     "steps": [s["tool"] for s in plan["steps"]]})})
                if trigger == "update":   # the "Is it safe to update?" button: the updates themselves
                    try:
                        _merge_baseline(plan, update_steps(ha), tok)
                    except Exception:
                        traceback.print_exc()
                elif trigger != "chat":   # chat plans are what the owner asked for, nothing more
                    try:
                        _merge_baseline(plan, (baseline or baseline_steps)(), tok)
                    except Exception:
                        traceback.print_exc()
                elif plan["summary"]:
                    sess["chat"].append({"role": "caretaker", "text": plan["summary"], "at": _now()})
                plan["problems"] = problems
                _prepare(ha, plan, tok)
                sess["plan"] = plan
                sess["status"] = "awaiting_approval" if any(s["status"] == "pending" for s in plan["steps"]) else "done"
                if sess["status"] == "done":
                    sess["message"] = plan["summary"] or "Nothing to change."
                persist()
                return _public(sess, tok)
            raise RuntimeError(f"unexpected answer from server: {str(resp)[:200]}")
        raise RuntimeError("the investigation took too many rounds")
    except Exception as e:
        traceback.print_exc()
        sess["status"], sess["error"] = "failed", str(e)[:300]
        persist()
        return _public(sess, tok)


def _public(sess: dict | None, tok: Tokenizer | None = None) -> dict | None:
    """Session as the local UI sees it: real names back in (this never leaves the add-on)."""
    if not sess:
        return None
    tok = tok or Tokenizer(mapping=sess.get("tokens") or {})
    out = {k: v for k, v in sess.items() if k not in ("tokens", "msgs")}
    return tok.back(out)


def current() -> dict | None:
    return _public(load().get("session"))


def stop() -> dict | None:
    with LOCK:
        st = load()
        s = st.get("session")
        if s and s["status"] in ("awaiting_approval", "running"):
            s["status"] = "stopped"
            for x in (s.get("plan") or {}).get("steps", []):
                if x["status"] == "pending":
                    x["status"] = "cancelled"
            save(st)
    return current()


def approve(which: str = "plan", ha=None, wait: bool = False) -> dict | None:
    """which: 'plan' runs every pending step; 'next' runs only the next one."""
    with LOCK:
        st = load()
        s = st.get("session")
        if not s or s["status"] != "awaiting_approval":
            raise RuntimeError("nothing is waiting for approval")
        s["status"] = "running"
        s["approved_at"] = _now()
        save(st)
    t = threading.Thread(target=_execute, args=(which, ha), daemon=True)
    t.start()
    if wait:
        t.join()
    return current()


def _execute(which: str, ha=None):
    ha = ha or T.HA()
    with LOCK:
        st = load()
        s = st["session"]
    tok = Tokenizer(mapping=s.get("tokens") or {})
    steps = [x for x in s["plan"]["steps"] if x["status"] == "pending"]
    if which == "next":
        steps = steps[:1]

    def persist():
        with LOCK:
            st2 = load()
            if (st2.get("session") or {}).get("status") == "stopped":
                s["status"] = "stopped"   # the owner pressed Stop meanwhile; keep it
            st2["session"] = s
            save(st2)

    try:
        # install_update makes its own backup; other medium+ steps get one here.
        risky = any(T.RISK_ORDER[x["risk"]] >= 2 and x["tool"] != "install_update" for x in steps) \
            and not any(x["tool"] == "create_backup" for x in steps)
        if risky and not s.get("backed_up"):
            ha.ws({"type": "backup/generate_with_automatic_settings"})
            s["backed_up"] = _now()
            persist()
        for x in steps:
            if load()["session"].get("status") == "stopped":
                return
            check, _, run, verify = T.WRITE[x["tool"]][0]
            args = tok.back(x["args_tok"])
            x["status"], x["started"] = "running", _now()
            persist()
            try:
                ok, why, snap = check(ha, args)
            except ValueError as e:
                ok, why, snap = False, str(e), None
            if not ok:
                x["status"], x["result"] = "skipped", f"no longer needed or unsafe: {why}"
                persist()
                continue
            try:
                x["undo"] = run(ha, args, snap)
            except Exception as e:
                x["status"], x["result"] = "failed", f"{type(e).__name__}: {str(e)[:200]}"
                s["status"] = "failed"
                persist()
                return
            good, detail = verify(ha, args, snap)
            if good:
                x["status"], x["result"] = "done", detail
                persist()
                continue
            # Didn't work: put it back if we can, and stop here.
            if x["undo"]:
                try:
                    T.undo(ha, x["undo"])
                    x["status"], x["result"] = "undone", f"check failed ({detail}), so it was undone"
                except Exception as e:
                    x["status"], x["result"] = "failed", f"check failed ({detail}) and undo failed: {e}"
            else:
                x["status"], x["result"] = "failed", f"check failed: {detail}"
            s["status"] = "failed"
            persist()
            return
        left = any(x["status"] == "pending" for x in s["plan"]["steps"])
        s["status"] = "awaiting_approval" if left else "done"
        if not left:
            s["finished"] = _now()
            with LOCK:
                st2 = load()
                st2["session"] = s
                st2["history"].append({"id": s["id"], "at": s["finished"], "summary": s["plan"]["summary"][:300],
                                       "steps": [{k: y.get(k) for k in ("tool", "status", "result")} for y in s["plan"]["steps"]]})
                save(st2)
            return
        persist()
    except Exception as e:
        traceback.print_exc()
        s["status"], s["error"] = "failed", str(e)[:300]
        persist()


def undo_step(n: int, ha=None) -> dict | None:
    ha = ha or T.HA()
    with LOCK:
        st = load()
        s = st.get("session")
        x = next((y for y in (s or {}).get("plan", {}).get("steps", []) if y["n"] == n), None)
        if not x or x["status"] != "done" or not x.get("undo"):
            raise RuntimeError("that step can't be undone")
        T.undo(ha, x["undo"])
        x["status"], x["result"] = "undone", f"undone by the owner at {_now()}"
        save(st)
    return current()
