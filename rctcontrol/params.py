"""Welche Werte das Tool liest und welche es (geprüft) schreiben darf.

Grundsatz: Das RCT-Protokoll prüft geschriebene Werte NICHT. Ein falscher Wert
wird vom Gerät einfach übernommen. Deshalb sind hier nur Parameter zum
Schreiben freigegeben, die von etablierten Projekten (evcc, rctpower_writesupport,
mlnoga/rct) seit Jahren im Alltag geschrieben werden – jeweils mit festen Grenzen.

Netzschutz-Parameter (grid_mon, nsm, frt, switch_on_cond, line_mon, ...) sind
nach VDE-AR-N 4105 Sache des Installateurs und bleiben hier ausschließlich lesbar.
"""
from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from rctclient.registry import REGISTRY
from rctclient.types import DataType

# --------------------------------------------------------------------------------
# Live-Werte für die Übersicht
# --------------------------------------------------------------------------------
STATUS_VALUES: list[str] = [
    # Batterie
    "battery.soc", "battery.soh", "battery.temperature", "battery.voltage", "battery.current",
    "battery.cycles", "battery.status", "battery.status2", "battery.ah_capacity",
    "battery.stored_energy", "battery.used_energy", "battery.soc_target",
    # Leistungen
    "g_sync.p_acc_lp",                     # Batterieleistung (positiv = Entladen)
    "dc_conv.dc_conv_struct[0].p_dc_lp",   # PV-String A
    "dc_conv.dc_conv_struct[1].p_dc_lp",   # PV-String B
    "g_sync.p_ac_load_sum_lp",             # Hausverbrauch
    "g_sync.p_ac_grid_sum_lp",             # Netz (positiv = Bezug)
    "g_sync.p_ac_sum_lp",                  # AC-Leistung Wechselrichter
    # Tagesenergie
    "energy.e_dc_day[0]", "energy.e_dc_day[1]", "energy.e_load_day",
    "energy.e_grid_feed_day", "energy.e_grid_load_day",
    # Gerät / Energiemanagement
    "prim_sm.state", "db.temp1", "db.core_temp",
    "power_mng.soc_strategy", "power_mng.battery_power_extern", "power_mng.use_grid_power_enable",
    "power_mng.soc_min", "power_mng.soc_max", "power_mng.state", "power_mng.soc_target_set",
    "fault[0].flt", "fault[1].flt", "fault[2].flt", "fault[3].flt",
]

BATTERY_MODULE_SLOTS = 7   # battery.module_sn[0..6] / battery.stack_cycles[0..6]

DEVICE_INFO_VALUES: list[str] = [
    "android_description", "inverter_sn", "svnversion", "parameter_file",
    "power_mng.n_batteries", "acc_conv.i_charge_max", "acc_conv.i_discharge_max",
    "buf_v_control.power_reduction_max_solar", "rb485.available", "power_mng.amp_hours_measured",
    # Module zuletzt: Ohne Batterie antwortet das Gerät hier evtl. nicht (read_many bricht dann ab).
    *(f"battery.module_sn[{i}]" for i in range(BATTERY_MODULE_SLOTS)),
    *(f"battery.stack_cycles[{i}]" for i in range(BATTERY_MODULE_SLOTS)),
]

# RCT Power Battery 1.9 (Datenblatt): 1,92 kWh nominal, 24 LiFePO4-Zellen à 3,2 V = 76,8 V,
# also 25 Ah. Die Module hängen in Reihe: Mehr Module = mehr Spannung, nicht mehr Ah.
MODULE_NOMINAL_WH = 1920.0
MODULE_NOMINAL_V = 76.8


def _positive(v: Any, upper: float) -> float | None:
    v = jsonable(v)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < upper else None


def battery_capacity(status: dict, device: dict) -> dict:
    """Stabile Kapazitätsangaben für die Anzeige.

    ``capacity_wh`` = Kapazität laut Batteriesteuerung (Ah) × Nennspannung der Module.
    Die aktuelle Spannung taugt dafür nicht: Sie steigt mit dem Ladestand, die
    Anzeige würde beim Laden „wachsen“. Ohne Modulinfo bleibt nur diese Schätzung
    (``estimated``).
    """
    slots = [i for i in range(BATTERY_MODULE_SLOTS) if str(device.get(f"battery.module_sn[{i}]") or "").strip()]
    n = len(slots)
    ah = _positive(status.get("battery.ah_capacity"), 1000)
    nominal_ah = MODULE_NOMINAL_WH / MODULE_NOMINAL_V
    if n:
        capacity_wh = ah * n * MODULE_NOMINAL_V if ah else None
        estimated = False
    else:
        volt = _positive(status.get("battery.voltage"), 2000)
        capacity_wh = ah * volt if ah and volt else None
        estimated = True
    cycles = [jsonable(device.get(f"battery.stack_cycles[{i}]")) for i in slots]
    return {
        "modules": n,
        "module_sns": [device.get(f"battery.module_sn[{i}]") for i in slots],
        "module_cycles": [c if isinstance(c, int) else None for c in cycles],
        "nominal_wh": n * MODULE_NOMINAL_WH if n else None,
        "nominal_ah": nominal_ah if n else None,
        "capacity_ah": ah,
        "capacity_wh": capacity_wh,
        "capacity_share": ah / nominal_ah if n and ah else None,
        "measured_ah": _positive(device.get("power_mng.amp_hours_measured"), 1000),
        "estimated": estimated,
    }

# Zustände des Batterie-Steuerteils, bei denen Eingriffe erlaubt sind (wie evcc).
# Alles andere (z. B. laufende Kalibrierung) wird nicht angetastet.
BATTERY_STATUS2_OK = frozenset({0, 1032, 2048})

# Laufende Inbetriebnahme oder Kalibrierung erkennen. RCT dokumentiert das nicht; die Regeln
# stammen aus einer beobachteten Batterie-Stack-Inbetriebnahme über die RCT-App (Dez. 2026):
#   Vollladen:            battery.soc_target 1,0 (über soc_max), status2 2056, power_mng.state 3
#   Entladen aufs Ziel:   battery.soc_target = power_mng.soc_target_set (0,5), power_mng.state 1
#   Am Ziel nachregeln:   dito, power_mng.state 2 bzw. 3
# Die SOC-Strategie blieb dabei „Intern“ (4). Unter „Extern“ (2) steuert RCT Control selbst.
# Nach STOP in der App: soc_target 1,0 und state 3 bleiben stehen (Kalibrierladung vorgemerkt, die
# der Wechselrichter später mit PV erledigt), die Batterie arbeitet aber ganz normal. Ein Ziel über
# soc_max zählt deshalb nur, solange die Batterie dabei tatsächlich aus dem Netz geladen wird.
CALIBRATION_STATES = frozenset({1, 2, 3})
GRID_CHARGE_MIN_W = 300.0
_STRATEGY_EXTERNAL, _STRATEGY_INTERNAL = 2, 4


def battery_service_reason(status: dict[str, Any], *, check_status2: bool = True) -> str | None:
    """Begründung, falls die Batterie gerade kalibriert oder in Betrieb genommen wird, sonst None.

    check_status2=False, solange RCT Control selbst lädt: Beim Vollladen meldet die Batterie
    ebenfalls Sonderzustände (z. B. Zellausgleich), das ist dann kein Grund zum Abbrechen."""
    status2 = status.get("battery.status2")
    if check_status2 and status2 is not None and status2 not in BATTERY_STATUS2_OK:
        return f"Batterie meldet Sonderzustand {status2} (z. B. Kalibrierung)"
    strategy = status.get("power_mng.soc_strategy")
    target = status.get("battery.soc_target")
    if strategy is None or strategy == _STRATEGY_EXTERNAL or not isinstance(target, (int, float)):
        return None
    soc_max = status.get("power_mng.soc_max")
    bat, grid = status.get("g_sync.p_acc_lp"), status.get("g_sync.p_ac_grid_sum_lp")
    grid_charging = (isinstance(bat, (int, float)) and isinstance(grid, (int, float))
                     and bat < -GRID_CHARGE_MIN_W and grid > GRID_CHARGE_MIN_W)   # lädt, Strom kommt aus dem Netz
    if isinstance(soc_max, (int, float)) and target > soc_max + 0.01 and grid_charging:
        return f"Kalibrierung läuft: Batterie wird aus dem Netz auf {target * 100:.0f} % geladen"
    forced = status.get("power_mng.soc_target_set")
    if (strategy == _STRATEGY_INTERNAL and status.get("power_mng.state") in CALIBRATION_STATES
            and isinstance(forced, (int, float)) and abs(target - forced) < 0.0015):
        return f"Inbetriebnahme oder Kalibrierung läuft: Batterie wird auf {target * 100:.0f} % gebracht"
    return None


SOC_STRATEGY_NAMES = {
    0: "SOC-Ziel = SOC", 1: "Konstant", 2: "Extern", 3: "Mittlere Batteriespannung",
    4: "Intern (Standard)", 5: "Zeitplan",
}

INVERTER_STATE_NAMES = {
    0: "Standby", 1: "Initialisierung", 2: "Standby", 3: "Effizienz (Debug)", 4: "Isolationsprüfung",
    5: "Inselprüfung", 6: "Leistungsprüfung (wartet auf Energie)", 7: "Symmetrierung", 8: "Relaistest",
    9: "Netz passiv", 10: "Batterie-passiv vorbereiten", 11: "Batterie passiv (Insel)",
    12: "Hardware-Prüfung", 13: "Netzbetrieb",
}


# --------------------------------------------------------------------------------
# Beschreibbare Einstellungen
# --------------------------------------------------------------------------------
@dataclass(frozen=True)
class Setting:
    name: str              # OID-Name im Wechselrichter
    label: str             # Anzeige
    help: str              # Erklärung
    kind: str              # "percent" | "watts" | "bool" | "fraction"
    minimum: float = 0.0   # in Geräteeinheit (Anteil 0..1 bzw. W)
    maximum: float = 1.0
    step: float = 0.01
    default: Any = None    # RCT-Werkseinstellung, soweit bekannt
    group: str = "Batterie"
    warning: str | None = None
    managed_by_charger: bool = False   # vom Netzlade-Steuerteil verwaltet
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


SETTINGS: dict[str, Setting] = {s.name: s for s in [
    Setting(
        "power_mng.soc_min", "Minimaler Ladezustand (Reserve)",
        "Unter diesen Ladezustand entlädt der Wechselrichter die Batterie im Netzbetrieb nicht. "
        "Höher stellen = mehr Notstrom-Reserve (z. B. im Winter).",
        "percent", 0.05, 0.95, 0.01, 0.07,
    ),
    Setting(
        "power_mng.soc_max", "Maximaler Ladezustand",
        "Bis zu diesem Ladezustand wird geladen. Werkseinstellung 97 %.",
        "percent", 0.30, 1.0, 0.01, 0.97,
    ),
    Setting(
        "power_mng.soc_charge", "Erhaltungsladung ab",
        "Fällt der Ladezustand unter diesen Wert, lädt der Wechselrichter aus dem Netz bis zum "
        "minimalen Ladezustand nach. Muss kleiner als der minimale Ladezustand sein.",
        "percent", 0.0, 0.94, 0.01, 0.05,
    ),
    Setting(
        "power_mng.soc_charge_power", "Leistung der Erhaltungsladung",
        "Mit dieser Leistung lädt die Erhaltungsladung (Werkseinstellung 100 W).",
        "watts", 0, 3000, 50, 100.0,
    ),
    Setting(
        "power_mng.soc_min_island", "Minimaler Ladezustand im Inselbetrieb",
        "Bis zu diesem Wert darf die Batterie bei Stromausfall (Notstrom) entladen werden.",
        "percent", 0.05, 0.95, 0.01, 0.07,
    ),
    Setting(
        "power_mng.use_grid_power_enable", "Energie externer Wechselrichter nutzen",
        "Erlaubt dem Speicher, Energie von der AC-Seite (z. B. weiterer Wechselrichter oder Netz) "
        "aufzunehmen. Wird für das Netzladen benötigt und vom Netzladen automatisch gesetzt "
        "und danach wiederhergestellt.",
        "bool", 0, 1, 1, False, group="Netz",
    ),
    Setting(
        "buf_v_control.power_reduction", "Einspeisebegrenzung",
        "Begrenzung bezogen auf die PV-Peakleistung. 100 % = keine Begrenzung, 0 % = keine "
        "Einspeisung ins Netz. Hinweis: Eine vom Netzbetreiber vorgeschriebene Begrenzung "
        "darf nicht überschritten werden.",
        "percent", 0.0, 1.0, 0.01, 1.0, group="Netz",
        warning="Eine vom Netzbetreiber vorgeschriebene Einspeisebegrenzung (z. B. 60 % oder 70 %) "
                "darf nicht überschritten werden.",
    ),
    Setting(
        "p_rec_lim[1]", "Max. Entladeleistung Batterie → Netz",
        "Erlaubt, dass die Batterie aktiv ins Netz einspeist. 0 W (Werkseinstellung) = Batterie "
        "versorgt nur das Haus.",
        "watts", 0, 30000, 100, 0.0, group="Netz",   # Obergrenze wird auf die Nennleistung begrenzt
        warning="Die Einspeisung aus der Batterie ins Netz ist nicht bei jedem Tarif erlaubt oder sinnvoll.",
    ),
]}

# Diese Werte steuert das Netzladen / die manuelle Steuerung, solange es die Batterie übernommen hat.
# soc_min wird beim Laden vorübergehend gesenkt (siehe charging.SOC_MIN_WHILE_CHARGING).
CONTROL_VALUES = ("power_mng.soc_strategy", "power_mng.battery_power_extern", "power_mng.use_grid_power_enable",
                  "power_mng.soc_min")


class ValidationError(ValueError):
    pass


def rated_power_w(description: str | None) -> float:
    """Nennleistung aus der Gerätebezeichnung, z. B. 'PS 10.0 1HMP' -> 10000 W."""
    if description:
        m = re.search(r"(\d+(?:[.,]\d+)?)", description)
        if m:
            kw = float(m.group(1).replace(",", "."))
            if 1 <= kw <= 30:
                return kw * 1000
    return 6000.0


def validate(name: str, value: Any, current: dict[str, Any], rated_w: float) -> Any:
    """Prüft einen Schreibwunsch. Liefert den Wert in Geräteeinheit oder wirft ValidationError."""
    if name not in SETTINGS:
        raise ValidationError(f"{name} ist nicht zum Schreiben freigegeben")
    s = SETTINGS[name]
    if s.kind == "bool":
        if not isinstance(value, bool):
            raise ValidationError("Erwartet wahr/falsch")
        return value
    try:
        v = float(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Keine Zahl") from exc
    if not math.isfinite(v):
        raise ValidationError("Ungültige Zahl")
    maximum = s.maximum
    if name == "p_rec_lim[1]":
        maximum = min(maximum, rated_w)
    if not (s.minimum <= v <= maximum):
        unit = "%" if s.kind == "percent" else "W"
        f = 100 if s.kind == "percent" else 1
        raise ValidationError(f"Erlaubt: {s.minimum * f:g}–{maximum * f:g} {unit}")
    v = round(v, 3 if s.kind == "percent" else 0)

    # Abhängigkeiten zwischen den SOC-Grenzen
    def cur(n: str) -> float | None:
        x = current.get(n)
        return float(x) if isinstance(x, (int, float)) else None

    soc_min, soc_max, soc_charge = cur("power_mng.soc_min"), cur("power_mng.soc_max"), cur("power_mng.soc_charge")
    if name == "power_mng.soc_min":
        if soc_max is not None and v >= soc_max - 0.05:
            raise ValidationError("Minimaler Ladezustand muss mindestens 5 %-Punkte unter dem maximalen liegen")
        if soc_charge is not None and v <= soc_charge:
            raise ValidationError("Minimaler Ladezustand muss über der Schwelle für die Erhaltungsladung liegen")
    if name == "power_mng.soc_max" and soc_min is not None and v <= soc_min + 0.05:
        raise ValidationError("Maximaler Ladezustand muss mindestens 5 %-Punkte über dem minimalen liegen")
    if name == "power_mng.soc_charge" and soc_min is not None and v >= soc_min:
        raise ValidationError("Schwelle für die Erhaltungsladung muss unter dem minimalen Ladezustand liegen")
    return v


def values_equal(name: str, a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) == bool(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        tol = 1.0 if abs(float(b)) > 2 else 0.002
        return abs(float(a) - float(b)) <= tol
    return a == b


# --------------------------------------------------------------------------------
# Parameter-Katalog (alle bekannten Objekte, nur lesend)
# --------------------------------------------------------------------------------
_READABLE_TYPES = {
    DataType.BOOL, DataType.UINT8, DataType.INT8, DataType.UINT16, DataType.INT16, DataType.UINT32,
    DataType.INT32, DataType.ENUM, DataType.FLOAT, DataType.STRING,
}

GROUP_LABELS = {
    "BATTERY": "Batterie", "BATTERY_PLACEHOLDER": "Batterie 2", "POWER_MNG": "Energiemanagement",
    "ENERGY": "Energiezähler", "G_SYNC": "Netz & Leistungen", "DC_CONV": "PV-Eingänge",
    "ACC_CONV": "Batteriewandler", "GRID_MON": "Netzüberwachung (Installateur)",
    "NSM": "Netzsystemmanagement (Installateur)", "FRT": "FRT (Installateur)",
    "SWITCH_ON_COND": "Zuschaltbedingungen (Installateur)", "LINE_MON": "Leitungsüberwachung",
    "BUF_V_CONTROL": "Einspeisebegrenzung", "P_REC": "Leistungsgrenzen", "PRIM_SM": "Gerätezustand",
    "TEMPERATURE": "Temperaturen", "DB": "Temperaturen", "WIFI": "WLAN", "NET": "Netzwerk",
    "IO_BOARD": "I/O-Board", "RB485": "Power Switch", "FAULT": "Fehler", "DISPLAY_STRUCT": "Display",
    "FLASH_RTC": "Uhr", "MODBUS": "Modbus", "CAN_BUS": "CAN-Bus", "BAT_MNG_STRUCT": "Batterie-Prognose",
    "LOGGER": "Datenlogger", "OTHERS": "Sonstiges",
}


def catalog() -> list[dict]:
    out = []
    for o in sorted(REGISTRY.all(), key=lambda x: x.name):
        readable = o.response_data_type in _READABLE_TYPES
        group = o.group.name
        out.append({
            "name": o.name,
            "oid": f"0x{o.object_id:08X}",
            "group": group,
            "group_label": GROUP_LABELS.get(group, group.replace("_", " ").title()),
            "type": o.response_data_type.name,
            "unit": o.unit or "",
            "description": o.description or "",
            "enum": {str(k): v for k, v in (o.enum_map or {}).items()},
            "readable": readable,
            "writable": o.name in SETTINGS,
        })
    return out


def jsonable(value: Any) -> Any:
    """Wandelt Gerätewerte in JSON-taugliche Werte (NaN/Inf -> None, Bytes -> Hex)."""
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        if value != 0 and abs(value) < 1e-30:   # Denormal-Rauschen, z. B. 5.6e-45
            return 0.0
        return value
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    if isinstance(value, (bool, int, str)) or value is None:
        return value
    return str(value)
