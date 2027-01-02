"""Read-only Hoymiles hybrid telemetry over the DTS local TCP interface.

The wire format was cross-checked against the MIT-licensed hoymiles-wifi project
and captured responses from a DTS-WIFI-G1. No generated protobuf runtime is
needed, so this also works with Home Assistant's older protobuf constraints.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
import ipaddress
import re
import socket
import struct
import time

from .chart_pb import _read_field

LOCAL_PORT = 10081
LOCAL_TIMEOUT = 4
_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")
)
_HOSTNAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.I)
_SERIAL = re.compile(r"[0-9a-f]{12}", re.I)
_HEADER = struct.Struct(">2sHHHHHQHH")
_GATEWAY_INFO = 0xDB01
_INVERTER_REGISTRY = 0xC302
_INVERTER_DATA = 0xC303
_SETTINGS_READ = 0xC3FE
_MAX_SETTINGS_PAGES = 16
_OFFSET = 28800  # Constant in the Hoymiles request format, separate from sample time.

Number = int | float
Fields = dict[int, list[int | bytes]]


class LocalProtocolError(ValueError):
    """The DTS response did not match the supported read protocol."""


class LocalIdentityError(LocalProtocolError):
    """The DTS or inverter did not match the configured plant."""


@dataclass(frozen=True, slots=True)
class LocalEndpoint:
    """A verified host and the two stable hardware identities."""

    host: str
    dtu_sn: str
    inverter_sn: str
    pv_count: int

    @classmethod
    def from_options(cls, options: dict) -> LocalEndpoint:
        """Load a verified association from a config entry."""
        endpoint = cls(
            normalize_host(options["host"]), options["dtu_sn"],
            options["inverter_sn"], int(options["pv_count"]),
        )
        if (not _SERIAL.fullmatch(endpoint.dtu_sn) or not _SERIAL.fullmatch(endpoint.inverter_sn)
                or not 1 <= endpoint.pv_count <= 16):
            raise ValueError("Invalid DTS endpoint identity")
        return endpoint

    def as_options(self) -> dict[str, str | int]:
        """Store only the verified endpoint identities."""
        return {
            "host": self.host, "dtu_sn": self.dtu_sn, "inverter_sn": self.inverter_sn,
            "pv_count": self.pv_count,
        }


@dataclass(frozen=True, slots=True)
class LocalTelemetry:
    """One timestamped response with normalized, entity-compatible units."""

    timestamp: int
    values: dict[str, Number]


def is_local_ipv4(value: str | ipaddress.IPv4Address) -> bool:
    """Accept usable RFC 1918 and link-local IPv4 destinations."""
    try:
        address = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        return False
    return any(address in network for network in _NETWORKS)


def normalize_host(value: str) -> str:
    """Validate an IPv4 address or hostname supplied through the options flow."""
    host = value.strip().rstrip(".").lower()
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if len(host) > 253 or not all(_HOSTNAME.fullmatch(label) for label in host.split(".")):
            raise ValueError("Invalid DTS hostname") from None
        return host
    if not is_local_ipv4(str(address)):
        raise ValueError("DTS requires a local IPv4 address")
    return host


async def _resolve_host(host: str) -> str:
    """Resolve a local host and use the exact checked address for the connection."""
    if is_local_ipv4(host):
        return host
    results = await asyncio.get_running_loop().getaddrinfo(
        host, LOCAL_PORT, family=socket.AF_INET, type=socket.SOCK_STREAM
    )
    for result in results:
        address = result[4][0]
        if is_local_ipv4(address):
            return address
    raise OSError("DTS hostname has no local IPv4 address")


def _fields(data: bytes) -> Fields:
    fields: Fields = {}
    position = 0
    while position < len(data):
        field, wire_type, value, position = _read_field(data, position)
        if field == 0:
            raise LocalProtocolError("Invalid protobuf field")
        if wire_type in (0, 2):
            fields.setdefault(field, []).append(value)
    return fields


def _integer(fields: Fields, key: int, default: int = 0) -> int:
    values = fields.get(key, [])
    return values[-1] if values and isinstance(values[-1], int) else default


def _signed(fields: Fields, key: int) -> int:
    value = _integer(fields, key) & 0xFFFF_FFFF
    return value - (1 << 32) if value >= (1 << 31) else value


def _message_bytes(fields: Fields, key: int) -> bytes | None:
    values = fields.get(key, [])
    return values[-1] if values and isinstance(values[-1], bytes) else None


def _message(fields: Fields, key: int) -> Fields:
    return _fields(_message_bytes(fields, key) or b"")


def _messages(fields: Fields, key: int) -> Iterable[Fields]:
    return (_fields(value) for value in fields.get(key, []) if isinstance(value, bytes))


def _varint(value: int) -> bytes:
    data = bytearray()
    while value >= 128:
        data.append((value & 127) | 128)
        value >>= 7
    data.append(value)
    return bytes(data)


def _encode(*fields: tuple[int, int | bytes]) -> bytes:
    data = bytearray()
    for key, value in fields:
        if isinstance(value, bytes):
            data += _varint((key << 3) | 2) + _varint(len(value)) + value
        elif value:
            data += _varint(key << 3) + _varint(value)
    return bytes(data)


def _crc16(data: bytes) -> int:
    """CRC-16/MODBUS, stored big-endian by the Hoymiles frame."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc


def _decode_telemetry(data: bytes, inverter_sn: int, pv_count: int) -> LocalTelemetry:
    message = _fields(data)
    if _integer(message, 1) != inverter_sn:
        raise LocalIdentityError("Unexpected inverter serial in DTS response")
    timestamp = _integer(message, 2)
    if timestamp <= 0:
        raise LocalProtocolError("DTS response has no measurement timestamp")

    values: dict[str, Number] = {}
    ports = {}
    for panel in _messages(message, 8):
        port = _integer(panel, 1)
        if 1 <= port <= pv_count:
            power = _signed(panel, 4)
            values.update({f"{port}_pv_v": _signed(panel, 2) / 10,
                           f"{port}_pv_i": _signed(panel, 3) / 100,
                           f"{port}_pv_p": power})
            ports[port] = power
    if len(ports) == pv_count:
        values["pv_power"] = values["pv_string_power"] = sum(ports.values())

    if battery := _message(message, 9):
        # A connected BMS uses a nonzero voltage. Its zero-valued fields
        # (including empty SOC or idle power) can be omitted by protobuf.
        if voltage := _signed(battery, 6):
            values["local_battery_voltage"] = voltage / 10
            for key, tag in (("battery_soc", 4), ("local_battery_health", 5)):
                value = _signed(battery, tag)
                if 0 <= value <= 100:
                    values[key] = value
            values["battery_power"] = _signed(battery, 8)
            for key, tag in (("local_battery_charge_energy", 17), ("local_battery_discharge_energy", 18)):
                values[key] = _integer(battery, tag) / 10
            for key, tag in (("local_battery_temperature_min", 16), ("local_battery_temperature_max", 15)):
                if tag in battery:
                    values[key] = _signed(battery, tag) / 10

    grid = _message(message, 10)
    grid_power = {}
    for phase in _messages(grid, 2):
        number = _integer(phase, 1)
        if number in (1, 2, 3):
            suffix = "abc"[number - 1]
            grid_power[number] = _signed(phase, 4)
            values.update({f"v_{suffix}": _signed(phase, 2) / 10,
                           f"i_{suffix}": _signed(phase, 3) / 100,
                           f"p_{suffix}": grid_power[number],
                           f"pf_{suffix}": _signed(phase, 6) / 100,
                           f"local_grid_reactive_power_l{number}": _signed(phase, 5)})
    if len(grid_power) == 3:
        values["grid_power"] = sum(grid_power.values())

    load = {_integer(phase, 1): _signed(phase, 3)
            for phase in _messages(_message(message, 11), 2)}
    if {1, 2, 3} <= load.keys():
        values["load_power"] = sum(load[number] for number in (1, 2, 3))

    inverter = _message(message, 12)
    if frequency := _integer(_message(inverter, 1), 5):
        values["local_inverter_frequency"] = frequency / 100
    if frequency := _integer(_message(grid, 1), 2):
        values["frequency"] = frequency / 100
    for phase in _messages(inverter, 2):
        number = _integer(phase, 1)
        if number in (1, 2, 3) and 8 in phase:
            values[f"local_eps_voltage_l{number}"] = _signed(phase, 8) / 10

    if not values:
        raise LocalProtocolError("DTS response has no supported measurements")
    return LocalTelemetry(timestamp, values)


class LocalDtsClient:
    """Read verified hybrid messages from a DTS without a cloud session."""

    def __init__(
        self, host: str, *, clock: Callable[[], float] = time.time,
        connect_timeout: float | None = None,
    ) -> None:
        self.host = normalize_host(host)
        self._clock = clock
        self._connect_timeout = connect_timeout
        self._sequence = 0
        self._next_request = 0.0
        self._lock = asyncio.Lock()

    async def _read(self, command: int, body: bytes, dtu_sn: int = 0, number: int = 1) -> bytes:
        async with self._lock:
            if delay := max(0, self._next_request - time.monotonic()):
                await asyncio.sleep(delay)
            try:
                async with asyncio.timeout(LOCAL_TIMEOUT):
                    self._sequence = (self._sequence + 1) & 0xFFFF
                    frame = _HEADER.pack(
                        b"HM", command, self._sequence, _crc16(body), _HEADER.size + len(body),
                        14, dtu_sn, 0, number,
                    )
                    address = await _resolve_host(self.host)
                    async with asyncio.timeout(self._connect_timeout):
                        reader, writer = await asyncio.open_connection(address, LOCAL_PORT)
                    try:
                        writer.write(frame + body)
                        await writer.drain()
                        header = await reader.readexactly(_HEADER.size)
                        magic, response, sequence, crc, length, extension, origin, _, _ = _HEADER.unpack(header)
                        if (magic != b"HM" or response != command - 0x100 or sequence != self._sequence
                                or extension != 14 or not _HEADER.size < length <= 8192
                                or (dtu_sn and origin != dtu_sn)):
                            raise LocalProtocolError("Invalid DTS response header")
                        payload = await reader.readexactly(length - _HEADER.size)
                        if _crc16(payload) != crc:
                            raise LocalProtocolError("Invalid DTS response checksum")
                        return payload
                    finally:
                        writer.close()
            finally:
                self._next_request = time.monotonic() + 2

    def _time_fields(self) -> tuple[tuple[int, int | bytes], ...]:
        now = int(self._clock())
        stamp = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S").encode("ascii")
        return (1, now), (2, stamp), (3, _OFFSET)

    async def identify(self, expected_sn: str) -> LocalEndpoint:
        """Match gateway inventory and supported HYT model to the cloud serial."""
        if not _SERIAL.fullmatch(expected_sn):
            raise LocalIdentityError("Invalid cloud inverter serial")
        expected = int(expected_sn, 16)
        raw = await self._read(_GATEWAY_INFO, _encode((2, int(self._clock())), (3, _OFFSET)), number=255)
        gateway = _fields(raw)
        serial = _integer(gateway, 1)
        devices = {_integer(item, 1) for item in _messages(gateway, 6) if _integer(item, 2) == 6}
        if not 0 < serial < (1 << 48) or devices != {expected}:
            raise LocalIdentityError("DTS does not report the expected single inverter")
        registry = _fields(await self._read(_INVERTER_REGISTRY, _encode(*self._time_fields()), serial))
        inverters = list(_messages(registry, 3))
        if (len(inverters) != 1 or _integer(inverters[0], 1) != expected
                or not (_message_bytes(inverters[0], 13) or b"").startswith(b"HYT-")):
            raise LocalIdentityError("DTS does not report a supported HYT inverter")
        pv_count = _integer(inverters[0], 11)
        if not 1 <= pv_count <= 16:
            raise LocalIdentityError("Unexpected HYT PV port count")
        return LocalEndpoint(self.host, f"{serial:012x}", expected_sn.lower(), pv_count)

    async def read_telemetry(self, endpoint: LocalEndpoint) -> LocalTelemetry:
        inverter = int(endpoint.inverter_sn, 16)
        response = await self._read(
            _INVERTER_DATA, _encode(*self._time_fields(), (5, inverter)), int(endpoint.dtu_sn, 16)
        )
        return _decode_telemetry(response, inverter, endpoint.pv_count)

    async def read_settings(self, endpoint: LocalEndpoint) -> dict[str, Number]:
        """Read working mode and mode-specific reserve using the read-only request."""
        dtu_sn = int(endpoint.dtu_sn, 16)
        inverter = int(endpoint.inverter_sn, 16)
        transaction = int(self._clock())
        settings = bytearray()
        total = None
        for page in range(_MAX_SETTINGS_PAGES):
            response = _fields(await self._read(_SETTINGS_READ, _encode(
                (1, int(self._clock())), (2, transaction), (4, page), (5, 2), (6, 5)
            ), dtu_sn))
            count = _integer(response, 7)
            payload = _message_bytes(response, 4) or b""
            if (
                _integer(response, 6) != inverter or _integer(response, 8) != page
                or not 1 <= count <= _MAX_SETTINGS_PAGES or (total is not None and count != total)
                or _integer(response, 9) != 2 or _integer(response, 11) != 5
                or len(payload) <= 2 or int.from_bytes(payload[:2], "big") != len(payload) - 2
                or _integer(response, 5) != _crc16(payload)
            ):
                raise LocalProtocolError("Invalid DTS settings page")
            settings += payload[2:]
            total = count
            if page + 1 == total:
                break

        ems = _message(_fields(bytes(settings)), 1)
        mode = _integer(ems, 1)
        if not 1 <= mode <= 8:
            return {}
        values: dict[str, Number] = {"local_battery_mode": mode}
        section_field = {1: 2, 2: 3, 3: 4, 5: 5, 6: 6, 7: 7, 8: 8}.get(mode)
        if section_field and _message_bytes(ems, section_field) is not None:
            soc = _signed(_message(ems, section_field), 1)
            if 0 <= soc <= 100:
                values["local_battery_reserve_soc"] = soc
        return values
