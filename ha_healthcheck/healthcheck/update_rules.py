"""Update Radar for everything Home Assistant can update: Safe / Read this first / Wait.

The one copy of these rules. dmzickus/ha-healthcheck vendors this file byte for byte as
ha_healthcheck/healthcheck/update_rules.py; a test in each repo pins its SHA-256, so changing
one without the other fails. Pure standard library: no network, no clock, no AI.

Release notes are untrusted text. What they say can only make a verdict stricter: every rule that
reads them adds a reason to wait or read. "Safe" needs readable notes for every version in between
AND no reason from anywhere, and text that claims to be safe counts for nothing. One exception, for
Home Assistant's and ESPHome's own releases only: a security fix turns "too new" into "read this first",
because waiting is the bigger risk.
"""
import re
import unicodedata

RULES_VERSION = 2
FRESH_DAYS = 2          # younger than this: let other people find the bugs
ABANDONED_DAYS = 365    # no activity for this long
MAX_NOTES = 200_000     # characters looked at; longer notes count as incomplete
MAX_LINE = 4_000

SAFE, READ, WAIT = "safe", "read", "wait"
LABEL = {SAFE: "Safe", READ: "Read this first", WAIT: "Wait"}
_RANK = {SAFE: 0, READ: 1, WAIT: 2}


# ---------- versions ----------
def vtuple(v) -> tuple:
    """Leading numbers of a version ('v0.3.3.2-TheBigFix' -> (0, 3, 3, 2)); () if it isn't one."""
    m = re.match(r"[vV]?\.?(\d{1,9}(?:\.\d{1,9}){0,5})(?![0-9a-fA-F]*[a-fA-F][0-9a-fA-F]{3})", str(v or "").strip())
    if not m:
        return ()
    t = tuple(int(x) for x in m.group(1).split("."))
    return t if len(t) > 1 or t[0] < 100_000 else ()


def cmp_versions(a, b):
    """-1 / 0 / 1, or None when they can't be compared."""
    x, y = vtuple(a), vtuple(b)
    if not x or not y:
        return None
    n = max(len(x), len(y))
    x, y = x + (0,) * (n - len(x)), y + (0,) * (n - len(y))
    return (x > y) - (x < y)


def is_prerelease(v) -> bool:
    return bool(re.search(r"\d[.-]?(?:a|b|rc|alpha|beta|dev|pre)[.-]?\d*(?![a-z])", str(v or ""), re.I))


def major_jump(old, new) -> bool:
    x, y = vtuple(old), vtuple(new)
    if not x or not y or y[0] <= x[0]:
        return False
    return not (x[0] >= 2000 and y[0] >= 2000)   # 2026.x -> 2027.x is just a new year


# ---------- reading the notes ----------
_ZERO_WIDTH = re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufe00-\ufe0f\ufeff]")
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_TAG = re.compile(r"</?[a-zA-Z][^<>]{0,300}>")
_LINK = re.compile(r"!?\[([^\[\]]{0,300})\]\([^()\s]{0,600}(?:\([^()\s]{0,200}\))?\)")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
_NOT_BREAKING = re.compile(r"(?:there are )?(?:no|none|zero)(?: known)? breaking[ -]changes?(?: in this (?:release|version))?|breaking[ -]changes?\W+(?:none|no|n/?a)", re.I)

_BREAKING = [re.compile(p, re.I) for p in (
    r"\bbreaking\b",
    r"\bbackwards?[ -]?incompatible|\b(?:not|isn't|no longer) (?:backwards?|backward)[ -]compatible|\bincompatible with (?:previous|older|earlier)",
    r"^\W*(?:feat|fix|refactor|chore|perf|build)(?:\([^)]{0,60}\))?!:",
    r"\baction required\b|\bmanual (?:action|migration|step|intervention)s?\b|\bmigration (?:is )?(?:required|needed|guide)\b",
    r"\b(?:you|users?) (?:must|need to|have to|will (?:need|have) to|should)\b",
    r"\b(?:must|needs? to|has to|have to) be (?:re-?(?:added|configured|created|installed|authenticated)|updated|changed|migrated|removed|deleted|renamed)\b",
    r"\b(?:delete|remove|re-?add|re-?create|re-?configure|re-?install|re-?authenticate) (?:and re-?add )?(?:the|your|this) (?:integration|entry|config|device|card|entit)",
    r"\b(?:drop(?:s|ped)?|remov(?:e|es|ed)|end(?:s|ed)?) support (?:for|of)\b|\bno longer supports?\b|\bis no longer supported\b",
    r"\b(?:entit(?:y|ies)|entity[ _]ids?|unique[ _]ids?|services?|actions?|attributes?|sensors?|options?)\b[^.\n]{0,40}\b(?:(?:was|were|is|are|been|now|get|gets) )(?:now )?(?:renamed|removed|deleted)\b",
    r"\brenamed? (?:the |all )?(?:entit|service|action|attribute|option|domain|sensor)",
    r"\bmake sure (?:to|you|that|your)\b|\bremember to\b|\breminder\b|\[!(?:important|warning|caution)\]|\bimportant:|\bbefore (?:updating|upgrading|you (?:update|upgrade))\b",
    r"\bknown (?:bug|issue|problem)s?\b|\bdo not (?:update|upgrade|install)\b|\bdon't (?:update|upgrade|install)\b",
)]
_WARN_SIGN = "\u26a0"
_SECURITY = re.compile(r"\bsecurity (?:fix|issue|vulnerab|update|patch|advisor|problem|release|bug)|\bvulnerabilit|\bCVE-\d{4}|\bGHSA-", re.I)
_ALERT = re.compile(r"<ha-alert\b[^>]{0,200}>.{0,2000}?</ha-alert>", re.S)      # Home Assistant's own boxes, not the project's words
_MIN_HA = [re.compile(p, re.I) for p in (
    r"\brequires?\b[^.\n]{0,40}?\b(?:home[ -]?assistant|ha)\b(?: core)?(?: version)?\s*[:>=v ]{0,5}\s*(20\d\d\.\d{1,2}(?:\.\d{1,2})?)",
    r"\bmin(?:imum|imal)?\b[^.\n]{0,40}?\b(?:home[ -]?assistant|ha)\b[^0-9\n]{0,30}(20\d\d\.\d{1,2}(?:\.\d{1,2})?)",
    r"\b(?:home[ -]?assistant|ha)\b(?: core)?(?: version)?\s*(20\d\d\.\d{1,2}(?:\.\d{1,2})?)\s*(?:\+|or (?:later|newer|higher|above)|is (?:now )?(?:the )?(?:required|minimum))",
    r"\b(?:home[ -]?assistant|ha)\b(?: core)?(?: version)?\s*>=\s*(20\d\d\.\d{1,2}(?:\.\d{1,2})?)",
)]
# A line made only of these words says nothing about what changed.
_VAGUE = set("""a all and any are as assets big bug bugfix bugfixes bugs bump bumped change changed changelog changes check checked
cleanup cleanups code commit commits detail details enhancement enhancements few first fix fixed fixes for full general hacs history
hotfix improvement improvements improve improved in info initial internal is just latest log lots maintenance manifest many md minor misc
miscellaneous more new none note notes nothing of other patch performance please polish quick read readme refactor refactoring release
released releases s see several small some stability stuff tbd the things this tiny to todo tweak tweaks typo typos under update updated
updates various version what wip with yaml json here list below above""".split())
_CHORE = re.compile(r"\b(?:made their first contribution|full changelog|detailed changes|release notes generated|pre-commit autoupdate|"
                    r"translations? updates?|hosted weblate|localization)\b|^\W*(?:bump\b.{0,120}\bfrom\b|chore\(deps)", re.I)
_ENGLISH = {"the", "and", "for", "with", "when", "fix", "fixed", "fixes", "add", "adds", "added", "now", "from", "this", "that",
            "support", "of", "to", "by", "use", "allow", "improve", "improved", "remove", "removed", "require", "update", "updated"}


def _fold(text: str) -> str:
    """Undo tricks that hide a word from the rules: zero-width characters, full-width letters."""
    return _ZERO_WIDTH.sub("", unicodedata.normalize("NFKC", text))


def _mixed_script(word: str) -> bool:
    """'brеaking' with a Cyrillic е: Latin mixed with look-alike letters in one word."""
    latin = other = False
    for ch in word:
        if ch.isalpha() and not ch.isascii():
            name = unicodedata.name(ch, "")
            other = other or name.startswith(("CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE", "LISU", "COPTIC"))
        elif ch.isalpha():
            latin = True
    return latin and other


def plain(line: str) -> str:
    """A Markdown/HTML line as bare text, without links, authors or commit ids."""
    s = _LINK.sub(r"\1", _LINK.sub(r"\1", line))
    s = _URL.sub("", _TAG.sub("", s))
    s = re.sub(r"\(?\s*#\d+\)?|\b[0-9a-f]{7,40}\b|\bby\s+\[?@[\w\[\]\-\\]+", " ", s)
    s = re.sub(r"[*`~]+", "", s)              # joined, so **brea**king is still one word
    s = re.sub(r"__|(?<![^\W_])_|_(?![^\W_])", "", s)   # _emphasis_, not entity_ids
    s = re.sub(r"[>#|]+", " ", s)
    s = re.sub(r"\(\s*(?:in|by|[,\s])*\s*\)|\s(?:in|by)\s*$", " ", s)
    return re.sub(r"\s+", " ", s).strip(" -+\u2022\t").strip()


def read_notes(text) -> dict:
    """What the rules take from one release's notes: usable, breaking lines, minimum HA version, oddities."""
    out = {"usable": False, "breaking": [], "min_ha": None, "odd": False, "foreign": False, "cut": False, "security": False}
    if not isinstance(text, str) or not text.strip():
        return out
    if len(text) > MAX_NOTES:
        text, out["cut"] = text[:MAX_NOTES], True
    text = _fold(_COMMENT.sub(" ", _ALERT.sub(" ", text.replace("\r\n", "\n").replace("\r", "\n"))))
    under, words, useful, need = None, [], 0, None
    for raw in text.split("\n"):
        if len(raw) > MAX_LINE:
            raw, out["cut"] = raw[:MAX_LINE], True
        line = plain(raw)
        level = len(raw.lstrip()) - len(raw.lstrip().lstrip("#"))
        heading = 0 < level <= 6
        if heading and under is not None and level <= under:
            under = None
        if not line:
            continue
        for w in line.split():
            if _mixed_script(w):
                out["odd"] = True
        harmless = bool(_NOT_BREAKING.fullmatch(line.strip(" .!:-")))
        hit = not harmless and (_WARN_SIGN in raw or any(p.search(line) for p in _BREAKING))
        if heading:
            if re.search(r"\bbreaking\b|\bincompatib", line, re.I) and not harmless:
                under = level          # what's listed below is what breaks; an empty heading is just a template
                continue
        elif under is not None and not harmless and re.sub(r"\W", "", line).lower() not in ("none", "na", "no", "nothing"):
            hit = True
        out["security"] = out["security"] or bool(_SECURITY.search(line))
        if hit and len(out["breaking"]) < 8:
            out["breaking"].append(line if len(line) <= 200 else line[:199].rstrip() + "\u2026")
        for p in _MIN_HA:
            for m in p.finditer(line):
                if need is None or cmp_versions(m.group(1), need) == 1:
                    need = m.group(1)
        if heading or harmless or _CHORE.search(line) or {w.lower() for w in re.findall(r"[^\W\d_]+", line)} <= _VAGUE:   # "no breaking changes" tells us nothing
            continue
        ws = re.findall(r"[^\W\d_]{2,}", line)
        words += ws
        if len(ws) >= 3 or (ws and any(len(w) >= 12 and not w.isascii() for w in ws)):
            useful += 1
    out["min_ha"] = need
    letters = [c for w in words for c in w]
    if letters:
        non_latin = sum(1 for c in letters if not unicodedata.name(c, "LATIN").startswith("LATIN")) / len(letters)
        low = {w.lower() for w in words}
        out["foreign"] = non_latin > 0.3 or (len(words) >= 12 and not low & _ENGLISH)
    out["usable"] = useful > 0 and not out["foreign"]
    return out


def split_notes(text, latest, installed=None) -> dict:
    """Home Assistant joins the notes of every release in between as '# <tag>[  - name]' sections.

    -> {tag: body}. Text without that layout is the newest release's notes only (Home Assistant does
    that when the installed version is more than 5 releases back), so it's returned under `latest`.
    """
    text = text if isinstance(text, str) else ""
    text = text.replace("\r\n", "\n")
    if not has_every_section(text, latest):
        return {str(latest): text}
    out, cur = {}, str(latest)
    for part in re.split(r"\n---\n\s*(?=# \S|\s*$)", "\n" + text):
        m = re.match(r"\s*# (\S+)(?:[^\S\n]{2}- [^\n]*)?(?:\n|$)", part)
        # A project's own "---" + "# Heading" isn't a new release: only versions in range start a section.
        if m and re.search(r"\d", m.group(1)) and (m.group(1) == str(latest) or cmp_versions(m.group(1), latest) == -1
                                                   and (installed is None or cmp_versions(m.group(1), installed) != -1)):
            cur, part = m.group(1), part[m.end():]
        out[cur] = (out.get(cur, "") + "\n" + part).strip()
    return out


def has_every_section(text, latest) -> bool:
    """True when Home Assistant found the installed version, so nothing in between is missing."""
    return isinstance(text, str) and bool(re.match(r"\s*# " + re.escape(str(latest)) + r"(?:\s{2}- |\s*\n|\s*$)", text))


def split_changelog(text, latest, installed) -> tuple:
    """An app's changelog ('## 1.2.0' headings, newest first) -> ({version: body} after `installed` up to `latest`, complete).

    Complete means nothing in between can be missing: the installed version's own heading (or an older one) is there,
    or `latest` is simply the next version. Some apps only ship their newest entry.
    """
    text = text if isinstance(text, str) else ""
    out, cur, reached = {}, None, False
    for line in text.replace("\r\n", "\n").split("\n"):
        m = re.match(r"\s{0,3}#{1,4}\s*\[?[vV]?(\d+(?:\.\d+)+[\w.+-]*)\]?", line)
        if m:
            v = m.group(1)
            if installed and cmp_versions(v, installed) in (0, -1):
                cur, reached = None, True
            else:
                cur = v if cmp_versions(v, latest) in (0, -1) else None
                if cur is not None:
                    out.setdefault(cur, "")
        elif cur is not None:
            out[cur] += line + "\n"
    if not out:
        return ({str(latest): text} if text.strip() and not reached else {}), False
    return out, reached or len(out) > 1 or next_version(installed, latest)


def next_version(old, new) -> bool:
    """1.4.2 -> 1.4.3, 1.5.0 or 2.0.0: looks like the next one. (A skipped patch would have its own heading in a normal changelog.)"""
    x, y = vtuple(old), vtuple(new)
    if not x or not y:
        return False
    n = max(len(x), len(y))
    x, y = x + (0,) * (n - len(x)), y + (0,) * (n - len(y))
    i = next((i for i in range(n) if x[i] != y[i]), None)
    return i is not None and y[i] == x[i] + 1 and not any(y[i + 1:]) and not (i < n - 1 and x[0] >= 2000 and i == 0)


# ---------- the verdict ----------
def decide(item: dict) -> dict:
    """One pending update -> {verdict, label, why, reasons:[{level, code, text}]}.

    item: installed, latest          versions
          notes {version: text}      notes for the versions after `installed`
          complete                   True if `notes` holds every release in between
          facts {version: {...}}     read_notes()-style facts from the shared list, for versions HA has no notes for
          ha_version, min_ha         running Home Assistant; minimum from the project's manifest
          can_install                Home Assistant's own compatibility answer (True/False/None)
          age_days                   age of the newest release; None = unknown
          idle_days                  days since the project last changed; None = unknown
          removed                    {"type": "critical"|other, "reason": str} if the Marketplace dropped it
          pending_restart, commits   waiting for a restart; follows commits, not releases
          extra [(level, code, text)]  reasons found elsewhere (breaking changes matched to this setup)
          first_seen                 True if age_days counts from when it was first offered here
          age_optional               True if nothing hints that it's new when age_days is None
          no_major                   the first number means nothing (device firmware builds)
          official                   published by Home Assistant or ESPHome themselves (see the security exception)
    """
    why = []

    def add(level, code, text):
        why.append({"level": level, "code": code, "text": text})

    installed, latest = str(item.get("installed") or ""), str(item.get("latest") or "")
    removed = item.get("removed") or None
    if removed and removed.get("type") == "critical":
        add(WAIT, "security", "Pulled from the Marketplace as a security risk. Don't update it; look into removing it.")
    order = cmp_versions(installed, latest)
    if order == 1:
        add(WAIT, "downgrade", f"The offered version ({latest}) is older than yours ({installed}).")

    notes = item.get("notes") or {}
    seen = {v: read_notes(t) for v, t in notes.items()}
    for v, f in (item.get("facts") or {}).items():
        if v not in seen or not str(notes.get(v) or "").strip():
            seen[v] = {**read_notes(""), **f}

    need = item.get("min_ha")
    for f in seen.values():
        if f["min_ha"] and (not vtuple(need) or cmp_versions(f["min_ha"], need) == 1):
            need = f["min_ha"]
    ha = item.get("ha_version")
    too_old = bool(vtuple(need)) and bool(vtuple(ha)) and cmp_versions(ha, need) == -1
    if too_old:
        add(WAIT, "needs_ha", f"Needs Home Assistant {need} or newer; you're on {ha}.")
    elif item.get("can_install") is False:
        add(WAIT, "needs_ha", "Home Assistant says this version doesn't support your Home Assistant yet.")

    age = item.get("age_days")
    fixes = any(f.get("security") for f in seen.values())
    if fixes and item.get("official"):
        add(READ, "security_fix", "It fixes a security problem, so don't put this one off.")
    elif age is None and item.get("age_optional"):
        add(READ, "age", "Can't tell how long this version has been out. It settles once it's been on offer here for 2 days.")
    elif age is None:
        add(WAIT, "new", "The project changed in the last few days, so this version may be brand new.")
    elif age < FRESH_DAYS:
        first = "First offered here" if item.get("first_seen") else "Released"
        add(WAIT, "new", f"{first} {'today' if age < 1 else 'yesterday'}. Give it {FRESH_DAYS} days so others find the bugs first.")

    if removed and removed.get("type") != "critical":
        if re.search(r"archiv", str(removed.get("reason") or ""), re.I):
            add(READ, "archived", "The project is archived: nobody will fix it if this breaks.")
        else:
            add(READ, "removed", "The project was removed from the Marketplace.")

    breaking = [(v, b) for v, f in seen.items() for b in f["breaking"]]
    if breaking:
        v = breaking[0][0]
        more = f" ({len(breaking)} lines to read)" if len(breaking) > 1 else ""
        add(READ, "breaking", f"The {v} notes mention a change that may need something from you{more}.")
    for level, code, text in item.get("extra") or []:
        add(level, code, text)
    if major_jump(installed, latest) and not item.get("no_major"):
        add(READ, "major", f"Big version jump ({installed} to {latest}).")
    if is_prerelease(latest):
        add(READ, "prerelease", f"{latest} is a test version.")

    if item.get("pending_restart"):
        add(READ, "restart", "The last update is still waiting for a Home Assistant restart. Restart, then check again.")
    bad = [v for v, f in seen.items() if not f["usable"]]
    if any(f["odd"] for f in seen.values()):
        add(READ, "odd", "The notes contain look-alike letters that can hide words. Read them on GitHub.")
    if any(f["foreign"] for f in seen.values()):
        add(READ, "foreign", "The notes aren't in English, so they couldn't be checked.")
    elif not item.get("pending_restart"):
        if item.get("commits") or not seen or len(bad) == len(seen):
            add(READ, "no_notes", "No usable notes: they're missing or don't say what changed.")
        elif bad:
            add(READ, "no_notes", f"No usable notes for {', '.join(bad[:3])}{' and others' if len(bad) > 3 else ''}.")
    if not item.get("complete") and "no_notes" not in {r["code"] for r in why} and not item.get("pending_restart"):
        add(READ, "gap", f"Only the newest notes are available; the versions between {installed} and {latest} couldn't be checked.")
    if any(f["cut"] for f in seen.values()):
        add(READ, "long", "The notes are too long to check completely.")
    if order is None and not item.get("commits"):
        add(READ, "versions", "The version numbers can't be compared.")
    if (item.get("idle_days") or 0) > ABANDONED_DAYS:
        add(READ, "abandoned", "No activity for over a year.")

    verdict = max((r["level"] for r in why), key=_RANK.get, default=SAFE)
    if verdict == SAFE:
        n = len(seen)
        text = "Checked the notes" + (f" of all {n} versions" if n > 1 else "") + "; nothing in them looks like it needs you."
        why.append({"level": SAFE, "code": "ok", "text": text})
    why.sort(key=lambda r: (-_RANK[r["level"]], r["code"] == "age"))     # "can't tell how old" is the least useful thing to lead with
    return {"verdict": verdict, "label": LABEL[verdict], "why": why[0]["text"], "reasons": why,
            "security": fixes, "info": "The notes mention a security fix." if fixes and not item.get("official") else None,
            "quotes": [f"{v}: {b.rstrip(' (')}" for v, b in breaking[:5]], "min_ha": need if vtuple(need) else None}


def standing(item: dict) -> list[dict]:
    """Warnings about an installed project whether or not it has an update."""
    out, removed = [], item.get("removed") or None
    if removed:
        crit = removed.get("type") == "critical"
        arch = bool(re.search(r"archiv", str(removed.get("reason") or ""), re.I))
        out.append({"code": "security" if crit else "archived" if arch else "removed",
                    "text": "Pulled from the Marketplace as a security risk." if crit else
                    "Archived: it won't get fixes anymore." if arch else "Removed from the Marketplace."})
    if (item.get("idle_days") or 0) > ABANDONED_DAYS and not removed:
        out.append({"code": "abandoned", "text": "No activity for over a year."})
    if item.get("pending_restart"):
        out.append({"code": "restart", "text": "Restart Home Assistant to finish its last update."})
    return out


_ORDER = {"plugin": 0, "theme": 0, "template": 0, "integration": 1, "app": 2, "esphome": 3, "device": 4, "supervisor": 5, "os": 6, "core": 7}


def update_order(rows: list[dict]) -> list[str]:
    """A careful order: Safe before Read this first, small things before big ones, Home Assistant itself last. Never Wait."""
    ok = [r for r in rows if r["verdict"] != WAIT]
    ok.sort(key=lambda r: (_RANK[r["verdict"]], _ORDER.get(r.get("category"), 4), str(r.get("name") or "").lower()))
    return [r["repo"] for r in ok]
