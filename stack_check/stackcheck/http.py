"""Tiny stdlib HTTP helpers: JSON over http(s) and the Docker API over tcp or a unix socket."""
import http.client
import json
import os
import socket
import urllib.parse
import urllib.request

TIMEOUT = 15


class HTTPError(Exception):
    def __init__(self, status: int, msg: str = ""):
        super().__init__(f"HTTP {status} {msg}".strip())
        self.status = status


def request(url: str, headers: dict | None = None, method: str = "GET", body=None, timeout: int = TIMEOUT):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Accept": "application/json", "User-Agent": "stack-check/0.1.0", **(headers or {})}
    if data is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raise HTTPError(e.code, e.reason) from None
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode(errors="replace")


class _UnixConn(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: int = TIMEOUT):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


def docker(path: str, method: str = "GET", query: dict | None = None, timeout: int = TIMEOUT):
    """Call the Docker Engine API. DOCKER_HOST=tcp://socket-proxy:2375 (recommended) or unix:///var/run/docker.sock."""
    host = os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock")
    if query:
        path += "?" + urllib.parse.urlencode(query)
    if host.startswith("unix://"):
        conn = _UnixConn(host[len("unix://"):], timeout=timeout)
    else:
        u = urllib.parse.urlparse(host.replace("tcp://", "http://"))
        conn = http.client.HTTPConnection(u.hostname, u.port or 2375, timeout=timeout)
    try:
        conn.request(method, path, headers={"Host": "docker"})
        r = conn.getresponse()
        raw = r.read()
    finally:
        conn.close()
    if r.status >= 400:
        raise HTTPError(r.status, raw[:200].decode(errors="replace"))
    return json.loads(raw) if raw else None
