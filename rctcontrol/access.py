"""Wer darf die Oberfläche benutzen? – eine Strategie je Betriebsart.

* :class:`SessionAccess` – eigenständiger Betrieb: Passwort und Passkeys mit Sitzungs-Cookie.
* :class:`IngressAccess` – als Home-Assistant-App: Home Assistant hat den Nutzer schon angemeldet,
  bedient wird nur, was über den Ingress-Proxy des Supervisors kommt.

Die Middleware in :mod:`rctcontrol.api` fragt nur die Strategie; Schutz vor Cross-Site-Requests und
die übrigen Sicherheits-Header gelten in beiden Betriebsarten.
"""
from __future__ import annotations

from pathlib import Path
from typing import Protocol

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from .auth import MIN_PASSWORD_LEN, SESSION_COOKIE, AuthManager
from .auth_routes import PUBLIC_PATHS, PUBLIC_PREFIXES, build_router
from .ingress import IngressGate

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}


class AccessPolicy(Protocol):
    """Zugriffsregeln einer Betriebsart."""

    #: Wert für X-Frame-Options
    frame_options: str

    def admit(self, request: Request) -> Response | None:
        """None = Anfrage bedienen, sonst die Ablehnung (401/403) oder Weiterleitung."""

    def base_path(self, request: Request) -> str:
        """URL-Präfix, unter dem der Browser die Oberfläche sieht ("" = Wurzel)."""

    def router(self) -> APIRouter:
        """Endpunkte der Anmeldung dieser Betriebsart."""


class SessionAccess:
    """Eigenständiger Betrieb: Anmeldung per Passwort/Passkey, Sitzung im Cookie."""

    frame_options = "DENY"

    def __init__(self, auth: AuthManager, *, loopback_only: bool, public_url: str | None,
                 login_page: Path) -> None:
        self._auth = auth
        self._loopback_only = loopback_only
        self._public_url = public_url
        self._login_page = login_page

    def admit(self, request: Request) -> Response | None:
        # Schutz vor DNS-Rebinding: lokal gebunden -> nur lokale Host-Header
        if self._loopback_only and _host_only(request.headers.get("host", "")) not in _LOOPBACK_HOSTS:
            return JSONResponse({"detail": "Unerlaubter Host"}, status_code=403)
        path = request.url.path
        public = path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)
        if self._auth.enabled and not public and not self._auth.check_session(request.cookies.get(SESSION_COOKIE)):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Bitte anmelden"}, status_code=401)
            return RedirectResponse("/login", status_code=303)
        return None

    def base_path(self, request: Request) -> str:
        return ""

    def router(self) -> APIRouter:
        return build_router(self._auth, self._public_url, self._login_page)


class IngressAccess:
    """Als Home-Assistant-App: nur Anfragen über Ingress, angemeldet hat Home Assistant."""

    # Home Assistant bettet die Oberfläche als iframe derselben Herkunft ein
    frame_options = "SAMEORIGIN"
    # Der Watchdog des Supervisors prüft die App ohne Ingress-Header
    PUBLIC_PATHS = frozenset({"/api/health"})

    def __init__(self, gate: IngressGate | None = None) -> None:
        self._gate = gate or IngressGate()

    def _prefix(self, request: Request) -> str | None:
        return self._gate.prefix_for(request.client.host if request.client else None, request.headers)

    def admit(self, request: Request) -> Response | None:
        if request.url.path in self.PUBLIC_PATHS or self._prefix(request) is not None:
            return None
        return JSONResponse({"detail": "RCT Control ist hier nur über Home Assistant erreichbar"}, status_code=403)

    def base_path(self, request: Request) -> str:
        return self._prefix(request) or ""

    def router(self) -> APIRouter:
        r = APIRouter()

        @r.get("/api/auth/status")
        async def status() -> dict:
            return {"enabled": False, "logged_in": True, "ingress": True, "passkeys_possible": False,
                    "passkey_count": 0, "min_password_length": MIN_PASSWORD_LEN}

        @r.get("/login")
        async def login(request: Request) -> RedirectResponse:
            return RedirectResponse(self.base_path(request) + "/", status_code=303)

        return r


def _host_only(header: str) -> str:
    h = header.strip().lower()
    if h.startswith("["):
        return h.split("]")[0] + "]"
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h
