"""Herzstück: fragt den Wechselrichter zyklisch ab und setzt das Netzladen um."""
from __future__ import annotations

import asyncio
import logging
import time as _time
from collections import deque
from datetime import datetime, timedelta
from typing import Any, Callable

from . import charging, modules, prices
from .charging import CHARGE, HOLD, NORMAL, STRATEGY_EXTERNAL, STRATEGY_INTERNAL, Desired
from .params import (CONTROL_VALUES, DEVICE_INFO_VALUES, SETTINGS, STATUS_VALUES,
                     ValidationError, battery_capacity, battery_service_reason, jsonable, rated_power_w, validate,
                     values_equal)
from .protocol import RctConnection, RctError
from .storage import Config, ManualMode, Store

log = logging.getLogger(__name__)

POLL_NAMES = list(dict.fromkeys(STATUS_VALUES + list(SETTINGS)))
HISTORY_EVERY_S = 60
REASSERT_PAUSE_S = 30
MODULE_CACHE_S = 30
MODULE_READ_TIMEOUT_S = 2.0
HISTORY_POINTS = 7 * 24 * 60          # eine Woche, minütlich
PRICES_REFRESH_S = 60 * 60
PRICES_RETRY_S = 10 * 60
PV_REFRESH_S = 2 * 60 * 60            # forecast.solar erlaubt nur wenige Abrufe je Stunde
PV_RETRY_S = 30 * 60


def _load_slots(raw: list) -> list[charging.PriceSlot]:
    out = []
    for p in raw:
        try:
            out.append(charging.PriceSlot(datetime.fromisoformat(p["start"]), datetime.fromisoformat(p["end"]),
                                          float(p["ct"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out


class Conflict(Exception):
    """Aktion im aktuellen Zustand nicht möglich."""


class Controller:
    def __init__(self, store: Store, *, clock: Callable[[], datetime] = datetime.now,
                 connection_factory: Callable[..., RctConnection] = RctConnection,
                 read_only: bool = False) -> None:
        self.store = store
        self.clock = clock
        self.connection_factory = connection_factory
        self.read_only = read_only
        self.cfg: Config = store.load_config()
        self.state = store.load_state()
        self.events: deque[dict] = deque(store.load_list("events.json"), maxlen=400)
        self.history: deque[dict] = deque(store.load_list("history.json"), maxlen=HISTORY_POINTS)

        self.conn: RctConnection | None = None
        self.status: dict[str, Any] = {}
        self.status_at: datetime | None = None
        self.device: dict[str, Any] = {}
        self.device_at: float = 0.0
        self.connected = False
        self.last_error: str | None = None
        self.desired = Desired(NORMAL, reason="Noch keine Daten")

        self._op_lock = asyncio.Lock()
        self._modules_lock = asyncio.Lock()
        self._modules: dict | None = None
        self._modules_at = 0.0
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._last_enforce: tuple | None = None
        self._last_enforce_at = 0.0
        self._enforce_failed = False
        self._last_history = 0.0
        self._history_dirty = 0
        self._service_reason: str | None = None

        # Strompreise und PV-Prognose (optional, aus dem Internet)
        self.prices: list[charging.PriceSlot] = _load_slots(store.load_list("prices.json"))
        self.prices_info: dict[str, Any] = {"error": None, "updated": None}
        self.pv: dict[str, float] = {}
        self.pv_info: dict[str, Any] = {"error": None, "updated": None}
        self._prices_due = 0.0
        self._pv_due = 0.0
        self._extras_task: asyncio.Task | None = None
        self._extras_wake = asyncio.Event()

    # ------------------------------------------------------------------ Protokoll
    def log_event(self, level: str, text: str) -> None:
        log.log(logging.WARNING if level in ("warn", "error") else logging.INFO, text)
        self.events.append({"t": self.clock().isoformat(timespec="seconds"), "level": level, "text": text})
        try:
            self.store.save_list("events.json", list(self.events))
        except OSError as exc:
            log.error("Protokoll nicht speicherbar: %s", exc)

    # ------------------------------------------------------------------ Lebenszyklus
    async def start(self) -> None:
        if self.state.managed:
            self.log_event("warn", "Beim letzten Beenden war die Batteriesteuerung aktiv – "
                                   "Zustand wird jetzt geprüft und ggf. zurückgestellt")
        self._task = asyncio.create_task(self._loop(), name="rct-poll")
        self._extras_task = asyncio.create_task(self._extras_loop(), name="rct-extras")

    async def stop(self) -> None:
        for task in (self._task, self._extras_task):
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        async with self._op_lock:
            if self.state.managed and self.conn is not None and not self.read_only:
                try:
                    await self._restore("Programm wird beendet")
                except Exception as exc:  # noqa: BLE001
                    self.log_event("error", f"Zurückstellen beim Beenden fehlgeschlagen: {exc}")
            if self.conn is not None:
                await self.conn.close()
        self.store.save_list("history.json", list(self.history))

    def wake(self) -> None:
        self._wake.set()

    async def refresh_now(self, timeout: float = 6.0) -> None:
        """Sofort einen Zyklus ausführen (nach Bedienaktionen). Wartet höchstens ``timeout``
        Sekunden; ein längerer Zyklus läuft im Hintergrund weiter und wird NICHT abgebrochen,
        damit nie eine halbe Schreibfolge entsteht."""
        async def run() -> None:
            async with self._op_lock:
                await self.tick()

        task = asyncio.create_task(run())
        task.add_done_callback(lambda t: t.cancelled() or (t.exception() and log.error(
            "Sofort-Zyklus fehlgeschlagen: %s", t.exception())))
        await asyncio.wait({task}, timeout=timeout)

    async def _loop(self) -> None:
        while True:
            try:
                async with self._op_lock:
                    await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 – Schleife darf nie sterben
                log.exception("Fehler im Abfragezyklus")
                self.last_error = str(exc)
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.cfg.poll_seconds)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    def _connection(self) -> RctConnection | None:
        host = self.cfg.inverter.host.strip()
        if not host:
            return None
        if self.conn is None or self.conn.host != host or self.conn.port != self.cfg.inverter.port:
            self.conn = self.connection_factory(host, self.cfg.inverter.port)
            self.conn.read_only = self.read_only
            self.device = {}
        return self.conn

    def _require_writable(self) -> None:
        if self.read_only:
            raise Conflict("Nur-Lese-Modus aktiv – Änderungen sind abgeschaltet")

    async def reconfigure(self, cfg: Config) -> None:
        async with self._op_lock:
            old = self.conn
            if old is not None and (old.host != cfg.inverter.host or old.port != cfg.inverter.port):
                if self.state.managed:
                    raise Conflict("Während das Tool die Batterie steuert, kann der Wechselrichter nicht "
                                   "gewechselt werden. Bitte zuerst Normalbetrieb herstellen.")
                await old.close()
                self.conn = None
                self.status, self.device, self.connected = {}, {}, False
            self.cfg = cfg
            self.store.save_config(cfg)
        self.wake()

    # ------------------------------------------------------------------ Zyklus
    async def tick(self) -> None:
        conn = self._connection()
        if conn is None:
            self.connected = False
            self.last_error = "Kein Wechselrichter eingetragen"
            return
        values = await conn.read_many(POLL_NAMES)
        if values.get("battery.soc") is None:
            self.connected = False
            self.last_error = f"Wechselrichter {conn.host}:{conn.port} antwortet nicht"
            return
        self.connected, self.last_error = True, None
        self.status = values
        self.status_at = self.clock()
        if not self.device or _time.monotonic() - self.device_at > 3600:
            info = await conn.read_many(DEVICE_INFO_VALUES)
            if any(v is not None for v in info.values()):
                self.device, self.device_at = info, _time.monotonic()
        self._record_history()
        if self.read_only:
            self.desired = Desired(NORMAL, reason="Nur-Lese-Modus – das Tool steuert nichts")
            return
        await self._control()

    def _record_history(self) -> None:
        now = _time.monotonic()
        if now - self._last_history < HISTORY_EVERY_S and self.history:
            return
        self._last_history = now
        s = self.status

        def f(name: str) -> float | None:
            v = jsonable(s.get(name))
            return round(float(v), 1) if isinstance(v, (int, float)) else None

        pv = sum(x for x in (f("dc_conv.dc_conv_struct[0].p_dc_lp"), f("dc_conv.dc_conv_struct[1].p_dc_lp")) if x)
        soc = jsonable(s.get("battery.soc"))   # Anteil 0..1 – erst nach ×100 runden
        self.history.append({
            "t": int(self.clock().timestamp()),
            "soc": round(float(soc) * 100, 1) if isinstance(soc, (int, float)) and not isinstance(soc, bool) else None,
            "pv": round(pv), "load": f("g_sync.p_ac_load_sum_lp"),
            "grid": f("g_sync.p_ac_grid_sum_lp"), "bat": f("g_sync.p_acc_lp"),
        })
        self._history_dirty += 1
        if self._history_dirty >= 10:
            self._history_dirty = 0
            try:
                self.store.save_list("history.json", list(self.history))
            except OSError as exc:
                log.error("Verlauf nicht speicherbar: %s", exc)

    @property
    def rated_w(self) -> float:
        return rated_power_w(self.device.get("android_description"))

    def _pct(self, name: str) -> float | None:
        v = self.status.get(name)
        return float(v) * 100 if isinstance(v, (int, float)) else None

    async def _control(self) -> None:
        soc = self._pct("battery.soc")
        if soc is None:
            return
        before = self.state.model_dump_json()
        desired, events = charging.decide(self.cfg, self.state, soc, self._pct("power_mng.soc_max"),
                                          self.rated_w, self.clock(), self.context())
        for e in events:
            self.log_event("info", e)
        if self.state.model_dump_json() != before:
            self.store.save_state(self.state)
        self.desired = desired

        # Läuft eine Inbetriebnahme oder Kalibrierung, greift RCT Control nicht ein.
        service = battery_service_reason(self.status, check_status2=not self.state.managed)
        if service != self._service_reason:
            if service:
                self.log_event("warn", f"{service} – RCT Control greift nicht ein, solange das läuft")
            elif self._service_reason:
                self.log_event("info", "Inbetriebnahme bzw. Kalibrierung beendet – Zeitpläne gelten wieder")
            self._service_reason = service

        if desired.kind == NORMAL:
            if self.state.managed:
                await self._restore(desired.reason)
            return

        if service:
            self.desired = Desired(NORMAL, reason=f"Pausiert: {service}")
            if self.state.managed:
                await self._restore("Batterie wird kalibriert")
            return

        if not self.state.managed:
            strategy = self.status.get("power_mng.soc_strategy")
            grid = self.status.get("power_mng.use_grid_power_enable")
            if strategy is None or grid is None:
                return
            if strategy == STRATEGY_EXTERNAL:
                # Steht schon auf „Extern“, ohne dass wir es gesetzt haben: Reste eines
                # früheren Laufs oder eines anderen Programms -> auf Standard zurück.
                strategy = STRATEGY_INTERNAL
            self.state.saved = {"power_mng.soc_strategy": int(strategy),
                                "power_mng.use_grid_power_enable": bool(grid)}
            soc_min = self._remember_soc_min()
            self.state.managed = True
            self.store.save_state(self.state)   # ERST sichern, DANN schreiben
            self.log_event("info", "Batteriesteuerung übernommen – Originalwerte gesichert "
                                   f"(SOC-Strategie {int(strategy)}, Fremdenergie {'an' if grid else 'aus'}"
                                   + (f", Mindestladezustand {soc_min * 100:.0f} %" if soc_min is not None else "")
                                   + ")")
        elif "power_mng.soc_min" not in self.state.saved and self._remember_soc_min() is not None:
            # Übernahme durch eine ältere Version, die soc_min noch nicht angefasst hat:
            # Der aktuelle Wert ist also noch der eigene des Nutzers.
            self.store.save_state(self.state)
        await self._enforce(desired.targets(self.state.saved), desired.reason)

    def _remember_soc_min(self) -> float | None:
        """Aktuellen Mindestladezustand zu den Originalwerten legen (nur in ``state.saved``)."""
        v = self.status.get("power_mng.soc_min")
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v <= 1:
            return None
        self.state.saved["power_mng.soc_min"] = round(float(v), 4)
        return self.state.saved["power_mng.soc_min"]

    async def _write_and_verify(self, targets: list[tuple[str, Any]]) -> list[str]:
        assert self.conn is not None
        for name, value in targets:
            await self.conn.write_raw(name, value)
        check = await self.conn.read_many([n for n, _ in targets])
        bad = []
        for name, value in targets:
            if check.get(name) is not None:
                self.status[name] = check[name]
            if not values_equal(name, check.get(name), value):
                bad.append(name)
        return bad

    async def _enforce(self, targets: list[tuple[str, Any]], reason: str) -> None:
        todo = [(n, v) for n, v in targets if not values_equal(n, self.status.get(n), v)]
        if not todo:
            return
        key = tuple(todo)
        now = _time.monotonic()
        if key == self._last_enforce and now - self._last_enforce_at < REASSERT_PAUSE_S:
            return   # nicht im Sekundentakt erneut schreiben
        repeated = key == self._last_enforce
        self._last_enforce, self._last_enforce_at = key, now
        try:
            bad = await self._write_and_verify(todo)
        except (RctError, PermissionError) as exc:
            if not (repeated and self._enforce_failed):   # gleichen Fehler nicht alle 30 s protokollieren
                self.log_event("error", f"Schreiben fehlgeschlagen: {exc} – wird alle {REASSERT_PAUSE_S} s erneut versucht")
            self._enforce_failed = True
            return
        if bad:
            if not (repeated and self._enforce_failed):
                self.log_event("error", "Wechselrichter hat Werte nicht übernommen: " + ", ".join(bad)
                               + f" – wird alle {REASSERT_PAUSE_S} s erneut versucht")
            self._enforce_failed = True
            return
        if self._enforce_failed:
            self._enforce_failed = False
            self.log_event("info", f"Werte jetzt übernommen: {reason}")
        elif repeated:
            self.log_event("warn", f"Werte waren zurückgesetzt (Neustart des Wechselrichters oder andere App?) – "
                                   f"erneut gesetzt: {reason}")
        else:
            self.log_event("info", f"Am Wechselrichter gesetzt – {reason}")

    async def _restore(self, reason: str) -> None:
        saved = self.state.saved or {}
        targets: list[tuple[str, Any]] = []
        if isinstance(saved.get("power_mng.soc_min"), (int, float)):
            # Reserve zuerst zurück, damit sie gilt, sobald der Wechselrichter wieder selbst regelt
            targets.append(("power_mng.soc_min", float(saved["power_mng.soc_min"])))
        targets += [
            ("power_mng.soc_strategy", int(saved.get("power_mng.soc_strategy", STRATEGY_INTERNAL))),
            ("power_mng.battery_power_extern", 0.0),
        ]
        if "power_mng.use_grid_power_enable" in saved:
            targets.append(("power_mng.use_grid_power_enable", bool(saved["power_mng.use_grid_power_enable"])))
        try:
            bad = await self._write_and_verify(targets)
        except (RctError, PermissionError) as exc:
            self.log_event("error", f"Normalbetrieb konnte nicht hergestellt werden: {exc} – neuer Versuch folgt")
            return
        if bad:
            self.log_event("error", "Normalbetrieb unvollständig, nicht übernommen: " + ", ".join(bad))
            return
        self.state.managed = False
        self.state.saved = {}
        self.store.save_state(self.state)
        self._last_enforce = None
        self.log_event("info", f"Normalbetrieb wiederhergestellt ({reason})")

    # ------------------------------------------------------------------ Aktionen aus der Oberfläche
    def set_manual(self, mode: str, power_w: int = 3000, target_soc: int = 80,
                   until: datetime | None = None) -> None:
        self._require_writable()
        if mode not in (CHARGE, HOLD, NORMAL):
            raise ValidationError("Unbekannter Modus")
        now = self.clock()
        if until is not None and until <= now:
            raise ValidationError("Endzeit liegt in der Vergangenheit")
        service = battery_service_reason(self.status, check_status2=not self.state.managed)
        if mode in (CHARGE, HOLD) and service:
            raise ValidationError(f"{service} – bitte warten, bis das abgeschlossen ist")
        if mode == CHARGE:
            if not 10 <= target_soc <= 100:
                raise ValidationError("Ziel-Ladezustand 10–100 %")
            if not 100 <= power_w <= 30000:
                raise ValidationError("Ladeleistung 100–30000 W")
            soc = self._pct("battery.soc")
            if soc is not None and soc >= target_soc - charging.SOC_TOLERANCE:
                raise ValidationError(f"Batterie hat bereits {soc:.0f} % – Ziel liegt nicht darüber")
        if mode == NORMAL and until is None:
            # Pause gilt bis zum Ende des gerade laufenden Zeitfensters
            ends = [w[1] for s in self.cfg.schedules if s.enabled and (w := charging.window_for(s, now))]
            if not ends:
                self.clear_manual()
                return
            until = max(ends)
        self.state.manual = ManualMode(mode=mode, power_w=power_w, target_soc=target_soc, until=until, started=now)
        self.store.save_state(self.state)
        text = {CHARGE: f"Manuell: Laden mit {power_w} W bis {target_soc} %",
                HOLD: "Manuell: Entladesperre", NORMAL: "Manuell: Zeitpläne pausiert"}[mode]
        self.log_event("info", text + (f" (bis {until:%d.%m. %H:%M})" if until else ""))
        self.wake()

    def clear_manual(self) -> None:
        if self.state.manual is not None:
            self.state.manual = None
            self.store.save_state(self.state)
            self.log_event("info", "Manuelle Steuerung beendet")
        self.wake()

    async def emergency_restore(self) -> None:
        """Sofort Normalbetrieb herstellen, unabhängig vom gespeicherten Zustand."""
        self._require_writable()
        async with self._op_lock:
            conn = self._connection()
            if conn is None:
                raise Conflict("Kein Wechselrichter eingetragen")
            self.state.manual = None
            if not self.state.managed:
                self.state.saved = {}
            self.state.managed = True
            await self._restore("Notfall-Knopf")
            if self.state.managed:
                raise Conflict("Wechselrichter hat nicht alle Werte übernommen – siehe Protokoll")
        self.wake()

    async def write_setting(self, name: str, value: Any) -> Any:
        self._require_writable()
        async with self._op_lock:
            conn = self._connection()
            if conn is None or not self.connected:
                raise Conflict("Keine Verbindung zum Wechselrichter")
            if name in CONTROL_VALUES and self.state.managed:
                raise Conflict("Das Netzladen steuert diesen Wert gerade – bitte nach dem Ladevorgang ändern")
            v = validate(name, value, self.status, self.rated_w)
            old = self.status.get(name)
            try:
                bad = await self._write_and_verify([(name, v)])
            except (RctError, PermissionError) as exc:
                raise Conflict(f"Schreiben fehlgeschlagen: {exc}") from exc
            new = self.status.get(name)
            if bad:
                self.log_event("error", f"{SETTINGS[name].label}: Wechselrichter hat {v!r} nicht übernommen "
                                        f"(liest {new!r})")
                raise Conflict("Der Wechselrichter hat den Wert nicht übernommen")
            self.log_event("info", f"Einstellung geändert: {SETTINGS[name].label}: "
                                   f"{_fmt(name, old)} → {_fmt(name, new)}")
            return new

    async def read_params(self, names: list[str]) -> dict[str, Any]:
        async with self._op_lock:
            conn = self._connection()
            if conn is None:
                raise Conflict("Kein Wechselrichter eingetragen")
            # Unbekannte Objekte beantwortet das Gerät gar nicht -> kurzer Timeout, kein Wiederholen
            res = await conn.read_many(names, retry=False, timeout=1.5, max_consecutive_failures=6)
        return {k: jsonable(v) for k, v in res.items()}

    # ------------------------------------------------------------------ Preise & Prognose
    def context(self) -> charging.Context:
        cap = battery_capacity(self.status, self.device).get("capacity_wh")
        return charging.Context(capacity_wh=cap, prices=self.prices, pv_kwh=self.pv)

    def refresh_extras(self) -> None:
        """Preise/Prognose beim nächsten Durchlauf neu holen (nach Änderung der Einstellungen)."""
        self._prices_due = self._pv_due = 0.0
        self._extras_wake.set()

    async def _extras_loop(self) -> None:
        while True:
            try:
                await self.update_extras()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 – Schleife darf nie sterben
                log.exception("Fehler beim Abruf von Preisen/Prognose")
            try:
                await asyncio.wait_for(self._extras_wake.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass
            self._extras_wake.clear()

    async def update_extras(self) -> None:
        now = _time.monotonic()
        t = self.cfg.tariff
        if t.source == "none":
            self.prices, self.prices_info = [], {"error": None, "updated": None}
        elif now >= self._prices_due:
            try:
                slots = await prices.fetch_prices(t)
                self.prices = slots
                self.prices_info = {"error": None, "updated": self.clock().isoformat(timespec="seconds")}
                self.store.save_list("prices.json", [
                    {"start": p.start.isoformat(), "end": p.end.isoformat(), "ct": p.ct} for p in slots])
                # Nach 13 Uhr erscheinen die Preise für morgen – bis dahin öfter nachsehen
                tomorrow = (self.clock() + timedelta(days=1)).date()
                missing = self.clock().hour >= 13 and not any(p.start.date() == tomorrow for p in slots)
                self._prices_due = now + (PRICES_RETRY_S if missing else PRICES_REFRESH_S)
            except prices.PriceError as exc:
                self.prices_info = {**self.prices_info, "error": str(exc)}
                self._prices_due = now + PRICES_RETRY_S
        f = self.cfg.forecast
        if not f.enabled:
            self.pv, self.pv_info = {}, {"error": None, "updated": None}
        elif now >= self._pv_due:
            try:
                self.pv = await prices.fetch_forecast(f)
                self.pv_info = {"error": None, "updated": self.clock().isoformat(timespec="seconds")}
                self._pv_due = now + PV_REFRESH_S
            except prices.PriceError as exc:
                self.pv_info = {**self.pv_info, "error": str(exc)}
                self._pv_due = now + PV_RETRY_S

    def plan(self) -> dict:
        """Wochenplan: Fenster, voraussichtliche Ladezeiten, Preise und PV-Prognose."""
        now = self.clock()
        soc = self._pct("battery.soc")
        ctx = self.context()
        start = now - timedelta(hours=12)
        return {
            "now": now.isoformat(timespec="seconds"),
            "soc": soc,
            "capacity_wh": ctx.capacity_wh,
            "items": charging.preview(self.cfg, soc, self._pct("power_mng.soc_max"), self.rated_w, now, ctx),
            "prices": [{"start": p.start.isoformat(), "end": p.end.isoformat(), "ct": p.ct}
                       for p in self.prices if p.end > start],
            "pv_kwh": self.pv,
        }

    async def read_modules(self, max_age_s: float = MODULE_CACHE_S) -> dict:
        """Zellwerte aller Module (zwischengespeichert – das Lesen dauert einige Sekunden)."""
        async with self._modules_lock:
            if self._modules is not None and _time.monotonic() - self._modules_at < max_age_s:
                return self._modules
            async with self._op_lock:
                conn = self._connection()
                if conn is None:
                    raise Conflict("Kein Wechselrichter eingetragen")
                raw: dict[int, dict[str, Any]] = {}
                failures = 0
                for slot in modules.module_slots(self.device):
                    raw[slot] = {}
                    for key, tmpl in zip(("cells", "resist", "stat"), modules.MODULE_READ_NAMES):
                        try:
                            # Das Gerät lässt einzelne Anfragen gelegentlich unbeantwortet -> einmal wiederholen
                            raw[slot][key] = await conn.read(tmpl.format(i=slot), retry=True,
                                                             timeout=MODULE_READ_TIMEOUT_S)
                            failures = 0
                        except (RctError, KeyError, ValueError) as exc:
                            log.debug("Modulwert %s nicht lesbar: %s", tmpl.format(i=slot), exc)
                            raw[slot][key] = None
                            failures += 1
                            if failures >= 4:
                                raise Conflict("Der Wechselrichter liefert keine Modulwerte") from exc
                status = dict(self.status)
            result = {**modules.summarize(raw, self.device, status),
                      "at": self.clock().isoformat(timespec="seconds")}
            if raw:   # Geräteinfos noch nicht da -> nicht zwischenspeichern
                self._modules, self._modules_at = result, _time.monotonic()
            return result

    # ------------------------------------------------------------------ Anzeige
    def snapshot(self) -> dict:
        now = self.clock()
        schedules = []
        for s in self.cfg.schedules:
            w = charging.next_window(s, now)
            schedules.append({**s.model_dump(), "next_start": w[0].isoformat() if w else None,
                              "next_end": w[1].isoformat() if w else None,
                              "active": bool(s.enabled and charging.window_for(s, now))})
        return {
            "now": now.isoformat(timespec="seconds"),
            "read_only": self.read_only,
            "connected": self.connected,
            "last_error": self.last_error,
            "status_at": self.status_at.isoformat(timespec="seconds") if self.status_at else None,
            "status": {k: jsonable(v) for k, v in self.status.items()},
            "device": {k: jsonable(v) for k, v in self.device.items()},
            "battery": battery_capacity(self.status, self.device),
            "battery_service": (battery_service_reason(self.status, check_status2=not self.state.managed)
                                if self.connected else None),
            "rated_w": self.rated_w,
            "control": {
                "desired": self.desired.kind, "reason": self.desired.reason,
                "power_w": self.desired.power_w, "target_soc": self.desired.target_soc,
                "managed": self.state.managed, "saved": self.state.saved,
                "manual": self.state.manual.model_dump(mode="json") if self.state.manual else None,
            },
            "automation_enabled": self.cfg.automation_enabled,
            "max_charge_power_w": self.cfg.max_charge_power_w,
            "schedules": schedules,
            "tariff": {"source": self.cfg.tariff.source, **self.prices_info,
                       "current_ct": (lambda p: p.ct if p else None)(self.context().slot_at(now))},
            "forecast": {"enabled": self.cfg.forecast.enabled, **self.pv_info,
                         "today_kwh": self.pv.get(now.date().isoformat()),
                         "tomorrow_kwh": self.pv.get((now + timedelta(days=1)).date().isoformat())},
        }


def _fmt(name: str, v: Any) -> str:
    s = SETTINGS.get(name)
    if v is None:
        return "?"
    if s is None:
        return str(v)
    if s.kind == "percent":
        return f"{float(v) * 100:.0f} %"
    if s.kind == "watts":
        return f"{float(v):.0f} W"
    if s.kind == "bool":
        return "an" if v else "aus"
    return str(v)
