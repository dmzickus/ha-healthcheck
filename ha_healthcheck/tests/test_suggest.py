"""Ideas for your setup, and known problems: what they suggest, what they leave alone, what they refuse to trust."""
import copy
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone

import pytest
import yaml
from hypothesis import HealthCheck, given, settings, strategies as st

from healthcheck import known_bugs as K
from healthcheck import suggest as S
from tests.fake_ha import FakeHA

T0 = datetime(2026, 12, 10, 22, 0, tzinfo=timezone.utc)


def home(ents, configs=None, dashboards=None, history=None, **x):
    """ents: {entity_id: (state, device_class, area, extra attributes)}"""
    d = {"states": [], "registry": [], "devices": [], "areas": [{"area_id": "kit", "name": "Kitchen"}, {"area_id": "bed", "name": "Bedroom"}],
         "entries": [], "services": {}, "configs": configs or {}, "dashboards": dashboards or {}, "history": history or [], "tz": "UTC", **x}
    for e, (state, dc, area, *more) in ents.items():
        d["states"].append({"entity_id": e, "state": state, "attributes": {"device_class": dc, "friendly_name": e.split(".")[1], **(more[0] if more else {})}})
        d["registry"].append({"entity_id": e, "id": "r" + e, "device_id": hashlib.md5(e.encode()).hexdigest(), "area_id": area, "platform": "zha"})
    return d


def kinds(d, dismissed=()):
    return [i["kind"] for i in S.ideas(d, dismissed)["ideas"]]


LIGHTS = {"light.a": ("off", None, "kit"), "light.b": ("off", None, "kit")}
GROUP = {"light.all": ("off", None, None, {"entity_id": ["light.a", "light.b"]})}


def test_light_group_only_when_there_is_none():
    assert kinds(home(LIGHTS)) == ["group"]
    assert kinds(home({**LIGHTS, **GROUP})) == []


def test_motion_lights_and_everything_that_counts_as_covered():
    e = {**LIGHTS, **GROUP, "binary_sensor.m": ("off", "motion", "kit")}
    i = S.ideas(home(e))["ideas"]
    assert [x["kind"] for x in i] == ["motion"]
    cfg = yaml.safe_load(i[0]["yaml"])
    assert cfg["triggers"][0]["entity_id"] == ["binary_sensor.m"] and cfg["mode"] == "restart"
    assert cfg["actions"][0]["target"]["entity_id"] == ["light.a", "light.b"]
    for used in ({"triggers": [{"entity_id": "binary_sensor.m"}]}, {"triggers": [{"device_id": hashlib.md5(b"binary_sensor.m").hexdigest()}]},
                 {"triggers": [{"trigger": "motion.detected", "target": {"area_id": "kit"}}]},
                 {"triggers": [{"trigger": "motion.detected", "target": {"label_id": "x"}}]},
                 {"triggers": [{"type": "motion", "entity_id": "rbinary_sensor.m"}, {"c": "{{ is_state('binary_sensor.m','on') }}"}]}):
        assert kinds(home(e, {"automation.x": used})) == [], used


def test_alarms_come_first_and_offline_or_hidden_things_never_appear():
    e = {**LIGHTS, "binary_sensor.leak": ("off", "moisture", "kit"), "binary_sensor.dead": ("unavailable", "smoke", "kit")}
    d = home(e)
    assert kinds(d) == ["alarm", "group"]
    d["registry"][0]["hidden_by"] = "user"
    assert kinds(d) == ["alarm"]


def test_lights_hidden_behind_their_group_still_count():
    d = home({**LIGHTS, **GROUP, "binary_sensor.m": ("off", "motion", "kit")})
    for r in d["registry"][:2]:
        r["hidden_by"] = "integration"
    i = S.ideas(d)["ideas"]
    assert [x["kind"] for x in i] == ["motion"] and "light.a" in i[0]["yaml"] and "light.b" in i[0]["yaml"]


def test_humidifier_night_light_is_not_a_room_light():
    d = home({**LIGHTS, "humidifier.h": ("on", None, "kit")})
    d["registry"][0]["device_id"] = d["registry"][2]["device_id"]
    assert kinds(d) == []


def test_batteries_doors_and_leaving():
    bats = {f"sensor.b{n}": (str(n * 10), "battery", None) for n in range(1, 5)}
    assert kinds(home(bats)) == ["battery"]
    assert kinds(home(bats, {"automation.x": {"alias": "Battery nag"}})) == []
    assert kinds(home({"binary_sensor.d": ("off", "door", "kit")})) == ["open"]
    away = {**LIGHTS, **GROUP, "person.p": ("home", None, None, {"source": "device_tracker.p"}), "person.q": ("unknown", None, None)}
    i = S.ideas(home(away))["ideas"][0]
    assert i["kind"] == "away" and "Careful: q has no phone" in i["why"]
    assert kinds(home(away, {"automation.x": {"triggers": [{"zone": "zone.home", "entity_id": "person.p"}]}})) == []


def test_node_red_users_are_not_told_what_is_missing():
    d = home({"binary_sensor.leak": ("off", "moisture", "kit"), **LIGHTS}, entries=[{"domain": "nodered"}])
    r = S.ideas(d)
    assert [i["kind"] for i in r["ideas"]] == ["group"] and r["elsewhere"]


def flips(e, days, at, on_minutes=60, wobble=0):
    rows = [{"entity_id": e, "state": "off", "last_changed": T0.isoformat()}]
    for n in range(days):
        t = T0 + timedelta(days=n, minutes=at + (n % 3) * wobble)
        rows += [{"state": "on", "last_changed": t.isoformat()}, {"state": "off", "last_changed": (t + timedelta(minutes=on_minutes)).isoformat()}]
    return rows


PAIR = {"switch.fan": ("off", None, "kit"), "switch.tv": ("off", None, "bed")}


def test_switched_off_together():
    h = [flips("switch.fan", 7, 0, 60), flips("switch.tv", 7, 30, 30)]
    i = [x for x in S.ideas(home(PAIR, history=h))["ideas"] if x["kind"] == "together"]
    assert len(i) == 1 and yaml.safe_load(i[0]["yaml"])["sequence"][0]["target"]["entity_id"] == ["switch.fan", "switch.tv"]
    done = {"script.x": {"sequence": [{"target": {"entity_id": ["switch.fan", "switch.tv"]}}]}}
    assert "together" not in kinds(home(PAIR, done, history=h))
    assert "together" not in kinds(home(PAIR, history=[flips("switch.fan", 7, 0, 60), flips("switch.tv", 7, 0, 90)]))
    assert "together" not in kinds(home(PAIR, history=[flips("switch.fan", 4, 0, 60), flips("switch.tv", 4, 30, 30)]))


def test_coming_back_from_offline_is_not_a_habit():
    rows = [{"entity_id": "switch.fan", "state": "unavailable", "last_changed": T0.isoformat()}]
    for n in range(9):
        rows += [{"state": s, "last_changed": (T0 + timedelta(days=n)).isoformat()} for s in ("on", "unavailable")]
    assert kinds(home(PAIR, history=[rows])) == []


def test_same_time_most_days():
    i = [x for x in S.ideas(home(PAIR, history=[flips("switch.fan", 8, 42, wobble=5)]))["ideas"] if x["kind"] == "routine"]
    assert len(i) == 1 and "10:45 pm" in i[0]["title"] and yaml.safe_load(i[0]["yaml"])["triggers"][0]["at"] == "22:45:00"
    assert kinds(home(PAIR, {"automation.x": {"entity_id": "switch.fan"}}, history=[flips("switch.fan", 8, 42)])) == []
    assert kinds(home(PAIR, history=[flips("switch.fan", 8, 42, wobble=40)])) == []


def test_combining_sensors():
    t = {"sensor.t1": ("20.1", "temperature", "kit"), "sensor.t2": ("21", "temperature", "kit"), "sensor.t3": ("19", "temperature", "bed")}
    i = S.ideas(home(t))["ideas"]
    assert [x["kind"] for x in i] == ["combine"] and "sensor.t3" not in i[0]["how"]
    d = home({**t, "sensor.avg": ("20", "temperature", None)})
    d["registry"][-1]["platform"] = "min_max"
    assert kinds(d) == []


def test_room_layout():
    e = {**LIGHTS, **GROUP, "sensor.t": ("20", "temperature", "kit"), "switch.x": ("on", None, "kit")}
    dash = {"home": {"views": [{"cards": [{"entity": "switch.elsewhere"}]}]}}
    i = S.ideas(home(e, dashboards=dash))["ideas"]
    assert [x["kind"] for x in i] == ["layout"]
    cards = yaml.safe_load(i[0]["yaml"])["cards"]
    assert cards[0] == {"type": "heading", "heading": "Kitchen"} and [c["entity"] for c in cards[1:]] == ["light.a", "light.b", "switch.x", "sensor.t"]
    assert kinds(home(e, dashboards={"home": {"views": [{"cards": [{"entity": "light.all"}]}]}})) == []
    assert kinds(home(e, dashboards={"home": {"strategy": {"type": "x"}}})) == []      # automatic dashboards show it already


def test_not_for_me(tmp_path):
    p = tmp_path / "s" / "suggest.json"
    i = S.ideas(home(LIGHTS))["ideas"][0]
    S.dismiss(i["id"], p)
    r = S.ideas(home(LIGHTS), S.load_dismissed(p))
    assert r["ideas"] == [] and r["hidden"] == 1
    S.dismiss(None, p)
    assert S.load_dismissed(p) == []
    with pytest.raises(ValueError):
        S.dismiss("../../x", p)


junk = st.recursive(st.none() | st.booleans() | st.integers() | st.text(max_size=8), lambda c: st.lists(c, max_size=3) | st.dictionaries(
    st.sampled_from(["entity_id", "device_id", "state", "last_changed", "area_id", "views", "attributes"]), c, max_size=3), max_leaves=12)


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(junk, junk, junk)
def test_junk_never_crashes(cfg, hist, dash):
    S.ideas(home({**LIGHTS, **PAIR}, {"automation.x": cfg}, {"d": dash}, hist if isinstance(hist, list) else []))


# ---- known problems ----
def bugs(**doms):
    return K.clean({"versions": {"2026.12": {d: {"open": [{"n": 7, "title": "<b>Broken</b>", "version": "2026.12.1", "regression": True}], "total": t, "regressions": r}
                                             for d, (t, r) in doms.items()}}})


ENTRIES = [{"domain": "zha", "state": "loaded"}, {"domain": "heos", "state": "setup_retry"}, {"domain": "old", "state": "loaded", "disabled_by": "user"}]


def test_match_puts_failing_first_and_advises_only_when_an_update_waits():
    b = bugs(zha=(9, 4), heos=(1, 0), old=(5, 5), hue=(9, 9))
    r = K.match(b, "2026.12.1", None, ENTRIES)
    assert [x["domain"] for x in r["rows"]] == ["heos", "zha"] and r["advice"] is None and r["version"] == "2026.12"
    assert "4 saying it worked before an update" in r["rows"][1]["text"]
    r = K.match(b, "2026.11.3", "2026.12.2", ENTRIES)
    assert r["waiting"] and "zha" in r["advice"] and "heos" not in r["advice"]
    assert "error" in K.match(b, "2027.1.0", None, ENTRIES)


def test_links_are_built_from_the_number_and_bad_shapes_are_dropped():
    assert K.match(bugs(zha=(1, 1)), "2026.12.1", None, ENTRIES)["rows"][0]["reports"][0]["url"] == "https://github.com/home-assistant/core/issues/7"
    b = K.clean({"versions": {"2026.12": {"zha": {"open": [{"n": "7/x", "title": "x"}, {"n": True}], "total": -4}, "../x": {}}, "evil": {}}})
    assert b["versions"] == {"2026.12": {"zha": {"open": [], "total": 0, "regressions": 0, "closed": 0}}}
    assert K.clean([]) is None and K.clean({"versions": []}) is None


# ---- through a (fake) Home Assistant ----
def test_end_to_end(monkeypatch, tmp_path):
    ha = FakeHA()
    ha.start()
    try:
        for k, v in ha.env().items():
            monkeypatch.setitem(os.environ, k, v)
        monkeypatch.setattr(S, "DISMISSED", tmp_path / "s.json")
        from healthcheck import agent_tools as T
        ha.s["areas"] = [{"area_id": "kit", "name": "Kitchen"}]
        ha.s["states"]["binary_sensor.leak"] = {"state": "off", "attributes": {"device_class": "moisture", "friendly_name": "Sink"}}
        ha.s["states"]["automation.off_one"] = {"state": "off"}
        before = copy.deepcopy(ha.s["log"])
        assert [i["kind"] for i in S.check(T.HA())["ideas"]] == ["alarm"]
        ha.s["loaded"] = {"automation.off_one": {"triggers": [{"entity_id": "binary_sensor.leak"}]}}
        assert S.check(T.HA())["ideas"] == []            # they made one and switched it off: don't nag
        monkeypatch.setattr(K, "fetch", lambda: bugs(zha=(9, 4), roku=(1, 0)))
        assert [r["domain"] for r in K.check(T.HA())["rows"]] == ["roku", "zha"]
        got = T._reports(T.HA())                          # what the AI may see: counts, never strangers' text
        assert got["reports_since_release"]["integrations"][1]["regressions"] == 4 and "Broken" not in json.dumps(got)
        assert ha.s["log"] == before                      # read-only
    finally:
        ha.stop()
