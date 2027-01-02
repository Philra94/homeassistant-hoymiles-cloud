"""Tests for diagnostics helpers."""

import asyncio
from types import SimpleNamespace

from tests.module_loader import load_integration_module

diagnostics_module = load_integration_module("diagnostics")


class FakeCoordinator:
    """Minimal coordinator stand-in for diagnostics tests."""

    def __init__(self, data):
        self.data = data
        self.last_update_success = True


class FakeAPI:
    """Minimal API stand-in for diagnostics tests."""

    auth_method = "home_v3:sha256_v3"
    last_auth_attempt = "home_v3"
    last_auth_error_key = None
    last_auth_attempt_summary = "home_v3[home/2.8.0] (sha256_v3) -> ok"


def test_async_get_config_entry_diagnostics_redacts_sensitive_fields() -> None:
    """Diagnostics should redact sensitive keys and hide bulky schedules."""
    hass = SimpleNamespace(
        data={
            "hoymiles_cloud": {
                "entry-1": {
                    "coordinator": FakeCoordinator(
                        {
                            "123": {
                                "station_info": {"name": "Roof", "latitude": "1.23", "longitude": "4.56"},
                                "devices": {"batteries": [{"sn": "BAT-1"}], "dtus": [], "inverters": [], "meters": []},
                                "battery_settings": {"mode_data": {"k_8": {"time": [{"cs_time": "03:00"}]}}},
                                "schedule_editor": {"modes": {"8": {"draft_payload": {"time": [{"cs_time": "03:00"}]}}}},
                                "capabilities": {"has_battery": True},
                            }
                        }
                    ),
                    "api": FakeAPI(),
                }
            }
        }
    )
    entry = SimpleNamespace(
        entry_id="entry-1",
        title="roof@example.com",
        data={"auth_mode": "home_v3", "password": "secret"},
        options={"scan_interval": 60},
    )

    diagnostics = asyncio.run(diagnostics_module.async_get_config_entry_diagnostics(hass, entry))
    assert diagnostics["config_entry"]["title"] == "**REDACTED**"
    assert diagnostics["config_entry"]["entry_id"] == "**REDACTED**"
    assert "123" not in diagnostics["coordinator"]["stations"]

    station = diagnostics["coordinator"]["stations"]["station_1"]
    assert station["station_info"]["latitude"] == "**REDACTED**"
    assert station["device_inventory"]["batteries"][0]["sn"] == "**REDACTED**"
    assert station["battery_settings"]["mode_data"]["k_8"]["time"] == "<redacted>"
    assert station["schedule_editor"]["modes"]["8"]["draft_payload"] == "<redacted>"


def _diagnostics_for(station_data: dict, api=None) -> dict:
    """Run diagnostics for a single fake station."""
    hass = SimpleNamespace(
        data={
            "hoymiles_cloud": {
                "entry-1": {
                    "coordinator": FakeCoordinator({"123": station_data}),
                    "api": api or FakeAPI(),
                }
            }
        }
    )
    entry = SimpleNamespace(
        entry_id="entry-1",
        title="roof@example.com",
        data={"auth_mode": "home_v3", "password": "secret"},
        options={},
    )
    return asyncio.run(diagnostics_module.async_get_config_entry_diagnostics(hass, entry))


def test_device_inventory_includes_microinverters() -> None:
    """Microinverters must be visible; they never appear under "inverters"."""
    diagnostics = _diagnostics_for(
        {
            "devices": {
                "dtus": [],
                "inverters": [],
                "batteries": [],
                "meters": [],
                "microinverters": {"42": {"id": 42, "model_no": "HMS-800-2T"}},
            }
        }
    )

    station = diagnostics["coordinator"]["stations"]["station_1"]
    inventory = station["device_inventory"]
    assert inventory["microinverters"]["42"]["model_no"] == "HMS-800-2T"
    assert station["device_counts"] == {
        "dtus": 0,
        "inverters": 0,
        "batteries": 0,
        "meters": 0,
        "microinverters": 1,
    }


def test_station_summary_includes_telemetry_payloads() -> None:
    """The indicator/telemetry feeds must be part of the export."""
    diagnostics = _diagnostics_for(
        {
            "real_time_data": {"reflux_station_data": {"bms_soc": 55}},
            "pv_indicators": {"list": [{"key": "1_pv_v", "val": "-"}]},
            "grid_indicators": {"list": [{"key": "grid_p", "val": 12}]},
            "load_indicators": {"list": [{"key": "load_p", "val": 34}]},
            "energy_flow": {"pv_eq": 1.5},
        }
    )

    station = diagnostics["coordinator"]["stations"]["station_1"]
    assert station["pv_indicators"]["list"][0]["key"] == "1_pv_v"
    assert station["real_time_data"]["reflux_station_data"]["bms_soc"] == 55
    assert station["grid_indicators"]["list"][0]["val"] == 12
    assert station["load_indicators"]["list"][0]["val"] == 34
    assert station["energy_flow"]["pv_eq"] == 1.5


def test_added_payloads_are_redacted() -> None:
    """Serials and addresses in the new payloads must not leak."""
    diagnostics = _diagnostics_for(
        {
            "devices": {
                "microinverters": {
                    "42": {"id": 42, "sn": "MI-SERIAL", "dtu_sn": "DTU-SERIAL"}
                }
            },
            "real_time_data": {
                "sn": "STATION-SERIAL",
                "address": "Somewhere 1",
                "micro_sn": "MI-SERIAL",
                "user_email": "roof@example.com",
            },
            "pv_indicators": {"list": [{"key": "1_pv_v", "val": 12, "device_sn": "X"}]},
        }
    )

    station = diagnostics["coordinator"]["stations"]["station_1"]
    micro = station["device_inventory"]["microinverters"]["42"]
    assert micro["sn"] == "**REDACTED**"
    assert micro["dtu_sn"] == "**REDACTED**"
    assert micro["id"] == 42
    real_time = station["real_time_data"]
    assert real_time["sn"] == "**REDACTED**"
    assert real_time["address"] == "**REDACTED**"
    assert real_time["micro_sn"] == "**REDACTED**"
    assert real_time["user_email"] == "**REDACTED**"
    assert station["pv_indicators"]["list"][0]["device_sn"] == "**REDACTED**"
    assert station["pv_indicators"]["list"][0]["val"] == 12


def test_diagnostics_include_device_fetch_status() -> None:
    """A denied device endpoint must be distinguishable from an empty one."""
    api = SimpleNamespace(
        auth_method="home_v3",
        last_auth_attempt="home_v3",
        last_auth_error_key=None,
        last_auth_attempt_summary="ok",
        device_fetch_status={
            "123:inverters": {
                "endpoint": "inverters",
                "station_id": "123",
                "ok": False,
                "status": "3",
                "message": "No Permission",
            },
            "123:microinverters": {
                "endpoint": "microinverters",
                "station_id": "123",
                "ok": True,
                "status": "0",
                "message": "success",
                "total": 1,
                "count": 1,
            },
        },
    )

    api.device_fetch_status["123:microinverter_detail:example"] = {
        "endpoint": "microinverter_detail:example", "station_id": "123", "ok": False,
    }
    api.device_fetch_status["456:meters"] = {
        "endpoint": "meters", "station_id": "456", "ok": True, "message": "synthetic-echo",
    }
    diagnostics = _diagnostics_for({"devices": {}}, api=api)

    fetch_status = diagnostics["device_fetch_status"]
    assert all(value not in str(fetch_status) for value in ("123", "456", "detail:example", "synthetic-echo"))
    assert fetch_status["station_2:meters"]["ok"] is True
    assert fetch_status["station_1:inverters"]["ok"] is False
    assert fetch_status["station_1:inverters"]["message"] == "No Permission"
    assert fetch_status["station_1:microinverters"]["count"] == 1
    assert "123:inverters" in api.device_fetch_status


def test_diagnostics_tolerate_api_without_fetch_status() -> None:
    """An older API object must not break the export."""
    diagnostics = _diagnostics_for({"devices": {}})

    assert diagnostics["device_fetch_status"] == {}


def test_burst_diagnostics_are_json_safe_and_omit_raw_identifiers():
    import json
    burst = load_integration_module('burst')
    sample = burst.Sample({'con': 1, 'mis': [{'sn': 'private-serial', 'pac': 100}],
                           'uri': 'https://example.test/?token=private'}, 10, 10, 2, 'live')
    summary = diagnostics_module._station_summary({'burst': {'inverters': sample}})
    encoded = json.dumps(summary)
    assert 'private' not in encoded
    assert summary['burst'] == {'inverters': {'state': 'live', 'delay_seconds': 2, 'schema': ['mis']}}


def test_diagnostics_redacts_cloud_keys_and_private_local_values():
    """New cloud key spellings and private local strings must stay private."""
    import json
    payload = {
        "station_info": {"ak": "SYNTHETIC-KEY", "create_by_name": "person@example.test"},
        "real_time_data": {
            "nested": [{"Refresh_Token": "SYNTHETIC-REFRESH", "client_secret": "SYNTHETIC-SECRET"}],
            "message": "failed to connect to test-device.local",
            "path": "/synthetic/.local/config.json",
            "file": "/synthetic/.env",
            "power": 42,
        },
    }
    result = _diagnostics_for(payload)
    encoded = json.dumps(result)
    for private in ("SYNTHETIC-", "person@example.test", "test-device.local", "/synthetic/"):
        assert private not in encoded
    assert result["coordinator"]["stations"]["station_1"]["real_time_data"]["power"] == 42
    assert payload["station_info"]["ak"] == "SYNTHETIC-KEY"


def test_login_diagnostics_only_report_normalized_errors():
    api = FakeAPI()
    api.last_auth_status = api.last_auth_message = "SYNTHETIC_ECHO"
    api.last_auth_error_key = "app_update_required"
    auth = _diagnostics_for({}, api=api)["auth"]
    assert "SYNTHETIC_ECHO" not in str(auth)
    assert auth["last_auth_error"] == "app_update_required"
