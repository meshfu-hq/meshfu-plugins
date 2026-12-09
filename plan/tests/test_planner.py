import json, threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config
from conftest import plugin_module
parse_hash = plugin_module("plan", "planner").parse_hash
GRANTS = ["location:read", "places:read", "network:connect@local", "radios:control", "devices:print"]

H = {"Authorization": "Bearer tok"}
ROUTE = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"track-length": "1500", "filtered ascend": "40", "total-time": "900", "messages": []},
                                                    "geometry": {"type": "LineString", "coordinates": [[8.0, 47.0, 400], [8.01, 47.005, 420], [8.02, 47.01, 440]]}}]}


class Engine(BaseHTTPRequestHandler):
    """A stand-in for the BRouter engine and for a tile server."""
    seen = []

    def do_GET(self):
        Engine.seen.append(self.path)
        if self.path.startswith("/brouter?"):
            body, kind = json.dumps(ROUTE).encode(), "application/vnd.geo+json"
        elif self.path.startswith("/data/"):
            import gzip
            body, kind = gzip.compress(b"vector tile"), "application/x-protobuf"
        elif self.path.startswith("/styles/"):
            body, kind = b"\x89PNG tile", "image/png"
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200); self.send_header("Content-Type", kind); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_POST(self):
        Engine.seen.append("POST " + self.path)
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = b'{"profileid": "custom_1"}'
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def client(tmp_path):
    srv = HTTPServer(("127.0.0.1", 0), Engine)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    Engine.seen = []
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    site = tmp_path / "plugin-data" / "plan" / "site"
    (site / "dist").mkdir(parents=True)
    (site / "index.html").write_text("<html><script src='config.js'></script>planner</html>")
    (site / "dist" / "brouter-web.js").write_text("// build")
    (site / "trails-identify.js").write_text("var tilesBase = window.location.protocol === 'https:' ? window.location.origin + '/tiles/data/'\n  : 'http://' + window.location.hostname + ':8091/data/';\nvar x = 1;")
    (site / "config.js").write_text("// a config that came with the copy must never be served")
    prof = tmp_path / "plugin-data" / "plan" / "profiles2"
    prof.mkdir()
    (prof / "trekking.brf").write_text("# trekking")
    (tmp_path / "secret.txt").write_text("outside the site")
    cfg = Config(data_dir=str(tmp_path), demo=True, token="tok", router=base, tiles=base + "/styles/osm/{z}/{x}/{y}.png")
    with TestClient(create_app(cfg)) as c0:
        assert c0.put("/api/plugins/v2/plan", json={"enabled": True, "optional": GRANTS}, headers=H).json()["enabled"]
    with TestClient(create_app(cfg)) as c:
        yield c
    srv.shutdown()


def test_parse_hash():
    p = parse_hash("#map=12/47.0/8.0/standard&lonlats=8.0,47.0;8.02,47.01&profile=hiking-mountain&alternativeidx=2&nogos=8.01,47.0,300&junk=<x>")
    assert p["stops"] == [[8.0, 47.0], [8.02, 47.01]] and p["profile"] == "hiking-mountain" and p["alt"] == 2 and p["nogos"] == [[8.01, 47.0, 300.0]]
    assert p["planner"] == "lonlats=8.0,47.0;8.02,47.01&profile=hiking-mountain&alternativeidx=2&nogos=8.01,47.0,300"
    assert parse_hash("")["stops"] == [] and parse_hash("#lonlats=x,y;999,999")["stops"] == []


def test_site_is_served_with_our_config(client):
    assert client.get("/plan/").status_code == 401                                    # behind the sign-in
    assert "planner" in client.get("/plan/", headers=H).text
    conf = client.get("/plan/config.js", headers=H).text
    assert "BR.conf.host = o + '/plan/route'" in conf and "must never be served" not in conf
    assert '"profiles": ["trekking"]' in conf and "/api/layers/server/{z}/{x}/{y}" in conf and "/plan/geocode/" in conf
    assert "BR.keys" in client.get("/plan/keys.js", headers=H).text
    assert client.get("/plan/dist/brouter-web.js", headers=H).text == "// build"
    trails = client.get("/plan/trails-identify.js", headers=H).text
    assert "/plan/tiles/data/" in trails and ":8091" not in trails and "var x = 1;" in trails
    assert client.get("/plan/profiles2/trekking.brf", headers=H).text == "# trekking"
    for bad in ("/plan/../secret.txt", "/plan/%2e%2e/secret.txt", "/plan/dist/../../../secret.txt", "/plan/profiles2/..%2f..%2fsecret.txt", "/plan/nothing.js"):
        assert client.get(bad, headers=H).status_code in (400, 404), bad
    assert client.get("/api/planner", headers=H).json() == {"installed": True, "router": True, "profiles": ["trekking"]}


def test_requests_are_passed_on(client):
    r = client.get("/plan/route/brouter?lonlats=8.0,47.0|8.02,47.01&profile=trekking&alternativeidx=0&format=geojson", headers=H)
    assert r.status_code == 200 and r.json()["features"][0]["properties"]["track-length"] == "1500"
    assert Engine.seen[-1].startswith("/brouter?lonlats=8.0,47.0")
    assert client.post("/plan/route/brouter/profile", content=b"# my profile", headers=H).json() == {"profileid": "custom_1"}
    assert client.get("/plan/route/admin/shutdown", headers=H).status_code == 404     # only the engine's routing addresses
    assert client.get("/plan/tiles/styles/osm/3/1/2.png", headers=H).content == b"\x89PNG tile"
    assert client.get("/plan/tiles/data/trails/3/1/2.pbf", headers=H).status_code == 404              # only this server's own map, through MeshFu
    assert client.get("/plan/print/api/job/abc", headers=H).status_code == 503                        # no print worker configured here
    assert client.get("/plan/print/admin", headers=H).status_code in (404, 503)
    client.post("/api/dark", json={"on": True}, headers=H)
    assert client.get("/plan/route/brouter?lonlats=8.0,47.0|8.02,47.01&profile=trekking", headers=H).status_code == 503   # dark: no other server is asked
    assert client.get("/plan/tiles/styles/osm/3/1/2.png", headers=H).status_code == 200   # this server's own map stays, as on MeshFu's map
    client.post("/api/dark", json={"on": False}, headers=H)


def test_route_saved_from_the_planner_and_changed_later(client):
    h = "#map=12/47.0/8.0/standard&lonlats=8.0,47.0;8.02,47.01&profile=trekking&alternativeidx=1"
    r = client.post("/api/routes/from-planner", json={"hash": h, "name": "To the hut"}, headers=H).json()
    assert r["name"] == "To the hut" and r["length_m"] == 1500 and len(r["line"]) == 3 and r["planner"].startswith("lonlats=8.0,47.0;8.02,47.01")
    assert "alternativeidx=1" in Engine.seen[-1] and "lonlats=8.0,47.0|8.02,47.01" in Engine.seen[-1].replace("%7C", "|")
    listed = client.get("/api/routes", headers=H).json()[0]
    assert listed["editable"] and listed["updated"] is None
    h2 = "#lonlats=8.0,47.0;8.01,47.02;8.02,47.01&profile=hiking-mountain"
    r2 = client.post("/api/routes/from-planner", json={"hash": h2, "id": r["id"]}, headers=H).json()
    assert r2["id"] == r["id"] and r2["name"] == "To the hut" and r2["profile"] == "hiking-mountain" and len(r2["stops"]) == 3 and r2["updated"]
    assert len(client.get("/api/routes", headers=H).json()) == 1
    assert client.put("/api/routes/%d" % r["id"], json={"name": "Hut loop"}, headers=H).json()["name"] == "Hut loop"
    assert client.post("/api/routes/from-planner", json={"hash": "#profile=trekking", "name": "x"}, headers=H).status_code == 400
