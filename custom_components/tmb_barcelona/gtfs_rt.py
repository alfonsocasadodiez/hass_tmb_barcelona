"""A small GTFS-Realtime reader: trip updates and vehicle positions.

GTFS-Realtime is protobuf. Only a handful of fields are needed, so they are decoded
here directly rather than through gtfs-realtime-bindings, whose builds are tied to
one protobuf major version (Home Assistant pins protobuf, and the pins change).
Field numbers are from https://gtfs.org/documentation/realtime/proto/.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
import struct

# TripDescriptor.schedule_relationship
TRIP_CANCELED = 3
TRIP_DELETED = 7
# StopTimeUpdate.schedule_relationship
STOP_SKIPPED = 1
STOP_NO_DATA = 2


class FeedError(ValueError):
    """The bytes are not a GTFS-Realtime feed."""


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        if pos >= len(buf):
            raise FeedError("truncated varint")
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise FeedError("varint too long")


def _fields(buf: bytes) -> Iterator[tuple[int, int, int | bytes]]:
    """(field number, wire type, value) for each field of one message."""
    pos, end = 0, len(buf)
    while pos < end:
        key, pos = _varint(buf, pos)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, pos = _varint(buf, pos)
        elif wire == 1:
            value, pos = int.from_bytes(buf[pos : pos + 8], "little"), pos + 8
        elif wire == 2:
            size, pos = _varint(buf, pos)
            value, pos = buf[pos : pos + size], pos + size
        elif wire == 5:
            value, pos = int.from_bytes(buf[pos : pos + 4], "little"), pos + 4
        else:
            raise FeedError(f"unsupported wire type {wire}")
        if pos > end:
            raise FeedError("truncated field")
        yield number, wire, value


def _signed(value: int) -> int:
    """int32/int64 fields: negative numbers arrive as 64-bit two's complement."""
    return value - (1 << 64) if value >= 1 << 63 else value


def _float(value: int) -> float:
    return struct.unpack("<f", value.to_bytes(4, "little"))[0]


def _text(value: int | bytes) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


@dataclass(slots=True)
class StopUpdate:
    """Realtime for one stop of a trip: an absolute time, or a delay, or skipped."""

    stop_id: str | None = None
    sequence: int | None = None
    time: int | None = None  # epoch seconds
    delay: int | None = None  # seconds
    skipped: bool = False


@dataclass(slots=True)
class TripUpdate:
    trip_id: str
    start_date: str | None = None  # YYYYMMDD
    route_id: str | None = None
    canceled: bool = False
    vehicle: str | None = None
    delay: int | None = None  # trip-level delay, used when no stop says otherwise
    stops: list[StopUpdate] = field(default_factory=list)


@dataclass(slots=True)
class VehiclePosition:
    trip_id: str
    latitude: float
    longitude: float
    vehicle: str | None = None
    stop_id: str | None = None
    timestamp: int | None = None


def _trip_descriptor(buf: bytes) -> tuple[str, str | None, str | None, int]:
    trip_id, start_date, route_id, relationship = "", None, None, 0
    for number, _, value in _fields(buf):
        if number == 1:
            trip_id = _text(value)
        elif number == 3:
            start_date = _text(value) or None
        elif number == 4:
            relationship = int(value)
        elif number == 5:
            route_id = _text(value) or None
    return trip_id, start_date, route_id, relationship


def _vehicle_descriptor(buf: bytes) -> str | None:
    """The label riders see if there is one, else the id."""
    vid = label = None
    for number, _, value in _fields(buf):
        if number == 1:
            vid = _text(value) or None
        elif number == 2:
            label = _text(value) or None
    return label or vid


def _stop_time_event(buf: bytes) -> tuple[int | None, int | None]:
    delay = time = None
    for number, _, value in _fields(buf):
        if number == 1:
            delay = _signed(int(value))
        elif number == 2:
            time = _signed(int(value)) or None
    return time, delay


def _stop_time_update(buf: bytes) -> StopUpdate:
    update = StopUpdate()
    arrival = departure = (None, None)
    for number, _, value in _fields(buf):
        if number == 1:
            update.sequence = int(value)
        elif number == 2:
            arrival = _stop_time_event(value)
        elif number == 3:
            departure = _stop_time_event(value)
        elif number == 4:
            update.stop_id = _text(value) or None
        elif number == 5:
            update.skipped = int(value) == STOP_SKIPPED
            if int(value) == STOP_NO_DATA:
                return update
    # Riders care when the vehicle arrives; a departure stands in when that's all there is.
    update.time = arrival[0] or departure[0]
    update.delay = arrival[1] if arrival[1] is not None else departure[1]
    return update


def _trip_update(buf: bytes) -> TripUpdate | None:
    update: TripUpdate | None = None
    stops: list[StopUpdate] = []
    vehicle = delay = None
    for number, _, value in _fields(buf):
        if number == 1:
            trip_id, start_date, route_id, relationship = _trip_descriptor(value)
            update = TripUpdate(trip_id, start_date, route_id, relationship in (TRIP_CANCELED, TRIP_DELETED))
        elif number == 2:
            stops.append(_stop_time_update(value))
        elif number == 3:
            vehicle = _vehicle_descriptor(value)
        elif number == 5:
            delay = _signed(int(value))
    if update is None or not update.trip_id:
        return None
    update.stops, update.vehicle, update.delay = stops, vehicle, delay
    return update


def _vehicle_position(buf: bytes) -> VehiclePosition | None:
    trip_id = vehicle = stop_id = None
    lat = lon = None
    timestamp = None
    for number, _, value in _fields(buf):
        if number == 1:
            trip_id = _trip_descriptor(value)[0]
        elif number == 2:
            for n, _, v in _fields(value):
                if n == 1:
                    lat = _float(int(v))
                elif n == 2:
                    lon = _float(int(v))
        elif number == 5:
            timestamp = int(value)
        elif number == 7:
            stop_id = _text(value) or None
        elif number == 8:
            vehicle = _vehicle_descriptor(value)
    if not trip_id or lat is None or lon is None or (lat == 0 and lon == 0):
        return None
    return VehiclePosition(trip_id, lat, lon, vehicle, stop_id, timestamp)


def _entities(data: bytes) -> Iterator[tuple[int, bytes]]:
    """(kind, message) per feed entity: kind 3 is a trip update, 4 a vehicle position."""
    for number, wire, value in _fields(data):
        if number != 2 or wire != 2:
            continue
        deleted = False
        found: list[tuple[int, bytes]] = []
        for n, _, v in _fields(value):
            if n == 2:
                deleted = bool(v)
            elif n in (3, 4):
                found.append((n, v))
        if not deleted:
            yield from found


def parse_trip_updates(data: bytes) -> list[TripUpdate]:
    try:
        return [u for kind, msg in _entities(data) if kind == 3 and (u := _trip_update(msg))]
    except (IndexError, struct.error) as err:
        raise FeedError(str(err)) from err


def parse_vehicle_positions(data: bytes) -> list[VehiclePosition]:
    try:
        return [p for kind, msg in _entities(data) if kind == 4 and (p := _vehicle_position(msg))]
    except (IndexError, struct.error) as err:
        raise FeedError(str(err)) from err
