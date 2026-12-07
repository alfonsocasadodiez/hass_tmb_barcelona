"""Open GTFS transit systems around Barcelona: AMB buses, FGC, Rodalies and TRAM.

One hub per system, shared by every stop of that system: the timetable is downloaded
to Home Assistant's cache folder and read once, and the realtime feeds are fetched at
most every REALTIME_TTL_S however many stops poll them.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import os
import time
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import StopInfo
from .const import DOMAIN, TRANSPORT_AMB, TRANSPORT_FGC, TRANSPORT_RODALIES, TRANSPORT_TRAM
from .gtfs import GtfsStatic, Realtime, filter_feed, sensor_key
from .gtfs_rt import FeedError, parse_trip_updates, parse_vehicle_positions

_LOGGER = logging.getLogger(__name__)

REALTIME_TTL_S = 25
# Past this, realtime is dropped and arrivals fall back to the timetable.
REALTIME_MAX_AGE_S = 180
STATIC_TIMEOUT = aiohttp.ClientTimeout(total=300, sock_read=60)
REALTIME_TIMEOUT = aiohttp.ClientTimeout(total=20)
RETRY_DOWNLOAD_S = 3600

ODS = "https://dadesobertes.fgc.cat/api/explore/v2.1/catalog/datasets"
MDB = "https://files.mobilitydatabase.org"


@dataclass(frozen=True)
class System:
    key: str
    name: str  # what riders call it
    operator: str
    mode: str  # the sensors' transport_mode: bus, train or tram
    icon: str
    stop_kind: str  # device model
    feeds: tuple[tuple[str, ...], ...]  # per timetable feed: URLs to try, in order
    trip_updates: str | None = None
    vehicle_positions: str | None = None
    per_direction: bool = True
    route_prefix: str | None = None  # keep only these routes of a nationwide feed
    refresh_days: float = 7
    estimate_positions: bool = False  # place realtime vehicles along the route (no GPS feed)
    attribution: str = ""


SYSTEMS: dict[str, System] = {
    TRANSPORT_AMB: System(
        TRANSPORT_AMB,
        "AMB bus",
        "AMB",
        "bus",
        "mdi:bus-clock",
        "Bus stop",
        # AMB's own copy answers 401 at times although it's listed as open data.
        ((
            "https://www.ambmobilitat.cat/OpenData/google_transit.zip",
            f"{MDB}/mdb-892/latest.zip",
        ),),
        trip_updates="https://www.ambmobilitat.cat/transit/trips-updates/trips.bin",
        per_direction=False,
        estimate_positions=True,
        attribution="Àrea Metropolitana de Barcelona open data",
    ),
    TRANSPORT_FGC: System(
        TRANSPORT_FGC,
        "FGC",
        "FGC",
        "train",
        "mdi:train",
        "Station",
        (("https://www.fgc.cat/google/google_transit.zip", f"{MDB}/mdb-1856/latest.zip"),),
        trip_updates=f"{ODS}/trip-updates-gtfs_realtime/files/735985017f62fd33b2fe46e31ce53829",
        vehicle_positions=f"{ODS}/vehicle-positions-gtfs_realtime/files/d286964db2d107ecdb1344bf02f7b27b",
        attribution="Ferrocarrils de la Generalitat de Catalunya open data (CC BY 4.0)",
    ),
    TRANSPORT_RODALIES: System(
        TRANSPORT_RODALIES,
        "Rodalies",
        "Renfe",
        "train",
        "mdi:train",
        "Station",
        ((
            "https://ssl.renfe.com/ftransit/Fichero_CER_FOMENTO/fomento_transit.zip",
            f"{MDB}/mdb-2653/latest.zip",
        ),),
        trip_updates="https://gtfsrt.renfe.com/trip_updates.pb",
        vehicle_positions="https://gtfsrt.renfe.com/vehicle_positions.pb",
        route_prefix="51",
        refresh_days=3,  # Renfe's timetable covers a few weeks at a time
        attribution="Renfe open data (CC BY 4.0)",
    ),
    TRANSPORT_TRAM: System(
        TRANSPORT_TRAM,
        "TRAM",
        "TRAM",
        "tram",
        "mdi:tram",
        "Tram stop",
        (
            ("https://opendata.tram.cat/GTFS/zip/TBX.zip", f"{MDB}/mdb-1003/latest.zip"),
            ("https://opendata.tram.cat/GTFS/zip/TBS.zip", f"{MDB}/mdb-1004/latest.zip"),
        ),
        attribution="TRAM Barcelona open data",
    ),
}

# Opendatasoft serves each realtime file under an id that may change; the dataset's
# only record says where it is now.
_ODS_DATASETS = {
    SYSTEMS[TRANSPORT_FGC].trip_updates: "trip-updates-gtfs_realtime",
    SYSTEMS[TRANSPORT_FGC].vehicle_positions: "vehicle-positions-gtfs_realtime",
}


class TransitError(Exception):
    """The timetable can't be had (no download and nothing cached)."""


def stop_info(static: GtfsStatic, system: System, stop_id: str) -> StopInfo | None:
    """Name, sensor keys with their usual destination, and line colours for a stop."""
    if stop_id not in static.stops:
        return None
    lines = static.lines_at(stop_id)
    routes: dict[str, str | None] = {}
    for (line, direction), headsign in static.headsigns_at(stop_id).items():
        routes[sensor_key(line, direction, system.per_direction)] = headsign if system.per_direction else None
    for line in lines:
        if not system.per_direction:
            routes.setdefault(line, None)
    return StopInfo(
        name=static.stops[stop_id].name,
        routes=routes,
        line_colors={name: route.color for name, route in lines.items() if route.color},
    )


class TransitHub:
    """Timetable and realtime for one system, shared by all its stops."""

    def __init__(self, hass: HomeAssistant, system: System) -> None:
        self.hass = hass
        self.system = system
        self.users = 0
        self.static: GtfsStatic | None = None
        self._static_lock = asyncio.Lock()
        self._refreshing: asyncio.Task | None = None
        self._last_refresh_try = 0.0
        self._rt: Realtime | None = None
        self._rt_lock = asyncio.Lock()
        self._rt_failed_at = 0.0
        self._urls: dict[str, str] = {}
        self.realtime_ok: bool | None = None
        self.directory = hass.config.path(".cache", DOMAIN)

    # ── timetable ─────────────────────────────────────────────────────────────

    def _path(self, n: int) -> str:
        return os.path.join(self.directory, f"{self.system.key}_{n}.zip")

    def _age_days(self) -> float:
        ages = [time.time() - os.path.getmtime(self._path(n)) for n in range(len(self.system.feeds)) if os.path.exists(self._path(n))]
        return max(ages) / 86400 if len(ages) == len(self.system.feeds) else float("inf")

    async def async_static(self) -> GtfsStatic:
        """The timetable: cached if recent, downloaded otherwise. Refreshed in the background when old."""
        async with self._static_lock:
            if self.static is None:
                age = await self.hass.async_add_executor_job(self._age_days)
                if age > self.system.refresh_days:
                    try:
                        await self._download_all()
                    except TransitError:
                        if age == float("inf"):
                            raise
                        _LOGGER.warning("%s: using the timetable downloaded %.0f days ago", self.system.name, age)
                self.static = await self._read()
            elif (
                self._refreshing is None
                and time.monotonic() - self._last_refresh_try > RETRY_DOWNLOAD_S
                and await self.hass.async_add_executor_job(self._age_days) > self.system.refresh_days
            ):
                self._last_refresh_try = time.monotonic()
                self._refreshing = self.hass.async_create_background_task(
                    self._refresh(), f"{DOMAIN} {self.system.key} timetable refresh"
                )
        return self.static

    async def _read(self) -> GtfsStatic:
        start = time.monotonic()
        paths = [self._path(n) for n in range(len(self.system.feeds))]
        try:
            static = await self.hass.async_add_executor_job(GtfsStatic, paths)
        except (OSError, KeyError, ValueError) as err:
            raise TransitError(f"{self.system.name} timetable unreadable: {err}") from err
        _LOGGER.debug(
            "%s timetable: %d stops, %d trips, read in %.1f s",
            self.system.name, len(static.stops), len(static.trips), time.monotonic() - start,
        )
        return static

    async def _refresh(self) -> None:
        try:
            await self._download_all()
            static = await self._read()
        except TransitError as err:
            _LOGGER.warning("%s: keeping the current timetable (%s)", self.system.name, err)
        else:
            self.static = static
        finally:
            self._refreshing = None

    async def _download_all(self) -> None:
        await self.hass.async_add_executor_job(lambda: os.makedirs(self.directory, exist_ok=True))
        for n, urls in enumerate(self.system.feeds):
            await self._download(n, urls)

    async def _download(self, n: int, urls: tuple[str, ...]) -> None:
        session = async_get_clientsession(self.hass)
        errors = []
        for url in urls:
            try:
                async with session.get(url, timeout=STATIC_TIMEOUT) as resp:
                    if resp.status != 200:
                        errors.append(f"{url}: HTTP {resp.status}")
                        continue
                    body = await resp.read()
            except (aiohttp.ClientError, TimeoutError) as err:
                errors.append(f"{url}: {err or type(err).__name__}")
                continue
            if not body.startswith(b"PK"):
                errors.append(f"{url}: not a zip")
                continue
            await self.hass.async_add_executor_job(self._store, n, body)
            _LOGGER.info("%s: timetable downloaded from %s (%.1f MB)", self.system.name, url, len(body) / 1e6)
            if errors:
                _LOGGER.debug("%s: before that, %s", self.system.name, "; ".join(errors))
            return
        raise TransitError(f"{self.system.name} timetable download failed: {'; '.join(errors)}")

    def _store(self, n: int, body: bytes) -> None:
        final = self._path(n)
        tmp = final + ".part"
        with open(tmp, "wb") as f:
            f.write(body)
        if self.system.route_prefix:
            filtered = final + ".filtered"
            try:
                filter_feed(tmp, filtered, self.system.route_prefix)
            finally:
                os.remove(tmp)
            tmp = filtered
        os.replace(tmp, final)

    # ── realtime ──────────────────────────────────────────────────────────────

    async def async_realtime(self) -> Realtime | None:
        """Trip updates and vehicle positions, at most REALTIME_TTL_S old; None if unavailable."""
        if not self.system.trip_updates:
            return None
        async with self._rt_lock:
            now = time.monotonic()
            if self._rt and now - self._rt.fetched < REALTIME_TTL_S:
                return self._rt
            if now - self._rt_failed_at < REALTIME_TTL_S:
                return self._fresh_rt(now)
            try:
                tasks = [self._fetch(self.system.trip_updates)]
                if self.system.vehicle_positions:
                    tasks.append(self._fetch(self.system.vehicle_positions))
                bodies = await asyncio.gather(*tasks, return_exceptions=True)
                if isinstance(bodies[0], BaseException):
                    raise bodies[0]
                trips = await self.hass.async_add_executor_job(parse_trip_updates, bodies[0])
                positions = []
                if len(bodies) > 1:
                    if isinstance(bodies[1], BaseException):
                        _LOGGER.debug("%s vehicle positions unavailable: %s", self.system.name, bodies[1])
                    else:
                        positions = await self.hass.async_add_executor_job(parse_vehicle_positions, bodies[1])
            except (aiohttp.ClientError, TimeoutError, FeedError, TransitError) as err:
                self._rt_failed_at = now
                if self.realtime_ok is not False:
                    _LOGGER.info("%s realtime unavailable (%s); using the timetable", self.system.name, err or type(err).__name__)
                self.realtime_ok = False
                return self._fresh_rt(now)
            if self.realtime_ok is False:
                _LOGGER.info("%s realtime is back", self.system.name)
            self.realtime_ok = True
            self._rt = Realtime(
                {t.trip_id: t for t in trips}, {p.trip_id: p for p in positions}, now
            )
            return self._rt

    def _fresh_rt(self, now: float) -> Realtime | None:
        return self._rt if self._rt and now - self._rt.fetched < REALTIME_MAX_AGE_S else None

    async def _fetch(self, url: str) -> bytes:
        session = async_get_clientsession(self.hass)
        current = self._urls.get(url, url)
        async with session.get(current, timeout=REALTIME_TIMEOUT) as resp:
            if resp.status in (404, 410) and (dataset := _ODS_DATASETS.get(url)):
                moved = await self._ods_file(dataset)
                if moved and moved != current:
                    self._urls[url] = moved
                    return await self._fetch(url)
            if resp.status != 200:
                raise TransitError(f"HTTP {resp.status}")
            return await resp.read()

    async def _ods_file(self, dataset: str) -> str | None:
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(f"{ODS}/{dataset}/records?limit=1", timeout=REALTIME_TIMEOUT) as resp:
                data: Any = await resp.json(content_type=None)
            return data["results"][0]["file"]["url"]
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, IndexError, TypeError):
            return None

    def release(self) -> None:
        """One stop fewer; with none left, free the timetable's memory."""
        self.users = max(0, self.users - 1)
        if self.users == 0 and self._refreshing is None:
            self.static = None
            self._rt = None


def get_hub(hass: HomeAssistant, key: str) -> TransitHub:
    hubs: dict[str, TransitHub] = hass.data.setdefault(f"{DOMAIN}_hubs", {})
    if key not in hubs:
        hubs[key] = TransitHub(hass, SYSTEMS[key])
    return hubs[key]
