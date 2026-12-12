"""Map sheets made by MeshFu itself (no print service): a true scale on Letter or A4, the grid and notes, a route over
as many sheets as it crosses, and the whole way from the page's button to a PDF that prints on paper."""
import io, time
import pytest
from PIL import Image
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config
from conftest import plugin_module

S = plugin_module("plan", "sheets")
H = {"Authorization": "Bearer tok"}


def png(color=(200, 220, 200)):
    buf = io.BytesIO()
    Image.new("RGB", (256, 256), color).save(buf, "PNG")
    return buf.getvalue()


def test_positions_in_utm_and_mgrs():
    assert S.utm(42.3601, -71.0589)[:2] == (19, "T")
    zone, band, e, n = S.utm(0.0, -69.0)                               # on a zone's central meridian, at the equator
    assert (zone, round(e), round(n)) == (19, 500000, 0)
    assert round(S.utm(-0.000001, -69.0)[3]) == 10000000                # the south counts from 10,000 km
    m = S.mgrs(38.88947, -77.03526)                                    # the Washington Monument: 18S UJ 23483 06479
    assert m.startswith("18S UJ ") and abs(int(m.split()[2]) - 23483) <= 6 and abs(int(m.split()[3]) - 6479) <= 6


def test_grid_labels_round_degrees_and_minutes_together():
    # a grid line meant for 78°W, reached by adding steps, is 77.99999999999999: it is labeled 78°00', not 77°00'
    assert S._dm(-77.99999999999999, "E", "W") == "78°00'W" and S._dm(44.9999999, "N", "S") == "45°00'N"
    assert S._dm(44.5, "N", "S") == "44°30'N" and S._dm(44.51, "N", "S") == "44°30.6'N" and S._dm(44.999, "N", "S") == "44°59.9'N"


def test_a_sheet_at_true_scale():
    asked = []
    page = S.render((42.36, -71.06), 24000, lambda layer, z, x, y: asked.append((layer, z)) or png(), "base", overlays=[("hill", 0.6)],
                    paper="letter", orient="portrait", title="Test", line=[[-71.07, 42.355], [-71.05, 42.365]], stops=[[-71.07, 42.355], [-71.05, 42.365]])
    assert page.size == (1275, 1650)                                   # Letter at 150 dots per inch
    assert {a[0] for a in asked} == {"base", "hill"} and all(z == asked[0][1] for _, z in asked)
    w, h = S.frame_ground("letter", "portrait", 24000)
    assert abs(w - (1275 - 120) * 24000 * 0.0254 / 150) < 1           # the frame's width on the ground, at 1:24,000
    a4 = S.render((42.36, -71.06), 50000, lambda *a: png(), "base", paper="a4", orient="landscape")
    assert a4.size == (1754, 1240)
    with pytest.raises(S.SheetError, match="No map tiles"):
        S.render((42.36, -71.06), 24000, lambda *a: None, "base")


def test_a_route_over_the_sheets_it_crosses():
    line = [[-71.2, 42.3], [-70.9, 42.5]]
    near = S.route_sheets(line, "letter", "portrait", 24000)
    far = S.route_sheets(line, "letter", "portrait", 100000)
    assert len(near) > len(far) >= 1
    assert near[0][1] < near[-1][1]                                    # in the order the route goes (west to east here)
    with pytest.raises(S.SheetError, match="Choose a smaller scale"):
        S.route_sheets([[-75, 40], [-70, 45]], "letter", "portrait", 24000)


def test_from_the_button_to_a_pdf(tmp_path, monkeypatch):
    from meshfu.plugin_host import host as HOST

    async def layer_tile(self, layer_id, z, x, y):                     # what MeshFu's store of tiles would give
        return png(), "image/png"
    monkeypatch.setattr(HOST.Ctx, "layer_tile", layer_tile)
    cfg = Config(data_dir=str(tmp_path), demo=True, token="tok")
    with TestClient(create_app(cfg)) as c:
        r = c.post("/api/print", json={"engine": "builtin", "lat": 42.36, "lon": -71.06, "scale": 24000}, headers=H)
        assert r.status_code == 400 and "base map" in r.json()["detail"]
        c.post("/api/layers", json={"catalog": "osm"}, headers=H)
        about = c.get("/api/plan/about", headers=H).json()
        assert about["builtin"] and ["a4", "A4"] in about["papers"]

        def finish(started):
            for _ in range(200):
                j = c.get("/api/print/jobs/" + started["job"], headers=H).json()
                if j["state"] in ("done", "failed"):
                    return j
                time.sleep(0.05)
            raise AssertionError("not finished")
        j = finish(c.post("/api/print", json={"lat": 42.36, "lon": -71.06, "scale": 24000, "paper": "letter", "title": "Harbor"}, headers=H).json())
        assert j["state"] == "done" and j["result"]["pages"] == 1 and j["file"].endswith("Harbor.pdf")
        pdf = c.get("/api/print/files/" + j["file"], headers=H)
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
        plan = c.post("/api/route", json={"stops": [[-71.2, 42.3], [-70.9, 42.5]], "profile": "direct"}, headers=H).json()
        rid = c.post("/api/routes", json=dict(plan, name="Across the bay", profile="direct", stops=[[-71.2, 42.3, "A"], [-70.9, 42.5, "B"]]), headers=H).json()["id"]
        started = c.post("/api/routes/%d/print" % rid, json={"engine": "builtin", "scale": 50000, "paper": "a4"}, headers=H).json()
        assert started["sheets"] > 1
        j = finish(started)
        assert j["state"] == "done" and j["result"]["pages"] == started["sheets"] and "Across the bay" in j["file"]
        import re
        whole = c.get("/api/print/files/" + j["file"], headers=H).content                    # the pages, added one by one, make one PDF
        assert [int(n) for n in re.findall(rb"/Count (\d+)", whole)][-1] == started["sheets"]
        listed = [f for f in c.get("/api/exports", headers=H).json() if f["kind"] == "pdf"]      # listed in the page's Printed maps, with Delete
        assert j["file"] in [f["file"] for f in listed]
        assert c.delete("/api/exports/" + j["file"], headers=H).json() == {"ok": True}


def _brown(img, box=None):
    """Dots of the contour lines' brown in a picture (or a part of it)."""
    im = img.crop(box) if box else img
    return sum(1 for r, g, b in im.convert("RGB").getdata() if r > g + 25 and g > b + 15 and r < 200)


def test_contour_lines_on_a_sheet():
    asked = []

    def contours(**box):                                              # the Contour lines plugin's "lines" service, standing in
        asked.append(box)
        lines = []
        for i in range(-6, 7):                                          # lines running east-west, 20 ft apart, every fifth one 100 ft
            ele = 1000 + 20 * (i + 6)
            lat = 42.36 + i * 0.002
            lines.append({"ele": ele, "ele_m": round(ele * 0.3048, 1), "idx": ele % 100 == 0, "coords": [[-71.12, lat], [-71.0, lat + 0.0005]]})
        return {"lines": lines, "interval_ft": 20, "covered": True, "step": {"ft": 100, "m": 50}, "credit": "Contours: test"}
    plain = S.render((42.36, -71.06), 24000, lambda *a: png((250, 250, 250)), "base")
    page = S.render((42.36, -71.06), 24000, lambda *a: png((250, 250, 250)), "base", contours=contours)
    assert len(asked) == 1 and asked[0]["zoom"] == 14                   # 1:24,000: the 20 ft tiles
    b = asked[0]
    assert b["south"] < 42.36 < b["north"] and b["west"] < -71.06 < b["east"]
    _w, _h, frame = S.layout("letter", "portrait")
    assert _brown(plain, frame) == 0 and _brown(page, frame) > 2000
    # the 100 ft lines are thicker than the others
    col = page.crop((frame[0] + 300, frame[1], frame[0] + 301, frame[3])).convert("RGB")
    runs, run = [], 0
    for r, g, bb in col.getdata():
        if r > bb + 20 and r < 245:
            run += 1
        elif run:
            runs.append(run)
            run = 0
    assert len(runs) >= 10 and max(runs) > min(runs)
    # the interval is said beside the scale; metres when the sheet is in kilometres
    img = Image.new("RGBA", (800, 800), (255, 255, 255, 255))
    proj = lambda lat, lon: ((lon + 71.12) / 0.12 * 800, (42.38 - lat) / 0.04 * 800)
    assert S.draw_contours(img.copy(), contours(), proj, False) == "Contour interval 20 feet."
    assert S.draw_contours(img.copy(), contours(), proj, True) == "Contour interval 20 feet (6.1 m); heights in meters."
    assert S.draw_contours(img.copy(), contours(), proj, False, 50000) == "Contour interval 40 feet."     # 1:50,000: every other line
    assert S.draw_contours(img.copy(), {"lines": [], "covered": False}, proj, False) == "Contour lines: none are kept on this server for this area."
    assert S.draw_contours(img.copy(), {"lines": [], "covered": True}, proj, False) == "Contour lines: none in this area."
    # heights written where the line runs straight enough, never on a tight zigzag
    assert list(S._label_spots([(0, 100), (800, 100)], 40, 400, 800, 800))
    zig = [(x * 6, 100 + (x % 2) * 12) for x in range(130)]
    assert not list(S._label_spots(zig, 40, 400, 800, 800))
    # the plugin switched off between the choice and the drawing: the sheet is still made, and says so
    def gone(**_box):
        raise RuntimeError("contours is switched off.")
    assert S.render((42.36, -71.06), 100000, lambda *a: png(), "base", contours=gone).size == (1275, 1650)


def test_contour_lines_from_the_plugin_to_a_pdf(tmp_path, monkeypatch):
    import os
    import importlib.util
    from meshfu.plugin_host import host as HOST
    spec = importlib.util.spec_from_file_location("contours_standin", os.path.join(os.path.dirname(__file__), "..", "..", "contours", "tests", "standin.py"))
    SI = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(SI)

    async def layer_tile(self, layer_id, z, x, y):
        return png((250, 250, 250)), "image/png"
    monkeypatch.setattr(HOST.Ctx, "layer_tile", layer_tile)
    cfg = Config(data_dir=str(tmp_path), demo=True, token="tok")
    tile = SI.mvt_layer("contours", [SI.contour(1000 + 20 * i, [[(0, 300 * i + 100), (4096, 300 * i + 150)]]) for i in range(12)])
    x0, y0 = SI.tile_of(42.36, -71.06, 14)
    f = tmp_path / "ma.pmtiles"
    SI.pmtiles(str(f), {(14, x0 + dx, y0 + dy): tile for dx in range(-3, 4) for dy in range(-3, 4)}, bounds=(-71.5, 42.0, -70.5, 42.8))

    def finish(c, started):
        for _ in range(300):
            j = c.get("/api/print/jobs/" + started["job"], headers=H).json()
            if j["state"] in ("done", "failed"):
                return j
            time.sleep(0.05)
        raise AssertionError("not finished")
    with TestClient(create_app(cfg)) as c:
        c.post("/api/layers", json={"catalog": "osm"}, headers=H)
        assert c.get("/api/plan/about", headers=H).json()["contours"] is None          # the Contour lines plugin is off
        r = c.post("/api/print", json={"engine": "builtin", "lat": 42.36, "lon": -71.06, "scale": 24000, "contours": True}, headers=H)
        assert r.status_code == 400 and "Contour lines plugin" in r.json()["detail"]
        assert c.put("/api/plugins/v2/contours", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
    with TestClient(create_app(cfg)) as c:
        assert c.get("/api/plan/about", headers=H).json()["contours"] == {"states": [], "credit": c.get("/api/plan/about", headers=H).json()["contours"]["credit"]}
        assert c.put("/api/contours/file?code=us-ma&name=Massachusetts", content=f.read_bytes(), headers=H).status_code == 200
        about = c.get("/api/plan/about", headers=H).json()["contours"]
        assert about["states"] == ["Massachusetts"] and "Contournado" in about["credit"]
        j = finish(c, c.post("/api/print", json={"engine": "builtin", "lat": 42.36, "lon": -71.06, "scale": 24000, "title": "Hills", "contours": True}, headers=H).json())
        assert j["state"] == "done" and j["result"]["pages"] == 1, j
        pdf = c.get("/api/print/files/" + j["file"], headers=H)
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
