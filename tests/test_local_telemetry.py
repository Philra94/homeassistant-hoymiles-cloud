"""Verify the DTS read protocol, source selection and discovery bounds."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from tests.module_loader import load_integration_module

api = load_integration_module("local_api")
polling = load_integration_module("local_polling")
discovery = load_integration_module("local_discovery")

NOW = 1_800_000_000
INVERTER = 0x214400000000
DTS = 0x430100000000
ENDPOINT = api.LocalEndpoint("192.168.10.8", f"{DTS:012x}", f"{INVERTER:012x}", 2)


def test_telemetry_scales_signed_values_and_keeps_real_zero():
    msg = api._encode
    def phase(number):
        return msg((1, number), (2, 2314), (3, 92), (4, (1 << 64) - 25), (5, 120), (6, 97))

    load = msg(*((2, msg((1, n), (3, n * 100))) for n in (1, 2, 3)))
    grid = msg((1, msg((2, 4999))), *((2, phase(n)) for n in (1, 2, 3)))
    battery = msg((6, 3850), (8, (1 << 64) - 420), (15, 150), (16, (1 << 64) - 12),
                  (17, 33), (18, 12))
    inverter = msg((1, msg((5, 5002))), (2, msg((1, 1), (8, 2267))))
    header = msg((1, INVERTER), (2, NOW))
    pv1 = msg((8, msg((1, 1), (2, 3801), (3, 125), (4, 475))))
    pv2 = msg((8, msg((1, 2))))
    data = header + pv1 + pv2 + msg((9, battery), (10, grid), (11, load), (12, inverter))

    sample = api._decode_telemetry(data, INVERTER, 2)
    assert sample.timestamp == NOW
    values = sample.values
    assert (values["pv_power"], values["1_pv_v"], values["1_pv_i"], values["2_pv_p"]) == (475, 380.1, 1.25, 0)
    assert (values["battery_soc"], values["battery_power"], values["local_battery_voltage"]) == (0, -420, 385)
    assert values["local_battery_temperature_min"] == -1.2
    assert values["local_battery_charge_energy"] == 3.3
    assert (values["grid_power"], values["load_power"], values["i_a"], values["pf_a"]) == (-75, 600, 0.92, 0.97)
    assert values["local_grid_reactive_power_l3"] == 120
    assert (values["frequency"], values["local_inverter_frequency"]) == (49.99, 50.02)
    assert values["local_eps_voltage_l1"] == 226.7
    assert "pv_power" not in api._decode_telemetry(header + pv1, INVERTER, 2).values
    unplugged_battery = msg((9, msg((1, 1))))
    no_bms = api._decode_telemetry(data.replace(msg((9, battery)), unplugged_battery), INVERTER, 2)
    assert "battery_soc" not in no_bms.values
    with pytest.raises(api.LocalIdentityError):
        api._decode_telemetry(data, INVERTER + 1, 2)


def test_gateway_inventory_and_settings_pages():
    async def exercise():
        client = api.LocalDtsClient(ENDPOINT.host, clock=lambda: NOW)
        msg = api._encode
        gateway = msg((1, DTS), (6, msg((1, INVERTER), (2, 6))))
        registry = msg((3, msg((1, INVERTER), (11, 2), (13, b"HYT-12.0HV-EUG1"))))
        client._read = AsyncMock(side_effect=[gateway, registry])
        endpoint = await client.identify(ENDPOINT.inverter_sn)
        assert endpoint == ENDPOINT == api.LocalEndpoint.from_options(endpoint.as_options())
        assert client._read.call_args_list[1].args[2] == DTS
        client._read = AsyncMock(return_value=gateway)
        with pytest.raises(api.LocalIdentityError):
            await client.identify(f"{INVERTER + 1:012x}")
        assert client._read.await_count == 1

        payload = msg((1, msg((1, 1), (2, msg((1, 10))))))
        pages = []
        for index, chunk in enumerate((payload[:3], payload[3:])):
            body = len(chunk).to_bytes(2, "big") + chunk
            pages.append(msg((4, body), (5, api._crc16(body)), (6, INVERTER),
                             (7, 2), (8, index), (9, 2), (11, 5)))
        client._read = AsyncMock(side_effect=pages)
        assert await client.read_settings(endpoint) == {"local_battery_mode": 1, "local_battery_reserve_soc": 10}
        assert all(call.args[0] == api._SETTINGS_READ for call in client._read.call_args_list)
        client._read = AsyncMock(return_value=pages[1])
        with pytest.raises(api.LocalProtocolError, match="settings page"):
            await client.read_settings(endpoint)

    asyncio.run(exercise())


@pytest.mark.parametrize("corrupt_crc", [False, True])
def test_reads_fragmented_tcp_frame(monkeypatch, corrupt_crc):
    async def exercise():
        payload = api._encode((1, DTS), (2, b"x" * 2500))

        async def server_reply(reader, writer):
            frame = await reader.readexactly(api._HEADER.size)
            magic, command, seq, _, length, extension, origin, _, number = api._HEADER.unpack(frame)
            assert (magic, command, extension, origin, number) == (b"HM", api._GATEWAY_INFO, 14, 0, 255)
            await reader.readexactly(length - api._HEADER.size)
            crc = api._crc16(payload) ^ int(corrupt_crc)
            frame = api._HEADER.pack(b"HM", command - 0x100, seq, crc,
                                     api._HEADER.size + len(payload), 14, DTS, 0, 255) + payload
            for start in range(0, len(frame), 97):
                writer.write(frame[start:start + 97])
                await writer.drain()
                await asyncio.sleep(0)
            writer.close()

        server = await asyncio.start_server(server_reply, "127.0.0.1")
        async with server:
            monkeypatch.setattr(api, "LOCAL_PORT", server.sockets[0].getsockname()[1])
            monkeypatch.setattr(api, "_resolve_host", AsyncMock(return_value="127.0.0.1"))
            client = api.LocalDtsClient(ENDPOINT.host, clock=lambda: NOW)
            if corrupt_crc:
                with pytest.raises(api.LocalProtocolError, match="checksum"):
                    await client._read(api._GATEWAY_INFO, b"test", number=255)
            else:
                assert await client._read(api._GATEWAY_INFO, b"test", number=255) == payload

    asyncio.run(exercise())


def test_freshness_zero_and_station_isolation():
    poller = polling.LocalPoller({"a": ENDPOINT}, 120, lambda: None)
    poller.telemetry["a"] = polling.LocalSample(NOW, 50, {"pv_power": 0})
    poller.settings["a"] = polling.LocalSample(NOW, 70, {"local_battery_mode": 1})
    devices = {"inverters": [{"sn": ENDPOINT.inverter_sn}]}
    stations = {"a": {"devices": devices}, "b": {}}
    assert "local_telemetry" not in poller.attach(stations)["a"]
    devices["microinverters_confirmed_absent"] = True
    combined = poller.attach(stations)
    assert polling.local_value(combined["a"], "pv_power", 49) == 0
    assert polling.local_value(combined["a"], "pv_power", 50) is None
    assert polling.local_value(combined["a"], "local_battery_mode", 50) == 1
    assert polling.local_value(combined["a"], "grid_power", 49) is None
    assert "local_telemetry" not in combined["b"]
    combined["a"]["devices"]["microinverters"] = {"other": {}}
    assert "local_telemetry" not in poller.attach(combined)["a"]


def test_discovery_prefers_enabled_default_subnet_and_limits_hosts():
    adapters = [
        {"enabled": False, "default": True, "ipv4": [{"address": "10.0.0.1", "network_prefix": 8}]},
        {"enabled": True, "default": False, "ipv4": [{"address": "192.168.20.1", "network_prefix": 24}]},
        {"enabled": True, "default": True, "ipv4": [{"address": "192.168.10.9", "network_prefix": 16}]},
    ]
    hosts = discovery.discovery_hosts(adapters)
    assert len(hosts) == 254
    assert hosts[0] == "192.168.10.1" and ENDPOINT.host in hosts
    assert "192.168.10.9" not in hosts and not any(host.startswith("10.") for host in hosts)
    assert api.normalize_host(" LivingRoom.Local. ") == "livingroom.local"
    for bad in ("8.8.8.8", "127.0.0.1", "https://dts.local", "dts.local:10081", "::1"):
        with pytest.raises(ValueError):
            api.normalize_host(bad)
