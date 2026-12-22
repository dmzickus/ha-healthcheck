"""Broken references, the backup fix, and "since your last check"."""
import json
import os

import pytest
from hypothesis import given, settings, strategies as st

from healthcheck import broken_refs as B
from healthcheck import history as H
from healthcheck.analyze import analyze
from healthcheck.payload import build, build_local
from tests.fake_ha import FakeHA

DEV, GONE = "a" * 32, "b" * 32


def setup(configs=None, dashboards=None, **over):
    raw = {"config": {"state": "RUNNING"},
           "states": [{"entity_id": e, "state": "on"} for e in
                      ("light.kitchen", "light.lamp_2", "sensor.temp", "light.bed_light_2", "automation.a", "script.s")],
           "entity_registry": [{"entity_id": "light.kitchen", "id": "c" * 32}, {"entity_id": "light.off", "disabled_by": "user"}],
           "config_entries": [], **over}
    refs = {"devices": [{"id": DEV}], "services": {"light": {"turn_on": {}}, "notify": {"phone": {}}, "script": {"s": {}}},
            "configs": configs or {}, "dashboards": dashboards or {}}
    return raw, refs


def ids(cfg, where="automation.a", **over):
    r = B.scan(*setup({where: cfg}, **over))
    return [m["id"] for i in r["items"] for m in i["missing"]]


@pytest.mark.parametrize("cfg,want", [
    ({"triggers": [{"trigger": "state", "entity_id": ["light.kitchen", "light.gone"]}]}, ["light.gone"]),
    ({"actions": [{"action": "light.turn_on", "target": {"entity_id": "light.gone, light.kitchen"}}]}, ["light.gone"]),
    ({"actions": [{"choose": [{"conditions": [], "sequence": [{"action": "notify.old_phone"}]}]}]}, ["action notify.old_phone"]),
    ({"actions": [{"action": "light.turn_on", "target": {"device_id": [GONE, DEV]}}]}, ["1 removed device"]),
    ({"triggers": [{"trigger": "device", "device_id": DEV, "entity_id": "d" * 32}]}, ["1 removed entity (picked by device)"]),
    ({"triggers": [{"trigger": "device", "device_id": DEV, "entity_id": "c" * 32}]}, []),
    ({"conditions": "{{ is_state('light.gone', 'on') and states.sensor.nope.state }}"}, ["light.gone", "sensor.nope"]),
    ({"use_blueprint": {"input": {"motion": "binary_sensor.gone", "act": "notify.phone"}}}, ["binary_sensor.gone"]),
    ({"actions": [{"action": "light.turn_on", "target": {"entity_id": "light.off"}}]}, ["light.off"]),
])
def test_finds_what_is_missing(cfg, want):
    assert ids(cfg) == want


@pytest.mark.parametrize("cfg", [
    {"actions": [{"enabled": False, "action": "light.gone_action", "target": {"entity_id": "light.gone"}}]},
    {"conditions": "{{ states('sensor.' ~ room) }} {{ states('sensor.room_' ~ n) }} {{ states('sensor.x' + n) }}"},
    {"actions": [{"action": "{{ 'light.turn_on' }}", "target": {"entity_id": "{{ target }}"}}]},
    {"actions": [{"event": "e", "event_data": {"entity_id": "light.gone"}}, {"target": {"entity_id": "all"}}]},
    {"alias": "light.gone", "description": "was light.gone"},
    {"actions": [{"action": "script.s"}, {"scene": "scene.snap"}, {"data": {"scene_id": "snap"}}]},
    {"actions": [{"scene": "scene.snap_kitchen"}, {"data": {"scene_id": "snap_{{ room }}"}}]},
])
def test_no_false_alarms(cfg):
    assert ids(cfg) == []


def test_action_of_an_integration_that_is_down_is_not_called_gone():
    cfg = {"actions": [{"action": "notify.telegram"}, {"action": "roku.search"}]}
    assert ids(cfg, config_entries=[{"entry_id": "1", "domain": "roku", "state": "setup_retry"}]) == []


def test_dashboards_and_hidden_views():
    d = {"home": {"views": [{"cards": [{"type": "tile", "entity": "light.gone", "tap_action": {"action": "toggle"}},
                                       {"type": "entities", "entities": ["sensor.temp", {"entity": "sensor.old"}]},
                                       {"label": "[[[ return states['sensor.js'].state ]]]"}]},
                            {"visible": [], "cards": [{"entity": "light.gone2"}]}]}}
    r = B.scan(*setup(dashboards=d))
    assert [m["id"] for m in r["items"][0]["missing"]] == ["light.gone", "sensor.js", "sensor.old"]


@pytest.mark.parametrize("gone,guess", [("light.bed_light", "light.bed_light_2"), ("light.lamp_1", None), ("light.kitchn", "light.kitchen"), ("light.zzz", None), ("light.kitchens", None)])
def test_rename_guess(gone, guess):
    r = B.scan(*setup({"automation.a": {"entity_id": gone}}))
    assert r["items"][0]["missing"][0]["guess"] == guess


def test_says_nothing_when_it_cannot_tell():
    raw, refs = setup({"automation.a": {"entity_id": "light.gone"}})
    assert B.scan(raw, None) is None and B.scan(raw, {**refs, "services": None}) is None
    assert B.scan({**raw, "config": {"state": "STARTING"}}, refs) is None
    assert B.scan({**raw, "entity_registry": None}, refs) is None


junk = st.recursive(st.none() | st.booleans() | st.integers() | st.text(max_size=20) | st.sampled_from(["light.gone", "{{ states('a.b') }}", GONE]),
                    lambda c: st.lists(c, max_size=4) | st.dictionaries(
                        st.sampled_from(["entity_id", "action", "device_id", "scene_id", "entities", "use_blueprint", "enabled", "visible", "x"]), c, max_size=4), max_leaves=25)


@settings(max_examples=300, deadline=None)
@given(junk, junk)
def test_junk_never_crashes(a, b):
    B.scan(*setup({"automation.a": a}, {"d": b}))


def test_payload_has_ids_but_never_configs_or_keys_or_names():
    raw, refs = setup({"automation.dylan_wake": {"alias": "SECRET-ALIAS", "entity_id": "light.dylan_lamp", "data": {"code": "SECRET-CODE"}}})
    raw["states"].append({"entity_id": "person.dylan", "state": "home", "attributes": {"friendly_name": "Dylan"}})
    raw["ref_configs"] = refs
    s = json.dumps(build(raw))
    assert "automation.<person>_wake" in s and "light.<person>_lamp" in s
    assert "SECRET" not in s and "ylan" not in s and "ref_configs" not in s and '"key"' not in s and '"kinds"' not in s


def test_detail_fits_the_report_server_limit():
    cfgs = {f"automation.some_long_automation_name_{n}": {"entity_id": f"light.a_very_long_entity_name_{n}"} for n in range(40)}
    raw, refs = setup(cfgs)
    raw["ref_configs"] = refs
    f = next(f for f in build(raw)["analysis"]["findings"] if "no longer exist" in f["title"])
    assert len(f["detail"]) <= 600 and f["detail"].endswith("more") and f["title"].startswith("40 ")


# ---- backups ----
def test_failed_backup_lookup_is_not_no_backups():
    a = analyze({"states": [], "backup_info": None})
    assert [f["title"] for f in a["findings"]] == ["Couldn't check your backups"] and a["score"] == 100
    assert "backup" not in a["kinds"] and all("scored" not in f for f in a["findings"])
    assert analyze({"states": [], "backup_info": {}})["findings"][0]["severity"] == "critical"


# ---- since last check ----
@pytest.fixture
def hist(tmp_path, monkeypatch):
    monkeypatch.setenv("HISTORY_STATE", str(tmp_path / "d" / "history.json"))
    return tmp_path / "d" / "history.json"


def e(score, findings, kinds=("integration", "unavailable", "backup")):
    return {"at": "2026-12-22T00:00:00+00:00", "score": score, "findings": findings, "kinds": list(kinds)}


def test_fixed_new_and_changed(hist):
    assert H.record(e(80, {"integration:1": "Roku down", "unavailable:2": "23 from Hue", "log:x": "spam"})) is None
    d = H.record(e(85, {"unavailable:2": "4 from Hue", "backup:old": "Old backup"}))
    assert (d["score_before"], d["score"]) == (80, 85)
    assert d["fixed"] == ["Roku down"] and d["new"] == ["Old backup"] and d["changed"] == [{"before": "23 from Hue", "after": "4 from Hue"}]


def test_a_failed_lookup_is_not_a_fix(hist):
    H.record(e(80, {"backup:old": "Old backup"}))
    assert H.record(e(86, {}, ["integration"]))["fixed"] == []
    d = H.record(e(80, {"backup:old": "Old backup"}))          # still there: neither new nor fixed
    assert d["new"] == [] and d["fixed"] == []


def test_a_new_kind_of_check_is_not_a_new_problem(hist):
    H.record(e(80, {}))
    d = H.record(e(77, {"refs_logic": "2 broken"}, ["integration", "refs_logic"]))
    assert d["new"] == [] and d["first_look"] == ["2 broken"]


def test_history_is_capped_and_survives_a_broken_file(hist):
    hist.parent.mkdir()
    hist.write_text("{not json")
    for n in range(H.KEEP + 5):
        H.record(e(n, {}))
    assert len(H.load()) == H.KEEP


# ---- through a (fake) Home Assistant ----
def test_end_to_end(monkeypatch, hist):
    ha = FakeHA()
    ha.start()
    try:
        for k, v in ha.env().items():
            monkeypatch.setitem(os.environ, k, v)
        ha.s["states"]["automation.off"] = {"state": "off"}
        ha.s["loaded"] = {"automation.uses_light": {"actions": [{"action": "light.turn_on", "target": {"entity_id": "light.renamed_away"}}]},
                          "automation.off": {"entity_id": "light.also_gone"}}
        from healthcheck.collect import collect
        payload, entry = build_local(collect())
        titles = [f["title"] for f in payload["analysis"]["findings"]]
        assert "1 automation or script uses something that no longer exists" in titles
        assert "also_gone" not in json.dumps(payload)
        H.record(entry)
        ha.s["loaded"]["automation.uses_light"]["actions"][0]["target"]["entity_id"] = "light.ok"
        d = H.record(build_local(collect())[1])
        assert d["fixed"] == ["1 automation or script uses something that no longer exists"] and d["score"] > d["score_before"]
        ha.s["fail_next"] = "backup/info"
        d = H.record(build_local(collect())[1])
        assert d["fixed"] == [] and d["new"] == []
        from healthcheck import agent_tools as T
        ha.s["loaded"]["automation.uses_light"]["entity_id"] = "light.gone_again"
        assert "light.gone_again" in json.dumps(T.t_overview(T.HA(), {}))
    finally:
        ha.stop()
