"""The Weather plugin: settings without asking the internet, the hourly forecast (the place rounded to about 1 km),
its map layers listed under its name and drawn through MeshFu's layer routes, and its old settings taken over.
(moved from MeshFu's own tests with the plugin)"""
import json as J, os, sys, time

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 40


def start(path):
    with TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok"))) as c0:
        assert c0.put("/api/plugins/v2/weather", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    return c, sys.modules["meshfu_plugin_weather.weather"]


@pytest.fixture
def client(tmp_path):
    c, W = start(tmp_path)
    c.W, c.asked = W, []
    yield c
    c.__exit__(None, None, None)


def test_settings_without_asking_the_internet(client):
    assert client.put("/api/weather", json={"areas": ["Montana"]}, headers=H).status_code == 400
    assert client.put("/api/weather", json={"radar": "nosuch"}, headers=H).status_code == 400
    assert client.put("/api/weather", json={"radar": "rainviewer", "areas": []}, headers=H).json() == {"radar": "rainviewer", "forecast": "open-meteo", "areas": []}
    w = client.get("/api/weather", headers=H).json()                    # no area chosen: nothing is asked
    assert w["alerts"] == [] and w["problems"] == [] and w["conf"]["radar"] == "rainviewer" and set(w["radars"]) == {"iem", "rainviewer"}
    assert client.get("/api/layers/weather.radar/30/0/0", headers=H).status_code == 404


def test_hourly_forecast_for_a_point(client, monkeypatch):
    def get(url, timeout=20):
        client.asked.append(url)
        n = 30
        return J.dumps({"timezone": "Europe/Zurich", "hourly": {"time": ["2026-01-01T%02d:00" % (h % 24) for h in range(n)], "temperature_2m": [h * 1.0 for h in range(n)], "apparent_temperature": [None] * n,
                        "relative_humidity_2m": [50] * n, "precipitation": [0.2] * n, "precipitation_probability": [40] * n, "wind_speed_10m": [3.0] * n, "wind_gusts_10m": [6.0] * n,
                        "wind_direction_10m": [270] * n, "weather_code": [61] * n}}).encode()
    monkeypatch.setattr(client.W, "_get", get)
    out = client.get("/api/weather/hourly?lat=47.12345&lon=8.98765", headers=H).json()
    assert len(out["hours"]) == 24 and out["hours"][3] == {"time": "2026-01-01T03:00", "temp_c": 3.0, "feels_c": None, "chance": 40, "precip_mm": 0.2, "wind_ms": 3.0, "gust_ms": 6.0, "from": 270, "sky": "Light rain", "humidity": 50}
    assert "latitude=47.12&longitude=8.99" in client.asked[0] and "forecast_hours=24" in client.asked[0] and out["source"] == "Open-Meteo"
    client.get("/api/weather/hourly?lat=47.121&lon=8.991", headers=H)
    assert len(client.asked) == 1                                       # the same square within 15 minutes is not asked again
    assert client.get("/api/weather/hourly?lat=97&lon=8", headers=H).status_code == 502


def test_layers_come_with_the_plugin(client, monkeypatch):
    rows = [l for l in client.get("/api/layers", headers=H).json()["layers"] if l.get("group") == "Weather"]
    assert [l["id"] for l in rows] == ["weather.clouds", "weather.fire", "weather.fronts", "weather.precip", "weather.radar", "weather.temp", "weather.warnings", "weather.wind"]
    assert {l["id"]: l["type"] for l in rows}["weather.wind"] == "live" and {l["id"]: l["type"] for l in rows}["weather.fire"] == "geojson"
    monkeypatch.setattr(client.W, "_get", lambda url, timeout=20: client.asked.append(url) or PNG)
    assert client.get("/api/layers/weather.temp/3/1/2", headers=H).content == PNG and "NDFD_temp" in client.asked[-1] and "bbox=-15028131" in client.asked[-1]
    n = len(client.asked)
    assert client.get("/api/layers/weather.temp/3/1/2", headers=H).content == PNG and len(client.asked) == n        # kept for the layer's refresh time
    wind = {"type": "FeatureCollection", "features": []}
    monkeypatch.setattr(client.W.Weather, "wind", lambda self, b: _done(wind))
    assert client.get("/api/layers/weather.wind/shapes?w=7&s=46&e=9&n=48", headers=H).json() == wind
    client.put("/api/plugins/v2/weather", json={"enabled": False}, headers=H)
    assert not [l for l in client.get("/api/layers", headers=H).json()["layers"] if l.get("group") == "Weather"]
    assert client.get("/api/layers/weather.temp/3/1/2", headers=H).status_code == 404


async def _done(v):
    return v


def test_takes_over_the_old_settings(tmp_path):
    from meshfu.core.store import Store
    st = Store(os.path.join(str(tmp_path), "meshfu.db"))
    st.set_pref("weather", {"radar": "rainviewer", "forecast": "nws", "areas": ["KS"]})
    c, W = start(tmp_path)
    try:
        assert c.app.state.phost.ctxs["weather"].weather.conf() == {"radar": "rainviewer", "forecast": "nws", "areas": ["KS"]}
    finally:
        c.__exit__(None, None, None)


def test_rain_soon_at_a_point(client, monkeypatch):
    now = int(time.time()) // 900 * 900
    stamps = [time.strftime("%Y-%m-%dT%H:%M", time.gmtime(now + i * 900)) for i in range(12)]

    def get(url, timeout=20):
        client.asked.append(url)
        return J.dumps({"minutely_15": {"time": stamps, "precipitation": [0, 0, 0.05, 0.4, 1.2] + [0.3] * 7}}).encode()
    monkeypatch.setattr(client.W, "_get", get)
    out = client.get("/api/weather/soon?lat=44.2614&lon=-72.5763", headers=H).json()
    assert "latitude=44.25&longitude=-72.6" in client.asked[0] and "minutely_15=precipitation" in client.asked[0]
    assert not out["wet_now"] and out["starts"] == now + 3 * 900 and out["most_mm"] == 1.2
    client.get("/api/weather/soon?lat=44.26&lon=-72.58", headers=H)
    assert len(client.asked) == 1                                       # the same 5 km square within 10 minutes is not asked again
    client.post("/api/dark", json={"on": True}, headers=H)
    assert client.get("/api/weather/soon?lat=10&lon=10", headers=H).status_code == 409


def test_sunshine_for_other_plugins(client, monkeypatch):
    def get(url, timeout=20):
        client.asked.append(url)
        return J.dumps({"timezone": "America/New_York", "daily": {"time": ["2026-12-%02d" % d for d in range(8, 13)], "shortwave_radiation_sum": [5.1, 2.0, 6.3, 1.1, 4.4],
                                                                 "sunrise": ["x"] * 5, "sunset": ["y"] * 5}}).encode()
    monkeypatch.setattr(client.W, "_get", get)
    out = client.W.CTX.weather.solar(44.26, -72.58)
    assert [d["mj_m2"] for d in out["days"]] == [5.1, 2.0, 6.3, 1.1, 4.4] and "past_days=3&forecast_days=2" in client.asked[0] and "latitude=44.3" in client.asked[0]
    client.post("/api/dark", json={"on": True}, headers=H)
    with pytest.raises(client.W.WeatherError):
        client.W.CTX.weather.solar(10, 10)


def test_wind_for_a_view_wider_than_the_world(client, monkeypatch):
    def get(url, timeout=20):
        client.asked.append(url)
        n = len(url.split("latitude=")[1].split("&")[0].split(","))
        return J.dumps([{"current": {"wind_speed_10m": 5.0, "wind_direction_10m": 270}}] * n).encode()
    monkeypatch.setattr(client.W, "_get", get)
    import asyncio
    out = asyncio.run(client.W.CTX.weather.wind([-200, -80, 200, 80]))     # zoomed out to the whole world
    assert out["type"] == "FeatureCollection" and 0 < len(out["features"]) <= 150
    lons = [float(x) for x in client.asked[0].split("longitude=")[1].split("&")[0].split(",")]
    assert min(lons) >= -180 and max(lons) <= 180


def test_ended_warnings_are_not_kept_when_a_refresh_fails(client, monkeypatch):
    w = client.W.CTX.weather
    w.set_conf({"areas": ["VT"]})
    soon, past = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600)), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 60))
    feats = [{"properties": {"id": "a", "event": "Tornado Warning", "severity": "Extreme", "ends": past}}, {"properties": {"id": "b", "event": "Winter Storm Watch", "severity": "Moderate", "ends": soon}}]
    monkeypatch.setattr(client.W, "_get", lambda url, timeout=20: J.dumps({"features": feats}).encode())
    import asyncio
    first = asyncio.run(w.alerts())
    assert [a["id"] for a in first["alerts"]] == ["a", "b"] and first["failed"] == []

    def down(url, timeout=20):
        raise client.W.WeatherError("api.weather.gov answered 503")
    monkeypatch.setattr(client.W, "_get", down)
    t0 = w._alerts["VT"][0]
    w._alerts["VT"] = (t0 - 3600, w._alerts["VT"][1])                    # the list is old, and the link is down
    monkeypatch.setattr(client.W.time, "time", lambda: t0 + 120)          # the first warning has ended by now
    out = asyncio.run(w.alerts())
    assert [a["id"] for a in out["alerts"]] == ["b"] and out["failed"] == [{"area": "VT", "reason": "api.weather.gov answered 503", "since": t0 - 3600}]


def test_answers_kept_do_not_pile_up(client):
    w = client.W.CTX.weather
    old = time.time() - 7200
    w._alerts = {("point", i, i): (old, {}) for i in range(400)}
    w._keep(("point", 1000, 1000), {})
    assert len(w._alerts) == 1
    w._alerts = {("point", i, i): (time.time(), {}) for i in range(400)}
    w._keep(("point", 1000, 1000), {})
    assert len(w._alerts) <= 301 and ("point", 1000, 1000) in w._alerts
