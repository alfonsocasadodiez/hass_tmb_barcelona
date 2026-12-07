"""GTFS timetable and GTFS-Realtime tests: a small made-up network, and real FGC captures (2026-12-06).

Runs without Home Assistant: the modules are loaded as a bare package.
    python -m pytest tests
"""

from __future__ import annotations

from datetime import date, datetime
import importlib
from pathlib import Path
import struct
import sys
import types
import zipfile
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIX = Path(__file__).parent / "fixtures"

_pkg = types.ModuleType("tmb_pkg")
_pkg.__path__ = [str(ROOT / "custom_components" / "tmb_barcelona")]
sys.modules.setdefault("tmb_pkg", _pkg)
gtfs = importlib.import_module("tmb_pkg.gtfs")
rt = importlib.import_module("tmb_pkg.gtfs_rt")

TZ = ZoneInfo("Europe/Madrid")


def ts(day: date, hhmm: str) -> int:
    """Epoch seconds of a local time on a (DST-free) day; '25:10' is past midnight."""
    h, m = map(int, hhmm.split(":"))
    return int(datetime(day.year, day.month, day.day, tzinfo=TZ).timestamp()) + h * 3600 + m * 60


# ── a tiny protobuf writer, enough for GTFS-Realtime ─────────────────────────


def _varint(n: int) -> bytes:
    n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def f_int(num: int, value: int) -> bytes:
    return _varint(num << 3) + _varint(value)


def f_bytes(num: int, value: bytes | str) -> bytes:
    data = value.encode() if isinstance(value, str) else value
    return _varint(num << 3 | 2) + _varint(len(data)) + data


def f_float(num: int, value: float) -> bytes:
    return _varint(num << 3 | 5) + struct.pack("<f", value)


def stu(stop_id: str | None = None, *, seq: int | None = None, time: int | None = None, delay: int | None = None, skipped: bool = False) -> bytes:
    event = (f_int(1, delay) if delay is not None else b"") + (f_int(2, time) if time is not None else b"")
    return f_bytes(2, (
        (f_int(1, seq) if seq is not None else b"")
        + (f_bytes(2, event) if event else b"")
        + (f_bytes(4, stop_id) if stop_id else b"")
        + (f_int(5, 1) if skipped else b"")
    ))


def trip_update(trip_id: str, *stops: bytes, start_date: str | None = None, canceled: bool = False, vehicle: str | None = None) -> bytes:
    descriptor = f_bytes(1, trip_id) + (f_bytes(3, start_date) if start_date else b"") + (f_int(4, 3) if canceled else b"")
    body = f_bytes(1, descriptor) + b"".join(stops) + (f_bytes(3, f_bytes(2, vehicle)) if vehicle else b"")
    return f_bytes(2, f_bytes(1, trip_id) + f_bytes(3, body))


def feed(*entities: bytes) -> bytes:
    return f_bytes(1, f_bytes(1, "2.0")) + b"".join(entities)


# ── the made-up network ───────────────────────────────────────────────────────
#
# Line X1 runs A -> B -> C (north to south) and back, with no direction_id or
# headsign. Station B has two platforms. Service WD runs on weekdays.

DAY = date(2026, 12, 7)  # a Monday

FILES = {
    "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\n1,Test,http://x,Europe/Madrid\n",
    "routes.txt": "route_id,route_short_name,route_long_name,route_type,route_color\nr1,X1,A - C,2,FF0000\nr2,Y2,Other,3,\n",
    "stops.txt": (
        "stop_id,stop_code,stop_name,stop_lat,stop_lon,location_type,parent_station\n"
        "A,,Alpha,41.40,2.17,0,\n"
        "B,77,Bravo,41.39,2.17,1,\n"
        "B1,,Bravo,41.39,2.1701,0,B\n"
        "B2,,Bravo,41.39,2.1699,0,B\n"
        "C,,Charlie,41.38,2.17,0,\n"
        "001209,1209,Gran Via,41.385,2.16,0,\n"
    ),
    "trips.txt": (
        "route_id,service_id,trip_id,shape_id\n"
        "r1,WD,south1,sh1\n"
        "r1,WD,south2,sh1\n"
        "r1,WD,north1,sh2\n"
        "r1,WD,late,sh1\n"
        "r2,WD,y1,\n"
    ),
    "stop_times.txt": (
        "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
        "south1,08:00:00,08:00:00,A,1\nsouth1,08:10:00,08:10:00,B1,2\nsouth1,08:20:00,08:20:00,C,3\n"
        "south2,08:30:00,08:30:00,A,1\nsouth2,08:40:00,08:40:00,B1,2\nsouth2,08:50:00,08:50:00,C,3\n"
        "north1,08:05:00,08:05:00,C,1\nnorth1,08:15:00,08:15:00,B2,2\nnorth1,08:25:00,08:25:00,A,3\n"
        "late,24:50:00,24:50:00,A,1\nlate,25:00:00,25:00:00,B1,2\nlate,25:10:00,25:10:00,C,3\n"
        "y1,08:12:00,08:12:00,001209,1\ny1,08:22:00,08:22:00,A,2\n"
    ),
    "calendar.txt": (
        "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
        "WD,1,1,1,1,1,0,0,20260101,20271231\n"
    ),
    "calendar_dates.txt": "service_id,date,exception_type\nWD,20261208,2\n",
    "shapes.txt": (
        "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence\n"
        "sh1,41.40,2.17,1\nsh1,41.39,2.17,2\nsh1,41.38,2.17,3\n"
        "sh2,41.38,2.17,1\nsh2,41.39,2.17,2\nsh2,41.40,2.17,3\n"
    ),
}


@pytest.fixture(scope="module")
def static(tmp_path_factory) -> gtfs.GtfsStatic:
    path = tmp_path_factory.mktemp("gtfs") / "feed.zip"
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in FILES.items():
            zf.writestr(name, text)
    return gtfs.GtfsStatic(str(path))


def keys(result: dict) -> dict[str, list[tuple[str, bool]]]:
    """{key: [(HH:MM, realtime), ...]} for readable asserts."""
    return {
        k: [(datetime.fromtimestamp(a.timestamp_ms / 1000, TZ).strftime("%H:%M"), a.realtime) for a in v]
        for k, v in result.items()
    }


# ── realtime decoding ─────────────────────────────────────────────────────────


def test_trip_update_fields():
    data = feed(
        trip_update("t1", stu("A", seq=1, time=1000), stu("B", seq=2, delay=-30), stu("C", seq=3, skipped=True), start_date="20261207", vehicle="1517"),
        trip_update("t2", canceled=True),
    )
    t1, t2 = rt.parse_trip_updates(data)
    assert (t1.trip_id, t1.start_date, t1.vehicle, t1.canceled) == ("t1", "20261207", "1517", False)
    assert [(s.stop_id, s.sequence, s.time, s.delay, s.skipped) for s in t1.stops] == [
        ("A", 1, 1000, None, False),
        ("B", 2, None, -30, False),  # negative int32, sent as a 10-byte varint
        ("C", 3, None, None, True),
    ]
    assert t2.canceled


def test_vehicle_position_floats():
    entity = f_bytes(2, f_bytes(1, "v") + f_bytes(4, f_bytes(1, f_bytes(1, "trip9")) + f_bytes(2, f_float(1, 41.5) + f_float(2, 2.25)) + f_bytes(7, "PC1")))
    (pos,) = rt.parse_vehicle_positions(feed(entity))
    assert (pos.trip_id, pos.latitude, pos.longitude, pos.stop_id) == ("trip9", 41.5, 2.25, "PC1")


def test_not_a_feed():
    with pytest.raises(rt.FeedError):
        rt.parse_trip_updates(b"<html>Service unavailable</html>")


def test_real_fgc_captures():
    updates = rt.parse_trip_updates((FIX / "fgc_trip_updates.pb").read_bytes())
    assert len(updates) == 23
    first = updates[0]
    assert first.trip_id == "6c4bdae602743511a607801016|6a2dc6e303"
    assert [s.stop_id for s in first.stops[:3]] == ["PC1", "PR1", "GR1"]
    assert first.stops[0].time == 1796596800
    positions = rt.parse_vehicle_positions((FIX / "fgc_vehicle_positions.pb").read_bytes())
    assert len(positions) == 21
    assert positions[0].stop_id == "BN2"
    assert abs(positions[0].latitude - 41.39775) < 1e-4


# ── timetable ─────────────────────────────────────────────────────────────────


def test_directions_and_headsigns_are_inferred(static):
    trips = {t.id: t for t in static.trips}
    # The longest X1 trip sets direction 0; the reverse one is 1.
    assert trips["south1"].direction == trips["late"].direction != trips["north1"].direction
    assert (trips["south1"].headsign, trips["north1"].headsign) == ("Charlie", "Alpha")


def test_stop_index_groups_platforms_and_leaves_out_terminating_trips(static):
    index = {p.code: p for p in static.stop_index()}
    assert index["B"].lines == {"X1": {"Charlie", "Alpha"}}
    # At A, north1 ends: only southbound departures (and Y2, which ends at A, doesn't count).
    assert index["A"].lines == {"X1": {"Charlie"}}
    assert "C" in index and index["C"].lines == {"X1": {"Alpha"}}


def test_resolve(static):
    assert static.resolve("b") == "B"
    assert static.resolve("B1") == "B"  # a platform resolves to its station
    assert static.resolve("77") == "B"  # public stop code
    assert static.resolve("1209") == "001209"  # AMB code without its zeros
    assert static.resolve("nope") is None


def test_timetable_arrivals_per_direction(static):
    now = ts(DAY, "08:01")
    result = keys(gtfs.arrivals(static, None, "B", now, per_direction=True))
    assert result == {
        "X1_1": [("08:10", False), ("08:40", False)],
        "X1_2": [("08:15", False)],
    }


def test_trips_after_midnight_belong_to_the_day_before(static):
    # Tuesday 8th has no service, but Monday's 25:00 run reaches B at 01:00 on Tuesday.
    now = ts(DAY, "24:40")
    result = keys(gtfs.arrivals(static, None, "B", now, per_direction=False))
    assert result == {"X1": [("01:00", False)]}


def test_calendar_exception_removes_service(static):
    now = ts(date(2026, 12, 8), "07:55")
    assert gtfs.arrivals(static, None, "B", now, per_direction=False) == {}


def test_realtime_overrides_delays_and_drops(static):
    now = ts(DAY, "08:01")
    realtime = gtfs.Realtime({
        # south1 is running 3 min late (said at A, before B): propagated.
        "south1": rt.parse_trip_updates(feed(trip_update("south1", stu("A", time=ts(DAY, "08:03")))))[0],
        # north1 has an exact time at platform B2.
        "north1": rt.parse_trip_updates(feed(trip_update("north1", stu("B2", time=ts(DAY, "08:17")), vehicle="9")))[0],
        # south2 is cancelled.
        "south2": rt.parse_trip_updates(feed(trip_update("south2", canceled=True)))[0],
    })
    result = gtfs.arrivals(static, realtime, "B", now, per_direction=True)
    assert keys(result) == {"X1_1": [("08:13", True)], "X1_2": [("08:17", True)]}
    assert result["X1_2"][0].vehicle == "9"


def test_a_delay_beats_a_time_a_day_off(static):
    # Renfe: the next stop's time is 24 h out, its delay (+4 min) is right.
    now = ts(DAY, "08:01")
    update = rt.parse_trip_updates(
        feed(trip_update("south1", stu("B1", time=ts(DAY, "08:14") + 86400, delay=240)))
    )[0]
    result = keys(gtfs.arrivals(static, gtfs.Realtime({"south1": update}), "B", now, per_direction=True))
    assert result["X1_1"][0] == ("08:14", True)


def test_realtime_past_the_stop_means_gone(static):
    now = ts(DAY, "08:12")
    late_south1 = rt.parse_trip_updates(feed(trip_update("south1", stu("C", seq=3, time=ts(DAY, "08:21")))))[0]
    result = gtfs.arrivals(static, gtfs.Realtime({"south1": late_south1}), "B", now, per_direction=True)
    assert "08:10" not in [t for t, _ in keys(result).get("X1_1", [])]


def test_skipped_stop_is_dropped(static):
    now = ts(DAY, "08:01")
    update = rt.parse_trip_updates(feed(trip_update("south1", stu("B1", seq=2, skipped=True))))[0]
    result = keys(gtfs.arrivals(static, gtfs.Realtime({"south1": update}), "B", now, per_direction=True))
    assert result["X1_1"] == [("08:40", False)]


def test_start_date_one_day_off_is_accepted_when_times_agree(static):
    # AMB dates after-midnight trips by the calendar day.
    now = ts(DAY, "24:40")
    update = rt.parse_trip_updates(
        feed(trip_update("late", stu("B1", time=ts(DAY, "25:02")), start_date="20261208"))
    )[0]
    result = keys(gtfs.arrivals(static, gtfs.Realtime({"late": update}), "B", now, per_direction=False))
    assert result == {"X1": [("01:02", True)]}


def test_gps_position_is_attached(static):
    now = ts(DAY, "08:01")
    position = rt.VehiclePosition("south1", 41.395, 2.17, "train7")
    result = gtfs.arrivals(static, gtfs.Realtime({}, {"south1": position}), "B", now, per_direction=True)
    first = result["X1_1"][0]
    assert first.position == (41.395, 2.17)
    assert first.vehicle == "train7"


def test_stop_info_and_routes(static):
    route = static.routes_to_stop("B", per_direction=True)
    assert set(route) == {"X1_1", "X1_2"}
    path = route["X1_1"][1]
    # B sits halfway along the 2.2 km shape.
    assert 1000 < path.stop_m < 1250 and 2100 < path.length < 2300
    assert path.metres_to_stop(41.40, 2.17) == pytest.approx(path.stop_m, abs=1)


def test_filter_feed(static, tmp_path):
    src = tmp_path / "all.zip"
    with zipfile.ZipFile(src, "w") as zf:
        for name, text in FILES.items():
            zf.writestr(name, text.replace("r2,Y2", "99r2,Y2").replace("r2,WD", "99r2,WD"))
    dst = tmp_path / "x1.zip"
    gtfs.filter_feed(str(src), str(dst), "r")
    kept = gtfs.GtfsStatic(str(dst))
    assert [r.name for r in kept.routes.values()] == ["X1"]
    assert "001209" not in kept.stops  # only Y2 used it
    assert {"A", "B", "B1", "B2", "C"} <= set(kept.stops)  # station B kept for its platforms
    assert len(kept.trips) == 4
