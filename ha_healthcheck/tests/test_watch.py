"""Hourly problem watch: snapshot diffing, two-check confirmation, cooldown, scrubbed server call."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from tests.fake_ha import FakeHA

from healthcheck import agent_tools as T, collect as c, watch  # noqa: E402


class WatchTest(unittest.TestCase):
    def setUp(self):
        self.ha = FakeHA()
        self.ha.start()
        e = self.ha.env()
        self.client = T.HA(e["HA_URL"], e["HA_WS_URL"], e["HA_TOKEN"])
        watch.STATE_FILE = Path(tempfile.mktemp(suffix=".json"))
        mock.patch.object(c, "_supervisor_token", return_value=None).start()
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(self.ha.stop)
        for x in self.ha.s["entries"]:
            x["state"] = "loaded"
        self.local, self.server, self.inv = [], [], []

    def run_once(self, disk=None, t=1000.0):
        return watch.check_once("ct_x", ha=self.client, disk=lambda: disk, now=t,
                                investigate=lambda k, trig, req: self.inv.append(req) or {"plan": {"steps": [{"status": "pending"}], "needs_human": ["x"]}},
                                local=self.local.append, server=lambda k, kinds, s, n: self.server.append((kinds, s, n)))

    def test_first_run_only_records(self):
        self.assertEqual(self.run_once(), [])
        self.assertEqual(self.server, [])

    def test_integration_failure_needs_two_checks_then_alerts_once(self):
        self.run_once()
        self.ha.s["entries"][1]["state"] = "setup_retry"
        self.assertEqual(self.run_once(t=2000), [])            # first sighting: wait
        got = self.run_once(t=3000)
        self.assertEqual([p["kind"] for p in got], ["integration"])
        self.assertIn("stopped working", self.local[0])
        self.assertEqual(self.server, [(["integration"], 1, 1)])
        self.assertTrue(self.inv and "stopped working" in self.inv[0])
        self.assertEqual(self.run_once(t=4000), [])            # cooldown
        self.assertEqual(len(self.server), 1)

    def test_disk_backup_repairs(self):
        self.run_once()
        old = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
        st = watch.load()
        st["last"]["repairs"] = []
        watch.save(st)
        cur = watch.snapshot(self.client, 95)
        cur.update(auto_backups=True, last_auto_backup=old, repairs=["zha.old_firmware"])
        found, _ = watch.problems(st["last"], cur, {})
        kinds = sorted(p["kind"] for p in found)
        self.assertEqual(kinds, ["backup", "disk", "repair"])

    def test_unavailable_jump(self):
        prev = {"entries": {"e1": {"state": "loaded", "title": "Alexa"}}, "unavailable": {"e1": 2}, "repairs": []}
        cur = {"entries": {"e1": {"state": "loaded", "title": "Alexa"}}, "unavailable": {"e1": 30}, "repairs": [],
               "auto_backups": False, "last_auto_backup": None, "disk_pct": None}
        found, _ = watch.problems(prev, cur, {})
        self.assertEqual(found[0]["text"], "28 entities from Alexa went unavailable")

    def test_app_that_stops_running(self):
        snap = lambda state: {"entries": {}, "unavailable": {}, "repairs": [], "auto_backups": False, "last_auto_backup": None,  # noqa: E731
                              "disk_pct": None, "apps": {"core_mosquitto": {"name": "Mosquitto broker", "state": state}}}
        found, wait = watch.problems(snap("started"), snap("error"), {})
        self.assertEqual((found, wait), ([], {"app:core_mosquitto": True}))        # may be mid-update
        found, _ = watch.problems(snap("error"), snap("error"), wait)
        self.assertEqual((found[0]["kind"], found[0]["text"]), ("app", "The app Mosquitto broker isn't running anymore"))
        self.assertEqual(watch.problems(snap("error"), snap("started"), wait), ([], {}))
        old = {k: v for k, v in snap("x").items() if k != "apps"}                  # a snapshot from before this existed
        self.assertEqual(watch.problems(old, snap("stopped"), {}), ([], {}))

    def test_apps_are_read_one_by_one(self):
        reg = {"update.m": {"platform": "hassio", "unique_id": "core_mosquitto_version_latest"}, "update.c": {"platform": "hassio", "unique_id": "home_assistant_core_version_latest"},
               "sensor.x": {"platform": "hassio", "unique_id": "y"}}
        with mock.patch("healthcheck.collect._supervisor", lambda p: {"name": "Mosquitto broker", "state": "started"} if p == "/addons/core_mosquitto/info" else 1 / 0):
            self.assertEqual(watch._apps(reg), {"core_mosquitto": {"name": "Mosquitto broker", "state": "started"}})


if __name__ == "__main__":
    unittest.main()
