"""Betrieb als Home-Assistant-App: Optionen aus der App-Konfiguration.

Was der Nutzer in Home Assistant im Reiter „Konfiguration“ der App einstellt, schreibt der Supervisor
nach ``/data/options.json`` – vorab geprüft gegen das Schema in ``home-assistant/rct_control/config.yaml``.
Hier wird die Datei trotzdem selbst geprüft: Eine kaputte oder unerwartete Datei soll den Start mit
einer klaren Meldung im App-Protokoll beenden, statt später irgendwo aufzufallen.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .storage import valid_host

OPTIONS_FILE = "options.json"


class OptionsError(ValueError):
    """Ungültige App-Konfiguration (Text ist für das Protokoll gedacht)."""


@dataclass(frozen=True)
class AppOptions:
    #: IP/Hostname des Wechselrichters; leer = wird in der Oberfläche gepflegt
    inverter_host: str = ""
    #: nie etwas an den Wechselrichter schreiben
    read_only: bool = False
    #: ausführliches Protokoll
    debug_logging: bool = False

    @classmethod
    def load(cls, path: Path) -> AppOptions:
        """Liest die Optionen; ohne Datei gelten die Standardwerte."""
        if not path.exists():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OptionsError(f"{path} ist nicht lesbar: {exc}") from exc
        if not isinstance(raw, dict):
            raise OptionsError(f"{path} enthält kein JSON-Objekt")
        return cls.from_mapping(raw)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> AppOptions:
        """Unbekannte Schlüssel werden ignoriert (andere App-Versionen)."""
        host = raw.get("inverter_host") or ""
        if not isinstance(host, str):
            raise OptionsError("inverter_host muss ein Text sein")
        host = host.strip()
        if host and not valid_host(host):
            raise OptionsError(f"inverter_host „{host}“ ist keine IP-Adresse und kein Hostname "
                               "(ohne http:// und ohne Port angeben)")
        return cls(inverter_host=host, read_only=_flag(raw, "read_only"),
                   debug_logging=_flag(raw, "debug_logging"))


def _flag(raw: Mapping[str, Any], name: str) -> bool:
    value = raw.get(name, False)
    if not isinstance(value, bool):
        raise OptionsError(f"{name} muss true oder false sein")
    return value
