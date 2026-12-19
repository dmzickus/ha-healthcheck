"""E. End to end: real add-on process <-> wrangler dev Worker <-> fake Home Assistant.

    python3 e2e/run.py            # add-on runs as a local Python process
    python3 e2e/run.py --docker   # add-on runs from its Docker image (F)
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADDON = ROOT / "ha_healthcheck"
WORKER = ROOT / "worker"
W, HA, UI = 8787, 18123, 18099
ADMIN = "devadmin-0123456789"
A_HDR = {"Authorization": f"Bearer {ADMIN}", "Content-Type": "application/json"}
PERSIST = tempfile.mkdtemp(prefix="e2e-wrangler-")
procs, ok = [], []


def step(name, cond, detail=""):
    ok.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not cond else ""), flush=True)
    return cond


def http(url, data=None, method=None, headers=None, timeout=10):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if isinstance(data, (dict, list)) else data,
                                 method=method or ("POST" if data is not None else "GET"), headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode()
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return body


def wait(fn, timeout=60, every=0.5):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = fn()
            if last:
                return last
        except Exception as e:
            last = e
        time.sleep(every)
    return None


def start(cmd, cwd, env=None, log=None):
    f = open(log, "w") if log else subprocess.DEVNULL
    p = subprocess.Popen(cmd, cwd=cwd, env={**os.environ, **(env or {})}, stdout=f, stderr=subprocess.STDOUT)
    procs.append(p)
    return p


def worker_up(log):
    p = start(["npx", "wrangler", "dev", "--port", str(W), "--local", "--persist-to", PERSIST, "--test-scheduled"], WORKER, log=log)
    assert wait(lambda: "$12/mo" in http(f"http://localhost:{W}/"), 90), "wrangler dev didn't start"
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--docker", action="store_true")
    args = ap.parse_args()
    state = tempfile.mkdtemp()
    wlog = "/tmp/e2e-worker.log"

    start([sys.executable, "-m", "tests.fake_ha", "--port", str(HA)], ADDON, log="/tmp/e2e-ha.log")
    henv = wait(lambda: json.loads(open("/tmp/e2e-ha.log").read().splitlines()[0]), 10)
    step("fake HA up", henv)
    wp = worker_up(wlog)
    step("Worker up (wrangler dev)", True)

    key = http(f"http://localhost:{W}/api/admin/keys", {"plan": "care_plus", "email": "test@example.com"},
               headers={"Authorization": f"Bearer {ADMIN}", "Content-Type": "application/json"})["key"]
    step("admin mints a Caretaker key", re.fullmatch(r"ct_[0-9a-f]{32}", key))

    aenv = {"SERVER_URL": f"http://localhost:{W}", "CARETAKER_KEY": key, "PORT": str(UI), "CARETAKER_POLL_SECONDS": "2",
            "CARETAKER_STATE": f"{state}/caretaker.json", "SUPERVISOR_TOKEN": "", **henv}
    if args.docker:
        # E2E_PREBUILT=1: use an image built separately (e.g. behind a proxy that needs a CA layer)
        r = subprocess.run(["docker", "image", "inspect", "ha-healthcheck:e2e"] if os.environ.get("E2E_PREBUILT") else
                           ["docker", "build", "-q", "-t", "ha-healthcheck:e2e", "."], cwd=ADDON, capture_output=True, text=True)
        if not step("Docker image builds", r.returncode == 0, r.stderr[-400:]):
            return finish()
        aenv["CARETAKER_STATE"] = "/data/caretaker.json"
        cmd = ["docker", "run", "--rm", "--name", "hc-e2e", "--network", "host", "-v", f"{state}:/data"]
        for k, v in aenv.items():
            cmd += ["-e", f"{k}={v}"]
        start(cmd + ["ha-healthcheck:e2e"], ADDON, log="/tmp/e2e-addon.log")
    else:
        start([sys.executable, "run.py"], ADDON, env=aenv, log="/tmp/e2e-addon.log")
    step("add-on UI answers", wait(lambda: "Caretaker" in http(f"http://127.0.0.1:{UI}/"), 60))

    # 1. First check-in happens on start
    mail = wait(lambda: re.findall(r"EMAIL_HTML (.*)", open(wlog).read()), 60)
    step("add-on checks in on start; weekly email produced", mail)
    html = mail[-1] if mail else ""
    step("email lists fixes and Caretaker+ footer", "Fixes I can apply" in html and "one human fix a month" in html, html[:200])
    links = re.findall(rf"http://localhost:{W}/a/([0-9a-f]{{32}})", html)
    step("email has per-fix + approve-all links", len(links) >= 3, links)
    care = http(f"http://127.0.0.1:{UI}/caretaker")
    titles = [a["title"] for a in care["actions"]]
    step("sidebar shows the same proposed fixes", len(care["actions"]) == len(links) - 1, titles)
    step("removal skips script/dashboard/Alexa/Roku entities", any("Remove 2 entities" in t for t in titles), titles)

    # 2. GET doesn't approve
    page = http(f"http://localhost:{W}/a/{links[-1]}")
    time.sleep(5)
    st = http(f"http://localhost:{HA}/debug/state")
    step("opening the link (GET) changes nothing", st["log"] == [] and "<form" in page, st["log"])

    # 3. Kill switch: pause, approve, nothing happens; unpause, it applies
    http(f"http://localhost:{W}/api/admin/policy", {"paused": True, "reason": "E2E maintenance"}, headers=A_HDR)
    http(f"http://localhost:{W}/a/{links[-1]}", b"", method="POST")
    time.sleep(7)
    st = http(f"http://localhost:{HA}/debug/state")
    step("paused: approved fixes are NOT applied", st["log"] == [], st["log"])
    care = http(f"http://127.0.0.1:{UI}/caretaker")
    step("paused: sidebar shows why", all(a.get("blocked") == "E2E maintenance" for a in care["actions"]), care["actions"])
    http(f"http://localhost:{W}/api/admin/policy", {"paused": False}, headers=A_HDR)

    # 4. Approved -> add-on polls -> fake HA changes
    st = wait(lambda: (lambda s: s if len(s["log"]) >= 3 else None)(http(f"http://localhost:{HA}/debug/state")), 30)
    step("approved fixes applied to HA within a poll", st and sorted(x[0] for x in st["log"]) == ["reload", "remove", "remove"], st and st["log"])
    removed = {x[1] for x in (st or {"log": []})["log"] if x[0] == "remove"}
    step("only unused entities removed", removed == {"light.gone_unused", "sensor.orphan"}, removed)
    care = wait(lambda: (lambda c: c if c["log"] else None)(http(f"http://127.0.0.1:{UI}/caretaker")), 10)
    step("sidebar shows recent changes", care and all(l["ok"] for l in care["log"]), care and care["log"])
    time.sleep(4)
    st2 = http(f"http://localhost:{HA}/debug/state")
    step("nothing applied twice", len(st2["log"]) == len(st["log"]), st2["log"])

    # 5. Cron (breaker + digest) runs without errors; stats reflect the fixes
    r = urllib.request.urlopen(f"http://localhost:{W}/__scheduled?cron=17+*+*+*+*", timeout=20)
    step("hourly cron runs", r.status == 200)
    stats = http(f"http://localhost:{W}/api/admin/stats", headers=A_HDR)
    fx = stats.get("fixes", {})
    step("stats count applied fixes", fx.get("remove_orphans", {}).get("ok") == 1 and fx.get("reload_integration", {}).get("ok") == 1, fx)
    step("breaker didn't trip on success", stats["policy"]["disabled_types"] == [], stats["policy"])

    # 6. Worker outage: add-on keeps working, retries, recovers
    wp.terminate()
    wp.wait()
    r = http(f"http://127.0.0.1:{UI}/care-check", b"", method="POST")
    care = http(f"http://127.0.0.1:{UI}/caretaker")
    step("Check now works with the server down", r.get("ok") and care.get("error"), care.get("error"))
    step("add-on process still running", all(p.poll() is None for p in procs if p is not wp))
    worker_up(wlog)
    care = wait(lambda: (lambda c: c if not c.get("error") else None)(http(f"http://127.0.0.1:{UI}/caretaker")), 180)
    step("add-on re-syncs after the server comes back (within the 2-min rate limit)", care, "still erroring")
    step("old check id kept while unsynced, so earlier approvals still apply", care and care.get("last_check"))

    return finish()


def finish():
    for p in procs:
        p.terminate()
    subprocess.run(["pkill", "-f", "workerd"], capture_output=True)  # wrangler's child survives terminate()
    subprocess.run(["docker", "rm", "-f", "hc-e2e"], capture_output=True)
    print(f"\n{sum(ok)}/{len(ok)} passed", flush=True)
    sys.exit(0 if all(ok) else 1)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("ERROR", repr(e))
        ok.append(False)
        finish()
