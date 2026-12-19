"""C. Real network round trips against a fake Home Assistant."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.fake_ha import FakeHA, ago

os.environ.setdefault("CARETAKER_STATE", tempfile.mktemp(suffix=".json"))
from healthcheck import caretaker as ct, collect as c  # noqa: E402


class FakeHATest(unittest.TestCase):
    def setUp(self):
        self.ha = FakeHA()
        self.ha.start()
        self.env = mock.patch.dict(os.environ, {**self.ha.env(), "SUPERVISOR_TOKEN": ""})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.ha.stop)
        ct.STATE_FILE = Path(tempfile.mktemp(suffix=".json"))
        mock.patch.object(c, "_supervisor_token", return_value=None).start()
        self.addCleanup(mock.patch.stopall)

    def plan_types(self, st):
        return {a["type"]: a for a in st["actions"]}

    def test_collect_all_sections(self):
        raw = c.collect()
        for k in ("config", "states", "config_entries", "entity_registry", "repairs", "notifications", "system_log", "backup_info"):
            self.assertIsNotNone(raw.get(k), k)
        self.assertEqual(len(raw["entity_registry"]), 9)

    def test_bad_token(self):
        with mock.patch.dict(os.environ, {"HA_TOKEN": "wrong"}):
            with self.assertRaises(Exception) as cm:
                c.collect()
            self.assertIn("401", str(cm.exception))
            with self.assertRaises(RuntimeError) as cm:
                c.ws_command({"type": "backup/info"})
            self.assertIn("rejected", str(cm.exception))

    def test_references_real_protocol(self):
        refs = c.references(["light.gone_unused", "light.gone_used_by_script", "light.gone_on_dashboard", "light.ok"])
        self.assertEqual(refs, {"light.gone_used_by_script": ["script"], "light.gone_on_dashboard": ["dashboard"], "light.ok": ["dashboard"]})
        self.assertNotIn("light.gone_unused", refs, "lookalike light.gone_unused_lookalike_2 must not count")

    def test_full_check_then_apply_really_changes_ha(self):
        st = ct.run_check(None)
        acts = self.plan_types(st)
        # removal candidates: script/dashboard users kept, Alexa kept (logging), Roku kept (retrying)
        self.assertEqual(sorted(acts["remove_orphans"]["target"]["entity_ids"]), ["light.gone_unused", "sensor.orphan"])
        self.assertIn("Kept 3", acts["remove_orphans"]["why"])
        self.assertEqual(acts["reload_integration"]["target"]["entry_id"], "e_roku")
        self.assertNotIn("disable_dead_entities", acts, "nothing is dead on the first check")
        self.assertNotIn("create_backup", acts)

        res = ct.apply([acts["remove_orphans"]["id"], acts["reload_integration"]["id"]], None, "sidebar")
        self.assertTrue(all(r["ok"] for r in res), res)
        self.assertEqual(self.ha.s["log"], [("remove", "light.gone_unused"), ("remove", "sensor.orphan"), ("reload", "e_roku")])
        ids = {r["entity_id"] for r in self.ha.s["registry"]}
        self.assertNotIn("light.gone_unused", ids)
        self.assertIn("light.gone_used_by_script", ids)
        self.assertEqual(ct.load()["actions"], [], "applied actions leave the plan")

    def test_dead_after_14_days_disable_and_undo(self):
        ct.save({**ct.load(), "seen": {"light.dead1": ago(20), "light.dead2": ago(3)}})
        st = ct.run_check(None)
        a = self.plan_types(st)["disable_dead_entities"]
        self.assertEqual(a["target"]["entity_ids"], ["light.dead1"])
        ct.apply([a["id"]], None, "email")
        self.assertEqual(next(r for r in self.ha.s["registry"] if r["entity_id"] == "light.dead1")["disabled_by"], "user")
        ct.undo(ct.load()["log"][-1]["undo"])
        self.assertIsNone(next(r for r in self.ha.s["registry"] if r["entity_id"] == "light.dead1")["disabled_by"])

    def test_stale_backup_then_backup_written(self):
        self.ha.s["backup"]["last_completed_automatic_backup"] = ago(10)
        a = self.plan_types(ct.run_check(None))["create_backup"]
        self.assertTrue(ct.apply([a["id"]], None, "email")[0]["ok"])
        self.assertIn(("backup", None), self.ha.s["log"])

    def test_device_recovers_between_approve_and_apply(self):
        st = ct.run_check(None)
        a = self.plan_types(st)["reload_integration"]
        self.ha.s["entries"][1]["state"] = "loaded"  # Roku came back on its own
        res = ct.apply([a["id"]], None, "email")
        self.assertFalse(res[0]["ok"])
        self.assertEqual(res[0]["error"], "no longer needed")
        self.assertNotIn(("reload", "e_roku"), self.ha.s["log"])

    def test_someone_starts_using_entity_before_apply(self):
        a = self.plan_types(ct.run_check(None))["remove_orphans"]
        self.ha.s["related"]["light.gone_unused"] = {"automation": ["automation.new"]}
        res = ct.apply([a["id"]], None, "email")
        self.assertEqual(res[0]["changed"], 1)
        self.assertNotIn(("remove", "light.gone_unused"), self.ha.s["log"])

    def test_ha_rejects_a_write_mid_batch(self):
        a = self.plan_types(ct.run_check(None))["remove_orphans"]
        orig = self.ha.handle
        n = {"i": 0}
        def flaky(msg):
            if msg.get("type") == "config/entity_registry/remove":
                n["i"] += 1
                if n["i"] == 2:
                    return False, {"code": "unknown_error", "message": "boom"}
            return orig(msg)
        self.ha.handle = flaky
        res = ct.apply([a["id"]], None, "email")
        self.assertEqual((res[0]["ok"], res[0]["changed"]), (False, 1))
        self.assertIn("boom", res[0]["error"])

    def test_ha_unreachable(self):
        self.ha.stop()
        with mock.patch.dict(os.environ, {"HA_URL": "http://127.0.0.1:1", "HA_WS_URL": "ws://127.0.0.1:1/api/websocket"}):
            with self.assertRaises(OSError):
                ct.run_check(None)


if __name__ == "__main__":
    unittest.main()
