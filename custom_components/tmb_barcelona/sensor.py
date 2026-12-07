"""Sensors: minutes until the next bus, train or tram, per line (and direction, where lines have two)."""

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
    DIRECTIONAL_TRANSPORTS,
    DOMAIN,
    GTFS_TRANSPORTS,
    TRANSPORT_BUS,
    TRANSPORT_METRO,
)
from .coordinator import GtfsCoordinator, TmbConfigEntry, TmbCoordinator
from .transit import SYSTEMS

# An arrival this far in the past is treated as gone (matters for cached data).
PAST_TOLERANCE_MS = 30_000


def stop_id_of(transport: str, value: Any) -> int | str:
    """TMB codes are numbers; the open-data systems' are strings ("001209", "PC")."""
    return str(value) if transport in GTFS_TRANSPORTS else int(value)


def _unique_id(transport: str, stop_id: int | str, key: str) -> str:
    if transport in DIRECTIONAL_TRANSPORTS:
        line, direction = split_metro_key(key)
        return f"{DOMAIN}_{transport}_{stop_id}_{line.lower()}_{direction}"
    return f"{DOMAIN}_{transport}_{stop_id}_{key.lower()}"


def _key_from_unique_id(transport: str, stop_id: int | str, unique_id: str) -> str | None:
    prefix = f"{DOMAIN}_{transport}_{stop_id}_"
    if not unique_id.startswith(prefix):
        return None
    rest = unique_id[len(prefix):]
    if transport in DIRECTIONAL_TRANSPORTS:
        line, _, direction = rest.rpartition("_")
        return f"{line.upper()}_{direction}" if line and direction in ("1", "2") else None
    return rest.upper() or None


def _line_of(transport: str, key: str) -> str:
    return split_metro_key(key)[0] if transport in DIRECTIONAL_TRANSPORTS else key


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TmbConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    info = entry.runtime_data.info
    transport: str = entry.data.get(CONF_TRANSPORT_TYPE, TRANSPORT_BUS)
    stop_id = stop_id_of(transport, entry.data[CONF_STOP_ID])
    stop_name: str = entry.options.get(CONF_STOP_NAME) or (info.name if info else f"Stop {stop_id}")
    wanted = {line.upper() for line in entry.options.get(CONF_LINES, [])}

    def selected(key: str) -> bool:
        return not wanted or _line_of(transport, key).upper() in wanted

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
    if wanted and transport not in DIRECTIONAL_TRANSPORTS:
        keys |= wanted

    system = SYSTEMS.get(transport)
    if system:
        manufacturer, model = system.operator, system.stop_kind
    else:
        manufacturer, model = "TMB", "Metro station" if transport == TRANSPORT_METRO else "Bus stop"
    device = DeviceInfo(
        identifiers={(DOMAIN, f"{transport}_{stop_id}")},
        name=stop_name,
        manufacturer=manufacturer,
        model=model,
        entry_type=DeviceEntryType.SERVICE,
    )
    known: set[str] = set()

    def build(new_keys: set[str]) -> list[TmbArrivalSensor]:
        entities = []
        for key in sorted(k for k in new_keys - known if selected(k)):
            known.add(key)
            destination = info.routes.get(key) if info else None
            if transport in DIRECTIONAL_TRANSPORTS and not destination:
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


class TmbArrivalSensor(CoordinatorEntity[TmbCoordinator | GtfsCoordinator], SensorEntity):
    """Minutes until the next vehicle. Unknown (with status no_service) when none is due."""

    # Lists that change every poll: useful live, useless (and bulky) in history.
    _unrecorded_attributes = frozenset({"arrivals", "arrival_times", "vehicles", "realtime_arrivals"})
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_suggested_display_precision = 0

    def __init__(
        self,
        coordinator: TmbCoordinator | GtfsCoordinator,
        transport: str,
        stop_id: int | str,
        stop_name: str,
        key: str,
        destination: str | None,
        device: DeviceInfo,
    ) -> None:
        super().__init__(coordinator)
        self._transport = transport
        self._system = SYSTEMS.get(transport)
        self._stop_id = stop_id
        self._stop_name = stop_name
        self._key = key
        self._attr_unique_id = _unique_id(transport, stop_id, key)
        self._attr_device_info = device
        self._directional = transport in DIRECTIONAL_TRANSPORTS
        if self._directional:
            self._line, self._direction = split_metro_key(key)
            self._destination = destination
            label = destination or f"direction {self._direction}"
            self._attr_name = f"{stop_name} {self._line} → {label}"
        else:
            self._line, self._direction = key, None
            self._destination = None
            self._attr_name = f"{stop_name} {key}"
        if self._system:
            self._attr_icon = self._system.icon
        else:
            self._attr_icon = "mdi:subway-variant" if transport == TRANSPORT_METRO else "mdi:bus-clock"

    def _upcoming(self) -> list[Arrival]:
        now_ms = time.time() * 1000
        return [
            a
            for a in (self.coordinator.data or {}).get(self._key, [])
            if a.timestamp_ms >= now_ms - PAST_TOLERANCE_MS
        ]

    def _vehicles(self, upcoming: list[Arrival]) -> list[dict[str, Any]]:
        """Where the vehicles on their way are.

        FGC and Rodalies publish GPS positions. TMB and AMB only publish arrival times, so
        their buses are placed along the route (`estimated`). Timetable-only trips, which
        may not have left yet, aren't shown.
        """
        routes = self.coordinator.routes.get(self._key) or {}
        estimate = self._transport == TRANSPORT_BUS or bool(self._system and self._system.estimate_positions)
        now_ms = time.time() * 1000
        out = []
        for a in upcoming:
            route = routes.get(a.direction) if a.direction else next(iter(routes.values()), None)
            if a.position:
                lat, lon = a.position
                metres = route.metres_to_stop(lat, lon) if route else None
                estimated = False
            elif estimate and a.realtime and route is not None:
                lat, lon, metres = route.place((a.timestamp_ms - now_ms) / 1000, BUS_SPEED_MPS)
                estimated = True
            else:
                continue
            out.append(
                {
                    "id": a.vehicle,
                    "latitude": round(lat, 6),
                    "longitude": round(lon, 6),
                    "metres_to_stop": round(metres) if metres is not None else None,
                    "arrival_time": _iso(a),
                    "direction": route.direction if route else a.direction,
                    "estimated": estimated,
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
            "transport_mode": self._system.mode if self._system else self._transport,
            "operator": self._system.operator if self._system else "TMB",
            "status": "ok" if first else "no_service",
            "next": self._minutes(upcoming[1]) if len(upcoming) > 1 else None,
            "arrivals": [self._minutes(a) for a in upcoming],
            "next_arrival": _iso(first) if first else None,
            # Absolute times let a dashboard count down between polls.
            "arrival_times": [_iso(a) for a in upcoming],
            "stale": self.coordinator.stale,
            "stop_name": self._stop_name,
        }
        if self._system:
            # Per arrival: true if the time is live, false if it's the timetable's.
            attrs["realtime"] = first.realtime if first else None
            attrs["realtime_arrivals"] = [a.realtime for a in upcoming]
        info = self.coordinator.config_entry.runtime_data.info
        if info and (color := info.line_colors.get(self._line)):
            attrs["line_color"] = color
        if self._directional:
            attrs["station"] = self._stop_id
            attrs["direction"] = (first.destination if first else None) or self._destination
            if info and (status := info.line_status.get(self._line)):
                attrs["station_status"] = status
        else:
            attrs["stop"] = self._stop_id
            attrs["destination"] = first.destination if first else None
            if first and first.ramp_status:
                attrs["ramp_status"] = first.ramp_status
        if self._transport != TRANSPORT_METRO:
            attrs["vehicles"] = self._vehicles(upcoming)
        return attrs
