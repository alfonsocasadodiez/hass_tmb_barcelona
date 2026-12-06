"""Serve the TMB Lovelace cards from the integration itself.

The cards ship as one JavaScript module in ``frontend/``. Registering it here means a
user doesn't need a ``/config/www`` folder or a dashboard resource: installing the
integration is enough. The file's hash goes in the URL, so browsers fetch a new copy
after an update and cache it otherwise.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CARD_FILE = Path(__file__).parent / "frontend" / "tmb-timetable-card.js"
CARD_URL = f"/{DOMAIN}/tmb-timetable-card.js"


def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    except OSError:
        return None


async def async_register_cards(hass: HomeAssistant) -> None:
    """Serve the card bundle and load it on every dashboard."""
    digest = await hass.async_add_executor_job(_digest, CARD_FILE)
    if digest is None:
        _LOGGER.warning("TMB cards not found at %s; the dashboard cards won't be available", CARD_FILE)
        return
    await hass.http.async_register_static_paths([StaticPathConfig(CARD_URL, str(CARD_FILE), True)])
    add_extra_js_url(hass, f"{CARD_URL}?v={digest}")
