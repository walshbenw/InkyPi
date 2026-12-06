"""GTFS-Realtime parsing and data-source selection for the CTA plugin.
Feeds are built in-test with the official bindings; no network calls."""

import json

import pytest
import requests
from google.transit import gtfs_realtime_pb2 as rt

from plugins.cta_bus_departures import cta_bus_departures as cta
from plugins.cta_bus_departures import gtfs_rt
from plugins.cta_bus_departures import gtfs_static as g
from tests.plugins.test_cta_gtfs_static import make_zip

NOW = 1_800_000_000
STU = rt.TripUpdate.StopTimeUpdate


def feed(*trips, ts=NOW):
    """trips: (trip_id, route_id, [stop updates], trip_relationship)."""
    msg = rt.FeedMessage()
    msg.header.gtfs_realtime_version = "2.0"
    msg.header.timestamp = ts
    for i, (trip_id, route_id, stops, *rel) in enumerate(trips):
        e = msg.entity.add(id=str(i))
        e.trip_update.trip.trip_id = trip_id
        e.trip_update.trip.route_id = route_id
        if rel:
            e.trip_update.trip.schedule_relationship = rel[0]
        for s in stops:
            u = e.trip_update.stop_time_update.add(stop_id=s["stop"])
            if "arr" in s:
                u.arrival.time = NOW + s["arr"]
                if "delay" in s:
                    u.arrival.delay = s["delay"]
            if "dep" in s:
                u.departure.time = NOW + s["dep"]
            if "delay_only" in s:
                u.arrival.delay = s["delay_only"]
            if "rel" in s:
                u.schedule_relationship = s["rel"]
    return msg.SerializeToString()


def env(**values):
    return lambda k: values.get(k)


# ── config ───────────────────────────────────────────────────────────────────

def test_config_absent_when_no_url():
    assert gtfs_rt.RtConfig.from_env(env()) is None


def test_config_url_without_key_raises():
    with pytest.raises(gtfs_rt.RtNotConfigured):
        gtfs_rt.RtConfig.from_env(env(CTA_GTFS_RT_TRIPUPDATES_URL="https://x"))


def test_config_default_query_param():
    cfg = gtfs_rt.RtConfig.from_env(env(CTA_GTFS_RT_TRIPUPDATES_URL="https://x", CTA_GTFS_RT_KEY="k"))
    assert cfg.request_kwargs() == {"params": {"key": "k"}}


def test_config_header_mode():
    cfg = gtfs_rt.RtConfig.from_env(env(CTA_GTFS_RT_TRIPUPDATES_URL="https://x", CTA_GTFS_RT_KEY="k",
                                        CTA_GTFS_RT_KEY_MODE="header:x-api-key"))
    assert cfg.request_kwargs() == {"headers": {"x-api-key": "k"}}


@pytest.mark.parametrize("mode", ["query", "header:", "cookie:x", "nonsense"])
def test_config_bad_mode_raises(mode):
    with pytest.raises(gtfs_rt.RtNotConfigured):
        gtfs_rt.RtConfig.from_env(env(CTA_GTFS_RT_TRIPUPDATES_URL="https://x", CTA_GTFS_RT_KEY="k",
                                      CTA_GTFS_RT_KEY_MODE=mode))


# ── fetch ────────────────────────────────────────────────────────────────────

class Resp:
    def __init__(self, status=200, content=b""):
        self.status_code, self.content = status, content


class Session:
    def __init__(self, result):
        self.result, self.kwargs = result, None

    def get(self, url, **kw):
        self.kwargs = kw
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


CFG = gtfs_rt.RtConfig("https://feed.example/tu?x=1", "SECRETKEY")


def test_fetch_passes_key_and_returns_bytes():
    s = Session(Resp(200, b"abc"))
    assert gtfs_rt.fetch_feed(CFG, session=s) == b"abc"
    assert s.kwargs["params"] == {"key": "SECRETKEY"}


def test_fetch_error_does_not_leak_key():
    err = requests.ConnectionError("Max retries for url: /tu?key=SECRETKEY")
    with pytest.raises(RuntimeError) as e:
        gtfs_rt.fetch_feed(CFG, session=Session(err))
    assert "SECRETKEY" not in str(e.value)
    assert e.value.__cause__ is None and e.value.__suppress_context__


def test_fetch_http_error():
    with pytest.raises(RuntimeError, match="HTTP 403"):
        gtfs_rt.fetch_feed(CFG, session=Session(Resp(403)))


def test_fetch_rejects_oversized(monkeypatch):
    monkeypatch.setattr(gtfs_rt, "MAX_FEED_BYTES", 2)
    with pytest.raises(RuntimeError, match="too large"):
        gtfs_rt.fetch_feed(CFG, session=Session(Resp(200, b"abc")))


# ── extract ──────────────────────────────────────────────────────────────────

def test_extract_filters_and_keeps_the_right_updates():
    data = feed(
        ("T1", "22", [{"stop": "100", "arr": 300, "delay": 400}, {"stop": "101", "arr": 600}]),
        ("T2", "22", [{"stop": "100", "arr": 900}], rt.TripDescriptor.CANCELED),
        ("T3", "22", [{"stop": "100", "arr": 120, "rel": STU.SKIPPED}]),
        ("T4", "22", [{"stop": "100", "arr": -120}]),          # departed
        ("T5", "22", [{"stop": "100", "arr": -10}]),           # just now, within grace
        ("T6", "X9", [{"stop": "100", "dep": 1200}]),          # departure-only
        ("T7", "22", [{"stop": "100", "delay_only": 60}]),     # no absolute time
        ("T8", "22", [{"stop": "555", "arr": 60}]),            # not watched
    )
    got = gtfs_rt.extract_stop_times(data, {"100"}, NOW)
    assert [(x["trip_id"], x["seconds"], x["delay"]) for x in got] == [
        ("T1", 300, 400), ("T5", -10, 0), ("T6", 1200, 0),
    ]
    assert got[2]["route_id"] == "X9"


def test_extract_stale_feed_raises():
    with pytest.raises(RuntimeError, match="stale"):
        gtfs_rt.extract_stop_times(feed(ts=NOW - 3600), {"100"}, NOW)


def test_extract_garbage_raises():
    with pytest.raises(RuntimeError, match="decoded"):
        gtfs_rt.extract_stop_times(b"\xff\xff\xff not protobuf", {"100"}, NOW)


# ── build_arrivals ───────────────────────────────────────────────────────────

def test_build_arrivals_labels_and_flags():
    stop_times = [
        {"stop_id": "100", "trip_id": "T1", "route_id": "22", "seconds": 59, "delay": 0},
        {"stop_id": "100", "trip_id": "T2", "route_id": "", "seconds": 610, "delay": 300},
        {"stop_id": "200", "trip_id": "??", "route_id": "X9", "seconds": 125, "delay": 0},
    ]
    trips = {"T1": {"route": "22", "direction": "Northbound", "headsign": "Howard"},
             "T2": {"route": "22", "direction": "Southbound", "headsign": "Harrison"}}
    routes = {"22": {"rt": "22", "rtnm": "Clark", "rtclr": "#123456"}}
    out = gtfs_rt.build_arrivals(stop_times, trips, routes, "#CC0000")
    assert out["100"][0] == {"route": "22", "route_name": "Clark", "destination": "Howard",
                             "direction": "Northbound", "minutes": 0, "is_due": True,
                             "delayed": False, "color": "#123456"}
    assert (out["100"][1]["route"], out["100"][1]["minutes"], out["100"][1]["delayed"]) == ("22", 10, True)
    # Trip missing from the static index: still shown, unlabelled, default colour.
    assert out["200"][0] == {"route": "X9", "route_name": "", "destination": "", "direction": "",
                                  "minutes": 2, "is_due": False, "delayed": False, "color": "#CC0000"}


# ── plugin: source selection and end-to-end render params ───────────────────

RT_ENV = {"CTA_GTFS_RT_TRIPUPDATES_URL": "https://feed.example/tu", "CTA_GTFS_RT_KEY": "k"}
BT_PRD = [{"rt": "22", "rtdir": "Northbound", "des": "Howard (BT)", "prdctdn": "4", "dly": False}]


@pytest.fixture
def index(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    g.build_index(str(make_zip(tmp_path / "feed.zip")), g.db_path(str(d)), "LM")
    monkeypatch.setattr(cta, "DATA_DIR", str(d))
    monkeypatch.setattr(g, "ensure_index_async", lambda d: None)
    monkeypatch.setattr(cta.time, "time", lambda: NOW)
    return str(d)


@pytest.fixture
def bt_calls(monkeypatch):
    calls = []

    def fake(api_key, stop_id, route=None, top=10):
        calls.append(stop_id)
        return list(BT_PRD), "BT Stop Name"
    monkeypatch.setattr(cta, "_fetch_predictions", fake)
    return calls


@pytest.fixture
def rt_feed(monkeypatch):
    holder = {"data": feed(
        ("T1", "22", [{"stop": "100", "arr": 240}]),             # 22 NB -> Howard
        ("T3", "22", [{"stop": "100", "arr": 480, "delay": 600}]),  # 22 SB -> Harrison
    )}

    def fake(cfg, session=None, timeout=15):
        if isinstance(holder["data"], Exception):
            raise holder["data"]
        return holder["data"]
    monkeypatch.setattr(gtfs_rt, "fetch_feed", fake)
    return holder


WATCH = [{"stop_id": "100", "route_filter": "22", "direction_filter": "Northbound", "display_name": ""}]


def test_auto_uses_gtfs_when_configured(index, rt_feed, bt_calls):
    results, used = cta._collect_arrivals(WATCH, "auto", env(**RT_ENV, CTA_BUS_API_KEY="bt"), {}, 8)
    assert used == "gtfs" and bt_calls == []
    arrivals, name = results[0]
    assert name == "Clark & Balmoral"
    assert [(a["destination"], a["minutes"]) for a in arrivals] == [("Howard", 4), ("Harrison", 8)]


def test_auto_without_rt_config_uses_bustracker(index, rt_feed, bt_calls):
    results, used = cta._collect_arrivals(WATCH, "auto", env(CTA_BUS_API_KEY="bt"), {}, 8)
    assert used == "bustracker" and bt_calls == ["100"]
    assert results[0][0][0]["destination"] == "Howard (BT)"


def test_auto_falls_back_when_feed_fails(index, rt_feed, bt_calls):
    rt_feed["data"] = RuntimeError("GTFS-RT feed returned HTTP 503")
    _, used = cta._collect_arrivals(WATCH, "auto", env(**RT_ENV, CTA_BUS_API_KEY="bt"), {}, 8)
    assert used == "bustracker"


def test_auto_falls_back_before_index_is_built(index, rt_feed, bt_calls, monkeypatch):
    monkeypatch.setattr(cta, "DATA_DIR", index + "-missing")
    _, used = cta._collect_arrivals(WATCH, "auto", env(**RT_ENV, CTA_BUS_API_KEY="bt"), {}, 8)
    assert used == "bustracker"


def test_gtfs_only_raises_instead_of_falling_back(index, rt_feed, bt_calls):
    rt_feed["data"] = RuntimeError("boom")
    with pytest.raises(RuntimeError, match="GTFS-RT unavailable: boom"):
        cta._collect_arrivals(WATCH, "gtfs", env(**RT_ENV, CTA_BUS_API_KEY="bt"), {}, 8)
    assert bt_calls == []


def test_bustracker_only_skips_rt(index, rt_feed, bt_calls):
    rt_feed["data"] = AssertionError("should not fetch RT")
    _, used = cta._collect_arrivals(WATCH, "bustracker", env(**RT_ENV, CTA_BUS_API_KEY="bt"), {}, 8)
    assert used == "bustracker"


def test_no_source_at_all_raises(index, rt_feed, bt_calls):
    with pytest.raises(RuntimeError, match="No CTA data source"):
        cta._collect_arrivals(WATCH, "auto", env(), {}, 8)


class FakeDevice:
    def __init__(self, values):
        self.values = values

    def load_env_key(self, k):
        return self.values.get(k)

    def get_resolution(self):
        return (800, 480)

    def get_config(self, k):
        return "horizontal"


def render(values, settings):
    plugin = cta.CtaBusDepartures({"id": "cta_bus_departures"})
    captured = {}
    plugin.render_image = lambda dims, html, css, params: captured.update(params) or "IMG"
    assert plugin.generate_image(settings, FakeDevice(values)) == "IMG"
    return captured


def test_generate_image_filters_direction_and_min_minutes(index, rt_feed, bt_calls):
    params = render({**RT_ENV}, {"watches": json.dumps(WATCH), "min_minutes": "0"})
    group = params["stop_groups"][0]
    assert group["name"] == "Clark & Balmoral"
    assert group["subtitle"] == "Stop #100 · Rt 22 Clark · Northbound"
    assert [a["destination"] for a in group["arrivals"]] == ["Howard"]
    assert "BT" not in params["updated"]

    params = render({**RT_ENV}, {"watches": json.dumps(WATCH), "min_minutes": "5"})
    assert params["stop_groups"][0]["arrivals"] == []


def test_generate_image_marks_fallback_on_display(index, rt_feed, bt_calls):
    rt_feed["data"] = RuntimeError("down")
    params = render({**RT_ENV, "CTA_BUS_API_KEY": "bt"}, {"watches": json.dumps(WATCH)})
    assert params["updated"].endswith(" · BT")


def test_generate_image_two_watches_same_stop_are_independent(index, rt_feed, bt_calls):
    watches = [dict(WATCH[0]), dict(WATCH[0], direction_filter="Southbound")]
    params = render({**RT_ENV}, {"watches": json.dumps(watches)})
    dests = [[a["destination"] for a in grp["arrivals"]] for grp in params["stop_groups"]]
    assert dests == [["Howard"], ["Harrison"]]


def test_generate_image_requires_a_stop(index):
    with pytest.raises(RuntimeError, match="at least one stop"):
        render({**RT_ENV}, {"watches": "[]"})
