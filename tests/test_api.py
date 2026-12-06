"""Parsing tests against real TMB responses captured on 2026-12-06.

Runs without Home Assistant: api.py is loaded straight from its file.
    python -m pytest tests
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIX = Path(__file__).parent / "fixtures"

_spec = importlib.util.spec_from_file_location(
    "tmb_api", ROOT / "custom_components" / "tmb_barcelona" / "api.py"
)
api = importlib.util.module_from_spec(_spec)
sys.modules["tmb_api"] = api
_spec.loader.exec_module(api)


def load(name: str):
    return json.loads((FIX / name).read_text())


# ── metro ────────────────────────────────────────────────────────────────────


def test_metro_terminus_groups_by_travel_direction():
    # At Fondo both tracks list trajecte 0012 (towards Hospital de Bellvitge),
    # one under id_sentit 1 and one under 2. That is one direction, not two.
    out = api.parse_metro(load("metro_live_140_fondo.json"))
    assert set(out) == {"L1_2"}
    assert {a.destination for a in out["L1_2"]} <= {"Hospital de Bellvitge"}


def test_metro_shared_track_keeps_lines_apart_and_deduplicates():
    for name, lines in (("metro_live_932_shared.json", {"L9N", "L10N"}),
                        ("metro_live_914_shared.json", {"L9S", "L10S"})):
        out = api.parse_metro(load(name))
        assert {k.rsplit("_", 1)[0] for k in out} == lines, name
        for key, arrivals in out.items():
            stamps = [(a.vehicle, a.timestamp_ms) for a in arrivals]
            assert len(stamps) == len(set(stamps)), f"duplicate trains in {name} {key}"
            assert stamps == sorted(stamps, key=lambda s: s[1])
            assert len({a.destination for a in arrivals}) <= 1, f"mixed destinations in {key}"


def test_metro_merges_tracks_and_drops_duplicates_synthetic():
    traj = lambda code, dest, trains: {
        "nom_linia": "L9S", "codi_trajecte": code, "desti_trajecte": dest,
        "propers_trens": [{"codi_servei": s, "temps_arribada": t} for s, t in trains],
    }
    data = {"linies": [
        {"nom_linia": "L9S", "estacions": [
            {"id_sentit": 1, "linies_trajectes": [traj("0911", "Zona Universitària", [("7", 3000), ("8", 1000)])]},
            {"id_sentit": 2, "linies_trajectes": [traj("0911", "Zona Universitària", [("9", 2000)])]},
        ]},
        # Same station repeated under the other outer line: same trains again.
        {"nom_linia": "L10S", "estacions": [
            {"id_sentit": 1, "linies_trajectes": [traj("0911", "Zona Universitària", [("7", 3000)])]},
        ]},
    ]}
    out = api.parse_metro(data)
    assert [a.timestamp_ms for a in out["L9S_1"]] == [1000, 2000, 3000]


def test_metro_static_routes_skip_the_terminus_direction():
    fondo = api.metro_station_info(load("metro_static_140.json"))
    assert fondo.name == "Fondo"
    assert fondo.routes == {"L1_2": "Hospital de Bellvitge"}
    espanya = api.metro_station_info(load("metro_static_122.json"))
    assert espanya.routes == {"L1_1": "Fondo", "L1_2": "Hospital de Bellvitge"}
    assert espanya.line_status == {"L1": "Operatiu"}
    assert espanya.line_colors == {"L1": "#CE1126"}


# ── bus ──────────────────────────────────────────────────────────────────────


def test_bus_live_lines_and_sorted_arrivals():
    out = api.parse_bus(load("bus_live_1209.json"))
    assert set(out) == {"7", "67", "N13", "N20"}
    for arrivals in out.values():
        assert [a.timestamp_ms for a in arrivals] == sorted(a.timestamp_ms for a in arrivals)
    assert len(out["N13"]) == 2
    assert out["7"][0].destination == "Fòrum"
    assert out["7"][0].ramp_status == "SENSE_INCIDENCIA"


def test_bus_merges_trajectes_of_the_same_line():
    data = {"parades": [{"linies_trajectes": [
        {"nom_linia": "h8", "desti_trajecte": "A", "propers_busos": [{"temps_arribada": 5}]},
        {"nom_linia": "H8", "desti_trajecte": "B", "propers_busos": [{"temps_arribada": 2}]},
    ]}]}
    out = api.parse_bus(data)
    assert [(a.timestamp_ms, a.destination) for a in out["H8"]] == [(2, "B"), (5, "A")]


def test_unknown_stop_is_empty_not_an_error():
    # iTransit answers 200 + empty list for a stop that doesn't exist.
    assert api.parse_bus(load("bus_live_unknown.json")) == {}


def test_bus_static_lines_only_tmb_lines_at_this_stop():
    info = api.bus_stop_info(load("bus_static_108.json"), load("bus_corresp_108.json"), 108)
    assert info.name == "Pl Espanya - FGC"
    # corresp also lists FGC lines at the neighbouring FGC station: excluded.
    assert set(info.routes) == {"109", "46", "65", "H12", "H16", "X2"}
    assert set(info.line_colors) == set(info.routes)
    assert all(c.startswith("#") and len(c) == 7 for c in info.line_colors.values())


def test_bus_static_unknown_stop():
    assert api.bus_stop_info({"features": []}, {}, 99999) is None


def test_garbage_does_not_raise():
    for bad in (None, "", [], {"parades": None}, {"parades": [{"linies_trajectes": [{}]}]},
                {"linies": [{"estacions": [{"linies_trajectes": [{"codi_trajecte": None}]}]}]}):
        assert api.parse_bus(bad) == {} or isinstance(api.parse_bus(bad), dict)
        assert isinstance(api.parse_metro(bad), dict)


# ── route geometry (approximate vehicle positions) ───────────────────────────


def test_route_to_stop_keeps_the_whole_line_and_finds_the_stop():
    recs, stops = load("bus_recs_215.json"), load("bus_parades_215.json")
    seaward = api.routes_to_stop(recs, stops, 1103)  # V15 towards Barceloneta
    uphill = api.routes_to_stop(recs, stops, 313)  # V15 towards Av. Tibidabo
    assert set(seaward) == {2} and set(uphill) == {1}
    for routes, stop in ((seaward, 1103), (uphill, 313)):
        route = next(iter(routes.values()))
        stop_feature = next(f for f in stops["features"] if f["properties"]["CODI_PARADA"] == stop)
        lon, lat = stop_feature["geometry"]["coordinates"]
        assert api._dist(route.stop, (lat, lon)) < 60  # the stop is on the path
        assert route.stop in route.points
        assert 500 < route.stop_m < route.length - 500  # the stop is mid-line
        rec = next(f for f in recs["features"] if f["properties"]["ID_SENTIT"] == route.direction)
        whole = api._flatten(rec["geometry"])
        assert route.points[0] == whole[0] and route.points[-1] == whole[-1]  # origin to terminus
        assert route.cumulative == sorted(route.cumulative)


def test_place_walks_back_from_the_stop():
    route = api.routes_to_stop(load("bus_recs_215.json"), load("bus_parades_215.json"), 1103)[2]
    lat, lon, metres = route.place(0)
    assert metres == 0 and (lat, lon) == route.stop
    lat, lon, metres = route.place(300)  # 5 min at 12 km/h = 1 km upstream
    assert abs(metres - 1000) < 1
    assert 700 < api._dist((lat, lon), route.stop) <= 1000  # straight line ≤ along the route
    lat, lon, metres = route.place(10 * 3600)  # far away: clamped to the line's origin
    assert (lat, lon) == route.points[0] and metres == route.stop_m
    assert route.place(-60)[2] == 0  # already due: at the stop, never past it


def test_bus_arrivals_keep_direction():
    out = api.parse_bus(load("bus_live_1209.json"))
    assert out["7"][0].direction == 2


def test_bus_static_line_codes():
    info = api.bus_stop_info({"features": [{"properties": {"NOM_PARADA": "Gran Via - Balmes"}}]}, load("bus_corresp_1209.json"), 1209)
    assert info.line_codes["V15"] == 215 and info.line_codes["H12"] == 212 and info.line_codes["7"] == 7


# ── stop picker ───────────────────────────────────────────────────────────────


def test_bus_stop_index_groups_lines_and_destinations_per_stop():
    stops = {p.code: p for p in api.bus_stop_index(load("bus_stop_index.json"))}
    stop = stops[313]
    assert stop.name == "Pg de Gràcia - Gran Via"
    assert stop.lines["V15"] == {"Av. Tibidabo"} and stop.lines["7"] == {"Zona Universitària"}
    assert stops[1103].lines["V15"] == {"Barceloneta"}  # the other direction of the line
    assert 41.3 < stop.lat < 41.5 and 2.0 < stop.lon < 2.3


def test_metro_index_has_one_point_per_line_code():
    stations = {p.code: p for p in api.metro_station_index(load("metro_station_index.json"))}
    assert stations[122].name == stations[321].name == "Espanya"
    assert set(stations[122].lines) == {"L1"} and set(stations[321].lines) == {"L3"}


def test_nearest_stops_sorted_and_limited_by_radius():
    stops = api.bus_stop_index(load("bus_stop_index.json"))
    stop = next(p for p in stops if p.code == 313)
    found = api.nearest_stops(stops, stop.lat, stop.lon, 300)
    assert found[0][0].code == 313 and found[0][1] < 1
    assert [d for _, d in found] == sorted(d for _, d in found)
    assert all(d <= 300 for _, d in found) and len(found) > 1
    assert len(api.nearest_stops(stops, stop.lat, stop.lon, 5000, limit=5)) == 5
    assert api.nearest_stops(stops, 40.0, 0.0, 500) == []  # nowhere near Barcelona


def test_stop_index_ignores_malformed_features():
    data = {"features": [
        {"properties": {"CODI_PARADA": 1, "NOM_PARADA": "A", "NOM_LINIA": "V1"}, "geometry": None},
        {"properties": {"CODI_PARADA": "x", "NOM_PARADA": "B"}, "geometry": {"coordinates": [2.1, 41.4]}},
        {"properties": {"CODI_PARADA": 3, "NOM_PARADA": "C", "NOM_LINIA": "V1"}, "geometry": {"coordinates": [2.1, 41.4]}},
    ]}
    assert [p.code for p in api.bus_stop_index(data)] == [3]
    assert api.bus_stop_index(None) == []
