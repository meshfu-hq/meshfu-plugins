"""Coverage to TAK: a coverage estimate made into an overlay for TAK apps, shared with the devices and taken back, and
a node's outline on their maps. The estimate is made up: a small picture drawn here stands for what the Coverage
plugin's helper would work out (no terrain, no heavy sums), and reaches this plugin the real way, through Coverage's
route and its offered services. The nodes are made up and stored the way a radio's packet stores them. The TAK devices
are stand-ins: plain connections on this machine that ask and read what a TAK app does. No radio and no internet."""
import base64, hashlib, http.client, io, json, random, socket, struct, sys, time, zipfile, zlib
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

from conftest import plugin_module

M = plugin_module("tak-coverage", "__init__")        # the plugin's server part, for its plain functions
O = M.O

H = {"Authorization": "Bearer tok"}
PID = "tak-coverage"
ALL = ["positions:read@all?precision=exact"]
RADIO = "sim1"                                       # a radio that exists only as the id its nodes are kept under
KML = "{http://www.opengis.net/kml/2.2}"
LEGEND = [{"label": "edge", "color": "#3b4cc9"}, {"label": "fair", "color": "#22c55e"}, {"label": "good", "color": "#84cc16"},
          {"label": "strong", "color": "#facc15"}, {"label": "very strong", "color": "#ef4444"}]
VIEW = (-73.0, 44.1, -72.0, 44.9)                    # west, south, east, north: wide enough for a node's whole reach at its middle
NEAR = (-72.6, 44.4, -72.4, 44.6)                    # a stretch of map that shows only part of it
W, HGT = 40, 32                                      # the made-up picture's size
CELL = (1.0 / W) * (0.8 / HGT)                       # one pixel of it on VIEW, in square degrees


# ---- a made-up coverage picture
def png(pixels):
    """Rows of (red, green, blue, opacity) as a PNG, written the plainest way."""
    height, width = len(pixels), len(pixels[0])
    raw = b"".join(b"\x00" + bytes(v for px in row for v in px) for row in pixels)

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def colors():
    return [O.rgb(e["color"]) for e in LEGEND]


def picture():
    """Signal falling off in square rings around the middle (20, 16): very strong, strong, good, fair, edge, then a
    faint fringe below the edge of reception. A gap with no signal inside the fair ring (a hill's shadow), and a small
    covered patch far off in a corner."""
    edge, fair, good, strong, very = colors()
    rows = []
    for y in range(HGT):
        row = []
        for x in range(W):
            d = max(abs(x - 20), abs(y - 16))
            c = very if d <= 2 else strong if d <= 5 else good if d <= 8 else fair if d <= 11 else edge if d <= 13 else None
            px = (*c, 150) if c else (*edge, 40) if d == 14 else (0, 0, 0, 0)
            if x == 30 and 14 <= y <= 18:
                px = (0, 0, 0, 0)
            if x in (2, 3) and y in (2, 3):
                px = (*edge, 110)
            row.append(px)
        rows.append(row)
    return rows


CELLS = {"Very strong signal": 25, "Strong signal": 96, "Good signal": 168, "Fair signal": 235, "Edge of coverage": 204}     # pixels of each level in it


def fake_area(image=None, legend=LEGEND):
    """What Coverage's helper would answer for a stretch of map, without working anything out."""
    data = "data:image/png;base64," + base64.b64encode(image or png(picture())).decode()

    async def run_area(self, nodes, bounds, mode, origin, *a, **k):
        w, s, e, n = bounds
        return {"image": data, "corners": [[w, n], [e, n], [e, s], [w, s]], "nodes": len(nodes[:30]), "unknown_hw": 0, "no_terrain": 0, "mode": mode,
                "legend": legend if mode == "signal" else [{"label": "1 hop", "color": "#16a34a"}], "hops": {}, "t": time.time(), "origin": origin if mode == "hops" else None}
    return run_area


def coverage_answers(monkeypatch, run_area=None):
    """Every copy of Coverage's module answers with the made-up estimate (the plugin's own copy, loaded by MeshFu, too)."""
    for m in [m for m in list(sys.modules.values()) if getattr(m, "CoverageBusy", None)]:
        monkeypatch.setattr(m.Coverage, "run_area", run_area or fake_area())


# ---- stand-in TAK devices (as in MeshFu's own tests of its TAK server)
def sa(uid, callsign, lat=44.4, lon=-72.4):
    """A device's own position report, as ATAK sends it."""
    return ('<?xml version="1.0" encoding="UTF-8"?><event version="2.0" uid="%s" type="a-f-G-U-C" how="m-g" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2099-01-01T00:00:00Z">'
            '<point lat="%s" lon="%s" hae="400" ce="5" le="5"/><detail><takv os="34" version="5.2.0.6 (abc).1719" device="GOOGLE PIXEL 8" platform="ATAK-CIV"/>'
            '<contact endpoint="*:-1:stcp" callsign="%s"/><uid Droid="%s"/><__group role="Team Member" name="Cyan"/><status battery="87"/><track course="12.5" speed="1.2"/></detail></event>'
            % (uid, lat, lon, callsign, callsign)).encode()


class Device:
    def __init__(self, port):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.buf = b""

    def send(self, xml):
        self.s.sendall(xml)

    def read(self, wait=0.6):
        """Everything that arrives within the wait, as a list of events."""
        end = time.time() + wait
        try:
            while time.time() < end:
                self.s.settimeout(max(0.05, end - time.time()))
                got = self.s.recv(65536)
                if not got:
                    break
                self.buf += got
        except (socket.timeout, OSError):
            pass
        out, self.buf = self.buf.split(b"</event>")[:-1], b""
        return out

    def close(self):
        self.s.close()


def packages(port):
    """The server's data packages as a TAK app lists them, and a way to download one: what a device asks over HTTP."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", "/Marti/sync/search?keywords=missionpackage&tool=public")
        found = json.loads(conn.getresponse().read())
        out = []
        for r in found["results"]:
            conn.request("GET", "/Marti/sync/content?hash=" + r["Hash"])
            out.append(dict(r, bytes=conn.getresponse().read()))
        return out
    finally:
        conn.close()


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()     # a free port, asked of the system
    return p


# ---- MeshFu with the plugin enabled
def start(path, optional=ALL, tak=False):
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    try:
        c.put("/api/plugins/takdevices", json={"enabled": True}, headers=H)             # MeshFu's own TAK part; with tak, it also listens for devices
        if tak:
            c.port, c.files = free_port(), free_port()
            v = c.put("/api/tak", json={"files": {"plain_port": c.files, "port": free_port()}, "serve": {"on": True, "port": c.port}}, headers=H).json()
            assert "Listening" in v["note"]["serve"] and v["files"]["port_now"] == c.files
        assert c.put("/api/plugins/v2/" + PID, json={"enabled": True, "optional": optional}, headers=H).json()["enabled"]
        c.s = c.app.state.phost.ctxs[PID].cover
    except Exception:
        c.__exit__(None, None, None)
        raise
    return c


@pytest.fixture
def mf(tmp_path, monkeypatch):
    c = start(tmp_path)
    coverage_answers(monkeypatch)
    yield c
    c.__exit__(None, None, None)


@pytest.fixture
def server(tmp_path, monkeypatch):
    c = start(tmp_path, tak=True)
    coverage_answers(monkeypatch)
    yield c
    c.put("/api/tak", json={"serve": {"on": False, "tls": False}}, headers=H)
    c.__exit__(None, None, None)


def live(c):
    """The plugin's server part as MeshFu loaded it (its own copy of the module, where its limits are)."""
    return sys.modules[type(c.s).__module__]


def hear(c, node, name=None, lat=None, lon=None, radio=RADIO, precision=32, **more):
    """A made-up node as a radio's packet would store it: who it is and where it is (if anywhere)."""
    now = time.time()
    facts = [dict({"fact": "node", "node_id": node}, **({"long_name": name, "short_name": name[:4].upper()} if name else {}), **more)]
    if lat is not None:
        facts.append({"fact": "position", "node_id": node, "lat": lat, "lon": lon, "alt": 250, "precision": precision})
    c.app.state.store.record_packet(radio, {"nolog": True, "t": now, "facts": facts})


def estimate(c, view=VIEW, only="", mode="signal"):
    """Someone looks at the coverage layer on MeshFu's map: Coverage works the estimate out (here: the made-up one)."""
    q = "w=%s&s=%s&e=%s&n=%s&mode=%s" % (*view, mode) + ("&only=" + only if only else "") + ("&origin=" + only if mode == "hops" and only else "")
    r = c.get("/api/coverage/area?" + q, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def put(c, **body):
    r = c.put("/api/tak-coverage", json=body, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def view(c):
    r = c.get("/api/tak-coverage", headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def by_title(v):
    return {r["title"]: r for r in v["results"]}


def shapes(c):
    """What the plugin shows on the TAK maps now, as MeshFu keeps it: {name: its event, parsed}."""
    out = {}
    for xml in c.app.state.tak.things.current():
        ev = ET.fromstring(xml)
        if ev.get("uid").startswith("meshfu-%s-" % PID):
            out[ev.find("detail/contact").get("callsign")] = ev
    return out


def area_of(ring):
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]))) / 2


def inside(ring, lon, lat):
    hit = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > lat) != (y2 > lat) and lon < x1 + (lat - y1) / (y2 - y1) * (x2 - x1):
            hit = not hit
    return hit


def at(x, y, view=VIEW):
    """The middle of one pixel of the made-up picture laid on a stretch of map: (longitude, latitude)."""
    w, s, e, n = view
    return w + (x + 0.5) / W * (e - w), n - (y + 0.5) / HGT * (n - s)


def read_kml(doc):
    """A KML document as the tests look at it: {"root", "doc", "styles", "marks" [(name, description, style, kind, ring)]}."""
    root = ET.fromstring(doc)
    docs = root.findall(KML + "Document")
    marks = []
    for p in docs[0].findall(KML + "Placemark"):
        kind = "Polygon" if p.find(KML + "Polygon") is not None else "LineString" if p.find(KML + "LineString") is not None else "Point"
        pts = [tuple(float(v) for v in c.split(",")) for c in p.find(".//" + KML + "coordinates").text.split()]
        marks.append((p.find(KML + "name").text, p.find(KML + "description").text, (p.findtext(KML + "styleUrl") or "").lstrip("#"), kind, pts))
    return {"root": root, "doc": docs[0], "docs": docs, "styles": {s.get("id"): s for s in docs[0].findall(KML + "Style")}, "marks": marks}


# ---- the plain functions
def test_the_picture_is_read_as_coverage_writes_it():
    px = picture()
    w, h, rows = O.read_png(png(px))
    assert (w, h) == (W, HGT) and rows[16][20 * 4:20 * 4 + 4] == bytes((239, 68, 68, 150)) and rows[0][:4] == bytes(4) and b"".join(rows) == bytes(v for row in px for p in row for v in p)
    # a picture written by the library Coverage uses, with every way a PNG row can be written
    Image = pytest.importorskip("PIL.Image")
    rnd = random.Random(7)
    img = Image.new("RGBA", (37, 23))
    img.putdata([(x * 6 % 256, (x * y) % 256, rnd.randrange(256) if y % 5 == 0 else (y * 11) % 256, 255 if (x + y) % 3 else rnd.randrange(256)) for y in range(23) for x in range(37)])
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    w, h, rows = O.read_png(out.getvalue())
    assert (w, h) == (37, 23) and b"".join(rows) == img.tobytes()
    raw = zlib.decompress(b"".join(part for kind, part in _chunks(out.getvalue()) if kind == b"IDAT"))
    assert len({raw[i] for i in range(0, len(raw), 37 * 4 + 1)}) >= 3                    # more than one of the ways was used, so they were all read right
    # what is not such a picture is refused in words, and never read past its own size
    for bad in (b"", b"not a picture", png(px)[:60], png(px).replace(b"IDAT", b"IDAX"), _png_head(8, 2), _png_head(16, 6), _png_head(8, 6, lace=1), _png_head(8, 6, size=(4000, 4000))):
        with pytest.raises(O.OverlayError):
            O.read_png(bad)
    bomb = png(px)[:33] + _chunk(b"IDAT", zlib.compress(bytes(50_000_000))) + _chunk(b"IEND", b"")     # says 40 by 32, unpacks to 50 MB
    with pytest.raises(O.OverlayError, match="damaged"):
        O.read_png(bomb)
    assert [O.color_word(e["color"]) for e in LEGEND] == ["Blue", "Green", "Yellow-green", "Yellow", "Red"] and O.color_word("#808080") == "Gray" and O.color_word("#f97316") == "Orange"
    with pytest.raises(O.OverlayError):
        O.rgb("blue")


def _chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def _chunks(data):
    pos = 8
    while pos + 12 <= len(data):
        n = struct.unpack(">I", data[pos:pos + 4])[0]
        yield data[pos + 4:pos + 8], data[pos + 8:pos + 8 + n]
        pos += 12 + n


def _png_head(depth, color, lace=0, size=(2, 2)):
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", size[0], size[1], depth, color, 0, 0, lace)) + _chunk(b"IDAT", zlib.compress(bytes(64))) + _chunk(b"IEND", b"")


def test_cells_become_areas_with_one_simple_edge_each():
    """Whatever the picture, the areas of a level cover exactly its cells, each area has one edge that never touches
    itself, and a gap inside a level is cut open, never drawn over."""
    w, h, rows = O.read_png(png(picture()))
    grid, block = O.grid_of(w, h, rows, colors(), 75, 96)
    assert block == 1 and (len(grid[0]), len(grid)) == (W, HGT) and grid[16][20] == 5 and grid[16][10] == 2 and grid[16][30] == 0 and grid[2][2] == 1
    assert grid[16][34] == 0 and grid[0][0] == 0                                         # the faint fringe (below the edge of reception) is not coverage
    assert [sum(row.count(lv) for row in grid) for lv in (5, 4, 3, 2, 1)] == list(CELLS.values())
    found = O.areas(grid)
    for lv in range(1, 6):
        rings = [r for l, r in found if l == lv]
        assert abs(sum(area_of(r) for r in rings) - sum(row.count(lv) for row in grid)) < 1e-9          # no cell left out, none counted twice
    assert all(len(set(r)) == len(r) >= 4 for _, r in found)                             # an edge passes no corner twice
    assert not any(inside([(x, y) for x, y in r], 30.5, 16.5) for _, r in found)         # the gap in the fair ring is in no area
    # many made-up grids, some with rings in rings, diagonal touches and single cells
    rnd = random.Random(11)
    for trial in range(60):
        gw, gh, levels = rnd.randint(1, 14), rnd.randint(1, 14), rnd.randint(1, 3)
        grid = [[rnd.choice([0] * (1 + trial % 3) + list(range(1, levels + 1))) for _ in range(gw)] for _ in range(gh)]
        found = O.areas(grid)
        for lv in range(1, levels + 1):
            cells = {(y, x) for y in range(gh) for x in range(gw) if grid[y][x] == lv}
            rings = [r for l, r in found if l == lv]
            assert abs(sum(area_of(r) for r in rings) - len(cells)) < 1e-9
            for r in rings:
                assert len(set(r)) == len(r) and all(0 <= x <= gw and 0 <= y <= gh for x, y in r)
                assert sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(r, r[1:] + r[:1])) < 0       # the same way round every time (the grid counts rows downward: see the KMZ's test)
            for y in range(gh):
                for x in range(gw):
                    assert sum(inside(r, x + 0.5, y + 0.5) for r in rings) == (1 if (y, x) in cells else 0)
    assert O.areas([[0, 0], [0, 0]]) == [] and O.pieces(set()) == []
    # a coarser grid: a cell is covered when more than half of it is, and takes the level most of it has, the weaker on a tie
    coarse, block = O.grid_of(w, h, rows, colors(), 75, 10)
    assert block == 4 and (len(coarse[0]), len(coarse)) == (10, 8) and coarse[4][5] == 5 and coarse[0][0] == 0
    half = [[(*colors()[1], 150)] * 2 + [(*colors()[3], 150)] * 2] * 2 + [[(0, 0, 0, 0)] * 4] * 2
    assert O.grid_of(4, 4, O.read_png(png(half))[2], colors(), 75, 1)[0] == [[0]]        # half covered is not covered
    tie = [[(*colors()[1], 150)] * 2 + [(*colors()[3], 150)] * 2] * 3 + [[(0, 0, 0, 0)] * 4]
    assert O.grid_of(4, 4, O.read_png(png(tie))[2], colors(), 75, 1)[0] == [[2]]         # fair and strong in equal parts: fair


def test_an_outline_is_one_ring_of_few_points():
    w, h, rows = O.read_png(png(picture()))
    grid, _ = O.grid_of(w, h, rows, colors(), 75, 96)
    ring, cut = O.outline(grid, (16, 20))
    assert not cut and sorted(ring) == [(7, 3), (7, 30), (34, 3), (34, 30)]              # the square the edge level ends at, its gap filled, the far patch left out
    assert O.outline(grid, (2, 2))[0] and sorted(O.outline(grid, (2, 2))[0]) == [(2, 2), (2, 4), (4, 2), (4, 4)]      # the patch a given cell stands in
    assert sorted(O.outline(grid, (0, 0))[0]) == sorted(ring) and O.outline([[0, 0]], None) is None                    # not in a covered cell: the largest area
    assert O.outline([[1, 1], [1, 0]])[1] is True                                        # running to the picture's edge
    # a ragged area keeps no more corner points than the limit, and all of them are its own
    rnd = random.Random(3)
    blob = [[1 if (x - 40) ** 2 + (y - 40) ** 2 < (30 + rnd.randint(-6, 6)) ** 2 else 0 for x in range(80)] for y in range(80)]
    part = max(O.components({(y, x) for y in range(80) for x in range(80) if blob[y][x]}), key=len)
    full = O.ring_of(part | O.enclosed(part))                                           # its whole edge, every step of it
    ring, cut = O.outline(blob)
    assert 8 <= len(ring) <= O.OUTLINE_POINTS < len(full) and not cut
    assert set(ring) <= set(full) and abs(area_of(ring) - len(part | O.enclosed(part))) < 0.1 * len(part)      # its own corners, and close to its size
    line = [(i, 0) for i in range(11)] + [(10, 5), (0, 5)]
    assert O.simplify(line, 60) == [(0, 0), (10, 0), (10, 5), (0, 5)] and len(O.simplify([(i, (i * 7) % 5) for i in range(200)], 20)) <= 20


# ---- nothing until asked
def test_nothing_is_made_or_shown_until_enabled(mf):
    hear(mf, "!00000a01", "Hilltop", 44.5, -72.5, hw="HELTEC_V3", role="CLIENT")
    estimate(mf, only="sim1|!00000a01")
    asked, real = [], mf.s.ctx.use
    mf.s.ctx.use = lambda *a, **k: (asked.append(a), real(*a, **k))[1]
    try:
        v = view(mf)
        assert v["conf"] == {"files": False, "outlines": False, "nodes": [], "refresh_min": 10} and v["coverage"] is True and v["positions"] is True
        assert v["results"] == [] and v["shared"] == [] and v["outlines"] == [] and asked == []       # enabled as a plugin: Coverage's estimates are not even read
        assert mf.s.refresh() == 0 and shapes(mf) == {} and asked == []
        for call in (lambda: mf.post("/api/tak-coverage/share", json={"id": "signal:sim1|!00000a01"}, headers=H), lambda: mf.get("/api/tak-coverage/preview?id=signal:sim1|!00000a01", headers=H),
                     lambda: mf.get("/api/tak-coverage/download?id=signal:sim1|!00000a01", headers=H), lambda: mf.get("/api/tak-coverage/download?id=signal:sim1|!00000a01&kind=kmz", headers=H)):
            r = call()
            assert r.status_code == 409 and r.json()["detail"] == "Overlay files are disabled."
        assert asked == [] and mf.get("/api/tak/files", headers=H).json()["files"] == []
        # outlines enabled with a node chosen, overlay files still disabled: the estimates are read for the outline only
        v = put(mf, nodes=["sim1|!00000a01"])
        assert shapes(mf) == {} and asked == [] and v["outlines"][0]["state"] == "off"
        v = put(mf, outlines=True)
        assert list(shapes(mf)) == ["Coverage: Hilltop"] and v["results"] == [] and v["outlines"][0]["state"] == "shown"
        assert mf.post("/api/tak-coverage/share", json={"id": "signal:sim1|!00000a01"}, headers=H).status_code == 409
        v = put(mf, outlines=False)                                                      # disabled again: taken away
        assert shapes(mf) == {} and v["outlines"][0]["state"] == "off"
        asked.clear()
        assert mf.s.refresh() == 0 and asked == []                                       # the timer's refresh reads nothing while disabled
        v = put(mf, files=True)
        assert [r["title"] for r in v["results"]] == ["Hilltop"] and shapes(mf) == {} and mf.get("/api/tak/files", headers=H).json()["files"] == []       # listed; still nothing made
    finally:
        del mf.s.ctx.use


# ---- the overlay
def test_the_kmz_holds_areas_by_signal_level_within_the_bounds_and_a_legend(mf):
    hear(mf, "!00000a01", "Hilltop", 44.5, -72.5, hw="HELTEC_V3", role="CLIENT")
    put(mf, files=True)
    out = estimate(mf, only="sim1|!00000a01")
    v = view(mf)
    row = by_title(v)["Hilltop"]
    assert (row["id"], row["nodes"], row["names"], row["state"], row["whole"], row["shared"], row["t"]) == ("signal:sim1|!00000a01", 1, ["Hilltop"], "ready", True, "", out["t"])
    assert row["km"] == [79.4, 88.4] and "44.5" not in json.dumps(v)                     # the page is told how large the stretch of map is, not where
    r = mf.get("/api/tak-coverage/download?id=signal:sim1|!00000a01&kind=kmz", headers=H)
    assert r.status_code == 200 and r.headers["content-type"] == "application/vnd.google-earth.kmz" and r.headers["content-disposition"] == 'attachment; filename="Coverage_Hilltop.kmz"'
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert z.namelist() == ["doc.kml"] and z.testzip() is None                           # the one name every KML reader looks for
    doc = z.read("doc.kml")
    k = read_kml(doc)
    # valid KML of the plainest kind: one flat Document, styles first, one outer ring to an area; nothing a reader might not know
    assert doc.startswith(b'<?xml version="1.0" encoding="UTF-8"?>') and k["root"].tag == KML + "kml" and len(k["docs"]) == 1
    tags = [el.tag.replace(KML, "") for el in k["root"].iter()]
    assert set(tags) == {"kml", "Document", "name", "description", "Style", "LineStyle", "PolyStyle", "color", "width", "fill", "outline", "Placemark", "styleUrl", "Point", "Polygon",
                         "outerBoundaryIs", "LinearRing", "LineString", "coordinates"}
    kids = [el.tag.replace(KML, "") for el in k["doc"]]
    assert kids[:2] == ["name", "description"] and kids[2:8] == ["Style"] * 6 and set(kids[8:]) == {"Placemark"}
    assert k["doc"].findtext(KML + "name") == "Coverage estimate: Hilltop"
    # every level's color, half see-through; a reader that draws edges anyway draws them in the fill's own color
    assert {i: s.find(KML + "PolyStyle/" + KML + "color").text for i, s in k["styles"].items() if i != "frame"} == {
        "level1": "80c94c3b", "level2": "805ec522", "level3": "8016cc84", "level4": "8015ccfa", "level5": "804444ef"}
    assert all(s.findtext(KML + "PolyStyle/" + KML + "outline") == "0" and s.findtext(KML + "LineStyle/" + KML + "color") == s.findtext(KML + "PolyStyle/" + KML + "color")
               for i, s in k["styles"].items() if i != "frame")
    polys = [m for m in k["marks"] if m[3] == "Polygon"]
    names = {"level1": "Edge of coverage", "level2": "Fair signal", "level3": "Good signal", "level4": "Strong signal", "level5": "Very strong signal"}
    assert {m[2]: m[0] for m in polys} == names and all(m[4][0] == m[4][-1] and len(m[4]) >= 5 and all(p[2] == 0 for p in m[4]) for m in polys)
    # the bounds: every corner inside the stretch of map the estimate was made for, and the frame on its edge
    w, s, e, n = VIEW
    assert all(w <= lon <= e and s <= lat <= n for m in polys for lon, lat, _ in m[4])
    frame = [m for m in k["marks"] if m[3] == "LineString"]
    assert len(frame) == 1 and frame[0][0] == "Limit of the estimate" and frame[0][2] == "frame" and [p[:2] for p in frame[0][4]] == [(w, n), (e, n), (e, s), (w, s), (w, n)]
    # the areas: each level covers what the picture shows of it, to the cell, with no area over another
    rings = {name: [[p[:2] for p in m[4][:-1]] for m in polys if m[0] == name] for name in names.values()}
    for name, cells in CELLS.items():
        assert abs(sum(area_of(r) for r in rings[name]) / CELL - cells) < 1e-3, name
    assert all(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(r, r[1:] + r[:1])) > 0 for rs in rings.values() for r in rs)       # outer rings run counterclockwise, as KML has them
    level_at = lambda x, y: [name for name, rs in rings.items() if any(inside(r, *at(x, y)) for r in rs)]
    assert level_at(20, 16) == ["Very strong signal"] and level_at(24, 16) == ["Strong signal"] and level_at(13, 16) == ["Good signal"] and level_at(10, 16) == ["Fair signal"]
    assert level_at(20, 4) == ["Edge of coverage"] and level_at(2, 2) == ["Edge of coverage"]
    assert level_at(30, 16) == [] and level_at(29, 16) == level_at(31, 16) == ["Fair signal"] and level_at(34, 16) == [] and level_at(38, 30) == []  # the shadow inside the fair ring, the faint fringe, and far away: no area
    # the legend, in plain words, on the document and on a point of its own at the frame's corner
    legend = k["doc"].findtext(KML + "description").split("\n")
    computed = "Computed %s." % time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(out["t"]))
    assert legend == [
        "Estimated mesh coverage of Hilltop.",
        "Blue: edge of coverage, the weakest signal that may still get through.", "Green: fair signal.", "Yellow-green: good signal.", "Yellow: strong signal.", "Red: very strong signal.",
        "No color inside the frame: no coverage expected there. Outside the frame nothing was estimated.",
        "Assumed for Hilltop: antenna 2 m above the ground, 21 dBm transmit power, 2 dBi antenna gain. If the node reports that it stands higher above the land, that height was used instead.",
        "Assumed for the receiver: 1.5 m above the ground, 2 dBi antenna gain, the LongFast preset, 915 MHz.",
        "Estimated out to 30 km from the node.", computed,
        "This is an estimate from the terrain, not a measurement. Trees, buildings and antenna placement are not known.",
        "From MeshFu, Coverage estimate."]
    point = [m for m in k["marks"] if m[3] == "Point"]
    assert len(point) == 1 and point[0][0] == "Legend: Coverage estimate: Hilltop" and point[0][1].split("\n") == legend and point[0][4] == [(w, n, 0.0)]
    assert polys[0][1] == "Edge of coverage (blue). Estimated mesh coverage of Hilltop, computed %s. This is an estimate from the terrain, not a measurement." % computed[9:-1]
    # the same estimate gives the same file, byte for byte
    assert mf.get("/api/tak-coverage/download?id=signal:sim1|!00000a01&kind=kmz", headers=H).content == r.content
    # what the page shows before sharing: the same areas, in the picture's own pixels
    p = mf.get("/api/tak-coverage/preview?id=signal:sim1|!00000a01", headers=H).json()
    assert (p["width"], p["height"], p["name"], p["areas_count"], p["lines"], p["file"], p["kmz_name"]) == (W, HGT, "Coverage estimate: Hilltop", len(polys), legend, "Coverage Hilltop.zip", "Coverage_Hilltop.kmz")
    assert [lv["name"] for lv in p["levels"]] == list(names.values()) and len(p["areas"]) == len(polys) and p["kmz_bytes"] == len(r.content) < p["package_bytes"]
    assert abs(sum(area_of([tuple(q) for q in ring]) for lv, ring in p["areas"] if lv == 5) - 25) < 1e-9


def test_the_legend_says_what_was_assumed_for_every_node(mf):
    hear(mf, "!00000a01", "Hilltop", 44.5, -72.5, hw="HELTEC_V3", role="CLIENT")
    hear(mf, "!00000a02", "Valley <relay> & co", 44.52, -72.45, role="ROUTER")           # hardware not known; a name that must not break the file
    hear(mf, "!00000a03", "Barn", 44.48, -72.55, hw="STATION_G2", role="CLIENT", precision=16)        # says its own position only roughly
    put(mf, files=True)
    estimate(mf)                                                                         # all nodes in view
    v = view(mf)
    row = by_title(v)["3 nodes"]
    assert (row["id"], row["nodes"], row["whole"], row["state"]) == ("signal", 3, None, "ready") and sorted(row["names"]) == ["Barn", "Hilltop", "Valley <relay> & co"]
    r = mf.get("/api/tak-coverage/download?id=signal&kind=kmz", headers=H)
    assert r.headers["content-disposition"] == 'attachment; filename="Coverage_3_nodes.kmz"'
    k = read_kml(zipfile.ZipFile(io.BytesIO(r.content)).read("doc.kml"))
    legend = k["doc"].findtext(KML + "description").split("\n")
    assert legend[0] == "Estimated mesh coverage of 3 nodes: the best signal from any of them."
    i = legend.index("Assumed for each node (antenna height above the ground, transmit power, antenna gain):")
    assert sorted(legend[i + 1:i + 4]) == ["Barn: 2 m, 30 dBm, 3 dBi.", "Hilltop: 2 m, 21 dBm, 2 dBi.", "Valley <relay> & co: 10 m, 22 dBm, 2 dBi (hardware not known: typical figures)."]
    assert legend[i + 4] == "Where a node reports that it stands higher above the land, that height was used instead."
    assert "The position of Barn is approximate (within about 360 m), as the node reports it." in legend and "Estimated out to 30 km from each node." in legend
    assert "The frame is the stretch of map the estimate was made for: the signal may reach beyond it." in legend
    # one node over a stretch of map smaller than its reach: said in the list and in the legend
    estimate(mf, NEAR, only="sim1|!00000a01")
    assert by_title(view(mf))["Hilltop"]["whole"] is False
    doc = zipfile.ZipFile(io.BytesIO(mf.get("/api/tak-coverage/download?id=signal:sim1|!00000a01&kind=kmz", headers=H).content)).read("doc.kml")
    assert b"The frame is the stretch of map the estimate was made for: the signal may reach beyond it." in doc
    assert all(NEAR[0] <= lon <= NEAR[2] and NEAR[1] <= lat <= NEAR[3] for m in read_kml(doc)["marks"] for lon, lat, _ in m[4])
    # hop counts are another kind of picture: not listed, not made into an overlay
    estimate(mf, only="sim1|!00000a01", mode="hops")
    assert sorted(r["id"] for r in view(mf)["results"]) == ["signal", "signal:sim1|!00000a01"]
    r = mf.get("/api/tak-coverage/download?id=hops:sim1|!00000a01", headers=H)
    assert r.status_code == 400 and r.json()["detail"] == "Only signal estimates are made into overlays."
    r = mf.get("/api/tak-coverage/download?id=signal:sim1|!nobody", headers=H)
    assert r.status_code == 404 and "no longer has that estimate" in r.json()["detail"]
    assert mf.get("/api/tak-coverage/download?id=signal&kind=png", headers=H).json()["detail"] == "Choose the data package or the KMZ file to download."
    assert mf.get("/api/tak-coverage/download?id=signal&kind=png", headers=H).status_code == 400 and mf.get("/api/tak-coverage/download?id=" + "x" * 300, headers=H).status_code == 400


def test_the_legend_counts_one_and_many_in_words():
    result = {"kind": "area", "range_km": 30, "t": 1767225600, "settings": {"receiver_height_m": 1.5, "receiver_gain_dbi": 2, "mhz": 906.875, "preset": "LONG_FAST"}}
    node = lambda i: {"id": "!%08x" % i, "name": "Node %d" % i, "height_m": 2, "power_dbm": 20, "gain_dbi": 2, "known_hw": True}
    for count, flat, more, flats in ((31, 1, "And 1 more node.", "No elevation data for 1 of the nodes: flat land was assumed around it."),
                                     (33, 2, "And 3 more nodes.", "No elevation data for 2 of the nodes: flat land was assumed around them.")):
        lines = O.legend_lines(dict(result, no_terrain=flat), [node(i) for i in range(count)], O.levels_of(LEGEND))
        assert more in lines and flats in lines and not any(line.startswith("And ") and line != more for line in lines)


def test_the_data_package_layout(mf):
    hear(mf, "!00000a01", "Hilltop", 44.5, -72.5, hw="HELTEC_V3", role="CLIENT")
    put(mf, files=True)
    out = estimate(mf, only="sim1|!00000a01")
    r = mf.get("/api/tak-coverage/download?id=signal:sim1|!00000a01", headers=H)
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip" and r.headers["content-disposition"] == 'attachment; filename="Coverage Hilltop.zip"'
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert z.namelist() == ["MANIFEST/manifest.xml", "coverage/Coverage_Hilltop.kmz"] and z.testzip() is None
    man = ET.fromstring(z.read("MANIFEST/manifest.xml"))
    params = {p.get("name"): p.get("value") for p in man.findall("Configuration/Parameter")}
    assert man.tag == "MissionPackageManifest" and man.get("version") == "2" and params["name"] == "Coverage estimate: Hilltop"
    assert params["uid"] == "meshfu-tak-coverage-" + hashlib.sha256(b"one:sim1|!00000a01").hexdigest()[:16]
    assert params["remarks"] == "Computed %s. This is an estimate from the terrain, not a measurement." % time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(out["t"]))
    assert [(c.get("zipEntry"), c.get("ignore")) for c in man.findall("Contents/Content")] == [("coverage/Coverage_Hilltop.kmz", "false")]
    inner = z.read("coverage/Coverage_Hilltop.kmz")
    assert inner == mf.get("/api/tak-coverage/download?id=signal:sim1|!00000a01&kind=kmz", headers=H).content and zipfile.ZipFile(io.BytesIO(inner)).namelist() == ["doc.kml"]
    stamp = time.gmtime(out["t"])
    assert all(i.date_time == (*stamp[:5], stamp[5] // 2 * 2) for i in z.infolist())     # dated by the estimate (a zip keeps even seconds), so the same estimate is the same file
    assert mf.get("/api/tak-coverage/download?id=signal:sim1|!00000a01", headers=H).content == r.content
    assert mf.get("/api/tak/files", headers=H).json()["files"] == []                     # a download is for the person asking: nothing is kept for the devices


# ---- shared with the devices, and taken back
def test_a_shared_overlay_is_in_a_devices_list_and_can_be_taken_back(server):
    dev = Device(server.port)
    dev.send(sa("ANDROID-a", "Alpha"))
    time.sleep(0.4); dev.read()
    hear(server, "!00000a01", "Hilltop", 44.5, -72.5, hw="HELTEC_V3", role="CLIENT")
    put(server, files=True)
    estimate(server, only="sim1|!00000a01")
    assert packages(server.files) == []
    r = server.post("/api/tak-coverage/share", json={"id": "signal:sim1|!00000a01"}, headers=H)
    assert r.status_code == 200, r.text
    v = r.json()
    done = v["done"]
    data = server.get("/api/tak-coverage/download?id=signal:sim1|!00000a01", headers=H).content
    assert done == {"hash": hashlib.sha256(data).hexdigest(), "name": "Coverage Hilltop.zip", "size": len(data), "title": "Hilltop", "areas": done["areas"]} and done["areas"] > 5
    assert [(s["hash"], s["name"], s["title"], s["size"], s["nodes"], s["who"]) for s in v["shared"]] == [(done["hash"], "Coverage Hilltop.zip", "Hilltop", len(data), 1, "api")]
    assert by_title(v)["Hilltop"]["shared"] == "current"
    # the device's own list of the server's data packages has it, and what it downloads is the package, whole
    got = packages(server.files)
    assert [(p["Name"], p["Hash"], p["Size"], p["Tool"], p["Keywords"]) for p in got] == [("Coverage Hilltop.zip", done["hash"], len(data), "public", ["missionpackage"])]
    assert got[0]["bytes"] == data and zipfile.ZipFile(io.BytesIO(got[0]["bytes"])).namelist() == ["MANIFEST/manifest.xml", "coverage/Coverage_Hilltop.kmz"]
    assert [(f["name"], f["creator"], f["tool"]) for f in server.get("/api/tak/files", headers=H).json()["files"]] == [("Coverage Hilltop.zip", PID, "public")]
    assert not [n for n in __import__("os").listdir(server.s.ctx.data_dir) if n.endswith(".zip")]       # the plugin keeps no copy of its own
    # shared again unchanged: still one file. A newer estimate of the same node replaces the earlier overlay
    assert server.post("/api/tak-coverage/share", json={"id": "signal:sim1|!00000a01"}, headers=H).json()["done"]["hash"] == done["hash"] and len(packages(server.files)) == 1
    hear(server, "!00000a01", hw="STATION_G2")
    estimate(server, only="sim1|!00000a01")
    assert by_title(view(server))["Hilltop"]["shared"] == "earlier"
    newer = server.post("/api/tak-coverage/share", json={"id": "signal:sim1|!00000a01"}, headers=H).json()["done"]
    got = packages(server.files)
    assert newer["hash"] != done["hash"] and [p["Hash"] for p in got] == [newer["hash"]] and b"30 dBm transmit power" in zipfile.ZipFile(io.BytesIO(zipfile.ZipFile(io.BytesIO(got[0]["bytes"])).read("coverage/Coverage_Hilltop.kmz"))).read("doc.kml")
    # taken back: off the device's list at once; twice, or another's file, is refused
    r = server.delete("/api/tak-coverage/shared/" + newer["hash"], headers=H)
    assert r.status_code == 200 and r.json()["shared"] == [] and packages(server.files) == [] and server.get("/api/tak/files", headers=H).json()["files"] == []
    assert server.delete("/api/tak-coverage/shared/" + newer["hash"], headers=H).status_code == 404
    other = server.post("/api/tak/files?name=area%20map.zip", content=b"M" * 5000, headers=H).json()           # a file someone else keeps there
    for bad in (other["hash"], "0" * 64, "not-a-hash", "..%2Fx"):
        assert server.delete("/api/tak-coverage/shared/" + bad, headers=H).status_code == 404
    assert [p["Name"] for p in packages(server.files)] == ["area map.zip"]
    audit = [a["detail"] for a in server.app.state.store.audit_list(100) if a["what"] == "plugin"]
    assert any("overlay shared with the TAK devices (Coverage Hilltop.zip" in a for a in audit) and any("overlay taken back (Coverage Hilltop.zip)" in a for a in audit)
    dev.close()


def test_limits_on_size_and_count(mf, monkeypatch):
    for i in range(4):
        hear(mf, "!00000b%02d" % i, "Node %d" % i, 44.5 + i / 100, -72.5, hw="HELTEC_V3")
    put(mf, files=True)
    # count: no more overlays shared at once than the limit; taking one back makes room
    L = live(mf)
    monkeypatch.setattr(L, "MOST_SHARED", 3)
    for i in range(3):
        estimate(mf, only="sim1|!00000b%02d" % i)
        assert mf.post("/api/tak-coverage/share", json={"id": "signal:sim1|!00000b%02d" % i}, headers=H).status_code == 200
    estimate(mf, only="sim1|!00000b03")
    r = mf.post("/api/tak-coverage/share", json={"id": "signal:sim1|!00000b03"}, headers=H)
    assert r.status_code == 409 and r.json()["detail"] == "3 overlays are shared already, which is the most. Stop sharing one first."
    v = view(mf)
    assert len(v["shared"]) == 3 == len(mf.get("/api/tak/files", headers=H).json()["files"])
    assert mf.post("/api/tak-coverage/share", json={"id": "signal:sim1|!00000b01"}, headers=H).status_code == 200      # one already shared may be shared anew
    mf.delete("/api/tak-coverage/shared/" + v["shared"][0]["hash"], headers=H)
    assert mf.post("/api/tak-coverage/share", json={"id": "signal:sim1|!00000b03"}, headers=H).status_code == 200 and len(view(mf)["shared"]) == 3
    # size: a package over the limit is refused, and nothing is kept
    monkeypatch.setattr(L.O, "MOST_PACKAGE", 500)
    r = mf.post("/api/tak-coverage/share", json={"id": "signal:sim1|!00000b03"}, headers=H)
    assert r.status_code == 422 and "larger than this plugin shares" in r.json()["detail"] and len(mf.get("/api/tak/files", headers=H).json()["files"]) == 3
    monkeypatch.setattr(L.O, "MOST_PACKAGE", O.MOST_PACKAGE)
    # detail: a picture of scattered patches is drawn on a coarser grid, so that it stays within the most areas and corner points
    rnd = random.Random(5)
    edge = colors()[0]
    noise = png([[(*edge, 150) if rnd.random() < 0.5 else (0, 0, 0, 0) for _ in range(240)] for _ in range(240)])
    fine = O.areas(O.grid_of(*O.read_png(noise), [edge], 75, 96)[0])
    assert len(fine) > O.MOST_POLYGONS                                                   # on the finest grid it would be far too many
    coverage_answers(monkeypatch, fake_area(noise, LEGEND[:1]))
    estimate(mf, only="sim1|!00000b00")
    p = mf.get("/api/tak-coverage/preview?id=signal:sim1|!00000b00", headers=H).json()
    assert 0 < p["areas_count"] <= O.MOST_POLYGONS == view(mf)["limits"]["areas"] and p["points"] <= O.MOST_POINTS and p["package_bytes"] < 100_000
    monkeypatch.setattr(L.O, "MOST_POLYGONS", 2)                                          # and when no grid is coarse enough, it is refused in words
    r = mf.get("/api/tak-coverage/preview?id=signal:sim1|!00000b00", headers=H)
    assert r.status_code == 422 and r.json()["detail"] == "The coverage picture has too many separate patches to draw as areas on a TAK map."
    # a picture larger than Coverage makes, or one that is not a picture, is refused before it is read
    for bad in (_png_head(8, 6, size=(1000, 1000)), b"GIF89a" + bytes(40)):
        coverage_answers(monkeypatch, fake_area(bad))
        estimate(mf, only="sim1|!00000b00")
        r = mf.get("/api/tak-coverage/download?id=signal:sim1|!00000b00", headers=H)
        assert r.status_code == 422 and r.json()["detail"].startswith("The coverage picture")


# ---- privacy
def test_no_overlay_of_a_node_whose_exact_position_is_not_granted(tmp_path, monkeypatch):
    c = start(tmp_path, optional=[])                                                     # enabled without the permission to read exact positions
    coverage_answers(monkeypatch)
    try:
        hear(c, "!00000a01", "Hilltop", 44.5, -72.5, hw="HELTEC_V3")
        estimate(c, only="sim1|!00000a01")
        v = put(c, files=True, outlines=True, nodes=["sim1|!00000a01"])
        assert v["positions"] is False and v["results"] == [] and v["notes"] == [M.EVERY_EXACT]           # MeshFu would refuse the list: said, not asked
        assert v["choices"] == [] and shapes(c) == {}
        asked, real = [], c.s.ctx.use
        c.s.ctx.use = lambda service, **k: (asked.append(service), real(service, **k))[1]
        try:
            for call in (lambda: c.post("/api/tak-coverage/share", json={"id": "signal:sim1|!00000a01"}, headers=H), lambda: c.get("/api/tak-coverage/preview?id=signal:sim1|!00000a01", headers=H),
                         lambda: c.get("/api/tak-coverage/download?id=signal:sim1|!00000a01&kind=kmz", headers=H)):
                r = call()
                assert r.status_code == 403 and r.json()["detail"] == M.EVERY_EXACT
            c.s.refresh()
        finally:
            del c.s.ctx.use
        assert "coverage.result" not in asked and "coverage.results" not in asked         # neither the list nor an estimate is even asked for
        assert c.get("/api/tak/files", headers=H).json()["files"] == []
        assert not [a for a in c.app.state.store.audit_list(500) if a["what"] == "permission denied"]       # it never asked for what it was not allowed
    finally:
        c.__exit__(None, None, None)


def test_one_node_not_granted_keeps_the_whole_picture_back(mf):
    """A picture of several nodes shows where each of them stands: with one of them on a radio whose positions this
    plugin is given only roughly, nothing is made of the whole picture."""
    host = mf.app.state.phost
    hear(mf, "!00000a01", "Hilltop", 44.5, -72.5)
    hear(mf, "!00000c01", "Elsewhere", 44.52, -72.45, radio="sim2")
    put(mf, files=True)
    estimate(mf)
    assert by_title(view(mf))["2 nodes"]["state"] == "ready"
    host.store.set_grants(PID, [("tak:write", 1, 1), ("nodes:read", 1, 1), ("positions:read@sim1?precision=exact", 0, 1), ("positions:read@sim2?precision=3km", 0, 1)])
    v = view(mf)                                         # exact on one radio only: MeshFu gives the Coverage estimates to no plugin that is not exact everywhere
    assert v["results"] == [] and M.EVERY_EXACT in v["notes"]
    assert mf.get("/api/tak-coverage/download?id=signal", headers=H).status_code == 403
    with pytest.raises(Exception):
        mf.app.state.phost.ctxs[PID].use("coverage.results")                            # and core itself refuses it, whatever this plugin asks
    assert [c["name"] for c in view(mf)["choices"]] == ["Hilltop"]                       # and only such a node can be chosen for an outline
    # a node MeshFu no longer lists: its estimate is said to be of a node that is gone, and nothing is made of it
    host.store.set_grants(PID, [("tak:write", 1, 1), ("nodes:read", 1, 1), ("positions:read@all?precision=exact", 0, 1)])
    estimate(mf, only="sim1|!00000a01")
    assert by_title(view(mf))["Hilltop"]["state"] == "ready"
    mf.app.state.store.forget_node("sim1", "!00000a01")
    v = view(mf)
    assert by_title(v)["1 node"]["state"] == "gone" and by_title(v)["2 nodes"]["state"] == "gone"
    r = mf.get("/api/tak-coverage/download?id=signal:sim1|!00000a01", headers=H)
    assert r.status_code == 403 and r.json()["detail"] == "A node in this estimate is no longer in MeshFu's node list."


# ---- Coverage itself disabled
def test_without_the_coverage_plugin_nothing_is_offered(server):
    hear(server, "!00000a01", "Hilltop", 44.5, -72.5, hw="HELTEC_V3")
    put(server, files=True, outlines=True, nodes=["sim1|!00000a01"])
    estimate(server, only="sim1|!00000a01")
    server.s.refresh()
    assert list(shapes(server)) == ["Coverage: Hilltop"] and len(view(server)["results"]) == 1
    assert server.post("/api/tak-coverage/share", json={"id": "signal:sim1|!00000a01"}, headers=H).status_code == 200
    assert server.put("/api/plugins/v2/coverage", json={"enabled": False}, headers=H).json()["enabled"] is False
    v = server.post("/api/tak-coverage/refresh", headers=H).json()
    assert v["coverage"] is False and v["results"] == [] and v["outlines"][0]["state"] == "no_coverage" and shapes(server) == {}
    for call in (lambda: server.post("/api/tak-coverage/share", json={"id": "signal:sim1|!00000a01"}, headers=H), lambda: server.get("/api/tak-coverage/download?id=signal:sim1|!00000a01", headers=H)):
        r = call()
        assert r.status_code == 409 and r.json()["detail"] == "The Coverage estimate plugin is disabled or not installed."
    # what was shared before stays on the devices' list until it is taken back, which still works
    assert len(v["shared"]) == 1 and len(packages(server.files)) == 1
    assert server.delete("/api/tak-coverage/shared/" + v["shared"][0]["hash"], headers=H).status_code == 200 and packages(server.files) == []
    assert not [a for a in server.app.state.store.audit_list(500) if a["what"] == "permission denied"]


# ---- the outline
def test_a_nodes_outline_on_the_tak_maps(server):
    a = Device(server.port)
    a.send(sa("ANDROID-a", "Alpha"))
    time.sleep(0.4); a.read()
    hear(server, "!00000a01", "Hilltop", 44.5, -72.5, hw="HELTEC_V3", role="CLIENT")
    hear(server, "!00000a02", "Barn", 44.48, -72.55, hw="HELTEC_V3", role="CLIENT")
    v = put(server, outlines=True, nodes=["sim1|!00000a01"], refresh_min=5)
    assert shapes(server) == {} and v["outlines"] == [{"id": "sim1|!00000a01", "name": "Hilltop", "radio": "sim1", "state": "no_estimate", "t": None, "points": None, "cut": False}]
    # an estimate of the node over too small a stretch of map says nothing about its whole reach: no outline from it
    estimate(server, NEAR, only="sim1|!00000a01")
    assert server.post("/api/tak-coverage/refresh", headers=H).json()["outlines"][0]["state"] == "partial" and shapes(server) == {}
    estimate(server)                                                                     # nor from a picture of several nodes
    assert server.post("/api/tak-coverage/refresh", headers=H).json()["outlines"][0]["state"] == "partial"
    out = estimate(server, only="sim1|!00000a01")                                        # the node alone, its whole reach in view
    v = server.post("/api/tak-coverage/refresh", headers=H).json()
    assert v["outlines"][0] == {"id": "sim1|!00000a01", "name": "Hilltop", "radio": "sim1", "state": "shown", "t": out["t"], "points": 4, "cut": False}
    ev = shapes(server)["Coverage: Hilltop"]
    uid = "meshfu-tak-coverage-" + M.thing_id("sim1|!00000a01")
    assert ev.get("uid") == uid and ev.get("type") == "u-d-f" and M.thing_id("sim1|!00000a01").isalnum()
    pts = [tuple(float(x) for x in l.get("point").split(",")) for l in ev.findall("detail/link")]
    w, s, e, n = VIEW
    # the square the edge level ends at (pixels 7 to 34 across, 3 to 30 down), closed, counterclockwise; the gap and the far patch are not part of it
    want = {(round(n - y / HGT * (n - s), 6), round(w + x / W * (e - w), 6)) for x, y in ((7, 3), (34, 3), (34, 30), (7, 30))}
    assert len(pts) == 5 and pts[0] == pts[-1] and {(round(la, 6), round(lo, 6)) for la, lo in pts} == want
    stroke, fill = int(ev.find("detail/strokeColor").get("value")) & 0xFFFFFFFF, int(ev.find("detail/fillColor").get("value")) & 0xFFFFFFFF
    assert stroke == 0xFF3B4CC9 and fill == 0x403B4CC9                                   # the edge level's own color, lightly filled
    assert ev.find("detail/remarks").text == (
        "Estimated mesh coverage of Hilltop: the outline of its largest covered area. Places inside the line may still have no coverage, and smaller covered patches outside it are not drawn. "
        "Assumed: antenna 2 m above the ground, 21 dBm transmit power, 2 dBi antenna gain. Assumed for the receiver: 1.5 m above the ground, 2 dBi antenna gain, the LongFast preset, 915 MHz. "
        "Estimated out to 30 km. Computed %s. This is an estimate from the terrain, not a measurement. Trees, buildings and antenna placement are not known."
        % time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(out["t"])))
    stamp = lambda t: time.mktime(time.strptime(t, "%Y-%m-%dT%H:%M:%SZ"))
    assert stamp(ev.get("stale")) - stamp(ev.get("time")) == 450 == v["stale_s"]         # a little longer than the refresh (5 minutes), so it never lapses between two
    got = b"".join(a.read())
    assert uid.encode() in got and b'callsign="Coverage: Hilltop"' in got and got.count(b"<link point=") >= 5      # the device was given it at once
    # the same estimate asked for again over another stretch of map is not a new result: the outline stays as it is
    made = server.s._stored("sim1|!00000a01")["made"]
    estimate(server, (-73.2, 44.0, -71.8, 45.0), only="sim1|!00000a01")
    server.s.refresh()
    assert server.s._stored("sim1|!00000a01")["made"] == made
    # the result changes (other hardware, so other figures): the outline is made anew from it
    hear(server, "!00000a01", hw="STATION_G2")
    estimate(server, only="sim1|!00000a01")
    server.s.refresh()
    assert server.s._stored("sim1|!00000a01")["made"] > made and "30 dBm transmit power" in shapes(server)["Coverage: Hilltop"].find("detail/remarks").text
    assert b"30 dBm transmit power" in b"".join(a.read())
    # the node moves and no new estimate has been made: the outline is of where it was, so it is taken away
    hear(server, "!00000a01", lat=44.52, lon=-72.5)
    v = server.post("/api/tak-coverage/refresh", headers=H).json()
    assert shapes(server) == {} and v["outlines"][0]["state"] == "moved" and server.s._stored("sim1|!00000a01") is None
    got = b"".join(a.read())
    assert b"t-x-d-d" in got and b'<link uid="%s" relation="none" type="none"/>' % uid.encode() in got
    estimate(server, only="sim1|!00000a01")                                              # estimated where it now stands: shown again
    assert server.post("/api/tak-coverage/refresh", headers=H).json()["outlines"][0]["state"] == "shown" and uid.encode() in b"".join(a.read())
    # removed with the node: its outline goes, and so does its place among the chosen
    server.app.state.store.forget_node("sim1", "!00000a01")
    v = server.post("/api/tak-coverage/refresh", headers=H).json()
    assert shapes(server) == {} and v["outlines"] == [] and v["conf"]["nodes"] == [] and server.s._stored("sim1|!00000a01") is None
    assert b"__forcedelete" in b"".join(a.read())
    a.close()


def test_outlines_follow_their_settings_the_timer_and_the_dark(server):
    s = server.s
    hear(server, "!00000a01", "Hilltop", 44.5, -72.5, hw="HELTEC_V3")
    hear(server, "!00000a02", "Barn", 44.5, -72.5, hw="HELTEC_V3")
    for node in ("!00000a01", "!00000a02"):
        estimate(server, only="sim1|" + node)
    v = put(server, outlines=True, nodes=["sim1|!00000a01", "sim1|!00000a02"])
    assert sorted(shapes(server)) == ["Coverage: Barn", "Coverage: Hilltop"] and [o["state"] for o in v["outlines"]] == ["shown", "shown"]
    v = put(server, nodes=["sim1|!00000a02"])                                            # no longer chosen: taken away, and its kept outline forgotten
    assert list(shapes(server)) == ["Coverage: Barn"] and s._stored("sim1|!00000a01") is None and [o["name"] for o in v["outlines"]] == ["Barn"]
    # MeshFu dark: nothing is shown and nothing is shared
    put(server, files=True)
    assert server.post("/api/dark", json={"on": True}, headers=H).status_code == 200
    v = server.post("/api/tak-coverage/refresh", headers=H).json()
    assert shapes(server) == {} and v["dark"] is True and v["outlines"][0]["state"] == "dark"
    r = server.post("/api/tak-coverage/share", json={"id": "signal:sim1|!00000a02"}, headers=H)
    assert r.status_code == 409 and r.json()["detail"] == "MeshFu is dark: nothing is shared with TAK devices."
    assert server.get("/api/tak-coverage/download?id=signal:sim1|!00000a02", headers=H).status_code == 200      # a download for the person asking is not sharing
    assert server.post("/api/dark", json={"on": False}, headers=H).status_code == 200
    assert server.post("/api/tak-coverage/refresh", headers=H).json()["outlines"][0]["state"] == "shown"
    # the timer puts the outline again by itself, a little before it would lapse
    put(server, outlines=False)
    s.tick = 0.05
    s.loop.call_soon_threadsafe(s.start)                                                 # the timer again, looking more often than every five seconds
    end = time.time() + 5
    while s.due < time.time() and time.time() < end:
        time.sleep(0.05)
    c = s.conf()
    c.update(outlines=True)
    s._save(c)                                                                           # saved without the refresh a change of settings brings
    assert shapes(server) == {}
    s.due = 0
    end = time.time() + 5
    while not shapes(server) and time.time() < end:
        time.sleep(0.05)
    assert list(shapes(server)) == ["Coverage: Barn"] and 590 < s.due - time.time() <= 600
    # MeshFu stopping the plugin: its outlines leave the devices' maps
    s.loop.call_soon_threadsafe(s.stop)
    end = time.time() + 5
    while shapes(server) and time.time() < end:
        time.sleep(0.05)
    assert shapes(server) == {} and s.shown == {}


def test_disabling_the_plugin_takes_its_outlines_away(server):
    hear(server, "!00000a01", "Hilltop", 44.5, -72.5, hw="HELTEC_V3")
    estimate(server, only="sim1|!00000a01")
    put(server, outlines=True, nodes=["sim1|!00000a01"])
    assert list(shapes(server)) == ["Coverage: Hilltop"]
    assert server.put("/api/plugins/v2/" + PID, json={"enabled": False}, headers=H).json()["enabled"] is False
    assert server.get("/api/tak-coverage", headers=H).status_code == 404 and shapes(server) == {} and server.s._task is None and server.s.shown == {}
    assert not [x for x in server.app.state.store.audit_list(500) if x["what"] == "permission denied"]


# ---- settings and roles
def test_settings_are_checked_and_kept_to_their_roles(mf):
    hear(mf, "!00000a01", "Hilltop", 44.5, -72.5, hw="HELTEC_V3")
    estimate(mf, only="sim1|!00000a01")
    for bad in ({"files": "yes"}, {"files": 1}, {"outlines": None}, {"nodes": "sim1|n"}, {"nodes": ["sim1"]}, {"nodes": ["bad radio!|n"]}, {"nodes": ["sim1|" + "n" * 101]}, {"nodes": ["sim1|a\x00b"]},
                {"nodes": ["sim1|n%d" % i for i in range(31)]}, {"nodes": [7]}, {"refresh_min": 0}, {"refresh_min": 61}, {"refresh_min": "10"}, {"refresh_min": 2.5}, {"refresh_min": True},
                {"color": "red"}, {"files": True, "refresh_min": 500}):
        r = mf.put("/api/tak-coverage", json=bad, headers=H)
        assert r.status_code == 400 and r.json()["detail"], bad
    said = lambda body: mf.put("/api/tak-coverage", json=body, headers=H).json()["detail"]
    assert said({"files": "yes"}) == "Overlay files must be true or false." and said({"outlines": 1}) == "Outlines must be true or false."
    assert said({"refresh_min": 0}) == "Outlines are refreshed every 1 to 60 minutes." and said({"nodes": ["sim1"]}) == "Select nodes from the list (30 at most)."
    assert said({"color": "red"}) == "Unknown setting: color."
    assert view(mf)["conf"] == {"files": False, "outlines": False, "nodes": [], "refresh_min": 10}       # a refused change changes nothing, not even its good half
    assert mf.put("/api/tak-coverage", json=["files"], headers=H).status_code == 422
    assert put(mf, nodes=["sim1|!00000a01", "sim1|!00000a01"], refresh_min=15)["conf"]["nodes"] == ["sim1|!00000a01"]
    v = put(mf, files=True)
    # reading for viewers; making, sharing, taking back and refreshing for operators; settings for administrators
    mf.post("/api/accounts", json={"name": "vic", "role": "viewer", "password": "viewer pass"}, headers=H)
    mf.post("/api/accounts", json={"name": "amy", "role": "operator", "password": "a long password"}, headers=H)
    vic, amy, nobody = TestClient(mf.app), TestClient(mf.app), TestClient(mf.app)
    assert vic.post("/api/login", json={"name": "vic", "password": "viewer pass"}).status_code == 200 and amy.post("/api/login", json={"name": "amy", "password": "a long password"}).status_code == 200
    seen = vic.get("/api/tak-coverage").json()
    assert [r["title"] for r in seen["results"]] == ["Hilltop"] and seen["choices"] == [] and len(v["choices"]) == 0 and "44.5" not in json.dumps(seen)
    rid = "signal:sim1|!00000a01"
    for call in (lambda: vic.put("/api/tak-coverage", json={"files": False}), lambda: vic.post("/api/tak-coverage/share", json={"id": rid}), lambda: vic.get("/api/tak-coverage/preview?id=" + rid),
                 lambda: vic.get("/api/tak-coverage/download?id=" + rid), lambda: vic.post("/api/tak-coverage/refresh"), lambda: vic.delete("/api/tak-coverage/shared/" + "0" * 64),
                 lambda: amy.put("/api/tak-coverage", json={"files": False})):
        assert call().status_code == 403
    out = amy.post("/api/tak-coverage/share", json={"id": rid})
    assert out.status_code == 200 and out.json()["shared"][0]["who"] == "amy" and amy.get("/api/tak-coverage/download?id=" + rid).status_code == 200
    assert amy.get("/api/tak-coverage/preview?id=" + rid).status_code == 200 and amy.post("/api/tak-coverage/refresh").status_code == 200
    assert amy.delete("/api/tak-coverage/shared/" + out.json()["shared"][0]["hash"]).status_code == 200
    for call in (lambda: nobody.get("/api/tak-coverage"), lambda: nobody.put("/api/tak-coverage", json={"files": False}), lambda: nobody.post("/api/tak-coverage/share", json={"id": rid}),
                 lambda: nobody.get("/api/tak-coverage/download?id=" + rid), lambda: nobody.get("/api/tak-coverage/preview?id=" + rid), lambda: nobody.post("/api/tak-coverage/refresh"),
                 lambda: nobody.delete("/api/tak-coverage/shared/" + "0" * 64)):
        assert call().status_code == 401
    for bad in ({}, {"id": 7}, {"id": ""}, {"id": "x" * 300}):
        assert mf.post("/api/tak-coverage/share", json=bad, headers=H).status_code == 400
    assert [a for a in mf.app.state.store.audit_list(50) if a["what"] == "plugin" and "settings changed (nodes, refresh_min)" in a["detail"]]


def test_what_coverage_answers_is_checked_before_it_is_used(mf, monkeypatch):
    """The estimates come from another plugin: anything not in the expected form is refused in words, never passed on."""
    hear(mf, "!00000a01", "Hilltop", 44.5, -72.5, hw="HELTEC_V3")
    put(mf, files=True)
    estimate(mf, only="sim1|!00000a01")
    real = mf.s.ctx.use
    good = real("coverage.result", id="signal:sim1|!00000a01")
    assert M.full_row(good)["nodes"][0]["id"] == "sim1|!00000a01" and M.listed_row(real("coverage.results")[0])["nodes"] == ["sim1|!00000a01"]
    for change in ({"bounds": [1, 2, 3]}, {"bounds": [-72, 44, -73, 45]}, {"bounds": ["a", 1, 2, 3]}, {"nodes": []}, {"nodes": [{"id": "sim1|!00000a01"}]}, {"nodes": [dict(good["nodes"][0], lat=95)]},
                   {"picture": "not base64 !!"}, {"picture": 7}, {"settings": {}}, {"legend": "x"}, {"t": "now"}, {"range_km": -1}, {"mode": "other"}, {"id": ""}, {"nodes": [dict(good["nodes"][0])] * 31}):
        with pytest.raises(M.CoverError):
            M.full_row(dict(good, **change))
    for bad in (None, 7, "x", [], {}):
        assert M.listed_row(bad) is None
        with pytest.raises(M.CoverError):
            M.full_row(bad)
    mf.s.ctx.use = lambda service, **k: {"junk": True} if service == "coverage.result" else [{"junk": 1}, None, good] if service == "coverage.results" else real(service, **k)
    try:
        assert [r["id"] for r in view(mf)["results"]] == ["signal:sim1|!00000a01"]       # what is not an estimate is left out of the list
        r = mf.get("/api/tak-coverage/download?id=signal:sim1|!00000a01", headers=H)
        assert r.status_code == 502 and r.json()["detail"] == "The estimate from the Coverage estimate plugin is not in a form this plugin reads."
    finally:
        del mf.s.ctx.use
    # an estimate with nothing covered: no area, and no outline
    coverage_answers(monkeypatch, fake_area(png([[(0, 0, 0, 0)] * 8] * 8)))
    estimate(mf, only="sim1|!00000a01")
    p = mf.get("/api/tak-coverage/preview?id=signal:sim1|!00000a01", headers=H).json()
    assert p["areas_count"] == 0 and p["areas"] == []
    v = put(mf, outlines=True, nodes=["sim1|!00000a01"])
    assert v["outlines"][0]["state"] == "nothing" and shapes(mf) == {}
    assert "meshfu.plugin_host" not in open(M.__file__).read() and "import meshfu" not in open(M.__file__).read() and "import meshfu" not in open(O.__file__).read()     # nothing of MeshFu but ctx
