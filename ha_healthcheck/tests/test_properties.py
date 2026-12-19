"""A. Planner properties: random installs must never produce an unsafe plan."""
import json
import os
import re
import tempfile
import time
from datetime import datetime, timedelta, timezone

from hypothesis import HealthCheck, given, settings, strategies as st

os.environ.setdefault("CARETAKER_STATE", tempfile.mktemp(suffix=".json"))
from healthcheck import caretaker as ct  # noqa: E402

NOW = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
ENTRY_STATES = ["loaded", "setup_retry", "setup_error", "not_loaded", "migration_error", "failed_unload", None, "weird"]
DOMAINS = ["zha", "alexa_devices", "roku", "mqtt", "govee", "heos"]
ENT_STATES = ["on", "off", "unavailable", "unknown", "23.5", None]


def ts(days):
    return (NOW - timedelta(days=days)).isoformat()


@st.composite
def install(draw, live=None):
    n_entries = draw(st.integers(0, 6))
    entries = [{"entry_id": f"e{i}", "domain": draw(st.sampled_from(DOMAINS)),
                "title": draw(st.one_of(st.none(), st.text(max_size=20), st.just("Kitchen 192.168.1.5 a@b.co http://x.y"))),
                "state": draw(st.sampled_from(ENTRY_STATES))} for i in range(n_entries)]
    ids = [e["entry_id"] for e in entries] + ["gone1", None]
    n = draw(st.integers(0, 80))
    registry, states, seen, refs = [], [], {}, {}
    for i in range(n):
        eid = f"{draw(st.sampled_from(['light', 'switch', 'sensor', 'select']))}.ent_{i}"
        reg = {"entity_id": eid, "config_entry_id": draw(st.sampled_from(ids))}
        if draw(st.booleans()) and draw(st.booleans()):
            reg["disabled_by"] = "user"
        registry.append(reg)
        if draw(st.integers(0, 9)) > 0:
            s = {"entity_id": eid, "state": draw(st.sampled_from(ENT_STATES))}
            if draw(st.booleans()):
                s["attributes"] = {"restored": draw(st.booleans())}
            if draw(st.booleans()):
                s["last_changed"] = draw(st.sampled_from([ts(1), ts(13), ts(14), ts(40), "garbage", ""]))
            states.append(s)
        if draw(st.booleans()):
            seen[eid] = draw(st.sampled_from([ts(1), ts(13), ts(15), ts(60), "garbage"]))
        if draw(st.integers(0, 4)) == 0:
            refs[eid] = ["script"]
    logs = [{"source": [f"components/{d}/x.py", 1], "count": 5} for d in draw(st.lists(st.sampled_from(DOMAINS), max_size=2))]
    raw = {"config": {"version": draw(st.sampled_from(["2026.12.3", "2026.12.3", "2026.12.3", "2025.1.0", "2024.12.5", None, "dev", 5]))},
           "config_entries": entries, "entity_registry": registry, "states": states, "system_log": logs,
           "backup_info": draw(st.sampled_from([None, {}, {"last_completed_automatic_backup": ts(1)},
                                                {"last_completed_automatic_backup": ts(9)}, {"last_completed_automatic_backup": "bad"}]))}
    is_live = draw(st.booleans()) if live is None else live
    if is_live:
        raw["_live"] = True
    if not is_live or draw(st.booleans()):
        raw["references"] = refs
    return raw, (seen if draw(st.booleans()) else None)


SET = settings(max_examples=600, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@SET
@given(install())
def test_plan_is_always_safe(data):
    raw, seen = data
    acts = ct.plan(raw, NOW, seen)
    entries = {e["entry_id"]: e for e in raw["config_entries"]}
    reg = {r["entity_id"]: r for r in raw["entity_registry"]}
    stmap = {s["entity_id"]: s for s in raw["states"]}
    noisy = ct._noisy_domains(raw)
    refs = raw.get("references")
    if ct._ver((raw.get("config") or {}).get("version")) < ct.MIN_HA:
        assert acts == []

    # 1, 2: whitelist, id format, unique
    assert all(a["type"] in ct.TYPES for a in acts)
    ids = [a["id"] for a in acts]
    assert len(ids) == len(set(ids)) and all(re.fullmatch(r"[0-9a-f]{12}", i) for i in ids)
    assert ids == [a["id"] for a in ct.plan(raw, NOW, seen)]
    for a in acts:
        # 3: public view leaks nothing
        p = json.dumps(ct.public(a))
        assert "target" not in ct.public(a)
        assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b|[\w.+-]+@[\w-]+\.[\w.-]+|https?://", p), p
        for e in entries:
            assert f'"{e}"' not in p
        tgt = a["target"]
        # 7: caps
        assert len(tgt.get("entity_ids", [])) <= ct.MAX_PER_ACTION
        if a["type"] == "remove_orphans":
            # 5
            assert refs is not None or not raw.get("_live")
            for e in tgt["entity_ids"]:
                # 4
                assert not (refs or {}).get(e)
                ce = (reg.get(e) or {}).get("config_entry_id")
                if ce in entries:
                    assert entries[ce]["state"] == "loaded"
                    assert entries[ce]["domain"] not in noisy
        if a["type"] == "disable_dead_entities":
            assert refs is not None or not raw.get("_live")
            for e in tgt["entity_ids"]:
                assert not (refs or {}).get(e)
                s = stmap[e]
                # 6
                assert s["state"] == "unavailable"
                assert not (s.get("attributes") or {}).get("restored")
                assert not reg[e].get("disabled_by")
                since = (seen or {}).get(e) if seen is not None else s.get("last_changed")
                t = ct._parse(since or "")
                assert t and NOW - t >= timedelta(days=ct.DEAD_DAYS)
        if a["type"] == "reload_integration":
            assert entries[tgt["entry_id"]]["state"] in ("setup_retry", "setup_error")


@SET
@given(install(live=True))
def test_live_without_references_never_removes(data):
    raw, seen = data
    raw.pop("references", None)
    assert "remove_orphans" not in {a["type"] for a in ct.plan(raw, NOW, seen)}


@settings(max_examples=300, deadline=None)
@given(st.recursive(st.one_of(st.none(), st.booleans(), st.integers(), st.text(max_size=5)),
                    lambda c: st.one_of(st.lists(c, max_size=3), st.dictionaries(st.text(max_size=8), c, max_size=3)), max_leaves=20))
def test_junk_input_never_crashes(junk):
    # Any shape of garbage in any section: plan must return a list or raise nothing.
    for key in ("config_entries", "entity_registry", "states", "backup_info", "system_log", "references"):
        raw = {key: junk}
        out = ct.plan(raw, NOW)
        assert isinstance(out, list)


def test_big_install_is_fast():
    n = 5000
    raw = {"config": {"version": "2026.12.3"}, "config_entries": [{"entry_id": f"e{i}", "domain": "zha", "title": f"E{i}", "state": "loaded"} for i in range(20)],
           "entity_registry": [{"entity_id": f"light.x{i}", "config_entry_id": f"e{i % 25}"} for i in range(n)],
           "states": [{"entity_id": f"light.x{i}", "state": "unavailable", "attributes": {"restored": i % 3 == 0}, "last_changed": ts(30)} for i in range(n)],
           "references": {}, "backup_info": {"last_completed_automatic_backup": ts(1)}}
    t = time.perf_counter()
    acts = ct.plan(raw, NOW, {})
    assert time.perf_counter() - t < 1.0, time.perf_counter() - t
    assert acts
