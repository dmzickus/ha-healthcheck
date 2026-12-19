"""Plain-language rewrites of *arr health checks, keyed by the check's `source`.

We never forward the app's own message (it names indexers, clients and paths). Each entry is
(title template, fix). `{n}` is the number of items the original message listed, `{app}` the app.
"""

CHECKS = {
    "IndexerStatusCheck": ("{n} indexer(s) temporarily disabled after failures",
                           "Open Settings > Indexers (or Prowlarr) and test each one. If the site is down, wait; if it blocks your IP, route the app through your VPN or use a FlareSolverr proxy."),
    "IndexerLongTermStatusCheck": ("{n} indexer(s) failing for over 6 hours",
                                   "Test them in Prowlarr. Remove indexers that stay dead so searches stop timing out."),
    "IndexerRssCheck": ("No indexers with RSS enabled", "Enable RSS on at least one indexer, or new releases won't be picked up automatically."),
    "IndexerSearchCheck": ("No indexers available for search", "Enable automatic/interactive search on at least one indexer."),
    "IndexerDownloadClientCheck": ("{n} indexer(s) point at a download client that doesn't exist", "Edit those indexers and pick a valid download client."),
    "IndexerJackettAllCheck": ("Indexer uses Jackett's 'all' endpoint", "Add Jackett indexers one by one; 'all' hides which one failed and breaks paging."),
    "IndexerNoDefinitionCheck": ("{n} indexer(s) have no definition anymore", "Update Prowlarr; the indexer definition was removed or renamed."),
    "IndexerVIPCheck": ("{n} indexer VIP status expiring or expired", "Renew the VIP or remove the indexer."),
    "DownloadClientCheck": ("Can't reach a download client", "Check the download client container is running, and that the host/port in Settings > Download Clients matches (container name, not localhost, between containers)."),
    "DownloadClientStatusCheck": ("{n} download client(s) failing", "Test them in Settings > Download Clients; usually the client is down or its password changed."),
    "DownloadClientRootFolderCheck": ("Download client saves into a library folder", "Point the client's download folder outside your media library, or imports will fight with the downloads."),
    "DownloadClientSortingCheck": ("Download client sorting is on", "Turn off sorting in the download client for this category; it moves files before {app} can import them."),
    "DownloadClientRemovesCompletedDownloadsCheck": ("Download client deletes completed downloads", "Turn that off in the client and let {app} handle cleanup, or imports can fail."),
    "RemotePathMappingCheck": ("Download paths don't match between {app} and the download client", "Mount the downloads folder at the same path in both containers, or add a Remote Path Mapping."),
    "ImportMechanismCheck": ("Completed download handling is off", "Enable it in Settings > Download Clients so finished downloads get imported."),
    "RootFolderCheck": ("{n} library item(s) point at a missing root folder", "Check the media volume is mounted in the container, or move those items to an existing root folder."),
    "MountCheck": ("A library folder is mounted read-only", "Remove ':ro' from that volume in your compose file; {app} needs to write imports."),
    "RecyclingBinCheck": ("Recycling bin folder is missing or not writable", "Fix the path in Settings > Media Management, or clear it to delete permanently."),
    "ImportListStatusCheck": ("{n} import list(s) failing", "Open Settings > Import Lists and test them; an expired token is the usual cause."),
    "ImportListRootFolderCheck": ("{n} import list(s) use a missing root folder", "Edit the import list's root folder."),
    "NotificationStatusCheck": ("{n} notification(s) failing", "Open Settings > Connect and test them; webhook URLs and tokens go stale."),
    "ApplicationStatusCheck": ("{n} app(s) Prowlarr syncs to are unreachable", "In Prowlarr > Settings > Apps, test each app; the URL or API key changed."),
    "ApplicationLongTermStatusCheck": ("{n} synced app(s) unreachable for over 6 hours", "Fix or remove them in Prowlarr > Settings > Apps."),
    "UpdateCheck": ("Update available, or the update folder isn't writable", "Pull the newer image (read the release notes first). Built-in updates don't apply in Docker."),
    "ProxyCheck": ("The configured proxy isn't working", "Fix or remove the proxy in Settings > General."),
    "ProxyFailedTestCheck": ("The configured proxy fails its test", "Fix or remove the proxy in Settings > General."),
    "SystemTimeCheck": ("System clock is off", "Fix the host's time sync (NTP); a wrong clock breaks indexer logins."),
    "ApiKeyValidationCheck": ("API key is too short", "Regenerate the API key in Settings > General and update apps that use it."),
    "PackageGlobalMessageCheck": ("Packaging warning from the image maintainer", "Check the image's docs; the build you run may be deprecated."),
    "MonoVersionCheck": ("Outdated runtime", "Switch to a current image (v4+)."),
    "AppDataLocationCheck": ("App data folder is inside the install folder", "Give the config folder its own volume."),
}


def rewrite(app: str, source: str, n: int) -> tuple[str, str]:
    t = CHECKS.get(source)
    name = app.capitalize()
    if not t:
        return (f"{name} health check: {source}", f"Open {name} > System > Status to see the full message.")
    title, fix = t
    return (title.format(n=n, app=name), fix.format(n=n, app=name))
