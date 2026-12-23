"""A fake Home Assistant: WebSocket API + REST, enough of the real protocol for Caretaker.

State lives in memory so tests can assert what really changed. Run standalone for e2e:
    python3 -m tests.fake_ha --port 18123 --token secret
"""
import argparse
import asyncio
import copy
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import websockets
from websockets.asyncio.server import serve

NOW = datetime.now(timezone.utc)


def ago(days):
    return (NOW - timedelta(days=days)).isoformat()


def default_state():
    return {
        "config": {"version": "2026.12.3", "location_name": "Test", "country": "US"},
        "entries": [
            {"entry_id": "e_zha", "domain": "zha", "title": "Zigbee", "state": "loaded"},
            {"entry_id": "e_roku", "domain": "roku", "title": "Living Room Roku", "state": "setup_retry"},
            {"entry_id": "e_govee", "domain": "govee_light_local", "title": "Govee", "state": "loaded"},
            {"entry_id": "e_alexa", "domain": "alexa_devices", "title": "Alexa", "state": "loaded"},
        ],
        "registry": [
            {"entity_id": "light.dead1", "config_entry_id": "e_zha", "disabled_by": None},
            {"entity_id": "light.dead2", "config_entry_id": "e_zha", "disabled_by": None},
            {"entity_id": "light.ok", "config_entry_id": "e_zha", "disabled_by": None},
            {"entity_id": "light.gone_unused", "config_entry_id": "e_govee", "disabled_by": None},
            {"entity_id": "light.gone_used_by_script", "config_entry_id": "e_govee", "disabled_by": None},
            {"entity_id": "light.gone_on_dashboard", "config_entry_id": "e_govee", "disabled_by": None},
            {"entity_id": "switch.echo_comms", "config_entry_id": "e_alexa", "disabled_by": None},
            {"entity_id": "sensor.orphan", "config_entry_id": "e_removed", "disabled_by": None},
            {"entity_id": "media_player.roku", "config_entry_id": "e_roku", "disabled_by": None},
        ],
        "states": {
            "light.dead1": {"state": "unavailable", "last_changed": ago(1)},
            "light.dead2": {"state": "unavailable", "last_changed": ago(1)},
            "light.ok": {"state": "on", "last_changed": ago(1)},
            "light.gone_unused": {"state": "unavailable", "attributes": {"restored": True}, "last_changed": ago(1)},
            "light.gone_used_by_script": {"state": "unavailable", "attributes": {"restored": True}, "last_changed": ago(1)},
            "light.gone_on_dashboard": {"state": "unavailable", "attributes": {"restored": True}, "last_changed": ago(1)},
            "light.gone_unused_lookalike_2": {"state": "on", "last_changed": ago(1)},
            "switch.echo_comms": {"state": "unavailable", "attributes": {"restored": True}, "last_changed": ago(1)},
            "sensor.orphan": {"state": "unavailable", "attributes": {"restored": True}, "last_changed": ago(1)},
            "media_player.roku": {"state": "unavailable", "attributes": {"restored": True}, "last_changed": ago(1)},
            "automation.uses_light": {"state": "on", "last_changed": ago(1)},
        },
        "related": {"light.gone_used_by_script": {"script": ["script.movie_time"]}},
        "dashboards": [{"url_path": "dash-tv", "title": "TV"}],
        "lovelace": {
            None: {"views": [{"cards": [{"type": "tile", "entity": "light.ok"}, {"type": "entities", "entities": ["light.gone_unused_lookalike_2"]}]}]},
            "dash-tv": {"views": [{"cards": [{"type": "button", "entity": "light.gone_on_dashboard"}]}]},
        },
        "system_log": [{"name": "aioamazondevices", "message": ["Failed to refresh communications settings"], "level": "WARNING",
                        "source": ["components/alexa_devices/coordinator.py", 220], "count": 2341}],
        "backup": {"last_completed_automatic_backup": ago(1), "backups": [{"agents": {"hassio.local": {}, "cloud.cloud": {}}}]},
        "log": [],          # every write command received, in order
        "fail_next": None,  # command type that should fail once
    }


class FakeHA:
    def __init__(self, token="secret", port=0):
        self.token = token
        self.s = default_state()
        self.lock = threading.Lock()
        self.port = port
        self._loop = None

    # ---- WebSocket ----
    def handle(self, msg):
        t = msg.get("type")
        s = self.s
        with self.lock:
            if s["fail_next"] == t:
                s["fail_next"] = None
                return False, {"code": "unknown_error", "message": f"{t} failed (injected)"}
            if t == "config_entries/get":
                return True, copy.deepcopy(s["entries"])
            if t == "config/entity_registry/list":
                return True, copy.deepcopy(s["registry"])
            if t == "repairs/list_issues":
                return True, {"issues": []}
            if t == "persistent_notification/get":
                return True, [{"notification_id": k, **v} for k, v in s.get("notifications", {}).items()]
            if t == "system_log/list":
                return True, copy.deepcopy(s["system_log"])
            if t == "backup/info":
                return True, copy.deepcopy(s["backup"])
            if t == "config/device_registry/list":
                return True, copy.deepcopy(s.get("devices", []))
            if t == "config/area_registry/list":
                return True, copy.deepcopy(s.get("areas", []))
            if t == "get_services":
                return True, copy.deepcopy(s.get("services", {"light": {"turn_on": {}, "turn_off": {}}}))
            if t in ("automation/config", "script/config"):
                cfg = s.get("loaded", {}).get(msg.get("entity_id"))
                return (True, {"config": copy.deepcopy(cfg)}) if cfg else (False, {"code": "not_found", "message": "Entity not found"})
            if t == "manifest/list":
                return True, [{"domain": e["domain"], "is_built_in": True} for e in s["entries"]]
            if t == "config/device_registry/list":
                return True, copy.deepcopy(s.get("devices", []))
            if t == "config/auth/list":
                return True, [{"id": "u1", "is_owner": True, "group_ids": ["system-admin"], "system_generated": False}]
            if t in ("marketplace/repositories/list", "marketplace/repositories/removed", "update/release_notes") and "store" in s:
                if t == "update/release_notes":
                    s["log_reads"] = s.get("log_reads", []) + [msg["entity_id"]]
                    text = s["store"]["notes"].get(msg["entity_id"])
                    # Home Assistant 2026.12 wraps the notes; older ones sent the text itself.
                    return True, text if s["store"].get("old_notes") else {"release_notes": text, "messages": []}
                return True, copy.deepcopy(s["store"]["repos" if t.endswith("list") else "removed"])
            if t == "search/related":
                return True, copy.deepcopy(s["related"].get(msg.get("item_id"), {}))
            if t == "lovelace/dashboards/list":
                return True, copy.deepcopy(s["dashboards"])
            if t == "lovelace/config":
                cfg = s["lovelace"].get(msg.get("url_path"))
                return (True, copy.deepcopy(cfg)) if cfg else (False, {"code": "config_not_found", "message": "no config"})
            # writes
            if t == "lovelace/config/save":
                s["lovelace"][msg.get("url_path")] = copy.deepcopy(msg["config"])
                s["log"].append(("save_dashboard", msg.get("url_path") or "default"))
                return True, None
            if t == "config/entity_registry/remove":
                e = msg.get("entity_id")
                if not any(r["entity_id"] == e for r in s["registry"]):
                    return False, {"code": "not_found", "message": "Entity not found"}
                s["registry"] = [r for r in s["registry"] if r["entity_id"] != e]
                s["states"].pop(e, None)
                s["log"].append(("remove", e))
                return True, None
            if t == "config/entity_registry/update":
                e = msg.get("entity_id")
                for r in s["registry"]:
                    if r["entity_id"] == e:
                        for f in ("disabled_by", "hidden_by", "name", "area_id"):
                            if f in msg:
                                r[f] = msg[f]
                        if "disabled_by" in msg:
                            s["log"].append(("disable" if msg.get("disabled_by") else "enable", e))
                        for f in ("hidden_by", "name", "area_id"):
                            if f in msg:
                                s["log"].append((f, e, msg[f]))
                        return True, {"entity_entry": r}
                return False, {"code": "not_found", "message": "Entity not found"}
            if t == "backup/generate_with_automatic_settings":
                s["backup"]["last_completed_automatic_backup"] = datetime.now(timezone.utc).isoformat()
                s["log"].append(("backup", None))
                return True, {"backup_job_id": "job1"}
            return False, {"code": "unknown_command", "message": f"Unknown command {t}"}

    async def ws_handler(self, conn):
        await conn.send(json.dumps({"type": "auth_required", "ha_version": "2026.12.3"}))
        auth = json.loads(await conn.recv())
        if auth.get("type") != "auth" or auth.get("access_token") != self.token:
            await conn.send(json.dumps({"type": "auth_invalid", "message": "Invalid access token"}))
            await conn.close()
            return
        await conn.send(json.dumps({"type": "auth_ok", "ha_version": "2026.12.3"}))
        async for raw in conn:
            msg = json.loads(raw)
            ok, res = self.handle(msg)
            out = {"id": msg.get("id"), "type": "result", "success": ok}
            out["result" if ok else "error"] = res
            await conn.send(json.dumps(out))

    # ---- REST ----
    def rest_handler(self):
        ha = self

        class H(BaseHTTPRequestHandler):
            def _auth(self):
                if self.headers.get("Authorization") != f"Bearer {ha.token}":
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b"401: Unauthorized")
                    return False
                return True

            def _json(self, obj, code=200):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                if self.path == "/debug/state":  # test-only window into what changed
                    with ha.lock:
                        return self._json({"log": ha.s["log"], "registry": ha.s["registry"]})
                if not self._auth():
                    return
                if self.path == "/api/config":
                    return self._json(ha.s["config"])
                if self.path == "/api/states":
                    with ha.lock:
                        return self._json([{"entity_id": e, "attributes": {}, **copy.deepcopy(v)} for e, v in ha.s["states"].items()])
                if self.path.startswith("/api/history/period/"):
                    return self._json([[{"state": "unavailable", "last_changed": ago(1)}]])
                for kind in ("automation", "script"):
                    pre = f"/api/config/{kind}/config/"
                    if self.path.startswith(pre):
                        cfg = ha.s.setdefault(kind + "_configs", {}).get(self.path[len(pre):])
                        return self._json(cfg) if cfg is not None else self._json({"message": "Resource not found"}, 404)
                self._json({"message": "not found"}, 404)

            def do_DELETE(self):
                if not self._auth():
                    return
                for kind in ("automation", "script"):
                    pre = f"/api/config/{kind}/config/"
                    if self.path.startswith(pre):
                        key = self.path[len(pre):]
                        with ha.lock:
                            ha.s.setdefault(kind + "_configs", {}).pop(key, None)
                            ha.s["states"] = {e: v for e, v in ha.s["states"].items()
                                              if (v.get("attributes") or {}).get("id") != key}
                            ha.s["log"].append(("delete_" + kind, key))
                        return self._json({"result": "ok"})
                self._json({"message": "not found"}, 404)

            def do_POST(self):
                if not self._auth():
                    return
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n)
                p = self.path
                if p == "/api/services/update/install":
                    body = json.loads(raw or b"{}")
                    with ha.lock:
                        s = ha.s["states"].get(body.get("entity_id"))
                        if not s:
                            return self._json({"message": "not found"}, 400)
                        at = s.setdefault("attributes", {})
                        # Real Home Assistant refuses a backup the entity can't make (BACKUP = 8).
                        if body.get("backup") and isinstance(at.get("supported_features"), int) and not at["supported_features"] & 8:
                            return self._json({"message": "backup_not_supported"}, 500)
                        at["installed_version"] = body.get("version") or at.get("latest_version")
                        s["state"] = "off" if at["installed_version"] == at.get("latest_version") else "on"
                        ha.s["log"].append(("install", body["entity_id"], bool(body.get("backup")))
                                           + ((body["version"],) if body.get("version") else ()))
                        for eid in ha.s.get("break_on_update", []):
                            for e in ha.s["entries"]:
                                if e["entry_id"] == eid:
                                    e["state"] = "setup_error"
                    return self._json([])
                if p in ("/api/services/persistent_notification/create", "/api/services/persistent_notification/dismiss"):
                    body = json.loads(raw or b"{}")
                    with ha.lock:
                        notes = ha.s.setdefault("notifications", {})
                        if p.endswith("/create"):
                            notes[body["notification_id"]] = {"title": body.get("title"), "message": body["message"]}
                        else:
                            notes.pop(body["notification_id"], None)
                        ha.s["log"].append((p.rsplit("/", 1)[1] + "_notification", body["notification_id"]))
                    return self._json([])
                if p.startswith("/api/config/config_entries/entry/") and p.endswith("/reload"):
                    eid = p.split("/")[-2]
                    with ha.lock:
                        for e in ha.s["entries"]:
                            if e["entry_id"] == eid:
                                if e.get("reload_to"):
                                    e["state"] = e["reload_to"]
                                ha.s["log"].append(("reload", eid))
                                return self._json({"require_restart": False})
                    return self._json({"message": "Invalid entry specified"}, 404)
                for kind in ("automation", "script"):
                    pre = f"/api/config/{kind}/config/"
                    if p.startswith(pre):
                        key, cfg = p[len(pre):], json.loads(raw or b"{}")
                        with ha.lock:
                            ha.s.setdefault(kind + "_configs", {})[key] = cfg
                            if kind == "automation" and not ha.s.get("break_automations"):
                                slug = re.sub(r"[^a-z0-9]+", "_", str(cfg.get("alias") or key).lower()).strip("_")
                                ha.s["states"][f"automation.{slug}"] = {"state": "on", "attributes": {"id": key}, "last_changed": ago(0)}
                            ha.s["log"].append(("save_" + kind, key))
                        return self._json({"result": "ok"})
                self._json({"message": "not found"}, 404)

            def log_message(self, *a):
                pass
        return H

    # ---- lifecycle ----
    def start(self):
        """Start REST on self.port (0 = random) and WS on the same host; returns base URL."""
        self.http = ThreadingHTTPServer(("127.0.0.1", self.port), self.rest_handler())
        self.port = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        ready = threading.Event()

        async def run():
            async with serve(self.ws_handler, "127.0.0.1", 0, max_size=None) as srv:
                self.ws_port = srv.sockets[0].getsockname()[1]
                ready.set()
                await asyncio.Future()
        self._t = threading.Thread(target=lambda: asyncio.run(run()), daemon=True)
        self._t.start()
        ready.wait(5)
        return f"http://127.0.0.1:{self.port}"

    def env(self):
        """Env vars that point the collector at this fake (standalone mode)."""
        return {"HA_URL": f"http://127.0.0.1:{self.port}", "HA_TOKEN": self.token, "HA_WS_URL": f"ws://127.0.0.1:{self.ws_port}/api/websocket"}

    def stop(self):
        self.http.shutdown()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18123)
    ap.add_argument("--token", default="secret")
    a = ap.parse_args()
    ha = FakeHA(a.token, a.port)
    ha.start()
    print(json.dumps(ha.env()), flush=True)
    threading.Event().wait()
