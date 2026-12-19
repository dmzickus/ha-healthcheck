"""Gather everything configured. Each source is optional and failures are recorded, not fatal."""
from . import arr, docker, immich, jellyfin


def collect(with_radar: bool = True) -> dict:
    raw: dict = {}
    for name, mod in (("docker", docker), ("immich", immich), ("jellyfin", jellyfin), ("arr", arr)):
        try:
            raw[name] = mod.collect()
        except Exception as e:  # a dead service shouldn't kill the whole check
            raw[name] = {"errors": [str(e)[:200]]} if name != "arr" else {}
    if with_radar:
        from .. import radar
        raw["radar"] = radar.collect(raw)
    return raw
