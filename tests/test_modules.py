"""Modulansicht: Auswertung der Zellwerte und Lesen über das echte Protokoll."""
from datetime import UTC, datetime

import pytest
from rctclient.types import (BatteryModuleCellResistance, BatteryModuleCellStatus, BatteryModuleHistoryEntry,
                             BatteryModuleResistance, BatteryModuleStatistics, BatteryModuleStatus)

from rctcontrol.modules import module_slots, summarize
from rctcontrol.protocol import RctConnection
from rctcontrol.service import Conflict, Controller
from rctcontrol.sim import SimInverter
from rctcontrol.storage import InverterConfig, Store


def cells(mv: int, bad_cell: int | None = None) -> BatteryModuleStatus:
    return BatteryModuleStatus(cells={
        i: BatteryModuleCellStatus(temperature_c=37, voltage_mv=(0 if i == bad_cell else mv + i % 3), status=0)
        for i in range(24)})


def resist(raw: int = 512) -> BatteryModuleResistance:
    return BatteryModuleResistance(cells={i: BatteryModuleCellResistance(raw_value=raw, resistance_mohm=raw / 256)
                                          for i in range(24)})


def device(n: int) -> dict:
    d = {f"battery.module_sn[{i}]": (f"SN{i}" if i < n else "") for i in range(7)}
    d.update({f"battery.stack_cycles[{i}]": (12 if i == 0 else 928) for i in range(n)})
    return d


def test_slots_follow_serial_numbers():
    assert module_slots(device(5)) == [0, 1, 2, 3, 4]
    assert module_slots({"battery.module_sn[2]": "  "}) == []


def test_low_module_is_flagged_against_median():
    raw = {0: {"cells": cells(3254), "resist": resist(), "stat": None}}
    raw.update({i: {"cells": cells(3289), "resist": resist(), "stat": None} for i in range(1, 5)})
    r = summarize(raw, device(5), {"battery.current": 13.0, "battery.soc": 0.83})
    m = r["modules"]
    assert [x["nr"] for x in m] == [1, 2, 3, 4, 5]
    assert m[0]["deviation_mv"] == -35 and m[0]["outlier"] is True and m[0]["cycles"] == 12
    assert all(x["deviation_mv"] == 0 and not x["outlier"] for x in m[1:])
    assert m[1]["r_avg"] == pytest.approx(2.0) and m[1]["spread_mv"] == 2
    assert r["module_spread_mv"] == 35 and r["current_a"] == 13.0


def test_implausible_cells_and_missing_parts_do_not_break():
    stat = BatteryModuleStatistics(
        u_min=BatteryModuleHistoryEntry(cell=19, timestamp=datetime(2026, 10, 16, tzinfo=UTC), value=3.028),
        u_max=BatteryModuleHistoryEntry(cell=2, timestamp=None, value=3.451),
        t_min=BatteryModuleHistoryEntry(cell=0, timestamp=None, value=17.0),
        t_max=BatteryModuleHistoryEntry(cell=0, timestamp=None, value=41.0))
    raw = {0: {"cells": cells(3290, bad_cell=5), "resist": None, "stat": stat}, 1: {"cells": None}}
    r = summarize(raw, device(2), {})
    a, b = r["modules"]
    assert a["cells"][5]["v"] is None and a["v_min"] >= 3.29 and a["r_avg"] is None
    assert a["stats"]["u_min"] == {"value": 3.028, "cell": 20, "date": "2026-10-16"}
    assert b["cells"] == [] and b["v_avg"] is None and b["deviation_mv"] is None
    assert r["module_spread_mv"] is None   # nur ein Modul mit Werten


@pytest.fixture
async def sim():
    s = SimInverter(soc=0.8, physics=False)
    s.port = await s.start()
    yield s
    await s.stop()


def controller(tmp_path, port: int) -> Controller:
    store = Store(tmp_path)
    cfg = store.load_config()
    cfg.inverter = InverterConfig(host="127.0.0.1", port=port)
    store.save_config(cfg)
    return Controller(store, connection_factory=lambda h, p: RctConnection(h, p, timeout=1.0), read_only=True)


async def test_read_modules_over_protocol(tmp_path, sim):
    ctl = controller(tmp_path, sim.port)
    await ctl.tick()
    r = await ctl.read_modules()
    assert len(r["modules"]) == 5 and all(len(m["cells"]) == 24 for m in r["modules"])
    first = r["modules"][0]
    assert first["outlier"] and first["deviation_mv"] < -25
    assert first["stats"]["u_max"]["value"] == pytest.approx(3.451)
    assert r["modules"][1]["r_avg"] == pytest.approx(2.0)
    # Zwischenspeicher: zweiter Aufruf liest nicht erneut
    sim.set("battery.module_sn[4]", "")
    assert len((await ctl.read_modules())["modules"]) == 5
    assert sim.writes == []
    await ctl.stop()


async def test_read_modules_gives_up_when_device_has_none(tmp_path, sim, monkeypatch):
    monkeypatch.setattr("rctcontrol.service.MODULE_READ_TIMEOUT_S", 0.2)
    ctl = controller(tmp_path, sim.port)
    await ctl.tick()
    for name in ("cells", "cells_resist", "cells_stat"):
        for i in range(5):
            sim.unknown.add(f"battery.{name}[{i}]")
    with pytest.raises(Conflict):
        await ctl.read_modules()
    await ctl.stop()
