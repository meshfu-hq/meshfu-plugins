"""The USGS structures plugin: a state's GeoPackage taken in from a file, its points by group on the map with their
details, building outlines only when kept and zoomed in close, the download refused while dark, removal."""
import io, json, os, sqlite3, struct, sys, zipfile

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}


def gp(wkb):
    return b"GP" + bytes([0, 0]) + struct.pack("<i", 4269) + wkb          # no envelope, little-endian header


def point(lon, lat):
    return gp(struct.pack("<BIdd", 1, 1, lon, lat))


def square(lon, lat, d=0.0002):
    ring = [(lon, lat), (lon + d, lat), (lon + d, lat + d), (lon, lat + d), (lon, lat)]
    poly = struct.pack("<BII", 1, 3, 1) + struct.pack("<I", len(ring)) + b"".join(struct.pack("<dd", *p) for p in ring)
    return gp(struct.pack("<BII", 1, 6, 1) + poly)                       # a MultiPolygon of one


def gpkg(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE Struct_Point (fcode INTEGER, name TEXT, address TEXT, city TEXT, zipcode TEXT, Shape BLOB);
        CREATE TABLE Struct_Poly_FEMA (occ_cls TEXT, prim_occ TEXT, prop_addr TEXT, prop_city TEXT, height REAL, sqfeet REAL, Shape BLOB);
        CREATE VIRTUAL TABLE rtree_Struct_Poly_FEMA_Shape USING rtree(id, minx, maxx, miny, maxy);
    """)
    db.executemany("INSERT INTO Struct_Point VALUES (?, ?, ?, ?, ?, ?)", [
        (74026, "Ridge Fire Station", "1 Main St", "Barre", "05641", point(-72.50, 44.20)),
        (73003, "Spaulding Elementary", "", "Barre", "", point(-72.51, 44.21)),
        (82010, "Hope Cemetery", "", "", "", point(-72.49, 44.19))])
    db.execute("INSERT INTO Struct_Poly_FEMA VALUES ('Residential', 'Single Family Dwelling', '5 Elm St', 'Barre', 7.5, 1800, ?)", (square(-72.5, 44.2),))
    db.execute("INSERT INTO rtree_Struct_Poly_FEMA_Shape VALUES (1, -72.5, -72.4998, 44.2, 44.2002)")
    db.commit()
    db.close()


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c0:
        assert c0.put("/api/plugins/v2/structures", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
    c = TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok")))
    c.__enter__()
    yield c
    c.__exit__(None, None, None)


def shapes(c, lid, w, s, e, n):
    r = c.get("/api/layers/structures.%s/shapes?w=%s&s=%s&e=%s&n=%s" % (lid, w, s, e, n), headers=H)
    assert r.status_code == 200, r.text
    return r.json()["features"]


def test_a_state_from_file_on_the_map(client, tmp_path):
    g = tmp_path / "vt.gpkg"
    gpkg(str(g))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(g, "STRUCT_Vermont_State_GPKG.gpkg")
    r = client.put("/api/structures/file?state=Vermont&outlines=true", content=buf.getvalue(), headers=H)
    assert r.status_code == 200 and r.json() == {"state": "Vermont", "points": 3, "outlines": True}, r.text
    layers = {l["id"]: l for l in client.get("/api/layers", headers=H).json()["layers"] if l.get("plugin") == "structures"}
    assert {"structures.emergency", "structures.schools", "structures.outlines"} <= set(layers)
    fire = shapes(client, "emergency", -72.6, 44.1, -72.4, 44.3)
    assert len(fire) == 1 and fire[0]["properties"]["title"] == "Ridge Fire Station"
    assert fire[0]["properties"]["lines"] == ["Fire station or EMS station", "Source: USGS National Structures Dataset"] and fire[0]["geometry"]["coordinates"] == [-72.5, 44.2]
    assert fire[0]["properties"]["address"] == "1 Main St, Barre VT 05641" and "phone" not in fire[0]["properties"]
    assert [f["properties"]["title"] for f in shapes(client, "schools", -72.6, 44.1, -72.4, 44.3)] == ["Spaulding Elementary"]
    assert shapes(client, "emergency", -71, 44.1, -70, 44.3) == []                      # elsewhere: nothing
    assert shapes(client, "outlines", -72.6, 44.1, -72.4, 44.3) == []                   # too far out
    b = shapes(client, "outlines", -72.501, 44.199, -72.499, 44.201)
    assert len(b) == 1 and b[0]["geometry"]["type"] == "MultiPolygon" and b[0]["properties"]["title"] == "Single Family Dwelling"
    assert "1,800 sq ft" in b[0]["properties"]["lines"]
    st = client.get("/api/structures", headers=H).json()["states"]
    assert st[0]["name"] == "Vermont" and st[0]["points"] == 3 and st[0]["outlines"] == 1
    assert client.delete("/api/structures/Vermont", headers=H).json()["states"] == []
    assert shapes(client, "emergency", -72.6, 44.1, -72.4, 44.3) == []


def test_without_outlines_only_the_points_are_kept(client, tmp_path):
    g = tmp_path / "vt.gpkg"
    gpkg(str(g))
    assert client.put("/api/structures/file?state=Vermont", content=g.read_bytes(), headers=H).json()["outlines"] is False
    folder = os.path.join(str(tmp_path), "plugin-data", "structures")
    assert not [f for f in os.listdir(folder) if f.endswith(".gpkg")]
    assert len(shapes(client, "other", -72.6, 44.1, -72.4, 44.3)) == 1


def test_bad_files_and_viewers(client):
    assert client.put("/api/structures/file?state=Vermont", content=b"not a geopackage", headers=H).status_code == 400
    assert client.put("/api/structures/file?state=", content=b"x", headers=H).status_code == 400


def test_nothing_downloaded_while_dark(client):
    client.post("/api/dark", json={"on": True}, headers=H)
    if client.get("/api/structures", headers=H).json()["dark"]:
        assert client.post("/api/structures/get", json={"state": "Vermont"}, headers=H).status_code == 409
        assert client.get("/api/structures/offered", headers=H).status_code == 409


def _status(client):
    return client.get("/api/structures", headers=H).json()


def test_a_failed_fetch_ends_failed_and_frees_the_next(client):
    import time
    ctx = client.app.state.phost.ctxs["structures"]
    if _status(client)["dark"]:
        pytest.skip("dark")

    def down(fresh=False):
        raise RuntimeError("The National Map answered 500.")
    ctx.structures.offered = down
    assert client.post("/api/structures/get", json={"state": "Nowhere"}, headers=H).status_code == 200
    for _ in range(50):
        job = _status(client)["job"]
        if job["step"] != "downloading":
            break
        time.sleep(0.05)
    assert job["step"] == "failed" and "500" in job["error"]                   # never left at "downloading"
    assert client.post("/api/structures/get", json={"state": "Vermont"}, headers=H).status_code == 200    # not refused with 409


def test_a_bad_file_never_replaces_the_outlines_kept(client, tmp_path):
    g = tmp_path / "vt.gpkg"
    gpkg(str(g))
    assert client.put("/api/structures/file?state=Vermont&outlines=true", content=g.read_bytes(), headers=H).json()["outlines"] is True
    junk_zip = io.BytesIO()
    with zipfile.ZipFile(junk_zip, "w") as z:
        z.writestr("junk.gpkg", b"not a geopackage")
    for body in (b"not a geopackage", junk_zip.getvalue()):
        assert client.put("/api/structures/file?state=Vermont&outlines=true", content=body, headers=H).status_code == 400
        b = shapes(client, "outlines", -72.501, 44.199, -72.499, 44.201)
        assert len(b) == 1 and b[0]["properties"]["title"] == "Single Family Dwelling"     # the kept file still read
    folder = os.path.join(str(tmp_path), "plugin-data", "structures")
    assert client.put("/api/structures/file?state=Maine&outlines=true", content=b"junk", headers=H).status_code == 400
    assert sorted(f for f in os.listdir(folder) if ".gpkg" in f) == ["Vermont.gpkg"]          # nothing left behind for Maine
    logged = []
    ctx = client.app.state.phost.ctxs["structures"]
    ctx.audit = lambda text, who=None: logged.append(text)
    assert client.delete("/api/structures/Vermont", headers=H).json()["states"] == []
    assert logged == ["structures removed: Vermont"]
