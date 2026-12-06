"""TMB Barcelona sensors: minutes until the next bus / train, per line (and direction for metro)."""

from __future__ import annotations

from datetime import UTC, datetime
import time
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import BUS_SPEED_MPS, Arrival, split_metro_key
from .const import (
    CONF_LINES,
    CONF_STOP_ID,
    CONF_STOP_NAME,
    CONF_TRANSPORT_TYPE,
    DOMAIN,
    TRANSPORT_BUS,
    TRANSPORT_METRO,
)
from .coordinator import TmbConfigEntry, TmbCoordinator

# An arrival this far in the past is treated as gone (matters for cached data).
PAST_TOLERANCE_MS = 30_000


def _unique_id(transport: str, stop_id: int, key: str) -> str:
    if transport == TRANSPORT_METRO:
        line, direction = split_metro_key(key)
        return f"{DOMAIN}_metro_{stop_id}_{line.lower()}_{direction}"
    return f"{DOMAIN}_bus_{stop_id}_{key.lower()}"


def _key_from_unique_id(transport: str, stop_id: int, unique_id: str) -> str | None:
    prefix = f"{DOMAIN}_{transport}_{stop_id}_"
    if not unique_id.startswith(prefix):
        return None
    rest = unique_id[len(prefix):]
    if transport == TRANSPORT_METRO:
        line, _, direction = rest.rpartition("_")
        return f"{line.upper()}_{direction}" if line and direction in ("1", "2") else None
    return rest.upper() or None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TmbConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    info = entry.runtime_data.info
    transport: str = entry.data.get(CONF_TRANSPORT_TYPE, TRANSPORT_BUS)
    stop_id = int(entry.data[CONF_STOP_ID])
    stop_name: str = entry.options.get(CONF_STOP_NAME) or (info.name if info else f"Stop {stop_id}")
    wanted = {line.upper() for line in entry.options.get(CONF_LINES, [])}

    def selected(key: str) -> bool:
        if not wanted:
            return True
        line = split_metro_key(key)[0] if transport == TRANSPORT_METRO else key
        return line in wanted

    registry = er.async_get(hass)
    registered: dict[str, str] = {}
    for reg_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        key = _key_from_unique_id(transport, stop_id, reg_entry.unique_id)
        if key is None:
            continue
        if selected(key):
            registered[key] = reg_entry.entity_id
        else:
            # The line was removed from the options: drop its entity.
            registry.async_remove(reg_entry.entity_id)

    # Every line that serves the stop gets a sensor, whether or not it is running
    # right now: static timetable data, what is live now, and what we had before.
    keys: set[str] = set(info.routes if info else ())
    keys |= set(coordinator.data or ())
    keys |= set(registered)
    if wanted and transport == TRANSPORT_BUS:
        keys |= wanted

    device = DeviceInfo(
        identifiers={(DOMAIN, f"{transport}_{stop_id}")},
        name=stop_name,
        manufacturer="TMB",
        model="Metro station" if transport == TRANSPORT_METRO else "Bus stop",
        entry_type=DeviceEntryType.SERVICE,
    )
    known: set[str] = set()

    def build(new_keys: set[str]) -> list[TmbArrivalSensor]:
        entities = []
        for key in sorted(k for k in new_keys - known if selected(k)):
            known.add(key)
            destination = info.routes.get(key) if info else None
            if transport == TRANSPORT_METRO and not destination:
                upcoming = (coordinator.data or {}).get(key) or []
                destination = upcoming[0].destination if upcoming else None
            entities.append(
                TmbArrivalSensor(coordinator, transport, stop_id, stop_name, key, destination, device)
            )
        return entities

    async_add_entities(build(keys))

    @callback
    def _add_new_lines() -> None:
        # Lines that only show up live (night buses, AMB-operated lines, a new
        # metro direction) get a sensor the first time they appear.
        if new := build(set(coordinator.data or ())):
            async_add_entities(new)

    entry.async_on_unload(coordinator.async_add_listener(_add_new_lines))


def _iso(arrival: Arrival) -> str:
    return datetime.fromtimestamp(arrival.timestamp_ms / 1000, UTC).isoformat()


class TmbArrivalSensor(CoordinatorEntity[TmbCoordinator], SensorEntity):
    """Minutes until the next vehicle. Unknown (with status no_service) when none is due."""

    # Lists that change every poll: useful live, useless (and bulky) in history.
    _unrecorded_attributes = frozenset({"arrivals", "arrival_times", "vehicles"})
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_suggested_display_precision = 0

    def __init__(
        self,
        coordinator: TmbCoordinator,
        transport: str,
        stop_id: int,
        stop_name: str,
        key: str,
        destination: str | None,
        device: DeviceInfo,
    ) -> None:
        super().__init__(coordinator)
        self._transport = transport
        self._stop_id = stop_id
        self._stop_name = stop_name
        self._key = key
        self._attr_unique_id = _unique_id(transport, stop_id, key)
        self._attr_device_info = device
        if transport == TRANSPORT_METRO:
            self._line, self._direction = split_metro_key(key)
            self._destination = destination
            self._attr_icon = "mdi:subway-variant"
            label = destination or f"direction {self._direction}"
            self._attr_name = f"{stop_name} {self._line} → {label}"
        else:
            self._line, self._direction = key, None
            self._destination = None
            self._attr_icon = "mdi:bus-clock"
            self._attr_name = f"{stop_name} {key}"

    def _upcoming(self) -> list[Arrival]:
        now_ms = time.time() * 1000
        return [
            a
            for a in (self.coordinator.data or {}).get(self._key, [])
            if a.timestamp_ms >= now_ms - PAST_TOLERANCE_MS
        ]

    def _vehicles(self, upcoming: list[Arrival]) -> list[dict[str, Any]]:
        """Approximate positions: TMB gives ETAs, not GPS, so buses are placed along the route."""
        routes = self.coordinator.routes.get(self._key) or {}
        now_ms = time.time() * 1000
        out = []
        for a in upcoming:
            route = routes.get(a.direction) if a.direction else next(iter(routes.values()), None)
            if route is None:
                continue
            lat, lon, metres = route.place((a.timestamp_ms - now_ms) / 1000, BUS_SPEED_MPS)
            out.append(
                {
                    "id": a.vehicle,
                    "latitude": round(lat, 6),
                    "longitude": round(lon, 6),
                    "metres_to_stop": round(metres),
                    "arrival_time": _iso(a),
                    "direction": route.direction,
                }
            )
        return out

    @staticmethod
    def _minutes(arrival: Arrival) -> int:
        return max(0, round((arrival.timestamp_ms - time.time() * 1000) / 60000))

    @property
    def native_value(self) -> int | None:
        upcoming = self._upcoming()
        return self._minutes(upcoming[0]) if upcoming else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        upcoming = self._upcoming()
        first = upcoming[0] if upcoming else None
        attrs: dict[str, Any] = {
            "line": self._line,
            "transport_mode": self._transport,
            "status": "ok" if first else "no_service",
            "next": self._minutes(upcoming[1]) if len(upcoming) > 1 else None,
            "arrivals": [self._minutes(a) for a in upcoming],
            "next_arrival": _iso(first) if first else None,
            # Absolute times let a dashboard count down between polls.
            "arrival_times": [_iso(a) for a in upcoming],
            "stale": self.coordinator.stale,
            "stop_name": self._stop_name,
        }
        info = self.coordinator.config_entry.runtime_data.info
        if info and (color := info.line_colors.get(self._line)):
            attrs["line_color"] = color
        if self._transport == TRANSPORT_METRO:
            attrs["station"] = self._stop_id
            attrs["direction"] = (first.destination if first else None) or self._destination
            if info and (status := info.line_status.get(self._line)):
                attrs["station_status"] = status
        else:
            attrs["stop"] = self._stop_id
            attrs["destination"] = first.destination if first else None
            if first and first.ramp_status:
                attrs["ramp_status"] = first.ramp_status
            attrs["vehicles"] = self._vehicles(upcoming)
        return attrs
