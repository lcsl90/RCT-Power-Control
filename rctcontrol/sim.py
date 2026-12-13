"""Simulierter RCT-Wechselrichter (spricht das echte Protokoll über TCP).

Zum gefahrlosen Ausprobieren der Oberfläche und für die automatischen Tests:
    python -m rctcontrol --simulate
"""
from __future__ import annotations

import asyncio
import logging
import math
import random
import struct
from datetime import datetime
from typing import Any

from rctclient.exceptions import ReceiveFrameError
from rctclient.frame import ReceiveFrame, make_frame
from rctclient.registry import REGISTRY
from rctclient.types import Command, DataType
from rctclient.utils import decode_value, encode_value

log = logging.getLogger(__name__)

_SIMPLE = {DataType.BOOL, DataType.UINT8, DataType.INT8, DataType.UINT16, DataType.INT16, DataType.UINT32,
           DataType.INT32, DataType.ENUM, DataType.FLOAT, DataType.STRING}
_MODULE_TYPES = {DataType.BATTERY_MODULE_STATUS, DataType.BATTERY_MODULE_RESISTANCE,
                 DataType.BATTERY_MODULE_STATISTICS}


class SimInverter:
    def __init__(self, *, soc: float = 0.35, capacity_wh: float = 7600.0, rated_w: float = 10000.0,
                 pv_peak_w: float = 9000.0, speed: float = 1.0, physics: bool = True) -> None:
        self.capacity_wh = capacity_wh
        self.rated_w = rated_w
        self.pv_peak_w = pv_peak_w
        self.speed = speed
        self.physics = physics
        self.respond_to_writes = True
        self.ignore_writes: set[str] = set()     # Werte, die das "Gerät" nicht übernimmt
        self.unknown: set[str] = set()           # Objekte, auf die das "Gerät" nicht antwortet
        self.writes: list[tuple[str, Any]] = []
        self.values: dict[int, Any] = {}
        for o in REGISTRY.all():
            if o.response_data_type in _SIMPLE:
                self.values[o.object_id] = o.sim_data
        for name, v in {
            "android_description": "PS 10.0 SIM", "inverter_sn": "SIM0000000001", "svnversion": "2.3.5678",
            "parameter_file": "DE_ARN4105_SIM", "prim_sm.state": 13, "battery.soc": soc, "battery.soh": 1.0,
            "battery.temperature": 24.0, "battery.cycles": 42, "battery.status": 0, "battery.status2": 2048,
            "battery.ah_capacity": 19.5, "battery.voltage": 390.0, "battery.soc_target": 0.97,
            "battery.stored_energy": 1.2e6, "battery.used_energy": 1.1e6,
            "power_mng.soc_strategy": 4, "power_mng.soc_min": 0.07, "power_mng.soc_max": 0.97,
            "power_mng.soc_charge": 0.05, "power_mng.soc_charge_power": 100.0, "power_mng.soc_min_island": 0.07,
            "power_mng.soc_target_set": 0.5, "power_mng.battery_power_extern": 0.0,
            "power_mng.use_grid_power_enable": True, "power_mng.n_batteries": 1,
            "p_rec_lim[1]": 0.0, "p_rec_lim[2]": 9999.0, "buf_v_control.power_reduction": 1.0,
            "buf_v_control.power_reduction_max_solar": 10100.0, "acc_conv.i_charge_max": 25.0,
            "acc_conv.i_discharge_max": 25.0, "rb485.available": True, "db.temp1": 31.0, "db.core_temp": 40.0,
            "fault[0].flt": 0, "fault[1].flt": 0, "fault[2].flt": 0, "fault[3].flt": 0,
            "energy.e_dc_day[0]": 0.0, "energy.e_dc_day[1]": 0.0, "energy.e_load_day": 0.0,
            "energy.e_grid_feed_day": 0.0, "energy.e_grid_load_day": 0.0,
            "power_mng.amp_hours_measured": 18.5,
        }.items():
            self.set(name, v)
        # Turm mit 5 Modulen, eines davon nachgerüstet
        for i in range(7):
            self.set(f"battery.module_sn[{i}]", f"SIM-MODUL-{i}" if i < 5 else "")
            self.set(f"battery.stack_cycles[{i}]", (12 if i == 0 else 928) if i < 5 else 0)
        self._server: asyncio.base_events.Server | None = None
        self._physics_task: asyncio.Task | None = None
        self._clients: set[asyncio.StreamWriter] = set()

    # -- Werte ---------------------------------------------------------------
    def get(self, name: str) -> Any:
        return self.values.get(REGISTRY.get_by_name(name).object_id)

    def set(self, name: str, value: Any) -> None:
        self.values[REGISTRY.get_by_name(name).object_id] = value

    def reboot(self, soc_min: float | None = None) -> None:
        """Wie ein echter Neustart: nicht dauerhaft gespeicherte Werte fallen zurück
        (``soc_min`` = im Flash gespeicherter Mindestladezustand)."""
        self.set("power_mng.soc_strategy", 4)
        self.set("power_mng.battery_power_extern", 0.0)
        if soc_min is not None:
            self.set("power_mng.soc_min", soc_min)

    # -- Physik --------------------------------------------------------------
    def step(self, dt_s: float, now: datetime | None = None) -> None:
        now = now or datetime.now()
        h = now.hour + now.minute / 60
        pv = max(0.0, math.sin(math.pi * (h - 8) / 8)) * self.pv_peak_w * 0.35 if 8 <= h <= 16 else 0.0
        load = 420 + 250 * max(0.0, math.sin(math.pi * (h - 6) / 16)) + random.uniform(-40, 40)
        soc = float(self.get("battery.soc"))
        soc_min, soc_max = float(self.get("power_mng.soc_min")), float(self.get("power_mng.soc_max"))
        surplus = pv - load
        auto = -min(surplus, self.rated_w) if surplus > 0 else min(-surplus, self.rated_w)
        if soc < soc_min:
            # Wie am echten Gerät beobachtet (Dez. 2026): Unter soc_min gilt die Batterie als leer,
            # der Wechselrichter lädt nur mit der Erhaltungsladung nach – die externe Sollleistung
            # wird auch unter Strategie „Extern“ ignoriert.
            bat = min(auto, -float(self.get("power_mng.soc_charge_power")))
        elif self.get("power_mng.soc_strategy") == 2:
            bat = float(self.get("power_mng.battery_power_extern"))
            bat = max(-self.rated_w, min(self.rated_w, bat))
        else:
            bat = auto
        if bat < 0 and soc >= soc_max:
            bat = 0.0
        if bat > 0 and soc <= soc_min:
            bat = 0.0
        grid = load - pv - bat
        soc = min(1.0, max(0.0, soc - bat * dt_s / 3600 / self.capacity_wh))
        volt = 360 + 40 * soc
        self.set("battery.soc", soc)
        self.set("battery.voltage", volt)
        self.set("battery.current", bat / volt)
        self.set("g_sync.p_acc_lp", bat)
        self.set("dc_conv.dc_conv_struct[0].p_dc_lp", pv * 0.55)
        self.set("dc_conv.dc_conv_struct[1].p_dc_lp", pv * 0.45)
        self.set("g_sync.p_ac_load_sum_lp", load)
        self.set("g_sync.p_ac_grid_sum_lp", grid)
        self.set("g_sync.p_ac_sum_lp", load - grid)
        self.set("prim_sm.state", 13 if (pv > 0 or bat != 0) else 6)
        kwh = dt_s / 3600
        self.set("energy.e_dc_day[0]", self.get("energy.e_dc_day[0]") + pv * 0.55 * kwh)
        self.set("energy.e_dc_day[1]", self.get("energy.e_dc_day[1]") + pv * 0.45 * kwh)
        self.set("energy.e_load_day", self.get("energy.e_load_day") + load * kwh)
        if grid > 0:
            self.set("energy.e_grid_load_day", self.get("energy.e_grid_load_day") + grid * kwh)
        else:
            self.set("energy.e_grid_feed_day", self.get("energy.e_grid_feed_day") - grid * kwh)

    async def _physics_loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            self.step(1.0 * self.speed)

    # -- Batteriemodule (Binärformate wie beim echten Gerät) ---------------
    def _module_payload(self, name: str, dtype: DataType) -> bytes | None:
        slot = int(name[name.index("[") + 1:name.index("]")])
        if not self.get(f"battery.module_sn[{slot}]"):
            return None
        rng = random.Random(slot)      # pro Modul feste "Fertigungsstreuung"
        soc = float(self.get("battery.soc"))
        offset = -0.035 if slot == 0 else 0.0   # nachgerüstetes Modul ist weniger geladen
        if dtype == DataType.BATTERY_MODULE_STATUS:
            out = bytearray()
            for _ in range(24):
                mv = round((3.20 + 0.12 * soc + offset + rng.uniform(-0.004, 0.004)) * 1000)
                out += bytes([37 + rng.randint(-2, 2)]) + mv.to_bytes(2, "little") + b"\x00"
            return bytes(out)
        if dtype == DataType.BATTERY_MODULE_RESISTANCE:
            return b"".join(bytes([2, 0, 0, 0]) for _ in range(24))
        if dtype == DataType.BATTERY_MODULE_STATISTICS:
            ts = int(datetime(2023, 6, 26).timestamp())
            fields = [(3, ts, 3.028), (5, ts, 3.451), (1, ts, 17.0), (12, ts, 41.0)]
            return b"".join(struct.pack("<IIf", cell, t, v) for cell, t, v in fields)
        return None

    # -- Protokoll -----------------------------------------------------------
    def _respond(self, frame: ReceiveFrame) -> bytes | None:
        try:
            info = REGISTRY.get_by_id(frame.id)
        except KeyError:
            return None
        if info.name in self.unknown:
            return None
        if info.response_data_type in _MODULE_TYPES and frame.command == Command.READ:
            payload = self._module_payload(info.name, info.response_data_type)
            return make_frame(Command.RESPONSE, frame.id, payload) if payload else None
        if info.response_data_type not in _SIMPLE:
            return None
        if frame.command == Command.READ:
            payload = encode_value(info.response_data_type, self.values.get(info.object_id))
            return make_frame(Command.RESPONSE, frame.id, payload)
        if frame.command == Command.WRITE:
            value = decode_value(info.request_data_type, frame.data)
            self.writes.append((info.name, value))
            if info.name not in self.ignore_writes:
                self.values[info.object_id] = value
            if self.respond_to_writes:
                return make_frame(Command.RESPONSE, frame.id, frame.data)
        return None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._clients.add(writer)
        buf = bytearray()
        frame = ReceiveFrame()
        try:
            while True:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                buf += chunk
                while buf:
                    try:
                        used = frame.consume(buf)
                    except ReceiveFrameError as exc:
                        del buf[: max(exc.consumed_bytes, 1)]
                        frame = ReceiveFrame()
                        continue
                    del buf[:used]
                    if not frame.complete():
                        break
                    out = self._respond(frame)
                    frame = ReceiveFrame()
                    if out:
                        writer.write(out)
                        await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            self._clients.discard(writer)
            writer.close()

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> int:
        self._server = await asyncio.start_server(self._handle, host, port)
        if self.physics:
            self._physics_task = asyncio.create_task(self._physics_loop())
        return self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._physics_task:
            self._physics_task.cancel()
        if self._server:
            self._server.close()
            # Offene Verbindungen selbst trennen: wait_closed() wartet sonst auf jeden Client
            # (z. B. einen Controller, den ein fehlgeschlagener Test noch festhält).
            for w in list(self._clients):
                w.close()
            await self._server.wait_closed()
