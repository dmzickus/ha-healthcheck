"""Known self-hosted images. Decides what a container may be called in the payload.

A container is named after its image only when the image is on this list (public, well known).
Anything else becomes "custom app <hash>", so private images and container names never leave.
Download clients and VPN containers get generic labels on purpose.
"""
import hashlib
import re

# substring of the image repo (lowercase) -> label
KNOWN = [
    ("immich-machine-learning", "Immich ML"), ("immich-server", "Immich"), ("immich-app/postgres", "Immich Postgres"),
    ("tensorchord/pgvecto-rs", "Immich Postgres"), ("valkey", "Valkey"), ("redis", "Redis"),
    ("jellyfin", "Jellyfin"), ("jellyseerr", "Jellyseerr"), ("seerr", "Seerr"), ("overseerr", "Overseerr"),
    ("sonarr", "Sonarr"), ("radarr", "Radarr"), ("lidarr", "Lidarr"), ("prowlarr", "Prowlarr"), ("readarr", "Readarr"),
    ("bazarr", "Bazarr"), ("tdarr", "Tdarr"), ("maintainerr", "Maintainerr"), ("cleanuparr", "Cleanuparr"),
    ("recyclarr", "Recyclarr"), ("flaresolverr", "FlareSolverr"), ("navidrome", "Navidrome"),
    ("audiobookshelf", "Audiobookshelf"), ("plex", "Plex"), ("tautulli", "Tautulli"), ("emby", "Emby"),
    ("home-assistant", "Home Assistant"), ("homeassistant", "Home Assistant"), ("mosquitto", "Mosquitto"),
    ("zigbee2mqtt", "Zigbee2MQTT"), ("esphome", "ESPHome"), ("node-red", "Node-RED"),
    ("nextcloud", "Nextcloud"), ("paperless", "Paperless-ngx"), ("vaultwarden", "Vaultwarden"),
    ("pihole", "Pi-hole"), ("adguard", "AdGuard Home"), ("unbound", "Unbound"),
    ("nginx-proxy-manager", "Nginx Proxy Manager"), ("traefik", "Traefik"), ("caddy", "Caddy"), ("nginx", "nginx"),
    ("cloudflared", "cloudflared"), ("tailscale", "Tailscale"), ("portainer", "Portainer"), ("dockge", "Dockge"),
    ("watchtower", "Watchtower"), ("diun", "Diun"), ("whats-up-docker", "WUD"), ("dozzle", "Dozzle"),
    ("uptime-kuma", "Uptime Kuma"), ("beszel", "Beszel"), ("netdata", "Netdata"), ("homepage", "Homepage"),
    ("homarr", "Homarr"), ("grafana", "Grafana"), ("prometheus", "Prometheus"), ("influxdb", "InfluxDB"),
    ("postgres", "Postgres"), ("mariadb", "MariaDB"), ("mysql", "MySQL"), ("mongo", "MongoDB"),
    ("syncthing", "Syncthing"), ("filebrowser", "File Browser"), ("gitea", "Gitea"), ("forgejo", "Forgejo"),
    ("frigate", "Frigate"), ("scrutiny", "Scrutiny"), ("socket-proxy", "socket proxy"),
    ("stack-check", "Stack Check"), ("notifiarr", "Notifiarr"), ("romm", "RomM"),
    # generic on purpose
    ("qbittorrent", "download client"), ("transmission", "download client"), ("deluge", "download client"),
    ("sabnzbd", "download client"), ("nzbget", "download client"), ("jackett", "indexer proxy"),
    ("gluetun", "VPN"), ("wireguard", "VPN"), ("openvpn", "VPN"),
]

# Containers that legitimately need the Docker socket.
SOCK_OK = {"socket proxy", "Portainer", "Dockge", "Watchtower", "Diun", "WUD", "Dozzle", "Traefik", "Homepage",
           "Homarr", "Stack Check", "Notifiarr", "Beszel", "Netdata", "Caddy", "Uptime Kuma"}
# Container ports that shouldn't be published to the whole network.
DB_PORTS = {"5432/tcp": "Postgres", "6379/tcp": "Redis/Valkey", "3306/tcp": "MySQL/MariaDB", "27017/tcp": "MongoDB",
            "2375/tcp": "Docker API"}
# Apps that publish breaking releases often enough that :latest is a trap.
PIN_THESE = {"Immich", "Immich ML", "Immich Postgres"}


def repo(image: str) -> str:
    img = (image or "").lower().split("@")[0]
    return re.sub(r":[^/]+$", "", img)


def tag(image: str) -> str:
    img = (image or "").split("@")[0]
    m = re.search(r":([^/:]+)$", img)
    return m.group(1) if m else "latest"


def label(image: str, name: str = "") -> str:
    r = repo(image)
    for sub, lab in KNOWN:
        if sub in r:
            return lab
    return "custom app " + hashlib.sha256((r + "|" + name).encode()).hexdigest()[:6]
