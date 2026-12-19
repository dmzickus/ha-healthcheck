"""B. Executor safety: failures, concurrency, hostile server answers, state corruption."""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

os.environ.setdefault("CARETAKER_STATE", tempfile.mktemp(suffix=".json"))
from healthcheck import caretaker as ct  # noqa: E402
from tests.test_caretaker import NOW, OLD, raw  # noqa: E402


def fresh_state():
    ct.STATE_FILE = Path(tempfile.mktemp(suffix=".json"))


class Base(unittest.TestCase):
    def setUp(self):
        fresh_state()
        self.p = mock.patch.object(ct, "_now", return_value=NOW)
        self.p.start()
        self.addCleanup(self.p.stop)

    def check(self, r=None, key=None):
        with mock.patch.object(ct, "api", return_value={"check_id": "c1"}):
            return ct.run_check(key, r or raw())

    def act(self, t, st):
        return next(a for a in st["actions"] if a["type"] == t)


class Refusals(Base):
    def test_unknown_type(self):
        self.assertEqual(ct.execute({"type": "rm_rf", "id": "x", "target": {}}, raw(), lambda c: 1 / 0, lambda p: 1 / 0)["ok"], False)

    def test_stale_action_writes_nothing(self):
        st = self.check()
        a = self.act("remove_orphans", st)
        fixed = raw(entity_registry=[r for r in raw()["entity_registry"] if r["entity_id"] != "sensor.ghost"])
        calls = []
        res = ct.execute(a, fixed, calls.append, calls.append)
        self.assertFalse(res["ok"])
        self.assertEqual(calls, [])

    def test_server_cannot_inject_or_modify(self):
        self.check()
        evil = {"id": "000000000000", "type": "remove_orphans", "target": {"entity_ids": ["light.fine"]}}
        with mock.patch.object(ct, "execute") as ex:
            self.assertEqual(ct.apply([evil["id"], "../../etc", None, 5], None, "email", raw()), [])
            ex.assert_not_called()


class Failures(Base):
    def test_mid_batch_failure_is_recorded_and_undoable(self):
        ct.save({**ct.load(), "seen": {"light.dead1": OLD, "light.dead2": OLD}})
        st = self.check()
        a = self.act("disable_dead_entities", st)
        n = {"i": 0}

        def ws(c):
            n["i"] += 1
            if n["i"] == 2:
                raise RuntimeError("HA said no")
        with mock.patch.object(ct, "execute", side_effect=lambda a, r, seen=None: EXEC(a, r, ws, None, seen)):
            res = ct.apply([a["id"]], None, "sidebar", raw())
        self.assertEqual(res[0]["ok"], False)
        self.assertEqual(res[0]["changed"], 1)
        st = ct.load()
        self.assertEqual(st["log"][-1]["undo"]["entity_ids"], ["light.dead1"])
        self.assertIn(a["id"], [x["id"] for x in st["actions"]], "failed action stays proposed")

    def test_first_check_never_calls_anything_dead(self):
        self.assertNotIn("disable_dead_entities", {a["type"] for a in self.check()["actions"]})

    def test_server_down_keeps_plan_and_retries(self):
        with mock.patch.object(ct, "api", side_effect=urllib.error.URLError("down")):
            st = ct.run_check("ct_x", raw())
        self.assertTrue(st["actions"])
        self.assertFalse(st["synced"])
        self.assertIn("down", st["last_error"])
        self.assertTrue(ct.load()["actions"], "plan persisted")
        # loop retries because not synced, and succeeds
        calls = []
        def api(path, key, body=None):
            calls.append(path)
            if path.startswith("/api/caretaker/approved"):
                raise SystemExit  # stop the loop after one pass
            return {"check_id": "c9"}
        with mock.patch.object(ct, "api", side_effect=api), mock.patch("healthcheck.collect.collect", return_value=raw()), \
             mock.patch("healthcheck.collect.references", return_value={}), mock.patch.object(ct.time, "sleep", side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                ct.loop("ct_x")
        self.assertEqual(calls[0], "/api/caretaker/checkin")
        self.assertTrue(ct.load()["synced"])

    def test_failed_checkin_keeps_previous_check_id(self):
        self.check(key="ct_x")
        self.assertEqual(ct.load()["check_id"], "c1")
        with mock.patch.object(ct, "api", side_effect=urllib.error.HTTPError("u", 429, "busy", {}, None)):
            st = ct.run_check("ct_x", raw())
        self.assertEqual(st["check_id"], "c1")
        self.assertEqual(st["last_error"], "server busy, retrying")

    def test_loop_survives_every_server_error(self):
        for err in (urllib.error.HTTPError("u", 401, "no", {}, None), urllib.error.HTTPError("u", 500, "x", {}, None),
                    TimeoutError(), ValueError("bad json")):
            fresh_state()
            sleeps = []
            with mock.patch.object(ct, "api", side_effect=err), mock.patch("healthcheck.collect.collect", return_value=raw()), \
                 mock.patch("healthcheck.collect.references", return_value={}), \
                 mock.patch.object(ct.time, "sleep", side_effect=lambda s: sleeps.append(s) or (_ for _ in ()).throw(SystemExit)):
                with self.assertRaises(SystemExit):
                    ct.loop("ct_x")
            self.assertEqual(len(sleeps), 1, f"loop reached sleep after {err!r}")

    def test_ha_down_during_check(self):
        with mock.patch("healthcheck.collect.collect", side_effect=OSError("HA unreachable")):
            with self.assertRaises(OSError):
                ct.run_check(None)
        self.assertEqual(ct.load()["actions"], [], "no half-written state")

    def test_hostile_approved_payloads(self):
        st = self.check(key="ct_x")
        for bad in ({"approved": "292acaa45d07"}, {"approved": [{"id": 1}]}, {"approved": None}, {}, {"approved": ["x" * 10000]}):
            with mock.patch.object(ct, "api", side_effect=[bad, SystemExit()]), mock.patch.object(ct, "execute") as ex, \
                 mock.patch.object(ct.time, "sleep", side_effect=SystemExit):
                with self.assertRaises(SystemExit):
                    ct.loop("ct_x")
                ex.assert_not_called()


class Concurrency(Base):
    def test_double_apply_writes_once(self):
        st = self.check()
        a = self.act("remove_orphans", st)
        writes = []

        def slow(a, r, seen=None):
            writes.append(a["id"])
            time.sleep(0.2)
            return {"ok": True, "changed": 1}
        with mock.patch.object(ct, "execute", side_effect=slow):
            ts = [threading.Thread(target=ct.apply, args=([a["id"]], None, s, raw())) for s in ("email", "sidebar")]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(writes, [a["id"]])


class State(Base):
    def test_corrupt_state_files(self):
        for junk in ("", "{", "[]", "null", '{"actions": "nope", "log": 5}', '{"actions": [], "log": []}'):
            ct.STATE_FILE.write_text(junk)
            st = ct.load()
            self.assertIsInstance(st["actions"], list)
            self.assertIsInstance(st["log"], list)
            self.check()  # and a check works on top of it

    def test_log_is_bounded(self):
        st = ct.load()
        st["log"] = [{"x": i} for i in range(500)]
        ct.save(st)
        self.assertEqual(len(ct.load()["log"]), 200)

    def test_undo_twice_via_web(self):
        from healthcheck import web
        st = ct.load()
        st["log"] = [{"at": "t", "title": "x", "ok": True, "changed": 1, "undo": {"type": "enable_entities", "entity_ids": ["light.a"]}}]
        ct.save(st)
        calls = []
        with mock.patch.object(ct, "undo", side_effect=lambda u: calls.append(u)):
            for _ in range(2):
                h = mock.MagicMock()
                h.path = "/care-undo"
                h._body = lambda: {"index": 0}
                web.Handler.do_POST(h)
        self.assertEqual(len(calls), 1)


EXEC = ct.execute

if __name__ == "__main__":
    unittest.main()
