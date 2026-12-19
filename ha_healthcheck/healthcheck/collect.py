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


def connection() -> tuple[str, str, str]:
    """Work out how to reach Home Assistant.

    As an add-on, the Supervisor injects SUPERVISOR_TOKEN and proxies Core, so the
    customer never creates or pastes a token. Standalone, use HA_URL + HA_TOKEN.
    """
    token = os.environ.get("SUPERVISOR_TOKEN")
    s6 = "/run/s6/container_environment/SUPERVISOR_TOKEN"  # s6-overlay keeps env here
    if not token and os.path.exists(s6):
        token = open(s6).read().strip()
    if token:
        return "http://supervisor/core", "ws://supervisor/core/websocket", token
    base = os.environ["HA_URL"].rstrip("/")
    ws = base.replace("http://", "ws://").replace("https://", "wss://") + "/api/websocket"
    return base, ws, os.environ["HA_TOKEN"]


def collect() -> dict:
    base, ws, token = connection()
    data = {
        "config": _rest(base, token, "/api/config"),
        "states": _rest(base, token, "/api/states"),
    }
    data.update(asyncio.run(_ws_collect(ws, token)))
    return data
