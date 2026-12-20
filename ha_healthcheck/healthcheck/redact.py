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


# People's names (from Home Assistant's person entities), set by people_from_states().
# Entity and device names often carry them ("Dylan's Echo", "coles_humidifier").
_PEOPLE: list = []


def people_from_states(states) -> int:
    """Learn the household's names from person.* entities so scrub() can hide them."""
    names = set()
    for s in states or []:
        eid = (s or {}).get("entity_id", "") if isinstance(s, dict) else ""
        if not eid.startswith("person."):
            continue
        names.add(eid.split(".", 1)[1])
        friendly = ((s.get("attributes") or {}).get("friendly_name") or "").strip()
        if friendly:
            names.add(friendly)
            names.update(friendly.split())
    words = sorted({n.lower() for n in names if len(n) >= 3 and re.fullmatch(r"[\w-]+", n)}, key=len, reverse=True)
    _PEOPLE[:] = [re.compile(r"(?<![a-z0-9])" + re.escape(w) + r"(?=(?:['\u2019_]?s)?(?![a-z0-9]))", re.I)
                  for w in words]
    return len(_PEOPLE)


def scrub(value):
    if isinstance(value, str):
        for pat, repl in _PATTERNS:
            value = pat.sub(repl, value)
        for pat in _PEOPLE:
            value = pat.sub("<person>", value)
        return value
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items() if k not in _DROP_ATTRS}
    return value
