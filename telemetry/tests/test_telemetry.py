import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        yield c


def test_telemetry_fleet_series_csv_and_prometheus(client):
    import time as T
    rid = client.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
    end = T.time() + 10
    while len(client.get("/api/radios/%s/nodes" % rid, headers=H).json()) < 3 and T.time() < end:
        T.sleep(0.05)
    store, now = client.app.state.store if hasattr(client.app.state, "store") else None, T.time()
    import sqlite3, os
    db = sqlite3.connect(os.path.join(client.app.state.store_dir, "meshfu.db"))
    db.execute("DELETE FROM metrics")
    for i in range(10):
        db.execute("INSERT INTO metrics (radio_id, node_id, t, key, value) VALUES (?,?,?,?,?)", (rid, "!demo0001", now - 600 * (9 - i), "battery", 50 + i))
    db.execute("INSERT INTO metrics (radio_id, node_id, t, key, value) VALUES (?,?,?,?,?)", (rid, "!demo0002", now - 30, "temperature", 21.5))
    db.commit(); db.close()
    out = client.get("/api/telemetry", headers=H).json()
    one = next(n for n in out["nodes"] if n["node_id"] == "!demo0001")
    assert one["values"]["battery"]["v"] == 59 and one["name"] == "Alpha" and {k["key"]: k["unit"] for k in out["keys"]} == {"battery": "%", "temperature": "°C"}
    s = client.get("/api/telemetry/series?key=battery&hours=6", headers=H).json()
    assert len(s["lines"]) == 1 and s["lines"][0]["name"] == "Alpha" and s["lines"][0]["points"][-1][1] == 59 and len(s["lines"][0]["points"]) >= 8
    assert client.get("/api/telemetry/series?key=battery&hours=6&nodes=!demo0002", headers=H).json()["lines"] == []
    assert client.get("/api/telemetry/series?key=bad key", headers=H).status_code == 400
    csv = client.get("/api/telemetry/series?key=battery&hours=6&format=csv", headers=H).text.splitlines()
    assert csv[0] == "time_utc,radio,node,name,battery" and csv[-1].endswith(',Alpha,59.0')
    prom = client.get("/api/telemetry/prometheus", headers=H).text
    assert 'meshfu_reading{radio="%s",node="!demo0001",name="Alpha",kind="battery"} 59.0 ' % rid in prom and 'kind="temperature"} 21.5' in prom
    assert client.get("/api/telemetry/prometheus").status_code == 401


def test_units_of_wireless_sensors_readings():
    import importlib.util, os, sys
    d = os.path.join(os.path.dirname(__file__), "..", "server")                 # the server part as a package (it has modules of its own)
    spec = importlib.util.spec_from_file_location("mfp_telemetry_server", os.path.join(d, "__init__.py"), submodule_search_locations=[d])
    mod = importlib.util.module_from_spec(spec); sys.modules[spec.name] = mod; spec.loader.exec_module(mod)
    assert [mod.unit(k) for k in ("temperature_2", "relative_humidity_1", "wind_gust", "rain_total", "tire_pressure", "uv_index")] == ["°C", "%", "m/s", "mm", "kPa", ""]

def power():
    from conftest import plugin_module
    return plugin_module("telemetry", "power")


def test_sun_heights_by_noaas_formulas():
    import calendar
    P = power()
    noon = calendar.timegm((2026, 6, 21, 16, 50, 0)) - 4 * 60     # about solar noon at 72.58° W on the June solstice
    assert abs(P.sun_height(44.26, -72.58, noon) - (90 - 44.26 + 23.44)) < 0.6
    midnight = calendar.timegm((2026, 12, 21, 4, 50, 0))
    assert P.sun_height(44.26, -72.58, midnight) < -60
    assert P.sun_height(78.2, 15.6, calendar.timegm((2026, 12, 21, 12, 0, 0))) < 0           # polar night in Svalbard
    assert P.next_useful_sun(78.2, 15.6, calendar.timegm((2026, 12, 21, 12, 0, 0))) is None


def test_a_solar_node_tonight():
    import calendar
    P = power()
    lat, lon = 44.26, -72.58
    now = calendar.timegm((2026, 12, 11, 23, 0, 0))                # 6 pm in Vermont, sun down
    pts = []
    for i in range(72 * 3):                                         # three days of readings every 20 minutes
        t = now - (72 * 3 - i) * 1200
        up = P.sun_height(lat, lon, t) > 10
        pts.append((t, 0))
    level, out = 60.0, []
    for t, _ in pts:                                                # 1.5 % an hour at night, +3 % an hour in good sun
        h = P.sun_height(lat, lon, t)
        level += 3 * 1200 / 3600 if h > 15 else -1.5 * 1200 / 3600
        level = max(0, min(100, level))
        out.append((t, level))
    f = P.forecast(out, lat, lon, now)
    assert f["charges"] and abs(f["drain_per_h"] - 1.5) < 0.05
    assert 12 < f["hours"] < 17 and f["state"] in ("ok", "low", "dark")
    assert abs(f["at_sunrise"] - max(0, f["battery"] - 1.5 * f["hours"])) < 0.2
    weak = [(t, v - 40) for t, v in out]                            # the same node 40 points lower: dark before morning
    g = P.forecast(weak, lat, lon, now)
    assert g["state"] == "dark" and g["dark_at"] < g["useful_at"]
    assert P.forecast(out, None, None, now)["why"] == "no_position"
    assert P.forecast([], lat, lon, now)["state"] == "unknown"


def test_power_forecast_route(client, monkeypatch):
    import os, sqlite3, time as T
    rid = client.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
    end = T.time() + 10
    while len(client.get("/api/radios/%s/nodes" % rid, headers=H).json()) < 3 and T.time() < end:
        T.sleep(0.05)
    now = T.time()
    db = sqlite3.connect(os.path.join(client.app.state.store_dir, "meshfu.db"))
    db.execute("DELETE FROM metrics")
    for i in range(200):
        db.execute("INSERT INTO metrics (radio_id, node_id, t, key, value) VALUES (?,?,?,?,?)", (rid, "!demo0001", now - 1200 * (199 - i), "battery", 30 + (i % 70) * 0.5))
    db.execute("INSERT INTO metrics (radio_id, node_id, t, key, value) VALUES (?,?,?,?,?)", (rid, "!demo0002", now - 60, "battery", 101))
    db.commit(); db.close()
    out = client.get("/api/telemetry/power", headers=H).json()
    rows = {r["node_id"]: r for r in out["nodes"]}
    assert rows["!demo0002"]["state"] == "powered"
    assert rows["!demo0001"]["battery"] is not None and rows["!demo0001"]["position"] is None and rows["!demo0001"]["why"] == "no_position"
    assert out["weather"] is False
    # with rough positions granted, sun times come from the node's own position
    client.put("/api/plugins/v2/telemetry", json={"enabled": True, "optional": ["positions:read@all?precision=10km"]}, headers=H)
    out = client.get("/api/telemetry/power", headers=H).json()
    one = next(r for r in out["nodes"] if r["node_id"] == "!demo0001")
    assert one["position"] == "node" and one.get("why") != "no_position"


def test_readings_by_our_nodes_the_team_and_channels(client):
    """The page can show only the nodes labeled ours, the team's, or those heard on a channel (and others added by
    name): each node says how it is labeled, and each channel lists the nodes heard on it."""
    import time as T, sqlite3, os
    rid = client.post("/api/radios", json={"protocol": "demo", "conn": "tl", "options": {"period": 3600}}, headers=H).json()["id"]
    end = T.time() + 10
    while len(client.get("/api/radios/%s/nodes" % rid, headers=H).json()) < 5 and T.time() < end:
        T.sleep(0.05)
    client.patch("/api/radios/%s/nodes/!demo0001" % rid, json={"owned": True}, headers=H)
    client.patch("/api/radios/%s/nodes/!demo0002" % rid, json={"team": True}, headers=H)
    client.post("/api/radios/%s/call" % rid, json={"method": "hear", "args": {"text": "on the channel", "channel": 1, "name": "Charlie"}}, headers=H)
    db, now = sqlite3.connect(os.path.join(client.app.state.store_dir, "meshfu.db")), T.time()
    db.execute("DELETE FROM metrics")
    for node in ("!demo0001", "!demo0002", "!demo0003", "!demo0004"):
        db.execute("INSERT INTO metrics (radio_id, node_id, t, key, value) VALUES (?,?,?,?,?)", (rid, node, now - 60, "battery", 80))
    db.commit(); db.close()
    end = T.time() + 5
    out = {}
    while T.time() < end:
        out = client.get("/api/telemetry", headers=H).json()
        if any(c["index"] == 1 for c in out.get("channels", [])):
            break
        T.sleep(0.1)
    by = {n["node_id"]: n for n in out["nodes"]}
    assert (by["!demo0001"]["owned"], by["!demo0001"]["team"]) == (True, False) and (by["!demo0002"]["owned"], by["!demo0002"]["team"]) == (False, True)
    assert (by["!demo0003"]["owned"], by["!demo0003"]["team"]) == (False, False)
    hikers = next(c for c in out["channels"] if c["radio_id"] == rid and c["index"] == 1)
    assert hikers["name"] == "Hikers" and "!demo0003" in hikers["members"] and "!demo0001" not in hikers["members"]    # Charlie spoke there


def test_csv_cells_never_formulas_and_power_series_of_every_node(client):
    """A name from the mesh that starts like a formula is written as text; the power forecast asks for the battery
    series of every node, 40 at a time (what ctx gives in one call)."""
    import os, sqlite3, time as T
    rid = client.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
    now = T.time()
    db = sqlite3.connect(os.path.join(client.app.state.store_dir, "meshfu.db"))
    db.execute("DELETE FROM metrics")
    db.execute("INSERT INTO metrics (radio_id, node_id, t, key, value) VALUES (?,?,?,?,?)", (rid, '=HYPERLINK("http://x","y")', now - 60, "voltage", 3.9))
    for n in range(45):
        for i in range(3):
            db.execute("INSERT INTO metrics (radio_id, node_id, t, key, value) VALUES (?,?,?,?,?)", (rid, "!n%02d" % n, now - 3600 * i, "battery", 80 - i))
    db.commit(); db.close()
    csv = client.get("/api/telemetry/series?key=voltage&hours=6&format=csv", headers=H).text.splitlines()
    assert csv[1].split(",", 2)[2].startswith('"\'=HYPERLINK'), csv
    ctx, asked = client.app.state.phost.ctxs["telemetry"], []
    real = ctx.metrics_series
    ctx.metrics_series = lambda key, since, step, radio=None, nodes=(): (asked.append(list(nodes)), real(key, since, step, radio, nodes))[1]
    try:
        client.get("/api/telemetry/power", headers=H).json()
    finally:
        del ctx.metrics_series
    assert all(len(a) <= 40 for a in asked) and {n for a in asked for n in a} >= {"!n%02d" % n for n in range(45)}
