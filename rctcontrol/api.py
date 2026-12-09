"""HTTP-Schnittstelle und Auslieferung der Weboberfläche."""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError as PydanticValidationError

from . import params
from .auth import SESSION_COOKIE, AuthManager
from .auth_routes import PUBLIC_PATHS, PUBLIC_PREFIXES, build_router
from .params import SETTINGS, ValidationError
from .service import Conflict, Controller
from .storage import ForecastConfig, InverterConfig, Schedule, TariffConfig

WEB_DIR = Path(__file__).parent / "web"
CSRF_HEADER = "x-rct-control"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}


class ManualRequest(BaseModel):
    mode: str
    power_w: int = 3000
    target_soc: int = 80
    until: datetime | None = None


class SettingWrite(BaseModel):
    name: str
    value: Any


class AutomationUpdate(BaseModel):
    automation_enabled: bool | None = None
    max_charge_power_w: int | None = Field(default=None, ge=100, le=30000)


class ConnectionUpdate(BaseModel):
    host: str = Field(max_length=253)
    port: int = Field(default=8899, ge=1, le=65535)
    poll_seconds: int = Field(default=10, ge=5, le=300)


class ReadRequest(BaseModel):
    names: list[str] = Field(max_length=80)


class TariffUpdate(BaseModel):
    source: str = "none"
    tibber_token: str | None = None      # None = unverändert, "" = löschen
    bidding_zone: str = "DE-LU"
    vat_pct: float = 19.0
    surcharge_ct: float = 0.0


def create_app(controller: Controller, *, bind_host: str = "127.0.0.1", auth: AuthManager | None = None,
               public_url: str | None = None) -> FastAPI:
    loopback_only = bind_host in ("127.0.0.1", "localhost", "::1")
    auth = auth or AuthManager(controller.store.dir)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await controller.start()
        try:
            yield
        finally:
            await controller.stop()

    app = FastAPI(title="RCT Control", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Schutz vor DNS-Rebinding: lokal gebunden -> nur lokale Host-Header
        if loopback_only and _host_only(request.headers.get("host", "")) not in _LOOPBACK_HOSTS:
            return JSONResponse({"detail": "Unerlaubter Host"}, status_code=403)
        path = request.url.path
        public = path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)
        if auth.enabled and not public and not auth.check_session(request.cookies.get(SESSION_COOKIE)):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Bitte anmelden"}, status_code=401)
            return RedirectResponse("/login", status_code=303)
        # Schutz vor Cross-Site-Requests: ändernde Aufrufe nur mit eigenem Header
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get(CSRF_HEADER) != "1":
            return JSONResponse({"detail": "Fehlender Sicherheits-Header"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
        return response

    def bad(exc: Exception, code: int = 400) -> HTTPException:
        return HTTPException(status_code=code, detail=str(exc))

    app.include_router(build_router(auth, public_url))

    @app.get("/api/health")
    async def health() -> dict:
        return {"ok": True}

    @app.get("/login")
    async def login_page():
        if not auth.enabled:
            return RedirectResponse("/", status_code=303)
        return FileResponse(WEB_DIR / "login.html")

    # ------------------------------------------------------------------ Status
    @app.get("/api/state")
    async def state() -> dict:
        return controller.snapshot()

    @app.get("/api/history")
    async def history(hours: float = 24) -> list:
        since = controller.clock().timestamp() - max(1.0, min(hours, 24 * 7)) * 3600
        return [p for p in controller.history if p.get("t", 0) >= since]

    @app.get("/api/events")
    async def events() -> list:
        return list(reversed(controller.events))

    @app.get("/api/modules")
    async def battery_modules() -> dict:
        try:
            return await controller.read_modules()
        except Conflict as exc:
            raise bad(exc, 409)

    # ------------------------------------------------------------------ Einstellungen
    @app.get("/api/settings")
    async def settings() -> list:
        out = []
        for s in SETTINGS.values():
            d = s.to_dict()
            if s.name == "p_rec_lim[1]":
                d["maximum"] = min(s.maximum, controller.rated_w)
            d["value"] = params.jsonable(controller.status.get(s.name))
            d["locked"] = s.name in params.CONTROL_VALUES and controller.state.managed
            out.append(d)
        return out

    @app.put("/api/settings")
    async def write_setting(req: SettingWrite) -> dict:
        try:
            value = await controller.write_setting(req.name, req.value)
        except ValidationError as exc:
            raise bad(exc)
        except Conflict as exc:
            raise bad(exc, 409)
        return {"name": req.name, "value": params.jsonable(value)}

    # ------------------------------------------------------------------ Netzladen
    @app.get("/api/schedules")
    async def get_schedules() -> list:
        return [s.model_dump() for s in controller.cfg.schedules]

    @app.put("/api/schedules")
    async def put_schedules(items: list[dict] = Body(...)) -> list:
        try:
            schedules = [Schedule.model_validate(i) for i in items]
        except PydanticValidationError as exc:
            raise bad(ValueError("; ".join(e["msg"] for e in exc.errors())))
        if len({s.id for s in schedules}) != len(schedules):
            raise bad(ValueError("Doppelte Zeitplan-IDs"))
        cfg = controller.cfg.model_copy(update={"schedules": schedules})
        await controller.reconfigure(cfg)
        controller.log_event("info", f"Zeitpläne gespeichert ({sum(s.enabled for s in schedules)} aktiv)")
        await controller.refresh_now()
        return [s.model_dump() for s in schedules]

    @app.put("/api/automation")
    async def put_automation(req: AutomationUpdate) -> dict:
        upd = {k: v for k, v in req.model_dump().items() if v is not None}
        cfg = controller.cfg.model_copy(update=upd)
        await controller.reconfigure(cfg)
        if "automation_enabled" in upd:
            controller.log_event("info", "Zeitpläne " + ("eingeschaltet" if cfg.automation_enabled else "ausgeschaltet"))
        if "max_charge_power_w" in upd:
            controller.log_event("info", f"Maximale Ladeleistung: {cfg.max_charge_power_w} W")
        await controller.refresh_now()
        return {"automation_enabled": cfg.automation_enabled, "max_charge_power_w": cfg.max_charge_power_w}

    @app.post("/api/manual")
    async def manual(req: ManualRequest) -> dict:
        until = req.until
        if until is not None and until.tzinfo is not None:
            until = until.astimezone().replace(tzinfo=None)   # in lokale Zeit umrechnen
        try:
            controller.set_manual(req.mode, req.power_w, req.target_soc, until)
        except ValidationError as exc:
            raise bad(exc)
        except Conflict as exc:
            raise bad(exc, 409)
        await controller.refresh_now()
        return {"ok": True}

    @app.delete("/api/manual")
    async def manual_clear() -> dict:
        controller.clear_manual()
        await controller.refresh_now()
        return {"ok": True}

    @app.get("/api/plan")
    async def plan() -> dict:
        return controller.plan()

    @app.get("/api/tariff")
    async def get_tariff() -> dict:
        t = controller.cfg.tariff
        return {**t.model_dump(exclude={"tibber_token"}), "has_token": bool(t.tibber_token),
                **controller.prices_info}

    @app.put("/api/tariff")
    async def put_tariff(req: TariffUpdate) -> dict:
        data = req.model_dump()
        token = data.pop("tibber_token")
        data["tibber_token"] = controller.cfg.tariff.tibber_token if token is None else token.strip()
        try:
            tariff = TariffConfig.model_validate(data)
        except PydanticValidationError as exc:
            raise bad(ValueError("; ".join(e["msg"] for e in exc.errors())))
        await controller.reconfigure(controller.cfg.model_copy(update={"tariff": tariff}))
        controller.log_event("info", f"Strompreis-Quelle: {tariff.source}")
        controller.refresh_extras()
        await asyncio.sleep(0)
        return await get_tariff()

    @app.get("/api/forecast")
    async def get_forecast() -> dict:
        return {**controller.cfg.forecast.model_dump(), **controller.pv_info, "days": controller.pv}

    @app.put("/api/forecast")
    async def put_forecast(body: dict = Body(...)) -> dict:
        try:
            fc = ForecastConfig.model_validate(body)
        except PydanticValidationError as exc:
            raise bad(ValueError("; ".join(e["msg"] for e in exc.errors())))
        await controller.reconfigure(controller.cfg.model_copy(update={"forecast": fc}))
        controller.log_event("info", "PV-Prognose " + ("eingeschaltet" if fc.enabled else "ausgeschaltet"))
        controller.refresh_extras()
        return await get_forecast()

    @app.post("/api/extras/refresh")
    async def refresh_extras() -> dict:
        controller.refresh_extras()
        try:
            await asyncio.wait_for(controller.update_extras(), timeout=25)
        except asyncio.TimeoutError:
            pass
        return {"tariff": controller.prices_info, "forecast": controller.pv_info}

    @app.post("/api/emergency")
    async def emergency() -> dict:
        try:
            await controller.emergency_restore()
        except Conflict as exc:
            raise bad(exc, 409)
        return {"ok": True}

    # ------------------------------------------------------------------ Parameter-Katalog
    catalog_cache = params.catalog()
    known = {c["name"] for c in catalog_cache if c["readable"]}

    @app.get("/api/catalog")
    async def catalog() -> list:
        return catalog_cache

    @app.post("/api/params/read")
    async def read_params(req: ReadRequest) -> dict:
        names = [n for n in req.names if n in known]
        try:
            return await controller.read_params(names)
        except Conflict as exc:
            raise bad(exc, 409)

    # ------------------------------------------------------------------ Verbindung
    @app.get("/api/config")
    async def get_config() -> dict:
        c = controller.cfg
        return {"host": c.inverter.host, "port": c.inverter.port, "poll_seconds": c.poll_seconds}

    @app.put("/api/config")
    async def put_config(req: ConnectionUpdate) -> dict:
        host = req.host.strip()
        if host and not _valid_host(host):
            raise bad(ValueError("Ungültige Adresse"))
        cfg = controller.cfg.model_copy(update={
            "inverter": InverterConfig(host=host, port=req.port), "poll_seconds": req.poll_seconds})
        try:
            await controller.reconfigure(cfg)
        except Conflict as exc:
            raise bad(exc, 409)
        controller.log_event("info", f"Verbindung eingestellt: {host or '–'}:{req.port}")
        return await get_config()

    @app.post("/api/discover")
    async def discover() -> dict:
        return {"found": await discover_inverters()}

    # ------------------------------------------------------------------ Oberfläche
    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app


def _host_only(header: str) -> str:
    h = header.strip().lower()
    if h.startswith("["):
        return h.split("]")[0] + "]"
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def _valid_host(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    labels = host.split(".")
    return all(lbl and len(lbl) <= 63 and all(ch.isalnum() or ch == "-" for ch in lbl) for lbl in labels)


def _local_networks() -> list[ipaddress.IPv4Network]:
    nets: set[ipaddress.IPv4Network] = set()
    candidates: set[str] = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))   # TEST-NET, es wird nichts gesendet
            candidates.add(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            candidates.add(info[4][0])
    except OSError:
        pass
    for ip in candidates:
        addr = ipaddress.ip_address(ip)
        if addr.is_private and not addr.is_loopback and not addr.is_link_local:
            nets.add(ipaddress.ip_network(f"{ip}/24", strict=False))
    return sorted(nets)


async def discover_inverters(port: int = 8899) -> list[str]:
    """Sucht im eigenen /24-Netz nach Geräten mit offenem RCT-Port (nur Verbindungsaufbau)."""
    async def probe(ip: str) -> str | None:
        try:
            _r, w = await asyncio.wait_for(asyncio.open_connection(ip, port), 1.2)
            w.close()
            return ip
        except (OSError, asyncio.TimeoutError):
            return None

    hosts = [str(h) for net in _local_networks() for h in net.hosts()]
    found = []
    for i in range(0, len(hosts), 128):
        found += [x for x in await asyncio.gather(*(probe(h) for h in hosts[i:i + 128])) if x]
    return found
