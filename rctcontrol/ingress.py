"""Home-Assistant-Ingress: Anfragen über das Gateway des Supervisors erkennen.

Als Home-Assistant-App läuft RCT Control hinter dem Ingress-Proxy des Supervisors. Der hat den Nutzer
bereits bei Home Assistant angemeldet und spricht die App ausschließlich von ``172.30.32.2`` aus an.
Mit jeder Anfrage schickt er den Pfad, unter dem die Oberfläche im Browser liegt, z. B.
``/api/hassio_ingress/<token>`` – ab Home Assistant 2026.12 als ``X-Forwarded-Prefix``, davor als
``X-Ingress-Path`` (veraltet, entfällt 2027.12). Gelesen wird der neue Header und nur ohne ihn der alte;
beide werden nie kombiniert.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

SUPERVISOR_GATEWAY = "172.30.32.2"
PREFIX_HEADERS = ("x-forwarded-prefix", "x-ingress-path")   # neu zuerst
_MAX_PREFIX_LEN = 256
# Nur absolute Pfade aus „harmlosen“ Zeichen – der Präfix landet in Weiterleitungen und darf
# nie auf eine fremde Seite (//host, https://…) oder per . / .. woandershin zeigen.
_SEGMENT = re.compile(r"[A-Za-z0-9_~-][A-Za-z0-9._~-]*")


def ingress_prefix(headers: Mapping[str, str]) -> str | None:
    """Pfad-Präfix aus den Ingress-Headern – ohne Schrägstrich am Ende; None, wenn keiner oder unsicher."""
    for name in PREFIX_HEADERS:
        raw = headers.get(name)
        if raw is not None:
            return _safe_prefix(raw.strip().rstrip("/"))
    return None


def _safe_prefix(value: str) -> str | None:
    if not value.startswith("/") or len(value) > _MAX_PREFIX_LEN:
        return None
    segments = value[1:].split("/")
    return value if all(_SEGMENT.fullmatch(s) for s in segments) else None


@dataclass(frozen=True)
class IngressGate:
    """Vertraut Ingress-Headern nur, wenn die Verbindung wirklich vom Supervisor kommt."""

    gateway: str = SUPERVISOR_GATEWAY

    def prefix_for(self, client_host: str | None, headers: Mapping[str, str]) -> str | None:
        """Präfix der Oberfläche, wenn die Anfrage über Ingress kommt – sonst None."""
        if client_host != self.gateway:
            return None
        return ingress_prefix(headers)
