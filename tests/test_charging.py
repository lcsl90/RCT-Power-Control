from datetime import datetime

from rctcontrol import charging
from rctcontrol.charging import CHARGE, HOLD, NORMAL, decide, next_window, window_for
from rctcontrol.storage import Config, ManualMode, RuntimeState, Schedule

# 2026-12-07 ist ein Montag
MON = datetime(2026, 12, 7)


def at(day_offset: int, hh: int, mm: int = 0) -> datetime:
    return MON.replace(day=7 + day_offset, hour=hh, minute=mm)


def test_window_simple():
    s = Schedule(start="02:00", end="05:00", days=[0])
    assert window_for(s, at(0, 1, 59)) is None
    assert window_for(s, at(0, 2, 0)) == (at(0, 2), at(0, 5))
    assert window_for(s, at(0, 4, 59)) is not None
    assert window_for(s, at(0, 5, 0)) is None
    assert window_for(s, at(1, 3, 0)) is None  # Dienstag nicht ausgewählt


def test_window_over_midnight_belongs_to_start_day():
    s = Schedule(start="22:00", end="06:00", days=[0])  # nur Montag
    assert window_for(s, at(0, 23)) == (at(0, 22), at(1, 6))
    assert window_for(s, at(1, 5, 30)) == (at(0, 22), at(1, 6))   # Dienstag früh, Fenster vom Montag
    assert window_for(s, at(1, 22, 30)) is None                   # Dienstagabend nicht


def test_next_window_skips_days():
    s = Schedule(start="02:00", end="04:00", days=[3])  # Donnerstag
    start, end = next_window(s, at(0, 12))
    assert start == at(3, 2) and end == at(3, 4)


def cfg_with(*schedules: Schedule, max_w: int = 5000) -> Config:
    return Config(schedules=list(schedules), max_charge_power_w=max_w)


def test_charges_inside_window_and_caps_power():
    s = Schedule(start="02:00", end="05:00", target_soc=80, power_w=8000)
    d, _ = decide(cfg_with(s, max_w=5000), RuntimeState(), 30, 97, 10000, at(0, 3))
    assert d.kind == CHARGE and d.power_w == 5000
    assert d.targets()[-1] == ("power_mng.soc_strategy", charging.STRATEGY_EXTERNAL)
    assert ("power_mng.battery_power_extern", -5000.0) in d.targets()


def test_charge_lowers_soc_min_before_strategy_and_hold_restores_it():
    saved = {"power_mng.soc_min": 0.30, "power_mng.soc_strategy": 4}
    charge = charging.Desired(CHARGE, 5000).targets(saved)
    names = [n for n, _ in charge]
    assert ("power_mng.soc_min", charging.SOC_MIN_WHILE_CHARGING) in charge
    assert names.index("power_mng.soc_min") < names.index("power_mng.soc_strategy") == len(names) - 1
    hold = charging.Desired(HOLD).targets(saved)
    assert hold[0] == ("power_mng.soc_min", 0.30)
    assert hold[-1] == ("power_mng.soc_strategy", charging.STRATEGY_EXTERNAL)


def test_soc_min_untouched_without_saved_original_or_when_already_low():
    assert "power_mng.soc_min" not in dict(charging.Desired(CHARGE, 3000).targets())
    assert "power_mng.soc_min" not in dict(charging.Desired(CHARGE, 3000).targets({"power_mng.soc_min": 0.05}))
    assert "power_mng.soc_min" not in dict(charging.Desired(HOLD).targets())


def test_outside_window_is_normal():
    s = Schedule(start="02:00", end="05:00")
    d, _ = decide(cfg_with(s), RuntimeState(), 30, 97, 10000, at(0, 6))
    assert d.kind == NORMAL


def test_target_reached_holds_and_does_not_restart():
    s = Schedule(start="02:00", end="05:00", target_soc=80, hold_after_target=True)
    st = RuntimeState()
    d, ev = decide(cfg_with(s), st, 80.2, 97, 10000, at(0, 3))
    assert d.kind == HOLD and ev
    # SOC fällt wieder etwas – im selben Fenster kein Neustart (kein Pendeln)
    d, _ = decide(cfg_with(s), st, 76, 97, 10000, at(0, 4))
    assert d.kind == HOLD
    # nach Fensterende normal, Markierung vergessen
    d, _ = decide(cfg_with(s), st, 76, 97, 10000, at(0, 5, 1))
    assert d.kind == NORMAL and st.reached == {}


def test_target_reached_without_hold_is_normal():
    s = Schedule(start="02:00", end="05:00", target_soc=60, hold_after_target=False)
    d, _ = decide(cfg_with(s), RuntimeState(), 61, 97, 10000, at(0, 3))
    assert d.kind == NORMAL


def test_target_capped_by_soc_max():
    s = Schedule(start="02:00", end="05:00", target_soc=100)
    d, _ = decide(cfg_with(s), RuntimeState(), 96.8, 97, 10000, at(0, 3))
    assert d.kind == HOLD   # 97 % ist das Maximum des Wechselrichters


def test_automation_disabled():
    s = Schedule(start="02:00", end="05:00")
    cfg = cfg_with(s)
    cfg.automation_enabled = False
    d, _ = decide(cfg, RuntimeState(), 30, 97, 10000, at(0, 3))
    assert d.kind == NORMAL


def test_highest_target_wins_when_overlapping():
    a = Schedule(name="a", start="01:00", end="05:00", target_soc=50)
    b = Schedule(name="b", start="02:00", end="04:00", target_soc=90)
    d, _ = decide(cfg_with(a, b), RuntimeState(), 60, 97, 10000, at(0, 3))
    assert d.kind == CHARGE and d.source == b.id


def test_manual_charge_until_target_then_clears():
    st = RuntimeState(manual=ManualMode(mode="charge", power_w=2000, target_soc=50))
    d, _ = decide(cfg_with(), st, 40, 97, 10000, at(0, 12))
    assert d.kind == CHARGE and d.power_w == 2000
    d, ev = decide(cfg_with(), st, 50, 97, 10000, at(0, 12, 30))
    assert d.kind == NORMAL and st.manual is None and ev


def test_manual_until_expires():
    st = RuntimeState(manual=ManualMode(mode="hold", until=at(0, 13)))
    assert decide(cfg_with(), st, 40, 97, 10000, at(0, 12))[0].kind == HOLD
    assert decide(cfg_with(), st, 40, 97, 10000, at(0, 13))[0].kind == NORMAL
    assert st.manual is None


def test_manual_normal_pauses_schedule():
    s = Schedule(start="02:00", end="05:00")
    st = RuntimeState(manual=ManualMode(mode="normal", until=at(0, 5)))
    assert decide(cfg_with(s), st, 30, 97, 10000, at(0, 3))[0].kind == NORMAL
