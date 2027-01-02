"""Diagnostics support for Hoymiles Cloud."""

from __future__ import annotations

from copy import deepcopy
import re
import time
from typing import Any

try:
    from homeassistant.components.diagnostics import async_redact_data
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
except ImportError:  # pragma: no cover - enables pure unit tests without Home Assistant
    ConfigEntry = Any  # type: ignore[misc,assignment]
    HomeAssistant = Any  # type: ignore[misc,assignment]

    def async_redact_data(data: dict[str, Any], redact_keys: set[str]) -> dict[str, Any]:
        """Minimal fallback redactor for unit-test environments."""
        def _redact(value: Any) -> Any:
            if isinstance(value, dict):
                return {
                    key: ("**REDACTED**" if key in redact_keys else _redact(item))
                    for key, item in value.items()
                }
            if isinstance(value, list):
                return [_redact(item) for item in value]
            return value

        return _redact(data)

from .burst import Sample
from .const import CONF_AUTH_MODE, CONF_LOCAL_ENDPOINTS, DOMAIN
from .data import (
    get_allowed_battery_modes,
    get_backend_modes,
    get_supported_modes,
)
from .local_polling import LocalSample

REDACT_KEYS = {
    "ak",
    "access_key",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "client_secret",
    "secret",
    "cookie",
    "cookies",
    "session",
    "session_id",
    "create_by",
    "create_by_name",
    "owner_list",
    "contact",
    "address",
    "addr",
    "authorization",
    "ch",
    "email",
    "lat",
    "latitude",
    "lng",
    "longitude",
    "password",
    "sn",
    "token",
    "u",
    "user_name",
    "username",
    "title",
    "url",
    "uri",
    "signed_url",
    "sd_uri",
    "entry_id",
    "station_id",
    "station_name",
    # Device and telemetry payloads carry serials/account identifiers under
    # several spellings. They are redacted so the newly added inventory and
    # indicator payloads stay safe to paste into an issue.
    "dtu_sn",
    "micro_sn",
    "device_sn",
    "mi_sn",
    "phone",
    "mobile",
    "user_id",
    "uid",
}

# Any key ending in one of these is redacted as well, so an unknown field in a
# telemetry payload cannot leak a serial or an address.
REDACT_KEY_SUFFIXES = (
    "_token",
    "_password",
    "_secret",
    "_key",
    "_cookie",
    "_sn",
    "_addr",
    "_address",
    "_email",
    "_phone",
    "_mobile",
    "_lat",
    "_lng",
    "_latitude",
    "_longitude",
    "_url",
    "_uri",
)


def _is_sensitive_key(key: Any) -> bool:
    """Return whether a payload key must be redacted."""
    if not isinstance(key, str):
        return False
    lowered = key.lower()
    if lowered in REDACT_KEYS:
        return True
    return lowered.endswith(REDACT_KEY_SUFFIXES)


def _redact_sensitive_keys(value: Any) -> Any:
    """Recursively redact sensitive keys, including suffix matches."""
    if isinstance(value, dict):
        return {
            key: ("**REDACTED**" if _is_sensitive_key(key) else _redact_sensitive_keys(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_sensitive_keys(item) for item in value]
    if isinstance(value, str) and re.search(
        r"(?i)(?:\b[\w-]+\.local\b|(?:^|[/\\])\.local(?:[/\\]|$)|(?:^|[/\\])\.env(?:\b|$))",
        value,
    ):
        return "**REDACTED**"
    return value


def _redact_schedule_shapes(value: Any) -> Any:
    """Redact bulky schedule arrays while leaving the shape understandable."""
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            if key in {"date", "time", "date_windows", "periods", "draft_payload", "live_payload"}:
                redacted[key] = "<redacted>"
            else:
                redacted[key] = _redact_schedule_shapes(item)
        return redacted
    if isinstance(value, list):
        return [_redact_schedule_shapes(item) for item in value]
    return value


def _station_summary(station_data: dict[str, Any]) -> dict[str, Any]:
    """Return a concise station diagnostics summary."""
    devices = station_data.get("devices", {})
    now = time.monotonic()
    return {
        "station_info": {
            key: ("**REDACTED**" if key == "name" else value)
            for key, value in (station_data.get("station_info") or {}).items()
        },
        "device_inventory": {
            "dtus": devices.get("dtus", []),
            "inverters": devices.get("inverters", []),
            "batteries": devices.get("batteries", []),
            "meters": devices.get("meters", []),
            # HMS/HMT microinverters never appear under "inverters" (that
            # endpoint serves string/hybrid inverters), so omitting this key
            # made "no devices" reports impossible to tell apart from a
            # correctly discovered microinverter-only station - see issue #41.
            "microinverters": devices.get("microinverters", {}),
        },
        "device_counts": {
            "dtus": len(devices.get("dtus", []) or []),
            "inverters": len(devices.get("inverters", []) or []),
            "batteries": len(devices.get("batteries", []) or []),
            "meters": len(devices.get("meters", []) or []),
            "microinverters": len(devices.get("microinverters", {}) or {}),
        },
        # Raw telemetry feeds. These are the payloads that decide which PV,
        # grid and load entities exist, so a "missing entities" report cannot
        # be diagnosed without them.
        "real_time_data": station_data.get("real_time_data", {}),
        "live_data": station_data.get("live_data", {}),
        "burst": {
            scope: {"state": sample.state, "delay_seconds": sample.delay,
                    "schema": [key for key in ("es", "power", "mis") if key in sample.data]}
            for scope, sample in station_data.get("burst", {}).items()
            if isinstance(sample, Sample)
        },
        "wlan": {
            kind: {
                "timestamp": sample.timestamp,
                "fresh": sample.current(now),
                "measurements": sorted(sample.values),
            } if isinstance(sample, LocalSample) else None
            for kind in ("local_telemetry", "local_settings")
            if kind in station_data
            for sample in (station_data[kind],)
        },
        "pv_indicators": station_data.get("pv_indicators", {}),
        "grid_indicators": station_data.get("grid_indicators", {}),
        "load_indicators": station_data.get("load_indicators", {}),
        "energy_flow": station_data.get("energy_flow", {}),
        "setting_rules": station_data.get("setting_rules", {}),
        "battery_mode_gating": {
            "backend_modes": get_backend_modes(station_data.get("battery_settings")),
            "supported_modes": get_supported_modes(station_data.get("battery_settings")),
            "allowed_modes": get_allowed_battery_modes(
                station_data.get("battery_settings"),
                station_data.get("setting_rules"),
            ),
        },
        "capabilities": station_data.get("capabilities", {}),
        "battery_settings": _redact_schedule_shapes(station_data.get("battery_settings", {})),
        "relay_settings": _redact_schedule_shapes(station_data.get("relay_settings", {})),
        "eps_settings": station_data.get("eps_settings", {}),
        "eps_profit": station_data.get("eps_profit", {}),
        "ai_status": station_data.get("ai_status", {}),
        "firmware": station_data.get("firmware", {}),
        "schedule_editor": _redact_schedule_shapes(station_data.get("schedule_editor", {})),
        "data_shape": sorted(station_data.keys()),
    }


def _device_fetch_summary(api: Any, stations: dict[str, Any]) -> dict[str, Any]:
    """Use the same station aliases as the coordinator, never raw cache keys."""
    aliases = {str(sid): f"station_{i}" for i, sid in enumerate(stations, 1)}
    summary = {}
    for result in (getattr(api, "device_fetch_status", {}) or {}).values():
        if not isinstance(result, dict):
            continue
        endpoint = result.get("endpoint")
        if not isinstance(endpoint, str) or not re.fullmatch(r"[a-z_]+", endpoint):
            continue
        sid = str(result.get("station_id", ""))
        alias = aliases.setdefault(sid, f"station_{len(aliases) + 1}")
        item = {"endpoint": endpoint, "ok": result.get("ok") is True}
        status = result.get("status")
        if isinstance(status, (str, int)) and re.fullmatch(r"[0-9]{1,3}", str(status)):
            item["status"] = status
        for key in ("total", "count"):
            if type(result.get(key)) is int:
                item[key] = result[key]
        if result.get("message") in ("success", "No Permission", "No Permission."):
            item["message"] = result["message"]
        summary[f"{alias}:{endpoint}"] = item
    return summary


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Return diagnostics for one Hoymiles config entry."""
    runtime = hass.data[DOMAIN][entry.entry_id]
    coordinator = runtime["coordinator"]
    api = runtime["api"]
    coordinator_data = coordinator.data or {}

    payload = {
        "config_entry": {
            "entry_id": entry.entry_id,
            "title": entry.title,
            "auth_mode": entry.data.get(CONF_AUTH_MODE),
            "options": {key: value for key, value in entry.options.items() if key != CONF_LOCAL_ENDPOINTS},
            "wlan_station_count": len(entry.options.get(CONF_LOCAL_ENDPOINTS, {})),
        },
        "auth": {
            "selected_mode": entry.data.get(CONF_AUTH_MODE),
            "auth_method": api.auth_method,
            "last_auth_attempt": api.last_auth_attempt,
            "last_auth_error": api.last_auth_error_key,
            "last_auth_attempt_summary": api.last_auth_attempt_summary,
        },
        # Last outcome of every station-scoped list endpoint, so an empty
        # device list can be told apart from a denied one ("status": "3",
        # "No Permission").
        "device_fetch_status": _device_fetch_summary(api, coordinator_data),
        "coordinator": {
            "last_update_success": coordinator.last_update_success,
            "station_count": len(coordinator_data),
            "stations": {
                f"station_{index}": _station_summary(deepcopy(station_data))
                for index, station_data in enumerate(coordinator_data.values(), 1)
            },
        },
    }

    return _redact_sensitive_keys(async_redact_data(payload, REDACT_KEYS))
