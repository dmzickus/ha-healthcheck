"""F2. config.yaml must pass the Supervisor's add-on schema rules we rely on."""
import re
from pathlib import Path

import yaml

CFG = yaml.safe_load((Path(__file__).parent.parent / "config.yaml").read_text())
TYPES = re.compile(r"^(str|bool|int|float|email|url|port|password|match\(.+\)|list\(.+\)|device(\(.+\))?)(\(\d*,\d*\))?\??$")


def test_required_keys():
    for k in ("name", "version", "slug", "description", "arch"):
        assert CFG.get(k), k
    assert re.fullmatch(r"\d+\.\d+\.\d+", CFG["version"])
    assert re.fullmatch(r"[a-z0-9_]+", CFG["slug"])
    assert set(CFG["arch"]) <= {"armhf", "armv7", "aarch64", "amd64", "i386"}


def test_options_match_schema():
    opts, schema = CFG["options"], CFG["schema"]
    assert set(opts) == set(schema), set(opts) ^ set(schema)
    for k, t in schema.items():
        assert TYPES.match(str(t)), f"{k}: {t}"
        if not str(t).endswith("?") and opts[k] in ("", None):
            raise AssertionError(f"required option {k} has empty default")


def test_caretaker_key_is_secret_and_optional():
    assert CFG["schema"]["caretaker_key"] == "password?"


def test_permissions_are_minimal():
    assert CFG.get("homeassistant_api") is True
    for risky in ("full_access", "host_network", "privileged", "docker_api", "auth_api", "apparmor"):
        assert not CFG.get(risky) or risky == "apparmor" and CFG[risky] is True, risky
    for m in CFG.get("map", []):
        assert m.get("read_only", True), m


def test_ingress_port_matches_server():
    assert CFG["ingress"] is True and CFG["ingress_port"] == 8099
