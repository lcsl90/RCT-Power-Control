"""Paket der Home-Assistant-App: passt die Beschreibung für den Supervisor zum Programm?"""
import dataclasses
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

from rctcontrol import __version__                       # noqa: E402
from rctcontrol.access import IngressAccess              # noqa: E402
from rctcontrol.homeassistant import AppOptions          # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "home-assistant" / "rct_control"
CONFIG = yaml.safe_load((APP / "config.yaml").read_text(encoding="utf-8"))
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")


def test_versions_agree():
    pyproject = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    assert CONFIG["version"] == __version__ == pyproject.group(1)
    assert f"## {__version__}" in (APP / "CHANGELOG.md").read_text(encoding="utf-8")


def test_identity():
    assert CONFIG["slug"] == APP.name
    assert CONFIG["name"] and CONFIG["description"]
    assert set(CONFIG["arch"]) <= {"aarch64", "amd64"} and CONFIG["arch"]
    image = CONFIG["image"]
    assert image == image.lower() and ":" not in image, "Ohne Tag – der Supervisor hängt die Version an"


def test_options_schema_code_and_translations_agree():
    fields = {f.name for f in dataclasses.fields(AppOptions)}
    assert set(CONFIG["options"]) == set(CONFIG["schema"]) == fields
    assert AppOptions.from_mapping(CONFIG["options"]) == AppOptions(), "Vorgaben weichen vom Code ab"
    for lang in ("de", "en"):
        tr = yaml.safe_load((APP / "translations" / f"{lang}.yaml").read_text(encoding="utf-8"))
        assert set(tr["configuration"]) == fields, lang
        assert all(v["name"] and v["description"] for v in tr["configuration"].values()), lang


def test_ingress_matches_the_server():
    port = int(re.search(r"RCTCONTROL_PORT=(\d+)", DOCKERFILE).group(1))
    assert CONFIG["ingress"] is True and CONFIG["ingress_port"] == port
    assert "ports" not in CONFIG, "Nur über Ingress – kein Port ins Heimnetz"
    assert CONFIG["watchdog"] == f"http://[HOST]:[PORT:{port}]/api/health"
    assert "/api/health" in IngressAccess.PUBLIC_PATHS


def test_image_target_runs_in_homeassistant_mode():
    stage = DOCKERFILE.split(" AS homeassistant", 1)[1].split("\nFROM ", 1)[0]
    assert "RCTCONTROL_HOMEASSISTANT=1" in stage
    assert 'io.hass.type="app"' in stage
    # Standardziel bleibt der eigenständige Container (docker compose)
    assert DOCKERFILE.rstrip().rsplit("\nFROM ", 1)[1].startswith("base AS standalone")


def _png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"{path.name} ist kein PNG"
    return struct.unpack(">II", data[16:24])


def test_icon_and_logo():
    assert _png_size(APP / "icon.png") == (128, 128)
    assert _png_size(APP / "logo.png") == (250, 100)


def test_repository_file():
    repo = yaml.safe_load((ROOT / "repository.yaml").read_text(encoding="utf-8"))
    assert repo["name"] and repo["url"] == CONFIG["url"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git fehlt")
def test_supervisor_finds_exactly_one_app():
    """Der Supervisor hält jede config.yaml/.yml/.json im Repository für eine App
    (außer in versteckten Ordnern und in Ordnern namens rootfs)."""
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    found = [f for f in files.splitlines()
             if re.fullmatch(r"config\.(yaml|yml|json)", Path(f).name)
             and not any(part.startswith(".") or part == "rootfs" for part in Path(f).parts)]
    assert found == ["home-assistant/rct_control/config.yaml"]
