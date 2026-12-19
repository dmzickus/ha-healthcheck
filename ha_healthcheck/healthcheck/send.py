import json
import os
import urllib.request

DEFAULT_SERVER = "https://check.spotty-connection.fun"


def server_url() -> str:
    return os.environ.get("SERVER_URL", DEFAULT_SERVER).rstrip("/")


def send(payload: dict) -> dict:
    req = urllib.request.Request(
        server_url() + "/api/submit",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "ha-healthcheck/0.1"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())
