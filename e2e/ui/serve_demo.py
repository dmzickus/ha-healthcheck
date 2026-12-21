"""Run the real add-on web UI against the fake HA with a scripted model, for a UI test + screenshots."""
import json, os, re, sys, tempfile, threading  # noqa: E401
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "ha_healthcheck"))
from pathlib import Path
from unittest import mock
from tests.fake_ha import FakeHA, ago
ha = FakeHA()
ha.s["states"]["person.dzickus"] = {"state": "home", "attributes": {"friendly_name": "Dylan"}, "last_changed": ago(1)}
ha.s["registry"].append({"entity_id": "light.dylan_s_lamp", "config_entry_id": "e_zha", "disabled_by": None})
ha.s["states"]["light.dylan_s_lamp"] = {"state": "unavailable", "attributes": {"friendly_name": "Dylan's Lamp"}, "last_changed": ago(20)}
for e in ha.s["entries"]:
    if e["entry_id"] == "e_roku": e["reload_to"] = "loaded"
ha.start()
os.environ.update(ha.env())
os.environ.update(CARETAKER_KEY="ct_" + "a" * 32, AGENT_MODE="plan", PORT="8765")
from healthcheck import agent, collect as c
agent.STATE_FILE = Path(tempfile.mktemp(suffix=".json"))
mock.patch.object(c, "_supervisor_token", return_value=None).start()
mock.patch.object(agent, "baseline_steps", return_value=[]).start()

def model(key, body):
    t = json.dumps(body)
    if body.get("trigger") == "chat":
        return {"type": "reply", "message": "Your lamp (light.<person1>_s_lamp) has been unavailable for 20 days. Its Zigbee bulb is probably unplugged. Want me to disable it so it stops cluttering your dashboards?"}
    if 'results' not in t:
        return {"type": "calls", "calls": [{"tool": "list_unavailable", "args": {}}]}
    lamp = re.search(r"light\.<person\d+>_s_lamp", t).group(0)
    return {"type": "plan", "summary": "Your Roku integration can't reach the TV, and a lamp has been dead for 20 days. I'll retry the Roku and hide the dead lamp; the TV itself needs power.",
            "needs_human": ["Check that the living room TV is plugged in and on Wi-Fi."],
            "steps": [{"tool": "reload_integration", "args": {"entry_id": "e_roku"}, "why": "It's stuck retrying after a network blip.", "success": "Roku shows as loaded."},
                      {"tool": "set_entity", "args": {"entity_ids": [lamp], "disabled": True}, "why": "Unavailable for 20 days and nothing uses it.", "success": "It's disabled (undo anytime)."},
                      {"tool": "upsert_automation", "args": {"id": "lamp_reminder", "config": {"alias": "Tell me when a lamp drops off", "triggers": [{"trigger": "state", "entity_id": "light.living_room_lamp", "to": "unavailable", "for": "01:00:00"}], "actions": [{"action": "notify.notify", "data": {"message": "A lamp went offline"}}]}}, "why": "So you hear about it next time.", "success": "The automation is on."}]}
agent._server_step = model
from healthcheck.web import serve
serve()
