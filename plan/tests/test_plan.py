"""Plan and print: plan, save, print, cut map exports, send a route as waypoints. (moved from MeshFu's own tests)"""
import io, json, sqlite3, sys, time, zipfile
import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config
from conftest import plugin_module
_M = plugin_module("plan", "maps")
gpx, kml, tak_package, tile_xy, tiles_for = _M.gpx, _M.kml, _M.tak_package, _M.tile_xy, _M.tiles_for
GRANTS = ["location:read", "places:read", "network:connect@local", "radios:control", "devices:print"]

H = {"Authorization": "Bearer tok"}
PNG = b"\x89PNG fake"


def fake_fetch(url, data=None, timeout=30):
    if "/brouter?" in url:
        return json.dumps({"features": [{"properties": {"track-length": "2591", "filtered ascend": "120", "total-time": "1800"},
                                         "geometry": {"coordinates": [[8.0, 47.0, 400], [8.01, 47.005, 410], [8.02, 47.01, 420]]}}]}).encode()
    if url.endswith("/api/print") or url.endswith("/api/route-print"):
        return json.dumps({"job": "1700000000001", "file": "2026-01-01 000000 Test 1-24000.pdf", "sent": json.loads(data)}).encode()
    if "/api/job/" in url:
        return json.dumps({"state": "done", "file": "2026-01-01 000000 Test 1-24000.pdf"}).encode()
    if "/maps/" in url:
        return b"%PDF-1.4 fake"
    if "/tiles/" in url:
        if url.endswith("/0.png"):
            raise OSError("404")
        return PNG
    raise AssertionError(url)


@pytest.fixture
def client(tmp_path, monkeypatch):
    import meshfu.services.layers as L
    monkeypatch.setattr(L, "_get", lambda url, timeout=30: (_ for _ in ()).throw(OSError("404")) if url.endswith("/0.png") else (PNG, "image/png"))
    cfg = Config(data_dir=str(tmp_path), demo=True, token="tok", router="http://router", printer="http://printer", tiles="http://tiles/tiles/{z}/{x}/{y}.png")
    with TestClient(create_app(cfg)) as c0:
        assert c0.put("/api/plugins/v2/plan", json={"enabled": True, "optional": GRANTS}, headers=H).json()["enabled"]
    app = create_app(cfg)
    with TestClient(app) as c:
        c.maps = app.state.phost.ctxs["plan"].maps
        c.maps._fetch = fake_fetch
        yield c


def test_tile_sums_and_files():
    assert tile_xy(0, 0, 1) == (1, 1) and tile_xy(85, -180, 2) == (0, 0)
    assert len(list(tiles_for([8.0, 47.0, 8.1, 47.1], 10, 12))) >= 3
    for box, z0, z1 in (([8.0, 47.0, 8.1, 47.1], 10, 12), ([-1, -1, 1, 1], 0, 9)):
        assert _M.tiles_count(box, z0, z1) == len(list(tiles_for(box, z0, z1)))
    # the whole world, zooms 10 to 15: counted (and stopped at the limit) without listing a billion tiles
    assert 20000 < _M.tiles_count([-180, -85, 180, 85], 10, 15, 20000) < 2 * 10 ** 6
    r = {"name": "A & B", "line": [[8.0, 47.0], [8.1, 47.1]], "stops": [[8.0, 47.0, "Start <1>"], [8.1, 47.1]]}
    assert "A &amp; B" in gpx(r) and 'lat="47.000000" lon="8.000000"' in gpx(r) and "Start &lt;1&gt;" in gpx(r) and "Stop 2" in kml(r)
    z = zipfile.ZipFile(io.BytesIO(tak_package("pack", {"route.kml": b"x"})))
    assert sorted(z.namelist()) == ["MANIFEST/manifest.xml", "route.kml"] and b'zipEntry="route.kml"' in z.read("MANIFEST/manifest.xml")


def test_plan_save_print_and_cut_a_segment(client):
    about = client.get("/api/plan/about", headers=H).json()
    assert about["router"] and about["printer"] and about["tiles"]
    assert client.post("/api/route", json={"stops": [[8.0, 47.0]]}, headers=H).status_code == 400
    plan = client.post("/api/route", json={"stops": [[8.0, 47.0, "Start"], [8.02, 47.01, "Hut"]], "profile": "trekking"}, headers=H).json()
    assert (len(plan["line"]), plan["length_m"], plan["ascend_m"]) == (3, 2591.0, 120.0)
    r = client.post("/api/routes", json=dict(plan, name="To the hut", profile="trekking", stops=[[8.0, 47.0, "Start"], [8.02, 47.01, "Hut"]]), headers=H).json()
    assert client.get("/api/routes", headers=H).json()[0]["name"] == "To the hut"
    assert "<trkpt" in client.get("/api/routes/%d?format=gpx" % r["id"], headers=H).text
    assert zipfile.ZipFile(io.BytesIO(client.get("/api/routes/%d?format=tak" % r["id"], headers=H).content)).namelist()[1] == "route.kml"

    job = client.post("/api/routes/%d/print" % r["id"], json={"scale": 50000, "overlays": ["trails", "nonsense"]}, headers=H).json()
    assert job["sent"]["scale"] == 50000 and job["sent"]["overlays"] == ["trails"] and job["sent"]["stops"][1][2] == "Hut" and job["sent"]["title"] == "To the hut"
    assert client.post("/api/print", json={"lat": 47, "lon": 8, "scale": 1}, headers=H).status_code == 400
    assert client.get("/api/print/jobs/%s" % job["job"], headers=H).json()["state"] == "done"
    assert client.get("/api/print/files/%s" % job["file"], headers=H).content.startswith(b"%PDF")
    assert client.get("/api/print/files/..%2Fmeshfu.db", headers=H).status_code in (404, 409)
    assert client.post("/api/print/files/%s/paper" % job["file"], json={"printer": "no such printer"}, headers=H).status_code == 400

    assert client.post("/api/exports", json={"bounds": [8, 47, 9, 48], "minzoom": 0, "maxzoom": 16}, headers=H).status_code == 400      # far too many tiles
    big = client.post("/api/exports", json={"bounds": [-180, -85, 180, 85], "minzoom": 10, "maxzoom": 15}, headers=H)       # refused before any list is made
    assert big.status_code == 400 and big.json()["detail"] == "That is more than 20,000 tiles. Choose less detail or a smaller area."
    j = client.post("/api/exports", json={"bounds": [8.0, 47.0, 8.05, 47.05], "minzoom": 11, "maxzoom": 13, "name": "Hut area"}, headers=H).json()
    end = time.time() + 10
    while client.get("/api/exports/jobs/%s" % j["id"], headers=H).json()["state"] == "working" and time.time() < end:
        time.sleep(0.05)
    done = client.get("/api/exports/jobs/%s" % j["id"], headers=H).json()
    assert done["state"] == "done" and done["done"] == done["total"] > 0
    files = [f for f in client.get("/api/exports", headers=H).json() if f["kind"] == "mbtiles"]
    raw = client.get("/api/exports/%s" % files[0]["file"], headers=H).content
    path = client.maps.export_path(files[0]["file"])
    db = sqlite3.connect(path)
    assert dict(db.execute("SELECT name, value FROM metadata"))["format"] == "png" and db.execute("SELECT COUNT(*), MIN(zoom_level), MAX(zoom_level) FROM tiles").fetchone() == (done["total"], 11, 13)
    z, x, row = db.execute("SELECT zoom_level, tile_column, tile_row FROM tiles WHERE zoom_level=11 LIMIT 1").fetchone()
    ys = range(tile_xy(47.05, 8.0, 11)[1], tile_xy(47.0, 8.0, 11)[1] + 1)
    assert row in [(2 ** 11 - 1) - y for y in ys]                                   # rows are counted from the south
    assert raw[:15] == b"SQLite format 3"
    pack = zipfile.ZipFile(io.BytesIO(client.get("/api/exports/%s?package=tak" % files[0]["file"], headers=H).content))
    assert files[0]["file"] in pack.namelist()
    import os
    left = [n for root, _d, names in os.walk(client.maps.cfg.export_dir + "/..") for n in names if n.endswith(".part")]
    assert not left                                                              # the export was renamed when whole, the TAK zip removed once sent
    rid = client.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
    end = time.time() + 10
    while client.get("/api/radios", headers=H).json()[0]["status"]["state"] != "connected" and time.time() < end:
        time.sleep(0.05)
    wr = client.get("/api/plan/about", headers=H).json()["waypoint_radios"]          # each radio comes with its channels, for "Share stops as waypoints on…"
    assert wr and wr[0]["id"] == rid and wr[0]["channels"] and all(isinstance(c["index"], int) and (c["name"] or c["title"]) for c in wr[0]["channels"])
    assert client.post("/api/routes/%d/send" % r["id"], json={"radio": rid, "channel": 1, "gap": 0.01}, headers=H).json() == {"stops": 2, "more": 0}
    end = time.time() + 5
    while len(client.get("/api/waypoints", headers=H).json()) < 2 and time.time() < end:
        time.sleep(0.05)
    assert sorted(w["name"] for w in client.get("/api/waypoints", headers=H).json()) == ["Hut", "Start"]
    client.delete("/api/routes/%d" % r["id"], headers=H)
    assert client.get("/api/routes", headers=H).json() == []


def test_planner_direct_mode_and_route_details(client):
    from conftest import plugin_module
    M = plugin_module("plan", "maps")
    r = client.post("/api/route", json={"stops": [[-98.10, 39.10, "A"], [-98.10, 39.20, "B"], [-98.00, 39.20, "C"]], "profile": "direct"}, headers=H).json()
    assert r["direct"] and [l["bearing"] for l in r["legs"]] == [0, 90] and 11000 < r["legs"][0]["m"] < 11300 and r["turns"][1]["kind"] == "Head 90°" and r["turns"][-1]["kind"] == "arrive"
    assert r["time_s"] > 0 and r["line"] == [[-98.10, 39.10], [-98.10, 39.20], [-98.00, 39.20]]
    assert client.post("/api/route", json={"stops": [[-98.1, 39.1]], "profile": "direct"}, headers=H).status_code == 400
    # a right-angle bend in a path is told as a turn to the right
    line = [[-98.10, 39.10 + i * 0.0005] for i in range(10)] + [[-98.10 + i * 0.0006, 39.1045] for i in range(1, 10)]
    t = M.turns_of(line)
    assert [x["kind"] for x in t] == ["start", "Turn right", "arrive"] and 400 < t[1]["at_m"] < 600
    chart, up, down = M.elevation_of([[0, 0, 100], [0, 0.001, 110], [0, 0.002, 104], [0, 0.003, 120]])
    assert up == 26 and down == 6 and chart[0] == [0, 100.0]
    sur, ways = M.surfaces_of([["Distance", "WayTags"], ["100", "highway=track surface=gravel"], ["300", "highway=residential surface=asphalt"], ["50", "highway=service"]])
    assert sur == {"paved": 300, "unpaved": 100, "unknown": 50} and ways[0] == ["residential", 300]
    assert [g[0] for g in client.get("/api/plan/about", headers=H).json()["profile_groups"]] == ["On road", "Trails and off road"]


def test_services_changed_in_settings_reach_plan_at_once(tmp_path):
    """A route engine and a print service set in Settings, Server are used by Plan and print with no restart, and
    Reset brings back what MeshFu started with (here none)."""
    H = {"Authorization": "Bearer tok"}
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        a = c.get("/api/plan/about", headers=H).json()
        assert not a["router"] and not a["printer"]
        c.put("/api/services/router", json={"value": "http://127.0.0.1:9/"}, headers=H)
        c.put("/api/services/printer", json={"value": "http://127.0.0.1:9"}, headers=H)
        time.sleep(1.1)                                              # Plan reads them at most once a second
        a = c.get("/api/plan/about", headers=H).json()
        assert a["router"] and a["printer"]
        assert c.get("/api/planner", headers=H).json()["router"]
        c.delete("/api/services", headers=H)
        time.sleep(1.1)
        a = c.get("/api/plan/about", headers=H).json()
        assert not a["router"] and not a["printer"]


def test_without_optional_grants_nothing_is_refused_quietly(tmp_path):
    """places:read and radios:control not allowed: place search answers nothing without filling the audit log with
    refusals, and sending waypoints is refused at once instead of failing unseen; a viewer can't print through the planner."""
    cfg = Config(data_dir=str(tmp_path), demo=True, token="tok", printer="http://127.0.0.1:9")
    with TestClient(create_app(cfg)) as c0:
        assert c0.put("/api/plugins/v2/plan", json={"enabled": True, "optional": ["network:connect@local"]}, headers=H).json()["enabled"]
    with TestClient(create_app(cfg)) as c:
        assert c.get("/plan/geocode/search?q=Montpelier", headers=H).json() == [] and c.get("/plan/geocode/reverse?lat=44.26&lon=-72.58", headers=H).json() == {"error": "Unable to geocode"}
        assert not [a for a in c.get("/api/audit", headers=H).json() if a["what"] == "permission denied" and "places:read" in (a["detail"] or "")]
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
        route = c.post("/api/routes", json={"name": "R", "line": [[8.0, 47.0], [8.1, 47.1]], "stops": [[8.0, 47.0], [8.1, 47.1]]}, headers=H).json()
        assert c.post("/api/routes/%d/send" % route["id"], json={"radio": rid}, headers=H).status_code == 403
        c.post("/api/accounts", json={"name": "vic", "role": "viewer", "password": "viewer pass"}, headers=H)
        assert c.post("/api/login", json={"name": "vic", "password": "viewer pass"}).status_code == 200
        for path in ("api/print", "api/route-print"):
            assert c.post("/plan/print/" + path, json={"lat": 47, "lon": 8}).status_code == 403
        assert c.post("/api/print", json={"lat": 47, "lon": 8}).status_code == 403
        assert c.get("/plan/print/api/job/123").status_code != 403                      # following a job stays open to viewers
