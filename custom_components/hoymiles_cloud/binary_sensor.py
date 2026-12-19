"""Binary sensor platform for Hoymiles Cloud integration."""

from __future__ import annotations

# Coordinator polls and API writes manage their own scheduling.
PARALLEL_UPDATES = 0

from dataclasses import dataclass
from typing import Any, Callable

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator

from .discovery import register_discovery
from .const import DOMAIN
from .data import get_grid_connected, is_battery_charging
from .device import build_primary_battery_device_info, build_station_device_info
from .local_polling import local_value


def get_station_data(coordinator: DataUpdateCoordinator, station_id: str) -> dict[str, Any]:
    """Return one station payload."""
    return coordinator.data.get(station_id, {}) if coordinator.data else {}


def get_reflux_data(station_data: dict[str, Any]) -> dict[str, Any]:
    """Return the reflux payload."""
    return station_data.get("real_time_data", {}).get("reflux_station_data", {})


@dataclass
class HoymilesBinarySensorDescription(BinarySensorEntityDescription):
    """Declarative binary sensor definition."""

    value_fn: Callable[[dict[str, Any]], bool | None] | None = None
    exists_fn: Callable[[dict[str, Any]], bool] | None = None
    device_info_fn: Callable[[str, str, dict[str, Any]], dict[str, Any]] | None = None


DESCRIPTIONS: list[HoymilesBinarySensorDescription] = [
    HoymilesBinarySensorDescription(
        key="battery_charging",
        name="Battery Charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        value_fn=is_battery_charging,
        exists_fn=lambda data: (
            local_value(data, "battery_power") is not None
            or bool(data.get("capabilities", {}).get("battery_telemetry"))
        ),
        device_info_fn=lambda sid, name, data: build_primary_battery_device_info(sid, name, data),
    ),
    HoymilesBinarySensorDescription(
        key="grid_connected",
        name="Grid Connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        value_fn=get_grid_connected,
        exists_fn=lambda data: True,
        device_info_fn=lambda sid, name, data: build_station_device_info(sid, name, data.get("station_info")),
    ),
    HoymilesBinarySensorDescription(
        key="firmware_update_available",
        name="Firmware Update Available",
        device_class=BinarySensorDeviceClass.UPDATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: int(data.get("firmware", {}).get("upgrade", 0) or 0) > 0,
        exists_fn=lambda data: bool(data.get("capabilities", {}).get("firmware_available")),
        device_info_fn=lambda sid, name, data: build_station_device_info(sid, name, data.get("station_info")),
    ),
    HoymilesBinarySensorDescription(
        key="ai_mode_active",
        name="AI Mode Active",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.get("ai_status", {}).get("ai") == 1,
        exists_fn=lambda data: bool(data.get("capabilities", {}).get("ai_available")),
        device_info_fn=lambda sid, name, data: build_station_device_info(sid, name, data.get("station_info")),
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Hoymiles Cloud binary sensors."""
    runtime_data = hass.data[DOMAIN][entry.entry_id]
    coordinator = runtime_data["coordinator"]
    stations = runtime_data["stations"]

    def build_entities() -> list:
        entities: list[BinarySensorEntity] = []
        for station_id, station_name in stations.items():
            station_data = get_station_data(coordinator, station_id)
            for description in DESCRIPTIONS:
                if description.exists_fn and not description.exists_fn(station_data):
                    continue
                entities.append(
                    HoymilesBinarySensor(
                        coordinator,
                        station_id,
                        station_name,
                        description,
                    )
                )

        return entities

    register_discovery(coordinator, entry, async_add_entities, build_entities)


class HoymilesBinarySensor(CoordinatorEntity, BinarySensorEntity):
    """Coordinator-backed Hoymiles binary sensor."""

    entity_description: HoymilesBinarySensorDescription

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        station_id: str,
        station_name: str,
        description: HoymilesBinarySensorDescription,
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator)
        self._station_id = station_id
        self.entity_description = description
        station_data = get_station_data(coordinator, station_id)
        self._attr_unique_id = f"{DOMAIN}_{station_id}_{description.key}"
        self._attr_name = f"{station_name} {description.name}"
        self._attr_device_info = description.device_info_fn(station_id, station_name, station_data)

    def _get_station_data(self) -> dict[str, Any]:
        """Return the current station payload."""
        return get_station_data(self.coordinator, self._station_id)

    @property
    def is_on(self) -> bool | None:
        """Return whether the binary sensor is on, or None when unknown."""
        if not self.entity_description.value_fn:
            return None
        station_data = self._get_station_data()
        if self.entity_description.key == "battery_charging":
            power = local_value(station_data, "battery_power")
            if power is not None:
                return power < 0 if power != 0 else None
        value = self.entity_description.value_fn(station_data)
        if value is None:
            return None
        return bool(value)

    @property
    def available(self) -> bool:
        """Return whether the entity is available."""
        station_data = self._get_station_data()
        if (
            self.entity_description.key == "battery_charging"
            and local_value(station_data, "battery_power") is not None
        ):
            return True
        if not self.coordinator.last_update_success:
            return False
        if (
            self.entity_description.key in {"battery_charging", "grid_connected"}
            and station_data.get("telemetry_available") is False
        ):
            return False
        if self.entity_description.exists_fn:
            return self.entity_description.exists_fn(station_data)
        return True
