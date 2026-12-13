"""Elevation and maps for TAK. The land heights here are made up (a slope worked out from a formula), the map layers
and tiles are made up, and the TAK device is a stand-in: a plain HTTP client asking MeshFu's door for TAK files what a
TAK app asks. No internet and no radio: where the plugin would fetch, the fetch is replaced by a stand-in that records
what was asked."""
import gzip, hashlib, http.client, importlib.util, io, json, os, socket, sqlite3, struct, sys, time, zipfile
import xml.etree.ElementTree as ET
from array import array

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
H = {"Authorization": "Bearer tok"}
PID = "tak-terrain"
FETCH = "internet:fetch@s3.amazonaws.com"
ALL = [FETCH, "maps:use", "files:read@layers"]
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40                # the start of a picture is all the checks look at


def _load():
    """The plugin's server package under a name of its own (as MeshFu loads it: its modules import each other)."""
    name = "mfp_tak_terrain_under_test"
    if name not in sys.modules:
        init = os.path.join(HERE, "server", "__init__.py")
        spec = importlib.util.spec_from_file_location(name, init, submodule_search_locations=[os.path.dirname(init)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


M = _load()
D, HT, P = M.D, M.HT, M.P


# ---- a small DTED reader, written from the specification (MIL-PRF-89020B), to read back what the writer wrote
def read_dted(data):
    """A DTED file's bytes as {"uhl", "dsi", "acc", "lat", "lon", "lat_step", "lon_step", "n_lat", "n_lon",
    "columns"}: columns west to east, each south to north, None for an unknown height. Every checksum is checked."""
    assert data[:4] == b"UHL1" and data[80:83] == b"DSI" and data[728:731] == b"ACC"
    uhl, dsi, acc = data[:80].decode("ascii"), data[80:728].decode("ascii"), data[728:3428].decode("ascii")
    lon = int(uhl[4:7]) * (-1 if uhl[11] == "W" else 1)
    lat = int(uhl[12:15]) * (-1 if uhl[19] == "S" else 1)
    n_lon, n_lat = int(uhl[47:51]), int(uhl[51:55])
    size = 12 + 2 * n_lat
    assert len(data) == 3428 + n_lon * size
    columns = []
    for j in range(n_lon):
        rec = data[3428 + j * size:3428 + (j + 1) * size]
        assert rec[0] == 0o252 and int.from_bytes(rec[1:4], "big") == j and struct.unpack(">HH", rec[4:8]) == (j, 0)
        assert struct.unpack(">I", rec[-4:])[0] == sum(rec[:-4])                    # the sum of every byte before it, each unsigned
        words = struct.unpack(">%dH" % n_lat, rec[8:-4])
        columns.append([None if w == 0xFFFF else -(w & 0x7FFF) if w & 0x8000 else w for w in words])
    return {"uhl": uhl, "dsi": dsi, "acc": acc, "lat": lat, "lon": lon, "lon_step": int(uhl[20:24]) / 10, "lat_step": int(uhl[24:28]) / 10, "n_lat": n_lat, "n_lon": n_lon,
            "columns": columns}


def height(row_from_south, col, side):
    """A made-up land: a slope rising to the north and east, with a dip below sea level in the south-west corner."""
    return (row_from_south * 7 + col * 3) % 1900 - 150


def made_up_square(side=1201, unknown=()):
    """An .hgt file's bytes for the made-up land: rows north to south, high byte first; `unknown`: (row from south, col)
    posts that are unknown."""
    rows = []
    for r in range(side - 1, -1, -1):
        row = array("h", [height(r, c, side) for c in range(side)])
        for rr, cc in unknown:
            if rr == r:
                row[cc] = -32768
        if sys.byteorder == "little":
            row.byteswap()
        rows.append(row.tobytes())
    return b"".join(rows)


SQUARE = made_up_square()                               # 1201 by 1201: a height every 3 arc seconds


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()        # a free port, asked of the system
    return port


def start(path, optional=ALL, door=False):
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    try:
        if door:                                        # the TAK devices' door for files, on ports of its own
            c.put("/api/plugins/takdevices", json={"enabled": True}, headers=H)
            c.files = free_port()
            v = c.put("/api/tak", json={"files": {"plain_port": c.files, "port": free_port()}, "serve": {"on": True, "port": free_port()}}, headers=H).json()
            assert v["note"]["files"] == "Files on port %d" % c.files
        assert c.put("/api/plugins/v2/" + PID, json={"enabled": True, "optional": optional}, headers=H).json()["enabled"]
        c.t = c.app.state.phost.ctxs[PID].terrain
        c.mod = sys.modules["meshfu_plugin_tak_terrain"]
        c.door = door
    except Exception:
        c.__exit__(None, None, None)
        raise
    return c


def stop(c):
    if c.door:
        c.put("/api/tak", json={"serve": {"on": False}}, headers=H)
    c.__exit__(None, None, None)


@pytest.fixture
def mf(tmp_path):
    c = start(tmp_path)
    yield c
    stop(c)


@pytest.fixture
def server(tmp_path):
    c = start(tmp_path, door=True)
    yield c
    stop(c)


def view(c):
    r = c.get("/api/tak-terrain", headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def add_square(c, name="N44W073.hgt", data=SQUARE):
    r = c.put("/api/tak-terrain/squares?name=" + name, content=data, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def job(c, box, level=1, expect=200, **more):
    """Start a job and wait for it: the job as the page lists it, or the refusal's words."""
    r = c.post("/api/tak-terrain/jobs", json=dict({"box": dict(zip(("south", "west", "north", "east"), box)), "level": level}, **more), headers=H)
    assert r.status_code == expect, r.text
    if expect != 200:
        return r.json()["detail"]
    end = time.time() + 60
    while time.time() < end:
        j = view(c)["jobs"][0]
        if j["state"] in ("done", "failed"):
            return j
        time.sleep(0.05)
    raise AssertionError("the job did not finish")


def device(c, path):
    """What a TAK app asks MeshFu's door for files: (status, body)."""
    conn = http.client.HTTPConnection("127.0.0.1", c.files, timeout=5)
    try:
        conn.request("GET", path)
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


def device_list(c):
    """The server's data packages as a TAK app lists them: {name: its row}."""
    status, body = device(c, "/Marti/sync/search?keywords=missionpackage&tool=public")
    assert status == 200
    return {r["Name"]: r for r in json.loads(body)["results"]}


def mbtiles(path, fmt="png", tile=PNG, extra_column=False):
    """A made-up MBTiles file: two tiles."""
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE metadata (name TEXT, value TEXT); CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB%s);"
                     % (", note TEXT" if extra_column else ""))
    db.executemany("INSERT INTO metadata VALUES (?,?)", [("name", "Made-up map"), ("format", fmt), ("minzoom", "0"), ("maxzoom", "1")]
                   + ([("json", json.dumps({"vector_layers": [{"id": "roads", "fields": {}}]}))] if fmt == "pbf" else []))
    db.executemany("INSERT INTO tiles (zoom_level, tile_column, tile_row, tile_data) VALUES (?,?,?,?)", [(0, 0, 0, tile), (1, 0, 1, tile)])
    db.commit(); db.close()
    return open(path, "rb").read()


# ------------------------------------------------------------------------------------------- the DTED writer
def test_the_dted_writer_follows_the_specification(tmp_path):
    # Tables I to III: the spacing and the number of posts, by level and by latitude zone (north and south alike)
    assert [D.shape(lv, 44) for lv in (0, 1, 2)] == [(30, 30, 121, 121), (3, 3, 1201, 1201), (1, 1, 3601, 3601)]
    assert [D.shape(1, lat)[1::2] for lat in (0, 49, 50, 69, 70, 74, 75, 79, 80, 89)] == [(3, 1201), (3, 1201), (6, 601), (6, 601), (9, 401), (9, 401), (12, 301), (12, 301), (18, 201), (18, 201)]
    assert [D.shape(2, lat)[1::2] for lat in (-1, -50, -51, -70, -71, -76, -81, -90)] == [(1, 3601), (1, 3601), (2, 1801), (2, 1801), (3, 1201), (4, 901), (6, 601), (6, 601)]
    assert [D.shape(0, lat)[3] for lat in (10, 55, 72, 77, 85)] == [121, 61, 41, 31, 21]
    with pytest.raises(ValueError):
        D.shape(3, 44)
    # 3.10.7.2: the folder and the name; lower case, as TAK apps keep them
    assert D.path(44, -73, 2) == "DTED/w073/n44.dt2" and D.path(-5, 7, 0) == "DTED/e007/s05.dt0" and D.path(0, 0, 1) == "DTED/e000/n00.dt1" and D.title(-5, 7) == "S05 E007"
    assert D.size(1, 44) == 3428 + 1201 * 2414 and D.size(2, 44) == 3428 + 3601 * 7214 and D.size(0, 85) == 3428 + 21 * 254      # 3.10.7.4: 2414 and 7214 bytes a record

    # a level 0 cell of made-up heights, with a dip below sea level and two unknown posts
    cols = [[(i * 5 + j * 2) - 40 for i in range(121)] for j in range(121)]
    cols[3][7], cols[120][120] = None, -32768                                     # unknown either way
    cols[5][5], cols[6][6] = 9001, -12001                                         # not elevations (3.11.2): written as unknown
    made = time.mktime(time.strptime("2026-03-15", "%Y-%m-%d"))
    path = tmp_path / "n44.dt0"
    with open(path, "w+b") as fh:
        stats = D.write(fh, 44, -73, 0, cols, made=made, system="MADE UP", comment="NOT AN OFFICIAL PRODUCT.")
    data = path.read_bytes()
    assert len(data) == D.size(0, 44) == stats["bytes"] and stats["posts"] == 121 * 121 and stats["voids"] == 4 and (stats["min"], stats["max"]) == (-40, 120 * 5 + 119 * 2 - 40)

    # the User Header Label, field by field (3.12 c; character positions counted from 1 there, from 0 here)
    uhl = data[:80].decode("ascii")
    assert uhl[0:3] == "UHL" and uhl[3] == "1" and uhl[4:12] == "0730000W" and uhl[12:20] == "0440000N" and uhl[20:24] == "0300" and uhl[24:28] == "0300"
    assert uhl[28:32] == "NA  " and uhl[32:35] == "U  " and uhl[35:47] == " " * 12 and uhl[47:51] == "0121" and uhl[51:55] == "0121" and uhl[55] == "0" and uhl[56:] == " " * 24
    # what ATAK reads of it to place the file: the letters and digits of w073 and n44
    assert (uhl[11] + uhl[4:7]).lower() == "w073" and (uhl[19] + uhl[13:15]).lower() == "n44"
    # the Data Set Identification record (3.12 d)
    dsi = data[80:728].decode("ascii")
    assert dsi[0:3] == "DSI" and dsi[3] == "U" and dsi[59:64] == "DTED0" and dsi[87:89] == "01" and dsi[89] == "A" and dsi[126:135] == "PRF89020B" and dsi[135:137] == "00" and dsi[137:141] == "0005"
    assert dsi[141:144] == "MSL" and dsi[144:149] == "WGS84" and dsi[149:159] == "MADE UP   " and dsi[159:163] == "2603"
    assert dsi[185:194] == "440000.0N" and dsi[194:204] == "0730000.0W"
    assert (dsi[204:211], dsi[211:219], dsi[219:226], dsi[226:234], dsi[234:241], dsi[241:249], dsi[249:256], dsi[256:264]) == \
        ("440000N", "0730000W", "450000N", "0730000W", "450000N", "0720000W", "440000N", "0720000W")                   # SW, NW, NE, SE
    assert dsi[264:273] == "0000000.0" and dsi[273:277] == "0300" and dsi[277:281] == "0300" and dsi[281:285] == "0121" and dsi[285:289] == "0121"
    assert dsi[289:291] == "99" and dsi[492:516] == "NOT AN OFFICIAL PRODUCT." and len(dsi) == 648                      # 4 of 14641 posts unknown: a partial cell
    # the Accuracy record (3.12 e): nothing is claimed
    acc = data[728:3428].decode("ascii")
    assert acc[0:3] == "ACC" and acc[3:19] == "NA  " * 4 and acc[55:57] == "00" and acc[57:].strip() == "" and len(acc) == 2700

    # the data records (3.12 f): sentinel, counts, elevations in sign and magnitude, checksum
    rec = data[3428:3428 + 254]
    assert rec[0] == 0xAA and rec[1:8] == bytes(7) and rec[8:10] == b"\x80\x28"                # the first post is -40: the sign bit and 40, not a complement
    assert rec[10:12] == b"\x80\x23" and rec[8 + 2 * 8:8 + 2 * 9] == b"\x00\x00" and rec[8 + 2 * 9:8 + 2 * 10] == b"\x00\x05"
    assert struct.unpack(">I", rec[-4:])[0] == sum(rec[:-4])
    third = data[3428 + 3 * 254:3428 + 4 * 254]
    assert third[1:4] == b"\x00\x00\x03" and third[4:6] == b"\x00\x03" and third[8 + 2 * 7:8 + 2 * 8] == b"\xff\xff"       # the unknown post: all bits set
    # read back by a reader written from the same specification: every post as it was given
    back = read_dted(data)
    want = [[None if v is None or v < -12000 or v > 9000 else v for v in col] for col in cols]
    assert back["columns"] == want and (back["lat"], back["lon"], back["lat_step"], back["lon_step"], back["n_lat"], back["n_lon"]) == (44, -73, 30, 30, 121, 121)

    # a whole cell with nothing unknown is a complete cell; south and east of the origin the letters change
    with open(tmp_path / "s05.dt0", "w+b") as fh:
        D.write(fh, -5, 7, 0, [array("h", [100] * 121)] * 121)
    whole = (tmp_path / "s05.dt0").read_bytes()
    assert whole[80 + 289:80 + 291] == b"00" and whole[4:20] == b"0070000E0050000S" and read_dted(whole)["columns"][120] == [100] * 121
    # a zone with wider longitude spacing: fewer records, each as long
    with open(tmp_path / "n72.dt0", "w+b") as fh:
        D.write(fh, 72, 10, 0, [[1] * 121] * 41)
    far = read_dted((tmp_path / "n72.dt0").read_bytes())
    assert (far["n_lon"], far["n_lat"], far["lon_step"], far["lat_step"]) == (41, 121, 90, 30)
    # the wrong number of lines, or of posts in one, is refused; so is a cell that is not on the map
    for bad in ([[1] * 121] * 120, [[1] * 121] * 122, [[1] * 120] * 121):
        with pytest.raises(ValueError), open(tmp_path / "bad.dt0", "w+b") as fh:
            D.write(fh, 44, -73, 0, bad)
    for lat, lon in ((90, 0), (-91, 0), (0, 180), (0, -181), (44.5, 0)):
        with pytest.raises(ValueError), open(tmp_path / "bad.dt0", "w+b") as fh:
            D.write(fh, lat, lon, 0, [[1] * 121] * 121)
    assert all("meshfu" not in open(os.path.join(HERE, "server", f)).read().replace("meshfu-", "").replace("MeshFu", "").replace("MESHFU", "").lower() or f == "__init__.py"
               for f in ("dted.py", "heights.py", "packs.py"))                                # the three helpers use nothing of MeshFu
    assert "import meshfu" not in open(os.path.join(HERE, "server", "__init__.py")).read() and "from meshfu" not in open(os.path.join(HERE, "server", "__init__.py")).read()


def test_resampling_takes_heights_as_they_are_and_says_when_it_cannot():
    grid, side = HT.grid_from(SQUARE)
    assert side == 1201 and HT.SIDES[side] == 3 and not HT.has_unknown(grid)
    at = lambda r, c: height(r, c, side)
    # level 1 where spacing is 3 by 3: every height is a post
    assert HT.plan(1201, 3, 3) == {"source_arcsec": 3.0, "every_lat": 1.0, "every_lon": 1.0, "method": "copy", "finer": False}
    cols = list(HT.columns(grid, side, 3, 3))
    assert len(cols) == 1201 and all(len(c) == 1201 for c in cols) and list(cols[0][:3]) == [at(0, 0), at(1, 0), at(2, 0)] and cols[1200][1200] == at(1200, 1200) and cols[7][300] == at(300, 7)
    # level 0: every 10th height each way; further north every 10th by every 20th. Heights as they are: none averaged
    assert HT.plan(1201, 30, 30)["method"] == "thin" and HT.plan(1201, 30, 60)["every_lon"] == 20
    cols = list(HT.columns(grid, side, 30, 60))
    assert len(cols) == 61 and len(cols[0]) == 121 and cols[2][5] == at(50, 40) and cols[60][120] == at(1200, 1200)
    # level 2 asks for a post every arc second: finer than a height every 3, so posts lie between heights
    p = HT.plan(1201, 1, 1)
    assert p["method"] == "interpolate" and p["finer"] and HT.plan(3601, 1, 1)["method"] == "copy" and HT.plan(3601, 3, 6) == dict(HT.plan(3601, 3, 6), method="thin", finer=False)
    cols = list(HT.columns(grid, side, 1, 6))                                     # far north: 3601 posts on each of 601 lines
    assert len(cols) == 601 and len(cols[0]) == 3601
    assert cols[5][300] == at(100, 10) and cols[600][3600] == at(1200, 1200)      # a post on a height is that height
    lo, hi = sorted((at(100, 10), at(101, 10)))
    assert lo <= cols[5][301] <= hi and cols[5][301] == round(at(100, 10) + (at(101, 10) - at(100, 10)) / 3)       # between two: on the straight line, nothing added
    # a square with unknown heights is not smoothed over: the nearest height, unknown included
    holed, _ = HT.grid_from(made_up_square(unknown=[(100, 10)]))
    assert HT.has_unknown(holed)
    near = list(HT.columns(holed, side, 1, 6, nearest=True))
    assert near[5][300] == -32768 and near[5][301] == -32768 and near[5][302] == at(101, 10) and near[5][298] == at(99, 10)
    assert D.encode(near[5])[1] == 3                                              # and those posts are written as unknown

    # what is taken as a square: the plain file, gzipped, or zipped with one .hgt inside; nothing of another size
    assert HT.unpack(SQUARE) == SQUARE and HT.unpack(gzip.compress(SQUARE, 1)) == SQUARE
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("N44W073.hgt", SQUARE)
    assert HT.unpack(z.getvalue()) == SQUARE
    for bad in (b"", b"abc", SQUARE[:-2], SQUARE + b"\x00\x00", gzip.compress(b"x" * 5000), b"\x1f\x8bnot gzip", b"PKnot a zip"):
        with pytest.raises(HT.HeightsError):
            HT.unpack(bad)
    with pytest.raises(HT.HeightsError, match=r"^This plugin does not take that elevation file\. It takes an \.hgt file of 3601 by 3601 heights"):
        HT.unpack(b"abc")
    assert HT.square_name(44, -73) == "N44W073" and HT.square_name(-5, 7) == "S05E007" and HT.parse_name("N44W073") == (44, -73) and HT.parse_name("S05E007") == (-5, 7)
    assert [HT.parse_name(n) for n in ("N90E000", "N44W181", "S00E010", "N10W000", "n44w073", "N44W73", "", None)] == [None] * 8


# ------------------------------------------------------------------------------------ packages and map sources
def test_a_package_has_the_layout_tak_apps_read(tmp_path):
    cell = tmp_path / "cell.dt1"
    cell.write_bytes(b"UHL1" + b"x" * 100)
    out = str(tmp_path / "pack.zip")
    size = P.package(out, "meshfu-terrain-1234", 'Hills & "valleys"', {"DTED/w073/n44.dt1": str(cell), "DTED/w072/n44.dt1": b"UHL1 bytes"}, {"DTED/about.txt": b"where it came from"})
    assert size == os.path.getsize(out) and not os.path.exists(out + ".part")
    with zipfile.ZipFile(out) as z:
        assert z.namelist() == ["MANIFEST/manifest.xml", "DTED/w073/n44.dt1", "DTED/w072/n44.dt1", "DTED/about.txt"]
        man = ET.fromstring(z.read("MANIFEST/manifest.xml"))
        assert z.read("DTED/w073/n44.dt1") == cell.read_bytes() and z.read("DTED/about.txt") == b"where it came from"
    assert man.tag == "MissionPackageManifest" and man.get("version") == "2"
    params = {p.get("name"): p.get("value") for p in man.findall("Configuration/Parameter")}
    assert params == {"uid": "meshfu-terrain-1234", "name": 'Hills & "valleys"'}
    # every file a TAK app is to import is named; the note is in the zip but not named, so the app leaves it alone
    assert [(c.get("zipEntry"), c.get("ignore")) for c in man.findall("Contents/Content")] == [("DTED/w073/n44.dt1", "false"), ("DTED/w072/n44.dt1", "false")]
    for bad in ("../x.dt1", "/etc/x", "MANIFEST/manifest.xml", "manifest/x.xml", "a\\b", "", "x" * 200):
        with pytest.raises(P.PackError):
            P.package(str(tmp_path / "bad.zip"), "u", "n", {bad: b"x"})
    assert not os.path.exists(tmp_path / "bad.zip") and not os.path.exists(str(tmp_path / "bad.zip") + ".part")


def test_a_map_source_file_for_a_made_up_layer():
    xml = P.map_source("Hill map <north> & south", "https://tiles.example.org/hills/{z}/{x}/{y}.png?style=a&v=2", 3, 15, "png")
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<customMapSource>')
    root = ET.fromstring(xml.encode())
    got = {el.tag: el.text for el in root}
    # the elements ATAK's reader needs (name, url, maxZoom) and the ones it uses when present
    assert root.tag == "customMapSource" and got == {"name": "Hill map <north> & south", "minZoom": "3", "maxZoom": "15", "tileType": "png", "tileUpdate": "None",
                                                     "url": "https://tiles.example.org/hills/{$z}/{$x}/{$y}.png?style=a&v=2", "backgroundColor": "#000000"}
    # an address a map server counts rows first in keeps its order; one written the map source's way already is left alone
    assert "<url>http://192.0.2.7:8080/t/{$z}/{$y}/{$x}</url>" in P.map_source("Rows first", "http://192.0.2.7:8080/t/{z}/{y}/{x}", 0, 16, "jpg")
    assert P.mobac_url("https://example.org/{$z}/{$x}/{$y}.png") == "https://example.org/{$z}/{$x}/{$y}.png"
    for bad in (("", "https://example.org/{z}/{x}/{y}.png", 0, 10, "png"), ("No tile numbers", "https://example.org/map.png", 0, 10, "png"), ("A file", "file:///etc/{z}/{x}/{y}", 0, 10, "png"),
                ("Script", "javascript:{z}{x}{y}", 0, 10, "png"), ("Zooms", "https://example.org/{z}/{x}/{y}.png", 12, 3, "png"), ("Zooms", "https://example.org/{z}/{x}/{y}.png", 0, 40, "png"),
                ("Zooms", "https://example.org/{z}/{x}/{y}.png", "a", 3, "png"), ("Kind", "https://example.org/{z}/{x}/{y}.pbf", 0, 14, "pbf"), ("Space", "https://example.org/{z}/{x}/{y} .png", 0, 14, "png")):
        with pytest.raises(P.PackError):
            P.map_source(*bad)
    assert P.file_stem('Hill map: <north>/"south"') == "Hill map northsouth" and P.file_stem("../..") == "file"


def test_which_map_files_a_tak_app_opens(tmp_path):
    mbtiles(str(tmp_path / "raster.mbtiles"))
    mbtiles(str(tmp_path / "jpg.mbtiles"), fmt="jpg", tile=b"\xff\xd8\xff\xe0" + b"\x00" * 20)
    mbtiles(str(tmp_path / "vector.mbtiles"), fmt="pbf", tile=gzip.compress(b"\x1a\x05roads"))
    mbtiles(str(tmp_path / "said-png.mbtiles"), fmt="png", tile=gzip.compress(b"\x1a\x05roads"))     # says pictures, holds something else
    mbtiles(str(tmp_path / "wide.mbtiles"), extra_column=True)
    (tmp_path / "text.mbtiles").write_text("not a database at all, only words")
    sqlite3.connect(str(tmp_path / "other.mbtiles")).executescript("CREATE TABLE things (a TEXT);")
    about = lambda name: P.mbtiles_about(str(tmp_path / name))
    assert about("raster.mbtiles") == {"ok": True, "why": "", "format": "png", "zooms": "0-1"} and about("jpg.mbtiles")["format"] == "jpg"
    assert (about("vector.mbtiles")["ok"], about("vector.mbtiles")["why"]) == (False, "vector") and about("said-png.mbtiles")["why"] == "vector"
    assert about("wide.mbtiles")["why"] == "columns" and about("text.mbtiles")["why"] == "unreadable" and about("other.mbtiles")["why"] == "not_mbtiles" and about("missing.mbtiles")["why"] == "unreadable"
    # a GeoPackage is a map to a TAK app when it lists a table of tiles
    for name, kinds in (("tiles.gpkg", ["features", "tiles"]), ("shapes.gpkg", ["features"])):
        db = sqlite3.connect(str(tmp_path / name))
        db.execute("CREATE TABLE gpkg_contents (table_name TEXT, data_type TEXT)")
        db.executemany("INSERT INTO gpkg_contents VALUES (?,?)", [("t%d" % i, k) for i, k in enumerate(kinds)])
        db.commit(); db.close()
    assert P.gpkg_about(str(tmp_path / "tiles.gpkg"))["ok"] and P.gpkg_about(str(tmp_path / "shapes.gpkg"))["why"] == "no_tiles" and P.gpkg_about(str(tmp_path / "raster.mbtiles"))["why"] == "unreadable"


# ------------------------------------------------------------------------------------------------ in MeshFu
def test_enabling_it_fetches_makes_and_hands_over_nothing(server):
    asked, real = [], server.t.ctx.fetch
    server.t.ctx.fetch = lambda *a, **k: (asked.append(a), real(*a, **k))[1]
    try:
        v = view(server)
        assert v["conf"] == {"fetch_elevation": False, "maps": {"usgs-topo": False, "usgs-imagery": False}}        # every online source: its own switch, disabled
        assert v["squares"] == [] and v["jobs"] == [] and v["handed"] == [] and v["packs"] == [] and v["running"] == "" and device_list(server) == {}
        assert [(s["key"], s["kind"], s["state"]) for s in v["sources"]] == [("usgs-topo", "third", "disabled"), ("usgs-imagery", "third", "disabled")]
        assert v["limits"] == {"cells": 4, "door_mb": 100, "squares": 40, "jobs": 30, "upload_mb": 30} and v["can"] == {"fetch": True, "maps": True, "files": True, "coverage": True}     # Coverage lends what it keeps (here nothing yet)
        # an area with no elevation kept here is refused, with the reason, and nothing is asked of the internet
        why = job(server, (44.2, -72.8, 44.6, -72.3), expect=409)
        assert why == "No elevation is kept here for N44 W073. Add its file under Elevation kept on this server, or enable fetching it from the internet."
        # no map source is offered while every one is disabled: no file, no package, nothing to hand over
        assert server.get("/api/tak-terrain/maps/usgs-topo/file", headers=H).status_code == 409 and server.get("/api/tak-terrain/maps/file", headers=H).status_code == 409
        r = server.post("/api/tak-terrain/hand", json={"kind": "maps"}, headers=H)
        assert r.status_code == 409 and r.json()["detail"] == "No map source is enabled."
        assert asked == [] and view(server)["jobs"] == [] and device_list(server) == {} and os.listdir(server.t.squares_dir) == []
        # MeshFu dark: the source enabled and allowed, and still nothing is fetched
        assert server.put("/api/tak-terrain", json={"fetch_elevation": True}, headers=H).json()["conf"]["fetch_elevation"] is True
        server.post("/api/dark", json={"on": True}, headers=H)
        assert view(server)["dark"] is True
        assert job(server, (44.2, -72.8, 44.6, -72.3), expect=409) == "No elevation is kept here for N44 W073. MeshFu is dark, so nothing is fetched. Add its file under Elevation kept on this server."
        assert asked == []
    finally:
        server.post("/api/dark", json={"on": False}, headers=H)
        del server.t.ctx.fetch


def test_settings_are_checked(mf):
    for bad in ({"fetch_elevation": "yes"}, {"fetch_elevation": 1}, {"maps": ["usgs-topo"]}, {"maps": {"osm": True}}, {"maps": {"usgs-topo": "on"}}, {"other": True}, {"fetch_elevation": True, "maps": {"x": True}}):
        r = mf.put("/api/tak-terrain", json=bad, headers=H)
        assert r.status_code == 400, bad
    assert view(mf)["conf"] == {"fetch_elevation": False, "maps": {"usgs-topo": False, "usgs-imagery": False}}        # nothing of a refused change was saved
    assert mf.put("/api/tak-terrain", json={"maps": {"usgs-imagery": True}}, headers=H).json()["conf"]["maps"] == {"usgs-topo": False, "usgs-imagery": True}
    # who may do what: reading for anyone signed in, nothing for anyone who is not
    for method, path in (("GET", "/api/tak-terrain"), ("PUT", "/api/tak-terrain"), ("POST", "/api/tak-terrain/jobs"), ("POST", "/api/tak-terrain/hand"), ("GET", "/api/tak-terrain/maps/file"),
                         ("PUT", "/api/tak-terrain/squares"), ("DELETE", "/api/tak-terrain/hand/" + "0" * 64), ("GET", "/api/tak-terrain/jobs/000000000000/file")):
        assert mf.request(method, path, json={} if method in ("PUT", "POST") else None).status_code == 401, path


def test_a_job_from_made_up_elevation_reaches_the_devices_and_is_taken_back(server):
    v = add_square(server, "N44W073.hgt.gz", gzip.compress(SQUARE, 1))
    assert [(s["name"], s["title"], s["arcsec"], s["source"], s["note"], s["bytes"]) for s in v["squares"]] == [("N44W073", "N44 W073", 3, "upload", "N44W073.hgt.gz", len(SQUARE))]
    j = job(server, (44.2, -72.8, 44.6, -72.3), level=1, name="Green hills")
    assert j["state"] == "done" and j["error"] == "" and j["name"] == "Green hills" and j["level"] == 1 and j["box"] == [44.2, -72.8, 44.6, -72.3] and j["cells_text"] == "N44 W073"
    cell = j["cells"][0]
    # the job says where the heights came from, how far apart they were, and how they became posts
    assert (cell["state"], cell["file"], cell["source"], cell["source_text"]) == ("made", "DTED/w073/n44.dt1", "upload", "file N44W073.hgt.gz added on this server")
    assert (cell["source_arcsec"], cell["lat_arcsec"], cell["lon_arcsec"], cell["method"], cell["finer"], cell["voids"], cell["posts"]) == (3, 3, 3, "copy", False, 0, 1201 * 1201)
    assert (cell["min"], cell["max"], cell["bytes"]) == (-150, 1749, 3428 + 1201 * 2414) and (j["source"], j["source_arcsec"], j["finer"], j["handed"], j["too_large"]) == ("upload", 3, False, "", False)
    assert not os.path.exists(server.t.work_dir) or os.listdir(server.t.work_dir) == []          # the loose files are gone once packed

    # Download: one zip that is a TAK data package and, opened by hand, a DTED folder
    r = server.get("/api/tak-terrain/jobs/%s/file" % j["id"], headers=H)
    assert r.status_code == 200 and "Green%20hills.zip" in r.headers["content-disposition"] and len(r.content) == j["bytes"]
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert z.namelist() == ["MANIFEST/manifest.xml", "DTED/w073/n44.dt1", "DTED/about.txt"]
        man = ET.fromstring(z.read("MANIFEST/manifest.xml"))
        back = read_dted(z.read("DTED/w073/n44.dt1"))
        about = z.read("DTED/about.txt").decode()
    assert [c.get("zipEntry") for c in man.findall("Contents/Content")] == ["DTED/w073/n44.dt1"]
    assert {p.get("name"): p.get("value") for p in man.findall("Configuration/Parameter")} == {"uid": "meshfu-terrain-" + j["uid"], "name": "Green hills"}
    # read back: every post is the made-up land's height at that place
    assert (back["lat"], back["lon"], back["n_lat"], back["n_lon"], back["lat_step"], back["lon_step"]) == (44, -73, 1201, 1201, 3, 3)
    assert all(back["columns"][c][r] == height(r, c, 1201) for c in (0, 1, 599, 1200) for r in (0, 1, 2, 700, 1200))
    assert back["columns"][0][0] == -150 and back["dsi"][59:64] == "DTED1" and back["dsi"][289:291] == "00" and "NOT AN OFFICIAL PRODUCT" in back["dsi"] and "HGT FILE" in back["dsi"]
    assert "not an official product" in about and "N44 W073 (DTED/w073/n44.dt1): from file N44W073.hgt.gz added on this server; the data has a height every 3 arc seconds" in about
    assert "every height of the data is a post" in about and "Terrain Tiles" not in about and "atak/DTED" in about

    # handed to the devices: a stand-in TAK app finds it in the server's list of data packages and fetches the same bytes
    v = server.post("/api/tak-terrain/hand", json={"kind": "job", "id": j["id"]}, headers=H).json()
    digest = hashlib.sha256(r.content).hexdigest()
    assert [(h["hash"], h["kind"], h["ref"], h["name"], h["size"]) for h in v["handed"]] == [(digest, "job", j["id"], "Green hills.zip", j["bytes"])] and v["jobs"][0]["handed"] == digest
    listed = device_list(server)
    assert list(listed) == ["Green hills.zip"] and listed["Green hills.zip"]["Hash"] == digest and listed["Green hills.zip"]["Size"] == j["bytes"] and listed["Green hills.zip"]["SubmissionUser"] == PID
    status, body = device(server, "/Marti/sync/content?hash=" + digest)
    assert status == 200 and body == r.content
    # handed over again: still one file; taken back: gone from the devices' list, and the job stays
    assert len(server.post("/api/tak-terrain/hand", json={"kind": "job", "id": j["id"]}, headers=H).json()["handed"]) == 1 and len(device_list(server)) == 1
    v = server.delete("/api/tak-terrain/hand/" + digest, headers=H).json()
    assert v["handed"] == [] and v["jobs"][0]["handed"] == "" and device_list(server) == {} and device(server, "/Marti/sync/content?hash=" + digest)[0] == 404
    assert server.delete("/api/tak-terrain/hand/" + digest, headers=H).status_code == 404 and server.delete("/api/tak-terrain/hand/nonsense", headers=H).status_code == 404
    # a job that is removed takes what was handed of it with it
    server.post("/api/tak-terrain/hand", json={"kind": "job", "id": j["id"]}, headers=H)
    assert len(device_list(server)) == 1
    v = server.delete("/api/tak-terrain/jobs/" + j["id"], headers=H).json()
    assert v["jobs"] == [] and v["handed"] == [] and device_list(server) == {} and os.listdir(server.t.packages_dir) == []
    assert server.get("/api/tak-terrain/jobs/%s/file" % j["id"], headers=H).status_code == 404 and server.post("/api/tak-terrain/hand", json={"kind": "job", "id": j["id"]}, headers=H).status_code == 404
    # the square stays until it is removed
    assert [s["name"] for s in server.delete("/api/tak-terrain/squares/N44W073", headers=H).json()["squares"]] == [] and server.delete("/api/tak-terrain/squares/N44W073", headers=H).status_code == 404
    assert server.delete("/api/tak-terrain/squares/N44W073", headers=H).json()["detail"] == "There is no such elevation file here."


def test_the_note_in_a_package_counts_unknown_posts_in_words():
    cell = {"title": "N44 W073", "state": "made", "file": "DTED/w073/n44.dt1", "source_text": "file N44W073.hgt added on this server", "source_arcsec": 3,
            "lat_arcsec": 3, "lon_arcsec": 3, "method": "copy", "finer": False, "voids": 1, "posts": 1442401}
    job = {"level": 1, "t": 1767225600, "cells": [cell, dict(cell, title="N44 W072", file="DTED/w072/n44.dt1", voids=7)]}
    about = M.Terrain.about_text(job, {"upload"})
    assert " 1 of 1442401 posts is unknown.\r\n" in about and " 7 of 1442401 posts are unknown.\r\n" in about


def test_area_level_and_size_limits_refuse(mf):
    add_square(mf, "N81E010.hgt")
    box = lambda *b: {"box": dict(zip(("south", "west", "north", "east"), b)), "level": 0}
    post = lambda body: mf.post("/api/tak-terrain/jobs", json=body, headers=H)
    # at most four one-degree cells in one job
    r = post(box(44.5, -73.5, 46.5, -71.5))
    assert r.status_code == 400 and r.json()["detail"] == "That area covers 9 one-degree cells. One job makes at most 4: choose a smaller area."
    assert post(box(44, -74, 45, -69)).status_code == 400 and post(box(44.9, -73.1, 45.1, -72.9)).status_code == 409        # five in a row; four, but no elevation for them
    assert M.cells_of({"south": 44, "west": -73, "north": 45, "east": -72})[0] == [(44, -73)] and len(M.cells_of({"south": 44.9, "west": -73.1, "north": 45.1, "east": -72.9})[0]) == 4
    assert M.cells_of({"south": -0.5, "west": 179.5, "north": 0.5, "east": 180})[0] == [(-1, 179), (0, 179)] and M.cells_of({"south": 89.5, "west": 0, "north": 90, "east": 0.5})[0] == [(89, 0)]
    for bad in (box(45, -73, 44, -72), box(44, -72, 45, -73), box(44, -73, 44, -72), box(-91, 0, -90, 1), box(44, 179, 45, 181), box("44", -73, 45, -72), box(None, -73, 45, -72), box(True, 0, 1, 1),
                box(float("1e999"), 0, 1, 1), {"level": 0}, {"box": [44, -73, 45, -72], "level": 0}, dict(box(81.2, 10.2, 81.4, 10.4), level=3), dict(box(81.2, 10.2, 81.4, 10.4), level="1"),
                dict(box(81.2, 10.2, 81.4, 10.4), level=True), dict(box(81.2, 10.2, 81.4, 10.4), name=["x"]), dict(box(81.2, 10.2, 81.4, 10.4), name="x" * 300),
                dict(box(81.2, 10.2, 81.4, 10.4), allow_finer="yes")):
        r = mf.post("/api/tak-terrain/jobs", content=json.dumps(bad).replace("Infinity", "1e999"), headers=dict(H, **{"Content-Type": "application/json"}))
        assert r.status_code in (400, 422), bad
    # each edge is named in a whole sentence of its own, and so is the longest name
    assert [post(b).json()["detail"] for b in (box(-91, 0, -90, 1), box(44, -73, 91, -72), box(44, -181, 45, -72), box(44, 179, 45, 181))] == [
        "The south edge is a number from -90 to 90.", "The north edge is a number from -90 to 90.", "The west edge is a number from -180 to 180.", "The east edge is a number from -180 to 180."]
    assert post(dict(box(81.2, 10.2, 81.4, 10.4), name="x" * 300)).json()["detail"] == "The name must be at most 200 characters."
    assert view(mf)["jobs"] == []
    # a finer level than the heights support is refused unless asked for, and then the cell says so
    why = job(mf, (81.2, 10.2, 81.4, 10.4), level=2, expect=409)
    assert why.startswith("The elevation kept here for N81 E010 has a height every 3 arc seconds, and level 2 needs one every 1.") and view(mf)["jobs"] == []
    j = job(mf, (81.2, 10.2, 81.4, 10.4), level=2, allow_finer=True)
    cell = j["cells"][0]
    assert j["state"] == "done" and j["finer"] and (cell["finer"], cell["method"], cell["source_arcsec"], cell["lat_arcsec"], cell["lon_arcsec"], cell["file"]) == (True, "interpolate", 3, 1, 6, "DTED/e010/n81.dt2")
    with zipfile.ZipFile(mf.t.package_path(j["id"])) as z:
        back = read_dted(z.read("DTED/e010/n81.dt2"))
        about = z.read("DTED/about.txt").decode()
    assert (back["n_lat"], back["n_lon"]) == (3601, 601) and "FINER THAN ITS DATA: NO DETAIL WAS ADDED." in back["dsi"] and "THIS LEVEL IS FINER THAN ITS DATA." in about
    assert back["columns"][5][300] == height(100, 10, 1201) and back["columns"][5][301] == round(height(100, 10, 1201) + (height(101, 10, 1201) - height(100, 10, 1201)) / 3)
    # a coarser level from the same square: heights as they are
    j0 = job(mf, (81.2, 10.2, 81.4, 10.4), level=0)
    assert (j0["cells"][0]["method"], j0["cells"][0]["finer"], j0["cells"][0]["lat_arcsec"], j0["cells"][0]["lon_arcsec"], j0["name"]) == ("thin", False, 30, 180, "Elevation N81 E010")

    # squares: named after the square, of a size that is one, and not too large
    put = lambda name, data: mf.put("/api/tak-terrain/squares?name=" + name, content=data, headers=H)
    assert put("hills.hgt", SQUARE).status_code == 400 and put("N44W073.hgt", SQUARE[:-2]).status_code == 400 and put("N44W073.hgt", b"").status_code == 400 and put("N91W073.hgt", SQUARE).status_code == 400
    assert put("N44W073.hgt", b"\x00" * (30 * 1024 * 1024 + 1)).status_code == 413
    assert [s["name"] for s in view(mf)["squares"]] == ["N81E010"]
    # a package larger than MeshFu's door for TAK files keeps in one file is not handed over, and the list says so
    mf.mod.DOOR_MOST = 1000
    try:
        v = view(mf)
        assert all(x["too_large"] for x in v["jobs"])
        r = mf.post("/api/tak-terrain/hand", json={"kind": "job", "id": j0["id"]}, headers=H)
        assert r.status_code == 413 and "MeshFu keeps at most 0 MB" in r.json()["detail"] and view(mf)["handed"] == []
    finally:
        mf.mod.DOOR_MOST = 100 * 1024 * 1024
    for bad in ({"kind": "job", "id": "nope"}, {"kind": "other", "id": "x"}, {"kind": ["job"]}, {"kind": "pack", "id": "plan:../../meshfu.db"}, {"kind": "pack", "id": "layer:nope"}, {"kind": "job", "id": "x" * 400}):
        assert mf.post("/api/tak-terrain/hand", json=bad, headers=H).status_code in (400, 404), bad


def test_elevation_is_fetched_only_through_its_switch_and_permission(tmp_path):
    # without the permission: the switch alone fetches nothing
    c = start(tmp_path / "a", optional=[])
    try:
        asked = []
        c.t.ctx.fetch = lambda url, **k: asked.append(url) or (200, {}, gzip.compress(SQUARE, 1))
        assert view(c)["can"] == {"fetch": False, "maps": False, "files": False, "coverage": True}
        c.put("/api/tak-terrain", json={"fetch_elevation": True}, headers=H)
        assert "allow this plugin to fetch it (Permissions)" in job(c, (44.2, -72.8, 44.6, -72.3), expect=409) and asked == []
    finally:
        stop(c)
    c = start(tmp_path / "b")
    try:
        asked = []
        c.t.ctx.fetch = lambda url, **k: asked.append(url) or (200, {}, gzip.compress(SQUARE, 1))
        add_square(c, "N44W073.hgt")
        # allowed but disabled: the square kept here is used, the one missing is not fetched
        assert "enable fetching it from the internet" in job(c, (44.2, -72.8, 44.6, -71.3), expect=409) and asked == []
        c.put("/api/tak-terrain", json={"fetch_elevation": True}, headers=H)
        j = job(c, (44.2, -72.8, 44.6, -71.3), level=0)
        # enabled and allowed: only the missing square is asked for, at the public set's address for it
        assert asked == ["https://s3.amazonaws.com/elevation-tiles-prod/skadi/N44/N44W072.hgt.gz"] and j["state"] == "done" and j["cells_text"] == "N44 W073, N44 W072"
        assert [(x["source"], x["source_text"], x["beyond_survey"]) for x in j["cells"]] == [("upload", "file N44W073.hgt added on this server", False),
                                                                                      ("terrain-tiles", "Terrain Tiles (AWS Open Data), square N44W072", False)]
        assert j["source"] == "mixed" and {s["name"]: s["source"] for s in view(c)["squares"]} == {"N44W072": "terrain-tiles", "N44W073": "upload"}
        with zipfile.ZipFile(c.t.package_path(j["id"])) as z:
            assert z.namelist() == ["MANIFEST/manifest.xml", "DTED/w073/n44.dt0", "DTED/w072/n44.dt0", "DTED/about.txt"]
            about = z.read("DTED/about.txt").decode()
            assert "TERR TILES" in read_dted(z.read("DTED/w072/n44.dt0"))["dsi"]
        assert "Terrain Tiles (https://registry.opendata.aws/terrain-tiles/) asks for this credit:" in about and "courtesy of the U.S. Geological Survey" in about
        # once kept, a square is not fetched again
        assert job(c, (44.2, -71.8, 44.6, -71.3), level=0)["state"] == "done" and len(asked) == 1
        # the source has nothing, or cannot be reached: the job says so, and makes what it can
        c.t.ctx.fetch = lambda url, **k: asked.append(url) or (404, {}, b"")
        j = job(c, (44.2, -72.8, 44.6, -70.3), level=0)
        assert j["state"] == "done" and j["error"] == "some" and [x["state"] for x in j["cells"]] == ["made", "made", "failed"] and "The source has no elevation for N44 W071" in j["cells"][2]["why"]

        def down(url, **k):
            raise OSError("no route to host")
        c.t.ctx.fetch = down
        j = job(c, (10.2, 10.2, 10.4, 10.4), level=0)
        assert j["state"] == "failed" and "could not be fetched: no route to host" in j["error"] and not os.path.exists(c.t.package_path(j["id"]))
        assert c.post("/api/tak-terrain/hand", json={"kind": "job", "id": j["id"]}, headers=H).status_code == 404
    finally:
        stop(c)


def test_elevation_the_coverage_plugin_keeps_is_used_before_anything_is_fetched(mf, tmp_path):
    """The Coverage estimate plugin keeps squares of the same public set offline, in its own folder, and lends them as
    bytes (its service "coverage.square": a square's name -> base64 of its file, or None); here a stand-in for that
    service answers with made-up squares. A job uses them first, and fetches nothing."""
    ph = mf.app.state.phost
    assert ph.enabled("coverage") and view(mf)["can"]["coverage"] is True              # on, and lending (nothing kept yet)
    real = ph.services[("coverage", "square")]
    held = tmp_path / "held"
    held.mkdir()
    (held / "N44W072.hgt").write_bytes(SQUARE)
    (held / "N10E010.hgt").write_bytes(b"\x00" * 1000)                                   # not a square of a size this plugin takes
    fetched = []

    import base64

    def square(name=""):
        return {"N44W072": base64.b64encode(SQUARE).decode(), "N10E010": base64.b64encode(b"\x00" * 1000).decode(), "N11E010": "not base64 !", "N12E010": 7}.get(name)
    mf.t.ctx.fetch = lambda url, **k: fetched.append(url) or (404, {}, b"")
    ph.services[("coverage", "square")] = square
    try:
        assert view(mf)["can"]["coverage"] is True
        # fetching is disabled: the cell Coverage keeps can be made, the one it has not is refused, with the reason
        assert job(mf, (44.2, -71.8, 44.6, -70.5), expect=409) == "No elevation is kept here for N44 W071. Add its file under Elevation kept on this server, or enable fetching it from the internet."
        j = job(mf, (44.2, -71.8, 44.6, -71.3), level=1)
        cell = j["cells"][0]
        assert j["state"] == "done" and j["source"] == "coverage" and (cell["source"], cell["source_arcsec"], cell["method"], cell["finer"]) == ("coverage", 3, "copy", False)
        assert cell["source_text"] == "Terrain Tiles (AWS Open Data), square N44W072, as the Coverage estimate plugin keeps it"
        assert fetched == [] and view(mf)["squares"] == [] and os.listdir(mf.t.squares_dir) == []      # nothing fetched, nothing copied
        with zipfile.ZipFile(mf.t.package_path(j["id"])) as z:
            back = read_dted(z.read("DTED/w072/n44.dt1"))
            about = z.read("DTED/about.txt").decode()
        assert all(back["columns"][c][r] == height(r, c, 1201) for c in (0, 7, 1200) for r in (0, 300, 1200))
        assert "TERR TILES" in back["dsi"] and "as the Coverage estimate plugin keeps it" in about and "courtesy of the U.S. Geological Survey" in about     # its credit goes with it
        # a finer level than its heights is refused as for any square
        assert job(mf, (44.2, -71.8, 44.6, -71.3), level=2, expect=409).startswith("The elevation kept here for N44 W072 has a height every 3 arc seconds, and level 2 needs one every 1.")
        # an answer that is not a square this plugin takes (wrong size, no file, not a path) is not used
        for box in ((10.2, 10.2, 10.4, 10.4), (11.2, 10.2, 11.4, 10.4), (12.2, 10.2, 12.4, 10.4)):
            assert job(mf, box, level=0, expect=409).startswith("No elevation is kept here for N1")
        # a square added on this server goes first
        add_square(mf, "N44W072.hgt", SQUARE)
        assert job(mf, (44.2, -71.8, 44.6, -71.3), level=0)["cells"][0]["source"] == "upload" and fetched == []
    finally:
        ph.services[("coverage", "square")] = real
        del mf.t.ctx.fetch
    assert view(mf)["can"]["coverage"] is True
    assert sorted(os.listdir(os.path.join(mf.t.ctx.data_dir, "borrowed"))) == ["N44W072.hgt"]          # the borrowed copy, beside the kept squares, not among them


def test_map_sources_only_where_a_tak_app_can_fetch_the_tiles(server, tmp_path):
    # a map layer of this server: its tiles need a MeshFu sign-in, which a TAK app cannot give
    data = mbtiles(str(tmp_path / "made-up.mbtiles"))
    layer = server.post("/api/layers/file?name=made-up.mbtiles&label=Made-up%20map", content=data, headers=H).json()
    assert server.get("/api/layers/%s/0/0/0" % layer["id"], headers=H).status_code == 200 and server.get("/api/layers/%s/0/0/0" % layer["id"]).status_code == 401
    v = view(server)
    own = [s for s in v["sources"] if s["kind"] == "own"]
    assert [(s["key"], s["name"], s["state"], s["tiles"]) for s in own] == [("layer:" + layer["id"], "Made-up map", "sign_in", "/api/layers/%s/{z}/{x}/{y}" % layer["id"])]
    assert server.get("/api/tak-terrain/maps/layer:%s/file" % layer["id"], headers=H).status_code == 404        # so no map source is made for it
    # a layer of this server that is one of the third-party maps (added from MeshFu's own list of maps) is listed once, as theirs
    assert server.post("/api/layers", json={"catalog": "usgs-topo"}, headers=H).status_code == 200
    assert [s["key"] for s in view(server)["sources"]] == ["layer:" + layer["id"], "usgs-topo", "usgs-imagery"]
    # a third party's map whose terms allow it: its own switch
    v = server.put("/api/tak-terrain", json={"maps": {"usgs-topo": True}}, headers=H).json()
    assert {s["key"]: s["state"] for s in v["sources"] if s["kind"] == "third"} == {"usgs-topo": "enabled", "usgs-imagery": "disabled"}
    r = server.get("/api/tak-terrain/maps/usgs-topo/file", headers=H)
    got = {el.tag: el.text for el in ET.fromstring(r.content)}
    assert r.status_code == 200 and 'filename="USGS Topo (United States).xml"' in r.headers["content-disposition"]
    assert got["name"] == "USGS Topo (United States)" and got["url"] == "https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{$z}/{$y}/{$x}" and (got["minZoom"], got["maxZoom"]) == ("0", "16")
    assert server.get("/api/tak-terrain/maps/usgs-imagery/file", headers=H).status_code == 409
    r = server.get("/api/tak-terrain/maps/file", headers=H)
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert z.namelist() == ["MANIFEST/manifest.xml", "maps/USGS Topo (United States).xml", "maps/about.txt"]
        assert [c.get("zipEntry") for c in ET.fromstring(z.read("MANIFEST/manifest.xml")).findall("Contents/Content")] == ["maps/USGS Topo (United States).xml"]
        assert "U.S. Geological Survey, National Geospatial Program" in z.read("maps/about.txt").decode()
    assert not os.path.exists(server.t.work_dir) or os.listdir(server.t.work_dir) == []
    # handed to the devices, and handed again after a change: one package, the newer one
    v = server.post("/api/tak-terrain/hand", json={"kind": "maps"}, headers=H).json()
    first = v["maps_handed"]
    assert first and list(device_list(server)) == ["Map sources from MeshFu.zip"]
    server.put("/api/tak-terrain", json={"maps": {"usgs-imagery": True}}, headers=H)
    v = server.post("/api/tak-terrain/hand", json={"kind": "maps"}, headers=H).json()
    assert v["maps_handed"] != first and [h["kind"] for h in v["handed"]] == ["maps"] and len(device_list(server)) == 1
    status, body = device(server, "/Marti/sync/content?hash=" + v["maps_handed"])
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        assert status == 200 and z.namelist() == ["MANIFEST/manifest.xml", "maps/USGS Topo (United States).xml", "maps/USGS Imagery (United States).xml", "maps/about.txt"]
    assert server.delete("/api/tak-terrain/hand/" + v["maps_handed"], headers=H).json()["maps_handed"] == "" and device_list(server) == {}


def test_map_files_are_listed_checked_and_handed_over(server, tmp_path):
    data = mbtiles(str(tmp_path / "raster.mbtiles"))
    raster = server.post("/api/layers/file?name=raster.mbtiles&label=Valley%20map", content=data, headers=H).json()
    vector = server.post("/api/layers/file?name=vector.mbtiles&label=Road%20lines", content=mbtiles(str(tmp_path / "vector.mbtiles"), fmt="pbf", tile=gzip.compress(b"\x1a\x05roads")), headers=H).json()
    # an export of Plan and print, as that plugin lists it
    assert server.put("/api/plugins/v2/plan", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
    exports = os.path.join(server.app.state.phost.ctxs["plan"].data_dir, "exports")
    os.makedirs(exports, exist_ok=True)
    mbtiles(os.path.join(exports, "2026-03-15 101500 Ridge z8-12.mbtiles"))
    v = view(server)
    packs = {p["id"]: p for p in v["packs"]}
    assert set(packs) == {"plan:2026-03-15 101500 Ridge z8-12.mbtiles", "layer:" + raster["id"], "layer:" + vector["id"]} and v["pack_notes"] == []
    assert {(p["from"], p["kind"], p["state"], p["format"]) for p in v["packs"]} == {("layer", "mbtiles", "ok", "png"), ("layer", "mbtiles", "vector", "pbf"), ("plan", "mbtiles", "ok", "png")}
    assert packs["layer:" + raster["id"]] == dict(packs["layer:" + raster["id"]], name="Valley map.mbtiles", state="ok", format="png", zooms="0-1", bytes=len(data), handed="")
    assert packs["layer:" + vector["id"]]["state"] == "vector" and packs["plan:2026-03-15 101500 Ridge z8-12.mbtiles"]["state"] == "ok"
    # a raster map file goes to the devices inside a data package that names it
    v = server.post("/api/tak-terrain/hand", json={"kind": "pack", "id": "layer:" + raster["id"]}, headers=H).json()
    h = v["handed"][0]
    assert (h["kind"], h["ref"], h["name"]) == ("pack", "layer:" + raster["id"], "Valley map.zip") and {p["id"]: p["handed"] for p in v["packs"]}["layer:" + raster["id"]] == h["hash"]
    status, body = device(server, "/Marti/sync/content?hash=" + h["hash"])
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        assert status == 200 and z.namelist() == ["MANIFEST/manifest.xml", "maps/Valley map.mbtiles"] and z.read("maps/Valley map.mbtiles") == data
        assert [c.get("zipEntry") for c in ET.fromstring(z.read("MANIFEST/manifest.xml")).findall("Contents/Content")] == ["maps/Valley map.mbtiles"]
    v = server.post("/api/tak-terrain/hand", json={"kind": "pack", "id": "plan:2026-03-15 101500 Ridge z8-12.mbtiles"}, headers=H).json()
    assert sorted(device_list(server)) == ["2026-03-15 101500 Ridge z8-12.zip", "Valley map.zip"] and len(v["handed"]) == 2
    assert not os.path.exists(server.t.work_dir) or os.listdir(server.t.work_dir) == []
    # vector tiles are not a map a TAK app opens this way: refused
    r = server.post("/api/tak-terrain/hand", json={"kind": "pack", "id": "layer:" + vector["id"]}, headers=H)
    assert r.status_code == 409 and r.json()["detail"] == "A TAK app cannot open that file as a map."
    # a file larger than the door keeps is listed as too large and refused
    server.mod.DOOR_MOST = 2000
    try:
        assert {p["id"]: p["state"] for p in view(server)["packs"]}["layer:" + raster["id"]] == "too_large"
        r = server.post("/api/tak-terrain/hand", json={"kind": "pack", "id": "layer:" + raster["id"]}, headers=H)
        assert r.status_code == 413 and r.json()["detail"] == "That file is larger than the 0 MB MeshFu keeps for TAK devices in one file."
    finally:
        server.mod.DOOR_MOST = 100 * 1024 * 1024
    # taken back, one by one
    for h in v["handed"]:
        server.delete("/api/tak-terrain/hand/" + h["hash"], headers=H)
    assert view(server)["handed"] == [] and device_list(server) == {}


def test_without_its_optional_permissions_it_says_what_it_cannot_reach(tmp_path):
    c = start(tmp_path, optional=[])
    try:
        v = view(c)
        assert v["can"] == {"fetch": False, "maps": False, "files": False, "coverage": True} and v["packs"] == [] and v["pack_notes"] == ["layers_not_allowed"]
        c.put("/api/plugins/v2/plan", json={"enabled": False}, headers=H)                    # Plan and print disabled: its exports cannot be asked for
        assert sorted(view(c)["pack_notes"]) == ["layers_not_allowed", "plan_off"]
        assert [s["kind"] for s in v["sources"]] == ["third", "third"]                       # this server's own layers are not even listed without maps:use
        # what needs no optional permission still works: a square added by hand becomes a package
        add_square(c)
        assert job(c, (44.2, -72.8, 44.6, -72.3), level=0)["state"] == "done"
    finally:
        stop(c)


def test_an_independent_reader_reads_the_files_too(tmp_path):
    """GDAL reads DTED from the same public specification. Where this Python has it (through rasterio), it must read
    what the writer wrote, with every checksum checked; where it has not, this check is skipped."""
    rasterio = pytest.importorskip("rasterio")
    np = pytest.importorskip("numpy")
    grid, side = HT.grid_from(made_up_square(unknown=[(600, 300)]))
    source = np.frombuffer(made_up_square(unknown=[(600, 300)]), dtype=">i2").reshape(side, side)
    for lat, lon, level, name in ((44, -73, 1, "n44.dt1"), (-5, 7, 0, "s05.dt0"), (72, 10, 1, "n72.dt1")):
        lat_step, lon_step, n_lat, n_lon = D.shape(level, lat)
        with open(tmp_path / name, "w+b") as fh:
            D.write(fh, lat, lon, level, HT.columns(grid, side, lat_step, lon_step))
        with rasterio.Env(DTED_VERIFY_CHECKSUM="YES"), rasterio.open(tmp_path / name) as ds:
            got = ds.read(1)
            assert ds.driver == "DTED" and (ds.width, ds.height) == (n_lon, n_lat) and ds.nodata == -32767 and ds.tags()["DTED_NimaDesignator"] == "DTED%d" % level
            # posts sit on the cell's edges, so the picture GDAL makes of them reaches half a post beyond each edge
            assert abs(ds.bounds.left - (lon - lon_step / 7200)) < 1e-9 and abs(ds.bounds.top - (lat + 1 + lat_step / 7200)) < 1e-9
            assert abs(ds.bounds.right - (lon + 1 + lon_step / 7200)) < 1e-9 and abs(ds.bounds.bottom - (lat - lat_step / 7200)) < 1e-9
        want = source[::lat_step // 3, ::lon_step // 3].astype(np.int32)
        want[want == -32768] = -32767
        assert (got == want).all() and (got == -32767).sum() == (1 if level == 1 and lon_step == 3 else int((want == -32767).sum()))
