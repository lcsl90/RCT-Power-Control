"""Konfiguration, Laufzeitzustand und Verlauf als JSON-Dateien im Datenordner."""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import uuid
from datetime import date as _date_cls
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

log = logging.getLogger(__name__)

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# Wie innerhalb eines Ladefensters geladen wird
IMMEDIATE = "immediate"   # sofort ab Fensterbeginn
DEADLINE = "deadline"     # so spät wie möglich, Ziel genau zum Fensterende
CHEAPEST = "cheapest"     # in den günstigsten Zeitabschnitten (Strompreis)


class Schedule(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    name: str = Field(default="Netzladen", max_length=60)
    enabled: bool = True
    action: Literal["charge", "hold"] = "charge"    # Laden aus dem Netz oder nur Entladesperre
    days: list[int] = Field(default_factory=lambda: list(range(7)))  # 0 = Montag (wöchentlich)
    date: str | None = None          # "JJJJ-MM-TT" = einmaliger Termin, dann zählen die Wochentage nicht
    start: str = "02:00"
    end: str = "05:00"
    target_soc: int = Field(default=80, ge=10, le=100)          # Prozent
    power_w: int = Field(default=3000, ge=100, le=30000)
    hold_after_target: bool = True   # nach Erreichen bis Fensterende nicht entladen
    strategy: Literal["immediate", "deadline", "cheapest"] = IMMEDIATE
    max_price_ct: float | None = Field(default=None, ge=-100, le=200)   # nur „günstigste“: Preisobergrenze
    pv_skip_kwh: float | None = Field(default=None, ge=0, le=500)       # entfällt bei so viel PV-Prognose

    @field_validator("days")
    @classmethod
    def _days(cls, v: list[int]) -> list[int]:
        v = sorted(set(v))
        if any(d < 0 or d > 6 for d in v):
            raise ValueError("Wochentage 0 (Mo) bis 6 (So)")
        return v

    @field_validator("date")
    @classmethod
    def _date(cls, v: str | None) -> str | None:
        if v in (None, ""):
            return None
        try:
            return _date_cls.fromisoformat(v).isoformat()
        except ValueError as exc:
            raise ValueError("Datum im Format JJJJ-MM-TT") from exc

    @field_validator("start", "end")
    @classmethod
    def _time(cls, v: str) -> str:
        if not _TIME_RE.match(v):
            raise ValueError("Uhrzeit im Format HH:MM")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> "Schedule":
        if self.start == self.end:
            raise ValueError("Start und Ende dürfen nicht gleich sein")
        if not self.date and not self.days:
            raise ValueError("Mindestens einen Wochentag oder ein Datum wählen")
        return self


class TariffConfig(BaseModel):
    """Strompreise für „günstigste Stunden“. Der Tibber-Token wird nie an die Oberfläche zurückgegeben."""
    source: Literal["none", "tibber", "energy-charts"] = "none"
    tibber_token: str = Field(default="", max_length=200)
    bidding_zone: str = Field(default="DE-LU", pattern=r"^[A-Z]{2}(-[A-Z0-9]{2,4})?$")
    vat_pct: float = Field(default=19.0, ge=0, le=50)          # nur Börsenpreis
    surcharge_ct: float = Field(default=0.0, ge=-50, le=100)   # nur Börsenpreis: Netzentgelte, Steuern …


class PvPlane(BaseModel):
    kwp: float = Field(gt=0, le=1000)
    tilt: int = Field(default=30, ge=0, le=90)
    azimuth: int = Field(default=0, ge=-180, le=180)   # forecast.solar: 0 = Süd, -90 = Ost, 90 = West


class ForecastConfig(BaseModel):
    enabled: bool = False
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    planes: list[PvPlane] = Field(default_factory=list, max_length=4)


def valid_host(host: str) -> bool:
    """IP-Adresse (v4/v6) oder Hostname – ohne Schema, Port oder Pfad."""
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    labels = host.split(".")
    return all(lbl and len(lbl) <= 63 and all(ch.isalnum() or ch == "-" for ch in lbl) for lbl in labels)


class InverterConfig(BaseModel):
    host: str = ""
    port: int = Field(default=8899, ge=1, le=65535)


class Config(BaseModel):
    inverter: InverterConfig = Field(default_factory=InverterConfig)
    poll_seconds: int = Field(default=10, ge=5, le=300)
    automation_enabled: bool = True
    schedules: list[Schedule] = Field(default_factory=list)
    # Leistungsbegrenzung für alle Ladevorgänge (Hausanschluss schonen)
    max_charge_power_w: int = Field(default=5000, ge=100, le=30000)
    tariff: TariffConfig = Field(default_factory=TariffConfig)
    forecast: ForecastConfig = Field(default_factory=ForecastConfig)


class ManualMode(BaseModel):
    mode: str                         # "charge" | "hold"
    power_w: int = 3000
    target_soc: int = 80
    until: datetime | None = None
    started: datetime = Field(default_factory=datetime.now)


class RuntimeState(BaseModel):
    """Muss Neustarts überleben, damit nach einem Absturz sauber zurückgestellt wird."""
    managed: bool = False                       # Tool hat die Batteriesteuerung übernommen
    saved: dict[str, Any] = Field(default_factory=dict)   # Originalwerte vor der Übernahme
    manual: ManualMode | None = None
    reached: dict[str, str] = Field(default_factory=dict)  # Zeitplan-ID -> Fensterstart (Ziel erreicht)
    started: dict[str, str] = Field(default_factory=dict)  # Zeitplan-ID -> Fensterstart („Ziel bis“ läuft)
    slot_plan: dict[str, dict] = Field(default_factory=dict)  # Zeitplan-ID -> Entscheidung je Preisabschnitt


class Store:
    def __init__(self, data_dir: Path) -> None:
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, name: str) -> Path:
        return self.dir / name

    def _read(self, name: str) -> Any:
        p = self._path(name)
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.error("%s ist beschädigt (%s) – verwende Standardwerte", p, exc)
            backup = p.with_suffix(p.suffix + ".defekt")
            try:
                p.replace(backup)
            except OSError:
                pass
            return None

    def _write(self, name: str, data: Any) -> None:
        p = self._path(name)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        os.replace(tmp, p)   # atomar, damit bei Stromausfall nichts halb geschrieben ist

    def load_config(self) -> Config:
        raw = self._read("config.json")
        return Config.model_validate(raw) if raw else Config()

    def save_config(self, cfg: Config) -> None:
        self._write("config.json", cfg.model_dump(mode="json"))

    def load_state(self) -> RuntimeState:
        raw = self._read("state.json")
        try:
            return RuntimeState.model_validate(raw) if raw else RuntimeState()
        except ValueError:
            log.error("state.json ungültig – starte mit leerem Zustand")
            return RuntimeState()

    def save_state(self, st: RuntimeState) -> None:
        self._write("state.json", st.model_dump(mode="json"))

    def load_list(self, name: str) -> list:
        raw = self._read(name)
        return raw if isinstance(raw, list) else []

    def save_list(self, name: str, items: list) -> None:
        self._write(name, items)
