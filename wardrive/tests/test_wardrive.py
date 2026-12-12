import time

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        yield c


def wait(cond, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


def add_demo(client, n=1):
    ids = []
    for i in range(n):
        ids.append(client.post("/api/radios", json={"protocol": "demo", "conn": "x%d" % i, "options": {"period": 3600}}, headers=H).json()["id"])
    for rid in ids:
        wait(lambda: any(r["id"] == rid and r["status"]["state"] == "connected" and r["channels"] for r in client.get("/api/radios", headers=H).json()))
    return ids


def test_wardrive_logs_packets_with_the_server_position(client):
    assert client.get("/api/wardrive", headers=H).json()["on"] is False
    client.put("/api/location", json={"lat": 39.1, "lon": -98.1, "name": "t"}, headers=H)
    w = client.post("/api/wardrive", json={"on": True, "name": "Run 1"}, headers=H).json()
    assert w["on"] and w["session"] == "Run 1"
    rid = add_demo(client)[0]
    client.post("/api/radios/%s/messages" % rid, json={"text": "ping", "channel": 0}, headers=H)       # the pretend radio answers, with a signal reading
    got = wait(lambda: client.get("/api/wardrive/points?session=Run%201", headers=H).json()["features"], 15)
    assert got[0]["geometry"]["coordinates"] == [-98.1, 39.1] and "snr" in got[0]["properties"] and got[0]["properties"]["color"].startswith("#")
    s = client.post("/api/wardrive", json={"on": False}, headers=H).json()["sessions"][0]
    assert s["session"] == "Run 1" and s["points"] >= 1 and s["km"] == 0
    assert client.get("/api/wardrive/points?format=csv", headers=H).text.startswith("time_utc,latitude,longitude")
    assert client.delete("/api/wardrive?session=Run%201", headers=H).json()["sessions"] == []
    client.put("/api/plugins/v2/wardrive", json={"enabled": False}, headers=H)
    assert client.get("/api/wardrive", headers=H).status_code == 404


def test_two_requests_at_once_share_the_database():
    """Seen with two pages open at once: the list of sessions failed with an error from inside sqlite, because requests
    on several threads used the one connection together. The plugin's database takes one statement at a time."""
    import os, sqlite3, sys, threading
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, os.path.join(here, "server"))
    try:
        import wardrive as W2
    finally:
        sys.path.pop(0)
    conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    db = W2.Db(conn)
    for i in range(400):
        db._run("INSERT INTO wardrive (session, t, lat, lon, src, snr) VALUES (?,?,?,?,?,?)", ("s%d" % (i % 7), i, 1.0, 2.0, "!n%d" % (i % 5), -3.0))
    errors = []

    def many():
        try:
            for _ in range(150):
                assert len(db._all("SELECT session, COUNT(*) AS points, AVG(snr) AS snr FROM wardrive GROUP BY session")) == 7
                db.set_pref("k", {"n": 1})
                assert db.pref("k") == {"n": 1}
        except Exception as e:                      # noqa: BLE001 (any error here is the failure)
            errors.append(repr(e))
    threads = [threading.Thread(target=many) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
