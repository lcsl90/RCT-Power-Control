"""Erweiterte Ladeplanung: Termine, Entladesperre, Ziel bis Uhrzeit, günstigste Zeiten, PV-Prognose."""
from datetime import datetime, timedelta

import pytest

from rctcontrol.charging import (CHARGE, HOLD, NORMAL, Context, PriceSlot, cheapest_slots, decide,
                                 hours_needed, preview, window_for, windows)
from rctcontrol.prices import PriceError, parse_energy_charts, parse_tibber, slots_from_starts
from rctcontrol.storage import Config, RuntimeState, Schedule

MON = datetime(2026, 12, 7)   # Montag
CAP = 7500.0                  # Wh


def at(day: int, hh: int, mm: int = 0) -> datetime:
    return MON + timedelta(days=day, hours=hh, minutes=mm)


def run(s: Schedule, soc: float, now: datetime, state: RuntimeState | None = None, ctx: Context | None = None,
        **cfg):
    state = state or RuntimeState()
    d, _ = decide(Config(schedules=[s], **cfg), state, soc, 97, 10000, now, ctx or Context(capacity_wh=CAP))
    return d, state


def hourly(start: datetime, prices: list[float]) -> list[PriceSlot]:
    return [PriceSlot(start + timedelta(hours=i), start + timedelta(hours=i + 1), p) for i, p in enumerate(prices)]


# ----------------------------------------------------------------------------- Fenster
def test_one_off_date_ignores_weekdays():
    s = Schedule(date="2026-12-24", days=[], start="22:00", end="03:00")
    assert window_for(s, datetime(2026, 12, 24, 23)) == (datetime(2026, 12, 24, 22), datetime(2026, 12, 25, 3))
    assert window_for(s, datetime(2026, 12, 25, 2)) is not None
    assert window_for(s, datetime(2026, 12, 31, 23)) is None
    assert windows(s, datetime(2026, 12, 26), datetime(2027, 1, 5)) == []


def test_schedule_needs_day_or_date():
    with pytest.raises(ValueError):
        Schedule(days=[], start="01:00", end="02:00")
    with pytest.raises(ValueError):
        Schedule(date="24.12.2026", start="01:00", end="02:00")


def test_hold_window_blocks_discharge():
    s = Schedule(action="hold", days=[0], start="17:00", end="21:00")
    d, _ = run(s, 50, at(0, 18))
    assert d.kind == HOLD and "Entladesperre" in d.reason


def test_charge_beats_hold_when_both_active():
    c = Schedule(name="Laden", days=[0], start="17:00", end="21:00", target_soc=80)
    h = Schedule(name="Sperre", action="hold", days=[0], start="17:00", end="21:00")
    d, _ = decide(Config(schedules=[h, c]), RuntimeState(), 40, 97, 10000, at(0, 18), Context(capacity_wh=CAP))
    assert d.kind == CHARGE


# ----------------------------------------------------------------------------- Ziel bis Uhrzeit
def test_hours_needed_includes_losses_and_margin():
    h = hours_needed(30, 80, CAP, 3000)
    assert h == pytest.approx(0.5 * CAP / 0.92 / 3000 * 1.15)
    assert hours_needed(30, 80, None, 3000) is None
    assert hours_needed(90, 80, CAP, 3000) == 0


def test_deadline_waits_then_charges_and_keeps_going():
    s = Schedule(days=[0], start="22:00", end="06:00", target_soc=80, power_w=3000, strategy="deadline")
    need = hours_needed(30, 80, CAP, 3000)
    start = at(1, 6) - timedelta(hours=need, minutes=15)
    d, st = run(s, 30, at(0, 23))
    assert d.kind == NORMAL and "startet ca." in d.reason
    d, st = run(s, 30, start + timedelta(minutes=1), st)
    assert d.kind == CHARGE
    # Später reicht die Zeit rechnerisch wieder – trotzdem nicht abbrechen
    d, st = run(s, 70, start + timedelta(minutes=20), st)
    assert d.kind == CHARGE
    d, st = run(s, 80, start + timedelta(minutes=40), st)
    assert d.kind == HOLD   # Ziel erreicht, hold_after_target


def test_deadline_without_capacity_charges_immediately():
    s = Schedule(days=[0], start="22:00", end="06:00", strategy="deadline")
    d, _ = run(s, 30, at(0, 22, 5), ctx=Context(capacity_wh=None))
    assert d.kind == CHARGE


# ----------------------------------------------------------------------------- Günstigste Zeiten
def test_cheapest_slots_selection_and_clipping():
    p = hourly(at(0, 22), [30, 20, 10, 15, 25, 40, 50, 60])   # 22..06 Uhr
    chosen = cheapest_slots(p, at(0, 22, 30), at(1, 6), 2.0)
    assert [c.ct for c in chosen] == [10, 15]
    assert cheapest_slots(p, at(0, 22), at(1, 6), 3.0, max_price=12) == [p[2]]
    clipped = cheapest_slots(p, at(0, 22, 30), at(1, 6), 10, max_price=30)
    assert clipped[0].start == at(0, 22, 30)


def test_cheapest_charges_only_in_cheap_hours_and_is_stable_within_slot():
    s = Schedule(days=[0], start="22:00", end="06:00", target_soc=80, power_w=4000, strategy="cheapest")
    ctx = Context(capacity_wh=CAP, prices=hourly(at(0, 22), [30, 20, 10, 15, 25, 40, 50, 60]))
    d, st = run(s, 50, at(0, 22, 10), ctx=ctx)
    assert d.kind == NORMAL and "wartet auf günstigere Preise" in d.reason and "00:00" in d.reason
    d, st = run(s, 50, at(1, 0, 5), st, ctx)
    assert d.kind == CHARGE and "10,0 ct/kWh" in d.reason
    # Im selben Abschnitt bleibt es beim Laden, auch wenn rechnerisch weniger nötig wäre
    d, st = run(s, 75, at(1, 0, 50), st, ctx)
    assert d.kind == CHARGE


def test_cheapest_respects_price_cap():
    s = Schedule(days=[0], start="22:00", end="06:00", strategy="cheapest", max_price_ct=12)
    ctx = Context(capacity_wh=CAP, prices=hourly(at(0, 22), [30, 20, 10, 15, 25, 40, 50, 60]))
    d, _ = run(s, 30, at(1, 1, 10), ctx=ctx)
    assert d.kind == NORMAL and "Preis über der Grenze" in d.reason


def test_cheapest_without_prices_falls_back_to_deadline():
    s = Schedule(days=[0], start="22:00", end="06:00", strategy="cheapest", power_w=3000)
    d, _ = run(s, 30, at(1, 5, 30))
    assert d.kind == CHARGE and "keine Preisdaten" in d.reason


# ----------------------------------------------------------------------------- PV-Prognose
def test_pv_forecast_skips_window():
    s = Schedule(days=[0], start="22:00", end="06:00", pv_skip_kwh=10)
    ctx = Context(capacity_wh=CAP, pv_kwh={"2026-12-08": 12.5})
    d, _ = run(s, 30, at(0, 23), ctx=ctx)
    assert d.kind == NORMAL and "PV-Prognose 12,5 kWh" in d.reason
    d, _ = run(s, 30, at(0, 23), ctx=Context(capacity_wh=CAP, pv_kwh={"2026-12-08": 4}))
    assert d.kind == CHARGE


# ----------------------------------------------------------------------------- Vorschau
def test_preview_blocks():
    cheap = Schedule(id="c", days=[0], start="22:00", end="06:00", target_soc=80, power_w=4000, strategy="cheapest")
    dl = Schedule(id="d", days=[1], start="22:00", end="06:00", target_soc=80, power_w=3000, strategy="deadline")
    hold = Schedule(id="h", action="hold", days=[0], start="17:00", end="20:00")
    ctx = Context(capacity_wh=CAP, prices=hourly(at(0, 22), [30, 20, 10, 15, 25, 40, 50, 60]))
    items = preview(Config(schedules=[cheap, dl, hold]), 50, 97, 10000, at(0, 12), ctx, hours=48)
    by = {(i["id"], i["start"][:10]): i for i in items}
    c = by[("c", "2026-12-07")]
    assert [b["ct"] for b in c["blocks"]] == [10, 15][:len(c["blocks"])] and c["blocks"]
    d = by[("d", "2026-12-08")]
    assert d["blocks"][0]["end"] == at(2, 6).isoformat()
    assert by[("h", "2026-12-07")]["blocks"][0]["kind"] == "hold"


# ----------------------------------------------------------------------------- Preisquellen
def test_parse_energy_charts_gross_price():
    t0 = int(datetime(2026, 12, 9, 0, 0).timestamp())
    data = {"unix_seconds": [t0, t0 + 900, t0 + 1800], "price": [100.0, None, 50.0], "unit": "EUR / MWh"}
    slots = parse_energy_charts(data, vat_pct=19, surcharge_ct=20)
    assert slots[0].ct == pytest.approx(10 * 1.19 + 20)
    assert len(slots) == 2


def test_parse_tibber_quarter_hours_and_errors():
    data = {"data": {"viewer": {"homes": [{"currentSubscription": None}, {"currentSubscription": {"priceInfo": {
        "today": [{"total": 0.2512, "startsAt": "2026-12-09T00:00:00.000+01:00"},
                  {"total": 0.2401, "startsAt": "2026-12-09T00:15:00.000+01:00"}],
        "tomorrow": []}}}]}}}
    slots = parse_tibber(data)
    assert slots[0].ct == pytest.approx(25.12) and slots[0].end - slots[0].start == timedelta(minutes=15)
    with pytest.raises(PriceError, match="Token ungültig"):
        parse_tibber({"errors": [{"message": "invalid token", "extensions": {"code": "UNAUTHENTICATED"}}]})


def test_slots_from_starts_hourly_default():
    s = slots_from_starts([(datetime(2026, 1, 1, 0), 10.0)])
    assert s[0].end == datetime(2026, 1, 1, 1)
