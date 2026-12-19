import json
import os
import sys
from pathlib import Path
from unittest import mock

HERE = Path(__file__).parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent.parent / "ha_healthcheck"), str(HERE)]

import fake_stack as F  # noqa: E402
from stackcheck import analyze, payload, radar, redact  # noqa: E402
from stackcheck.collect import arr, docker, immich, jellyfin  # noqa: E402


def collect_fake():
    with mock.patch.dict(os.environ, F.ENV, clear=False), \
         mock.patch.object(docker, "docker", F.docker), \
         mock.patch.object(immich, "request", F.request), \
         mock.patch.object(jellyfin, "request", F.request), \
         mock.patch.object(arr, "request", F.request):
        from stackcheck.collect import collect
        raw = collect(with_radar=False)
    raw["radar"] = radar.collect(raw, fetch=lambda app: F.RELEASES.get(app, []))
    return raw


def test_nothing_sensitive_leaves():
    raw = collect_fake()
    p = json.dumps(payload.build(raw))
    for s in F.SECRETS:
        assert s.lower() not in p.lower(), f"leaked: {s}"
    # API keys too
    assert F.ENV["IMMICH_API_KEY"] not in p


def test_collectors_drop_titles_at_source():
    raw = json.dumps(collect_fake())
    for s in ("Oppenheimer", "Severance", "1337x", "Grandma's 90th", "/mnt/media/movies"):
        assert s not in raw, s


def test_findings_cover_the_mess():
    raw = collect_fake()
    a = analyze.analyze(raw, now=F.NOW)
    titles = [f["title"] for f in a["findings"]]
    joined = "\n".join(titles)
    for want in ("crash-looping", "failing healthchecks", "out of memory", "stopped with an error",
                 "floating tag", "can control Docker", "running privileged", "open to the whole network",
                 "Immich machine learning is down", "failed Immich jobs", "queue stuck", "paused",
                 "Photo storage 91% full", "backups are turned off", "waiting for a restart", "task failed",
                 "plugin broken", "3 indexers temporarily disabled", "root folder", "downloads stuck",
                 "no recent built-in backup", "Media disk 7% free", "reclaim", "breaking changes"):
        assert want in joined, want
    # A custom image is anonymised, and the download client/VPN are generic.
    details = "\n".join(f["detail"] for f in a["findings"])
    assert "custom app" in details and "download client" in details
    assert a["services"]["immich"] == "2.1.0"
    assert 0 <= a["score"] < 40
    assert "(s)" not in joined and "1 container crash-looping" in joined
    # Root folder problem reported once per app, not twice.
    assert sum("root folder" in t for t in titles) == 2
    # Same disk reported twice by Sonarr and Radarr -> one finding.
    assert sum("Media disk" in t for t in titles) == 1


def test_fixed_text_survives_redaction():
    """The analyzer's own wording must not contain anything redaction mangles."""
    a = analyze.analyze(collect_fake(), now=F.NOW)
    for f in a["findings"]:
        for k in ("title", "fix"):
            assert redact.scrub(f[k]) == f[k], f[k]


def test_radar():
    r = radar.assess("immich", "2.1.0", F.RELEASES["immich"])
    assert r["verdict"] == "read_first" and r["latest"] == "3.0.0" and r["behind"] == 2
    assert r["breaking_in"] == ["3.0.0"]
    assert r["notes"]["3.0.0"][0].startswith("The `IMMICH_MACHINE_LEARNING_URL` default changed")
    assert "@someone" not in json.dumps(r)
    assert radar.assess("sonarr", "4.0.10.2544", F.RELEASES["sonarr"])["verdict"] == "current"
    rr = radar.assess("radarr", "5.26.2.10099", F.RELEASES["radarr"])
    assert rr["verdict"] == "behind" and rr["behind"] == 3
    assert radar.vtuple("10.11.5ubu2404-ls12") == (10, 11, 5)
    # Jellyfin version from the API wins over the image label.
    assert radar.running_versions(collect_fake())["jellyfin"] == "10.10.7"


def test_basic_report_renders():
    md = payload.basic_report(payload.build(collect_fake()))
    assert "Stack Radar" in md and "read first" in md and "Fix now" in md


def test_healthy_stack_scores_high():
    raw = {"docker": {"containers": [], "images": {}, "df": {}, "info": {}}, "radar": {}}
    assert analyze.analyze(raw, now=F.NOW)["score"] == 100


def test_unreachable_sources_are_reported_not_scored_perfect():
    raw = {"docker": {"containers": [], "errors": ["containers: refused"]},
           "immich": {"errors": ["version: 401"]}, "jellyfin": {"errors": ["info: timeout"]}, "radar": {}}
    a = analyze.analyze(raw, now=F.NOW)
    t = [f["title"] for f in a["findings"]]
    assert t[:3] == ["Couldn't read Docker", "Couldn't reach Immich", "Couldn't reach Jellyfin"]
    assert a["score"] < 100
    assert payload.build(raw)["coverage"] == {"docker": False, "immich": False, "jellyfin": False, "arr": []}
