"""Settings-picker endpoints serve the static GTFS index, with no API key involved."""

import pytest
from flask import Flask

from blueprints.plugin import plugin_bp
from plugins.cta_bus_departures import cta_bus_departures as cta
from plugins.cta_bus_departures import gtfs_static as g
from tests.plugins.test_cta_gtfs_static import make_zip


@pytest.fixture
def async_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(g, "ensure_index_async", lambda d: calls.append(d))
    return calls


@pytest.fixture
def client(tmp_path, monkeypatch, async_calls):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setattr(cta, "DATA_DIR", str(d))
    app = Flask(__name__)
    app.register_blueprint(plugin_bp)
    return app.test_client(), str(d)


@pytest.fixture
def built(client, tmp_path):
    c, d = client
    g.build_index(str(make_zip(tmp_path / "feed.zip")), g.db_path(d), "LM")
    return c


def test_routes(built):
    r = built.get("/plugin/cta_bus_departures/routes")
    assert r.status_code == 200
    assert [x["rt"] for x in r.json] == ["8A", "22", "X9"]
    assert r.json[2]["rtclr"] == "#b71234"


def test_directions(built):
    r = built.get("/plugin/cta_bus_departures/directions?rt=22")
    assert r.json == ["Northbound", "Southbound"]


def test_stops(built):
    r = built.get("/plugin/cta_bus_departures/stops?rt=22&dir=Southbound")
    assert r.json == [{"stpid": "102", "stpnm": "Clark & Howard"},
                      {"stpid": "100", "stpnm": "Clark & Balmoral"}]


def test_unknown_route_is_empty_not_error(built):
    assert built.get("/plugin/cta_bus_departures/directions?rt=999").json == []


@pytest.mark.parametrize("url", [
    "/plugin/cta_bus_departures/directions",
    "/plugin/cta_bus_departures/stops?rt=22",
    "/plugin/cta_bus_departures/stops?dir=Northbound",
])
def test_missing_params_400(built, url):
    assert built.get(url).status_code == 400


def test_index_not_built_yet_returns_503_and_starts_build(client, async_calls):
    c, d = client
    r = c.get("/plugin/cta_bus_departures/routes")
    assert r.status_code == 503
    assert r.json["building"] is True
    assert async_calls == [d]


def test_routes_or_empty_before_build(client):
    assert cta._routes_or_empty() == []


def test_routes_or_empty_after_build(built):
    assert {r["rt"] for r in cta._routes_or_empty()} == {"8A", "22", "X9"}
