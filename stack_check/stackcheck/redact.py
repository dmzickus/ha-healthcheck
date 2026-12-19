"""Last line of defence before sending. The real protection is upstream: collectors drop titles,
paths and messages, and the analyzer only writes fixed text. This scrubs anything that slipped."""
import re

try:  # shared with the HA add-on when both are in the image
    from healthcheck.redact import scrub as _base
except Exception:  # pragma: no cover
    _base = None

_EXTRA = [
    (re.compile(r"(?<![\w.])/(?:mnt|srv|media|data|home|opt|volume\d*|share|config|downloads|storage)(?:/[^\s,;:)\"']*)?"), "<path>"),
    (re.compile(r"\b[A-Za-z]:\\[^\s,;\"']*"), "<path>"),
    (re.compile(r"\b[0-9a-f]{40,64}\b"), "<id>"),
    (re.compile(r"\b(?:[a-z0-9-]+\.)+(?:lan|local|home|internal|ts\.net)\b", re.I), "<host>"),
]


def _str(s: str) -> str:
    s = s.replace("127.0.0.1", "\x00LOOP\x00")  # loopback is advice, not an address of theirs
    if _base:
        s = _base(s)
    for pat, repl in _EXTRA:
        s = pat.sub(repl, s)
    return s.replace("\x00LOOP\x00", "127.0.0.1")


def scrub(value, _key: str | None = None):
    if isinstance(value, str):
        # Release-note URLs are public and useful; keep them.
        if _key == "url" and value.startswith("https://github.com/"):
            return value
        return _str(value)
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub(v, k) for k, v in value.items()}
    return value
