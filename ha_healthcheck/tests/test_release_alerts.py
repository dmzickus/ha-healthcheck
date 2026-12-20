"""Release alerts: local verdicts match the Worker's exactly, one notification per release,
nothing about the setup leaves, and the message can't be turned into a phishing link."""
import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from healthcheck import radar_facts, release_alerts as ra
from healthcheck.radar_verdicts import verdicts, vkey

ROOT = Path(__file__).resolve().parents[2]
RADAR_JS = ROOT / "worker" / "src" / "radar.js"


def builtin_bundle() -> dict:
    t = (ROOT / "worker" / "src" / "radar-bundle.js").read_text()
    return json.loads(t[t.index("{"): t.rindex("}") + 1])


def fixture_section() -> dict:
    raw = json.loads((ROOT / "tests" / "fixture-radar.json").read_text())
    raw["config_dir"] = str(ROOT / raw["config_dir"])
    return radar_facts.section(raw)


# The same fixture worker/test/radar.test.mjs uses.
SMALL_BUNDLE = {"latest": "2026.12", "versions": {
    "2026.11": {"channel": "stable", "changes": [
        {"title": "Calendar and Sun", "domains": ["calendar", "sun"], "summary": "Offsets flip.", "kind": "breaking", "applies_if": ["yaml_config"]},
        {"title": "Holiday and Workday", "domains": ["holiday"], "summary": "Sweden Sundays.", "kind": "narrow", "applies_if": ["country=SE"]},
        {"title": "Entity names", "domains": [], "summary": "Longer names.", "kind": "cosmetic", "applies_if": []},
        {"title": "Hue", "domains": ["hue"], "summary": "None effect gone.", "kind": "breaking", "applies_if": []}]},
    "2026.12": {"channel": "beta", "changes": [
        {"title": "ESPHome", "domains": ["esphome"], "summary": "Timers move.", "kind": "breaking", "applies_if": ["entity_domain:assist_satellite"]},
        {"title": "Fitbit", "domains": ["fitbit"], "summary": "Removed.", "kind": "breaking", "applies_if": []}]}}}
SMALL_UR = {"facts": {"ha_version": "2026.10.4", "integrations": ["sun", "holiday", "esphome", "fitbit"], "country": "US",
                      "entity_counts": {"assist_satellite": 0}, "yaml_config": True},
            "config_checks": {"2026.11|Calendar and Sun": [{"file": "automations.yaml", "line": 12, "detail": "sun trigger with offset"}]}}


def random_case(rng: random.Random) -> dict:
    """Junk-heavy inputs: unknown facts, odd conditions, empty summaries, mixed channels."""
    conds = ["country=US", "country=SE", "install_type=os", "install_type=container", "entity_domain:light", "entity_domain:assist_satellite",
             "device_class:door", "device_class:moisture", "app:matter_hub", "app:Mosquitto broker", "multi_output_device:zha",
             "custom_integrations", "non_admin_users", "yaml_config", "unknown", "made_up", "", "a=b=c", "entity_domain", " country=us "]
    domains = ["zha", "mqtt", "sun", "hue", "light", "esphome", "recorder", "http", "tuya", "matter"]
    versions = rng.sample(["2026.1", "2026.9", "2026.10", "2026.11", "2026.12", "2027.1", "2027.2", "2027.10"], rng.randint(1, 5))
    bundle = {"latest": rng.choice(versions + ["2099.1"]), "versions": {}}
    checks = {}
    for v in versions:
        changes = []
        for i in range(rng.randint(0, 8)):
            title = f"Change {v} {i}"
            changes.append({
                "title": title, "domains": rng.sample(domains, rng.randint(0, 2)),
                "summary": rng.choice(["", "Something changed.", "Entities renamed."]),
                "affects": rng.choice(["", "YAML users", "multi-gang switches"]), "action": rng.choice(["", "Update it."]),
                "kind": rng.choice(["breaking", "narrow", "cosmetic", "no_action", ""]), "no_action": rng.random() < 0.1,
                "applies_if": rng.sample(conds, rng.randint(0, 3)), "pr": rng.choice([None, "https://github.com/home-assistant/core/pull/1"]),
            })
            if rng.random() < 0.15:
                checks[f"{v}|{title}"] = rng.choice([[], [{"file": "automations.yaml", "line": rng.randint(1, 90), "detail": "x"}]])
        bundle["versions"][v] = {"channel": rng.choice(["stable", "stable", "beta"]), "changes": changes}
    pick = lambda vals: rng.choice(vals)  # noqa: E731
    facts = {
        "ha_version": pick([None, "2026.8.1", "2026.10.4", "2026.12.0b1", "2027.1.2", "junk"]),
        "integrations": pick([None, [], rng.sample(domains, rng.randint(0, 6))]),
        "install_type": pick([None, "os", "container", "supervised"]), "country": pick([None, "US", "SE", "us"]),
        "entity_counts": pick([None, {}, {"light": rng.randint(0, 3), "assist_satellite": rng.randint(0, 1)}]),
        "device_classes": pick([None, [], ["door", "temperature"]]), "multi_output_devices": pick([None, [], ["zha"]]),
        "custom_integrations": pick([None, [], ["hacs"]]), "non_admin_users": pick([None, True, False]),
        "apps": pick([None, [], ["Mosquitto broker", "Home Assistant Matter Hub"]]), "yaml_config": pick([None, True, False]),
    }
    return {"ur": {"facts": facts, "config_checks": pick([None, {}, checks])}, "bundle": bundle}


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_python_verdicts_match_worker_exactly():
    rng = random.Random(20261220)
    cases = [{"ur": SMALL_UR, "bundle": SMALL_BUNDLE}, {"ur": fixture_section(), "bundle": builtin_bundle()}]
    cases += [random_case(rng) for _ in range(400)]
    js = ("import { verdicts } from %s; import { readFileSync } from 'node:fs';"
          "const cs = JSON.parse(readFileSync(0, 'utf8'));"
          "process.stdout.write(JSON.stringify(cs.map((c) => verdicts(c.ur, c.bundle))));") % json.dumps(RADAR_JS.as_uri())
    out = subprocess.run(["node", "--input-type=module", "-e", js], input=json.dumps(cases), capture_output=True, text=True, check=True)
    want = json.loads(out.stdout)
    got = [json.loads(json.dumps(verdicts(c["ur"], c["bundle"]))) for c in cases]
    for i, (g, w) in enumerate(zip(got, want)):
        assert g == w, f"case {i} differs:\npython={json.dumps(g)[:600]}\nworker={json.dumps(w)[:600]}"
    # The fixtures exercise real verdicts, not just empty ones.
    assert {r["verdict"] for r in got[0]["rows"]} >= {"action", "clear", "cosmetic"}
    assert sum(len(g["rows"]) for g in got if g) > 500


def test_target_is_newest_stable_release_newer_than_installed():
    b = {"versions": {"2026.12": {"channel": "stable"}, "2027.1": {"channel": "stable"}, "2027.2": {"channel": "beta"}}}
    assert ra.target(b, "2026.11.3") == "2027.1"
    assert ra.target(b, "2027.1.0") is None          # up to date (beta never alerts)
    assert ra.target(b, "2027.1.0b2") is None
    assert ra.target(b, None) is None
    assert ra.target({"versions": {"2027.10": {"channel": "stable"}, "2027.9": {"channel": "stable"}}}, "2027.2") == "2027.10"


class FakeHA:
    """Records every outside call so tests can prove what leaves the machine."""
    def __init__(self, installed="2026.12.3", bundle=None, section=None):
        self.installed, self.bundle, self._section = installed, bundle, section or fixture_section()
        self.sent, self.cleared, self.fetches, self.collects = [], 0, 0, 0

    def fetch(self):
        self.fetches += 1
        return self.bundle

    def section(self):
        self.collects += 1
        return self._section

    def kw(self, tmp_path, **extra):
        return dict(fetch=self.fetch, version=lambda: self.installed, section=self.section,
                    send=lambda t, m: self.sent.append((t, m)), clear=self._clear, state_path=tmp_path / "s.json", **extra)

    def _clear(self):
        self.cleared += 1


def bundle_with(*new_versions, caretaker_open=False):
    """Built-in bundle plus fake future releases. The fixture install uses zha and roku, not fitbit."""
    b = builtin_bundle()
    for v in new_versions:
        b["versions"][v] = {"channel": "stable", "changes": [
            {"title": "Zigbee Home Automation", "domains": ["zha"], "summary": "Group entities renamed.", "affects": "",
             "action": "Update automations.", "kind": "breaking", "applies_if": [], "no_action": False, "pr": None},
            {"title": "Roku", "domains": ["roku"], "summary": "Remote moved.", "affects": "Roku remotes in scripts",
             "action": "", "kind": "breaking", "applies_if": ["unknown"], "no_action": False, "pr": None},
            {"title": "Fitbit", "domains": ["fitbit"], "summary": "Removed.", "affects": "", "action": "", "kind": "breaking",
             "applies_if": [], "no_action": False, "pr": None}]}
        b["latest"] = v
    b["caretaker_open"] = caretaker_open
    return b


def test_one_notification_per_release_then_dismissed_after_updating(tmp_path):
    ha = FakeHA(bundle=bundle_with("2027.1"))
    assert ra.check_once(**ha.kw(tmp_path, subscribed=False)) == "notified"
    title, msg = ha.sent[0]
    assert title == "Before you update to Home Assistant 2027.1"
    assert "/updates/2027.1" in msg
    assert ra.check_once(**ha.kw(tmp_path, subscribed=False)) == "already-told"
    assert len(ha.sent) == 1 and ha.collects == 1, "collects only when there's something new to say"
    ha.installed = "2027.1.0"
    assert ra.check_once(**ha.kw(tmp_path, subscribed=False)) == "up-to-date"
    assert ha.cleared == 1
    ra.check_once(**ha.kw(tmp_path, subscribed=False))
    assert ha.cleared == 1, "dismisses once"
    ha.bundle = bundle_with("2027.1", "2027.2")
    assert ra.check_once(**ha.kw(tmp_path, subscribed=False)) == "notified"
    assert ha.sent[-1][0].endswith("2027.2")


def test_failures_change_nothing_and_retry_later(tmp_path):
    ha = FakeHA(bundle=None)
    assert ra.check_once(**ha.kw(tmp_path)) == "no-data"
    ha.bundle = bundle_with("2027.1")
    def boom():
        raise OSError("HA restarting")
    with pytest.raises(OSError):
        ra.check_once(**{**ha.kw(tmp_path), "section": boom})
    assert not ha.sent and not (tmp_path / "s.json").exists()
    assert ra.check_once(**ha.kw(tmp_path)) == "notified"


def test_only_a_plain_get_of_public_data_leaves(monkeypatch, tmp_path):
    calls = []

    class Resp:
        def __init__(self, body): self.body = body
        def read(self): return self.body
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, timeout=None):
        calls.append({"url": req.full_url, "method": req.get_method(), "data": req.data, "headers": dict(req.headers)})
        return Resp(json.dumps(bundle_with("2027.1")).encode())

    monkeypatch.setattr(ra.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("SERVER_URL", "https://check.spotty-connection.fun")
    b = ra.fetch_bundle()
    assert b["latest"] == "2027.1"
    assert calls == [{"url": "https://check.spotty-connection.fun/api/radar/bundle", "method": "GET", "data": None,
                      "headers": {"User-agent": calls[0]["headers"]["User-agent"]}}]
    assert calls[0]["headers"]["User-agent"].startswith("ha-healthcheck/")


def test_message_counts_upsell_and_safety():
    r = verdicts(fixture_section(), {"latest": "2027.1", "versions": {k: v for k, v in bundle_with("2027.1")["versions"].items()}})
    acts = [x for x in r["rows"] if x["verdict"] == "action"]
    assert acts, "fixture should have something to fix"
    _, msg = ra.compose(r, subscribed=False, caretaker_open=False)
    assert "Caretaker" not in msg, "no sales pitch while Caretaker isn't for sale"
    _, msg = ra.compose(r, subscribed=False, caretaker_open=True)
    assert "/#caretaker" in msg
    _, msg = ra.compose(r, subscribed=True, caretaker_open=True)
    assert "Caretaker" not in msg, "subscribers aren't pitched, and nothing claims Caretaker covers updates"
    assert f"**Fix before updating ({len(acts)})**" in msg
    safe = {"from": "2027.1.0", "to": "2027.1", "total": 3, "rows": [], "beta": False}
    _, msg = ra.compose(safe, subscribed=False, caretaker_open=True)
    assert "Safe to update" in msg and "Caretaker" not in msg, "no pitch when there's nothing to fix"


def test_release_note_text_cannot_inject_links_or_markup():
    evil = {"version": "2027.1", "title": "Z[Wave](https://evil.example)", "verdict": "action", "findings": [],
            "summary": "Click https://evil.example/login or www.evil.example now <img src=x> **bold**", "why": "`x`"}
    r = {"from": "2026.12.1", "to": "2027.1", "total": 1, "rows": [evil], "beta": False}
    _, msg = ra.compose(r)
    assert "evil.example" not in msg
    assert "<img" not in msg and "](" not in msg
    assert "\\*\\*bold\\*\\*" in msg


def test_against_fake_home_assistant(monkeypatch, tmp_path):
    """Real REST + WebSocket round trip: collect, match locally, write one notification, dismiss after updating."""
    from tests.fake_ha import FakeHA as RealishHA
    ha = RealishHA()
    ha.start()
    for k, v in ha.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("CONFIG_DIR", str(ROOT / "tests" / "radar-config"))
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.setattr("healthcheck.collect._supervisor_token", lambda: None)
    try:
        b = bundle_with("2027.1", caretaker_open=True)
        got = ra.check_once(fetch=lambda: b, state_path=tmp_path / "s.json", subscribed=False)
        assert got == "notified"
        note = ha.s["notifications"][ra.NOTIFICATION_ID]
        assert note["title"] == "Before you update to Home Assistant 2027.1"
        assert "Zigbee Home Automation" in note["message"] and "Fitbit" not in note["message"]   # zha is installed, fitbit isn't
        assert ra.check_once(fetch=lambda: b, state_path=tmp_path / "s.json", subscribed=False) == "already-told"
        assert [x for x in ha.s["log"] if x[0].endswith("_notification")] == [("create_notification", ra.NOTIFICATION_ID)]
        ha.s["config"]["version"] = "2027.1.0"
        assert ra.check_once(fetch=lambda: b, state_path=tmp_path / "s.json", subscribed=False) == "up-to-date"
        assert ra.NOTIFICATION_ID not in ha.s["notifications"]
        writes = [x for x in ha.s["log"]]
        assert writes == [("create_notification", ra.NOTIFICATION_ID), ("dismiss_notification", ra.NOTIFICATION_ID)], \
            "release alerts never write anything else"
    finally:
        ha.stop()


def test_config_has_option_translation_and_version_bump():
    root = Path(__file__).resolve().parents[1]
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    assert cfg["options"]["release_alerts"] is True and cfg["schema"]["release_alerts"] == "bool"
    tr = yaml.safe_load((root / "translations" / "en.yaml").read_text())
    assert set(tr["configuration"]) == set(cfg["schema"])
    assert vkey(cfg["version"]) >= (0, 5)
