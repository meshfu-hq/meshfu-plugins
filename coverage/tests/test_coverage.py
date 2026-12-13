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


def test_link_planner_over_made_up_land(tmp_path, monkeypatch):
    """Fresnel clearance on a curved earth, the worst point, knife-edge loss and the verdict, on flat land and with a ridge."""
    import math, numpy as np, pytest as _pt
    cov = C.Coverage(str(tmp_path / "squares"))
    a = {"lat": 39.10, "lon": -98.20, "height_m": 10, "power_dbm": 22, "gain_dbi": 2}
    b = {"lat": 39.10, "lon": -98.05, "height_m": 10, "power_dbm": 22, "gain_dbi": 2}

    monkeypatch.setattr(cov, "heights", lambda lat, lon: (np.full(lat.shape, 100.0, dtype=np.float32), True))
    flat = cov.link(a, b, 915, -131)
    D = flat["distance_m"]
    assert 12800 < D < 13100                                                    # 0.15° of longitude at 39.1° N
    wave = 299.792458 / 915
    mid = math.sqrt(wave * (D / 2) * (D / 2) / D)                               # the Fresnel radius halfway: about 20.8 m
    assert abs(max(flat["profile"]["fresnel"]) - mid) < 0.5
    bulge = (D / 2) ** 2 / (2 * C.RE_K)                                         # about 2.5 m of earth bulge halfway
    assert abs(flat["worst"]["share"] - (10 - bulge) / mid) < 0.05 and not flat["worst"]["blocked"]
    assert flat["diffraction_db"] < 6 and flat["margin_db"] > 10 and flat["verdict"] in ("good", "maybe")
    assert abs(flat["fspl_db"] - (20 * math.log10(D / 1000) + 20 * math.log10(915) + 32.44)) < 0.05
    assert flat["raise_m"] > 0                                                  # 10 m masts do not clear 60% of the zone

    def ridge(lat, lon):                                                        # a 250 m ridge halfway
        h = np.full(lat.shape, 100.0, dtype=np.float32)
        h[(lon > -98.13) & (lon < -98.12)] = 350.0
        return h, True
    monkeypatch.setattr(cov, "heights", ridge)
    hill = cov.link(a, b, 915, -131)
    assert hill["worst"]["blocked"] and hill["diffraction_db"] > 20 and hill["margin_db"] < flat["margin_db"] - 20
    assert -98.13 < hill["worst"]["lon"] < -98.12 and hill["raise_m"] > 240
    tall = cov.link(dict(a, height_m=300), dict(b, height_m=300), 915, -131)    # masts above the ridge clear it
    assert not tall["worst"]["blocked"] and tall["margin_db"] > hill["margin_db"]
    with _pt.raises(C.CoverageError):
        cov.link(a, dict(a), 915, -131)


def test_link_route(client, monkeypatch):
    import numpy as np
    async def here(self, *a, **k):                                # worked out in this process, on flat land, nothing fetched
        self.heights = lambda lat, lon: (np.full(lat.shape, 50.0, dtype=np.float32), True)
        return self.link(*a, **k)
    monkeypatch.setattr(C.Coverage, "run_link", here)
    r = client.get("/api/coverage/link?alat=39.1&alon=-98.2&blat=39.1&blon=-98.1&ah=5&bh=12", headers=H)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["a"]["height_m"] == 5 and out["b"]["height_m"] == 12 and out["preset"] == "LongFast" and out["mhz"] == 915
    assert len(out["profile"]["d"]) == len(out["profile"]["ground"]) <= 202 and out["verdict"] in ("good", "maybe", "unlikely")
    assert client.get("/api/coverage/link?alat=39.1&alon=-98.2&blat=39.1&blon=-98.2", headers=H).status_code == 400


def test_the_helper_is_a_program_of_its_own_and_ends_with_meshfu(tmp_path):
    """The helper process must never be a copy of MeshFu: a copy holds the server's network port and the lock on its
    data folder, and kept them after MeshFu stopped (the next start then failed). It is started fresh, holds no
    sockets, answers several jobs, passes errors on, and ends when its pipe closes."""
    import asyncio, gzip, socket, stat, numpy as np
    open(str(tmp_path / "N39W099.hgt"), "wb").write(np.full((1201, 1201), 200, dtype=">i2").tobytes())
    listening = socket.socket()                               # stands for MeshFu's own port
    listening.bind(("127.0.0.1", 0))
    listening.listen(1)
    cov = C.Coverage(str(tmp_path))
    try:
        a, b = {"lat": 39.40, "lon": -98.60, "height_m": 5}, {"lat": 39.45, "lon": -98.50, "height_m": 5}
        out = asyncio.run(cov.run_link(a, b, 915, -131))
        assert out["terrain"] and out["verdict"] and "missing" not in out
        p = C.Coverage._proc
        assert p is not None and p.poll() is None and p.pid != os.getpid()
        assert open("/proc/%d/cmdline" % p.pid, "rb").read().split(b"\0")[-2].endswith(b"helper.py")
        kinds = [os.stat("/proc/%d/fd/%s" % (p.pid, f)).st_mode for f in os.listdir("/proc/%d/fd" % p.pid)]
        assert not any(stat.S_ISSOCK(m) for m in kinds)       # none of this process's sockets went with it
        assert asyncio.run(cov.run_link(a, b, 915, -131))["distance_m"] == out["distance_m"] and C.Coverage._proc is p   # the same helper again
        with pytest.raises(ValueError):                       # an error in the sums comes back as itself
            asyncio.run(cov.run_link(a, b, "not a number", -131))
        assert C.Coverage._proc is p and p.poll() is None
        p.kill(); p.wait(5)                                   # a helper that died is replaced at the next job
        assert asyncio.run(cov.run_link(a, b, 915, -131))["distance_m"] == out["distance_m"] and C.Coverage._proc is not p
        p = C.Coverage._proc
    finally:
        C.Coverage.close_helper()
        listening.close()
    assert C.Coverage._proc is None and p.poll() is not None  # closed with the plugin: it has ended


def test_the_helper_ends_when_no_estimate_is_asked_for(tmp_path):
    """After one estimate the helper stayed for as long as MeshFu ran, holding about 100 MB (measured on a real
    machine). It ends when nothing has been asked of it for a while, and the next estimate starts a new one."""
    import asyncio, time, numpy as np
    open(str(tmp_path / "N39W099.hgt"), "wb").write(np.full((1201, 1201), 200, dtype=">i2").tobytes())
    cov = C.Coverage(str(tmp_path))
    a, b = {"lat": 39.40, "lon": -98.60, "height_m": 5}, {"lat": 39.45, "lon": -98.50, "height_m": 5}

    async def go():
        loop = asyncio.get_running_loop()
        out = await cov.run_link(a, b, 915, -131)
        p = C.Coverage._proc
        assert p is not None and p.poll() is None and C.Coverage._timer is not None
        C.Coverage._rest(loop)                                # too soon: it stays, for the next estimate
        await asyncio.sleep(0.2)
        assert C.Coverage._proc is p and p.poll() is None
        C.Coverage._used = time.monotonic() - C.Coverage.HELPER_IDLE - 1
        C.Coverage._busy = True
        C.Coverage._rest(loop)                                # never under an estimate being worked out
        await asyncio.sleep(0.2)
        assert C.Coverage._proc is p
        C.Coverage._busy = False
        C.Coverage._rest(loop)
        for _ in range(50):
            if C.Coverage._proc is None and p.poll() is not None:
                break
            await asyncio.sleep(0.1)
        assert C.Coverage._proc is None and p.poll() is not None
        again = await cov.run_link(a, b, 915, -131)           # the next one starts a new helper
        assert again["distance_m"] == out["distance_m"] and C.Coverage._proc is not None and C.Coverage._proc is not p
    try:
        asyncio.run(go())
    finally:
        C.Coverage.close_helper()


def test_hops_counted_only_from_the_chosen_origin(client, monkeypatch, tmp_path):
    """The origin is kept even when it is outside the view or past the 30 nodes used; an origin that cannot be used is
    said so, never replaced by another node under its name; the result names the node it was counted from."""
    import time, numpy as np
    cov = C.Coverage(str(tmp_path / "squares"))
    monkeypatch.setattr(cov, "heights", lambda lat, lon: (np.full(lat.shape, 100.0, dtype=np.float32), True))
    nodes = [{"id": "a", "lat": 39.10, "lon": -98.10}, {"id": "b", "lat": 39.10, "lon": -97.95}]
    assert cov.area(nodes, [-98.3, 38.9, -97.6, 39.3], "hops", "b", range_km=20)["origin"] == "b"
    with pytest.raises(C.CoverageError):
        cov.area(nodes, [-98.3, 38.9, -97.6, 39.3], "hops", "not-there", range_km=20)
    seen = {}

    async def grab(self, nodes, bounds, mode, origin, *a, **k):
        seen.update(nodes=nodes, origin=origin)
        return {"nodes": len(nodes)}
    for m in [m for m in list(sys.modules.values()) if getattr(m, "CoverageBusy", None)] + [C]:   # the plugin's own copy of the module too
        monkeypatch.setattr(m.Coverage, "run_area", grab)
    rid = client.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
    end = time.time() + 10
    while time.time() < end and not [n for n in client.get("/api/radios/%s/nodes" % rid, headers=H).json() if n.get("lat") is not None]:
        time.sleep(0.05)
    far = next(n for n in client.get("/api/radios/%s/nodes" % rid, headers=H).json() if n.get("lat") is not None)
    view = "w=10.0&s=10.0&e=10.1&n=10.1"                                                  # nowhere near the demo nodes
    r = client.get("/api/coverage/area?%s&mode=hops&origin=%s|%s" % (view, rid, far["node_id"]), headers=H)
    assert r.status_code == 200, r.text
    assert seen["origin"] == "%s|%s" % (rid, far["node_id"]) and seen["nodes"][0]["id"] == seen["origin"]
    assert client.get("/api/coverage/area?%s&mode=hops&origin=%s|!nobody" % (view, rid), headers=H).status_code == 400


def test_estimates_are_offered_to_other_plugins(client, monkeypatch):
    """Other plugins (Coverage to TAK) read the estimates the routes last answered with: a list without pictures or
    positions, and one in full with its picture, bounds and settings. Nothing is worked out for them, and the routes
    answer exactly as before. The nodes are made up, the land is flat, nothing is fetched."""
    import base64, io, json, time, numpy as np
    from PIL import Image
    from conftest import plugin_module
    S = plugin_module("coverage", "__init__")                              # for its plain values (the legend, the limit)
    services = client.app.state.phost.services
    results, result = services[("coverage", "results")], services[("coverage", "result")]
    assert results() == [] and result(id="signal") is None

    flat = lambda lat, lon: (np.full(lat.shape, 100.0, dtype=np.float32), True)

    async def area_here(self, *a, **k):                                   # worked out in this process, on flat land
        self.heights = flat
        return self.area(*a, **k)

    async def node_here(self, *a, **k):
        self.heights = flat
        return self.estimate(*a, **k)
    mods = [m for m in list(sys.modules.values()) if getattr(m, "CoverageBusy", None)] + [C]     # the plugin's own copy of the module too
    for m in mods:
        monkeypatch.setattr(m.Coverage, "run_area", area_here)
        monkeypatch.setattr(m.Coverage, "run", node_here)

    def hear(node, lat, lon, **more):
        now = time.time()
        client.app.state.store.record_packet("sim1", {"nolog": True, "t": now, "facts": [dict({"fact": "node", "node_id": node, "long_name": node}, **more),
                                                                                         {"fact": "position", "node_id": node, "lat": lat, "lon": lon, "alt": 100, "precision": 32}]})
    hear("!a", 39.10, -98.10, hw="HELTEC_V3", role="CLIENT")
    hear("!b", 39.12, -97.95, role="ROUTER")
    view = "w=-98.3&s=38.9&e=-97.6&n=39.3"

    # one node alone, as the map asks for it: the answer is what it always was, and it is kept
    r = client.get("/api/coverage/area?%s&only=sim1|!a" % view, headers=H)
    assert r.status_code == 200, r.text
    out = r.json()
    assert set(out) == {"image", "corners", "nodes", "unknown_hw", "no_terrain", "mode", "legend", "hops", "t", "origin"} and out["nodes"] == 1
    listed = results()
    assert [x["id"] for x in listed] == ["signal:sim1|!a"] and listed[0]["nodes"] == ["sim1|!a"] and listed[0]["bounds"] == [-98.3, 38.9, -97.6, 39.3]
    assert (listed[0]["kind"], listed[0]["mode"], listed[0]["only"], listed[0]["range_km"], listed[0]["preset"], listed[0]["region"], listed[0]["t"]) == ("area", "signal", "sim1|!a", 30.0, "LongFast", "US", out["t"])
    assert "39.1" not in json.dumps(listed) and "image" not in listed[0] and "picture" not in listed[0]        # the list says neither where a node is nor shows it
    full = result(id="signal:sim1|!a")
    assert full["nodes"] == [{"id": "sim1|!a", "lat": 39.10, "lon": -98.10, "hw": "HELTEC_V3", "known_hw": True, "power_dbm": 21, "gain_dbi": 2.0, "height_m": 2.0}]
    assert full["settings"] == {"preset": "LongFast", "sensitivity_dbm": -131, "mhz": 915, "fade_db": 8.0, "receiver_height_m": 1.5, "receiver_gain_dbi": 2.0}
    assert full["legend"] == out["legend"] == S.SIGNAL_LEGEND and full["edge_alpha"] == 75 and full["bounds"] == listed[0]["bounds"] and full["unknown_hw"] == 0 and full["no_terrain"] == 0
    assert "data:image/png;base64," + full["picture"] == out["image"] and "image" not in full
    # the picture is what the list of colors and the edge say it is: full strength where the node stands, nothing far away
    pic = np.array(Image.open(io.BytesIO(base64.b64decode(full["picture"]))).convert("RGBA"))
    h, w = pic.shape[:2]
    at = pic[int((39.3 - 39.10) / 0.4 * h), int((-98.10 + 98.3) / 0.7 * w)]
    assert int(pic[..., 3].max()) == 150 and int(at[3]) == 150 and tuple(int(v) for v in at[:3]) == (239, 68, 68) and int(pic[2, w - 3, 3]) < full["edge_alpha"]
    json.dumps(full)                                                       # everything a service answers can be carried as JSON

    # all nodes, then hops from one of them: one kept for each kind of question, the newest first
    assert client.get("/api/coverage/area?" + view, headers=H).json()["nodes"] == 2
    assert client.get("/api/coverage/area?%s&mode=hops&origin=sim1|!a" % view, headers=H).json()["origin"] == "sim1|!a"
    assert [(x["id"], x["mode"], len(x["nodes"])) for x in results()] == [("hops:sim1|!a", "hops", 2), ("signal", "signal", 2), ("signal:sim1|!a", "signal", 1)]
    both = result(id="signal")
    assert [(n["id"], n["known_hw"], n["height_m"]) for n in both["nodes"]] == [("sim1|!b", False, 10.0), ("sim1|!a", True, 2.0)] and both["unknown_hw"] == 1
    assert result(id="hops:sim1|!a")["edge_alpha"] == 1 and result(id="hops:sim1|!a")["legend"][0]["label"] == "1 hop"

    # one node's own estimate (the route that answers for a single node): answered as before, kept with its own corners
    r = client.get("/api/coverage/sim1/!a", headers=H)
    assert r.status_code == 200, r.text
    one = r.json()
    assert set(one) == {"image", "corners", "terrain", "ground_m", "height_used_m", "range_km", "covered_share", "farthest_km", "assume", "t"}
    kept = result(id="node:sim1|!a")
    assert kept["kind"] == "node" and kept["legend"] == S.SIGNAL_LEGEND and kept["nodes"][0]["height_m"] == one["height_used_m"] and kept["no_terrain"] == 0
    assert kept["bounds"] == [one["corners"][0][0], one["corners"][2][1], one["corners"][1][0], one["corners"][0][1]] and kept["bounds"][0] < -98.10 < kept["bounds"][2]

    # the same question over another stretch of map is the same estimate (inputs); a node that moved makes a new one
    before = result(id="signal:sim1|!a")["inputs"]
    client.get("/api/coverage/area?w=-98.4&s=38.8&e=-97.7&n=39.4&only=sim1|!a", headers=H)
    again = result(id="signal:sim1|!a")
    assert again["inputs"] == before and again["bounds"] == [-98.4, 38.8, -97.7, 39.4] and len(results()) == 4
    hear("!a", 39.11, -98.10)
    client.get("/api/coverage/area?%s&only=sim1|!a" % view, headers=H)
    assert result(id="signal:sim1|!a")["inputs"] != before and result(id="signal:sim1|!a")["nodes"][0]["lat"] == 39.11

    # what is not an estimate is not kept: a view with no node in it, and a "come back later"
    n = len(results())
    assert client.get("/api/coverage/area?w=10.0&s=10.0&e=10.1&n=10.1", headers=H).json()["nodes"] == 0 and len(results()) == n

    for m in mods:
        async def busy(self, *a, _busy=m.CoverageBusy, **k):               # each copy of the module has its own class for "busy"
            raise _busy("An estimate is already being worked out.")
        monkeypatch.setattr(m.Coverage, "run_area", busy)
    assert client.get("/api/coverage/area?%s&only=sim1|!b" % view, headers=H).status_code == 202 and len(results()) == n

    # bounded: the newest of each kind, never more than the limit
    async def quick(self, nodes, bounds, mode, *a, **k):
        w, s, e, n_ = bounds
        return {"image": "data:image/png;base64,AAAA", "corners": [[w, n_], [e, n_], [e, s], [w, s]], "nodes": len(nodes), "unknown_hw": 0, "no_terrain": 0, "mode": mode,
                "legend": [], "hops": {}, "t": time.time(), "origin": None}
    for m in mods:
        monkeypatch.setattr(m.Coverage, "run_area", quick)
    for i in range(S.KEPT_MOST + 3):
        hear("!n%02d" % i, 39.0 + i / 100, -98.0)
        assert client.get("/api/coverage/area?%s&only=sim1|!n%02d" % (view, i), headers=H).status_code == 200
    ids = [x["id"] for x in results()]
    assert len(ids) == S.KEPT_MOST and ids[0] == "signal:sim1|!n%02d" % (S.KEPT_MOST + 2) and "signal:sim1|!n00" not in ids and "signal" not in ids
    assert result(id="signal:sim1|!n00") is None and result(id="") is None and result(id="no such") is None


def test_kept_height_squares_are_lent_to_other_plugins(client):
    """Elevation and maps for TAK uses a height square this plugin has already fetched instead of fetching it again:
    lent as the bytes of its file (another plugin's folder is not readable from a plugin in its own process)."""
    import base64, os
    square = client.app.state.phost.services[("coverage", "square")]
    folder = client.app.state.phost.ctxs["coverage"].data_dir
    data = bytes(range(256)) * (1201 * 1201 * 2 // 256) + bytes(1201 * 1201 * 2 % 256)
    with open(os.path.join(folder, "N44W073.hgt"), "wb") as fh:
        fh.write(data)
    assert base64.b64decode(square(name="N44W073")) == data
    assert square(name="N45W073") is None                                   # not kept: nothing
    assert square(name="../N44W073") is None and square(name="N44W073.hgt") is None and square() is None     # only a square's own name
