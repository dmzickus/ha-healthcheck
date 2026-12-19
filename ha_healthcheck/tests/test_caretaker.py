import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

os.environ["CARETAKER_STATE"] = tempfile.mktemp(suffix=".json")
from healthcheck import caretaker as ct  # noqa: E402

NOW = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
OLD = (NOW - timedelta(days=30)).isoformat()
NEW = (NOW - timedelta(days=2)).isoformat()


def raw(**over):
    d = {
        "config": {"version": "2026.12.3"},
        "config_entries": [
            {"entry_id": "e_ok", "domain": "zha", "title": "Zigbee", "state": "loaded"},
            {"entry_id": "e_retry", "domain": "roku", "title": "Living Room Roku", "state": "setup_retry"},
        ],
        "entity_registry": [
            {"entity_id": "light.dead1", "config_entry_id": "e_ok"},
            {"entity_id": "light.dead2", "config_entry_id": "e_ok"},
            {"entity_id": "light.flaky", "config_entry_id": "e_ok"},
            {"entity_id": "light.off_already", "config_entry_id": "e_ok", "disabled_by": "user"},
            {"entity_id": "sensor.ghost", "config_entry_id": "e_gone"},
            {"entity_id": "light.fine", "config_entry_id": "e_ok"},
        ],
        "states": [
            {"entity_id": "light.dead1", "state": "unavailable", "last_changed": OLD},
            {"entity_id": "light.dead2", "state": "unavailable", "last_changed": OLD},
            {"entity_id": "light.flaky", "state": "unavailable", "last_changed": NEW},
            {"entity_id": "light.fine", "state": "on", "last_changed": OLD},
        ],
        "backup_info": {"last_completed_automatic_backup": (NOW - timedelta(days=10)).isoformat(), "backups": []},
        "repairs": [], "notifications": [], "system_log": [],
    }
    d.update(over)
    return d


class Plan(unittest.TestCase):
    def test_plan_types(self):
        acts = {a["type"]: a for a in ct.plan(raw(), NOW)}
        self.assertEqual(set(acts), set(ct.TYPES))
        self.assertEqual(acts["remove_orphans"]["target"]["entity_ids"], ["sensor.ghost"])
        self.assertEqual(acts["disable_dead_entities"]["target"]["entity_ids"], ["light.dead1", "light.dead2"])
        self.assertEqual(acts["reload_integration"]["target"]["entry_id"], "e_retry")

    def test_healthy_install_plans_nothing(self):
        r = raw(config_entries=[raw()["config_entries"][0]], entity_registry=[{"entity_id": "light.fine", "config_entry_id": "e_ok"}],
                backup_info={"last_completed_automatic_backup": NEW})
        self.assertEqual(ct.plan(r, NOW), [])

    def test_not_provided_entities_are_orphans_unless_integration_retrying(self):
        r = raw()
        r["entity_registry"] += [{"entity_id": "switch.np", "config_entry_id": "e_ok"}, {"entity_id": "switch.retrying", "config_entry_id": "e_retry"}]
        r["states"] += [{"entity_id": "switch.np", "state": "unavailable", "attributes": {"restored": True}, "last_changed": OLD},
                        {"entity_id": "switch.retrying", "state": "unavailable", "attributes": {"restored": True}, "last_changed": OLD}]
        acts = {a["type"]: a for a in ct.plan(r, NOW)}
        self.assertEqual(acts["remove_orphans"]["target"]["entity_ids"], ["sensor.ghost", "switch.np"])
        self.assertNotIn("switch.np", acts["disable_dead_entities"]["target"]["entity_ids"])

    def test_removals_skip_referenced_and_noisy_integrations(self):
        r = raw()
        r["entity_registry"] += [{"entity_id": "switch.used", "config_entry_id": "e_ok"}, {"entity_id": "switch.alexa", "config_entry_id": "e_alexa"}]
        r["config_entries"].append({"entry_id": "e_alexa", "domain": "alexa_devices", "title": "Alexa", "state": "loaded"})
        r["states"] += [{"entity_id": e, "state": "unavailable", "attributes": {"restored": True}} for e in ("switch.used", "switch.alexa")]
        r["references"] = {"switch.used": ["script"]}
        r["system_log"] = [{"name": "aioamazondevices", "source": ["components/alexa_devices/coordinator.py", 220], "count": 2341}]
        a = next(a for a in ct.plan(r, NOW) if a["type"] == "remove_orphans")
        self.assertEqual(a["target"]["entity_ids"], ["sensor.ghost"])
        self.assertIn("Kept 2", a["why"])
        self.assertEqual(sorted(ct.orphan_candidates(r)), ["sensor.ghost", "switch.alexa", "switch.used"])

    def test_live_run_without_reference_check_removes_nothing(self):
        r = raw(_live=True)
        self.assertNotIn("remove_orphans", {a["type"] for a in ct.plan(r, NOW)})

    def test_seen_map_beats_reset_last_changed(self):
        # After a restart every last_changed is fresh; Caretaker's own first-seen times still count.
        r = raw()
        for s in r["states"]:
            s["last_changed"] = NEW
        self.assertNotIn("disable_dead_entities", {a["type"] for a in ct.plan(r, NOW)})
        seen = {"light.dead1": OLD, "light.flaky": NEW}
        acts = {a["type"]: a for a in ct.plan(r, NOW, seen)}
        self.assertEqual(acts["disable_dead_entities"]["target"]["entity_ids"], ["light.dead1"])

    def test_ids_stable_and_public_hides_targets(self):
        a1, a2 = ct.plan(raw(), NOW), ct.plan(raw(), NOW)
        self.assertEqual([a["id"] for a in a1], [a["id"] for a in a2])
        for a in a1:
            p = ct.public(a)
            self.assertNotIn("target", p)
            self.assertNotIn("e_retry", json.dumps(p))


class Execute(unittest.TestCase):
    def setUp(self):
        self.calls, self.posts = [], []
        self.ws = lambda c: self.calls.append(c)
        self.post = lambda p, b=None: self.posts.append(p)

    def run_type(self, t, r=None):
        a = next(a for a in ct.plan(raw(), NOW) if a["type"] == t)
        with mock.patch.object(ct, "_now", return_value=NOW):
            return ct.execute(a, r or raw(), self.ws, self.post)

    def test_disable_is_reversible(self):
        res = self.run_type("disable_dead_entities")
        self.assertTrue(res["ok"])
        self.assertEqual([c["disabled_by"] for c in self.calls], ["user", "user"])
        ct.undo(res["undo"], self.ws)
        self.assertIsNone(self.calls[-1]["disabled_by"])

    def test_recheck_skips_entities_that_recovered(self):
        r = raw()
        r["states"][0] = {"entity_id": "light.dead1", "state": "on", "last_changed": NEW}
        res = self.run_type("disable_dead_entities", r)
        self.assertEqual(res["changed"], 1)
        self.assertEqual(self.calls[0]["entity_id"], "light.dead2")

    def test_recheck_refuses_when_fixed(self):
        r = raw(config_entries=[{"entry_id": "e_ok", "domain": "zha", "title": "Zigbee", "state": "loaded"},
                                {"entry_id": "e_retry", "domain": "roku", "title": "Living Room Roku", "state": "loaded"}])
        res = self.run_type("reload_integration", r)
        self.assertFalse(res["ok"])
        self.assertEqual(self.posts, [])

    def test_reload_and_backup_and_orphans(self):
        self.assertTrue(self.run_type("reload_integration")["ok"])
        self.assertEqual(self.posts, ["/api/config/config_entries/entry/e_retry/reload"])
        self.assertTrue(self.run_type("create_backup")["ok"])
        self.assertTrue(self.run_type("remove_orphans")["ok"])
        self.assertEqual(self.calls[-1], {"type": "config/entity_registry/remove", "entity_id": "sensor.ghost"})


class ApplyOnlyOwnActions(unittest.TestCase):
    def test_server_cannot_inject(self):
        Path(os.environ["CARETAKER_STATE"]).unlink(missing_ok=True)
        with mock.patch.object(ct, "_now", return_value=NOW), mock.patch.object(ct, "api") as api, mock.patch.object(ct, "execute", return_value={"ok": True, "changed": 1}) as ex:
            api.return_value = {"check_id": "c1"}
            st = ct.run_check("key", raw())
            ids = [a["id"] for a in st["actions"]]
            res = ct.apply(["deadbeef0000", ids[0]], "key", "email", raw())
        self.assertEqual([r["id"] for r in res], [ids[0]])
        self.assertEqual(ex.call_count, 1)
        sent = api.call_args_list[0].args[2]
        self.assertTrue(all("target" not in a for a in sent["actions"]))
        self.assertEqual(api.call_args_list[-1].args[0], "/api/caretaker/result")


class References(unittest.TestCase):
    def test_related_and_dashboards(self):
        from healthcheck import collect as c
        calls = []
        async def fake(url, token, cmds):
            calls.append(cmds)
            if cmds[0]["type"] == "search/related":
                return [{"script": ["script.x"]}, {}, {}, [{"url_path": "dash-a"}]]
            return [{"views": [{"cards": [{"entity": "light.b"}, {"entity": "light.c_extra"}]}]}, None]
        with mock.patch.object(c, "_ws_many", fake), mock.patch.object(c, "connection", return_value=("b", "w", "t")):
            refs = c.references(["light.a", "light.b", "light.c"])
        self.assertEqual(refs, {"light.a": ["script"], "light.b": ["dashboard"]})
        self.assertEqual([x.get("url_path") for x in calls[1]], [None, "dash-a"])


if __name__ == "__main__":
    unittest.main()
