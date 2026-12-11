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
