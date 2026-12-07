"""Websocket API for dashboards: route geometry for the TMB map card."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er

from .api import BUS_SPEED_MPS
from .const import CONF_STOP_ID, CONF_TRANSPORT_TYPE, DOMAIN, TRANSPORT_BUS


@callback
def async_setup(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_route)


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/route", vol.Required("entity_id"): cv.entity_id}
)
@callback
def ws_route(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Route of a sensor's line per direction, as [[lat, lon], ...], with the stop's place on it.

    Bus lines have both directions; a train or tram sensor, which follows one direction,
    has that one. Metro lines have none.
    """
    # Imported here: sensor.py imports the coordinator, which this module must not depend on at load.
    from .sensor import _key_from_unique_id, _line_of, stop_id_of

    reg = er.async_get(hass).async_get(msg["entity_id"])
    entry = hass.config_entries.async_get_entry(reg.config_entry_id) if reg and reg.platform == DOMAIN else None
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Not a loaded TMB Barcelona sensor")
        return

    transport = entry.data.get(CONF_TRANSPORT_TYPE, TRANSPORT_BUS)
    stop_id = stop_id_of(transport, entry.data[CONF_STOP_ID])
    key = _key_from_unique_id(transport, stop_id, reg.unique_id) or ""
    coordinator = entry.runtime_data.coordinator
    routes = coordinator.routes.get(key, {})
    info = coordinator.info
    line = _line_of(transport, key) if key else None
    connection.send_result(
        msg["id"],
        {
            "line": line,
            "color": info.line_colors.get(line or "") if info else None,
            "speed_mps": BUS_SPEED_MPS,
            "routes": [
                {
                    "direction": direction,
                    "path": [[round(lat, 6), round(lon, 6)] for lat, lon in route.points],
                    "length_m": round(route.length),
                    "stop_m": round(route.stop_m, 1),
                }
                for direction, route in sorted(routes.items())
            ],
        },
    )
