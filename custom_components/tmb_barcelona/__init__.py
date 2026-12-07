"""TMB Barcelona integration: live arrivals for TMB, AMB, FGC, Rodalies and TRAM."""

from __future__ import annotations

import logging

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from . import stop_map, websocket
from .cards import async_register_cards
from .api import TmbAuthError, TmbClient, TmbError
from .const import (
    CONF_APP_ID,
    CONF_APP_KEY,
    CONF_STOP_ID,
    CONF_TRANSPORT_TYPE,
    DOMAIN,
    GTFS_TRANSPORTS,
    TRANSPORT_BUS,
)
from .coordinator import GtfsCoordinator, TmbConfigEntry, TmbCoordinator, TmbRuntimeData
from .transit import TransitError, get_hub, stop_info

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    websocket.async_setup(hass)
    stop_map.async_setup(hass)
    await async_register_cards(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: TmbConfigEntry) -> bool:
    transport = entry.data.get(CONF_TRANSPORT_TYPE, TRANSPORT_BUS)
    if transport in GTFS_TRANSPORTS:
        await _async_setup_gtfs(hass, entry, transport)
    else:
        await _async_setup_tmb(hass, entry, transport)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_setup_gtfs(hass: HomeAssistant, entry: TmbConfigEntry, transport: str) -> None:
    hub = get_hub(hass, transport)
    stop_id = str(entry.data[CONF_STOP_ID])
    try:
        static = await hub.async_static()
    except TransitError as err:
        raise ConfigEntryNotReady(str(err)) from err
    hub.users += 1
    entry.async_on_unload(hub.release)
    info = stop_info(static, hub.system, stop_id)
    if info is None:
        _LOGGER.warning("%s stop %s is no longer in the timetable", hub.system.name, stop_id)
    coordinator = GtfsCoordinator(hass, entry, hub, stop_id, info)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = TmbRuntimeData(coordinator, info, hub)


async def _async_setup_tmb(hass: HomeAssistant, entry: TmbConfigEntry, transport: str) -> None:
    stop_id = int(entry.data[CONF_STOP_ID])
    client = TmbClient(async_get_clientsession(hass), entry.data[CONF_APP_ID], entry.data[CONF_APP_KEY])

    # Static data tells us every line that serves the stop, running or not.
    # If the static API is down, carry on with live data and known entities.
    try:
        info = await client.stop_info(transport, stop_id)
    except TmbAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except TmbError as err:
        _LOGGER.warning("TMB %s %s: static data unavailable (%s)", transport, stop_id, err)
        info = None

    coordinator = TmbCoordinator(hass, entry, client, transport, stop_id, info)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = TmbRuntimeData(coordinator, info)


async def async_unload_entry(hass: HomeAssistant, entry: TmbConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_update_listener(hass: HomeAssistant, entry: TmbConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
