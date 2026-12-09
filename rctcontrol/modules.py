"""Zellwerte der einzelnen Batteriemodule auswerten.

Der Wechselrichter liefert pro Modul (24 LiFePO4-Zellen) Spannung und Temperatur
jeder Zelle, den Innenwiderstand jeder Zelle und gespeicherte Extremwerte.
Aussagekräftig ist vor allem der Vergleich der Module untereinander: Liegt ein
Modul bei gleichem Strom deutlich unter den anderen, ist es weniger geladen –
in der Reihenschaltung begrenzt das die nutzbare Kapazität des ganzen Turms.
"""
from __future__ import annotations

import statistics
from datetime import datetime
from typing import Any

from .params import BATTERY_MODULE_SLOTS, jsonable

# Ab dieser Abweichung vom Median der Module wird ein Modul hervorgehoben (mV).
DEVIATION_WARN_MV = 20.0
# Plausible Zellwerte – alles außerhalb gilt als Lesefehler / leerer Steckplatz.
CELL_V_RANGE = (2.0, 4.0)

MODULE_READ_NAMES = ("battery.cells[{i}]", "battery.cells_resist[{i}]", "battery.cells_stat[{i}]")


def module_slots(device: dict) -> list[int]:
    """Steckplätze, in denen laut Seriennummer ein Modul sitzt."""
    return [i for i in range(BATTERY_MODULE_SLOTS) if str(device.get(f"battery.module_sn[{i}]") or "").strip()]


def _round(v: float | None, digits: int) -> float | None:
    return round(v, digits) if v is not None else None


def _extreme(e: Any) -> dict | None:
    if e is None:
        return None
    value = jsonable(getattr(e, "value", None))
    ts: datetime | None = getattr(e, "timestamp", None)
    return {
        "value": _round(value, 3) if isinstance(value, float) else value,
        "cell": (e.cell + 1) if isinstance(getattr(e, "cell", None), int) else None,
        "date": ts.date().isoformat() if ts else None,
    }


def summarize(raw: dict[int, dict[str, Any]], device: dict, status: dict) -> dict:
    """Bereitet die gelesenen Rohdaten (rctclient-Objekte) für die Anzeige auf.

    ``raw`` = {Steckplatz: {"cells": BatteryModuleStatus|None, "resist": ..., "stat": ...}}
    """
    modules = []
    for nr, slot in enumerate(sorted(raw), start=1):
        r = raw[slot]
        cells = []
        if r.get("cells") is not None:
            for cid in sorted(r["cells"].cells):
                c = r["cells"].cells[cid]
                v = c.voltage_mv / 1000
                cells.append({"v": round(v, 3) if CELL_V_RANGE[0] <= v <= CELL_V_RANGE[1] else None,
                              "t": c.temperature_c})
        volts = [c["v"] for c in cells if c["v"] is not None]
        temps = [c["t"] for c in cells if c["v"] is not None and isinstance(c["t"], int)]
        res = []
        if r.get("resist") is not None:
            res = [c.resistance_mohm for c in r["resist"].cells.values() if c.resistance_mohm > 0]
        stat = r.get("stat")
        cyc = jsonable(device.get(f"battery.stack_cycles[{slot}]"))
        modules.append({
            "nr": nr,
            "slot": slot,
            "sn": device.get(f"battery.module_sn[{slot}]"),
            "cycles": cyc if isinstance(cyc, int) else None,
            "cells": cells,
            "v_min": min(volts) if volts else None,
            "v_avg": _round(statistics.fmean(volts), 4) if volts else None,
            "v_max": max(volts) if volts else None,
            "spread_mv": round((max(volts) - min(volts)) * 1000) if volts else None,
            "t_avg": _round(statistics.fmean(temps), 1) if temps else None,
            "t_max": max(temps) if temps else None,
            "r_avg": _round(statistics.fmean(res), 2) if res else None,
            "r_max": _round(max(res), 2) if res else None,
            "stats": None if stat is None else {k: _extreme(getattr(stat, k, None))
                                                for k in ("u_min", "u_max", "t_min", "t_max")},
        })

    avgs = [m["v_avg"] for m in modules if m["v_avg"] is not None]
    median = statistics.median(avgs) if len(avgs) >= 2 else None
    for m in modules:
        dev = (m["v_avg"] - median) * 1000 if median is not None and m["v_avg"] is not None else None
        m["deviation_mv"] = round(dev) if dev is not None else None
        m["outlier"] = dev is not None and abs(dev) >= DEVIATION_WARN_MV

    all_v = [c["v"] for m in modules for c in m["cells"] if c["v"] is not None]
    current = jsonable(status.get("battery.current"))
    soc = jsonable(status.get("battery.soc"))
    return {
        "modules": modules,
        "module_spread_mv": round((max(avgs) - min(avgs)) * 1000) if len(avgs) >= 2 else None,
        "v_range": [min(all_v), max(all_v)] if all_v else None,
        "current_a": _round(current, 1) if isinstance(current, float) else None,
        "soc": soc if isinstance(soc, float) else None,
        "warn_mv": DEVIATION_WARN_MV,
    }
