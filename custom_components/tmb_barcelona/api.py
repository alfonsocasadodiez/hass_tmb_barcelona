"""TMB API client and response parsing.

Kept free of Home Assistant imports so the parsing can be tested on its own.

Facts about the API this module relies on (checked against the live API):
- An unknown stop or station is not an error: iTransit answers 200 with an empty
  list, exactly like a valid stop with no service right now. Only the static
  Transit API can tell the two apart.
- Bad credentials answer 401 (the docs say 403); both are treated as auth errors.
- Metro: the last digit of ``codi_trajecte`` is the direction of travel (1 or 2).
  ``id_sentit`` is the platform side and disagrees with it at termini.
- Metro: stations on shared track (L9/L10) are listed under both outer lines, and
  each lists the trajectes of both lines, so trains must be de-duplicated.
- Metro static data: direction 1 runs towards DESTI_SERVEI, 2 towards ORIGEN_SERVEI.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field
import math
from typing import Any

import aiohttp

BASE_URL = "https://api.tmb.cat/v1"
TIMEOUT = aiohttp.ClientTimeout(total=15)


class TmbError(Exception):
    """Any failure talking to the TMB API."""


class TmbAuthError(TmbError):
    """The app_id / app_key were rejected."""


class TmbConnectionError(TmbError):
    """Network error, timeout, server error or unreadable body."""


@dataclass(frozen=True)
class Arrival:
    """One upcoming vehicle."""

    timestamp_ms: int
    destination: str | None
    vehicle: str | None = None
    ramp_status: str | None = None
    # Direction of travel (TMB bus: id_sentit 1 or 2; GTFS: direction 0 or 1), to place
    # the vehicle on the right route.
    direction: int | None = None
    # False when the time comes from the timetable (GTFS lines with no realtime for this trip).
    realtime: bool = True
    # Where the vehicle is, when the operator publishes it (FGC), as (lat, lon).
    position: tuple[float, float] | None = None


@dataclass
class StopInfo:
    """Static description of a bus stop or metro station.

    ``routes`` maps a route key to its destination (None for bus lines, which
    are not split by direction). Bus keys are line names ("H8"); metro keys are
    "<line>_<direction>" ("L1_1").
    """

    name: str
    routes: dict[str, str | None] = field(default_factory=dict)
    # Metro only: TMB's status per line at this station ("Operatiu", "Planificat"...).
    line_status: dict[str, str] = field(default_factory=dict)
    # TMB's official colour per line, as "#RRGGBB" (TMB-operated lines only).
    line_colors: dict[str, str] = field(default_factory=dict)
    # Bus only: CODI_LINIA per line name, needed for route geometry (TMB lines only).
    line_codes: dict[str, int] = field(default_factory=dict)


def metro_key(line: str, direction: int) -> str:
    return f"{line}_{direction}"


def split_metro_key(key: str) -> tuple[str, int]:
    line, _, direction = key.rpartition("_")
    return line, int(direction)


def parse_bus(data: Any) -> dict[str, list[Arrival]]:
    """Arrivals per line name, merged across trajectes and sorted by time."""
    out: dict[str, list[Arrival]] = {}
    for parada in _list(data, "parades"):
        for traj in _list(parada, "linies_trajectes"):
            line = str(traj.get("nom_linia") or traj.get("codi_linia") or "").upper()
            if not line:
                continue
            arrivals = out.setdefault(line, [])
            for bus in _list(traj, "propers_busos"):
                ts = bus.get("temps_arribada")
                if not isinstance(ts, int):
                    continue
                ramp = (bus.get("info_bus") or {}).get("accessibilitat", {}).get("estat_rampa")
                sentit = traj.get("id_sentit")
                arrivals.append(
                    Arrival(
                        ts,
                        traj.get("desti_trajecte"),
                        _str(bus.get("id_bus")),
                        ramp,
                        sentit if sentit in (1, 2) else None,
                    )
                )
    for arrivals in out.values():
        arrivals.sort(key=lambda a: a.timestamp_ms)
    return out


def parse_metro(data: Any) -> dict[str, list[Arrival]]:
    """Arrivals per "<line>_<direction>", merged across tracks and de-duplicated."""
    out: dict[str, list[Arrival]] = {}
    seen: set[tuple[str, str | None, int]] = set()
    for linia in _list(data, "linies"):
        for estacio in _list(linia, "estacions"):
            for traj in _list(estacio, "linies_trajectes"):
                line = str(traj.get("nom_linia") or linia.get("nom_linia") or "").upper()
                direction = _metro_direction(traj, estacio)
                if not line or direction is None:
                    continue
                key = metro_key(line, direction)
                arrivals = out.setdefault(key, [])
                for tren in _list(traj, "propers_trens"):
                    ts = tren.get("temps_arribada")
                    if not isinstance(ts, int):
                        continue
                    service = _str(tren.get("codi_servei"))
                    if (key, service, ts) in seen:
                        continue
                    seen.add((key, service, ts))
                    arrivals.append(Arrival(ts, traj.get("desti_trajecte"), service))
    for arrivals in out.values():
        arrivals.sort(key=lambda a: a.timestamp_ms)
    return out


def bus_stop_info(stop_features: Any, corresp_features: Any, stop_id: int) -> StopInfo | None:
    """Build StopInfo from /transit/parades and /transit/parades/{id}/corresp."""
    feats = _list(stop_features, "features")
    if not feats:
        return None
    name = feats[0].get("properties", {}).get("NOM_PARADA") or f"Stop {stop_id}"
    lines: dict[str, str | None] = {}
    colors: dict[str, str] = {}
    codes: dict[str, int] = {}
    for f in _list(corresp_features, "features"):
        p = f.get("properties", {})
        # corresp also lists connections at nearby elements (FGC, metro...).
        if p.get("CODI_ELEMENT_CORRESP") == stop_id and p.get("NOM_OPERADOR") == "TB":
            line = str(p.get("NOM_LINIA") or "").upper()
            if line:
                lines[line] = None
                if color := _color(p.get("COLOR_LINIA")):
                    colors[line] = color
                if isinstance(p.get("CODI_LINIA"), int):
                    codes[line] = p["CODI_LINIA"]
    return StopInfo(name=name, routes=lines, line_colors=colors, line_codes=codes)


def metro_station_info(features: Any) -> StopInfo | None:
    """Build StopInfo from /transit/linies/metro/estacions filtered by station."""
    feats = _list(features, "features")
    if not feats:
        return None
    first = feats[0].get("properties", {})
    name = first.get("NOM_ESTACIO") or f"Station {first.get('CODI_ESTACIO')}"
    routes: dict[str, str | None] = {}
    line_status: dict[str, str] = {}
    colors: dict[str, str] = {}
    for f in feats:
        p = f.get("properties", {})
        line = str(p.get("NOM_LINIA") or "").upper()
        if line and p.get("NOM_TIPUS_ESTAT"):
            line_status[line] = p["NOM_TIPUS_ESTAT"]
        if line and (color := _color(p.get("COLOR_LINIA"))):
            colors[line] = color
        for direction, dest in ((1, p.get("DESTI_SERVEI")), (2, p.get("ORIGEN_SERVEI"))):
            # At a terminus one direction ends here: nothing departs that way.
            if line and dest and dest != name:
                routes[metro_key(line, direction)] = dest
    return StopInfo(name=name, routes=routes, line_status=line_status, line_colors=colors)


class TmbClient:
    """Thin async client. Never puts the request URL (it holds app_key) in errors."""

    def __init__(self, session: aiohttp.ClientSession, app_id: str, app_key: str) -> None:
        self._session = session
        self._auth = {"app_id": app_id, "app_key": app_key}

    async def _get(self, path: str, **params: Any) -> Any:
        try:
            async with self._session.get(
                f"{BASE_URL}/{path}", params={**params, **self._auth}, timeout=TIMEOUT
            ) as resp:
                if resp.status in (401, 403):
                    raise TmbAuthError(f"TMB rejected the credentials (HTTP {resp.status})")
                if resp.status >= 400:
                    raise TmbConnectionError(f"TMB {path.split('/')[0]} API HTTP {resp.status}")
                return await resp.json(content_type=None)
        except TmbError:
            raise
        except TimeoutError as err:
            raise TmbConnectionError(f"TMB API timed out ({path.split('/')[0]})") from err
        except aiohttp.ClientResponseError as err:
            raise TmbConnectionError(f"TMB API HTTP {err.status}") from err
        except (aiohttp.ClientError, ValueError) as err:
            raise TmbConnectionError(f"TMB API error: {type(err).__name__}") from err

    async def validate(self) -> None:
        """Raise TmbAuthError / TmbConnectionError if the credentials don't work."""
        await self._get("itransit/bus/parades/108")

    async def stop_info(self, transport: str, stop_id: int) -> StopInfo | None:
        """Static info for a stop or station; None if it doesn't exist."""
        if transport == "metro":
            return metro_station_info(
                await self._get("transit/linies/metro/estacions", filter=f"CODI_ESTACIO={stop_id}")
            )
        stop = await self._get("transit/parades", filter=f"CODI_PARADA={stop_id}")
        if not _list(stop, "features"):
            return None
        return bus_stop_info(stop, await self._get(f"transit/parades/{stop_id}/corresp"), stop_id)

    async def stop_index(self, transport: str) -> list[StopPoint]:
        """Every bus stop or metro station, with position and lines (for the stop picker).

        Asks only for the fields it uses: the full bus list is ~5 MB, this is ~1.4 MB.
        """
        if transport == "metro":
            data = await self._get(
                "transit/linies/metro/estacions",
                propertyName="CODI_ESTACIO,NOM_ESTACIO,NOM_LINIA,GEOMETRY",
            )
            return metro_station_index(data)
        data = await self._get(
            "transit/linies/bus/parades",
            propertyName="CODI_PARADA,NOM_PARADA,NOM_LINIA,DESTI_SENTIT,GEOMETRY",
        )
        return bus_stop_index(data)

    async def bus_routes(self, line_code: int, stop_id: int) -> dict[int, RoutePath]:
        """Route geometry of a bus line up to this stop, per direction."""
        recs = await self._get(f"transit/linies/bus/{line_code}/recs")
        stops = await self._get(f"transit/linies/bus/{line_code}/parades")
        return routes_to_stop(recs, stops, stop_id)

    async def arrivals(self, transport: str, stop_id: int) -> dict[str, list[Arrival]]:
        if transport == "metro":
            return parse_metro(await self._get("itransit/metro/estacions", estacions=stop_id))
        return parse_bus(await self._get(f"itransit/bus/parades/{stop_id}"))


# ── Route geometry: approximate vehicle positions ─────────────────────────────
#
# TMB publishes no vehicle positions, only ETAs. A bus due in t seconds is placed
# on its route t × BUS_SPEED upstream of the stop. ETAs already include traffic
# and dwell time, so TMB's average commercial speed is the right scale.

BUS_SPEED_MPS = 12 / 3.6
_EARTH_M = 6_371_000.0


def distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Distance in metres between two (lat, lon) points (fine at city scale)."""
    return _dist(a, b)


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Metres between two (lat, lon) points (equirectangular; fine at city scale)."""
    lat = math.radians((a[0] + b[0]) / 2)
    dx = math.radians(b[1] - a[1]) * math.cos(lat)
    dy = math.radians(b[0] - a[0])
    return _EARTH_M * math.hypot(dx, dy)


@dataclass
class RoutePath:
    """A line's whole route in one direction, and where one stop sits along it."""

    direction: int
    points: list[tuple[float, float]]  # (lat, lon), origin to terminus, the stop included
    cumulative: list[float]  # metres from the origin at each point
    stop_m: float  # metres from the origin to the stop

    @property
    def length(self) -> float:
        return self.cumulative[-1] if self.cumulative else 0.0

    @property
    def stop(self) -> tuple[float, float]:
        return self.point_at(self.stop_m)

    def point_at(self, distance: float) -> tuple[float, float]:
        """Point `distance` metres from the origin (clamped to the path)."""
        if distance <= 0:
            return self.points[0]
        if distance >= self.length:
            return self.points[-1]
        i = bisect_left(self.cumulative, distance)
        d0, d1 = self.cumulative[i - 1], self.cumulative[i]
        f = (distance - d0) / (d1 - d0) if d1 > d0 else 0.0
        (a_lat, a_lon), (b_lat, b_lon) = self.points[i - 1], self.points[i]
        return (a_lat + (b_lat - a_lat) * f, a_lon + (b_lon - a_lon) * f)

    def metres_to_stop(self, lat: float, lon: float) -> float:
        """How far along the route a vehicle at (lat, lon) still is from the stop (0 once past it)."""
        _, seg, proj = _project(self.points, (lat, lon))
        along = self.cumulative[seg - 1] + _dist(self.points[seg - 1], proj)
        return max(0.0, self.stop_m - along)

    def place(self, seconds_to_stop: float, speed: float = BUS_SPEED_MPS) -> tuple[float, float, float]:
        """(lat, lon, metres to the stop) for a vehicle due in `seconds_to_stop`."""
        metres = min(max(seconds_to_stop, 0.0) * speed, self.stop_m)
        lat, lon = self.point_at(self.stop_m - metres)
        return lat, lon, metres


def _project(points: list[tuple[float, float]], target: tuple[float, float]) -> tuple[float, int, tuple[float, float]]:
    """(distance off the line, segment index, projected point) of target onto a polyline."""
    best = (math.inf, 0, points[0])
    for i in range(1, len(points)):
        a, b = points[i - 1], points[i]
        ax, ay, bx, by, px, py = a[1], a[0], b[1], b[0], target[1], target[0]
        dx, dy = bx - ax, by - ay
        seg = dx * dx + dy * dy
        f = 0.0 if seg == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg))
        proj = (ay + dy * f, ax + dx * f)
        d = _dist(proj, target)
        if d < best[0]:
            best = (d, i, proj)
    return best


def _flatten(geometry: dict) -> list[tuple[float, float]]:
    coords = geometry.get("coordinates") or []
    parts = coords if geometry.get("type") == "MultiLineString" else [coords]
    out: list[tuple[float, float]] = []
    for part in parts:
        for lon, lat, *_ in part:
            if not out or out[-1] != (lat, lon):
                out.append((lat, lon))
    return out


def routes_to_stop(recs: Any, stops: Any, stop_id: int) -> dict[int, RoutePath]:
    """Per direction that serves `stop_id`: the route polyline, with the stop's place on it.

    `recs` is /transit/linies/bus/{line}/recs, `stops` is /transit/linies/bus/{line}/parades.
    """
    stop_points: dict[int, tuple[float, float]] = {}
    for f in _list(stops, "features"):
        p = f.get("properties", {})
        coords = (f.get("geometry") or {}).get("coordinates")
        if p.get("CODI_PARADA") == stop_id and p.get("ID_SENTIT") in (1, 2) and coords:
            stop_points[p["ID_SENTIT"]] = (coords[1], coords[0])

    out: dict[int, RoutePath] = {}
    for direction, stop in stop_points.items():
        lines = [
            points
            for f in _list(recs, "features")
            if f.get("properties", {}).get("ID_SENTIT") == direction
            and len(points := _flatten(f.get("geometry") or {})) >= 2
        ]
        if path := path_to_stop(lines, stop, direction):
            out[direction] = path
    return out


def path_to_stop(
    candidates: list[list[tuple[float, float]]],
    stop: tuple[float, float],
    direction: int,
    tolerance_m: float = 150,
) -> RoutePath | None:
    """The candidate polyline closest to the stop, with the stop's place marked on it.

    None if no candidate passes within `tolerance_m` of the stop.
    """
    best: tuple[float, list[tuple[float, float]], int, tuple[float, float]] | None = None
    for points in candidates:
        if len(points) < 2:
            continue
        off, seg, proj = _project(points, stop)
        if best is None or off < best[0]:
            best = (off, points, seg, proj)
    if best is None or best[0] > tolerance_m:
        return None
    _, points, seg, proj = best
    path = [*points[:seg], proj, *points[seg:]]
    cumulative = [0.0]
    for a, b in zip(path, path[1:]):
        cumulative.append(cumulative[-1] + _dist(a, b))
    return RoutePath(direction, path, cumulative, cumulative[seg])


# ── stop picker ───────────────────────────────────────────────────────────────


@dataclass
class StopPoint:
    """A stop or station and its lines (TMB metro: one per line, as TMB codes them).

    Codes are ints for TMB, strings for GTFS systems ("001209", "PC").
    """

    code: int | str
    name: str
    lat: float
    lon: float
    lines: dict[str, set[str]] = field(default_factory=dict)  # line -> destinations from here


def _points(data: Any, code_key: str, name_key: str, dest_key: str | None) -> list[StopPoint]:
    out: dict[int, StopPoint] = {}
    for f in _list(data, "features"):
        p = f.get("properties") or {}
        coords = (f.get("geometry") or {}).get("coordinates")
        code, name, line = p.get(code_key), _str(p.get(name_key)), _str(p.get("NOM_LINIA"))
        if not isinstance(code, int) or not name or not coords or len(coords) < 2:
            continue
        point = out.setdefault(code, StopPoint(code, name, float(coords[1]), float(coords[0])))
        if line:
            dests = point.lines.setdefault(line, set())
            if dest_key and (dest := _str(p.get(dest_key))):
                dests.add(dest)
    return list(out.values())


def bus_stop_index(data: Any) -> list[StopPoint]:
    """From /transit/linies/bus/parades: one point per stop code, lines with destinations."""
    return _points(data, "CODI_PARADA", "NOM_PARADA", "DESTI_SENTIT")


def metro_station_index(data: Any) -> list[StopPoint]:
    """From /transit/linies/metro/estacions: one point per station code (codes are per line)."""
    return _points(data, "CODI_ESTACIO", "NOM_ESTACIO", None)


def nearest_stops(
    points: list[StopPoint], lat: float, lon: float, radius_m: float, limit: int = 25
) -> list[tuple[StopPoint, float]]:
    """Stops within `radius_m` of (lat, lon), closest first, with their distance in metres."""
    found = [(p, _dist((lat, lon), (p.lat, p.lon))) for p in points]
    return sorted((x for x in found if x[1] <= radius_m), key=lambda x: x[1])[:limit]


def _list(obj: Any, key: str) -> list:
    value = obj.get(key) if isinstance(obj, dict) else None
    return value if isinstance(value, list) else []


def _metro_direction(traj: dict, estacio: dict) -> int | None:
    code = str(traj.get("codi_trajecte") or "")
    if code[-1:] in ("1", "2"):
        return int(code[-1])
    sentit = estacio.get("id_sentit")
    return sentit if sentit in (1, 2) else None


def _color(value: Any) -> str | None:
    text = str(value or "").strip().lstrip("#")
    return f"#{text.upper()}" if len(text) == 6 and all(c in "0123456789abcdefABCDEF" for c in text) else None


def _str(value: Any) -> str | None:
    return None if value is None else str(value)
