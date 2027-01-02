"""Publish fresh local HYT readings independently of the cloud refresh."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
import time
from typing import Any

from .local_api import LocalDtsClient, LocalEndpoint, Number

_LOGGER = logging.getLogger(__name__)
_SETTINGS_INTERVAL = 300
_MAX_BACKOFF = 300


@dataclass(frozen=True, slots=True)
class LocalSample:
    """Measurements and expiry, using monotonic time for the cache lifetime."""

    timestamp: int
    expires_at: float
    values: dict[str, Number]

    def current(self, now: float) -> bool:
        return now < self.expires_at


def local_sample(station: dict[str, Any], key: str, now: float | None = None) -> LocalSample | None:
    """Find a fresh local source for this individual measurement."""
    group = "local_settings" if key in {"local_battery_mode", "local_battery_reserve_soc"} else "local_telemetry"
    sample = station.get(group)
    if isinstance(sample, LocalSample) and key in sample.values and sample.current(
        time.monotonic() if now is None else now
    ):
        return sample
    return None


def local_value(station: dict[str, Any], key: str, now: float | None = None) -> Number | None:
    sample = local_sample(station, key, now)
    return sample.values[key] if sample else None


class LocalPoller:
    """Own one cancellable read loop for each configured DTS."""

    def __init__(
        self,
        endpoints: dict[str, LocalEndpoint],
        interval: int,
        publish: Callable[[], None],
        *,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        client_factory: Callable[[str], LocalDtsClient] = LocalDtsClient,
    ) -> None:
        self.interval = interval
        self.endpoints = endpoints
        self.telemetry: dict[str, LocalSample] = {}
        self.settings: dict[str, LocalSample] = {}
        self._clock = clock
        self._wall_clock = wall_clock
        self._publish = publish
        self._client_factory = client_factory
        self._tasks: list[asyncio.Task] = []
        self._expiry: dict[tuple[str, str], asyncio.TimerHandle] = {}

    def attach(self, stations: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Attach the latest samples to their verified station."""
        combined = dict(stations)
        for sid, endpoint in self.endpoints.items():
            if sid not in stations:
                continue
            station = stations[sid].copy()
            if self._matches_station(station, endpoint):
                station["local_telemetry"] = self.telemetry.get(sid)
                station["local_settings"] = self.settings.get(sid)
            else:
                station.pop("local_telemetry", None)
                station.pop("local_settings", None)
            combined[sid] = station
        return combined

    @staticmethod
    def _matches_station(station: dict[str, Any], endpoint: LocalEndpoint) -> bool:
        """Only use local totals while the cloud inventory still matches."""
        devices = station.get("devices") or {}
        inverters = devices.get("inverters") or []
        return (
            devices.get("microinverters_confirmed_absent") is True
            and not devices.get("microinverters")
            and len(inverters) == 1
            and str(inverters[0].get("sn", "")).lower() == endpoint.inverter_sn
        )

    def start(self) -> None:
        if not self._tasks:
            self._tasks = [asyncio.create_task(self._run(sid, endpoint))
                           for sid, endpoint in self.endpoints.items()]

    async def stop(self) -> None:
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for timer in self._expiry.values():
            timer.cancel()
        self._expiry.clear()

    def _accept(self, sid: str, kind: str, sample: LocalSample) -> None:
        cache = self.telemetry if kind == "telemetry" else self.settings
        cache[sid] = sample
        timer_key = (sid, kind)
        if timer := self._expiry.pop(timer_key, None):
            timer.cancel()

        def expired() -> None:
            self._expiry.pop(timer_key, None)
            self._publish()

        self._expiry[timer_key] = asyncio.get_running_loop().call_later(
            max(0, sample.expires_at - self._clock()), expired
        )
        self._publish()

    async def _run(self, sid: str, endpoint: LocalEndpoint) -> None:
        client = self._client_factory(endpoint.host)
        failures = 0
        next_settings = 0.0
        while True:
            started = self._clock()
            delay = self.interval
            try:
                reply = await client.read_telemetry(endpoint)
                now = self._clock()
                max_age = max(30, 2 * self.interval)
                age = self._wall_clock() - reply.timestamp
                previous = self.telemetry.get(sid)
                if -30 <= age < max_age and (
                    previous is None or reply.timestamp > previous.timestamp
                    or (reply.timestamp != previous.timestamp and not previous.current(now))
                ):
                    self._accept(sid, "telemetry", LocalSample(
                        reply.timestamp, now + max_age - max(age, 0), reply.values,
                    ))
                failures = 0
                if now >= next_settings:
                    next_settings = now + _SETTINGS_INTERVAL
                    try:
                        values = await client.read_settings(endpoint)
                    except (TimeoutError, EOFError, OSError, ValueError) as err:
                        _LOGGER.debug("DTS settings read failed: %s", type(err).__name__)
                    else:
                        self._accept(sid, "settings", LocalSample(
                            int(self._wall_clock()), self._clock() + 2 * _SETTINGS_INTERVAL, values
                        ))
            except (TimeoutError, EOFError, OSError, ValueError) as err:
                failures += 1
                delay = max(self.interval, min(_MAX_BACKOFF, self.interval * 2 ** min(failures - 1, 4)))
                _LOGGER.debug("DTS telemetry read failed: %s", type(err).__name__)
            await asyncio.sleep(max(0, started + delay - self._clock()))
