"""Stack Radar: "is it safe to pull the new image?" for the apps we know.

Compares the running version (from the app's API, else the image's OCI version label) with
public GitHub releases, and pulls out breaking-change notes from the releases in between.
Release notes are public text, so they can go in the payload.
"""
import os
import re

from .http import request

REPOS = {
    "immich": "immich-app/immich",
    "jellyfin": "jellyfin/jellyfin",
    "sonarr": "Sonarr/Sonarr",
    "radarr": "Radarr/Radarr",
    "lidarr": "Lidarr/Lidarr",
    "prowlarr": "Prowlarr/Prowlarr",
    "readarr": "Readarr/Readarr",
}
BREAKING_HEAD = re.compile(r"^#{1,4}\s.*breaking", re.I)
BREAKING_LINE = re.compile(r"\bbreaking[ -]change|\bBREAKING\b|⚠️", re.I)


def vtuple(v: str | None) -> tuple:
    if not v:
        return ()
    m = re.match(r"v?(\d+(?:\.\d+)*)", str(v).strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def breaking_notes(body: str, limit: int = 5) -> list[str]:
    """Bullet lines under a 'breaking' heading, plus any line that calls itself breaking."""
    notes, inside = [], False
    for line in (body or "").splitlines():
        s = line.strip()
        if s.startswith("#"):
            inside = bool(BREAKING_HEAD.match(s))
            continue
        if not s:
            continue
        if (inside and s[:1] in "-*") or (not inside and s[:1] in "-*" and BREAKING_LINE.search(s)):
            clean = re.sub(r"\s+by @[\w-]+ in https?://\S+", "", s.lstrip("-* ")).strip()
            clean = re.sub(r"\(?https?://\S+\)?", "", clean).strip()
            if clean and clean not in notes:
                notes.append(clean[:220])
        if len(notes) >= limit:
            break
    return notes


def assess(app: str, running: str, releases: list[dict]) -> dict:
    """Pure: releases are GitHub API objects (tag_name, prerelease, draft, body, published_at)."""
    rv = vtuple(running)
    stable = [r for r in releases if not r.get("prerelease") and not r.get("draft") and vtuple(r.get("tag_name"))]
    stable.sort(key=lambda r: vtuple(r["tag_name"]), reverse=True)
    if not stable or not rv:
        return {"running": running, "verdict": "unknown"}
    latest = stable[0]["tag_name"].lstrip("v")
    newer = [r for r in stable if vtuple(r["tag_name"]) > rv]
    if not newer:
        return {"running": running, "latest": latest, "behind": 0, "verdict": "current"}
    breaking = {}
    for r in newer:
        notes = breaking_notes(r.get("body") or "")
        major_jump = vtuple(r["tag_name"])[:1] > rv[:1]
        if notes or major_jump:
            breaking[r["tag_name"].lstrip("v")] = notes or ["New major version: read the full release notes before upgrading."]
    return {
        "running": running, "latest": latest, "behind": len(newer),
        "verdict": "read_first" if breaking else "behind",
        "breaking_in": sorted(breaking, key=vtuple),
        "notes": {k: breaking[k] for k in sorted(breaking, key=vtuple)[:6]},
        "url": f"https://github.com/{REPOS[app]}/releases",
    }


def fetch_releases(app: str) -> list[dict]:
    h = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        h["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    return request(f"https://api.github.com/repos/{REPOS[app]}/releases?per_page=40", h, timeout=20) or []


def running_versions(raw: dict) -> dict:
    v = {}
    for k in ("immich", "jellyfin"):
        if (raw.get(k) or {}).get("version"):
            v[k] = raw[k]["version"]
    for app, a in (raw.get("arr") or {}).items():
        if a.get("version"):
            v[app] = a["version"]
    # Fall back to the image's version label for apps we didn't get an API answer from.
    from . import catalog
    for c in (raw.get("docker") or {}).get("containers") or []:
        lab = catalog.label(c.get("image")).lower()
        ver = (c.get("labels") or {}).get("org.opencontainers.image.version")
        if lab in REPOS and lab not in v and ver and vtuple(ver):
            v[lab] = ver
    return v


def collect(raw: dict, fetch=fetch_releases) -> dict:
    out = {}
    for app, ver in running_versions(raw).items():
        try:
            out[app] = assess(app, ver, fetch(app))
        except Exception as e:
            out[app] = {"running": ver, "verdict": "unknown", "error": str(e)[:120]}
    return out
