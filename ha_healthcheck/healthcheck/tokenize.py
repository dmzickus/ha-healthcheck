"""Reversible scrubbing for the Caretaker agent.

Everything the agent sends to the server goes through Tokenizer.out(): people's names, IPs,
emails, MACs and URLs become numbered tokens (<person1>, <ip2>) and secrets are dropped. The map
from token to real value stays in this add-on. Tool calls coming back go through Tokenizer.back()
before they run, so the model can say "reload <person1>_s_tv" and the add-on acts on the real id.
"""
import re

_SECRET = re.compile(r"(?i)(token|password|passwd|api[_-]?key|secret|bearer)([\"']?\s*[:=]\s*[\"']?)[^\s\"',}]+")
_JWT = re.compile(r"eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}")
_KINDS = [
    ("email", re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")),
    ("url", re.compile(r"https?://[^\s\"')\]]+")),
    ("mac", re.compile(r"\b(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}\b")),
    ("ip", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
]
_TOKEN = re.compile(r"<(person|email|url|mac|ip)(\d+)>")
_DROP_KEYS = {"latitude", "longitude", "gps_accuracy", "entity_picture", "access_token", "token", "address",
              "password", "api_key", "secret"}


def household_names(states) -> list[str]:
    """Names from person.* entities: object ids and friendly names (whole and per word)."""
    names = set()
    for s in states or []:
        if not isinstance(s, dict) or not str(s.get("entity_id", "")).startswith("person."):
            continue
        names.add(s["entity_id"].split(".", 1)[1])
        friendly = str((s.get("attributes") or {}).get("friendly_name") or "").strip()
        if friendly:
            names.add(friendly)
            names.update(friendly.split())
    return sorted({n for n in names if len(n) >= 3 and re.fullmatch(r"[\w-]+", n)}, key=len, reverse=True)


class Tokenizer:
    def __init__(self, names=(), mapping: dict | None = None):
        self.names = list(names)
        self.fwd: dict[str, str] = {}   # real value -> token
        self.rev: dict[str, str] = {}   # token -> real value
        self.count: dict[str, int] = {}
        self.display: dict[str, str] = {}   # person token -> how to write it in prose
        for tok, real in (mapping or {}).items():
            if tok.endswith("~display"):
                self.display[tok[:-8]] = real
            else:
                self._remember(tok, real)
        self._name_res = [re.compile(r"(?<![a-zA-Z0-9])" + re.escape(n) + r"(?=(?:['\u2019_]?s)?(?![a-zA-Z0-9]))", re.I)
                          for n in self.names]

    def _remember(self, tok, real):
        self.fwd[real] = tok
        self.rev[tok] = real
        m = _TOKEN.fullmatch(tok)
        if m:
            self.count[m.group(1)] = max(self.count.get(m.group(1), 0), int(m.group(2)))

    def _tok(self, kind: str, real: str) -> str:
        if real in self.fwd:
            return self.fwd[real]
        n = self.count.get(kind, 0) + 1
        tok = f"<{kind}{n}>"
        self._remember(tok, real)
        return tok

    def mapping(self) -> dict:
        out = dict(self.rev)
        for tok, disp in self.display.items():
            if disp != out.get(tok):
                out[tok + "~display"] = disp
        return out

    # ---- outgoing ----
    def text(self, s: str) -> str:
        s = _JWT.sub("<redacted>", s)
        s = _SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}<redacted>", s)
        for kind, pat in _KINDS:
            s = pat.sub(lambda m, k=kind: self._tok(k, m.group(0)), s)
        for pat in self._name_res:
            # One token per person whatever the case ("Dylan", "dylan"), so the model can't mix up two
            # tokens for one name. back() picks the case from where the token sits (see _restore).
            s = pat.sub(lambda m: self._person(m.group(0)), s)
        return s

    def _person(self, real: str) -> str:
        low = real.lower()
        tok = self.fwd.get(low) or self.fwd.get(real)
        if not tok:
            tok = self._tok("person", low)
        self.display.setdefault(tok, real if real != low else low)
        if real != low and self.display.get(tok) == low:
            self.display[tok] = real
        return tok

    def _restore(self, m, s: str) -> str:
        tok = m.group(0)
        real = self.rev.get(tok)
        if real is None:
            return tok
        if m.group(1) != "person":
            return real
        before = s[m.start() - 1] if m.start() else ""
        after = s[m.end()] if m.end() < len(s) else ""
        # Inside an id or slug (light.<person1>_s_lamp) names are lowercase; in prose, as the owner wrote them.
        if (before and before in "._") or after == "_" or (before.isalnum() and before.islower()):
            return real.lower()
        return self.display.get(tok, real)

    def out(self, v):
        if isinstance(v, str):
            return self.text(v)
        if isinstance(v, list):
            return [self.out(x) for x in v]
        if isinstance(v, dict):
            return {self.text(k) if isinstance(k, str) else k: self.out(x) for k, x in v.items()
                    if not (isinstance(k, str) and k.lower() in _DROP_KEYS)}
        return v

    # ---- incoming ----
    def back(self, v):
        if isinstance(v, str):
            return _TOKEN.sub(lambda m: self._restore(m, v), v)
        if isinstance(v, list):
            return [self.back(x) for x in v]
        if isinstance(v, dict):
            return {self.back(k) if isinstance(k, str) else k: self.back(x) for k, x in v.items()}
        return v

    def unknown_tokens(self, v) -> list[str]:
        """Tokens the model made up (not in our map). Steps using them are refused."""
        found = []

        def walk(x):
            if isinstance(x, str):
                found.extend(t.group(0) for t in _TOKEN.finditer(x) if t.group(0) not in self.rev)
            elif isinstance(x, list):
                for y in x:
                    walk(y)
            elif isinstance(x, dict):
                for k, y in x.items():
                    walk(k)
                    walk(y)
        walk(v)
        return found
