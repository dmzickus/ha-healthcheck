"""Client-safety guardrails: version gate, references for disables, kill switch, daily cap."""
import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

import yaml

os.environ.setdefault("CARETAKER_STATE", tempfile.mktemp(suffix=".json"))
from healthcheck import caretaker as ct  # noqa: E402
from tests.test_caretaker import NOW, OLD, raw  # noqa: E402

SEEN = {"light.dead1": OLD, "light.dead2": OLD}


class Base(unittest.TestCase):
    def setUp(self):
        ct.STATE_FILE = Path(tempfile.mktemp(suffix=".json"))
        p = mock.patch.object(ct, "_now", return_value=NOW)
        p.start()
        self.addCleanup(p.stop)

    def checked(self, policy=None, r=None):
        ct.save({**ct.load(), "seen": SEEN})
        with mock.patch.object(ct, "api", return_value={"check_id": "c1", "policy": policy}):
            return ct.run_check("ct_x", r or raw())

    def byt(self, st):
        return {a["type"]: a for a in st["actions"]}


class VersionGate(Base):
    def test_old_unknown_or_missing_versions_get_nothing(self):
        for v in ("2024.12.5", "0.118", None, "dev", "", 2026):
            self.assertEqual(ct.plan(raw(config={"version": v}), NOW, SEEN), [], v)
        self.assertEqual(ct.plan(raw(config=None), NOW, SEEN), [])
        self.assertTrue(ct.plan(raw(config={"version": "2025.1.0"}), NOW, SEEN))
        self.assertTrue(ct.plan(raw(config={"version": "2026.12.0b3"}), NOW, SEEN))

    def test_version_matches_config_yaml(self):
        cfg = yaml.safe_load((Path(__file__).parent.parent / "config.yaml").read_text())
        self.assertEqual(cfg["version"], ct.VERSION)


class References(Base):
    def test_dead_entity_used_somewhere_is_not_disabled(self):
        r = raw(references={"light.dead1": ["automation"]}, _live=True)
        a = self.byt({"actions": ct.plan(r, NOW, SEEN)})["disable_dead_entities"]
        self.assertEqual(a["target"]["entity_ids"], ["light.dead2"])

    def test_live_without_reference_check_disables_nothing(self):
        acts = {a["type"] for a in ct.plan(raw(_live=True), NOW, SEEN)}
        self.assertNotIn("disable_dead_entities", acts)
        self.assertNotIn("remove_orphans", acts)

    def test_candidates_cover_removals_and_disables(self):
        self.assertEqual(ct.candidates(raw(_live=True), SEEN), ["light.dead1", "light.dead2", "sensor.ghost"])

    def test_blast_radius(self):
        r = raw()
        r["entity_registry"] += [{"entity_id": f"sensor.g{i}", "config_entry_id": "gone"} for i in range(100)]
        a = self.byt({"actions": ct.plan(r, NOW, SEEN)})["remove_orphans"]
        self.assertEqual(len(a["target"]["entity_ids"]), ct.MAX_PER_ACTION)
        self.assertLessEqual(ct.MAX_PER_ACTION, 25)


class KillSwitch(Base):
    def test_pause_blocks_email_and_sidebar(self):
        st = self.checked(policy={"paused": True, "reason": "Bug found, fixing"})
        with mock.patch.object(ct, "execute") as ex, mock.patch.object(ct, "api") as api:
            for src in ("email", "sidebar"):
                res = ct.apply([a["id"] for a in st["actions"]], "ct_x", src, raw())
                self.assertTrue(all(r["error"] == "Bug found, fixing" for r in res))
            ex.assert_not_called()
            api.assert_not_called()  # deferred results aren't reported as failures

    def test_disabled_type_only_blocks_that_type(self):
        st = self.checked(policy={"disabled_types": ["remove_orphans"]})
        with mock.patch.object(ct, "execute", return_value={"ok": True, "changed": 1}) as ex, mock.patch.object(ct, "api"):
            res = {r["id"]: r for r in ct.apply([a["id"] for a in st["actions"]], "ct_x", "sidebar", raw())}
        types = {a["id"]: a["type"] for a in st["actions"]}
        for aid, r in res.items():
            self.assertEqual(r["ok"], types[aid] != "remove_orphans", types[aid])
        self.assertEqual(ex.call_count, len(st["actions"]) - 1)

    def test_min_version(self):
        # Relative to the running version, so a version bump doesn't silently weaken the test.
        a, b, c = (int(x) for x in ct.VERSION.split("."))
        for mv, blocked in ((f"{a}.{b}.{c + 1}", True), (f"{a}.{b + 1}", True), ("9.0", True),
                            (ct.VERSION, False), (f"{a}.{b}", False), ("0.3.9", False)):
            self.assertEqual(bool(ct.blocked({"type": "create_backup"}, {"min_version": mv})), blocked, mv)

    def test_policy_from_poll_is_stored_and_sanitized(self):
        st = self.checked()
        evil = {"paused": "yes", "disabled_types": ["x", 5, {"a": 1}] + ["t"] * 50, "min_version": "9" * 100, "extra": "ignored",
                "actions": [{"id": "000000000000", "type": "remove_orphans"}]}
        def api(path, key, body=None):
            if path.startswith("/api/caretaker/approved"):
                return {"approved": [], "policy": evil}
            return {"check_id": "c1"}
        with mock.patch.object(ct, "api", side_effect=api), mock.patch.object(ct.time, "sleep", side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                ct.loop("ct_x")
        p = ct.load()["policy"]
        self.assertEqual(p["paused"], True)
        self.assertEqual(p["disabled_types"], ["x"] + ["t"] * 9)
        self.assertLessEqual(len(p["min_version"]), 20)
        self.assertNotIn("extra", p)
        self.assertEqual([a["id"] for a in ct.load()["actions"]], [a["id"] for a in st["actions"]], "policy can't add actions")

    def test_policy_survives_server_outage(self):
        self.checked(policy={"paused": True})
        with mock.patch.object(ct, "api", side_effect=OSError("down")):
            st = ct.run_check("ct_x", raw())
        self.assertTrue(st["policy"]["paused"])


class DailyCap(Base):
    def test_email_approvals_capped_sidebar_not(self):
        st = ct.load()
        st["log"] = [{"at": (NOW - timedelta(hours=h)).isoformat(), "by": "email", "ok": True, "changed": 1} for h in range(ct.MAX_REMOTE_PER_DAY)]
        st["log"].append({"at": (NOW - timedelta(hours=30)).isoformat(), "by": "email", "ok": True, "changed": 1})
        ct.save(st)
        st = self.checked()
        ids = [a["id"] for a in st["actions"]]
        with mock.patch.object(ct, "execute", return_value={"ok": True, "changed": 1}) as ex, mock.patch.object(ct, "api"):
            res = ct.apply(ids, "ct_x", "email", raw())
            self.assertTrue(all("daily limit" in r["error"] for r in res))
            ex.assert_not_called()
            ct.apply(ids[:1], "ct_x", "sidebar", raw())
            self.assertEqual(ex.call_count, 1)


if __name__ == "__main__":
    unittest.main()


class PeopleNames(unittest.TestCase):
    def test_household_names_never_leave(self):
        from healthcheck import redact
        redact.people_from_states([
            {"entity_id": "person.dzickus", "attributes": {"friendly_name": "Dylan"}},
            {"entity_id": "person.cole", "attributes": {"friendly_name": "Cole"}},
        ])
        out = redact.scrub(["Cole’s TV", "binary_sensor.dylan_s_echo", "humidifier.coles_fan",
                            "device from dzickus", "Dylan's Provence", "Coleman lantern"])
        joined = " ".join(out).lower()
        for name in ("dylan", "dzickus", "cole’s", "coles", "cole_"):
            self.assertNotIn(name, joined)
        self.assertIn("coleman", joined)  # only whole names, not words that start with one
        redact.people_from_states([])
