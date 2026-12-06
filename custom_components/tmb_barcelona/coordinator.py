"""Polling coordinator for one TMB stop or station."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import Arrival, RoutePath, StopInfo, TmbAuthError, TmbClient, TmbError
from .const import CONF_LINES, STALE_GRACE, TRANSPORT_BUS, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__package__)

ROUTE_RETRY_S = 3600


@dataclass
class TmbRuntimeData:
    coordinator: TmbCoordinator
    info: StopInfo | None


type TmbConfigEntry = ConfigEntry[TmbRuntimeData]


class TmbCoordinator(DataUpdateCoordinator[dict[str, list[Arrival]]]):
    """Fetches arrivals; rides out short outages on the last good data."""

    config_entry: TmbConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: TmbClient,
        transport: str,
        stop_id: int,
        info: StopInfo | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"TMB {transport} {stop_id}",
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client
        self.transport = transport
        self.stop_id = stop_id
        self.info = info
        self.stale = False
        self._last_ok: float | None = None
        # Bus route geometry up to this stop, per line and direction (static, fetched once).
        self.routes: dict[str, dict[int, RoutePath]] = {}
        self._route_failed: dict[str, float] = {}

    async def _async_update_data(self) -> dict[str, list[Arrival]]:
        try:
            data = await self.client.arrivals(self.transport, self.stop_id)
        except TmbAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except TmbError as err:
            if (
                self.data is not None
                and self._last_ok is not None
                and time.monotonic() - self._last_ok < STALE_GRACE.total_seconds()
            ):
                if not self.stale:
                    _LOGGER.info("%s: %s; showing last known arrivals", self.name, err)
                self.stale = True
                return self.data
            raise UpdateFailed(str(err)) from err
        if self.stale:
            _LOGGER.info("%s: live data is back", self.name)
        self.stale = False
        self._last_ok = time.monotonic()
        await self._ensure_routes(data)
        return data

    async def _ensure_routes(self, data: dict[str, list[Arrival]]) -> None:
        """Fetch route geometry for bus lines that have buses coming (best effort)."""
        if self.transport != TRANSPORT_BUS or not self.info:
            return
        wanted = {l.upper() for l in self.config_entry.options.get(CONF_LINES, [])}
        now = time.monotonic()
        for line, arrivals in data.items():
            code = self.info.line_codes.get(line)
            if (
                not arrivals
                or code is None
                or line in self.routes
                or (wanted and line not in wanted)
                or now - self._route_failed.get(line, -ROUTE_RETRY_S) < ROUTE_RETRY_S
            ):
                continue
            try:
                self.routes[line] = await self.client.bus_routes(code, self.stop_id)
            except TmbError as err:
                _LOGGER.debug("%s: no route geometry for %s yet (%s)", self.name, line, err)
                self._route_failed[line] = now
