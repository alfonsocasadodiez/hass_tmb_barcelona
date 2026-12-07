"""Static GTFS timetables (AMB, FGC, Rodalies, TRAM), with realtime laid over them.

No Home Assistant imports, so it can be tested on its own.

Facts about the feeds this module relies on (checked in December 2026):
- The realtime feeds list only trips that are under way or about to set off, with
  absolute times for the stops still ahead. A stop near the start of a line would
  only see its next vehicle once it leaves the depot, so arrivals come from the
  timetable and realtime replaces the times of the trips it covers.
- Stops a trip has already passed drop out of its realtime update.
- AMB stop codes are six digits; stops shared with TMB use TMB's code zero-padded
  ("001209" is TMB stop 1209). A few realtime trips are missing from the static
  feed; their route is the trip_id's first part ("307.53.2.1.17").
- Renfe's realtime times can be a day off while their delay is right, so a delay
  that disagrees with the time wins. Its updates name only the train's next stop.
- FGC, Rodalies and TRAM have no direction_id (see GtfsStatic._fill_trip_gaps).
  FGC's realtime uses platforms ("PC1"), which belong to a station ("PC").
- Renfe publishes every Cercanías network in Spain in one feed; Rodalies de Catalunya
  is the routes whose id starts with 51.
"""

from __future__ import annotations

from array import array
from bisect import bisect_left, bisect_right
from collections import Counter
import csv
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import io
import zipfile
from zoneinfo import ZoneInfo

from .api import Arrival, RoutePath, StopPoint, _color, path_to_stop
from .gtfs_rt import TripUpdate, VehiclePosition

DEFAULT_TZ = "Europe/Madrid"
# A realtime trip dated one day off is trusted only this close to the timetable.
MAX_LENIENT_GAP_S = 2 * 3600


@dataclass(frozen=True, slots=True)
class Route:
    id: str
    name: str  # route_short_name ("S1", "N13"), or the long name if there's none
    long_name: str | None
    color: str | None  # "#RRGGBB"
    type: int  # GTFS route_type: 0 tram, 1 metro, 2 rail, 3 bus, 7 funicular


@dataclass(frozen=True, slots=True)
class Stop:
    id: str
    name: str
    lat: float
    lon: float
    parent: str | None  # the station a platform belongs to


@dataclass(slots=True)
class Trip:
    id: str
    route_id: str
    service_id: str
    headsign: str | None
    direction: int | None  # 0 or 1
    shape_id: str | None


@dataclass(slots=True)
class Call:
    """A trip stopping at a stop on one service day, as the timetable has it."""

    trip: Trip
    stop_id: str
    sequence: int
    service_date: date
    scheduled: int  # epoch seconds


def _rows(zf: zipfile.ZipFile, name: str) -> Iterator[dict[str, str]]:
    if name not in zf.namelist():
        return
    with zf.open(name) as raw:
        reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
        header = [h.strip() for h in next(reader, [])]
        for row in reader:
            yield dict(zip(header, (v.strip() for v in row)))


def _secs(value: str) -> int | None:
    """'25:10:00' -> seconds after the service day's start (times can pass 24:00)."""
    try:
        h, m, s = value.split(":")
        return int(h) * 3600 + int(m) * 60 + int(s)
    except ValueError:
        return None


def _date(value: str) -> date | None:
    try:
        return datetime.strptime(value, "%Y%m%d").date()
    except ValueError:
        return None


def _direction_id(row: dict[str, str]) -> int | None:
    value = row.get("direction_id")
    return int(value) if value in ("0", "1") else None


class GtfsStatic:
    """Static GTFS, read once from one or more zips (TRAM publishes two networks).

    With several zips, trip, route, service and shape ids get a "<n>:" prefix so they
    can't collide; stop ids are kept as published.

    Every call of every trip is kept, per stop and sorted by time, in compact arrays
    (AMB: ~950k calls, under 30 MB while loading and well under that after).
    """

    def __init__(self, paths: str | list[str]) -> None:
        self.paths = [paths] if isinstance(paths, str) else list(paths)
        self.tz = ZoneInfo(DEFAULT_TZ)
        self.routes: dict[str, Route] = {}
        self.stops: dict[str, Stop] = {}
        self.children: dict[str, list[str]] = {}
        self.codes: dict[str, str] = {}  # public stop_code -> stop_id, where they differ
        self.trips: list[Trip] = []
        self.trip_index: dict[str, int] = {}
        self.calendar: dict[str, tuple[tuple[bool, ...], date, date]] = {}
        self.exceptions: dict[date, dict[str, bool]] = {}
        raw_calls: dict[str, tuple[array, array, array]] = {}
        self._ends: list[tuple[str, str]] = []  # per trip: (first stop, last stop)
        days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
        for n, path in enumerate(self.paths):
            p = f"{n}:" if len(self.paths) > 1 else ""
            with zipfile.ZipFile(path) as zf:
                if tz := next((r.get("agency_timezone") for r in _rows(zf, "agency.txt")), None):
                    self.tz = ZoneInfo(tz)
                for r in _rows(zf, "routes.txt"):
                    name = r.get("route_short_name") or r.get("route_long_name") or r["route_id"]
                    try:
                        rtype = int(r.get("route_type") or 3)
                    except ValueError:
                        rtype = 3
                    long_name = " ".join((r.get("route_long_name") or "").split()) or None
                    rid = p + r["route_id"]
                    self.routes[rid] = Route(rid, name, long_name, _color(r.get("route_color")), rtype)
                for r in _rows(zf, "stops.txt"):
                    try:
                        lat, lon = float(r["stop_lat"]), float(r["stop_lon"])
                    except (KeyError, ValueError):
                        continue
                    parent = r.get("parent_station") or None
                    self.stops[r["stop_id"]] = Stop(r["stop_id"], r.get("stop_name") or r["stop_id"], lat, lon, parent)
                    if parent:
                        self.children.setdefault(parent, []).append(r["stop_id"])
                    if (code := r.get("stop_code")) and code != r["stop_id"] and not parent:
                        self.codes.setdefault(code, r["stop_id"])
                for r in _rows(zf, "trips.txt"):
                    rid = p + r.get("route_id", "")
                    if rid not in self.routes:
                        continue
                    tid = p + r["trip_id"]
                    self.trip_index[tid] = len(self.trips)
                    self.trips.append(
                        Trip(
                            tid,
                            rid,
                            p + r.get("service_id", ""),
                            r.get("trip_headsign") or None,
                            _direction_id(r),
                            (p + r["shape_id"]) if r.get("shape_id") else None,
                        )
                    )
                for r in _rows(zf, "calendar.txt"):
                    start, end = _date(r.get("start_date", "")), _date(r.get("end_date", ""))
                    if start and end:
                        self.calendar[p + r["service_id"]] = (tuple(r.get(d) == "1" for d in days), start, end)
                for r in _rows(zf, "calendar_dates.txt"):
                    if (day := _date(r.get("date", ""))) and r.get("exception_type") in ("1", "2"):
                        self.exceptions.setdefault(day, {})[p + r["service_id"]] = r["exception_type"] == "1"
                self._read_calls(zf, p, raw_calls)
        self._calls = self._sort_calls(raw_calls)
        self._fill_trip_gaps()
        self._services: dict[date, frozenset[str]] = {}

    def _read_calls(self, zf: zipfile.ZipFile, prefix: str, calls: dict[str, tuple[array, array, array]]) -> None:
        """Per stop: (trip indexes, seconds into the service day, stop sequences)."""
        missing = len(self.trips) - len(self._ends)
        if missing > 0:
            self.last_sequence = getattr(self, "last_sequence", array("i")) + array("i", [-1]) * missing
            self._first_sequence = getattr(self, "_first_sequence", array("i")) + array("i", [1 << 30]) * missing
            self._ends += [("", "")] * missing
        last, first, ends = self.last_sequence, self._first_sequence, self._ends
        with zf.open("stop_times.txt") as raw:
            reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
            header = [h.strip() for h in next(reader)]
            ti, ai, di, si = (header.index(c) for c in ("trip_id", "arrival_time", "departure_time", "stop_id"))
            qi = header.index("stop_sequence")
            index = self.trip_index
            for row in reader:
                trip = index.get(prefix + row[ti].strip())
                secs = _secs(row[ai].strip() or row[di].strip())
                if trip is None or secs is None:
                    continue
                stop = row[si].strip()
                entry = calls.get(stop)
                if entry is None:
                    entry = calls[stop] = (array("i"), array("i"), array("i"))
                seq = int(row[qi] or 0)
                entry[0].append(trip)
                entry[1].append(secs)
                entry[2].append(seq)
                if seq > last[trip]:
                    last[trip] = seq
                    ends[trip] = (ends[trip][0], stop)
                if seq < first[trip]:
                    first[trip] = seq
                    ends[trip] = (stop, ends[trip][1])

    @staticmethod
    def _sort_calls(calls: dict[str, tuple[array, array, array]]) -> dict[str, tuple[array, array, array]]:
        for stop, (trips, secs, seqs) in calls.items():
            order = sorted(range(len(secs)), key=secs.__getitem__)
            calls[stop] = (
                array("i", (trips[i] for i in order)),
                array("i", (secs[i] for i in order)),
                array("i", (seqs[i] for i in order)),
            )
        return calls

    def _fill_trip_gaps(self) -> None:
        """Headsigns and directions for feeds that leave them out.

        A trip with no headsign is signed with its last stop. Without direction_id, a
        trip runs in direction 0 if it heads the same way as the line's longest trip
        (first stop to last stop), and 1 otherwise: that holds for FGC, Rodalies and
        TRAM, whose branches and short runs all lie along one corridor.
        """
        reference: dict[str, tuple[int, tuple[float, float], tuple[float, float]]] = {}
        for i, trip in enumerate(self.trips):
            first, last = self._ends[i]
            if trip.headsign is None and last in self.stops:
                trip.headsign = self.stops[last].name
            if trip.direction is None and first in self.stops and last in self.stops:
                line = self.routes[trip.route_id].name
                a, b = self.stops[first], self.stops[last]
                span = self.last_sequence[i] - self._first_sequence[i]
                if line not in reference or span > reference[line][0]:
                    reference[line] = (span, (a.lat, a.lon), (b.lat, b.lon))
        for i, trip in enumerate(self.trips):
            first, last = self._ends[i]
            if trip.direction is not None or first not in self.stops or last not in self.stops:
                continue
            ref = reference.get(self.routes[trip.route_id].name)
            if ref is None:
                continue
            (alat, alon), (blat, blon) = ref[1], ref[2]
            a, b = self.stops[first], self.stops[last]
            dot = (b.lat - a.lat) * (blat - alat) + (b.lon - a.lon) * (blon - alon)
            trip.direction = 0 if dot >= 0 else 1
        del self._ends, self._first_sequence

    def resolve(self, code: str) -> str | None:
        """The stop id for what someone typed: an id, a public stop code, or an AMB code without its zeros."""
        code = code.strip()
        for candidate in (code, code.upper(), self.codes.get(code), code.zfill(6) if code.isdigit() else None):
            if candidate and candidate in self.stops and (candidate in self._calls or candidate in self.children):
                return self.station(candidate)
        return None

    # ── stops ─────────────────────────────────────────────────────────────────

    def platforms(self, stop_id: str) -> list[str]:
        """The stop itself, or a station's platforms."""
        return [stop_id, *self.children.get(stop_id, [])]

    def station(self, stop_id: str) -> str:
        stop = self.stops.get(stop_id)
        return stop.parent if stop and stop.parent in self.stops else stop_id

    def _boarding(self, stop_id: str) -> Iterator[int]:
        """Indexes of the trips one can board at a stop (not the ones that end there), with repeats."""
        trips, _, seqs = self._calls.get(stop_id, ((), (), ()))
        last = self.last_sequence
        for t, q in zip(trips, seqs, strict=True):
            if q != last[t]:
                yield t

    def stop_index(self) -> list[StopPoint]:
        """Stops (or stations, where platforms are grouped) that have service, with lines and headsigns."""
        points: dict[str, StopPoint] = {}
        for stop_id in self._calls:
            station_id = self.station(stop_id)
            if (station := self.stops.get(station_id)) is None:
                continue
            point = points.setdefault(station_id, StopPoint(station_id, station.name, station.lat, station.lon))
            for trip_index in set(self._boarding(stop_id)):
                trip = self.trips[trip_index]
                dests = point.lines.setdefault(self.routes[trip.route_id].name, set())
                if trip.headsign:
                    dests.add(trip.headsign)
        return [p for p in points.values() if p.lines]

    def lines_at(self, stop_id: str) -> dict[str, Route]:
        """Every line that calls at the stop (or at the station's platforms), by name."""
        out: dict[str, Route] = {}
        for platform in self.platforms(stop_id):
            for trip_index in set(self._boarding(platform)):
                route = self.routes[self.trips[trip_index].route_id]
                out[route.name] = route
        return out

    def headsigns_at(self, stop_id: str) -> dict[tuple[str, int | None], str]:
        """The most common headsign per (line name, direction) at a stop."""
        counts: dict[tuple[str, int | None], Counter[str]] = {}
        for platform in self.platforms(stop_id):
            for trip_index in self._boarding(platform):
                trip = self.trips[trip_index]
                if trip.headsign:
                    key = (self.routes[trip.route_id].name, trip.direction)
                    counts.setdefault(key, Counter())[trip.headsign] += 1
        return {key: c.most_common(1)[0][0] for key, c in counts.items()}

    # ── timetable ─────────────────────────────────────────────────────────────

    def services_on(self, day: date) -> frozenset[str]:
        if (cached := self._services.get(day)) is not None:
            return cached
        active = {
            sid
            for sid, (weekdays, start, end) in self.calendar.items()
            if start <= day <= end and weekdays[day.weekday()]
        }
        for sid, added in self.exceptions.get(day, {}).items():
            (active.add if added else active.discard)(sid)
        if len(self._services) > 8:
            self._services.clear()
        result = self._services[day] = frozenset(active)
        return result

    def day_start(self, day: date) -> int:
        """Epoch seconds that GTFS times on `day` count from: noon minus 12 h, local time."""
        return int(datetime.combine(day, time(12), self.tz).timestamp()) - 43_200

    def calls(self, stop_ids: Iterable[str], start: int, end: int) -> list[Call]:
        """Timetabled calls at any of the stops between two epoch times, soonest first.

        A trip's last stop is left out: nobody boards a vehicle that ends there.
        """
        today = datetime.fromtimestamp(start, self.tz).date()
        out: list[Call] = []
        for day in (today - timedelta(days=1), today, today + timedelta(days=1)):
            base = self.day_start(day)
            if base > end:
                continue
            services = self.services_on(day)
            if not services:
                continue
            for stop_id in stop_ids:
                if (entry := self._calls.get(stop_id)) is None:
                    continue
                trips, secs, seqs = entry
                last = self.last_sequence
                for i in range(bisect_left(secs, start - base), bisect_right(secs, end - base)):
                    trip = self.trips[trips[i]]
                    if trip.service_id in services and seqs[i] != last[trips[i]]:
                        out.append(Call(trip, stop_id, seqs[i], day, base + secs[i]))
        out.sort(key=lambda c: c.scheduled)
        return out

    def call_of(self, trip: Trip, stop_id: str) -> tuple[int, int] | None:
        """(seconds into the service day, sequence) of a trip's call at a stop."""
        if (entry := self._calls.get(stop_id)) is None:
            return None
        index = self.trip_index.get(trip.id)
        trips, secs, seqs = entry
        try:
            i = trips.index(index)  # type: ignore[arg-type]
        except ValueError:
            return None
        return secs[i], seqs[i]

    # ── geometry ──────────────────────────────────────────────────────────────

    def shapes(self, shape_ids: set[str]) -> dict[str, list[tuple[float, float]]]:
        """Points of the given shapes, in order (read from the zip on demand)."""
        raw: dict[str, list[tuple[int, float, float]]] = {s: [] for s in shape_ids}
        for n, path in enumerate(self.paths):
            p = f"{n}:" if len(self.paths) > 1 else ""
            with zipfile.ZipFile(path) as zf:
                for r in _rows(zf, "shapes.txt"):
                    if (points := raw.get(p + r.get("shape_id", ""))) is not None:
                        try:
                            points.append(
                                (int(r["shape_pt_sequence"]), float(r["shape_pt_lat"]), float(r["shape_pt_lon"]))
                            )
                        except (KeyError, ValueError):
                            continue
        return {s: [(lat, lon) for _, lat, lon in sorted(p)] for s, p in raw.items() if len(p) >= 2}

    def routes_to_stop(self, stop_id: str, per_direction: bool) -> dict[str, dict[int, RoutePath]]:
        """Per sensor key and direction: the line's most used shape, with the stop marked on it."""
        usage: dict[tuple[str, int], Counter[str]] = {}
        stops: dict[tuple[str, int], tuple[float, float]] = {}
        for platform in self.platforms(stop_id):
            if (stop := self.stops.get(platform)) is None:
                continue
            for trip_index in self._boarding(platform):
                trip = self.trips[trip_index]
                if not trip.shape_id:
                    continue
                direction = (trip.direction or 0) + 1  # 1 or 2, like TMB's
                key = (sensor_key(self.routes[trip.route_id].name, trip.direction, per_direction), direction)
                usage.setdefault(key, Counter())[trip.shape_id] += 1
                stops.setdefault(key, (stop.lat, stop.lon))
        shapes = self.shapes({c.most_common(1)[0][0] for c in usage.values()})
        out: dict[str, dict[int, RoutePath]] = {}
        for (key, direction), counter in usage.items():
            shape = shapes.get(counter.most_common(1)[0][0])
            if shape and (path := path_to_stop([shape], stops[(key, direction)], direction)):
                out.setdefault(key, {})[direction] = path
        return out


def filter_feed(src: str, dst: str, route_prefix: str) -> None:
    """Copy a GTFS zip keeping only routes whose id starts with `route_prefix`, and what they use.

    Renfe publishes every Cercanías network in Spain in one feed (275 MB of stop times);
    Rodalies de Catalunya is "núcleo" 51. Trimming it once after each download keeps
    Home Assistant's start-up quick.
    """
    keep: dict[str, set[str]] = {"route_id": set(), "trip_id": set(), "service_id": set(), "shape_id": set(), "stop_id": set()}

    def copy(zin: zipfile.ZipFile, zout: zipfile.ZipFile, name: str, column: str | None, collect: tuple[str, ...] = ()) -> None:
        if name not in zin.namelist():
            return
        with zin.open(name) as raw, zout.open(name, "w") as out_raw:
            reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
            out = io.TextIOWrapper(out_raw, encoding="utf-8", newline="")
            writer = csv.writer(out, lineterminator="\n")
            header = [h.strip() for h in next(reader, [])]
            writer.writerow(header)
            col = header.index(column) if column in header else None
            wanted = [(header.index(c), keep[c]) for c in collect if c in header]
            for row in reader:
                row = [v.strip() for v in row]
                if col is not None:
                    if name == "routes.txt":
                        if not row[col].startswith(route_prefix):
                            continue
                    elif row[col] not in keep[column]:  # type: ignore[index]
                        continue
                for i, bucket in wanted:
                    if row[i]:
                        bucket.add(row[i])
                writer.writerow(row)
            out.flush()
            out.detach()

    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        copy(zin, zout, "agency.txt", None)
        copy(zin, zout, "routes.txt", "route_id", ("route_id",))
        copy(zin, zout, "trips.txt", "route_id", ("trip_id", "service_id", "shape_id"))
        copy(zin, zout, "stop_times.txt", "trip_id", ("stop_id",))
        copy(zin, zout, "calendar.txt", "service_id")
        copy(zin, zout, "calendar_dates.txt", "service_id")
        copy(zin, zout, "shapes.txt", "shape_id")
        # Stations whose platforms are used stay too.
        with zin.open("stops.txt") as raw:
            reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
            for r in reader:
                r = {k.strip(): (v or "").strip() for k, v in r.items() if k}
                if r.get("stop_id") in keep["stop_id"] and r.get("parent_station"):
                    keep["stop_id"].add(r["parent_station"])
        copy(zin, zout, "stops.txt", "stop_id")


def sensor_key(line: str, direction: int | None, per_direction: bool) -> str:
    """'S1_1' / 'S1_2' (one sensor per direction, as for the metro) or 'N13'."""
    return f"{line}_{(direction or 0) + 1}" if per_direction else line


@dataclass
class Realtime:
    """One poll of a system's realtime feeds."""

    trips: dict[str, TripUpdate] = field(default_factory=dict)
    positions: dict[str, VehiclePosition] = field(default_factory=dict)
    fetched: float = 0.0


def arrivals(
    static: GtfsStatic,
    realtime: Realtime | None,
    stop_id: str,
    now: float,
    per_direction: bool,
    horizon_s: int = 2 * 3600,
    look_back_s: int = 30 * 60,
) -> dict[str, list[Arrival]]:
    """Upcoming arrivals at a stop (or a station's platforms) per sensor key, soonest first.

    The timetable says which trips call here; realtime moves, cancels or drops them
    (a trip whose update starts past this stop has already been). Calls up to
    `look_back_s` old are looked at too, since a late vehicle is still to come.
    """
    platforms = set(static.platforms(stop_id))
    rt_trips = realtime.trips if realtime else {}
    positions = realtime.positions if realtime else {}
    out: dict[str, list[Arrival]] = {}
    seen: set[str] = set()

    def add(trip: Trip | None, route: Route, ts: int, is_rt: bool, update: TripUpdate | None, headsign: str | None) -> None:
        if ts < now - 30:
            return
        vehicle_pos = positions.get(update.trip_id if update else trip.id if trip else "")
        out.setdefault(sensor_key(route.name, trip.direction if trip else None, per_direction), []).append(
            Arrival(
                timestamp_ms=ts * 1000,
                destination=headsign,
                vehicle=(update.vehicle if update else None) or (vehicle_pos.vehicle if vehicle_pos else None),
                direction=(trip.direction or 0) + 1 if trip and trip.direction is not None else None,
                realtime=is_rt,
                position=(vehicle_pos.latitude, vehicle_pos.longitude) if vehicle_pos else None,
            )
        )

    for call in static.calls(platforms, int(now) - look_back_s, int(now) + horizon_s):
        trip = call.trip
        if trip.id in seen:
            continue
        seen.add(trip.id)
        route = static.routes[trip.route_id]
        update = rt_trips.get(trip.id)
        # AMB dates trips after midnight by the calendar day, not by their service day,
        # so a start_date one day off is accepted if the times agree.
        lenient = False
        if update and update.start_date and update.start_date != call.service_date.strftime("%Y%m%d"):
            rt_day = _parse_day(update.start_date)
            if rt_day is None or abs((rt_day - call.service_date).days) > 1:
                update = None
            else:
                lenient = True
        if update is not None and update.canceled and not lenient:
            continue
        expected = _expected(static, update, call, platforms) if update is not None else call.scheduled
        if update is not None and lenient and (expected is None or abs(expected - call.scheduled) > MAX_LENIENT_GAP_S):
            update, expected = None, call.scheduled
        if update is None:
            add(trip, route, call.scheduled, False, None, trip.headsign)
        elif expected is not None:
            add(trip, route, expected, True, update, trip.headsign)

    # Realtime trips the timetable doesn't have (AMB has a few).
    for update in rt_trips.values():
        if update.trip_id in static.trip_index or update.canceled:
            continue
        route_id = update.route_id or update.trip_id.split(".", 1)[0]
        if (route := static.routes.get(route_id)) is None:
            continue
        here = next((s for s in update.stops if s.stop_id in platforms and s.time and not s.skipped), None)
        if here is None or here.time is None or here.time > now + horizon_s:
            continue
        last = update.stops[-1].stop_id if update.stops else None
        headsign = static.stops[last].name if last in static.stops else None
        add(None, route, here.time, True, update, headsign)

    for key in out:
        out[key].sort(key=lambda a: a.timestamp_ms)
    return out


def _parse_day(value: str) -> date | None:
    return _date(value)


def _expected(static: GtfsStatic, update: TripUpdate, call: Call, platforms: set[str]) -> int | None:
    """When the trip reaches our stop according to its realtime update; None if it won't (any more)."""
    before: tuple[int, int] | None = None  # (sequence, delay) of the closest update before us
    after = False
    for stop in update.stops:
        if stop.stop_id in platforms or (stop.stop_id is None and stop.sequence == call.sequence):
            if stop.skipped:
                return None
            if stop.delay is not None and (
                not stop.time or abs(stop.time - (call.scheduled + stop.delay)) > MAX_LENIENT_GAP_S
            ):
                # Renfe sends times a day off next to the right delay.
                return call.scheduled + stop.delay
            return stop.time or call.scheduled
        sequence = stop.sequence
        static_call = static.call_of(call.trip, stop.stop_id) if stop.stop_id else None
        if sequence is None:
            sequence = static_call[1] if static_call else None
        if sequence is None:
            continue
        if sequence > call.sequence:
            after = True
            continue
        delay = stop.delay
        if delay is None and stop.time and static_call:
            delay = stop.time - (static.day_start(call.service_date) + static_call[0])
        if delay is not None and (before is None or sequence > before[0]):
            before = (sequence, delay)
    if before is not None:
        return call.scheduled + before[1]
    if after:
        return None  # the update starts past our stop: the vehicle has been
    if update.delay is not None:
        return call.scheduled + update.delay
    return call.scheduled
