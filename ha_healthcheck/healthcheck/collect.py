"""Collect read-only diagnostics from a Home Assistant instance.

Uses one long-lived access token. Everything here is a read: no service calls,
no config writes.
"""
import asyncio
import json
import os
import urllib.request

import websockets


def _rest(base: str, token: str, path: str):
    req = urllib.request.Request(
        f"{base.rstrip('/')}{path}",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read().decode()
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return body


async def _ws_collect(url: str, token: str) -> dict:
    out: dict = {}
    # Each command is independent; a failure just leaves that section empty.
    commands = {
        "config_entries": {"type": "config_entries/get"},
        "entity_registry": {"type": "config/entity_registry/list"},
        "repairs": {"type": "repairs/list_issues"},
        "notifications": {"type": "persistent_notification/get"},
        "system_log": {"type": "system_log/list"},
        "backup_info": {"type": "backup/info"},
        # Update Radar facts (only anonymous parts are kept, see radar_facts.py)
        "manifests": {"type": "manifest/list"},
        "users": {"type": "config/auth/list"},
    }
    async with websockets.connect(url, max_size=64 * 1024 * 1024) as ws:
        await ws.recv()  # auth_required
        await ws.send(json.dumps({"type": "auth", "access_token": token}))
        auth = json.loads(await ws.recv())
        if auth.get("type") != "auth_ok":
            raise RuntimeError("Home Assistant rejected the access token")
        for i, (name, cmd) in enumerate(commands.items(), start=1):
            await ws.send(json.dumps({"id": i, **cmd}))
            while True:
                msg = json.loads(await ws.recv())
                if msg.get("id") == i:
                    out[name] = msg.get("result") if msg.get("success") else None
                    break
    return out


def _supervisor_token() -> str | None:
    token = os.environ.get("SUPERVISOR_TOKEN")
    s6 = "/run/s6/container_environment/SUPERVISOR_TOKEN"  # s6-overlay keeps env here
    if not token and os.path.exists(s6):
        token = open(s6).read().strip()
    return token or None


def connection() -> tuple[str, str, str]:
    """Work out how to reach Home Assistant.

    As an add-on, the Supervisor injects SUPERVISOR_TOKEN and proxies Core, so the
    customer never creates or pastes a token. Standalone, use HA_URL + HA_TOKEN.
    """
    token = _supervisor_token()
    if token:
        return "http://supervisor/core", "ws://supervisor/core/websocket", token
    base = os.environ["HA_URL"].rstrip("/")
    ws = base.replace("http://", "ws://").replace("https://", "wss://") + "/api/websocket"
    return base, ws, os.environ["HA_TOKEN"]


def _supervisor(path: str):
    """Supervisor API (add-on mode only). Returns None outside an add-on or on error."""
    tok = _supervisor_token()
    if not tok:
        return None
    try:
        body = _rest("http://supervisor", tok, path)
        return body.get("data") if isinstance(body, dict) else None
    except OSError:
        return None


def _yaml_config(config_dir: str | None):
    if not config_dir or not os.path.isdir(config_dir):
        return None
    for f in ("automations.yaml", "scripts.yaml"):
        p = os.path.join(config_dir, f)
        if os.path.isfile(p) and os.path.getsize(p) > 10:
            return True
    return False


def collect() -> dict:
    base, ws, token = connection()
    data = {
        "config": _rest(base, token, "/api/config"),
        "states": _rest(base, token, "/api/states"),
    }
    data.update(asyncio.run(_ws_collect(ws, token)))
    sup_info = _supervisor("/info")
    addons = _supervisor("/addons")
    data["supervisor_info"] = sup_info
    data["apps"] = addons.get("addons") if isinstance(addons, dict) else None
    # Add-on: HA config mounted read-only at /homeassistant. Standalone: CONFIG_DIR.
    cdir = os.environ.get("CONFIG_DIR") or ("/homeassistant" if os.path.isdir("/homeassistant") else None)
    data["config_dir"] = cdir
    data["yaml_config"] = _yaml_config(cdir)
    return data
