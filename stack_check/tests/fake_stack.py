"""A fake messy stack: API responses as the real apps return them, full of things that must
never leave the house (titles, indexer names, paths, hostnames, private images)."""
from datetime import datetime, timedelta, timezone

NOW = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)


def iso(days):
    return (NOW - timedelta(days=days)).isoformat().replace("+00:00", "Z")


def epoch(days):
    return int((NOW - timedelta(days=days)).timestamp())


SECRETS = [
    "Oppenheimer", "Severance", "Taylor Swift", "1337x", "The Pirate Bay", "RuTracker", "/srv/dev-disk-by-uuid-ada83e07",
    "/mnt/media/movies", "nas-vm.lan", "192.168.20.5", "dmzickus/secret-tool", "dylans-diary", "qbittorrent",
    "gluetun", "Grandma's 90th", "MyLibraryName", "abcd1234efgh5678abcd1234efgh5678",
]


def _c(cid, name, image, state="running", health=None, restart=0, ports=None, sock=False, priv=False,
       hc=True, exit_code=0, policy="unless-stopped", oom=False, version=None, image_id=None):
    return {
        "Id": cid, "Name": "/" + name, "Image": image_id or f"sha256:{cid}",
        "RestartCount": restart,
        "State": {"Status": state, "ExitCode": exit_code, "OOMKilled": oom, "StartedAt": "2026-12-01T03:04:05.123456789Z",
                  **({"Health": {"Status": health}} if health else {})},
        "HostConfig": {"RestartPolicy": {"Name": policy}, "Privileged": priv, "NetworkMode": "media_default", "Memory": 0},
        "Config": {"Image": image, "Labels": ({"org.opencontainers.image.version": version} if version else {}),
                   **({"Healthcheck": {"Test": ["CMD", "true"]}} if hc else {})},
        "Mounts": ([{"Source": "/var/run/docker.sock", "RW": True}] if sock else []) + [{"Source": "/srv/dev-disk-by-uuid-ada83e07/media", "RW": True}],
        "NetworkSettings": {"Ports": ports or {}},
    }


CONTAINERS = [
    _c("a1", "immich_server", "ghcr.io/immich-app/immich-server:release"),
    _c("a2", "immich_machine_learning", "ghcr.io/immich-app/immich-machine-learning:release", state="exited", exit_code=1),
    _c("a3", "immich_postgres", "ghcr.io/immich-app/postgres:14", ports={"5432/tcp": [{"HostIp": "0.0.0.0", "HostPort": "5432"}]}),
    _c("a4", "jellyfin", "lscr.io/linuxserver/jellyfin:10.10.7", priv=True, hc=False),
    _c("a5", "sonarr", "lscr.io/linuxserver/sonarr:latest", hc=False, version="4.0.10.2544-ls260"),
    _c("a6", "radarr", "lscr.io/linuxserver/radarr:latest", health="unhealthy", hc=False),
    _c("a7", "qbittorrent", "lscr.io/linuxserver/qbittorrent:latest", restart=9, hc=False),
    _c("a8", "gluetun", "qmcgaw/gluetun", hc=False),
    _c("a9", "dylans-diary", "ghcr.io/dmzickus/secret-tool:1", sock=True),
    _c("b1", "homepage", "ghcr.io/gethomepage/homepage:latest", sock=True, hc=False),
    _c("b2", "prowlarr", "lscr.io/linuxserver/prowlarr:latest", hc=False, oom=True),
]
IMAGES = [{"Id": f"sha256:{c['Id']}", "Created": epoch(400 if c["Id"] in ("a4", "a8") else 20), "Size": 1, "RepoTags": [c["Config"]["Image"]]}
          for c in CONTAINERS]
DF = {"Images": [{"Size": 5 * 1024 ** 3, "RepoTags": ["<none>:<none>"]}],
      "Volumes": [{"UsageData": {"RefCount": 0, "Size": 3 * 1024 ** 3}}],
      "BuildCache": [{"Size": 1024, "InUse": False}]}


def docker(path, method="GET", query=None):
    if path == "/info":
        return {"ServerVersion": "29.1.0", "OperatingSystem": "Debian GNU/Linux 13", "NCPU": 4, "MemTotal": 16e9, "Driver": "overlay2"}
    if path == "/images/json":
        return IMAGES
    if path == "/system/df":
        return DF
    if path == "/containers/json":
        return [{"Id": c["Id"], "Image": c["Config"]["Image"]} for c in CONTAINERS]
    if path.startswith("/containers/") and path.endswith("/json"):
        cid = path.split("/")[2]
        return next(c for c in CONTAINERS if c["Id"] == cid)
    raise AssertionError(path)


def _arr(app):
    health = [
        {"source": "IndexerStatusCheck", "type": "warning", "message": "Indexers unavailable due to failures: 1337x, The Pirate Bay, RuTracker"},
        {"source": "RootFolderCheck", "type": "error", "message": "Missing root folder: /mnt/media/movies"},
        {"source": "SomeNewCheck", "type": "warning", "message": "Something about nas-vm.lan 192.168.20.5"},
    ]
    return {
        "/system/status": {"version": {"sonarr": "4.0.10.2544", "radarr": "5.26.2.10099"}.get(app, "1.0.0.1")},
        "/health": health,
        "/diskspace": [{"path": "/srv/dev-disk-by-uuid-ada83e07", "freeSpace": 70 * 1024 ** 3, "totalSpace": 1000 * 1024 ** 3},
                       {"path": "/mnt/media/movies", "freeSpace": 70 * 1024 ** 3, "totalSpace": 1000 * 1024 ** 3}],
        "/rootfolder": [{"path": "/mnt/media/movies", "accessible": False, "freeSpace": 1}],
        "/queue?pageSize=500": {"records": [
            {"title": "Oppenheimer.2023.1080p", "trackedDownloadStatus": "warning", "trackedDownloadState": "importPending",
             "statusMessages": [{"title": "Severance S02E01", "messages": ["No files found"]}], "downloadClient": "qbittorrent", "indexer": "1337x"},
        ] * 4},
        "/system/backup": [{"name": "x.zip", "time": iso(30)}],
    }


ROUTES = {}
for app, ver in (("sonarr", "v3"), ("radarr", "v3")):
    for k, v in _arr(app).items():
        ROUTES[f"http://{app}/api/{ver}{k}"] = v
ROUTES.update({
    "http://immich/api/server/version": {"major": 2, "minor": 1, "patch": 0},
    "http://immich/api/queues": [
        {"name": "thumbnailGeneration", "statistics": {"active": 0, "waiting": 0, "failed": 12, "delayed": 0}, "isPaused": False},
        {"name": "smartSearch", "statistics": {"active": 0, "waiting": 4000, "failed": 300, "delayed": 0}, "isPaused": False},
        {"name": "library", "statistics": {"active": 0, "waiting": 0, "failed": 0}, "isPaused": True},
    ],
    "http://immich/api/server/storage": {"diskUsagePercentage": 91.2, "diskSizeRaw": 1, "diskUseRaw": 1},
    "http://immich/api/system-config": {"backup": {"database": {"enabled": False, "keepLastAmount": 14}}},
    "http://jellyfin/System/Info": {"Version": "10.10.7", "HasPendingRestart": True, "HasUpdateAvailable": False,
                                    "ServerName": "nas-vm.lan", "LocalAddress": "http://192.168.20.5:8096"},
    "http://jellyfin/ScheduledTasks": [
        {"Id": "t1", "Key": "RefreshLibrary", "Name": "Scan Media Library", "State": "Idle", "IsHidden": False,
         "LastExecutionResult": {"Status": "Failed", "ErrorMessage": "Access denied /mnt/media/movies/Oppenheimer"}},
        {"Id": "t2", "Key": "Chapter", "Name": "Extract Chapter Images", "State": "Idle", "IsHidden": False,
         "LastExecutionResult": {"Status": "Completed"}},
    ],
    "http://jellyfin/Plugins": [{"Name": "Trailers4Jellyfin", "Version": "1.0", "Status": "Malfunctioned"},
                                {"Name": "Cinema Mode", "Version": "2.0", "Status": "Active"}],
    "http://jellyfin/System/Configuration/encoding": {"HardwareAccelerationType": "qsv"},
    "http://jellyfin/Sessions": [{"UserName": "Grandma", "NowPlayingItem": {"Name": "Grandma's 90th"}}],
})

RELEASES = {
    "immich": [{"tag_name": "v3.0.0", "body": "## 🚨 Breaking Changes\n- The `IMMICH_MACHINE_LEARNING_URL` default changed by @someone in https://github.com/immich-app/immich/pull/1\n## 🐛 Bug fixes\n- stuff"},
               {"tag_name": "v2.2.0", "body": "## 🚀 Features\n- nice"},
               {"tag_name": "v3.1.0-rc.0", "prerelease": True, "body": "## Breaking\n- rc only"},
               {"tag_name": "v2.1.0", "body": ""}],
    "jellyfin": [{"tag_name": "v10.11.5", "body": "### Breaking changes\n- Minimum client versions raised"},
                 {"tag_name": "v10.10.7", "body": ""}],
    "sonarr": [{"tag_name": "v4.0.10.2544", "body": ""}],
    "radarr": [{"tag_name": "v5.27.0.1", "body": "- fixes"}, {"tag_name": "v5.26.3.1", "body": "- fixes"},
               {"tag_name": "v5.26.2.10200", "body": "- fixes"}, {"tag_name": "v5.26.2.10099", "body": ""}],
}

ENV = {"IMMICH_URL": "http://immich", "IMMICH_API_KEY": "abcd1234efgh5678abcd1234efgh5678",
       "JELLYFIN_URL": "http://jellyfin", "JELLYFIN_API_KEY": "k", "SONARR_URL": "http://sonarr", "SONARR_API_KEY": "k",
       "RADARR_URL": "http://radarr", "RADARR_API_KEY": "k", "DOCKER_HOST": "tcp://proxy:2375"}


def request(url, headers=None, method="GET", body=None, timeout=15):
    if url in ROUTES:
        return ROUTES[url]
    from stackcheck.http import HTTPError
    raise HTTPError(404, url)
