import os, sys

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

from conftest import plugin_module
C = plugin_module("coverage", "coverage")

H = {"Authorization": "Bearer tok"}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        yield c


def test_coverage_estimate_on_made_up_land(client, monkeypatch, tmp_path):
    import numpy as np
    cov = C.Coverage(str(tmp_path / "squares"))

    def flat(lat, lon):                               # level ground at 100 m
        return np.full(lat.shape, 100.0, dtype=np.float32), True

    def ridge(lat, lon):                              # the same, with a 400 m wall a few kilometers to the north
        h = np.full(lat.shape, 100.0, dtype=np.float32)
        h[(lat > 39.14) & (lat < 39.15)] = 500.0
        return h, True
    a = cov.assume({"hw": "HELTEC_V3", "role": "CLIENT"})
    assert a["power_dbm"] == 21 and a["known_hw"] and a["height_m"] == 2.0 and cov.assume({"hw": "something new", "role": "ROUTER"})["height_m"] == 10.0
    monkeypatch.setattr(cov, "heights", flat)
    open_land = cov.estimate(39.1, -98.1, a, 30)
    monkeypatch.setattr(cov, "heights", ridge)
    cov._done.clear()
    walled = cov.estimate(39.1, -98.1, a, 30)
    assert open_land["image"].startswith("data:image/png;base64,") and len(open_land["corners"]) == 4 and 0.1 < open_land["covered_share"] <= 1
    assert walled["covered_share"] < open_land["covered_share"] * 0.9                                  # the wall shadows the land behind it
    strong = cov.estimate(39.1, -98.1, cov.assume({"hw": "STATION_G2", "role": "ROUTER"}), 30)
    assert strong["covered_share"] > walled["covered_share"] and strong["assume"]["power_dbm"] == 30   # more power and a mast reach further
    assert float(C.knife_edge_db(np.array([-2.0]))[0]) == 0 and 6 < float(C.knife_edge_db(np.array([0.0]))[0]) < 6.1 and float(C.knife_edge_db(np.array([2.0]))[0]) > 18
    assert C.tile_name(39.5, -98.5) == ("N39", "N39W099") and C.tile_name(-0.5, 10.2) == ("S01", "S01E010")
    nodes = [{"id": "a", "lat": 39.10, "lon": -98.10, "hw": "HELTEC_V3", "role": "CLIENT"}, {"id": "b", "lat": 39.10, "lon": -97.95, "hw": "HELTEC_V3", "role": "CLIENT"},
             {"id": "c", "lat": 39.10, "lon": -97.80, "hw": "HELTEC_V3", "role": "CLIENT"}, {"id": "far", "lat": 39.9, "lon": -96.5, "hw": None, "role": None}]
    monkeypatch.setattr(cov, "heights", flat)
    cov._done.clear()
    cloud = cov.area(nodes, [-98.3, 38.9, -97.6, 39.3], "signal", range_km=20)
    assert cloud["nodes"] == 4 and cloud["unknown_hw"] == 1 and cloud["legend"][0]["label"] == "edge" and cloud["corners"][0] == [-98.3, 39.3]
    hops = cov.area(nodes, [-98.3, 38.9, -97.6, 39.3], "hops", "a", range_km=20)
    assert hops["hops"] == {"a": 0, "b": 1, "c": 2} and [l["label"] for l in hops["legend"]] == ["1 hop", "2 hops", "3 hops"]            # a chain: each node reaches only the next
    import pytest as _pt
    with _pt.raises(C.CoverageError):
        cov.area(nodes, [-120, 30, -90, 50])                                    # far too large an area to estimate
    assert client.get("/api/coverage", headers=H).json()["options"]["range_km"] == "30"


def test_squares_are_fetched_through_the_plugin_and_only_then(tmp_path):
    """The helper process never downloads: it lists what is missing, and the plugin fetches it (ctx.fetch) and asks again."""
    import gzip, numpy as np
    got = []

    def fetch(url):
        got.append(url)
        return gzip.compress(np.full((1201, 1201), 200, dtype=">i2").tobytes())
    helper = C.Coverage(str(tmp_path))                     # as in the helper process: no fetch
    assert helper._tile(39.5, -98.5) is None and helper.missing == {("N39", "N39W099")}
    main = C.Coverage(str(tmp_path), fetch=fetch)
    main.download("N39", "N39W099")
    assert got and got[0].endswith("/N39/N39W099.hgt.gz") and os.path.isfile(str(tmp_path / "N39W099.hgt"))
    assert C.Coverage(str(tmp_path))._tile(39.5, -98.5) is not None

    def gone(url):
        raise RuntimeError("HTTP Error 404: Not Found")
    C.Coverage(str(tmp_path), fetch=gone).download("N00", "N00W160")    # open sea: remembered, not asked again
    assert os.path.isfile(str(tmp_path / "N00W160.hgt.none"))
