"""Add-on entry: read options, optionally run once (log only, nothing sent), start Caretaker (if subscribed),
release alerts (unless turned off) and the ingress UI."""
import json
import os
import threading
from pathlib import Path

opts = {}
p = Path("/data/options.json")
if p.exists():
    opts = json.loads(p.read_text())
    os.environ.setdefault("SERVER_URL", opts.get("server_url", ""))
    os.environ.setdefault("CARETAKER_KEY", opts.get("caretaker_key") or "")
    os.environ.setdefault("AGENT_MODE", opts.get("agent_mode") or "plan")

if opts.get("run_on_start"):
    # Self-test: proves the add-on's API access works. Prints a summary to the log; sends nothing.
    try:
        from healthcheck.collect import collect
        from healthcheck.payload import build
        raw = collect()
        missing = [k for k in ("config_entries", "entity_registry", "repairs", "notifications", "system_log", "backup_info") if raw.get(k) is None]
        a = build(raw)["analysis"]
        print(f"[self-test] score={a['score']} findings={len(a['findings'])} entities={a['entity_count']} "
              f"integrations={a['integration_count']} missing_sections={missing or 'none'}", flush=True)
        for f in a["findings"][:15]:
            print(f"[self-test] {f['severity']}: {f['title']}", flush=True)
    except Exception as e:
        print(f"[self-test] FAILED: {e!r}", flush=True)

from healthcheck.web import serve  # noqa: E402

try:   # show Caretaker's state on dashboards right away (sensor.caretaker_status)
    from healthcheck import agent as _agent  # noqa: E402
    _agent._publish(_agent.load().get("session"))
except Exception as e:
    print(f"[status] couldn't publish: {e!r}", flush=True)

if os.environ.get("CARETAKER_KEY"):
    from healthcheck.caretaker import loop  # noqa: E402
    threading.Thread(target=loop, args=(os.environ["CARETAKER_KEY"],), daemon=True).start()
    if opts.get("problem_alerts", True):
        # Hourly local snapshot; alerts and starts an agent plan when something newly breaks (watch.py).
        from healthcheck.watch import start as watch_start  # noqa: E402
        watch_start(os.environ["CARETAKER_KEY"])

os.environ["RELEASE_ALERTS"] = "1" if opts.get("release_alerts", True) else "0"
os.environ["UPDATE_ALERTS"] = "1" if opts.get("update_alerts", True) else "0"
if "1" in (os.environ["RELEASE_ALERTS"], os.environ["UPDATE_ALERTS"]):
    # Downloads public release notes only and matches them on this machine; see release_alerts.py and updates.py.
    from healthcheck.release_alerts import loop as alerts_loop  # noqa: E402
    threading.Thread(target=alerts_loop, daemon=True).start()
if os.environ["UPDATE_ALERTS"] == "1":
    from healthcheck.updates import loop as updates_loop  # noqa: E402
    threading.Thread(target=updates_loop, daemon=True).start()     # sensor.health_check_updates + update alerts

serve()
