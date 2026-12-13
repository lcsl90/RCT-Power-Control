"""Entscheidungslogik für das Netzladen (ohne Ein-/Ausgabe, damit gut testbar).

Zustände, die das Tool am Wechselrichter herstellt:

* NORMAL – Wechselrichter regelt selbst (Originalwerte wiederhergestellt).
* CHARGE – SOC-Strategie „Extern“ + negative Batterie-Sollleistung = Laden aus dem Netz
           (Mindestladezustand dabei vorübergehend 5 %, siehe SOC_MIN_WHILE_CHARGING).
* HOLD   – SOC-Strategie „Extern“ + Sollleistung 0 W = Batterie wird weder geladen noch entladen.

Ladefenster können auf drei Arten laden (``Schedule.strategy``):

* sofort            – ab Fensterbeginn mit der eingestellten Leistung
* Ziel bis Uhrzeit  – so spät wie möglich, damit das Ziel genau zum Fensterende erreicht ist
* günstigste Zeiten – nur in den billigsten Preisabschnitten des Fensters (Tibber/Börsenpreis)
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from .storage import CHEAPEST, DEADLINE, Config, RuntimeState, Schedule

NORMAL, CHARGE, HOLD = "normal", "charge", "hold"

STRATEGY_EXTERNAL = 2
STRATEGY_INTERNAL = 4

# Unter power_mng.soc_min gilt die Batterie für den Wechselrichter als „leer“: Er lädt dann nur
# mit der Erhaltungsladung (soc_charge_power, Werk 100 W) bis soc_min nach und ignoriert die
# externe Sollleistung – auch unter Strategie „Extern“. Beim Netzladen wird soc_min deshalb
# vorübergehend auf diesen Wert gesenkt (wie evcc: „can't go lower than 5%“) und danach
# zurückgestellt.
SOC_MIN_WHILE_CHARGING = 0.05

# Toleranz beim Vergleich mit dem Ziel-Ladezustand (Prozentpunkte)
SOC_TOLERANCE = 0.5
# Netz -> Batterie: Wandlungsverluste beim Laden
CHARGE_EFFICIENCY = 0.92
# Sicherheitszuschlag auf die berechnete Ladedauer
TIME_MARGIN = 1.15
DEADLINE_BUFFER = timedelta(minutes=15)


@dataclass(frozen=True)
class Desired:
    kind: str
    power_w: float = 0.0
    source: str = ""          # "manual", Zeitplan-ID oder ""
    reason: str = ""
    target_soc: float | None = None

    def targets(self, saved: Mapping[str, Any] | None = None) -> list[tuple[str, object]]:
        """Zu schreibende Werte in der richtigen Reihenfolge (Strategie zuletzt).

        ``saved`` sind die vor der Übernahme gesicherten Originalwerte. Nur wenn der
        Original-Mindestladezustand gesichert ist, wird soc_min angefasst – sonst ließe er sich
        nicht zuverlässig zurückstellen."""
        soc_min = (saved or {}).get("power_mng.soc_min")
        soc_min = float(soc_min) if isinstance(soc_min, (int, float)) and not isinstance(soc_min, bool) else None
        if self.kind == CHARGE:
            out: list[tuple[str, object]] = [
                ("power_mng.use_grid_power_enable", True),
                ("power_mng.battery_power_extern", -float(self.power_w)),
            ]
            if soc_min is not None and soc_min > SOC_MIN_WHILE_CHARGING:
                out.append(("power_mng.soc_min", SOC_MIN_WHILE_CHARGING))
            out.append(("power_mng.soc_strategy", STRATEGY_EXTERNAL))
            return out
        if self.kind == HOLD:
            # Beim Halten gilt wieder die eigene Reserve des Nutzers
            out = [("power_mng.soc_min", soc_min)] if soc_min is not None else []
            return out + [
                ("power_mng.battery_power_extern", 0.0),
                ("power_mng.soc_strategy", STRATEGY_EXTERNAL),
            ]
        return []


@dataclass(frozen=True)
class PriceSlot:
    start: datetime     # lokale Zeit (naiv), wie alle Zeiten in dieser Datei
    end: datetime
    ct: float           # Cent je kWh (Endpreis)


@dataclass
class Context:
    """Was die Entscheidung außer dem Ladestand noch braucht."""
    capacity_wh: float | None = None                       # Kapazität der Batterie
    prices: list[PriceSlot] = field(default_factory=list)  # aufsteigend nach Zeit
    pv_kwh: dict[str, float] = field(default_factory=dict)  # Datum (ISO) -> erwarteter PV-Ertrag

    def slot_at(self, t: datetime) -> PriceSlot | None:
        return next((p for p in self.prices if p.start <= t < p.end), None)


# ----------------------------------------------------------------------------- Zeitfenster
def _de(v: float, digits: int = 1) -> str:
    """Zahl mit deutschem Dezimalkomma für Anzeigetexte."""
    return f"{v:.{digits}f}".replace(".", ",")


def _hm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def _window_on(s: Schedule, day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, _hm(s.start))
    end = datetime.combine(day, _hm(s.end))
    if end <= start:
        end += timedelta(days=1)
    return start, end


def windows(s: Schedule, frm: datetime, until: datetime) -> list[tuple[datetime, datetime]]:
    """Alle Fenster, die sich mit [frm, until) überschneiden. Fenster über Mitternacht
    gehören zu dem Tag, an dem sie beginnen."""
    if s.date:
        w = _window_on(s, date.fromisoformat(s.date))
        return [w] if w[1] > frm and w[0] < until else []
    out = []
    day = (frm - timedelta(days=1)).date()
    while datetime.combine(day, time()) < until:
        if day.weekday() in s.days:
            w = _window_on(s, day)
            if w[1] > frm and w[0] < until:
                out.append(w)
        day += timedelta(days=1)
    return out


def window_for(s: Schedule, now: datetime) -> tuple[datetime, datetime] | None:
    """Aktives Zeitfenster eines Zeitplans oder None."""
    return next((w for w in windows(s, now, now + timedelta(seconds=1)) if w[0] <= now < w[1]), None)


def next_window(s: Schedule, now: datetime) -> tuple[datetime, datetime] | None:
    """Laufendes oder nächstes Fenster (für die Anzeige)."""
    ws = windows(s, now, now + timedelta(days=8))
    return ws[0] if ws else None


def effective_target(target_pct: float, soc_max_pct: float | None) -> float:
    """Über soc_max lädt der Wechselrichter nicht – Ziel entsprechend kappen."""
    if soc_max_pct is None:
        return target_pct
    return min(target_pct, soc_max_pct)


# ----------------------------------------------------------------------------- Planung
def hours_needed(soc_pct: float, target_pct: float, capacity_wh: float | None, power_w: float) -> float | None:
    """Ladedauer bis zum Ziel inkl. Verlusten und Sicherheitszuschlag (None = unbekannt)."""
    if not capacity_wh or power_w <= 0:
        return None
    missing = max(0.0, target_pct - soc_pct) / 100 * capacity_wh / CHARGE_EFFICIENCY
    return missing / power_w * TIME_MARGIN


def cheapest_slots(prices: list[PriceSlot], start: datetime, end: datetime, hours: float,
                   max_price: float | None = None) -> list[PriceSlot]:
    """Billigste Abschnitte in [start, end), bis ``hours`` Ladezeit zusammenkommen.
    Abschnitte werden auf das Fenster zugeschnitten. Ergebnis zeitlich sortiert."""
    cands = []
    for p in prices:
        s, e = max(p.start, start), min(p.end, end)
        if e > s and (max_price is None or p.ct <= max_price):
            cands.append(PriceSlot(s, e, p.ct))
    chosen: list[PriceSlot] = []
    total = 0.0
    for p in sorted(cands, key=lambda p: (p.ct, p.start)):
        if total >= hours - 1e-9:
            break
        chosen.append(p)
        total += (p.end - p.start).total_seconds() / 3600
    return sorted(chosen, key=lambda p: p.start)


def _pv_skip(s: Schedule, end: datetime, ctx: Context) -> float | None:
    """PV-Prognose (kWh), wenn das Fenster deswegen entfällt – sonst None."""
    if s.pv_skip_kwh is None:
        return None
    pv = ctx.pv_kwh.get(end.date().isoformat())
    return pv if pv is not None and pv >= s.pv_skip_kwh else None


# ----------------------------------------------------------------------------- Entscheidung
def _evaluate(s: Schedule, ws: datetime, we: datetime, state: RuntimeState, soc_pct: float,
              soc_max_pct: float | None, cap, now: datetime, ctx: Context,
              events: list[str]) -> Desired:
    if s.action == HOLD:
        return Desired(HOLD, source=s.id, reason=f"„{s.name}“: Entladesperre bis {we:%H:%M}")

    pv = _pv_skip(s, we, ctx)
    if pv is not None:
        return Desired(NORMAL, source=s.id,
                       reason=f"„{s.name}“: entfällt – PV-Prognose {_de(pv)} kWh (ab {_de(s.pv_skip_kwh, 0)} kWh)")

    target = effective_target(s.target_soc, soc_max_pct)
    key = ws.isoformat()
    reached = state.reached.get(s.id) == key
    if not reached and soc_pct >= target - SOC_TOLERANCE:
        state.reached[s.id] = key
        reached = True
        events.append(f"„{s.name}“: Ziel {target:.0f} % erreicht")
    if reached:
        if s.hold_after_target:
            return Desired(HOLD, source=s.id, target_soc=target,
                           reason=f"„{s.name}“: Ziel erreicht, Batterie gehalten bis {we:%H:%M}")
        return Desired(NORMAL, source=s.id, reason=f"„{s.name}“: Ziel erreicht")

    power = cap(s.power_w)
    charge = Desired(CHARGE, power, s.id, f"„{s.name}“: Laden bis {target:.0f} % (bis {we:%H:%M})", target)
    hrs = hours_needed(soc_pct, target, ctx.capacity_wh, power)

    if s.strategy == CHEAPEST:
        slot = ctx.slot_at(now)
        if slot is None:
            # Ohne Preise lieber das Ziel sicher erreichen
            d = _deadline(s, ws, we, state, now, hrs, charge, target)
            return Desired(d.kind, d.power_w, d.source, d.reason + " – keine Preisdaten, lade zum Fensterende",
                           d.target_soc)
        plan_key = f"{key}|{slot.start.isoformat()}"
        plan = state.slot_plan.get(s.id)
        if not plan or plan.get("key") != plan_key:
            # Neu planen nur an Abschnittsgrenzen – innerhalb eines Abschnitts bleibt es dabei
            chosen = cheapest_slots(ctx.prices, now, we, hrs if hrs is not None else 1e9, s.max_price_ct)
            plan = {"key": plan_key, "charge": any(c.start <= now < c.end for c in chosen),
                    "next": next((c.start.isoformat() for c in chosen if c.start > now), None)}
            state.slot_plan[s.id] = plan
        if plan["charge"]:
            return Desired(CHARGE, power, s.id,
                           f"„{s.name}“: günstiger Abschnitt ({_de(slot.ct)} ct/kWh), Ziel {target:.0f} %", target)
        nxt = f" – nächster Ladeabschnitt {datetime.fromisoformat(plan['next']):%H:%M}" if plan.get("next") else ""
        why = "Preis über der Grenze" if s.max_price_ct is not None and slot.ct > s.max_price_ct else \
            "wartet auf günstigere Preise"
        return Desired(NORMAL, source=s.id, reason=f"„{s.name}“: {why} ({_de(slot.ct)} ct/kWh){nxt}")

    if s.strategy == DEADLINE:
        return _deadline(s, ws, we, state, now, hrs, charge, target)
    return charge


def _deadline(s: Schedule, ws: datetime, we: datetime, state: RuntimeState, now: datetime,
              hrs: float | None, charge: Desired, target: float) -> Desired:
    key = ws.isoformat()
    if state.started.get(s.id) == key or hrs is None:
        return charge
    start = we - timedelta(hours=hrs) - DEADLINE_BUFFER
    if now >= start:
        state.started[s.id] = key   # einmal begonnen wird durchgeladen (kein Hin und Her)
        return charge
    return Desired(NORMAL, source=s.id,
                   reason=f"„{s.name}“: startet ca. {start:%H:%M} – Ziel {target:.0f} % bis {we:%H:%M}")


def decide(cfg: Config, state: RuntimeState, soc_pct: float, soc_max_pct: float | None,
           power_cap_w: float, now: datetime, ctx: Context | None = None) -> tuple[Desired, list[str]]:
    """Ermittelt den gewünschten Zustand. Kann ``state`` ändern (manueller Modus beendet,
    Ziel erreicht, Planung). Liefert zusätzlich Ereignistexte für das Protokoll."""
    ctx = ctx or Context()
    events: list[str] = []

    def cap(p: float) -> float:
        return float(max(0.0, min(p, cfg.max_charge_power_w, power_cap_w)))

    # 1) Manuelle Steuerung hat Vorrang
    m = state.manual
    if m is not None:
        if m.until is not None and now >= m.until:
            state.manual = None
            events.append("Manuelle Steuerung beendet (Endzeit erreicht)")
        elif m.mode == HOLD:
            return Desired(HOLD, source="manual", reason="Manuell: Entladesperre"), events
        elif m.mode == NORMAL:
            return Desired(NORMAL, source="manual", reason="Manuell: Zeitpläne pausiert"), events
        elif m.mode == CHARGE:
            target = effective_target(m.target_soc, soc_max_pct)
            if soc_pct >= target - SOC_TOLERANCE:
                state.manual = None
                events.append(f"Manuelles Laden beendet: {soc_pct:.0f} % erreicht (Ziel {target:.0f} %)")
            else:
                return Desired(CHARGE, cap(m.power_w), "manual",
                               f"Manuell: Laden bis {target:.0f} %", target), events
        else:
            state.manual = None

    # 2) Zeitpläne
    active: list[tuple[Schedule, tuple[datetime, datetime]]] = []
    if cfg.automation_enabled:
        for s in cfg.schedules:
            if s.enabled:
                w = window_for(s, now)
                if w:
                    active.append((s, w))

    # Merker vergangener Fenster vergessen
    live_keys = {s.id: w[0].isoformat() for s, w in active}
    for store in (state.reached, state.started):
        for sid in list(store):
            if live_keys.get(sid) != store[sid]:
                del store[sid]
    for sid in list(state.slot_plan):
        if not str(state.slot_plan[sid].get("key", "")).startswith(f"{live_keys.get(sid)}|"):
            del state.slot_plan[sid]

    results = [_evaluate(s, ws, we, state, soc_pct, soc_max_pct, cap, now, ctx, events)
               for s, (ws, we) in active]
    charging = [d for d in results if d.kind == CHARGE]
    if charging:
        return max(charging, key=lambda d: (d.target_soc or 0, d.power_w)), events
    holding = [d for d in results if d.kind == HOLD]
    if holding:
        return holding[0], events
    if results:   # z. B. „wartet auf günstigere Preise“ – Grund anzeigen
        return results[0], events
    return Desired(NORMAL, reason="Automatik des Wechselrichters"), events


# ----------------------------------------------------------------------------- Vorschau
def preview(cfg: Config, soc_pct: float | None, soc_max_pct: float | None, power_cap_w: float,
            now: datetime, ctx: Context, hours: int = 7 * 24) -> list[dict]:
    """Geplante Fenster der nächsten Tage für den Wochenplan. Ladezeiten sind Schätzungen
    auf Basis des aktuellen Ladestands."""
    until = now + timedelta(hours=hours)
    out = []
    for s in cfg.schedules:
        for ws, we in windows(s, now - timedelta(hours=12), until):
            item = {"id": s.id, "name": s.name, "action": s.action, "strategy": s.strategy,
                    "enabled": s.enabled and cfg.automation_enabled, "start": ws.isoformat(), "end": we.isoformat(),
                    "target_soc": s.target_soc, "blocks": [], "note": ""}
            out.append(item)
            if s.action == HOLD:
                item["blocks"] = [{"start": ws.isoformat(), "end": we.isoformat(), "kind": "hold"}]
                continue
            pv = _pv_skip(s, we, ctx)
            if pv is not None:
                item["note"] = f"entfällt voraussichtlich – PV-Prognose {_de(pv)} kWh"
                continue
            target = effective_target(s.target_soc, soc_max_pct)
            power = max(0.0, min(s.power_w, cfg.max_charge_power_w, power_cap_w))
            hrs = hours_needed(soc_pct, target, ctx.capacity_wh, power) if soc_pct is not None else None
            if hrs is None:
                item["note"] = "Ladedauer unbekannt"
                continue
            if hrs <= 0:
                item["note"] = "Ziel bereits erreicht"
                continue
            if s.strategy == CHEAPEST:
                known = [p for p in ctx.prices if p.end > max(ws, now) and p.start < we]
                if not known:
                    item["note"] = "Preise noch nicht veröffentlicht"
                    continue
                chosen = cheapest_slots(ctx.prices, max(ws, now), we, hrs, s.max_price_ct)
                item["blocks"] = [{"start": c.start.isoformat(), "end": c.end.isoformat(), "kind": "charge",
                                   "ct": round(c.ct, 2)} for c in chosen]
                if known[-1].end < we:
                    item["note"] = f"Preise bis {known[-1].end:%H:%M} bekannt"
                continue
            span = timedelta(hours=hrs)
            if s.strategy == DEADLINE:
                b0, b1 = max(ws, we - span - DEADLINE_BUFFER), we
            else:
                b0, b1 = ws, min(we, ws + span)
            item["blocks"] = [{"start": b0.isoformat(), "end": b1.isoformat(), "kind": "charge"}]
    return sorted(out, key=lambda i: i["start"])
