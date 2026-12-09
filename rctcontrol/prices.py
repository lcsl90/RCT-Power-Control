"""Strompreise (Tibber oder Börsenpreis) und PV-Prognose (forecast.solar) abrufen.

Alle Abrufe sind optional und werden nur gemacht, wenn sie in der Oberfläche
eingeschaltet sind. An Tibber geht nur der eigene API-Token, an Energy-Charts
nichts Persönliches, an forecast.solar die Anlagendaten mit auf zwei Stellen
gerundeten Koordinaten (ca. 1 km).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

import httpx

from .charging import PriceSlot
from .storage import ForecastConfig, TariffConfig

log = logging.getLogger(__name__)

TIBBER_URL = "https://api.tibber.com/v1-beta/gql"
ENERGY_CHARTS_URL = "https://api.energy-charts.info/price"
FORECAST_URL = "https://api.forecast.solar/estimate/watthours/day/{lat}/{lon}/{tilt}/{az}/{kwp}"
USER_AGENT = "RCT-Control"
TIMEOUT = httpx.Timeout(15.0)

_TIBBER_QUERY = """{ viewer { homes { currentSubscription { priceInfo%s {
  today { total startsAt } tomorrow { total startsAt } } } } } }"""


class PriceError(Exception):
    """Abruf fehlgeschlagen – Text ist für die Anzeige gedacht."""


def _local(dt: datetime) -> datetime:
    """Zeitzonenbehaftet -> lokale naive Zeit (wie im Rest des Programms)."""
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


def slots_from_starts(points: list[tuple[datetime, float]]) -> list[PriceSlot]:
    """Startzeitpunkte + Preise -> Abschnitte. Die Länge ergibt sich aus dem Abstand zum
    nächsten Punkt (15 oder 60 min); der letzte bekommt dieselbe Länge wie der vorletzte."""
    pts = sorted(points)
    out: list[PriceSlot] = []
    for i, (t, ct) in enumerate(pts):
        if i + 1 < len(pts):
            step = pts[i + 1][0] - t
        else:
            step = (t - pts[i - 1][0]) if i else timedelta(hours=1)
        if step <= timedelta(0) or step > timedelta(hours=1):
            step = timedelta(hours=1)
        out.append(PriceSlot(t, t + step, round(ct, 4)))
    return out


def parse_tibber(data: dict) -> list[PriceSlot]:
    if data.get("errors"):
        msg = data["errors"][0].get("message", "Fehler")
        code = (data["errors"][0].get("extensions") or {}).get("code", "")
        raise PriceError("Tibber-Token ungültig" if code == "UNAUTHENTICATED" else f"Tibber: {msg}")
    homes = ((data.get("data") or {}).get("viewer") or {}).get("homes") or []
    for home in homes:
        info = ((home or {}).get("currentSubscription") or {}).get("priceInfo")
        if not info:
            continue
        pts = []
        for p in (info.get("today") or []) + (info.get("tomorrow") or []):
            if p and p.get("total") is not None and p.get("startsAt"):
                pts.append((_local(datetime.fromisoformat(p["startsAt"])), float(p["total"]) * 100))
        if pts:
            return slots_from_starts(pts)
    raise PriceError("Tibber liefert keine Preise (kein aktiver Stromvertrag?)")


def parse_energy_charts(data: dict, vat_pct: float, surcharge_ct: float) -> list[PriceSlot]:
    secs, prices = data.get("unix_seconds") or [], data.get("price") or []
    pts = [(datetime.fromtimestamp(t), float(p) / 10 * (1 + vat_pct / 100) + surcharge_ct)
           for t, p in zip(secs, prices) if p is not None]
    if not pts:
        raise PriceError("Energy-Charts liefert keine Preise")
    return slots_from_starts(pts)


async def fetch_prices(cfg: TariffConfig, client: httpx.AsyncClient | None = None) -> list[PriceSlot]:
    own = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})
    try:
        if cfg.source == "tibber":
            if not cfg.tibber_token:
                raise PriceError("Kein Tibber-Token eingetragen")
            headers = {"Authorization": f"Bearer {cfg.tibber_token}"}
            data: Any = None
            for variant in ("(resolution: QUARTER_HOURLY)", ""):   # Viertelstunden, sonst stündlich
                r = await client.post(TIBBER_URL, json={"query": _TIBBER_QUERY % variant}, headers=headers)
                if r.status_code == 401:
                    raise PriceError("Tibber-Token ungültig")
                r.raise_for_status()
                data = r.json()
                codes = {(e.get("extensions") or {}).get("code") for e in data.get("errors") or []}
                if not data.get("errors") or "UNAUTHENTICATED" in codes:
                    break
            return parse_tibber(data)
        if cfg.source == "energy-charts":
            today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            params = {"bzn": cfg.bidding_zone, "start": int(today.timestamp()),
                      "end": int((today + timedelta(days=2)).timestamp())}
            r = await client.get(ENERGY_CHARTS_URL, params=params)
            r.raise_for_status()
            return parse_energy_charts(r.json(), cfg.vat_pct, cfg.surcharge_ct)
        return []
    except httpx.HTTPError as exc:
        raise PriceError(f"Preisabruf fehlgeschlagen: {exc.__class__.__name__}") from exc
    finally:
        if own:
            await client.aclose()


async def fetch_forecast(cfg: ForecastConfig, client: httpx.AsyncClient | None = None) -> dict[str, float]:
    """Erwarteter PV-Ertrag je Tag in kWh (Summe aller Modulflächen)."""
    if not cfg.enabled or cfg.latitude is None or cfg.longitude is None or not cfg.planes:
        return {}
    own = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})
    total: dict[str, float] = {}
    try:
        for p in cfg.planes:
            url = FORECAST_URL.format(lat=round(cfg.latitude, 2), lon=round(cfg.longitude, 2),
                                      tilt=p.tilt, az=p.azimuth, kwp=p.kwp)
            r = await client.get(url)
            if r.status_code == 429:
                raise PriceError("forecast.solar: Abruflimit erreicht, später erneut")
            r.raise_for_status()
            for day, wh in (r.json().get("result") or {}).items():
                total[day] = total.get(day, 0.0) + float(wh) / 1000
        return {d: round(v, 2) for d, v in total.items()}
    except httpx.HTTPError as exc:
        raise PriceError(f"PV-Prognose fehlgeschlagen: {exc.__class__.__name__}") from exc
    finally:
        if own:
            await client.aclose()
