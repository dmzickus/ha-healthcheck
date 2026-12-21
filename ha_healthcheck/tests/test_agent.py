"""Caretaker agent against a fake Home Assistant and a scripted model."""
import json
import re
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.fake_ha import FakeHA, ago

from healthcheck import agent, agent_tools as T, collect as c  # noqa: E402
from healthcheck.tokenize import Tokenizer, household_names  # noqa: E402


class TokenizerTest(unittest.TestCase):
    def test_round_trip_and_no_leaks(self):
        states = [{"entity_id": "person.dzickus", "attributes": {"friendly_name": "Dylan"}},
                  {"entity_id": "person.cole", "attributes": {"friendly_name": "Cole"}}]
        tok = Tokenizer(household_names(states))
        src = {"e": "light.dylan_s_lamp", "t": "Cole’s TV at 192.168.1.31", "m": "mail dz@wpi.edu", "u": "http://x.local:8123/a",
               "k": "token=abc123", "latitude": 42.2}
        out = tok.out(src)
        blob = json.dumps(out).lower()
        for leak in ("dylan", "cole", "192.168", "wpi.edu", "x.local", "abc123", "42.2"):
            self.assertNotIn(leak, blob)
        back = tok.back(out)
        self.assertEqual(back["e"], "light.dylan_s_lamp")
        self.assertEqual(back["t"], "Cole’s TV at 192.168.1.31")
        self.assertNotIn("latitude", back)
        self.assertEqual(tok.unknown_tokens({"x": "<person9> <ip1>"}), ["<person9>"])
        # a fresh tokenizer from the saved map undoes the same tokens
        again = Tokenizer(mapping=tok.mapping())
        self.assertEqual(again.back(out["e"]), "light.dylan_s_lamp")


class Model:
    """Scripted stand-in for /api/agent/step. Each item is a move or a function(body)->move."""

    def __init__(self, *moves):
        self.moves, self.bodies = list(moves), []

    def __call__(self, key, body):
        self.bodies.append(json.loads(json.dumps(body)))
        m = self.moves.pop(0)
        return m(body) if callable(m) else m


class AgentTest(unittest.TestCase):
    def setUp(self):
        self.ha = FakeHA()
        self.ha.s["states"]["person.dzickus"] = {"state": "home", "attributes": {"friendly_name": "Dylan"}, "last_changed": ago(1)}
        self.ha.s["registry"].append({"entity_id": "light.dylan_s_lamp", "config_entry_id": "e_zha", "disabled_by": None})
        self.ha.s["states"]["light.dylan_s_lamp"] = {"state": "unavailable", "attributes": {"friendly_name": "Dylan's Lamp"}, "last_changed": ago(20)}
        self.ha.start()
        e = self.ha.env()
        self.client = T.HA(e["HA_URL"], e["HA_WS_URL"], e["HA_TOKEN"])
        agent.STATE_FILE = Path(tempfile.mktemp(suffix=".json"))
        mock.patch.object(c, "_supervisor_token", return_value=None).start()
        mock.patch.object(agent, "baseline_steps", return_value=[]).start()
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(self.ha.stop)

    def log(self):
        return [tuple(x) for x in self.ha.s["log"]]

    def plan_flow(self, steps, needs_human=()):
        def plan(body):
            return {"type": "plan", "summary": "fix things", "steps": steps(body) if callable(steps) else steps,
                    "needs_human": list(needs_human)}
        return plan

    def test_investigate_is_read_only_and_scrubbed(self):
        model = Model(
            {"type": "calls", "calls": [{"tool": "search_entities", "args": {"query": "lamp"}},
                                        {"tool": "set_entity", "args": {"entity_ids": ["light.ok"], "disabled": True}},
                                        {"tool": "shell", "args": {}}]},
            {"type": "done", "message": "all fine"})
        s = agent.investigate("ct_x", request="Dylan's lamp is dead", ha=self.client, step=model)
        self.assertEqual(s["status"], "done")
        self.assertEqual(self.log(), [])  # nothing written
        sent = json.dumps(model.bodies).lower()
        self.assertNotIn("dylan", sent)          # names never leave
        self.assertIn("<person", sent)
        res = json.loads(model.bodies[1]["messages"][-1]["content"])["results"]
        self.assertIn("plan steps", res[1]["result"])     # write tool refused during investigation
        self.assertIn("no tool named", res[2]["result"])

    def test_plan_approve_execute(self):
        def steps(body):
            # the model refers to the entity through its placeholder
            ph = re.search(r"light\.<person\d+>_s_lamp", json.dumps(body)).group(0)
            return [{"tool": "reload_integration", "args": {"entry_id": "e_roku"}, "why": "retrying"},
                    {"tool": "set_entity", "args": {"entity_ids": [ph], "disabled": True}, "why": "dead 20 days"}]
        self.ha.s["entries"][1]["reload_to"] = "loaded"
        model = Model({"type": "calls", "calls": [{"tool": "search_entities", "args": {"state": "unavailable"}}]}, self.plan_flow(steps, ["Plug in the Roku"]))
        s = agent.investigate("ct_x", ha=self.client, step=model)
        self.assertEqual(s["status"], "awaiting_approval", s)
        self.assertEqual(self.log(), [])
        self.assertIn("light.dylan_s_lamp", s["plan"]["steps"][1]["preview"])   # owner sees real names
        self.assertEqual(s["plan"]["needs_human"], ["Plug in the Roku"])
        agent.approve("plan", ha=self.client, wait=True)
        s = agent.current()
        self.assertEqual(s["status"], "done", s)
        self.assertEqual([x["status"] for x in s["plan"]["steps"]], ["done", "done"])
        self.assertIn(("reload", "e_roku"), self.log())
        self.assertIn(("disable", "light.dylan_s_lamp"), self.log())
        # owner can undo the reversible step later
        agent.undo_step(2, ha=self.client)
        self.assertIn(("enable", "light.dylan_s_lamp"), self.log())
        self.assertEqual(agent.current()["plan"]["steps"][1]["status"], "undone")

    def test_verify_failure_stops_plan(self):
        # roku stays in setup_retry after reload -> step fails, later steps don't run
        model = Model(self.plan_flow([{"tool": "reload_integration", "args": {"entry_id": "e_roku"}},
                                      {"tool": "set_entity", "args": {"entity_ids": ["light.dead1"], "disabled": True}}]))
        agent.investigate("ct_x", ha=self.client, step=model)
        with mock.patch.object(T, "_wait", lambda fn, seconds=30, every=2: fn()):
            agent.approve("plan", ha=self.client, wait=True)
        s = agent.current()
        self.assertEqual(s["status"], "failed")
        self.assertEqual([x["status"] for x in s["plan"]["steps"]], ["failed", "pending"])
        self.assertNotIn(("disable", "light.dead1"), self.log())

    def test_refuses_unsafe_and_made_up(self):
        model = Model(self.plan_flow([
            {"tool": "set_entity", "args": {"entity_ids": ["light.gone_used_by_script"], "disabled": True}},   # in use
            {"tool": "remove_orphan_entities", "args": {"entity_ids": ["light.ok"]}},                        # not an orphan
            {"tool": "set_entity", "args": {"entity_ids": ["light.<person7>_x"], "disabled": True}},          # invented token
            {"tool": "remove_orphan_entities", "args": {"entity_ids": ["sensor.orphan"]}}]))                  # fine
        s = agent.investigate("ct_x", ha=self.client, step=model)
        st = [x["status"] for x in s["plan"]["steps"]]
        self.assertEqual(st, ["skipped", "skipped", "pending"])
        self.assertIn("still used", s["plan"]["steps"][0]["result"])
        self.assertTrue(any("unknown placeholders" in p for p in s["plan"]["problems"]))
        agent.approve("plan", ha=self.client, wait=True)
        self.assertEqual(self.log(), [("remove", "sensor.orphan")])

    def test_step_mode_and_stop(self):
        model = Model(self.plan_flow([{"tool": "set_entity", "args": {"entity_ids": ["light.dead1"], "disabled": True}},
                                      {"tool": "set_entity", "args": {"entity_ids": ["light.dead2"], "disabled": True}}]))
        agent.investigate("ct_x", ha=self.client, step=model)
        agent.approve("next", ha=self.client, wait=True)
        s = agent.current()
        self.assertEqual(s["status"], "awaiting_approval")
        self.assertEqual([x["status"] for x in s["plan"]["steps"]], ["done", "pending"])
        agent.stop()
        self.assertEqual(agent.current()["plan"]["steps"][1]["status"], "cancelled")
        self.assertNotIn(("disable", "light.dead2"), self.log())

    def test_automation_diff_backup_and_rollback(self):
        cfg = {"alias": "Night light", "triggers": [{"trigger": "sun", "event": "sunset"}],
               "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.ok"}}]}
        model = Model(self.plan_flow([{"tool": "upsert_automation", "args": {"id": "night_light", "config": cfg}}]))
        s = agent.investigate("ct_x", ha=self.client, step=model)
        self.assertIn("+- trigger: sun", s["plan"]["steps"][0]["preview"])
        agent.approve("plan", ha=self.client, wait=True)
        self.assertEqual(agent.current()["status"], "done")
        self.assertEqual(self.log()[0][0], "backup")     # medium risk -> backup first
        self.assertIn(("save_automation", "night_light"), self.log())
        # an automation that fails to load gets rolled back (deleted, since it was new)
        self.ha.s["break_automations"] = True
        model = Model(self.plan_flow([{"tool": "upsert_automation", "args": {"id": "broken_one", "config": cfg}}]))
        agent.investigate("ct_x", ha=self.client, step=model)
        with mock.patch.object(T, "_wait", lambda fn, seconds=30, every=2: fn()):
            agent.approve("plan", ha=self.client, wait=True)
        s = agent.current()
        self.assertEqual(s["plan"]["steps"][0]["status"], "undone")
        self.assertIn(("delete_automation", "broken_one"), self.log())

    def test_list_unavailable_groups(self):
        out = json.loads(T.run_read(self.client, "list_unavailable", {}))
        by = {g["entry_id"]: g for g in out}
        self.assertEqual(by["e_zha"]["integration"], "Zigbee")
        lamp = next(x for x in by["e_zha"]["entities"] if x["entity_id"] == "light.dylan_s_lamp")
        self.assertEqual(lamp["days_unavailable"], 20)
        self.assertEqual(by["e_removed"]["integration_state"], "missing")

    def test_builtin_checks_fill_gaps(self):
        # the model only says "done"; the classic checks still find the leftover orphan
        from healthcheck import caretaker as ct
        ct.STATE_FILE = Path(tempfile.mktemp(suffix=".json"))
        mock.patch.stopall()
        mock.patch.object(c, "_supervisor_token", return_value=None).start()
        with mock.patch.dict(os.environ, self.ha.env()):
            s = agent.investigate("ct_x", ha=self.client, step=Model({"type": "done", "message": "looks fine"}))
        self.assertEqual(s["status"], "awaiting_approval", s)
        step = s["plan"]["steps"][0]
        self.assertEqual(step["tool"], "remove_orphan_entities")
        self.assertIn("built-in checks", step["why"])
        self.assertIn("sensor.orphan", step["preview"])
        self.assertNotIn("light.gone_used_by_script", step["preview"])   # used -> never offered

    def _updates(self):
        self.ha.s["states"]["update.home_assistant_core_update"] = {"state": "on", "last_changed": ago(1), "attributes": {
            "title": "Home Assistant Core", "installed_version": "2026.11.3", "latest_version": "2026.12.2", "release_summary": "December release"}}
        self.ha.s["states"]["update.mosquitto_update"] = {"state": "on", "last_changed": ago(1), "attributes": {
            "title": "Mosquitto broker", "installed_version": "6.4", "latest_version": "6.5"}}
        self.ha.s["states"]["update.ha_health_check_update"] = {"state": "on", "last_changed": ago(1), "attributes": {
            "title": "HA Health Check", "installed_version": "0.6.4", "latest_version": "0.7.0"}}
        self.ha.s["states"]["update.govee_iot_update"] = {"state": "on", "last_changed": ago(1), "attributes": {
            "title": None, "installed_version": "v0.3.4-TheBigActualFix", "latest_version": "v0.3.3.2-TheBigFix"}}
        self.ha.s["entries"][0]["state"] = "loaded"

    def _bundle(self, fix_first=False):
        ch = {"title": "MQTT publish needs retain flag", "summary": "x", "domains": ["mqtt" if fix_first else "nope_domain"], "affects": None}
        return {"latest": "2026.12.2", "versions": {"2026.12.2": {"changes": [ch]}}}

    def test_safe_update_happy_path(self):
        self._updates()
        model = Model(self.plan_flow([{"tool": "install_update", "args": {"entity_id": "update.home_assistant_core_update"}}]))
        with mock.patch("healthcheck.release_alerts.fetch_bundle", return_value=self._bundle()):
            s = agent.investigate("ct_x", request="update HA", ha=self.client, step=model)
        st = s["plan"]["steps"][0]
        self.assertEqual(st["status"], "pending", st)
        self.assertIn("2026.11.3 to 2026.12.2", st["preview"])
        self.assertIn("Update Radar: 1 breaking changes, 0 need fixing first", st["preview"])
        with mock.patch.object(T, "_wait", lambda fn, seconds=30, every=2: fn()):
            agent.approve("plan", ha=self.client, wait=True)
        s = agent.current()
        self.assertEqual(s["plan"]["steps"][0]["status"], "done", s["plan"]["steps"][0])
        self.assertIn(("install", "update.home_assistant_core_update", True), self.log())   # backup requested
        self.assertNotEqual(self.log()[0][0], "backup")   # no extra agent backup: the update makes its own

    def test_update_button_adds_the_updates_core_last(self):
        self._updates()
        model = Model({"type": "done", "message": "Looks safe."})
        with mock.patch("healthcheck.release_alerts.fetch_bundle", return_value=self._bundle()):
            s = agent.investigate("ct_x", trigger="update", request="Is it safe to update?", ha=self.client, step=model)
        steps = s["plan"]["steps"]
        self.assertEqual([x["args_tok"]["entity_id"] for x in steps], ["update.mosquitto_update", "update.home_assistant_core_update"])
        self.assertEqual(s["status"], "awaiting_approval")
        self.assertTrue(all(x["status"] == "pending" for x in steps))

    def test_update_refused_when_radar_flags_and_never_self(self):
        self._updates()
        self.ha.s["entries"].append({"entry_id": "e_mqtt", "domain": "mqtt", "title": "MQTT", "state": "loaded"})
        model = Model(self.plan_flow([{"tool": "install_update", "args": {"entity_id": "update.home_assistant_core_update"}},
                                      {"tool": "install_update", "args": {"entity_id": "update.ha_health_check_update"}},
                                      {"tool": "install_update", "args": {"entity_id": "update.govee_iot_update"}}]))
        with mock.patch("healthcheck.release_alerts.fetch_bundle", return_value=self._bundle(fix_first=True)):
            s = agent.investigate("ct_x", ha=self.client, step=model)
        a, b, c = s["plan"]["steps"]
        self.assertEqual(c["status"], "skipped")
        self.assertIn("downgrade", c["result"])
        self.assertEqual(a["status"], "skipped")
        self.assertIn("fix them first", a["result"])
        self.assertEqual(b["status"], "skipped")
        self.assertIn("doesn't update itself", b["result"])

    def test_update_that_breaks_integrations_fails_with_rollback_advice(self):
        self._updates()
        self.ha.s["break_on_update"] = ["e_zha"]
        model = Model(self.plan_flow([{"tool": "install_update", "args": {"entity_id": "update.mosquitto_update"}}]))
        agent.investigate("ct_x", ha=self.client, step=model)
        with mock.patch.object(T, "_wait", lambda fn, seconds=30, every=2: fn()):
            agent.approve("plan", ha=self.client, wait=True)
        st = agent.current()["plan"]["steps"][0]
        self.assertEqual(st["status"], "failed")
        self.assertIn("stopped loading", st["result"])
        self.assertIn("restore the backup", st["result"])

    def test_dashboard_view_build_and_undo(self):
        self.ha.s["lovelace"][None] = {"views": [{"path": "home", "cards": []}]}
        view = {"path": "bedtime", "title": "Bedtime", "cards": [{"type": "button", "entity": "script.lights_out"}]}
        model = Model(self.plan_flow([{"tool": "upsert_dashboard_view", "args": {"view": view}}]))
        s = agent.investigate("ct_x", ha=self.client, step=model)
        self.assertIn("Add view 'bedtime' on the default dashboard", s["plan"]["steps"][0]["preview"])
        agent.approve("plan", ha=self.client, wait=True)
        self.assertEqual(agent.current()["plan"]["steps"][0]["status"], "done")
        self.assertEqual([v["path"] for v in self.ha.s["lovelace"][None]["views"]], ["home", "bedtime"])
        agent.undo_step(1, ha=self.client)
        self.assertEqual([v["path"] for v in self.ha.s["lovelace"][None]["views"]], ["home"])

    def test_chat_reply_followup_and_plan(self):
        model = Model({"type": "reply", "message": "Your lamp light.dylan_s_lamp has been offline 20 days."},
                      lambda body: {"type": "plan", "summary": "Disable it", "steps": [
                          {"tool": "set_entity", "args": {"entity_ids": [re.search(r"light\.<person\d+>_s_lamp", json.dumps(body)).group(0)], "disabled": True}}]})
        s = agent.investigate("ct_x", trigger="chat", request="why is Dylan's lamp dead?", ha=self.client, step=model)
        self.assertEqual(s["status"], "chatting")
        self.assertEqual([m["role"] for m in s["chat"]], ["you", "caretaker"])
        self.assertIn("Dylan's lamp", s["chat"][0]["text"])          # owner sees real names locally
        self.assertNotIn("Dylan", json.dumps(model.bodies))            # the server never does
        s = agent.investigate("ct_x", trigger="chat", request="ok disable it", ha=self.client, step=model)
        self.assertEqual(s["status"], "awaiting_approval")
        self.assertEqual(len(s["chat"]), 4)
        self.assertEqual(len(model.bodies[1]["messages"]), 3)          # intro, its reply, the follow-up
        self.assertIn("owner_says", model.bodies[1]["messages"][-1]["content"])

    def test_one_session_at_a_time(self):
        model = Model(self.plan_flow([{"tool": "create_backup", "args": {}}]))
        agent.investigate("ct_x", ha=self.client, step=model)
        st = agent.load()
        st["session"]["status"] = "running"
        agent.save(st)
        with self.assertRaises(RuntimeError):
            agent.investigate("ct_x", ha=self.client, step=Model())
        st["session"]["status"] = "awaiting_approval"
        agent.save(st)
        with self.assertRaises(RuntimeError):   # alerts don't overwrite a plan waiting for the owner
            agent.investigate("ct_x", trigger="alert", ha=self.client, step=Model())

    def test_server_error_is_reported(self):
        def boom(key, body):
            raise RuntimeError("Today's Caretaker budget is used up")
        s = agent.investigate("ct_x", ha=self.client, step=boom)
        self.assertEqual(s["status"], "failed")
        self.assertIn("budget", s["error"])


if __name__ == "__main__":
    unittest.main()
