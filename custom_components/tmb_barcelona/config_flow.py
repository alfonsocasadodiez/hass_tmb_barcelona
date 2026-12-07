"""Config, options and reauth flows for TMB Barcelona."""

from __future__ import annotations

from collections.abc import Mapping
import logging
import time
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    LocationSelector,
    LocationSelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .api import (
    StopInfo,
    StopPoint,
    TmbAuthError,
    TmbClient,
    TmbError,
    distance_m,
    nearest_stops,
    split_metro_key,
)
from .const import (
    ALL_TRANSPORTS,
    CONF_APP_ID,
    CONF_APP_KEY,
    CONF_LINES,
    CONF_STOP_ID,
    CONF_STOP_NAME,
    CONF_TRANSPORT_TYPE,
    DIRECTIONAL_TRANSPORTS,
    DOMAIN,
    GTFS_TRANSPORTS,
    TMB_TRANSPORTS,
    TRANSPORT_BUS,
)
from .coordinator import TmbConfigEntry
from .gtfs import arrivals as gtfs_arrivals
from .stop_map import async_stop_map_url
from .transit import TransitError, get_hub, stop_info

_LOGGER = logging.getLogger(__name__)

CREDENTIALS_SCHEMA = vol.Schema({vol.Required(CONF_APP_ID): str, vol.Required(CONF_APP_KEY): str})

CONF_LOCATION = "location"
CONF_STOP = "stop"
SEARCH_AGAIN = "search_again"
BARCELONA = (41.3874, 2.1686)  # Pl. Catalunya
NEAR_BARCELONA_M = 30_000
DEFAULT_RADIUS_M = 400
MAX_RADIUS_M = 2_000
INDEX_TTL_S = 6 * 3600
_INDEX_CACHE = f"{DOMAIN}_stop_index"


def _existing_credentials(hass: HomeAssistant) -> tuple[str, str] | None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if CONF_APP_ID in entry.data and CONF_APP_KEY in entry.data:
            return entry.data[CONF_APP_ID], entry.data[CONF_APP_KEY]
    return None


def _line_names(transport: str, keys: Any) -> list[str]:
    """Line names from route keys ("L1_1" -> "L1" where lines have directions; bus keys are names)."""
    if transport in DIRECTIONAL_TRANSPORTS:
        return _sort_lines({split_metro_key(k)[0] for k in keys})
    return _sort_lines(set(keys))


def _line_sort_key(line: str) -> tuple[bool, str, int, str]:
    """Numeric lines in numeric order, then lettered ones by letter and number (D20, D50, H8, H10, V3)."""
    prefix = line.rstrip("0123456789")
    digits = line[len(prefix):]
    return (bool(prefix), prefix, int(digits) if digits else 0, line)


def _sort_lines(lines: set[str]) -> list[str]:
    return sorted(lines, key=_line_sort_key)


def _lines_selector(options: list[str]) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=options,
            multiple=True,
            custom_value=True,
            mode=SelectSelectorMode.DROPDOWN,
        )
    )


def _clean_lines(lines: list[str]) -> list[str]:
    return sorted({l.strip().upper() for l in lines if l.strip()})


def _transport_selector() -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=list(ALL_TRANSPORTS),
            translation_key=CONF_TRANSPORT_TYPE,
            mode=SelectSelectorMode.LIST,
        )
    )


def _describe_lines(point: StopPoint) -> str:
    """'V15 → Barceloneta, 59 → Poblenou' (bus) or 'L1' (metro: codes are per line)."""
    parts = []
    for line in _sort_lines(set(point.lines)):
        dests = sorted(point.lines[line])
        if len(dests) > 3:  # Rodalies lines have many short runs
            dests = [*dests[:3], "…"]
        parts.append(f"{line} → {' / '.join(dests)}" if dests else line)
    return ", ".join(parts)


async def _validate_credentials(hass: HomeAssistant, app_id: str, app_key: str) -> str | None:
    """Return an error key, or None if the credentials work."""
    try:
        await TmbClient(async_get_clientsession(hass), app_id, app_key).validate()
    except TmbAuthError:
        return "invalid_auth"
    except TmbError as err:
        _LOGGER.warning("TMB credential check failed: %s", err)
        return "cannot_connect"
    return None


class TmbBarcelonaConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._app_id = ""
        self._app_key = ""
        self._transport = TRANSPORT_BUS
        self._stop_id: int | str = 0
        self._info: StopInfo | None = None
        self._live_lines: list[str] = []
        self._location: dict[str, float] | None = None
        self._nearby: list[tuple[StopPoint, float]] = []
        self._picked: StopPoint | None = None
        self._map_url: str | None = None
        # A TMB step waiting for credentials: (step, its input).
        self._resume: tuple[str, dict[str, Any]] | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self.async_step_stop()

    async def async_step_credentials(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """TMB credentials, asked once (the first time a TMB stop is added) and shared by every TMB stop."""
        errors: dict[str, str] = {}
        if user_input is not None:
            app_id, app_key = user_input[CONF_APP_ID].strip(), user_input[CONF_APP_KEY].strip()
            if not (error := await _validate_credentials(self.hass, app_id, app_key)):
                self._app_id, self._app_key = app_id, app_key
                if self._resume:
                    step, resume_input = self._resume
                    self._resume = None
                    return await getattr(self, f"async_step_{step}")(resume_input)
                return await self.async_step_stop()
            errors["base"] = error

        return self.async_show_form(
            step_id="credentials",
            data_schema=self.add_suggested_values_to_schema(CREDENTIALS_SCHEMA, user_input),
            errors=errors,
            description_placeholders={"api_url": "https://developer.tmb.cat"},
        )

    def _needs_credentials(self, transport: str, step: str, user_input: dict[str, Any]) -> bool:
        """TMB stops need credentials: reuse stored ones, or remember this step and ask."""
        if transport not in TMB_TRANSPORTS or self._app_id:
            return False
        if existing := _existing_credentials(self.hass):
            self._app_id, self._app_key = existing
            return False
        self._resume = (step, user_input)
        return True

    async def async_step_stop(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """How to find the stop: on a map, or by its code."""
        return self.async_show_menu(step_id="stop", menu_options=["locate", "code"])

    async def async_step_locate(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Point at a place on a map; the next step lists the stops around it."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._transport = user_input[CONF_TRANSPORT_TYPE]
            self._location = user_input[CONF_LOCATION]
            if self._needs_credentials(self._transport, "locate", user_input):
                return await self.async_step_credentials()
            try:
                index = await self._stop_index(self._transport)
            except TmbAuthError:
                return self._ask_credentials_again()
            except (TmbError, TransitError) as err:
                _LOGGER.warning("%s stop list unavailable: %s", self._transport, err)
                errors["base"] = "cannot_connect"
            else:
                loc = self._location
                radius = min(max(float(loc.get("radius") or DEFAULT_RADIUS_M), 100.0), MAX_RADIUS_M)
                centre = (float(loc["latitude"]), float(loc["longitude"]))
                self._nearby = nearest_stops(index, *centre, radius)
                if self._nearby:
                    self._map_url = await async_stop_map_url(
                        self.hass, centre, radius, [(p.lat, p.lon) for p, _ in self._nearby]
                    )
                    return await self.async_step_pick()
                errors["base"] = "no_stops_nearby"

        return self.async_show_form(
            step_id="locate",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_TRANSPORT_TYPE, default=self._transport): _transport_selector(),
                    vol.Required(CONF_LOCATION, default=self._location or self._default_location()): LocationSelector(
                        LocationSelectorConfig(radius=True, icon="mdi:bus-stop")
                    ),
                }
            ),
            errors=errors,
            description_placeholders={"max_radius": str(MAX_RADIUS_M)},
        )

    async def async_step_pick(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The stops around the chosen place, closest first, with their lines and directions."""
        errors: dict[str, str] = {}
        if user_input is not None:
            choice = user_input[CONF_STOP]
            if choice == SEARCH_AGAIN:
                return await self.async_step_locate()
            self._picked = next((p for p, _ in self._nearby if str(p.code) == choice), None)
            try:
                error = await self._load_stop(self._transport, choice)
            except TmbAuthError:
                return self._ask_credentials_again()
            except (TmbError, TransitError) as err:
                _LOGGER.warning("Stop lookup failed: %s", err)
                error = "cannot_connect"
            if not error:
                return await self.async_step_details()
            errors["base"] = error

        configured = self._async_current_ids(include_ignore=False)
        options = [
            SelectOptionDict(
                value=str(point.code),
                label=(
                    f"{number}. {point.name} ({point.code}) · {round(dist)} m"
                    + (f" · {lines}" if (lines := _describe_lines(point)) else "")
                    + (" · ✓ already added" if f"{DOMAIN}_{self._transport}_{point.code}" in configured else "")
                ),
            )
            for number, (point, dist) in enumerate(self._nearby, 1)
        ]
        options.append(SelectOptionDict(value=SEARCH_AGAIN, label="↩ None of these: search somewhere else"))
        return self.async_show_form(
            step_id="pick",
            data_schema=vol.Schema(
                {vol.Required(CONF_STOP): SelectSelector(SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST))}
            ),
            errors=errors,
            description_placeholders={
                "count": str(len(self._nearby)),
                # Numbered pins matching the list; left out if the base map couldn't be fetched.
                "map": f"![Map of the stops found]({self._map_url})\n\n" if self._map_url else "",
            },
        )

    async def async_step_code(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Transport type and stop / station code, checked against the operator's stop list."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._picked = None
            transport = user_input[CONF_TRANSPORT_TYPE]
            if self._needs_credentials(transport, "code", user_input):
                return await self.async_step_credentials()
            try:
                error = await self._load_stop(transport, str(user_input[CONF_STOP_ID]))
            except TmbAuthError:
                return self._ask_credentials_again()
            except (TmbError, TransitError) as err:
                _LOGGER.warning("Stop lookup failed: %s", err)
                error = "cannot_connect"
            if not error:
                return await self.async_step_details()
            errors[CONF_STOP_ID if error == "invalid_stop" else "base"] = error

        return self.async_show_form(
            step_id="code",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_TRANSPORT_TYPE, default=TRANSPORT_BUS): _transport_selector(),
                        vol.Required(CONF_STOP_ID): str,
                    }
                ),
                user_input,
            ),
            errors=errors,
        )

    async def _load_stop(self, transport: str, code: str) -> str | None:
        """Look the stop up; return an error key, or None once it's ready for the details step."""
        if transport in GTFS_TRANSPORTS:
            hub = get_hub(self.hass, transport)
            static = await hub.async_static()
            stop_id: int | str | None = static.resolve(code)
            info = stop_info(static, hub.system, stop_id) if stop_id else None
            if stop_id is None or info is None:
                return "invalid_stop"
            realtime = await hub.async_realtime()
            live = gtfs_arrivals(static, realtime, stop_id, time.time(), hub.system.per_direction)
        else:
            code = code.strip()
            if not code.isdigit() or int(code) < 1:
                return "invalid_stop"
            stop_id = int(code)
            client = TmbClient(async_get_clientsession(self.hass), self._app_id, self._app_key)
            info = await client.stop_info(transport, stop_id)
            if info is None:
                return "invalid_stop"
            live = await client.arrivals(transport, stop_id)
        unique_id = f"{DOMAIN}_{transport}_{stop_id}"
        if unique_id in self._async_current_ids(include_ignore=False):
            return "already_configured"
        self._transport, self._stop_id, self._info = transport, stop_id, info
        self._live_lines = _line_names(transport, live)
        await self.async_set_unique_id(unique_id)
        return None

    async def _stop_index(self, transport: str) -> list[StopPoint]:
        """All stops of one kind, cached for a few hours across flows (~1.4 MB for TMB buses)."""
        if transport in GTFS_TRANSPORTS:
            # The hub keeps the timetable; its index is quick to rebuild but worth keeping.
            static = await get_hub(self.hass, transport).async_static()
        cache: dict[str, tuple[float, Any, list[StopPoint]]] = self.hass.data.setdefault(_INDEX_CACHE, {})
        cached = cache.get(transport)
        if transport in GTFS_TRANSPORTS:
            if cached and cached[1] is static:
                return cached[2]
            index = await self.hass.async_add_executor_job(static.stop_index)
            cache[transport] = (time.monotonic(), static, index)
            return index
        if cached and time.monotonic() - cached[0] < INDEX_TTL_S:
            return cached[2]
        client = TmbClient(async_get_clientsession(self.hass), self._app_id, self._app_key)
        index = await client.stop_index(transport)
        cache[transport] = (time.monotonic(), None, index)
        return index

    def _default_location(self) -> dict[str, float]:
        """Home, if it's in the Barcelona area; otherwise the city centre."""
        home = (self.hass.config.latitude, self.hass.config.longitude)
        lat, lon = home if distance_m(home, BARCELONA) < NEAR_BARCELONA_M else BARCELONA
        return {"latitude": lat, "longitude": lon, "radius": DEFAULT_RADIUS_M}

    def _ask_credentials_again(self) -> ConfigFlowResult:
        """Stored credentials stopped working: ask for new ones."""
        self._app_id = self._app_key = ""
        return self.async_show_form(
            step_id="credentials",
            data_schema=CREDENTIALS_SCHEMA,
            errors={"base": "invalid_auth"},
            description_placeholders={"api_url": "https://developer.tmb.cat"},
        )

    async def async_step_details(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Display name and which lines to track."""
        assert self._info is not None
        if user_input is not None:
            data: dict[str, Any] = {CONF_TRANSPORT_TYPE: self._transport, CONF_STOP_ID: self._stop_id}
            if self._transport in TMB_TRANSPORTS:
                data |= {CONF_APP_ID: self._app_id, CONF_APP_KEY: self._app_key}
            return self.async_create_entry(
                title=user_input[CONF_STOP_NAME].strip(),
                data=data,
                options={
                    CONF_STOP_NAME: user_input[CONF_STOP_NAME].strip(),
                    CONF_LINES: _clean_lines(user_input.get(CONF_LINES, [])),
                },
            )

        available = _sort_lines(
            {*_line_names(self._transport, self._info.routes), *self._live_lines}
        )
        return self.async_show_form(
            step_id="details",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_STOP_NAME, default=self._info.name): str,
                    vol.Optional(CONF_LINES, default=[]): _lines_selector(available),
                }
            ),
            description_placeholders={
                "stop_name": self._info.name,
                "stop_code": str(self._stop_id),
                "lines": (_describe_lines(self._picked) if self._picked else ", ".join(available)) or "—",
            },
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """New credentials after TMB rejected the stored ones; applied to every stop."""
        errors: dict[str, str] = {}
        if user_input is not None:
            app_id, app_key = user_input[CONF_APP_ID].strip(), user_input[CONF_APP_KEY].strip()
            if not (error := await _validate_credentials(self.hass, app_id, app_key)):
                creds = {CONF_APP_ID: app_id, CONF_APP_KEY: app_key}
                reauth_entry = self._get_reauth_entry()
                for entry in self.hass.config_entries.async_entries(DOMAIN):
                    if entry.entry_id != reauth_entry.entry_id and CONF_APP_ID in entry.data:
                        # Each entry's update listener reloads it.
                        self.hass.config_entries.async_update_entry(entry, data={**entry.data, **creds})
                return self.async_update_reload_and_abort(reauth_entry, data_updates=creds)
            errors["base"] = error

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=CREDENTIALS_SCHEMA,
            errors=errors,
            description_placeholders={"api_url": "https://developer.tmb.cat"},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: TmbConfigEntry) -> OptionsFlow:
        return TmbBarcelonaOptionsFlow()


class TmbBarcelonaOptionsFlow(OptionsFlow):
    """Edit display name and tracked lines."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry: TmbConfigEntry = self.config_entry
        transport = entry.data.get(CONF_TRANSPORT_TYPE, TRANSPORT_BUS)
        stop_id = entry.data[CONF_STOP_ID]
        current = entry.options

        if user_input is not None:
            stop_name = user_input[CONF_STOP_NAME].strip()
            self.hass.config_entries.async_update_entry(entry, title=stop_name)
            return self.async_create_entry(
                data={CONF_STOP_NAME: stop_name, CONF_LINES: _clean_lines(user_input.get(CONF_LINES, []))}
            )

        keys: set[str] = set(current.get(CONF_LINES, []))
        runtime = getattr(entry, "runtime_data", None)
        if runtime is not None:
            if runtime.info:
                keys |= set(_line_names(transport, runtime.info.routes))
            keys |= set(_line_names(transport, runtime.coordinator.data or {}))
        available = _sort_lines(keys)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_STOP_NAME, default=current.get(CONF_STOP_NAME, f"Stop {stop_id}")
                    ): str,
                    vol.Optional(CONF_LINES, default=list(current.get(CONF_LINES, []))): _lines_selector(
                        available
                    ),
                }
            ),
            description_placeholders={"stop_id": str(stop_id)},
        )
