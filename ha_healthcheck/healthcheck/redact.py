"""Strip secrets and personal data before anything leaves the customer's machine."""
import re

_PATTERNS = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<email>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<ip>"),
    (re.compile(r"\b(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}\b"), "<mac>"),
    (re.compile(r"https?://[^\s\"')\]]+"), "<url>"),
    (re.compile(r"\b\d{3}-\d{2}-\d{3}\b"), "<pairing-code>"),  # HomeKit setup codes
    (re.compile(r"eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}"), "<jwt>"),
    (re.compile(r"(?i)(token|password|api[_-]?key|secret)[\"']?\s*[:=]\s*[\"']?[^\s\"',}]+"), r"\1=<redacted>"),
]

# Attributes that routinely carry location or account data.
_DROP_ATTRS = {"latitude", "longitude", "gps_accuracy", "entity_picture", "access_token", "token", "address"}


def scrub(value):
    if isinstance(value, str):
        for pat, repl in _PATTERNS:
            value = pat.sub(repl, value)
        return value
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items() if k not in _DROP_ATTRS}
    return value
