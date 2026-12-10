"""Betrieb als Home-Assistant-App: Optionen aus /data/options.json und Startmodus."""
import json

import pytest

from rctcontrol import __main__ as entry
from rctcontrol.access import IngressAccess
from rctcontrol.homeassistant import OPTIONS_FILE, AppOptions, OptionsError


def write_options(tmp_path, **values):
    (tmp_path / OPTIONS_FILE).write_text(json.dumps(values), encoding="utf-8")
    return tmp_path / OPTIONS_FILE


# ---------------------------------------------------------------------------- Optionen

def test_defaults_without_file(tmp_path):
    assert AppOptions.load(tmp_path / OPTIONS_FILE) == AppOptions(inverter_host="", read_only=False,
                                                                 debug_logging=False)


def test_values_are_read(tmp_path):
    path = write_options(tmp_path, inverter_host=" 192.168.1.50 ", read_only=True, debug_logging=True)
    assert AppOptions.load(path) == AppOptions(inverter_host="192.168.1.50", read_only=True, debug_logging=True)


def test_optional_host_may_be_missing_or_null(tmp_path):
    assert AppOptions.load(write_options(tmp_path, read_only=False)).inverter_host == ""
    assert AppOptions.load(write_options(tmp_path, inverter_host=None)).inverter_host == ""


def test_unknown_keys_are_ignored(tmp_path):
    """Ältere oder neuere App-Versionen dürfen Optionen haben, die diese Version nicht kennt."""
    assert AppOptions.load(write_options(tmp_path, something_new=1)) == AppOptions()


@pytest.mark.parametrize("values", [
    {"inverter_host": "http://192.168.1.50"},
    {"inverter_host": "192.168.1.50:8899"},
    {"inverter_host": "rct inverter"},
    {"inverter_host": 1234},
    {"read_only": "yes"},
    {"debug_logging": 1},
])
def test_invalid_values_are_reported(tmp_path, values):
    with pytest.raises(OptionsError):
        AppOptions.load(write_options(tmp_path, **values))


@pytest.mark.parametrize("content", ["{kaputt", "[]", '"text"'])
def test_broken_file_is_reported(tmp_path, content):
    (tmp_path / OPTIONS_FILE).write_text(content, encoding="utf-8")
    with pytest.raises(OptionsError):
        AppOptions.load(tmp_path / OPTIONS_FILE)


@pytest.mark.parametrize("host", ["192.168.1.50", "fd00::50", "rct-inverter.fritz.box", "inverter"])
def test_valid_hosts(tmp_path, host):
    assert AppOptions.load(write_options(tmp_path, inverter_host=host)).inverter_host == host


# ---------------------------------------------------------------------------- Startmodus

@pytest.fixture
def captured(monkeypatch):
    """Fängt ab, womit der Server gestartet würde – ohne ihn zu starten."""
    seen = {}

    async def fake_run(args, data_dir, auth, access):
        seen.update(args=args, data_dir=data_dir, auth=auth, access=access)

    for name in ("INVERTER", "BIND", "PORT", "DATA", "PASSWORD", "READ_ONLY", "HOMEASSISTANT", "SIMULATE"):
        monkeypatch.delenv(f"RCTCONTROL_{name}", raising=False)
    monkeypatch.setattr(entry, "_run", fake_run)
    return seen


def test_homeassistant_mode_uses_ingress_and_options(tmp_path, captured):
    write_options(tmp_path, inverter_host="192.168.1.50", read_only=True, debug_logging=True)
    entry.main(["--homeassistant", "--data", str(tmp_path)])
    args = captured["args"]
    assert isinstance(captured["access"], IngressAccess) and captured["auth"] is None
    assert args.bind == "0.0.0.0"                 # der Supervisor kommt über das Docker-Netz
    assert args.inverter == "192.168.1.50" and args.read_only is True and args.verbose is True
    assert captured["data_dir"] == tmp_path


def test_homeassistant_mode_needs_no_password(tmp_path, captured):
    entry.main(["--homeassistant", "--data", str(tmp_path)])
    assert captured["args"].inverter is None and captured["args"].read_only is False


def test_homeassistant_mode_from_environment(tmp_path, captured, monkeypatch):
    monkeypatch.setenv("RCTCONTROL_HOMEASSISTANT", "1")
    monkeypatch.setenv("RCTCONTROL_DATA", str(tmp_path))
    entry.main([])
    assert isinstance(captured["access"], IngressAccess)


def test_read_only_from_environment_cannot_be_switched_off_by_options(tmp_path, captured, monkeypatch):
    monkeypatch.setenv("RCTCONTROL_READ_ONLY", "1")
    write_options(tmp_path, read_only=False)
    entry.main(["--homeassistant", "--data", str(tmp_path)])
    assert captured["args"].read_only is True


def test_invalid_options_stop_the_start(tmp_path, captured):
    write_options(tmp_path, inverter_host="http://x")
    with pytest.raises(SystemExit, match="App-Konfiguration"):
        entry.main(["--homeassistant", "--data", str(tmp_path)])
    assert not captured


def test_standalone_mode_is_unchanged(tmp_path, captured):
    entry.main(["--data", str(tmp_path)])
    assert captured["access"] is None and captured["auth"] is not None
    assert captured["args"].bind == "127.0.0.1"
    with pytest.raises(SystemExit, match="Passwort"):
        entry.main(["--data", str(tmp_path), "--bind", "0.0.0.0"])


def test_app_mode_never_trusts_forwarded_headers():
    """Würde uvicorn X-Forwarded-For auswerten, könnte sich jeder als Supervisor (172.30.32.2) ausgeben."""
    import argparse
    args = argparse.Namespace(bind="0.0.0.0", port=8765, homeassistant=True, trusted_proxies="*")
    assert entry._server_config(object(), args).proxy_headers is False
    args.homeassistant = False
    assert entry._server_config(object(), args).proxy_headers is True
