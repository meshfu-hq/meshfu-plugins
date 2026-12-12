"""Weather maps an administrator adds: checked before they are kept, their keys sealed and never said back, their map
squares drawn through MeshFu's layer routes and kept for their refresh time, nothing fetched while dark or from a host
the plugin may not use, and loops of past frames (a map service's times, RainViewer's frames put together)."""
import io, json as J, os, sys, time

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}


def png(w=256, h=256):
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGBA", (w, h), (0, 80, 255, 120)).save(b, "PNG")
    return b.getvalue()


PNG = png()
CAPS = b"""<?xml version="1.0"?><WMS_Capabilities xmlns="http://www.opengis.net/wms" version="1.3.0"><Capability><Layer><Name>top</Name>
<Layer><Name>radar</Name><Title>Radar</Title><Layer><Name>radar_conus</Name>
<Dimension name="time" units="ISO8601">2026-12-11T10:00:00Z/2026-12-11T12:00:00Z/PT6M</Dimension></Layer></Layer>
<Layer><Name>listed</Name><Dimension name="time">2026-12-11T11:01:00.000Z,2026-12-11T11:05:00.000Z,2026-12-11T11:09:00.000Z</Dimension></Layer>
</Layer></Capability></WMS_Capabilities>"""
RV = J.dumps({"host": "https://tilecache.rainviewer.com", "radar": {"past": [{"time": 1797020400 + 600 * i, "path": "/v2/radar/%012x" % (0xabc000 + i)} for i in range(13)]
                                                                     + [{"time": 1797020400 + 600 * 13, "path": "/../../etc"}], "nowcast": []}}).encode()


class Service:
    """A stand-in for the internet: what each kind of address answers, and what was asked."""

    def __init__(self):
        self.asked, self.fail = [], None

    def __call__(self, url, timeout=20, max_bytes=0):
        self.asked.append(url)
        if self.fail:
            raise self.fail
        if "GetCapabilities" in url:
            return CAPS
        if "weather-maps.json" in url:
            return RV
        if "errors.example.org" in url:
            return b"<ServiceExceptionReport><ServiceException>Layer not known</ServiceException></ServiceExceptionReport>"
        return PNG


def start(path, optional=()):
    with TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok"))) as c0:
        assert c0.put("/api/plugins/v2/weather", json={"enabled": True, "optional": list(optional)}, headers=H).json()["enabled"]
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    return c, sys.modules["meshfu_plugin_weather.weather"]


@pytest.fixture
def make(tmp_path, monkeypatch):
    made = []

    def go(optional=()):
        c, W = start(tmp_path, optional)
        c.W, c.ctx, c.svc = W, W.CTX, Service()
        monkeypatch.setattr(W, "_get", c.svc)
        made.append(c)
        return c
    yield go
    for c in made:
        c.__exit__(None, None, None)


XYZ = {"name": "Test tiles", "kind": "xyz", "url": "https://tiles.example.org/{z}/{x}/{y}.png?k={key}", "key": "s3cr3t/+", "credit": "Example weather",
       "minzoom": 0, "maxzoom": 8, "refresh_s": 600, "opacity": 0.5}


def layer(c, sid):
    return next((l for l in c.get("/api/layers", headers=H).json()["layers"] if l["id"] == "weather." + sid), None)


def test_sources_are_checked_and_keys_kept_sealed(make):
    c = make()
    bad = [({"kind": "xyz", "url": "https://a.example.org/{z}/{x}/{y}.png", "credit": "x"}, "name"),
           ({"name": "n", "kind": "xyz", "url": "https://a.example.org/{z}/{x}.png", "credit": "x"}, "{z}, {x} and {y}"),
           ({"name": "n", "kind": "xyz", "url": "https://a.example.org/{z}/{x}/{y}/{s}.png", "credit": "x"}, "{s}"),
           ({"name": "n", "kind": "xyz", "url": "https://{s}.example.org/{z}/{x}/{y}.png", "credit": "x"}, "host"),
           ({"name": "n", "kind": "xyz", "url": "file:///etc/{z}/{x}/{y}", "credit": "x"}, "https://"),
           ({"name": "n", "kind": "xyz", "url": "https://a.example.org/{z}/{x}/{y}.png?k={key}", "credit": "x"}, "key"),
           ({"name": "n", "kind": "xyz", "url": "https://a.example.org/{z}/{x}/{y}.png", "credit": "x", "loop": "rainviewer"}, "RainViewer"),
           ({"name": "n", "kind": "xyz", "url": "https://a.example.org/{time}/{z}/{x}/{y}.png", "credit": "x"}, "{time}"),
           ({"name": "n", "kind": "wms", "url": "https://a.example.org/wms", "credit": "x"}, "layers"),
           ({"name": "n", "kind": "wms", "url": "https://a.example.org/wms", "layers": "a<b", "credit": "x"}, "layers"),
           ({"name": "n", "kind": "xyz", "url": "https://a.example.org/{z}/{x}/{y}.png", "credit": ""}, "credit"),
           ({"name": "n", "kind": "xyz", "url": "https://a.example.org/{z}/{x}/{y}.png", "credit": "x", "minzoom": 9, "maxzoom": 3}, "zoom")]
    for body, says in bad:
        r = c.post("/api/weather/sources", json=body, headers=H)
        assert r.status_code == 400 and says in r.json()["detail"], (body, r.json())
    # a GetMap address pasted in: its layers are taken, its request left out
    s = c.post("/api/weather/sources", json={"name": "Pasted", "kind": "wms", "credit": "x",
                                              "url": "https://maps.example.org/wms?map=radar.map&SERVICE=WMS&REQUEST=GetMap&LAYERS=rain%2Csnow&BBOX=1,2,3,4&WIDTH=256"}, headers=H).json()
    assert s["url"] == "https://maps.example.org/wms?map=radar.map" and s["layers"] == "rain,snow" and s["allowed"] is False
    k = c.post("/api/weather/sources", json=XYZ, headers=H).json()
    assert k["key_set"] is True and "key" not in k and "s3cr3t" not in J.dumps(c.get("/api/weather/sources", headers=H).json())
    kept = c.ctx.sources.one(k["id"])
    assert kept["key"] and "s3cr3t" not in kept["key"] and c.ctx.unseal(kept["key"]) == "s3cr3t/+"
    assert "url" not in c.ctx.sources.public(kept, False)                 # people who are not administrators do not see addresses
    # a change without a key keeps the saved one; forget_key drops it (the address then needs a new one)
    assert c.put("/api/weather/sources/" + k["id"], json={"name": "Renamed"}, headers=H).json()["key_set"] is True
    assert c.put("/api/weather/sources/" + k["id"], json={"forget_key": True}, headers=H).status_code == 400
    presets = {p["preset"]: p for p in c.get("/api/weather/sources", headers=H).json()["presets"]}
    assert presets["rainviewer"]["allowed"] and presets["nowcoast_radar"]["allowed"] and not presets["geomet_rain"]["allowed"] and not presets["owm_precipitation"]["allowed"]
    l = layer(c, k["id"])
    assert l["group"] == "Weather" and l["name"] == "Renamed" and l["attribution"] == "Example weather" and l["opacity"] == 0.5 and l["maxzoom"] == 8
    r = c.get("/api/layers/weather.%s/3/1/2" % k["id"], headers=H)          # the host is not allowed: nothing is asked
    assert r.status_code == 404 and "not allowed" in r.json()["detail"] and c.svc.asked == []


def test_map_squares_keys_dark_and_removal(make):
    c = make(["internet:fetch"])
    sid = c.post("/api/weather/sources", json=XYZ, headers=H).json()["id"]
    assert c.get("/api/layers/weather.%s/3/1/2" % sid, headers=H).content == PNG
    assert c.svc.asked == ["https://tiles.example.org/3/1/2.png?k=s3cr3t%2F%2B"]
    assert c.get("/api/layers/weather.%s/3/1/2" % sid, headers=H).content == PNG and len(c.svc.asked) == 1     # kept for its refresh time
    assert c.get("/api/layers/weather.%s/9/1/2" % sid, headers=H).status_code == 404 and len(c.svc.asked) == 1  # beyond its zoom levels
    c.svc.fail = RuntimeError("could not open https://tiles.example.org/3/1/3.png?k=s3cr3t%2F%2B")
    r = c.get("/api/layers/weather.%s/3/1/3" % sid, headers=H)
    assert r.status_code == 404 and "s3cr3t" not in r.text and "tiles.example.org could not be reached" in r.json()["detail"]
    c.svc.fail = None
    # dark: what was kept is shown, however old; nothing else is asked
    path = os.path.join(c.ctx.data_dir, "sources", sid, "now", "3-1-2")
    os.utime(path, (time.time() - 86400, time.time() - 86400))
    c.ctx.dark = lambda: True
    n = len(c.svc.asked)
    assert c.get("/api/layers/weather.%s/3/1/2" % sid, headers=H).content == PNG
    r = c.get("/api/layers/weather.%s/3/2/2" % sid, headers=H)
    assert r.status_code == 404 and "dark" in r.json()["detail"] and len(c.svc.asked) == n
    assert c.post("/api/weather/sources/test", json=XYZ, headers=H).status_code == 409
    del c.ctx.dark
    # an old square is asked again; an answer that is not a picture is said plainly
    assert c.get("/api/layers/weather.%s/3/1/2" % sid, headers=H).content == PNG and len(c.svc.asked) == n + 1
    bad = c.post("/api/weather/sources", json={"name": "Broken", "kind": "wms", "url": "https://errors.example.org/wms", "layers": "x", "credit": "x"}, headers=H).json()
    r = c.get("/api/layers/weather.%s/2/1/1" % bad["id"], headers=H)
    assert r.status_code == 404 and "other than a picture" in r.json()["detail"] and "Layer not known" not in r.json()["detail"]   # what it said is not echoed
    # changed: listed again under its new name, what was kept for it dropped; removed: its squares are not found
    assert c.put("/api/weather/sources/" + sid, json={"name": "Other name"}, headers=H).status_code == 200
    assert layer(c, sid)["name"] == "Other name" and not os.path.exists(path)
    out = c.delete("/api/weather/sources/" + sid, headers=H).json()
    removable = hasattr(c.ctx, "overlay_remove")               # MeshFu 0.99.3 takes the layer out of Layers at once
    assert out["removed"] == sid and out["listed_until_restart"] is (not removable)
    if removable:
        assert layer(c, sid) is None
    assert c.get("/api/layers/weather.%s/3/1/2" % sid, headers=H).status_code == 404
    assert c.delete("/api/weather/sources/" + sid, headers=H).status_code == 404


def test_a_map_service_loop(make):
    c = make(["internet:fetch"])
    body = {"name": "Radar loop", "kind": "wms", "url": "https://wms.example.org/ows", "layers": "radar", "loop": "wms", "loop_h": 1, "credit": "Example radar"}
    t = c.post("/api/weather/sources/test", json=body, headers=H).json()
    assert t["frames"] == 11 and t["preview"].startswith("data:image/png;base64,") and t["type"] == "image/png"
    assert "TIME=2026-12-11T12%3A00%3A00Z" in c.svc.asked[-1] and "WIDTH=256" in c.svc.asked[-1]
    sid = c.post("/api/weather/sources", json=body, headers=H).json()["id"]
    f = c.get("/api/weather/sources/%s/frames" % sid, headers=H).json()
    assert len(f["frames"]) == 11
    times = [x["t"] for x in f["frames"]]
    assert times == sorted(times) and times[-1] - times[0] == 3600 and f["most"] == 36
    asked = [u for u in c.svc.asked if "GetCapabilities" in u][-1]
    assert "layer=radar" in asked                                         # the group's times come from the layer under it
    last = f["frames"][-1]["id"]
    n = len(c.svc.asked)
    pic = c.get("/api/weather/sources/%s/loop?frame=%s&z=3&x0=1&y0=2&x1=2&y1=2" % (sid, last), headers=H)
    assert pic.status_code == 200 and pic.content == PNG and len(c.svc.asked) == n + 1
    u = c.svc.asked[-1]
    assert "REQUEST=GetMap" in u and "WIDTH=512&HEIGHT=256" in u and "TIME=2026-12-11T12%3A00%3A00Z" in u and "BBOX=-15028131.257" in u
    assert c.get("/api/weather/sources/%s/loop?frame=%s&z=3&x0=1&y0=2&x1=2&y1=2" % (sid, last), headers=H).content == PNG and len(c.svc.asked) == n + 1
    r = c.get("/api/weather/sources/%s/loop?frame=0123456789ab&z=3&x0=1&y0=2&x1=2&y1=2" % sid, headers=H)
    assert r.status_code == 400 and "no longer" in r.json()["detail"]
    assert c.get("/api/weather/sources/%s/loop?frame=%s&z=5&x0=0&y0=0&x1=7&y1=7" % (sid, last), headers=H).status_code == 400
    assert c.get("/api/weather/sources/%s/loop?frame=../../x&z=3&x0=1&y0=2&x1=2&y1=2" % sid, headers=H).status_code == 400
    assert c.get("/api/weather/sources/%s/legend" % sid, headers=H).content == PNG and "request=GetLegendGraphic" in c.svc.asked[-1] and "layer=radar" in c.svc.asked[-1]
    # the frames are kept while they are among the service's past frames
    folder = os.path.join(c.ctx.data_dir, "sources", sid, "loop")
    assert len(os.listdir(folder)) == 1
    c.ctx.sources._tidy(sid, set())
    assert os.listdir(folder) == []


def test_rainviewer_frames_put_together(make):
    c = make()                                    # RainViewer's hosts are the plugin's own: no optional permission needed
    p = next(p for p in c.get("/api/weather/sources", headers=H).json()["presets"] if p["preset"] == "rainviewer")
    sid = c.post("/api/weather/sources", json=p, headers=H).json()["id"]
    f = c.get("/api/weather/sources/%s/frames" % sid, headers=H).json()["frames"]
    assert len(f) == 7 and f[-1]["t"] == 1797020400 + 600 * 12 and f[0]["t"] == 1797020400       # thinned evenly, the latest kept; a bad path left out
    assert c.get("/api/layers/weather.%s/2/0/1" % sid, headers=H).content == PNG
    assert c.svc.asked[-1] == "https://tilecache.rainviewer.com/v2/radar/%012x/256/2/0/1/2/1_1.png" % (0xabc000 + 12)
    pic = c.get("/api/weather/sources/%s/loop?frame=%s&z=2&x0=0&y0=1&x1=1&y1=1" % (sid, f[0]["id"]), headers=H)
    from PIL import Image
    with Image.open(io.BytesIO(pic.content)) as im:
        assert im.size == (512, 256)
    assert [u for u in c.svc.asked if "/256/2/" in u][-2:] == ["https://tilecache.rainviewer.com/v2/radar/%012x/256/2/%d/1/2/1_1.png" % (0xabc000, x) for x in (0, 1)]
    assert c.get("/api/weather/sources/%s/loop?frame=%s&z=8&x0=0&y0=0&x1=0&y1=0" % (sid, f[0]["id"]), headers=H).status_code == 400      # beyond zoom 7


def test_times_frames_and_limits(make):
    make()
    C = sys.modules["meshfu_plugin_weather.custom"]
    got = C.expand_times("2026-12-11T10:00:00Z/2026-12-11T12:00:00Z/PT30M", 1)
    assert [v for _, v in got] == ["2026-12-11T11:00:00Z", "2026-12-11T11:30:00Z", "2026-12-11T12:00:00Z"]
    got = C.expand_times("2026-12-11T11:01:00.000Z,2026-12-11T11:05:00.000Z,nonsense,2026-12-11T09:00:00Z", 1)
    assert [v for _, v in got] == ["2026-12-11T11:01:00.000Z", "2026-12-11T11:05:00.000Z"]       # the service's own text is sent back
    assert C.expand_times("2026-12-11T10:00:00Z/2026-12-11T12:00:00Z/PT10S", 1) == []            # steps under a minute are not followed
    assert C.time_dimension(CAPS, "listed").startswith("2026-12-11T11:01") and C.time_dimension(CAPS, "radar").endswith("PT6M") and C.time_dimension(CAPS, "nosuch") is None
    assert C.thin(list(range(13)), 7) == [0, 2, 4, 6, 8, 10, 12] and C.thin([1, 2], 7) == [1, 2]
    lim = C.Limit()
    lim.take("a.example.org", 2)
    lim.take("a.example.org", 2)
    lim.take("b.example.org", 2)
    with pytest.raises(C.WeatherError):
        lim.take("a.example.org", 2)


def test_a_saved_key_goes_only_to_its_own_host(make):
    c = make(["internet:fetch"])
    sid = c.post("/api/weather/sources", json=XYZ, headers=H).json()["id"]
    r = c.put("/api/weather/sources/" + sid, json={"url": "https://other.example.net/{z}/{x}/{y}.png?k={key}"}, headers=H)
    assert r.status_code == 400 and "key" in r.json()["detail"]                       # another host: the key must be entered again
    r = c.post("/api/weather/sources/test", json={"id": sid, "url": "https://other.example.net/{z}/{x}/{y}.png?k={key}"}, headers=H)
    assert r.status_code == 400 and not any("other.example.net" in u for u in c.svc.asked)
    assert c.ctx.sources.one(sid)["key"] and c.ctx.sources.one(sid)["host"] == "tiles.example.org"
    out = c.put("/api/weather/sources/" + sid, json={"url": "https://other.example.net/{z}/{x}/{y}.png?k={key}", "key": "new"}, headers=H).json()
    assert out["host"] == "other.example.net" and c.ctx.unseal(c.ctx.sources.one(sid)["key"]) == "new"
    out = c.put("/api/weather/sources/" + sid, json={"url": "https://other.example.net/v2/{z}/{x}/{y}.png?k={key}"}, headers=H).json()
    assert out["key_set"] is True                                                     # the same host keeps it


def test_any_address_does_not_reach_this_machine_or_a_private_network(make):
    c = make(["internet:fetch"])
    for url in ("http://127.0.0.1:8080/{z}/{x}/{y}.png", "http://169.254.169.254/latest/{z}/{x}/{y}", "http://192.168.1.1/{z}/{x}/{y}.png",
                "http://[::1]/{z}/{x}/{y}.png", "http://localhost/{z}/{x}/{y}.png", "http://100.64.0.1/{z}/{x}/{y}.png"):
        r = c.post("/api/weather/sources/test", json={"name": "Inside", "kind": "xyz", "url": url, "credit": "x"}, headers=H)
        assert r.status_code == 400 and "private network" in r.json()["detail"], (url, r.json())
    assert c.svc.asked == []
    C = sys.modules["meshfu_plugin_weather.custom"]
    assert not C.internal_host("8.8.8.8") and C.internal_host("10.1.2.3") and C.internal_host("::ffff:127.0.0.1")


def test_two_saves_at_once_keep_both(make):
    import threading
    c = make()
    src = c.ctx.sources
    real = src.all

    def slow():
        out = real()
        time.sleep(0.2)
        return out
    src.all = slow
    go = threading.Barrier(2)

    def add(name):
        go.wait()
        src.add(dict(XYZ, name=name))
    ts = [threading.Thread(target=add, args=(n,)) for n in ("One", "Two")]
    [t.start() for t in ts]
    [t.join() for t in ts]
    src.all = real
    assert sorted(s["name"] for s in src.all()) == ["One", "Two"]
