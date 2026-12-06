"""Static GTFS indexer for the CTA plugin. Uses a tiny synthetic feed shaped like
CTA's real one (non-standard `direction` column, headsign only in stop_times,
blank headsigns at the last stops, stop_times not grouped by trip)."""

import io
import os
import sqlite3
import zipfile

import pytest

from plugins.cta_bus_departures import gtfs_static as g

ROUTES = """agency_id,route_id,route_short_name,route_long_name,route_type,route_url,route_color,route_text_color
1,22,22,Clark,3,,99999C,ffffff
1,X9,X9,Ashland Express,3,,b71234,ffffff
1,8A,8A,South Halsted,3,,,ffffff
1,Red,Red,Red Line,1,,c60c30,ffffff
"""
TRIPS = """route_id,service_id,trip_id,direction_id,block_id,shape_id,direction,wheelchair_accessible,schd_trip_id
22,1,T1,1,b,S1,North,1,1
22,1,T2,1,b,S1,North,1,2
22,1,T3,0,b,S2,South,1,3
X9,1,T4,0,b,S3,South,1,4
Red,1,R1,0,b,S9,0,1,9
"""
# Interleaved trips on purpose; T1's last stop has a blank headsign.
STOP_TIMES = """trip_id,arrival_time,departure_time,stop_id,stop_sequence,stop_headsign,pickup_type,shape_dist_traveled
T1,08:00:00,08:00:00,100,1,Howard,0,0
T3,08:00:00,08:00:00,102,1,Harrison,0,0
T1,08:05:00,08:05:00,101,2,Howard,0,1
T2,09:00:00,09:00:00,100,1,Howard,0,0
T1,08:10:00,08:10:00,102,3,,0,2
T3,08:05:00,08:05:00,100,2,Harrison,0,1
T4,08:00:00,08:00:00,200,1,95th,0,0
R1,08:00:00,08:00:00,900,1,95th/Dan Ryan,0,0
"""
STOPS = """stop_id,stop_code,stop_name,stop_desc,stop_lat,stop_lon,location_type,parent_station,wheelchair_boarding
100,100,"Clark & Balmoral",,0,0,0,,1
101,101,Clark & Foster,,0,0,0,,1
102,102,Clark & Howard,,0,0,0,,1
200,200,Ashland & 95th,,0,0,0,,1
900,900,95th/Dan Ryan,,0,0,1,,1
999,999,Unused Stop,,0,0,0,,1
"""


def make_zip(path):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("routes.txt", ROUTES)
        zf.writestr("trips.txt", TRIPS)
        zf.writestr("stop_times.txt", STOP_TIMES)
        # Real exports sometimes carry a UTF-8 BOM.
        zf.writestr("stops.txt", "﻿" + STOPS)
    return path


def zip_bytes(tmp_path):
    return open(make_zip(tmp_path / "src.zip"), "rb").read()


@pytest.fixture
def data_dir(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    g.build_index(str(make_zip(tmp_path / "feed.zip")), g.db_path(str(d)), "Tue, 10 Nov 2026 18:22:24 GMT")
    return str(d)


@pytest.fixture(autouse=True)
def reset_failure_backoff(monkeypatch):
    monkeypatch.setattr(g, "_last_failure", None)


# ── fake HTTP ────────────────────────────────────────────────────────────────

class FakeResponse:
    def __init__(self, status, body=b"", headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i:i + chunk_size]


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, headers=None, **kw):
        self.calls.append(headers or {})
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


# ── build ────────────────────────────────────────────────────────────────────

def test_only_bus_routes_are_indexed(data_dir):
    assert [r["rt"] for r in g.get_routes(data_dir)] == ["8A", "22", "X9"]


def test_route_color_and_default(data_dir):
    routes = {r["rt"]: r for r in g.get_routes(data_dir)}
    assert routes["X9"] == {"rt": "X9", "rtnm": "Ashland Express", "rtclr": "#b71234"}
    assert routes["8A"]["rtclr"] == "#CC0000"


def test_directions_are_normalised_to_bus_tracker_names(data_dir):
    assert g.get_directions(data_dir, "22") == ["Northbound", "Southbound"]


def test_stops_in_travel_order_with_names(data_dir):
    assert g.get_stops(data_dir, "22", "Northbound") == [
        {"stpid": "100", "stpnm": "Clark & Balmoral"},
        {"stpid": "101", "stpnm": "Clark & Foster"},
        {"stpid": "102", "stpnm": "Clark & Howard"},
    ]


def test_unused_and_rail_stops_are_dropped(data_dir):
    conn = sqlite3.connect(g.db_path(data_dir))
    ids = {r[0] for r in conn.execute("SELECT stop_id FROM stops")}
    assert ids == {"100", "101", "102", "200"}


def test_trip_headsign_skips_blank_final_stop(data_dir):
    assert g.get_trip(data_dir, "T1") == {"route": "22", "direction": "Northbound", "headsign": "Howard"}
    assert g.get_trip(data_dir, "T3")["headsign"] == "Harrison"


def test_unknown_and_rail_trips_return_none(data_dir):
    assert g.get_trip(data_dir, "nope") is None
    assert g.get_trip(data_dir, "R1") is None


def test_meta_records_last_modified(data_dir):
    assert g.get_meta(data_dir)["last_modified"] == "Tue, 10 Nov 2026 18:22:24 GMT"


def test_queries_before_first_build_raise_not_ready(tmp_path):
    with pytest.raises(g.IndexNotReady):
        g.get_routes(str(tmp_path))


def test_failed_build_leaves_existing_index(data_dir, tmp_path):
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("routes.txt", ROUTES)  # missing trips.txt
    with pytest.raises(KeyError):
        g.build_index(str(bad), g.db_path(data_dir))
    assert [r["rt"] for r in g.get_routes(data_dir)] == ["8A", "22", "X9"]
    assert not os.path.exists(g.db_path(data_dir) + ".tmp")


@pytest.mark.parametrize("raw,expected", [
    ("North", "Northbound"), ("West", "Westbound"), ("0", "0"), ("", ""), (None, ""),
])
def test_normalize_direction(raw, expected):
    assert g.normalize_direction(raw) == expected


# ── ensure_index ─────────────────────────────────────────────────────────────

def test_first_run_downloads_builds_and_deletes_zip(tmp_path):
    d = str(tmp_path / "data")
    session = FakeSession(FakeResponse(200, zip_bytes(tmp_path), {"Last-Modified": "LM1"}))
    assert g.ensure_index(d, session=session, now=1000) is True
    assert session.calls == [{}]
    assert g.get_meta(d)["last_modified"] == "LM1"
    assert sorted(os.listdir(d)) == [g.DB_NAME]


def test_skips_network_within_check_interval(data_dir):
    session = FakeSession(AssertionError("should not be called"))
    last = float(g.get_meta(data_dir)["last_checked"])
    assert g.ensure_index(data_dir, session=session, now=last + 60) is False
    assert session.calls == []


def test_not_modified_sends_conditional_header_and_bumps_check(data_dir):
    session = FakeSession(FakeResponse(304))
    later = float(g.get_meta(data_dir)["last_checked"]) + g.CHECK_INTERVAL_S + 1
    assert g.ensure_index(data_dir, session=session, now=later) is False
    assert session.calls == [{"If-Modified-Since": "Tue, 10 Nov 2026 18:22:24 GMT"}]
    assert float(g.get_meta(data_dir)["last_checked"]) == int(later)


def test_newer_feed_rebuilds(data_dir, tmp_path):
    session = FakeSession(FakeResponse(200, zip_bytes(tmp_path), {"Last-Modified": "LM2"}))
    later = float(g.get_meta(data_dir)["last_checked"]) + g.CHECK_INTERVAL_S + 1
    assert g.ensure_index(data_dir, session=session, now=later) is True
    assert g.get_meta(data_dir)["last_modified"] == "LM2"


def test_download_failure_keeps_index_and_backs_off(data_dir):
    later = float(g.get_meta(data_dir)["last_checked"]) + g.CHECK_INTERVAL_S + 1
    failing = FakeSession(FakeResponse(503))
    assert g.ensure_index(data_dir, session=failing, now=later) is False
    assert g.get_routes(data_dir)  # still served
    assert not os.path.exists(os.path.join(data_dir, g.ZIP_NAME + ".part"))

    # Within the retry window: no second request.
    again = FakeSession(AssertionError("should not be called"))
    assert g.ensure_index(data_dir, session=again, now=later + 60) is False
    assert again.calls == []


def test_corrupt_download_keeps_index(data_dir):
    later = float(g.get_meta(data_dir)["last_checked"]) + g.CHECK_INTERVAL_S + 1
    session = FakeSession(FakeResponse(200, b"not a zip", {"Last-Modified": "LM3"}))
    assert g.ensure_index(data_dir, session=session, now=later) is False
    assert g.get_meta(data_dir)["last_modified"] == "Tue, 10 Nov 2026 18:22:24 GMT"
    assert not os.path.exists(g.db_path(data_dir) + ".tmp")


def test_concurrent_call_returns_immediately(data_dir):
    g._build_lock.acquire()
    try:
        assert g.ensure_index(data_dir, session=FakeSession(AssertionError()), now=0) is False
    finally:
        g._build_lock.release()


def test_route_sort_key_orders_like_cta():
    ids = ["X9", "111A", "8A", "22", "N5", "8", "81W", "J14"]
    assert sorted(ids, key=g._route_sort_key) == ["8", "8A", "22", "81W", "111A", "J14", "N5", "X9"]
