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
    assert csv[0] == "time_utc,radio,node,name,battery" and csv[-1].endswith(',"Alpha",59.0')
    prom = client.get("/api/telemetry/prometheus", headers=H).text
    assert 'meshfu_reading{radio="%s",node="!demo0001",name="Alpha",kind="battery"} 59.0 ' % rid in prom and 'kind="temperature"} 21.5' in prom
    assert client.get("/api/telemetry/prometheus").status_code == 401


def test_units_of_wireless_sensors_readings():
    import importlib.util, os
    spec = importlib.util.spec_from_file_location("telemetry_server", os.path.join(os.path.dirname(__file__), "..", "server", "__init__.py"))
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    assert [mod.unit(k) for k in ("temperature_2", "relative_humidity_1", "wind_gust", "rain_total", "tire_pressure", "uv_index")] == ["°C", "%", "m/s", "mm", "kPa", ""]
