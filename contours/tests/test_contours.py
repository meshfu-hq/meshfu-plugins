"""The Contour lines plugin: a state's file taken in, its tiles served (one copy where states overlap), the height
spacing carried by the map layer, bad files refused, removal, nothing fetched while dark, and the lines in a box
offered to other plugins (vector tiles read here)."""
import os, sys

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

from standin import contour, mvt_layer, pmtiles, tile_box  # noqa: E402

H = {"Authorization": "Bearer tok"}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c0:
        assert c0.put("/api/plugins/v2/contours", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
    c = TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok")))
    c.__enter__()
    yield c
    c.__exit__(None, None, None)


def layer(c):
    return next(l for l in c.get("/api/layers", headers=H).json()["layers"] if l["id"] == "contours.lines")


def test_a_state_from_file_on_the_map(client, tmp_path):
    f = tmp_path / "us-vt-contours.pmtiles"
    pmtiles(str(f), {(13, 2434, 2963): b"vt-tile", (13, 2440, 2963): b"border-tile"})
    r = client.put("/api/contours/file?code=us-vt&name=Vermont", content=f.read_bytes(), headers=H)
    assert r.status_code == 200 and r.json()["code"] == "us-vt", r.text
    l = layer(client)
    assert l["vector_layers"] == ["contours"] and l["format"] == "pbf" and l["contour_step"] == {"ft": 100, "m": 50} and l["group"] == "Contour lines"
    t = client.get("/api/layers/contours.lines/13/2434/2963", headers=H)
    assert t.status_code == 200 and t.content == b"vt-tile" and t.headers["content-type"] == "application/x-protobuf"
    assert client.get("/api/layers/contours.lines/13/100/100", headers=H).content == b""        # elsewhere: an empty tile
    st = client.get("/api/contours", headers=H).json()["states"]
    assert [s["code"] for s in st] == ["us-vt"] and st[0]["name"] == "Vermont"

    g = tmp_path / "us-nh-contours.pmtiles"                      # a neighbour holding the same border tile
    pmtiles(str(g), {(13, 2440, 2963): b"border-tile", (13, 2445, 2963): b"nh-tile"}, bounds=(-72.6, 42.6, -70.6, 45.4))
    assert client.put("/api/contours/file?code=us-nh", content=g.read_bytes(), headers=H).status_code == 200
    assert client.get("/api/layers/contours.lines/13/2440/2963", headers=H).content == b"border-tile"
    assert client.get("/api/layers/contours.lines/13/2445/2963", headers=H).content == b"nh-tile"

    assert [s["code"] for s in client.delete("/api/contours/us-vt", headers=H).json()["states"]] == ["us-nh"]
    assert client.get("/api/layers/contours.lines/13/2434/2963", headers=H).content == b""


def test_the_height_spacing(client):
    assert client.post("/api/contours/settings", json={"step_ft": 150}, headers=H).status_code == 400
    r = client.post("/api/contours/settings", json={"step_ft": 200, "step_m": 100}, headers=H)
    assert r.status_code == 200 and r.json()["settings"] == {"step_ft": 200, "step_m": 100}
    assert layer(client)["contour_step"] == {"ft": 200, "m": 100}


def test_bad_files(client, tmp_path):
    assert client.put("/api/contours/file?code=us-vt", content=b"not a pmtiles file at all" * 10, headers=H).status_code == 400
    p = tmp_path / "pictures.pmtiles"
    pmtiles(str(p), {(5, 1, 1): b"png"}, ttype=2)
    assert "pictures" in client.put("/api/contours/file?code=us-vt", content=p.read_bytes(), headers=H).json()["detail"]
    q = tmp_path / "roads.pmtiles"
    pmtiles(str(q), {(5, 1, 1): b"x"}, layers=("roads",))
    assert client.put("/api/contours/file?code=us-vt", content=q.read_bytes(), headers=H).status_code == 400
    r = tmp_path / "ok.pmtiles"
    pmtiles(str(r), {(5, 1, 1): b"x"})
    assert client.put("/api/contours/file?code=../../etc", content=r.read_bytes(), headers=H).status_code == 400
    assert client.get("/api/contours", headers=H).json()["states"] == []


def test_nothing_downloaded_while_dark(client):
    client.post("/api/dark", json={"on": True}, headers=H)
    if client.get("/api/contours", headers=H).json()["dark"]:
        assert client.post("/api/contours/get", json={"code": "us-vt"}, headers=H).status_code == 409
        assert client.get("/api/contours/offered", headers=H).status_code == 409


def test_vector_tiles_read_here():
    from conftest import plugin_module
    M = plugin_module("contours", "mvt")
    t = mvt_layer("water", [({"kind": "lake"}, [[(0, 0), (10, 0), (10, 10)]], 3)])
    t += mvt_layer("contours", [contour(1500, [[(0, 2048), (2048, 2000), (4096, 2100)]]), contour(1520, [[(100, -80), (90, 4176)], [(500, 500), (400, 400)]]),
                                ({"ele": 1540, "name": "ring"}, [[(10, 10), (20, 10), (20, 20)]], 3)], extent=4096)
    extent, feats = M.decode(t, "contours")
    assert extent == 4096 and len(feats) == 3
    a, b, ring = feats
    assert a["props"] == {"ele": 1500, "ele_m": 457.2, "idx": True} and a["type"] == 2 and a["parts"] == [[(0, 2048), (2048, 2000), (4096, 2100)]]
    assert b["props"]["idx"] is False and b["parts"] == [[(100, -80), (90, 4176)], [(500, 500), (400, 400)]]     # two pieces; past the edge (the buffer)
    assert ring["type"] == 3 and ring["parts"] == [[(10, 10), (20, 10), (20, 20), (10, 10)]]                     # ClosePath closes the ring
    assert M.decode(t, "roads") == (4096, [])
    with pytest.raises(M.MVTError):
        M.decode(t[:-7], "contours")


def test_the_lines_in_a_box_for_other_plugins(client, tmp_path):
    z, x, y = 13, 2434, 2963
    tile = mvt_layer("contours", [contour(1500, [[(0, 2048), (4096, 2048)]]), contour(1520, [[(2048, 0), (2048, 4096)]]), contour(1540, [[(0, 0), (4096, 4096)]])])
    f = tmp_path / "vt.pmtiles"
    pmtiles(str(f), {(z, x, y): tile, (z, x + 1, y): tile})
    assert client.put("/api/contours/file?code=us-vt&name=Vermont", content=f.read_bytes(), headers=H).status_code == 200
    svc = client.app.state.phost.services
    about = svc[("contours", "about")]()
    assert [s["name"] for s in about["states"]] == ["Vermont"] and "Contournado" in about["credit"] and about["step"] == {"ft": 100, "m": 50}

    s, w, n, e = tile_box(z, x, y)
    got = svc[("contours", "lines")](south=s + 0.001, west=w + 0.001, north=n - 0.001, east=e - 0.001, zoom=13)
    assert got["covered"] and got["zoom"] == 13 and got["interval_ft"] == 20 and len(got["lines"]) == 3
    level = next(l for l in got["lines"] if l["ele"] == 1500)
    assert level["idx"] and level["ele_m"] == 457.2
    (lon0, lat0), (lon1, lat1) = level["coords"]
    assert abs(lon0 - w) < 1e-6 and abs(lon1 - e) < 1e-6 and abs(lat0 - lat1) < 1e-9 and s < lat0 < n    # across the tile, halfway down
    both = svc[("contours", "lines")](south=s + 0.001, west=w + 0.001, north=n - 0.001, east=e + 0.01, zoom=13)
    assert len(both["lines"]) == 6                                       # the box reaches into the next tile
    assert svc[("contours", "lines")](south=s, west=w, north=n, east=e, zoom=20)["zoom"] == 14   # zooms kept to 9-14

    away = svc[("contours", "lines")](south=30.0, west=-100.0, north=30.05, east=-99.95, zoom=13)
    assert away["lines"] == [] and not away["covered"] and away["interval_ft"] == 0
    with pytest.raises(Exception, match="south to north"):
        svc[("contours", "lines")](south=45, west=-72, north=44, east=-71, zoom=13)       # north below south
    with pytest.raises(Exception, match="too many tiles"):
        svc[("contours", "lines")](south=40, west=-80, north=46, east=-70, zoom=14)       # far too many tiles


def test_datasets_from_the_catalog_and_the_frozen_list(tmp_path):
    # Contournado's catalog (countries.json) and each country's list; the frozen states.json only when there is no catalog
    import json
    from conftest import plugin_module
    S = plugin_module("contours", "store")
    R = "https://github.com/Contournado/contournado/releases/download/"
    row = lambda code, name, rel: {"code": code, "name": name, "made": "2026-12-11", "files": [
        {"name": code + "-contours.pmtiles", "bytes": 10, "sha256": "ab", "url": R + rel + "/" + code + "-contours.pmtiles"},
        {"name": code + "-elevation.pmtiles", "bytes": 20, "sha256": "cd", "url": R + rel + "/" + code + "-elevation.pmtiles"}]}
    pages = {S.CATALOG: [{"code": "us", "name": "United States of America", "url": R + "us-v1/us.json"},
                         {"code": "ca", "name": "Canada", "url": R + "ca-v1/ca.json"},
                         {"code": "xx", "name": "Elsewhere", "url": "https://example.org/xx.json"}],             # not Contournado's: left out
             R + "us-v1/us.json": {"country": "us", "areas": [row("us-vt", "Vermont", "us-v1"), row("us-mt-east", "Eastern Montana", "us-v1")]},
             R + "ca-v1/ca.json": {"country": "ca", "areas": [row("ca-nl-labrador-1", "Labrador (1)", "ca-v1"), row("ca-nb", "New Brunswick", "ca-v1"),
                                                              row("us-me", "Maine", "ca-v1")]}}          # another country's area in a list: left out

    class Ctx:
        data_dir = str(tmp_path)
        asked = []

        def fetch(self, url, timeout=30, **k):
            self.asked.append(url)
            return (200, {}, json.dumps(pages[url]).encode()) if url in pages else (404, {}, b"")
    ctx = Ctx()
    co = S.Contours(ctx)
    got = co.offered()
    assert [(r["code"], r["country"]) for r in got] == [("ca-nl-labrador-1", "ca"), ("ca-nb", "ca"), ("us-mt-east", "us"), ("us-vt", "us")]
    assert got[0]["url"] == R + "ca-v1/ca-nl-labrador-1-contours.pmtiles" and got[0]["file"] == "ca-nl-labrador-1-contours.pmtiles"
    assert S.LEGACY not in ctx.asked and "https://example.org/xx.json" not in ctx.asked
    # the list is kept for a quarter of an hour: asked again, Contournado is not (it took a second or more every time)
    n = len(ctx.asked)
    assert co.offered() == got and len(ctx.asked) == n
    assert co.offered(fresh=True) == got and len(ctx.asked) > n
    co._offered = (co._offered[0] - S.Contours.OFFERED_FOR - 1, co._offered[1])
    n = len(ctx.asked)
    assert co.offered() == got and len(ctx.asked) > n                      # too old: asked again

    # no catalog yet: the frozen first list, its files from the latest release
    del pages[S.CATALOG]
    pages[S.LEGACY] = {"release": "us-v1", "states": [row("us-vt", "Vermont", "us-v1")]}
    for r in pages[S.LEGACY]["states"]:
        for f in r["files"]:
            del f["url"]
    got = co.offered(fresh=True)
    assert [r["code"] for r in got] == ["us-vt"] and got[0]["url"] == "https://github.com/Contournado/contournado/releases/latest/download/us-vt-contours.pmtiles"

    # a catalog that answers with an error is said, not passed over
    pages[S.CATALOG] = None
    ctx.fetch = lambda url, timeout=30, **k: (503, {}, b"") if url == S.CATALOG else (404, {}, b"")
    with pytest.raises(S.ContourError):
        co.offered(fresh=True)
    assert [r["code"] for r in co.offered()] == ["us-vt"]                 # a failure is not kept: the last good list still is


def test_a_fetch_that_cannot_read_the_list_ends_as_failed(client):
    """The list of datasets can't be read when the fetch starts (no internet): the job says failed, it does not stay at
    "downloading" (which would keep the button disabled and refuse every later fetch)."""
    import time
    co = client.app.state.phost.ctxs["contours"].contours

    def no_list(fresh=False):
        raise OSError("network is unreachable")
    co.offered = no_list
    assert client.post("/api/contours/get", json={"code": "us-vt"}, headers=H).status_code == 200
    end = time.time() + 5
    while client.get("/api/contours", headers=H).json()["job"]["step"] == "downloading" and time.time() < end:
        time.sleep(0.05)
    job = client.get("/api/contours", headers=H).json()["job"]
    assert job["step"] == "failed" and "unreachable" in job["error"]
    assert client.post("/api/contours/get", json={"code": "us-vt"}, headers=H).status_code == 200      # not refused as "still being fetched"


def test_damaged_files_and_archives_in_use(client, tmp_path):
    f = tmp_path / "us-vt-contours.pmtiles"
    pmtiles(str(f), {(13, 2434, 2963): b"vt-tile", (13, 2440, 2963): b"border-tile"})
    whole = f.read_bytes()
    r = client.put("/api/contours/file?code=us-vt", content=whole[:-4], headers=H)                     # a copy cut short
    assert r.status_code == 400 and "incomplete" in r.json()["detail"]
    assert client.put("/api/contours/file?code=../x", content=whole, headers=H).status_code == 400     # the code is checked before the body is kept
    assert client.put("/api/contours/file?code=us-vt", content=whole, headers=H).status_code == 200
    co = client.app.state.phost.ctxs["contours"].contours
    vt = co.open["us-vt"]
    g = tmp_path / "us-nh-contours.pmtiles"
    pmtiles(str(g), {(13, 2445, 2963): b"nh-tile"}, bounds=(-72.6, 42.6, -70.6, 45.4))
    assert client.put("/api/contours/file?code=us-nh", content=g.read_bytes(), headers=H).status_code == 200
    assert co.open["us-vt"] is vt and os.fstat(vt.fd)                     # an unchanged file keeps its open archive: reads under way go on
    # a damaged archive sorting first does not stop the states after it from answering
    class Broken:
        bounds, tcomp = [-180.0, -85.0, 180.0, 85.0], 1

        def tile(self, z, x, y):
            raise IndexError("index out of range")
    co.open = {"aa-x": Broken(), **co.open}
    assert client.get("/api/layers/contours.lines/13/2434/2963", headers=H).content == b"vt-tile"
