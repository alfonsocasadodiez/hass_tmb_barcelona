"""A map of the stops a location search found, shown as an image in the config flow.

Config flow forms can't hold an interactive map, but their descriptions are markdown and
can show an image. This draws the stops as numbered pins (matching the numbered list
below the map) over OpenStreetMap's standard tiles, as a self-contained SVG served from a
signed URL. A search fetches about a dozen tiles, kept in memory, which OpenStreetMap's tile
usage policy allows for an application that identifies itself (Home Assistant's client does).
"""

from __future__ import annotations

import asyncio
import base64
from collections import OrderedDict
from dataclasses import dataclass
from datetime import timedelta
from html import escape
import logging
import math
import secrets
import time

from aiohttp import ClientError, ClientTimeout, web

from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.http import KEY_HASS

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
ATTRIBUTION = "© OpenStreetMap contributors"
TILE = 256  # pixels per tile
WIDTH, HEIGHT = 640, 400
MARGIN = 26
MIN_ZOOM, MAX_ZOOM = 11, 17
EARTH_M = 40_075_016.686
MAP_TTL = timedelta(minutes=30)
URL = f"/api/{DOMAIN}/stop_map/{{token}}"
_MAPS = f"{DOMAIN}_stop_maps"
_TILES = f"{DOMAIN}_map_tiles"
_VIEW = f"{DOMAIN}_stop_map_view"
_TILE_CACHE_SIZE = 96
TILE_TIMEOUT = ClientTimeout(total=10)


@dataclass(slots=True)
class View:
    """The part of the world the image shows: a zoom level and its top-left corner in pixels."""

    zoom: int
    left: float
    top: float

    def xy(self, lat: float, lon: float) -> tuple[float, float]:
        x, y = world_px(lat, lon, self.zoom)
        return x - self.left, y - self.top

    def tiles(self) -> list[tuple[int, int, float, float]]:
        """(tile x, tile y, where it goes in the image) for every tile the image covers."""
        n = 2**self.zoom
        out = []
        for ty in range(math.floor(self.top / TILE), math.floor((self.top + HEIGHT - 1) / TILE) + 1):
            if not 0 <= ty < n:
                continue
            for tx in range(math.floor(self.left / TILE), math.floor((self.left + WIDTH - 1) / TILE) + 1):
                out.append((tx % n, ty, tx * TILE - self.left, ty * TILE - self.top))
        return out


def world_px(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    """Web Mercator: where a point falls on the whole world map at this zoom, in CSS pixels."""
    size = TILE * 2**zoom
    lat_r = math.radians(max(min(lat, 85.0), -85.0))
    x = (lon + 180.0) / 360.0 * size
    y = (1.0 - math.log(math.tan(lat_r) + 1.0 / math.cos(lat_r)) / math.pi) / 2.0 * size
    return x, y


def fit(points: list[tuple[float, float]]) -> View:
    """The closest zoom that still shows every point, centred on them."""
    for zoom in range(MAX_ZOOM, MIN_ZOOM - 1, -1):
        xs, ys = zip(*(world_px(lat, lon, zoom) for lat, lon in points))
        if max(xs) - min(xs) <= WIDTH - 2 * MARGIN and max(ys) - min(ys) <= HEIGHT - 2 * MARGIN:
            break
    return View(zoom, (max(xs) + min(xs)) / 2 - WIDTH / 2, (max(ys) + min(ys)) / 2 - HEIGHT / 2)


def metres_per_px(lat: float, zoom: int) -> float:
    return EARTH_M * math.cos(math.radians(lat)) / (TILE * 2**zoom)


PIN_R = 11


def place_pins(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Where to draw each pin: on its stop, or nudged aside if it would cover an earlier one.

    Stops on opposite sides of a street are often a few metres apart; without this, the
    closer stop's number hides the other's.
    """
    gap = 2 * PIN_R + 2
    placed: list[tuple[float, float]] = []
    for x, y in points:
        spot = (x, y)
        for ring in (1, 2, 3):
            if all(math.dist(spot, p) >= gap for p in placed):
                break
            candidates = [
                (x + ring * gap * math.cos(a), y + ring * gap * math.sin(a))
                for a in (math.radians(d) for d in range(-90, 270, 45))
            ]
            free = [c for c in candidates if all(math.dist(c, p) >= gap for p in placed)
                    and PIN_R <= c[0] <= WIDTH - PIN_R and PIN_R <= c[1] <= HEIGHT - PIN_R]
            if free:
                spot = free[0]
                break
        placed.append(spot)
    return placed


def render_svg(
    view: View,
    tiles: dict[tuple[int, int], bytes],
    centre: tuple[float, float],
    radius_m: float,
    stops: list[tuple[float, float]],
) -> str:
    """The map as SVG: tiles, the search circle, and pins numbered 1… in the order given."""
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}" font-family="Roboto, Helvetica, Arial, sans-serif">',
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="#e8e4dc"/>',
    ]
    for tx, ty, x, y in view.tiles():
        if data := tiles.get((tx, ty)):
            href = "data:image/png;base64," + base64.b64encode(data).decode()
            parts.append(f'<image href="{href}" x="{x:.1f}" y="{y:.1f}" width="{TILE}" height="{TILE}"/>')

    cx, cy = view.xy(*centre)
    r = radius_m / metres_per_px(centre[0], view.zoom)
    parts.append(
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="#03a9f4" fill-opacity="0.08" '
        'stroke="#03a9f4" stroke-opacity="0.6" stroke-width="1.5" stroke-dasharray="6 4"/>'
    )
    parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="5" fill="#03a9f4" stroke="#fff" stroke-width="2"/>')

    # The farthest first, so the closest stops (the likeliest picks) are drawn on top.
    pins = place_pins([view.xy(*stop) for stop in stops])
    for number in range(len(stops), 0, -1):
        (sx, sy), (x, y) = view.xy(*stops[number - 1]), pins[number - 1]
        if (x, y) != (sx, sy):
            parts.append(
                f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{x:.1f}" y2="{y:.1f}" stroke="#c62828" stroke-width="2"/>'
                f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="3" fill="#c62828" stroke="#fff" stroke-width="1"/>'
            )
        parts.append(
            f'<g transform="translate({x:.1f} {y:.1f})">'
            f'<circle r="{PIN_R}" fill="#c62828" stroke="#fff" stroke-width="2"/>'
            f'<text y="4" text-anchor="middle" font-size="{12 if number < 10 else 10}" '
            f'font-weight="700" fill="#fff">{number}</text></g>'
        )

    text_w = len(ATTRIBUTION) * 5.2 + 8
    parts.append(
        f'<rect x="{WIDTH - text_w:.0f}" y="{HEIGHT - 16}" width="{text_w:.0f}" height="16" fill="#fff" fill-opacity="0.75"/>'
        f'<text x="{WIDTH - 4}" y="{HEIGHT - 4}" text-anchor="end" font-size="10" fill="#333">{escape(ATTRIBUTION)}</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


async def _tile(hass: HomeAssistant, zoom: int, x: int, y: int) -> bytes | None:
    cache: OrderedDict[tuple[int, int, int], bytes] = hass.data.setdefault(_TILES, OrderedDict())
    key = (zoom, x, y)
    if (data := cache.get(key)) is not None:
        cache.move_to_end(key)
        return data
    try:
        async with async_get_clientsession(hass).get(TILE_URL.format(z=zoom, x=x, y=y), timeout=TILE_TIMEOUT) as resp:
            if resp.status != 200:
                return None
            data = await resp.read()
    except (ClientError, TimeoutError):
        return None
    cache[key] = data
    while len(cache) > _TILE_CACHE_SIZE:
        cache.popitem(last=False)
    return data


async def async_stop_map_url(
    hass: HomeAssistant,
    centre: tuple[float, float],
    radius_m: float,
    stops: list[tuple[float, float]],
) -> str | None:
    """Draw the map and return a signed URL for it, or None if the base map is unreachable."""
    async_setup(hass)
    view = fit([centre, *stops])
    wanted = view.tiles()
    fetched = await asyncio.gather(*(_tile(hass, view.zoom, tx, ty) for tx, ty, _, _ in wanted))
    tiles = {(tx, ty): data for (tx, ty, _, _), data in zip(wanted, fetched) if data}
    if not tiles:
        _LOGGER.debug("No map tiles for the stop search; showing the list only")
        return None
    svg = await hass.async_add_executor_job(render_svg, view, tiles, centre, radius_m, stops)

    maps: dict[str, tuple[float, bytes]] = hass.data.setdefault(_MAPS, {})
    now = time.monotonic()
    for old in [t for t, (expires, _) in maps.items() if expires < now]:
        del maps[old]
    token = secrets.token_urlsafe(16)
    maps[token] = (now + MAP_TTL.total_seconds(), svg.encode())
    return async_sign_path(hass, URL.format(token=token), MAP_TTL)


class StopMapView(HomeAssistantView):
    """Serves the drawn maps (signed URLs, so an <img> can load them without a token header)."""

    url = URL
    name = f"api:{DOMAIN}:stop_map"

    async def get(self, request: web.Request, token: str) -> web.Response:
        found = request.app[KEY_HASS].data.get(_MAPS, {}).get(token)
        if not found or found[0] < time.monotonic():
            return web.Response(status=404)
        return web.Response(
            body=found[1], content_type="image/svg+xml", headers={"Cache-Control": "private, max-age=1800"}
        )


def async_setup(hass: HomeAssistant) -> None:
    """Register the view once. Also called from the config flow: with no stops added yet,
    the integration's async_setup hasn't run when someone searches for their first one."""
    if not hass.data.get(_VIEW):
        hass.data[_VIEW] = True
        hass.http.register_view(StopMapView())
