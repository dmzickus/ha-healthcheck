"""Docker host facts. Read-only endpoints only (works behind socket-proxy with POST=0)."""
from ..http import docker


def collect() -> dict:
    out: dict = {"containers": [], "images": {}, "df": None, "info": None, "errors": []}
    try:
        info = docker("/info")
        out["info"] = {"server_version": info.get("ServerVersion"), "os": info.get("OperatingSystem"),
                       "ncpu": info.get("NCPU"), "mem": info.get("MemTotal"), "driver": info.get("Driver")}
    except Exception as e:
        out["errors"].append(f"info: {e}")
    try:
        for img in docker("/images/json"):
            out["images"][img["Id"]] = {"created": img.get("Created"), "size": img.get("Size"),
                                        "tags": img.get("RepoTags") or [], "containers": img.get("Containers")}
    except Exception as e:
        out["errors"].append(f"images: {e}")
    try:
        df = docker("/system/df")
        out["df"] = {
            "dangling_bytes": sum(i.get("Size", 0) for i in df.get("Images") or [] if not i.get("RepoTags") or i["RepoTags"] == ["<none>:<none>"]),
            "unused_volumes": sum(1 for v in df.get("Volumes") or [] if (v.get("UsageData") or {}).get("RefCount") == 0),
            "unused_volume_bytes": sum(max(0, (v.get("UsageData") or {}).get("Size", 0)) for v in df.get("Volumes") or []
                                       if (v.get("UsageData") or {}).get("RefCount") == 0),
            "build_cache_bytes": sum(b.get("Size", 0) for b in df.get("BuildCache") or [] if not b.get("InUse")),
        }
    except Exception as e:
        out["errors"].append(f"df: {e}")
    try:
        listing = docker("/containers/json", query={"all": "1"})
    except Exception as e:
        out["errors"].append(f"containers: {e}")
        return out
    for c in listing:
        try:
            d = docker(f"/containers/{c['Id']}/json")
        except Exception as e:
            out["errors"].append(f"inspect: {e}")
            continue
        st = d.get("State") or {}
        hc = d.get("HostConfig") or {}
        cfg = d.get("Config") or {}
        ports = []
        for cport, binds in ((d.get("NetworkSettings") or {}).get("Ports") or {}).items():
            for b in binds or []:
                ports.append({"container": cport, "host_ip": b.get("HostIp"), "host_port": b.get("HostPort")})
        mounts = d.get("Mounts") or []
        out["containers"].append({
            "id": d["Id"],
            "name": (d.get("Name") or "").lstrip("/"),
            "image": cfg.get("Image") or c.get("Image"),
            "image_id": d.get("Image"),
            "labels": {k: v for k, v in (cfg.get("Labels") or {}).items()
                       if k in ("org.opencontainers.image.version", "org.opencontainers.image.source",
                                "com.docker.compose.project", "com.docker.compose.service")},
            "state": st.get("Status"),
            "health": (st.get("Health") or {}).get("Status"),
            "exit_code": st.get("ExitCode"),
            "started_at": st.get("StartedAt"),
            "finished_at": st.get("FinishedAt"),
            "oom_killed": st.get("OOMKilled"),
            "restart_count": d.get("RestartCount") or 0,
            "restart_policy": (hc.get("RestartPolicy") or {}).get("Name"),
            "privileged": bool(hc.get("Privileged")),
            "network_mode": hc.get("NetworkMode"),
            "has_healthcheck": bool((cfg.get("Healthcheck") or {}).get("Test")) and cfg["Healthcheck"]["Test"] != ["NONE"],
            "docker_sock": any(m.get("Source", "").endswith("docker.sock") for m in mounts),
            "docker_sock_rw": any(m.get("Source", "").endswith("docker.sock") and m.get("RW") for m in mounts),
            "mem_limit": hc.get("Memory") or 0,
            "ports": ports,
        })
    return out
