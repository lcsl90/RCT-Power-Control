"""Asynchrone Verbindung zum RCT-Wechselrichter (TCP, Port 8899).

Die Rahmen-Kodierung (Start-Token, Escaping, CRC) übernimmt die Bibliothek
``rctclient``. Dieses Modul kümmert sich um:

* genau EINE TCP-Verbindung, alle Anfragen streng nacheinander (der
  Wechselrichter verwirft parallele Schreibzugriffe),
* Zuordnung der Antworten zur Anfrage (fremde Rahmen werden übersprungen),
* Wiederverbinden nach Fehlern.

Es schreibt NIE nach ``com_service`` – Werte landen also nur im RAM des
Wechselrichters und werden beim Neustart verworfen. Das schont den Flash.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from rctclient.exceptions import ReceiveFrameError
from rctclient.frame import ReceiveFrame, make_frame
from rctclient.registry import REGISTRY, ObjectInfo
from rctclient.types import Command, DataType
from rctclient.utils import decode_value, encode_value

log = logging.getLogger(__name__)

DEFAULT_PORT = 8899

# Diese Objekte darf das Tool unter keinen Umständen beschreiben.
# com_service = 5 schreibt Parameter dauerhaft in den Flash (Verschleiß),
# andere Werte starten Bootloader, löschen Parameter usw.
FORBIDDEN_WRITE_NAMES = frozenset({"com_service"})

_RESPONSE_COMMANDS = (Command.RESPONSE, Command.LONG_RESPONSE)
_SIMPLE_TYPES = (
    DataType.BOOL, DataType.UINT8, DataType.INT8, DataType.UINT16, DataType.INT16,
    DataType.UINT32, DataType.INT32, DataType.ENUM, DataType.FLOAT, DataType.STRING,
)


class RctError(Exception):
    """Kommunikationsfehler mit dem Wechselrichter."""


class RctTimeout(RctError):
    """Der Wechselrichter hat nicht rechtzeitig geantwortet."""


def object_info(name_or_id: str | int) -> ObjectInfo:
    if isinstance(name_or_id, int):
        return REGISTRY.get_by_id(name_or_id)
    return REGISTRY.get_by_name(name_or_id)


class RctConnection:
    def __init__(self, host: str, port: int = DEFAULT_PORT, timeout: float = 3.0, *, read_only: bool = False) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.read_only = read_only
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._buf = bytearray()
        self._lock = asyncio.Lock()

    # -- Verbindungsverwaltung -------------------------------------------------
    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def _ensure_connected(self) -> None:
        if self.connected:
            return
        log.info("Verbinde mit %s:%s", self.host, self.port)
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), self.timeout
            )
        except (OSError, asyncio.TimeoutError) as exc:
            self._reader = self._writer = None
            raise RctError(f"Keine Verbindung zu {self.host}:{self.port}: {exc}") from exc
        self._buf.clear()

    async def _drop(self) -> None:
        writer, self._reader, self._writer = self._writer, None, None
        self._buf.clear()
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 1.0)
            except Exception:  # noqa: BLE001 – Aufräumen darf nie scheitern
                pass

    async def close(self) -> None:
        async with self._lock:
            await self._drop()

    # -- Rahmen empfangen ------------------------------------------------------
    async def _next_frame(self, deadline: float) -> ReceiveFrame:
        loop = asyncio.get_running_loop()
        frame = ReceiveFrame()
        while True:
            if self._buf:
                try:
                    used = frame.consume(self._buf)
                except ReceiveFrameError as exc:
                    # kaputter Rahmen: verbrauchte Bytes verwerfen, neu synchronisieren
                    del self._buf[: max(exc.consumed_bytes, 1)]
                    frame = ReceiveFrame()
                    continue
                del self._buf[:used]
                if frame.complete():
                    return frame
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise RctTimeout("Zeitüberschreitung beim Warten auf Antwort")
            assert self._reader is not None
            try:
                chunk = await asyncio.wait_for(self._reader.read(4096), remaining)
            except asyncio.TimeoutError as exc:
                raise RctTimeout("Zeitüberschreitung beim Warten auf Antwort") from exc
            if not chunk:
                raise RctError("Verbindung vom Wechselrichter geschlossen")
            self._buf += chunk

    async def _request(self, command: Command, oid: int, payload: bytes, wait: float | None,
                       timeout: float | None = None) -> bytes | None:
        """Sendet einen Rahmen und wartet auf die passende Antwort.

        ``wait=None`` heißt: Antwort ist Pflicht. Ein Zahlenwert heißt: höchstens so
        lange warten, ein Ausbleiben ist kein Fehler (für WRITE).
        """
        await self._ensure_connected()
        assert self._writer is not None
        self._writer.write(make_frame(command=command, id=oid, payload=payload))
        await self._writer.drain()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (wait if wait is not None else (timeout or self.timeout))
        while True:
            try:
                frame = await self._next_frame(deadline)
            except RctTimeout:
                if wait is not None:
                    return None
                raise
            if frame.id == oid and frame.command in _RESPONSE_COMMANDS:
                return frame.data
            log.debug("Fremden Rahmen übersprungen: %r", frame)

    async def _with_retry(self, attempts: int, fn, *args):
        last: Exception | None = None
        for attempt in range(attempts):
            try:
                return await fn(*args)
            except (RctError, OSError, ConnectionError) as exc:
                last = exc
                log.debug("Anfrage fehlgeschlagen (Versuch %d): %s", attempt + 1, exc)
                await self._drop()
        raise RctError(str(last)) from last

    # -- öffentliche API ---------------------------------------------------------
    async def read(self, name_or_id: str | int, *, retry: bool = True, timeout: float | None = None) -> Any:
        info = object_info(name_or_id)
        async with self._lock:
            data = await self._with_retry(2 if retry else 1, self._request, Command.READ,
                                          info.object_id, b"", None, timeout)
        if data is None or len(data) == 0:
            raise RctError(f"Leere Antwort für {info.name}")
        return decode_value(info.response_data_type, data)

    async def read_many(self, names: list[str], *, max_consecutive_failures: int = 3,
                        retry: bool = True, timeout: float | None = None) -> dict[str, Any]:
        """Liest mehrere Werte. Einzelne Fehler landen als ``None`` im Ergebnis.

        Nach ``max_consecutive_failures`` Fehlern in Folge wird abgebrochen (Gerät
        vermutlich nicht erreichbar) – sonst würde jeder Wert einzeln in den Timeout laufen.
        """
        out: dict[str, Any] = {name: None for name in names}
        failures = 0
        for name in names:
            try:
                out[name] = await self.read(name, retry=retry, timeout=timeout)
                failures = 0
            except (KeyError, ValueError) as exc:
                log.debug("Wert %s nicht dekodierbar: %s", name, exc)
            except RctError as exc:
                log.debug("Lesen von %s fehlgeschlagen: %s", name, exc)
                failures += 1
                if failures >= max_consecutive_failures:
                    break
        return out

    async def write_raw(self, name: str, value: Any) -> None:
        """Schreibt einen Wert OHNE Fachprüfung. Nur über ``params.validate`` aufrufen!"""
        if self.read_only:
            raise PermissionError("Nur-Lese-Modus: Schreiben ist abgeschaltet")
        if name in FORBIDDEN_WRITE_NAMES:
            raise PermissionError(f"Schreiben auf {name} ist gesperrt")
        info = object_info(name)
        if info.request_data_type not in _SIMPLE_TYPES:
            raise PermissionError(f"Datentyp von {name} kann nicht geschrieben werden")
        payload = encode_value(info.request_data_type, value)
        async with self._lock:
            # Der Wechselrichter bestätigt Schreibzugriffe meist mit einer RESPONSE.
            # Bleibt sie aus, prüft der Aufrufer per Rücklesen.
            await self._with_retry(2, self._request, Command.WRITE, info.object_id, payload, 1.5)
