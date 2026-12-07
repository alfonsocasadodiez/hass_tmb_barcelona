"""The stop search map: zoom and framing, tile coverage, and the SVG it draws.

Runs without Home Assistant: the few HA names stop_map imports are stubbed.
    python -m pytest tests
"""

from __future__ import annotations

import importlib
from pathlib import Path
import re
import sys
import types

ROOT = Path(__file__).resolve().parents[1]

for name, attrs in {
    "homeassistant": {},
    "homeassistant.components": {},
    "homeassistant.components.http": {"HomeAssistantView": object},
    "homeassistant.components.http.auth": {"async_sign_path": None},
    "homeassistant.core": {"HomeAssistant": object},
    "homeassistant.helpers": {},
    "homeassistant.helpers.aiohttp_client": {"async_get_clientsession": None},
    "homeassistant.helpers.http": {"KEY_HASS": "hass"},
}.items():
    if name not in sys.modules:
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        sys.modules[name] = mod

_pkg = types.ModuleType("tmb_pkg")
_pkg.__path__ = [str(ROOT / "custom_components" / "tmb_barcelona")]
sys.modules.setdefault("tmb_pkg", _pkg)
sm = importlib.import_module("tmb_pkg.stop_map")

PL_CATALUNYA = (41.3874, 2.1686)
NEARBY = [(41.3870, 2.1695), (41.3880, 2.1675), (41.3866, 2.1700)]  # within ~150 m


def _inside(view, lat, lon):
    x, y = view.xy(lat, lon)
    return sm.MARGIN - 1 <= x <= sm.WIDTH - sm.MARGIN + 1 and sm.MARGIN - 1 <= y <= sm.HEIGHT - sm.MARGIN + 1


def test_world_px_origin():
    assert sm.world_px(0, 0, 0) == (128.0, 128.0)


def test_close_stops_get_the_closest_zoom():
    view = sm.fit([PL_CATALUNYA, *NEARBY])
    assert view.zoom == sm.MAX_ZOOM
    assert all(_inside(view, *p) for p in [PL_CATALUNYA, *NEARBY])


def test_spread_stops_zoom_out_until_they_fit():
    far = [(41.3874, 2.1450), (41.3990, 2.1686), (41.3760, 2.1900)]  # ~2 km around
    view = sm.fit([PL_CATALUNYA, *far])
    assert view.zoom < sm.MAX_ZOOM
    assert all(_inside(view, *p) for p in [PL_CATALUNYA, *far])
    # One level closer would not fit.
    closer = sm.View(view.zoom + 1, 0, 0)
    xs = [sm.world_px(*p, closer.zoom)[0] for p in [PL_CATALUNYA, *far]]
    ys = [sm.world_px(*p, closer.zoom)[1] for p in [PL_CATALUNYA, *far]]
    assert max(xs) - min(xs) > sm.WIDTH - 2 * sm.MARGIN or max(ys) - min(ys) > sm.HEIGHT - 2 * sm.MARGIN


def test_tiles_cover_the_whole_image():
    view = sm.fit([PL_CATALUNYA, *NEARBY])
    tiles = view.tiles()
    for px in range(0, sm.WIDTH, 32):
        for py in range(0, sm.HEIGHT, 32):
            assert any(x <= px < x + sm.TILE and y <= py < y + sm.TILE for _, _, x, y in tiles)
    assert len(tiles) <= 12


def test_svg_has_numbered_pins_with_the_closest_on_top():
    view = sm.fit([PL_CATALUNYA, *NEARBY])
    tiles = {(tx, ty): b"\x89PNG" for tx, ty, _, _ in view.tiles()}
    svg = sm.render_svg(view, tiles, PL_CATALUNYA, 400, NEARBY)
    numbers = re.findall(r'fill="#fff">(\d+)</text>', svg)
    assert numbers == ["3", "2", "1"]  # drawn last = on top
    assert svg.count("data:image/png;base64,") == len(tiles)
    assert "OpenStreetMap contributors" in svg
    assert svg.startswith("<svg") and svg.endswith("</svg>")


def test_missing_tiles_leave_a_plain_background():
    view = sm.fit([PL_CATALUNYA, *NEARBY])
    svg = sm.render_svg(view, {}, PL_CATALUNYA, 400, NEARBY)
    assert "<image" not in svg and 'fill="#e8e4dc"' in svg


def test_pins_on_top_of_each_other_are_nudged_apart():
    points = [(100.0, 100.0), (103.0, 101.0), (300.0, 300.0)]
    pins = sm.place_pins(points)
    assert pins[0] == points[0] and pins[2] == points[2]  # free spots stay put
    assert pins[1] != points[1]
    import math
    assert all(math.dist(a, b) >= 2 * sm.PIN_R for i, a in enumerate(pins) for b in pins[i + 1:])
