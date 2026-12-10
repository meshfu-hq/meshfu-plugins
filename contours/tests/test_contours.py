"""The Contour lines plugin: a state's file taken in, its tiles served (one copy where states overlap), the height
spacing carried by the map layer, bad files refused, removal, and nothing fetched while dark."""
import gzip, json, os, struct, sys

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
from store import tile_id  # noqa: E402

H = {"Authorization": "Bearer tok"}


def varint(n):
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def pmtiles(path, tiles, layers=("contours",), ttype=1, bounds=(-73.5, 42.7, -71.4, 45.1)):
    """A small PMTiles v3 file: tiles {(z, x, y): bytes}, stored gzip-compressed, one root directory."""
    entries = sorted((tile_id(*k), gzip.compress(v, mtime=0)) for k, v in tiles.items())
    data, offs = b"", []
    for _, blob in entries:
        offs.append(len(data))
        data += blob
    d = varint(len(entries))
    last = 0
    for t, _ in entries:
        d += varint(t - last)
        last = t
    d += b"".join(varint(1) for _ in entries) + b"".join(varint(len(b)) for _, b in entries) + b"".join(varint(o + 1) for o in offs)
    meta = json.dumps({"vector_layers": [{"id": l} for l in layers]}).encode()
    root_off = 127
    meta_off = root_off + len(d)
    data_off = meta_off + len(meta)
    zs = [k[0] for k in tiles]
    h = b"PMTiles" + bytes([3]) + struct.pack("<11Q", root_off, len(d), meta_off, len(meta), data_off, 0, data_off, len(data), len(entries), len(entries), len(entries))
    h += bytes([1, 1, 2, ttype, min(zs), max(zs)]) + struct.pack("<4i", *[int(v * 1e7) for v in bounds]) + bytes([min(zs)]) + struct.pack("<2i", 0, 0)
    assert len(h) == 127
    with open(path, "wb") as fh:
        fh.write(h + d + meta + data)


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
