"""Ende-zu-Ende gegen den simulierten Wechselrichter (echtes Protokoll über TCP)."""
import asyncio
from datetime import datetime

import pytest

from rctcontrol.params import ValidationError
from rctcontrol.protocol import RctConnection
from rctcontrol.service import Conflict, Controller
from rctcontrol.sim import SimInverter
from rctcontrol.storage import InverterConfig, ManualMode, Schedule, Store

MON_3AM = datetime(2026, 12, 7, 3, 0)


class Clock:
    def __init__(self, t: datetime) -> None:
        self.t = t

    def __call__(self) -> datetime:
        return self.t


@pytest.fixture
async def sim():
    s = SimInverter(soc=0.30, physics=False)
    port = await s.start()
    s.port = port
    yield s
    await s.stop()


def make_controller(tmp_path, sim, clock, *schedules):
    store = Store(tmp_path)
    cfg = store.load_config()
    cfg.inverter = InverterConfig(host="127.0.0.1", port=sim.port)
    cfg.schedules = list(schedules)
    store.save_config(cfg)
    return Controller(store, clock=clock, connection_factory=lambda h, p: RctConnection(h, p, timeout=1.0))


async def test_protocol_roundtrip(sim):
    c = RctConnection("127.0.0.1", sim.port, timeout=1.0)
    assert await c.read("android_description") == "PS 10.0 SIM"
    assert await c.read("battery.soc") == pytest.approx(0.30)
    await c.write_raw("power_mng.soc_min", 0.2)
    assert await c.read("power_mng.soc_min") == pytest.approx(0.2)
    with pytest.raises(PermissionError):
        await c.write_raw("com_service", 5)
    await c.close()


async def test_unknown_object_fails_fast_but_others_still_read(sim):
    sim.unknown.add("battery.soh")
    c = RctConnection("127.0.0.1", sim.port, timeout=0.5)
    res = await c.read_many(["battery.soc", "battery.soh", "battery.temperature"], retry=False)
    assert res["battery.soc"] is not None and res["battery.soh"] is None and res["battery.temperature"] is not None
    await c.close()


async def test_snapshot_reports_battery_tower(tmp_path, sim):
    ctl = make_controller(tmp_path, sim, Clock(MON_3AM))
    await ctl.tick()
    b = ctl.snapshot()["battery"]
    assert b["modules"] == 5 and b["module_cycles"] == [12, 928, 928, 928, 928]
    assert b["capacity_wh"] == pytest.approx(19.5 * 5 * 76.8)
    assert b["measured_ah"] == pytest.approx(18.5)
    await ctl.stop()


async def test_scheduled_charge_full_cycle(tmp_path, sim):
    clock = Clock(MON_3AM)
    sched = Schedule(name="Nacht", start="02:00", end="05:00", target_soc=60, power_w=3000)
    ctl = make_controller(tmp_path, sim, clock, sched)

    # Fenster aktiv, SOC 30 % -> Laden
    await ctl.tick()
    assert ctl.state.managed
    assert sim.get("power_mng.soc_strategy") == 2
    assert sim.get("power_mng.battery_power_extern") == pytest.approx(-3000)
    assert sim.get("power_mng.use_grid_power_enable") is True
    assert ctl.state.saved["power_mng.soc_strategy"] == 4
    # Reihenfolge: Strategie als letztes
    assert [n for n, _ in sim.writes][-1] == "power_mng.soc_strategy"

    # Zustand überlebt Neustart des Tools
    assert Store(tmp_path).load_state().managed

    # Ziel erreicht -> halten (Sollleistung 0, weiter extern)
    sim.set("battery.soc", 0.61)
    await ctl.tick()
    assert sim.get("power_mng.battery_power_extern") == pytest.approx(0)
    assert sim.get("power_mng.soc_strategy") == 2

    # Fensterende -> Originalwerte zurück
    clock.t = datetime(2026, 12, 7, 5, 0, 30)
    await ctl.tick()
    assert not ctl.state.managed
    assert sim.get("power_mng.soc_strategy") == 4
    assert sim.get("power_mng.battery_power_extern") == pytest.approx(0)


async def test_restores_original_grid_flag(tmp_path, sim):
    sim.set("power_mng.use_grid_power_enable", False)
    clock = Clock(MON_3AM)
    ctl = make_controller(tmp_path, sim, clock, Schedule(start="02:00", end="04:00", target_soc=60))
    await ctl.tick()
    assert sim.get("power_mng.use_grid_power_enable") is True
    clock.t = datetime(2026, 12, 7, 4, 1)
    await ctl.tick()
    assert sim.get("power_mng.use_grid_power_enable") is False


async def test_crash_recovery_restores_after_restart(tmp_path, sim):
    clock = Clock(MON_3AM)
    ctl = make_controller(tmp_path, sim, clock, Schedule(start="02:00", end="04:00", target_soc=60))
    await ctl.tick()
    assert sim.get("power_mng.soc_strategy") == 2
    # Tool "stürzt ab" (kein stop()), startet nach Fensterende neu
    clock.t = datetime(2026, 12, 7, 9, 0)
    ctl2 = Controller(Store(tmp_path), clock=clock,
                      connection_factory=lambda h, p: RctConnection(h, p, timeout=1.0))
    assert ctl2.state.managed
    await ctl2.tick()
    assert not ctl2.state.managed
    assert sim.get("power_mng.soc_strategy") == 4
    assert sim.get("power_mng.soc_min") == pytest.approx(0.07)   # Reserve wieder wie vorher


async def test_reasserts_after_inverter_reboot(tmp_path, sim, monkeypatch):
    import rctcontrol.service as service
    monkeypatch.setattr(service, "REASSERT_PAUSE_S", 0)
    clock = Clock(MON_3AM)
    ctl = make_controller(tmp_path, sim, clock, Schedule(start="02:00", end="05:00", target_soc=90))
    await ctl.tick()
    sim.reboot(soc_min=0.07)
    assert sim.get("power_mng.soc_strategy") == 4
    await ctl.tick()
    assert sim.get("power_mng.soc_strategy") == 2
    assert sim.get("power_mng.soc_min") == pytest.approx(0.05)
    assert any("zurückgesetzt" in e["text"] or "Laden" in e["text"] for e in ctl.events)


def test_sim_ignores_external_power_below_soc_min():
    """So verhält sich das echte Gerät: unter soc_min nur Erhaltungsladung, trotz „Extern“."""
    s = SimInverter(soc=0.23, physics=False)
    s.set("power_mng.soc_min", 0.30)
    s.set("power_mng.soc_strategy", 2)
    s.set("power_mng.battery_power_extern", -5000.0)
    s.step(1.0, datetime(2026, 12, 13, 21))
    assert s.get("g_sync.p_acc_lp") == pytest.approx(-100)
    s.set("power_mng.soc_min", 0.05)
    s.step(1.0, datetime(2026, 12, 13, 21))
    assert s.get("g_sync.p_acc_lp") == pytest.approx(-5000)


async def test_charging_below_soc_min_lowers_reserve_temporarily(tmp_path, sim):
    sim.set("battery.soc", 0.23)
    sim.set("power_mng.soc_min", 0.30)
    clock = Clock(datetime(2026, 12, 13, 20, 47))
    ctl = make_controller(tmp_path, sim, clock)
    await ctl.tick()
    ctl.set_manual("charge", power_w=8000, target_soc=30)
    await ctl.tick()

    assert ctl.state.saved["power_mng.soc_min"] == pytest.approx(0.30)
    assert Store(tmp_path).load_state().saved["power_mng.soc_min"] == pytest.approx(0.30)   # vor dem Schreiben gesichert
    assert sim.get("power_mng.soc_min") == pytest.approx(0.05)
    assert sim.get("power_mng.battery_power_extern") == pytest.approx(-5000)
    assert [n for n, _ in sim.writes][-1] == "power_mng.soc_strategy"
    sim.step(1.0, clock.t)
    assert sim.get("g_sync.p_acc_lp") == pytest.approx(-5000)     # volle Leistung statt 100 W

    with pytest.raises(Conflict):
        await ctl.write_setting("power_mng.soc_min", 0.2)       # gehört gerade dem Netzladen

    sim.set("battery.soc", 0.305)
    await ctl.tick()
    assert not ctl.state.managed
    assert sim.get("power_mng.soc_min") == pytest.approx(0.30)
    assert sim.get("power_mng.soc_strategy") == 4


async def test_history_keeps_soc_precision(tmp_path, sim):
    sim.set("battery.soc", 0.2311)
    ctl = make_controller(tmp_path, sim, Clock(datetime(2026, 12, 13, 21)))
    await ctl.tick()
    assert ctl.history[-1]["soc"] == pytest.approx(23.1)


async def test_hold_after_target_restores_reserve(tmp_path, sim):
    sim.set("power_mng.soc_min", 0.20)
    ctl = make_controller(tmp_path, sim, Clock(MON_3AM),
                          Schedule(start="02:00", end="05:00", target_soc=60, hold_after_target=True))
    await ctl.tick()
    assert sim.get("power_mng.soc_min") == pytest.approx(0.05)
    sim.set("battery.soc", 0.61)
    await ctl.tick()
    assert ctl.desired.kind == "hold"
    assert sim.get("power_mng.soc_min") == pytest.approx(0.20)
    assert sim.get("power_mng.battery_power_extern") == pytest.approx(0)


async def test_takeover_by_older_version_saves_soc_min_before_lowering(tmp_path, sim):
    sim.set("power_mng.soc_min", 0.30)
    sim.set("power_mng.soc_strategy", 2)
    store = Store(tmp_path)
    st = store.load_state()
    st.managed = True
    st.saved = {"power_mng.soc_strategy": 4, "power_mng.use_grid_power_enable": True}   # ohne soc_min
    st.manual = ManualMode(mode="charge", power_w=5000, target_soc=80, started=datetime(2026, 12, 13, 20))
    store.save_state(st)
    ctl = make_controller(tmp_path, sim, Clock(datetime(2026, 12, 13, 21)))
    await ctl.tick()
    assert ctl.state.saved["power_mng.soc_min"] == pytest.approx(0.30)
    assert sim.get("power_mng.soc_min") == pytest.approx(0.05)
    await ctl.emergency_restore()
    assert sim.get("power_mng.soc_min") == pytest.approx(0.30)


async def test_does_not_start_during_battery_special_state(tmp_path, sim):
    sim.set("battery.status2", 4)  # z. B. Kalibrierung
    ctl = make_controller(tmp_path, sim, Clock(MON_3AM), Schedule(start="02:00", end="05:00"))
    await ctl.tick()
    assert not ctl.state.managed
    assert sim.writes == []
    assert any("Sonderzustand" in e["text"] for e in ctl.events)


def start_commissioning(sim, target=0.5, state=2):
    """Wie bei der beobachteten Stack-Inbetriebnahme: Strategie bleibt „Intern“, Ziel = erzwungenes Ziel."""
    sim.set("power_mng.soc_strategy", 4)
    sim.set("power_mng.state", state)
    sim.set("battery.soc_target", target)
    sim.set("power_mng.soc_target_set", 0.5)


async def test_commissioning_blocks_schedule_until_it_ends(tmp_path, sim):
    start_commissioning(sim)
    ctl = make_controller(tmp_path, sim, Clock(MON_3AM), Schedule(start="02:00", end="05:00", target_soc=90))
    for _ in range(3):
        await ctl.tick()
    assert sim.writes == [] and not ctl.state.managed
    assert ctl.desired.kind == "normal" and ctl.desired.reason.startswith("Pausiert: Inbetriebnahme")
    assert ctl.snapshot()["battery_service"] is not None
    warnings = [e for e in ctl.events if "greift nicht ein" in e["text"]]
    assert len(warnings) == 1   # nur einmal protokollieren, nicht bei jedem Abfragen

    sim.set("power_mng.state", 0)
    sim.set("battery.soc_target", 0.97)
    await ctl.tick()
    assert ctl.state.managed and sim.get("power_mng.soc_strategy") == 2
    assert any("beendet" in e["text"] for e in ctl.events)
    assert ctl.snapshot()["battery_service"] is None


async def test_calibration_starting_while_charging_hands_back_control(tmp_path, sim):
    ctl = make_controller(tmp_path, sim, Clock(MON_3AM), Schedule(start="02:00", end="05:00", target_soc=90))
    await ctl.tick()
    assert ctl.state.managed
    # Der Wechselrichter beginnt selbst eine Kalibrierladung aus dem Netz und stellt dafür auf „Intern“.
    start_commissioning(sim, target=1.0, state=3)
    sim.set("g_sync.p_acc_lp", -4000.0)
    sim.set("g_sync.p_ac_grid_sum_lp", 4400.0)
    sim.writes.clear()
    await ctl.tick()
    assert not ctl.state.managed
    assert sim.get("power_mng.soc_strategy") == 4 and sim.get("power_mng.battery_power_extern") == 0.0
    sim.writes.clear()
    await ctl.tick()
    assert sim.writes == []      # danach Finger weg


async def test_cell_balancing_during_own_charge_does_not_abort(tmp_path, sim):
    ctl = make_controller(tmp_path, sim, Clock(MON_3AM), Schedule(start="02:00", end="05:00", target_soc=100))
    await ctl.tick()
    sim.set("battery.status2", 2056)
    await ctl.tick()
    assert ctl.state.managed and ctl.desired.kind == "charge"
    assert sim.get("power_mng.soc_strategy") == 2


async def test_manual_charge_refused_during_commissioning(tmp_path, sim):
    start_commissioning(sim)
    ctl = make_controller(tmp_path, sim, Clock(datetime(2026, 12, 7, 12)))
    await ctl.tick()
    with pytest.raises(ValidationError, match="Inbetriebnahme"):
        ctl.set_manual("charge", power_w=3000, target_soc=90)
    with pytest.raises(ValidationError):
        ctl.set_manual("hold")
    ctl.set_manual("normal")     # Pausieren geht immer


async def test_never_writes_when_idle(tmp_path, sim):
    ctl = make_controller(tmp_path, sim, Clock(datetime(2026, 12, 7, 12)), Schedule(start="02:00", end="05:00"))
    for _ in range(3):
        await ctl.tick()
    assert sim.writes == []


async def test_leftover_external_strategy_is_restored_to_internal(tmp_path, sim):
    sim.set("power_mng.soc_strategy", 2)   # z. B. von einem anderen Programm hinterlassen
    clock = Clock(MON_3AM)
    ctl = make_controller(tmp_path, sim, clock, Schedule(start="02:00", end="04:00", target_soc=60))
    await ctl.tick()
    assert ctl.state.saved["power_mng.soc_strategy"] == 4


async def test_write_rejected_by_device_is_reported(tmp_path, sim):
    sim.ignore_writes.add("power_mng.soc_strategy")
    ctl = make_controller(tmp_path, sim, Clock(MON_3AM), Schedule(start="02:00", end="05:00"))
    await ctl.tick()
    assert any(e["level"] == "error" and "nicht übernommen" in e["text"] for e in ctl.events)


async def test_write_setting_validation_and_lock(tmp_path, sim):
    ctl = make_controller(tmp_path, sim, Clock(datetime(2026, 12, 7, 12)))
    await ctl.tick()
    assert await ctl.write_setting("power_mng.soc_min", 0.3) == pytest.approx(0.3)
    assert sim.get("power_mng.soc_min") == pytest.approx(0.3)
    with pytest.raises(ValidationError):
        await ctl.write_setting("power_mng.soc_min", 0.96)          # über Grenze
    with pytest.raises(ValidationError):
        await ctl.write_setting("power_mng.soc_charge", 0.35)       # über soc_min
    with pytest.raises(ValidationError):
        await ctl.write_setting("grid_mon[0].u_over.threshold", 300)  # Netzschutz gesperrt
    with pytest.raises(ValidationError):
        await ctl.write_setting("p_rec_lim[1]", 20000)              # über Nennleistung 10 kW

    # während das Tool lädt, sind die Steuerwerte gesperrt
    ctl.set_manual("charge", power_w=2000, target_soc=90)
    await ctl.tick()
    with pytest.raises(Conflict):
        await ctl.write_setting("power_mng.use_grid_power_enable", False)


async def test_manual_charge_and_emergency(tmp_path, sim):
    ctl = make_controller(tmp_path, sim, Clock(datetime(2026, 12, 7, 12)))
    await ctl.tick()
    ctl.set_manual("charge", power_w=2500, target_soc=80)
    await ctl.tick()
    assert sim.get("power_mng.battery_power_extern") == pytest.approx(-2500)
    await ctl.emergency_restore()
    assert sim.get("power_mng.soc_strategy") == 4
    assert sim.get("power_mng.battery_power_extern") == pytest.approx(0)
    assert not ctl.state.managed and ctl.state.manual is None


async def test_read_only_never_writes(tmp_path, sim):
    store = Store(tmp_path)
    cfg = store.load_config()
    cfg.inverter = InverterConfig(host="127.0.0.1", port=sim.port)
    cfg.schedules = [Schedule(start="02:00", end="05:00")]
    store.save_config(cfg)
    ctl = Controller(store, clock=Clock(MON_3AM), read_only=True,
                     connection_factory=lambda h, p: RctConnection(h, p, timeout=1.0))
    await ctl.tick()
    assert ctl.connected and ctl.status["battery.soc"] == pytest.approx(0.30)
    with pytest.raises(Conflict):
        ctl.set_manual("charge", power_w=2000, target_soc=90)
    with pytest.raises(Conflict):
        await ctl.write_setting("power_mng.soc_min", 0.2)
    with pytest.raises(Conflict):
        await ctl.emergency_restore()
    with pytest.raises(PermissionError):
        await ctl.conn.write_raw("power_mng.soc_min", 0.2)
    await ctl.stop()
    assert sim.writes == []


async def test_stop_restores(tmp_path, sim):
    ctl = make_controller(tmp_path, sim, Clock(MON_3AM), Schedule(start="02:00", end="05:00"))
    await ctl.start()
    for _ in range(50):
        await asyncio.sleep(0.05)
        if ctl.state.managed and sim.get("power_mng.soc_strategy") == 2:
            break
    assert sim.get("power_mng.soc_strategy") == 2
    await ctl.stop()
    assert sim.get("power_mng.soc_strategy") == 4
