"""Kapazitätsanzeige: stabil, unabhängig von der aktuellen Batteriespannung."""
import pytest

from rctcontrol.params import battery_capacity


def tower(n: int, cycles=928) -> dict:
    dev = {f"battery.module_sn[{i}]": (f"SN{i}" if i < n else "") for i in range(7)}
    dev.update({f"battery.stack_cycles[{i}]": (cycles if i < n else 0) for i in range(7)})
    dev["power_mng.amp_hours_measured"] = 18.5
    return dev


def test_five_modules_use_nominal_voltage_not_current_voltage():
    low = battery_capacity({"battery.ah_capacity": 19.5, "battery.voltage": 380.0}, tower(5))
    high = battery_capacity({"battery.ah_capacity": 19.5, "battery.voltage": 420.0}, tower(5))
    assert low["capacity_wh"] == high["capacity_wh"] == pytest.approx(19.5 * 5 * 76.8)
    assert low["nominal_wh"] == pytest.approx(9600)
    assert low["capacity_share"] == pytest.approx(19.5 / 25)
    assert low["modules"] == 5 and low["measured_ah"] == pytest.approx(18.5)
    assert low["module_cycles"] == [928] * 5
    assert low["estimated"] is False


def test_without_module_info_falls_back_to_marked_estimate():
    r = battery_capacity({"battery.ah_capacity": 19.5, "battery.voltage": 400.0}, {})
    assert r["capacity_wh"] == pytest.approx(7800) and r["estimated"] is True
    assert r["nominal_wh"] is None and r["capacity_share"] is None and r["modules"] == 0


@pytest.mark.parametrize("ah", [None, float("nan"), 0.0, -3.0, 5e6, True])
def test_garbage_capacity_gives_no_number(ah):
    r = battery_capacity({"battery.ah_capacity": ah, "battery.voltage": 400.0}, tower(5))
    assert r["capacity_wh"] is None and r["capacity_share"] is None
    assert r["nominal_wh"] == pytest.approx(9600)


# --------------------------------------------------------------------------------
# Inbetriebnahme / Kalibrierung erkennen – Werte aus einer echten Stack-Inbetriebnahme
# --------------------------------------------------------------------------------
from rctcontrol.params import battery_service_reason  # noqa: E402

NORMAL_STATUS = {"battery.status2": 2048, "power_mng.soc_strategy": 4, "battery.soc_target": 0.97,
                 "power_mng.soc_max": 0.97, "power_mng.soc_target_set": 0.5, "power_mng.state": 0}


def with_(**kw) -> dict:
    return {**NORMAL_STATUS, **{k.replace("__", "."): v for k, v in kw.items()}}


def test_normal_operation_is_not_service():
    assert battery_service_reason(NORMAL_STATUS) is None


@pytest.mark.parametrize("status, expected", [
    (with_(battery__status2=2056, battery__soc_target=1.0, power_mng__state=3), "Sonderzustand 2056"),
    (with_(battery__soc_target=1.0, power_mng__state=3, g_sync__p_acc_lp=-4200.0, g_sync__p_ac_grid_sum_lp=4600.0),
     "aus dem Netz auf 100 % geladen"),
    (with_(battery__soc_target=0.5, power_mng__state=1), "auf 50 % gebracht"),
    (with_(battery__soc_target=0.5, power_mng__state=2), "auf 50 % gebracht"),
    (with_(battery__soc_target=0.5, power_mng__state=3), "auf 50 % gebracht"),
])
def test_commissioning_phases_are_detected(status, expected):
    assert expected in battery_service_reason(status)


@pytest.mark.parametrize("status", [
    with_(battery__soc_target=0.5),                                    # Ziel zufällig 50 %, Zustand normal
    with_(battery__soc_target=0.5, power_mng__state=2, power_mng__soc_strategy=1),  # Strategie „Konstant“
    with_(battery__soc_target=0.62, power_mng__state=2),               # Zustand, aber eigenes Ziel
    with_(battery__soc_target=1.0, power_mng__soc_max=1.0,             # Nutzer erlaubt 100 %
          g_sync__p_acc_lp=-4200.0, g_sync__p_ac_grid_sum_lp=4600.0),
    # Nach STOP in der App (echte Werte): Kalibrierladung vorgemerkt, Batterie versorgt normal das Haus
    with_(battery__soc_target=1.0, power_mng__state=3, power_mng__soc_min=0.30,
          g_sync__p_acc_lp=2572.4, g_sync__p_ac_grid_sum_lp=-1.2),
    # Vorgemerkte Kalibrierladung, tagsüber mit PV-Überschuss (kein Netzbezug)
    with_(battery__soc_target=1.0, power_mng__state=3, g_sync__p_acc_lp=-3000.0, g_sync__p_ac_grid_sum_lp=-400.0),
    with_(battery__soc_target=1.0, power_mng__state=3, power_mng__soc_strategy=2,   # RCT Control lädt selbst
          g_sync__p_acc_lp=-4200.0, g_sync__p_ac_grid_sum_lp=4600.0),
    {},                                                                # noch keine Werte
])
def test_no_false_alarm(status):
    assert battery_service_reason(status) is None


def test_status2_can_be_ignored_while_charging_ourselves():
    s = with_(battery__status2=2056)
    assert battery_service_reason(s) is not None
    assert battery_service_reason(s, check_status2=False) is None
