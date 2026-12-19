import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent.parent / "ha_healthcheck"), str(HERE)]
os.environ["CARETAKER_STATE"] = tempfile.mktemp(suffix=".json")

import fake_stack as F  # noqa: E402
from stackcheck import caretaker as ct  # noqa: E402
from test_stack import collect_fake  # noqa: E402


def test_plan():
    raw = collect_fake()
    acts = ct.plan(raw, now=F.NOW, allow_prune=True)
    types = [a["type"] for a in acts]
    titles = " | ".join(a["title"] for a in acts)
    assert types.count("restart_container") == 2  # unhealthy Radarr + crashed Immich ML
    assert "Restart Radarr" in titles and "Restart Immich ML" in titles
    # ML is down, so retrying ML jobs would just fail again: no retry offered yet.
    assert "retry_immich_jobs" not in types
    assert "run_jellyfin_task" in types and "arr_backup" in types and "prune_images" in types
    # Public view leaks no targets.
    pub = json.dumps([ct.public(a) for a in acts])
    assert '"a6"' not in pub and '"t1"' not in pub and 'target' not in pub
    for s in F.SECRETS:
        assert s.lower() not in pub.lower(), s


def test_no_prune_by_default_and_jellyfin_streams_protect_restart():
    raw = collect_fake()
    with mock.patch.dict(os.environ, {"STACK_ALLOW_PRUNE": "0"}):
        assert "prune_images" not in [a["type"] for a in ct.plan(raw, now=F.NOW)]
    jf = next(c for c in raw["docker"]["containers"] if c["name"] == "jellyfin")
    jf["health"] = "unhealthy"
    assert raw["jellyfin"]["active_streams"] == 1
    assert not any(a["title"] == "Restart Jellyfin" for a in ct.plan(raw, now=F.NOW))
    raw["jellyfin"]["active_streams"] = 0
    assert any(a["title"] == "Restart Jellyfin" for a in ct.plan(raw, now=F.NOW))


def test_retry_offered_once_ml_is_back():
    raw = collect_fake()
    ml = next(c for c in raw["docker"]["containers"] if "machine" in c["image"])
    ml.update(state="running", exit_code=0)
    assert "retry_immich_jobs" in [a["type"] for a in ct.plan(raw, now=F.NOW)]


def test_execute_rechecks_and_only_runs_own_ids():
    raw = collect_fake()
    acts = ct.plan(raw, now=F.NOW)
    restart = next(a for a in acts if a["title"] == "Restart Radarr")
    calls = []
    with mock.patch.object(ct, "docker", lambda *a, **k: calls.append((a, k))), \
         mock.patch.object(ct, "plan", lambda fresh: acts):
        assert ct.execute(restart, raw)["ok"]
    assert calls and calls[0][0][0] == "/containers/a6/restart"
    # Fixed since: the planner no longer proposes it, so nothing runs.
    calls.clear()
    with mock.patch.object(ct, "docker", lambda *a, **k: calls.append(a)), \
         mock.patch.object(ct, "plan", lambda fresh: []):
        r = ct.execute(restart, raw)
    assert r["changed"] == 0 and r["error"] == "no longer needed" and not calls


def test_apply_ignores_foreign_ids():
    ct.save({"actions": [], "log": []})
    assert ct.apply(["deadbeef0000"], None, "email") == []
