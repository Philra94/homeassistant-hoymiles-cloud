"""Pure data helpers for the Hoymiles Cloud integration."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import logging
import math
from typing import Any

from .const import (
    BATTERY_MODE_ECONOMY,
    BATTERY_MODE_FORCE_CHARGE,
    BATTERY_MODE_FORCE_DISCHARGE,
    BATTERY_MODE_IDS,
    BATTERY_MODE_TIME_OF_USE,
    BATTERY_SCHEDULE_MODE_IDS,
    EV_CHARGER_FLAG_KEYS,
    INDICATOR_FLOW_STAT_TYPE_BATTERY,
    METER_LOCATION_NAMES,
    MODULE_DATA_MAX_AGE_MINUTES,
    MODULE_DATA_PRECISION,
)


_LOGGER = logging.getLogger(__name__)

MODE_KEY_MAPPING = {
    1: "k_1",
    2: "k_2",
    3: "k_3",
    4: "k_4",
    5: "k_5",
    6: "k_6",
    7: "k_7",
    8: "k_8",
}

# Sign applied to the battery power magnitude reported by the API.
BATTERY_FLOW_DISCHARGING = 1
BATTERY_FLOW_CHARGING = -1

ECONOMY_DURATION_TYPES = (1, 2, 3)
DEFAULT_WEEK_GROUPS = (
    [1, 2, 3, 4, 5],
    [6, 7],
)
DEFAULT_DATE_WINDOW = "01-01"
DEFAULT_TIME_VALUE = "00:00"


def _safe_int(value: Any, default: int = 0) -> int:
    """Coerce a value to int for schedule drafts."""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    """Coerce a value to float for schedule drafts."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _valid_mmdd(value: str | None) -> bool:
    """Return whether a string matches the observed MM-DD format."""
    if not value:
        return False
    try:
        datetime.strptime(f"2004-{value}", "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _valid_hhmm(value: str | None) -> bool:
    """Return whether a string matches the observed HH:MM format."""
    if not value:
        return False
    try:
        datetime.strptime(value, "%H:%M")
    except ValueError:
        return False
    return True


def _normalize_time_text(value: Any, *, allow_empty: bool = False) -> str:
    """Return a normalized HH:MM or empty time string."""
    if value in (None, "") and allow_empty:
        return ""
    text = str(value).strip() if value is not None else DEFAULT_TIME_VALUE
    return text if _valid_hhmm(text) else ("" if allow_empty else DEFAULT_TIME_VALUE)


def _weekday_label(week: list[int]) -> str:
    """Return a compact human-readable label for a weekday group."""
    if week == [1, 2, 3, 4, 5]:
        return "Mon-Fri"
    if week == [6, 7]:
        return "Sat-Sun"
    return ",".join(str(day) for day in week)


def _normalize_tou_period(period: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize a Time-of-Use period row."""
    source = period or {}
    return {
        "cs_time": _normalize_time_text(source.get("cs_time")),
        "ce_time": _normalize_time_text(source.get("ce_time")),
        "c_power": _safe_int(source.get("c_power"), 0),
        "dcs_time": _normalize_time_text(source.get("dcs_time")),
        "dce_time": _normalize_time_text(source.get("dce_time")),
        "dc_power": _safe_int(source.get("dc_power"), 0),
        "charge_soc": _safe_int(source.get("charge_soc"), 0),
        "dis_charge_soc": _safe_int(source.get("dis_charge_soc"), 0),
    }


def _normalize_economy_duration(duration: dict[str, Any] | None, duration_type: int) -> dict[str, Any]:
    """Normalize an Economy duration row."""
    source = duration or {}
    allow_empty = duration_type == 2
    return {
        "type": duration_type,
        "start_time": _normalize_time_text(source.get("start_time"), allow_empty=allow_empty),
        "end_time": _normalize_time_text(source.get("end_time"), allow_empty=allow_empty),
        "in": _safe_float(source.get("in"), 0.0),
        "out": _safe_float(source.get("out"), 0.0),
    }


def _normalize_economy_week_group(group: dict[str, Any] | None, week: list[int]) -> dict[str, Any]:
    """Normalize an Economy weekday group."""
    source = group or {}
    durations_by_type = {
        _safe_int(duration.get("type"), 0): duration
        for duration in source.get("duration", [])
        if isinstance(duration, dict)
    }
    durations = [
        _normalize_economy_duration(durations_by_type.get(duration_type), duration_type)
        for duration_type in ECONOMY_DURATION_TYPES
    ]
    return {
        "week": list(source.get("week", week) or week),
        "label": _weekday_label(list(source.get("week", week) or week)),
        "durations": durations,
    }


def _normalize_economy_window(window: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize an Economy date window."""
    source = window or {}
    time_rows = source.get("time", [])
    normalized_groups: list[dict[str, Any]] = []
    for default_week in DEFAULT_WEEK_GROUPS:
        existing = next(
            (
                row
                for row in time_rows
                if isinstance(row, dict) and list(row.get("week", [])) == default_week
            ),
            None,
        )
        normalized_groups.append(_normalize_economy_week_group(existing, default_week))

    start_date = str(source.get("start_date", DEFAULT_DATE_WINDOW))
    end_date = str(source.get("end_date", "12-31"))
    return {
        "start_date": start_date if _valid_mmdd(start_date) else DEFAULT_DATE_WINDOW,
        "end_date": end_date if _valid_mmdd(end_date) else "12-31",
        "week_groups": normalized_groups,
    }


def build_time_of_use_draft(mode_settings: dict[str, Any] | None, stored_draft: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a normalized editable draft for Time-of-Use mode."""
    source = stored_draft if isinstance(stored_draft, dict) else mode_settings or {}
    periods = source.get("periods")
    if not isinstance(periods, list):
        periods = (source.get("time") if isinstance(source.get("time"), list) else None) or (mode_settings or {}).get("time", [])
    normalized_periods = [_normalize_tou_period(period) for period in periods if isinstance(period, dict)]
    if not normalized_periods:
        normalized_periods = [_normalize_tou_period(None)]
    selected_index = max(0, min(_safe_int(source.get("selected_period_index"), 0), len(normalized_periods) - 1))
    return {
        "mode": BATTERY_MODE_TIME_OF_USE,
        "selected_period_index": selected_index,
        "periods": normalized_periods,
    }


def build_economy_draft(mode_settings: dict[str, Any] | None, stored_draft: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a normalized editable draft for Economy mode."""
    live_settings = mode_settings or {}
    source = stored_draft if isinstance(stored_draft, dict) else live_settings
    windows = source.get("date_windows")
    if not isinstance(windows, list):
        windows = (source.get("date") if isinstance(source.get("date"), list) else None) or live_settings.get("date", [])
    normalized_windows = [_normalize_economy_window(window) for window in windows if isinstance(window, dict)]
    if not normalized_windows:
        normalized_windows = [_normalize_economy_window(None)]
    selected_date_index = max(0, min(_safe_int(source.get("selected_date_index"), 0), len(normalized_windows) - 1))
    selected_week_group_index = max(
        0,
        min(
            _safe_int(source.get("selected_week_group_index"), 0),
            len(normalized_windows[selected_date_index]["week_groups"]) - 1,
        ),
    )
    selected_duration_type = _safe_int(source.get("selected_duration_type"), 1)
    if selected_duration_type not in ECONOMY_DURATION_TYPES:
        selected_duration_type = 1
    return {
        "mode": BATTERY_MODE_ECONOMY,
        "money_code": str(source.get("money_code", live_settings.get("money_code", "$")) or "$"),
        "selected_date_index": selected_date_index,
        "selected_week_group_index": selected_week_group_index,
        "selected_duration_type": selected_duration_type,
        "date_windows": normalized_windows,
    }


def build_schedule_draft(mode: int, mode_settings: dict[str, Any] | None, stored_draft: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build the normalized schedule draft for a battery mode."""
    if mode == BATTERY_MODE_ECONOMY:
        return build_economy_draft(mode_settings, stored_draft)
    if mode == BATTERY_MODE_TIME_OF_USE:
        return build_time_of_use_draft(mode_settings, stored_draft)
    return {}


def build_schedule_payload_from_draft(mode: int, draft: dict[str, Any]) -> dict[str, Any]:
    """Convert a normalized draft back into the Hoymiles payload shape."""
    if mode == BATTERY_MODE_TIME_OF_USE:
        return {
            "time": [deepcopy(period) for period in draft.get("periods", [])],
        }

    if mode == BATTERY_MODE_ECONOMY:
        windows = []
        for window in draft.get("date_windows", []):
            windows.append(
                {
                    "start_date": window["start_date"],
                    "end_date": window["end_date"],
                    "time": [
                        {
                            "week": list(group["week"]),
                            "duration": [
                                {
                                    "type": duration["type"],
                                    "start_time": duration["start_time"] or None,
                                    "end_time": duration["end_time"] or None,
                                    "in": duration["in"],
                                    "out": duration["out"],
                                }
                                for duration in group["durations"]
                            ],
                        }
                        for group in window["week_groups"]
                    ],
                }
            )
        return {
            "money_code": draft.get("money_code", "$"),
            "date": windows,
        }

    return {}


def get_schedule_draft(draft_state: dict[str, Any] | None, mode: int) -> dict[str, Any]:
    """Return the stored draft for a schedule mode."""
    if not draft_state:
        return {}
    mode_drafts = draft_state.get("modes", {})
    return deepcopy(mode_drafts.get(str(mode), {}))


def build_schedule_editor_state(
    battery_settings: dict[str, Any] | None,
    station_stored_data: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build the derived schedule editor state for a station."""
    battery_settings = battery_settings or {}
    station_stored_data = station_stored_data or {}
    schedule_modes = get_schedule_modes(battery_settings)
    schedule_store = station_stored_data.get("schedule_editor", {})

    selected_mode = _safe_int(schedule_store.get("selected_mode"), get_current_battery_mode(battery_settings) or 0)
    if selected_mode not in schedule_modes:
        selected_mode = schedule_modes[0] if schedule_modes else None

    editor_modes: dict[int, dict[str, Any]] = {}
    for mode in schedule_modes:
        live_settings = get_mode_settings(battery_settings, mode)
        live_draft = build_schedule_draft(mode, live_settings)
        stored_draft = get_schedule_draft(schedule_store, mode)
        draft = build_schedule_draft(mode, live_settings, stored_draft)
        live_payload = build_schedule_payload_from_draft(mode, live_draft)
        draft_payload = build_schedule_payload_from_draft(mode, draft)
        validation_errors = validate_schedule_draft(mode, draft)
        editor_modes[mode] = {
            "live": live_draft,
            "draft": draft,
            "live_payload": live_payload,
            "draft_payload": draft_payload,
            "dirty": json.dumps(live_payload, sort_keys=True) != json.dumps(draft_payload, sort_keys=True),
            "validation_errors": validation_errors,
            "summary": summarize_schedule_draft(mode, draft),
        }

    selected_mode_state = editor_modes.get(selected_mode) if selected_mode is not None else None
    return {
        "available_modes": schedule_modes,
        "selected_mode": selected_mode,
        "modes": editor_modes,
        "dirty": any(mode_state["dirty"] for mode_state in editor_modes.values()),
        "validation_errors": selected_mode_state["validation_errors"] if selected_mode_state else [],
        "validation_status": "valid" if selected_mode_state and not selected_mode_state["validation_errors"] else (
            selected_mode_state["validation_errors"][0] if selected_mode_state and selected_mode_state["validation_errors"] else "unavailable"
        ),
    }


def summarize_schedule_draft(mode: int, draft: dict[str, Any]) -> str:
    """Return a compact schedule summary."""
    if mode == BATTERY_MODE_TIME_OF_USE:
        periods = draft.get("periods", [])
        if not periods:
            return "No periods configured"
        summary = []
        for index, period in enumerate(periods, start=1):
            summary.append(
                f"P{index} charge {period['cs_time']}-{period['ce_time']} @ {period['c_power']} / "
                f"discharge {period['dcs_time']}-{period['dce_time']} @ {period['dc_power']}"
            )
        return "; ".join(summary)

    if mode == BATTERY_MODE_ECONOMY:
        windows = draft.get("date_windows", [])
        if not windows:
            return "No date windows configured"
        summary = []
        for index, window in enumerate(windows, start=1):
            group_labels = ", ".join(group["label"] for group in window["week_groups"])
            summary.append(f"W{index} {window['start_date']}-{window['end_date']} ({group_labels})")
        return "; ".join(summary)

    return "Unsupported schedule mode"


def validate_schedule_draft(mode: int, draft: dict[str, Any]) -> list[str]:
    """Return validation errors for a normalized schedule draft."""
    errors: list[str] = []

    if mode == BATTERY_MODE_TIME_OF_USE:
        periods = draft.get("periods", [])
        if not periods:
            return ["At least one Time of Use period is required"]
        for index, period in enumerate(periods, start=1):
            for key in ("cs_time", "ce_time", "dcs_time", "dce_time"):
                if not _valid_hhmm(period.get(key)):
                    errors.append(f"Period {index} has an invalid {key}")
            for key in ("c_power", "dc_power"):
                if period.get(key, 0) < 0:
                    errors.append(f"Period {index} has a negative {key}")
            for key in ("charge_soc", "dis_charge_soc"):
                if not 0 <= _safe_int(period.get(key), -1) <= 100:
                    errors.append(f"Period {index} has an out-of-range {key}")
        return errors

    if mode == BATTERY_MODE_ECONOMY:
        windows = draft.get("date_windows", [])
        if not windows:
            return ["At least one Economy date window is required"]
        for index, window in enumerate(windows, start=1):
            if not _valid_mmdd(window.get("start_date")):
                errors.append(f"Date window {index} has an invalid start_date")
            if not _valid_mmdd(window.get("end_date")):
                errors.append(f"Date window {index} has an invalid end_date")
            for group in window.get("week_groups", []):
                if not group.get("week"):
                    errors.append(f"Date window {index} has an empty weekday group")
                for duration in group.get("durations", []):
                    duration_type = _safe_int(duration.get("type"), 0)
                    if duration_type not in ECONOMY_DURATION_TYPES:
                        errors.append(f"Date window {index} has an invalid duration type")
                        continue
                    if duration_type != 2:
                        if not _valid_hhmm(duration.get("start_time")):
                            errors.append(f"Date window {index} type {duration_type} has an invalid start_time")
                        if not _valid_hhmm(duration.get("end_time")):
                            errors.append(f"Date window {index} type {duration_type} has an invalid end_time")
                    for key in ("in", "out"):
                        if duration.get(key, 0) < 0:
                            errors.append(f"Date window {index} type {duration_type} has a negative {key}")
        return errors

    return ["Unsupported schedule mode"]


def update_schedule_editor_draft(
    schedule_editor_store: dict[str, Any],
    mode: int,
    field_path: tuple[Any, ...],
    value: Any,
) -> dict[str, Any]:
    """Return an updated stored draft with one field changed."""
    updated = deepcopy(schedule_editor_store or {})
    updated.setdefault("modes", {})
    draft = updated["modes"].setdefault(str(mode), {})
    target = draft
    for index, key in enumerate(field_path[:-1]):
        next_key = field_path[index + 1]
        if isinstance(key, int):
            while len(target) <= key:
                target.append({})
            target = target[key]
            continue
        if key not in target or not isinstance(target[key], list if isinstance(next_key, int) else dict):
            target[key] = [] if isinstance(next_key, int) else {}
        target = target[key]
    last_key = field_path[-1]
    if isinstance(last_key, int):
        while len(target) <= last_key:
            target.append({})
        target[last_key] = value
    else:
        target[last_key] = value
    return updated


def set_schedule_editor_selection(
    schedule_editor_store: dict[str, Any],
    *,
    selected_mode: int | None = None,
    mode: int | None = None,
    key: str | None = None,
    value: int | None = None,
) -> dict[str, Any]:
    """Return updated editor UI selection state."""
    updated = deepcopy(schedule_editor_store or {})
    if selected_mode is not None:
        updated["selected_mode"] = selected_mode
    if mode is not None and key is not None and value is not None:
        updated.setdefault("modes", {})
        updated["modes"].setdefault(str(mode), {})
        updated["modes"][str(mode)][key] = value
    return updated


def add_schedule_entry(schedule_editor_store: dict[str, Any], mode: int) -> dict[str, Any]:
    """Return updated draft storage with a new schedule row."""
    updated = deepcopy(schedule_editor_store or {})
    updated.setdefault("modes", {})
    mode_store = updated["modes"].setdefault(str(mode), {})
    if mode == BATTERY_MODE_TIME_OF_USE:
        mode_store.setdefault("periods", [])
        mode_store["periods"].append(_normalize_tou_period(None))
        mode_store["selected_period_index"] = len(mode_store["periods"]) - 1
        return updated
    if mode == BATTERY_MODE_ECONOMY:
        mode_store.setdefault("date_windows", [])
        mode_store["date_windows"].append(_normalize_economy_window(None))
        mode_store["selected_date_index"] = len(mode_store["date_windows"]) - 1
        mode_store.setdefault("selected_week_group_index", 0)
        mode_store.setdefault("selected_duration_type", 1)
    return updated


def remove_schedule_entry(schedule_editor_store: dict[str, Any], mode: int) -> dict[str, Any]:
    """Return updated draft storage with the selected schedule row removed."""
    updated = deepcopy(schedule_editor_store or {})
    mode_store = updated.get("modes", {}).get(str(mode), {})
    if mode == BATTERY_MODE_TIME_OF_USE:
        periods = mode_store.get("periods", [])
        if len(periods) <= 1:
            return updated
        index = max(0, min(_safe_int(mode_store.get("selected_period_index"), 0), len(periods) - 1))
        periods.pop(index)
        mode_store["selected_period_index"] = max(0, min(index, len(periods) - 1))
        return updated
    if mode == BATTERY_MODE_ECONOMY:
        windows = mode_store.get("date_windows", [])
        if len(windows) <= 1:
            return updated
        index = max(0, min(_safe_int(mode_store.get("selected_date_index"), 0), len(windows) - 1))
        windows.pop(index)
        mode_store["selected_date_index"] = max(0, min(index, len(windows) - 1))
        mode_store.setdefault("selected_week_group_index", 0)
        mode_store.setdefault("selected_duration_type", 1)
    return updated


def build_empty_battery_settings(
    *,
    readable: bool = False,
    writable: bool = False,
    status: str | None = None,
    message: str | None = None,
) -> dict[str, Any]:
    """Build a consistent battery settings payload."""
    return {
        "readable": readable,
        "writable": writable,
        "available_modes": [],
        "mode_data": {},
        "mode_settings": {},
        "data": {},
        "error_status": status,
        "error_message": message,
    }


def build_empty_relay_settings(
    *,
    readable: bool = False,
    writable: bool = False,
    status: str | None = None,
    message: str | None = None,
) -> dict[str, Any]:
    """Build a consistent relay-settings payload."""
    return {
        "readable": readable,
        "writable": writable,
        "data": {},
        "error_status": status,
        "error_message": message,
    }


def battery_settings_readable(battery_settings: dict[str, Any] | None) -> bool:
    """Return whether the battery settings endpoint is readable."""
    return bool(battery_settings and battery_settings.get("readable"))


def battery_settings_writable(battery_settings: dict[str, Any] | None) -> bool:
    """Return whether battery settings can be written."""
    return bool(battery_settings and battery_settings.get("writable"))


def relay_settings_readable(relay_settings: dict[str, Any] | None) -> bool:
    """Return whether the relay settings endpoint is readable."""
    return bool(relay_settings and relay_settings.get("readable"))


def relay_settings_writable(relay_settings: dict[str, Any] | None) -> bool:
    """Return whether relay settings can be written."""
    return bool(relay_settings and relay_settings.get("writable"))


def merge_control_settings(
    previous: dict[str, Any] | None,
    battery_settings: dict[str, Any] | None,
    relay_settings: dict[str, Any] | None,
) -> dict[str, Any]:
    """Merge a control-settings refresh into the cached entry.

    ``None`` means that read failed (timeout, transient cloud error). It keeps the
    previously cached value, so one slow poll does not blank every battery control
    until the next refresh interval. With nothing cached yet it falls back to ``{}``.
    """
    previous = previous or {}

    def pick(key: str, fresh: dict[str, Any] | None) -> dict[str, Any]:
        if fresh is not None:
            return fresh
        return previous.get(key) or {}

    return {
        "battery_settings": pick("battery_settings", battery_settings),
        "relay_settings": pick("relay_settings", relay_settings),
    }


def relay_settings_enabled(relay_settings: dict[str, Any] | None) -> bool:
    """Return whether relay automation appears enabled."""
    if not relay_settings_readable(relay_settings):
        return False

    payload = (relay_settings or {}).get("data", {})
    if not isinstance(payload, dict):
        return False

    if isinstance(payload.get("mode"), int) and payload.get("mode") != 0:
        return True

    nested = payload.get("data", {})
    if not isinstance(nested, dict):
        return False

    for key in ("k_2", "k_3"):
        rule = nested.get(key)
        if not isinstance(rule, dict):
            continue
        mode = rule.get("mode")
        if isinstance(mode, int) and mode != 0:
            return True

    return False


def get_backend_modes(battery_settings: dict[str, Any] | None) -> list[int]:
    """Return all backend mode ids present in the raw payload."""
    if not battery_settings:
        return []

    mode_data = battery_settings.get("mode_data", {})
    supported_modes: list[int] = []
    for key in mode_data:
        if key.startswith("k_"):
            try:
                supported_modes.append(int(key.split("_", 1)[1]))
            except ValueError:
                continue
    return sorted(set(supported_modes))


def get_supported_modes(battery_settings: dict[str, Any] | None) -> list[int]:
    """Return known battery mode IDs supported by the integration."""
    if not battery_settings:
        return []

    available_modes = battery_settings.get("available_modes")
    if isinstance(available_modes, list):
        return [mode for mode in available_modes if isinstance(mode, int) and mode in BATTERY_MODE_IDS]

    return [mode for mode in get_backend_modes(battery_settings) if mode in BATTERY_MODE_IDS]


def get_allowed_battery_modes(
    battery_settings: dict[str, Any] | None,
    setting_rules: dict[str, Any] | None = None,
) -> list[int]:
    """Return supported modes after applying station-level restrictions."""
    supported_modes = get_supported_modes(battery_settings)
    ctl_mode_set = (setting_rules or {}).get("ctl_mode_set")
    if not isinstance(ctl_mode_set, list) or not ctl_mode_set:
        return supported_modes

    restricted_modes = {
        int(mode)
        for mode in ctl_mode_set
        if isinstance(mode, (int, float, str)) and str(mode).strip().isdigit()
    }
    allowed = [mode for mode in supported_modes if mode in restricted_modes]
    if allowed and len(allowed) != len(supported_modes):
        # ctl_mode_set semantics are not fully verified (see the open questions
        # in docs/hoymiles-battery-mode-api.md). Record what it removes so a
        # user reporting a missing control can be diagnosed - see issue #43.
        _LOGGER.debug(
            "ctl_mode_set %s hid battery modes %s from the supported set %s",
            sorted(restricted_modes),
            [mode for mode in supported_modes if mode not in restricted_modes],
            supported_modes,
        )
    return allowed or supported_modes


def get_mode_settings(
    battery_settings: dict[str, Any] | None,
    mode: int,
) -> dict[str, Any]:
    """Return settings for a battery mode."""
    if not battery_settings:
        return {}

    mode_key = MODE_KEY_MAPPING.get(mode)
    if not mode_key:
        return {}

    return deepcopy(battery_settings.get("mode_data", {}).get(mode_key, {}))


def get_current_battery_mode(battery_settings: dict[str, Any] | None) -> int | None:
    """Return the active battery mode id."""
    mode = (battery_settings or {}).get("data", {}).get("mode")
    return mode if isinstance(mode, int) else None


def mode_supports_schedule(mode: int) -> bool:
    """Return whether a battery mode uses a schedule payload."""
    return mode in BATTERY_SCHEDULE_MODE_IDS


def get_schedule_modes(battery_settings: dict[str, Any] | None) -> list[int]:
    """Return known schedule-bearing modes exposed by the current payload."""
    return [mode for mode in get_supported_modes(battery_settings) if mode_supports_schedule(mode)]


def mode_fields(battery_settings: dict[str, Any] | None, mode: int) -> list[str]:
    """Return the sorted top-level fields present in a mode payload."""
    return sorted(get_mode_settings(battery_settings, mode).keys())


def get_indicator_value(
    indicators: dict[str, Any] | None,
    key: str,
) -> Any:
    """Return an indicator value by key."""
    items = indicators.get("list", []) if indicators else []
    for item in items:
        if item.get("key") == key:
            return item.get("val")
    if key == "frequency":
        return get_indicator_value(indicators, "grid_f")
    return None


def get_indicator_map(indicators: dict[str, Any] | None) -> dict[str, Any]:
    """Return all indicators as a key/value mapping."""
    items = indicators.get("list", []) if indicators else []
    return {item.get("key"): item.get("val") for item in items if isinstance(item, dict)}


def get_pv_indicator_value(
    pv_indicators: dict[str, Any] | None,
    key: str,
) -> Any:
    """Return a PV indicator value by key."""
    return get_indicator_value(pv_indicators, key)


def discover_pv_channels(pv_indicators: dict[str, Any] | None) -> list[int]:
    """Return the discovered PV channel numbers for a station."""
    channels: set[int] = set()
    items = pv_indicators.get("list", []) if pv_indicators else []
    for item in items:
        key = item.get("key", "")
        prefix, _, suffix = key.partition("_pv_")
        if suffix in {"v", "i", "p"} and prefix.isdigit():
            channels.add(int(prefix))
    return sorted(channels)


def _is_placeholder(value: Any) -> bool:
    """Return whether an indicator value carries no usable number."""
    if value is None:
        return True
    if isinstance(value, str):
        text = value.strip()
        if text in {"", "-"}:
            return True
        try:
            float(text)
        except ValueError:
            return True
        return False
    if isinstance(value, (int, float)):
        return False
    return True


def _is_zero(value: Any) -> bool:
    """Return whether an indicator value is the number zero."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return value == 0
    if isinstance(value, str):
        try:
            return float(value) == 0
        except ValueError:
            return False
    return False


def find_placeholder_pv_channels(pv_indicators: dict[str, Any] | None) -> list[int]:
    """Return discovered PV channels whose v/i/p values are all placeholders."""
    channels: list[int] = []
    for channel in discover_pv_channels(pv_indicators):
        metrics = [
            get_pv_indicator_value(pv_indicators, f"{channel}_pv_{metric}")
            for metric in ("v", "i", "p")
        ]
        if all(_is_placeholder(value) for value in metrics):
            channels.append(channel)
    return channels


def get_microinverter_port_count(microinverter: Any) -> int | None:
    """Return the port count a microinverter detail payload declares.

    The detail payload from ``/dev/micro/find`` carries ``rule.port`` — the
    number of DC inputs the hardware has. This is the only field we fetch that
    states a port count, and it is per-device, matching the ``port`` the
    module-data endpoint takes.
    """
    if not isinstance(microinverter, dict):
        return None
    rule = microinverter.get("rule")
    if not isinstance(rule, dict):
        return None
    port = rule.get("port")
    if isinstance(port, str):
        port = port.strip()
        if not port.isdigit():
            return None
        port = int(port)
    if isinstance(port, bool) or not isinstance(port, int) or port < 1:
        return None
    return port


def expected_pv_channels(microinverters: dict[str, Any] | None) -> list[int]:
    """Return the PV channels a station's microinverter inventory implies.

    Some firmware omits a channel from the indicators feed entirely rather than
    reporting it as a placeholder (issue #39), so the channel list cannot be
    derived from that feed alone. The microinverter's own port count can carry
    it instead, but only where ``channel N == port N`` is sound — that is, on a
    single-microinverter station, the same assumption the module-data fallback
    already rests on. With several microinverters the station-level channel
    numbering is unknown (#56), so nothing is claimed rather than guessed.
    """
    if not microinverters or len(microinverters) != 1:
        return []
    port_count = get_microinverter_port_count(next(iter(microinverters.values())))
    if port_count is None:
        return []
    return list(range(1, port_count + 1))


def seed_missing_pv_channels(
    pv_indicators: dict[str, Any] | None,
    microinverters: dict[str, Any] | None,
) -> dict[str, Any]:
    """Add placeholder v/i/p entries for channels the feed never reports.

    Seeding turns "channel absent" into "channel present but unset", which is
    the state ``find_placeholder_pv_channels`` already looks for, so the
    module-data fallback can fill it like any other placeholder. A channel that
    the fallback cannot fill stays unset and reads as unknown — visibly missing
    rather than silently wrong.
    """
    if not pv_indicators or not pv_indicators.get("list"):
        # An empty feed means the fetch failed, not that channels are missing.
        return pv_indicators or {}
    expected = expected_pv_channels(microinverters)
    if not expected:
        return pv_indicators
    known = set(discover_pv_channels(pv_indicators))
    missing = [channel for channel in expected if channel not in known]
    if not missing:
        return pv_indicators

    seeded = deepcopy(pv_indicators)
    items = seeded.setdefault("list", [])
    for channel in missing:
        for metric in ("v", "i", "p"):
            items.append({"key": f"{channel}_pv_{metric}", "val": None})
    return seeded


def _replace_indicator_value(
    items: list[dict[str, Any]],
    key: str,
    value: float,
    *,
    replace_zero: bool = False,
) -> None:
    """Set one indicator value in place, replacing placeholders only."""
    for item in items:
        if isinstance(item, dict) and item.get("key") == key:
            if _is_placeholder(item.get("val")) or (
                replace_zero and _is_zero(item.get("val"))
            ):
                item["val"] = value
            return
    items.append({"key": key, "val": value})


def merge_missing_pv_channel_values(
    pv_indicators: dict[str, Any] | None,
    module_values_by_channel: dict[int, dict[str, float | None]],
) -> dict[str, Any]:
    """Replace placeholder PV indicator values with per-port module data."""
    if not pv_indicators or not module_values_by_channel:
        return pv_indicators or {}

    merged = deepcopy(pv_indicators)
    items = merged.setdefault("list", [])

    metric_map = {
        "MODULE_V": "v",
        "MODULE_I": "i",
        "MODULE_POWER": "p",
    }

    module_power_sum = 0.0
    module_power_known = False

    for channel, module_values in sorted(module_values_by_channel.items()):
        for module_key, metric in metric_map.items():
            value = module_values.get(module_key)
            if value is None:
                continue
            _replace_indicator_value(items, f"{channel}_pv_{metric}", value)
        power = module_values.get("MODULE_POWER")
        if power is not None:
            module_power_sum += power
            module_power_known = True

    if module_power_known:
        _replace_indicator_value(items, "pv_p_total", module_power_sum, replace_zero=True)

    return merged


def is_invalid_total_increasing(value: Any, total_increasing: bool) -> bool:
    """Return whether a value must be withheld from a total_increasing sensor.

    Home Assistant treats a drop in a ``total_increasing`` sensor as a meter
    reset, so a negative reading is not merely cosmetic: the next normal value
    is recorded as one huge delta and permanently inflates long-term
    statistics. The Hoymiles cloud has been observed returning negative values
    for daily energy counters on systems where the underlying figure is derived
    rather than metered (issue #54).

    Only counters are affected. Measurements such as battery power are
    legitimately signed and must pass through untouched.
    """
    if not total_increasing:
        return False
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return value < 0


MODULE_DATA_QUOTAS = ("MODULE_POWER", "MODULE_V", "MODULE_I")


def _slot_label_to_datetime(label: Any, reference: datetime) -> datetime | None:
    """Resolve an "HH:MM" chart slot label against the reference day."""
    if not isinstance(label, str):
        return None
    hours, _, minutes = label.strip().partition(":")
    if not hours.isdigit() or not minutes.isdigit():
        return None
    hour = int(hours)
    minute = int(minutes)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return reference.replace(hour=hour, minute=minute, second=0, microsecond=0)


def _series_sample_is_fresh(
    x_axis: list[Any],
    sample_index: int,
    reference: datetime,
    max_age: timedelta,
) -> bool:
    """Return whether the newest chart sample still describes the present.

    The chart covers a whole day in five-minute slots and simply stops growing
    once the inverter goes to sleep, so the last sample stays at the final
    daylight reading. Without this check the PV sensors would repeat that value
    all night and feed phantom energy into any Riemann sum built on them.

    When the labels are missing or unparsable the sample is accepted, so
    hardware families that answer without an ``x_axis`` keep working.
    """
    if not x_axis:
        return True
    label = x_axis[sample_index] if sample_index < len(x_axis) else x_axis[-1]
    slot = _slot_label_to_datetime(label, reference)
    if slot is None:
        return True
    if slot > reference:
        # Clock skew between Home Assistant and the cloud; treat as current.
        return True
    return reference - slot <= max_age


def latest_module_values(
    chart: dict[str, Any] | None,
    *,
    now: datetime,
    max_age: timedelta | None = None,
) -> dict[str, float | None]:
    """Return the newest per-quota sample from a decoded module day chart.

    A quota is ``None`` when the chart carries no samples for it, and ``0.0``
    when its newest sample has aged out (see :func:`_series_sample_is_fresh`) --
    zero volts, amps and watts is what a sleeping panel actually reports.
    """
    if max_age is None:
        max_age = timedelta(minutes=MODULE_DATA_MAX_AGE_MINUTES)

    values: dict[str, float | None] = {quota: None for quota in MODULE_DATA_QUOTAS}
    if not chart:
        return values

    x_axis = chart.get("x_axis") or []
    for series in chart.get("series") or []:
        if not isinstance(series, dict):
            continue
        quota = series.get("type")
        if quota not in values:
            continue
        data = series.get("data") or []
        if not data:
            continue
        if not _series_sample_is_fresh(x_axis, len(data) - 1, now, max_age):
            values[quota] = 0.0
            continue
        values[quota] = round(float(data[-1]), MODULE_DATA_PRECISION.get(quota, 2))
    return values


def get_energy_flow_value(energy_flow: dict[str, Any] | None, key: str) -> float | int | None:
    """Return one energy-flow metric if it exists."""
    if not energy_flow:
        return None
    return energy_flow.get(key)


def _reflux_data(station_data: dict[str, Any] | None) -> dict[str, Any]:
    """Return the live reflux payload of a station."""
    return (station_data or {}).get("real_time_data", {}).get("reflux_station_data", {})


def _optional_float(value: Any) -> float | None:
    """Coerce a value to float, returning None for missing/placeholder values."""
    if value is None or value in ("", "-"):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def get_battery_flows(station_data: dict[str, Any] | None) -> list[Any] | None:
    """Return the live ``flows`` array, or None when the payload has none.

    A missing or malformed array means the account/firmware does not report
    flows at all, which callers use to decide whether a legacy fallback is
    allowed.
    """
    flows = _reflux_data(station_data).get("flows")
    if not isinstance(flows, list):
        return None
    return flows


def get_battery_flow_direction(station_data: dict[str, Any] | None) -> int | None:
    """Return 1 for discharging, -1 for charging, None if unknown.

    Each entry of the API ``flows`` array links a source (``out``) to a target
    (``in``) node. ``out: 10`` means the battery is the source (discharging);
    ``in: 10`` means it is the target (charging). An idle battery has no flow
    entry at all, which yields None.
    """
    flows = get_battery_flows(station_data)
    if flows is None:
        return None
    for flow in flows:
        if not isinstance(flow, dict):
            continue
        if flow.get("out") == INDICATOR_FLOW_STAT_TYPE_BATTERY:
            return BATTERY_FLOW_DISCHARGING
        if flow.get("in") == INDICATOR_FLOW_STAT_TYPE_BATTERY:
            return BATTERY_FLOW_CHARGING
    return None


def get_signed_battery_power(station_data: dict[str, Any] | None) -> float | None:
    """Return signed battery power: positive = discharging, negative = charging.

    The API always reports ``bms_power`` as a positive magnitude, so the sign is
    taken from the live flow direction. Without a battery flow entry the battery
    is idle (magnitude ~0) or the account does not report flows at all; in both
    cases the unsigned magnitude is returned.
    """
    raw = _optional_float(_reflux_data(station_data).get("bms_power"))
    if raw is None:
        return None
    direction = get_battery_flow_direction(station_data)
    if direction is None:
        return raw
    return round(raw * direction, 2)


def is_battery_charging(station_data: dict[str, Any] | None) -> bool | None:
    """Return whether the battery is charging, or None when unknown."""
    direction = get_battery_flow_direction(station_data)
    if direction is not None:
        return direction == BATTERY_FLOW_CHARGING
    if get_battery_flows(station_data) is not None:
        # Flow data is present but lists no battery node: the battery is idle,
        # so there is no direction to report. Falling back to the sign of
        # ``bms_power`` here would always claim "charging".
        return None
    # No flow data at all (older/different firmware): keep the legacy fallback.
    bms_power = _optional_float(_reflux_data(station_data).get("bms_power"))
    if bms_power is not None:
        return bms_power > 0
    return None


def _ev_charger_flags(reflux_data: dict[str, Any]) -> list[Any]:
    """Return the charging-pile icon flags the payload actually carries."""
    return [reflux_data[key] for key in EV_CHARGER_FLAG_KEYS if key in reflux_data]


def _flag_is_set(value: Any) -> bool:
    """Return whether an API icon flag is set, tolerating string encodings."""
    number = _optional_float(value)
    if number is None:
        return bool(value)
    return number != 0


def has_ev_charger(station_data: dict[str, Any] | None) -> bool:
    """Return whether a charger is advertised by flags or burst telemetry."""
    station_data = station_data or {}
    live = (station_data.get("live_data") or {})
    icon = live.get("icon") if isinstance(live, dict) else None
    if isinstance(icon, dict) and "pile" in icon:
        return _flag_is_set(icon["pile"])
    reflux_data = _reflux_data(station_data)
    flags = _ev_charger_flags(reflux_data)
    if flags:
        return any(_flag_is_set(flag) for flag in flags)
    return False


def get_fresh_live_data(
    station_data: dict[str, Any] | None, *, now: datetime | None = None
) -> dict[str, Any] | None:
    """Return a connected burst only when this cycle fetched it recently.

    The vendor's ``t`` uses station-local time and ``dly`` is a scheduling hint,
    so neither can establish freshness without a station timezone.
    """
    live = (station_data or {}).get("live_data")
    if not isinstance(live, dict) or live.get("con") != 1:
        return None
    fetched_at = _optional_float((station_data or {}).get("live_fetched_at"))
    if fetched_at is None:
        return None
    now = now or datetime.now(timezone.utc)
    age = now.timestamp() - fetched_at
    max_age = _optional_float((station_data or {}).get("live_max_age")) or 90
    if age < -30 or age > max_age:
        return None
    return live


def get_ev_charger_power(
    station_data: dict[str, Any] | None, *, now: datetime | None = None
) -> float | None:
    """Return verified burst charger watts; missing data is never a zero."""
    if not has_ev_charger(station_data):
        return None
    if "burst" in (station_data or {}):
        from .burst import select_power
        _, value = select_power(station_data, "ev_charger_power")
        return value
    live = get_fresh_live_data(station_data, now=now)
    es = live.get("es") if live else None
    if not isinstance(es, dict):
        return None
    power = _optional_float(es.get("sp"))
    if power is None or not math.isfinite(power) or power < 0:
        return None
    return power


def get_grid_connected(station_data: dict[str, Any] | None) -> bool | None:
    """Read an explicit grid connection flag, if this station provides one."""
    reflux = _reflux_data(station_data)
    value = reflux.get("grid_connected")
    if isinstance(value, bool):
        return value
    if value in (0, 1, "0", "1"):
        return str(value) == "1"
    return None


def has_battery_telemetry(real_time_data: dict[str, Any] | None) -> bool:
    """Return whether real-time data contains battery telemetry."""
    reflux_data = (real_time_data or {}).get("reflux_station_data", {})
    return any(
        reflux_data.get(field) not in (None, "", "-")
        for field in ("bms_power", "bms_soc", "bms_in_eq", "bms_out_eq")
    )


def build_station_capabilities(
    *,
    real_time_data: dict[str, Any] | None,
    pv_indicators: dict[str, Any] | None,
    battery_settings: dict[str, Any] | None,
    microinverters_data: dict[str, Any] | None,
    grid_indicators: dict[str, Any] | None = None,
    load_indicators: dict[str, Any] | None = None,
    energy_flow: dict[str, Any] | None = None,
    relay_settings: dict[str, Any] | None = None,
    setting_rules: dict[str, Any] | None = None,
    devices: dict[str, Any] | None = None,
    eps_settings: dict[str, Any] | None = None,
    eps_profit: dict[str, Any] | None = None,
    ai_status: dict[str, Any] | None = None,
    firmware: dict[str, Any] | None = None,
    station_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Summarize station capabilities from the current API payloads."""
    pv_channels = discover_pv_channels(pv_indicators)
    battery_settings = battery_settings or {}
    setting_rules = setting_rules or {}
    devices = devices or {}
    allowed_modes = get_allowed_battery_modes(battery_settings, setting_rules)
    restricted_mode_set = setting_rules.get("ctl_mode_set")
    meter_locations = [
        METER_LOCATION_NAMES.get(device.get("location"), str(device.get("location")))
        for device in devices.get("meters", [])
        if isinstance(device, dict)
    ]

    return {
        "battery_telemetry": has_battery_telemetry(real_time_data),
        "ev_charger_available": has_ev_charger({"real_time_data": real_time_data or {}}),
        "battery_settings_readable": battery_settings_readable(battery_settings),
        "battery_settings_writable": battery_settings_writable(battery_settings),
        "relay_settings_readable": relay_settings_readable(relay_settings),
        "relay_settings_writable": relay_settings_writable(relay_settings),
        "relay_enabled": relay_settings_enabled(relay_settings),
        "pv_indicators_available": bool((pv_indicators or {}).get("list")),
        "grid_indicators_available": bool((grid_indicators or {}).get("list")),
        "load_indicators_available": bool((load_indicators or {}).get("list")),
        "energy_flow_available": bool(energy_flow),
        "eps_available": bool(eps_settings),
        "eps_profit_available": bool(eps_profit),
        "ai_available": bool(ai_status),
        "firmware_available": bool(firmware),
        "pv_channels": pv_channels,
        "expected_pv_channels": expected_pv_channels(microinverters_data),
        "microinverter_port_counts": {
            str(mi_id): get_microinverter_port_count(micro)
            for mi_id, micro in (microinverters_data or {}).items()
        },
        "microinverter_details_available": bool(microinverters_data),
        "microinverter_detail_count": len(microinverters_data or {}),
        "has_dtu": bool(devices.get("dtus")),
        "has_inverter": bool(devices.get("inverters")),
        "has_battery": bool(devices.get("batteries")),
        "has_meter": bool(devices.get("meters")),
        "meter_locations": meter_locations,
        "setting_rules_available": bool(setting_rules),
        "station_classify": (station_info or {}).get("classify"),
        "supported_battery_modes": get_supported_modes(battery_settings),
        "allowed_battery_modes": allowed_modes,
        "backend_battery_modes": get_backend_modes(battery_settings),
        "battery_schedule_modes": [mode for mode in allowed_modes if mode_supports_schedule(mode)],
        "restricted_mode_set": restricted_mode_set if isinstance(restricted_mode_set, list) else [],
        "supports_mode_5": BATTERY_MODE_FORCE_CHARGE in get_backend_modes(battery_settings),
        "supports_mode_6": BATTERY_MODE_FORCE_DISCHARGE in get_backend_modes(battery_settings),
    }


def normalize_microinverter_placeholders(
    pv: dict[str, Any], grid: dict[str, Any],
    devices: dict[str, Any], real_time: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Withhold the cloud's empty hybrid template on generating micro plants.

    This deliberately requires contradictory telemetry and the full observed
    template. Zero export, darkness, and real hybrid measurements stay intact.
    AC station power is not a substitute for DC PV power or phase measurements.
    """
    if not devices.get("microinverters") or devices.get("inverters") or devices.get("batteries"):
        return pv, grid
    power = _optional_float(real_time.get("real_power"))
    channels = discover_pv_channels(pv)
    if (power is None or not math.isfinite(power) or power <= 0 or not channels
            or find_placeholder_pv_channels(pv) != channels
            or not _is_zero(get_indicator_value(pv, "pv_p_total"))):
        return pv, grid
    normalized_pv = deepcopy(pv)
    for item in normalized_pv.get("list", []):
        if item.get("key") == "pv_p_total":
            item["val"] = None
    grid_values = get_indicator_map(grid)
    if (all(key in grid_values for key in ("grid_state", "grid_f", "v_a", "p_total"))
            and all(_is_zero(value) for value in grid_values.values())):
        grid = deepcopy(grid)
        for item in grid.get("list", []):
            item["val"] = None
    return normalized_pv, grid


def microinverter_module_targets(microinverters: dict[str, Any]) -> dict[int, list[int]]:
    """Require an explicit device id and port count for every device."""
    targets: dict[int, list[int]] = {}
    for micro in microinverters.values():
        count = get_microinverter_port_count(micro)
        device_id = micro.get("id") if isinstance(micro, dict) else None
        if count is None or isinstance(device_id, bool):
            return {}
        try:
            device_id = int(device_id)
        except (TypeError, ValueError):
            return {}
        if device_id in targets:
            return {}
        targets[device_id] = list(range(1, count + 1))
    return targets


def merge_microinverter_pv_total(
    pv: dict[str, Any], targets: dict[int, list[int]],
    values: dict[int, dict[int, dict[str, float | None]]],
) -> dict[str, Any]:
    """Recover DC total only from a complete set of device-addressed samples.

    Never map device ports onto the ambiguous station-level channel numbers.
    """
    if not targets:
        return pv
    total = 0.0
    for device_id, ports in targets.items():
        for port in ports:
            power = _optional_float(values.get(device_id, {}).get(port, {}).get("MODULE_POWER"))
            if power is None or not math.isfinite(power) or power < 0:
                return pv
            total += power
    result = deepcopy(pv)
    _replace_indicator_value(result.setdefault("list", []), "pv_p_total", total, replace_zero=True)
    return result


def get_module_measurement(station: dict[str, Any], serial: str, port: int, metric: str) -> float | None:
    """Resolve a sample by a unique serial and declared physical port."""
    matches = [item for item in station.get("devices", {}).get("microinverters", {}).values()
               if isinstance(item, dict) and (item.get("sn") or item.get("micro_sn")) == serial]
    if len(matches) != 1:
        return None
    device = matches[0]
    count = get_microinverter_port_count(device)
    if count is None or not 1 <= port <= count:
        return None
    try:
        device_id = int(device["id"])
    except (KeyError, TypeError, ValueError):
        return None
    raw = station.get("module_data", {}).get(device_id, {}).get(port, {}).get(metric)
    if isinstance(raw, bool):
        return None
    value = _optional_float(raw)
    return value if value is not None and math.isfinite(value) and value >= 0 else None


def get_grid_energy(station: dict[str, Any], direction: str, period: str) -> float | None:
    """Use explicit grid counters, retaining legacy-only API compatibility.

    Select a counter family, not the first nonzero value. A missing/invalid
    period in an advertised grid family must not switch to a different meter.
    All source counters are Wh; no unit conversion is needed here.
    """
    if direction not in {"in", "out"} or period not in {"today_eq", "month_eq", "year_eq", "total_eq"}:
        return None
    reflux = _reflux_data(station)
    explicit = f"grid_{direction}_eq"
    if explicit in reflux:
        family = reflux[explicit]
        raw = family.get(period) if isinstance(family, dict) else None
    elif period == "today_eq" and f"meter_b_{direction}_eq" in reflux:
        raw = reflux[f"meter_b_{direction}_eq"]
    else:
        family = reflux.get(f"mb_{direction}_eq")
        raw = family.get(period) if isinstance(family, dict) else None
    if isinstance(raw, bool):
        return None
    value = _optional_float(raw)
    return value if value is not None and math.isfinite(value) and value >= 0 else None
