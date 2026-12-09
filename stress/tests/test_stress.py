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


def test_network_stress_test(client, monkeypatch):
    import sys
    S = sys.modules["meshfu_plugin_stress.stress"]          # the plugin's own module, loaded by MeshFu
    monkeypatch.setattr(S, "MIN_GAP_S", 0)
    monkeypatch.setattr(S, "WAIT_S", 3)
    assert S.verdict(10, 10, [2, 3]) == "Stable" and S.verdict(10, 9, [30, 40]) == "Mostly stable (slow)" and S.verdict(10, 6, [1]) == "Unstable"
    assert S.verdict(10, 2, [1]) == "Unreliable" and S.verdict(10, 0, []) == "Unreachable"
    rid = add_demo(client)[0]
    assert client.post("/api/stress", json={"radio": rid, "nodes": []}, headers=H).status_code == 400
    assert client.post("/api/stress", json={"radio": rid, "nodes": ["!demo0001"] * 30, "rounds": 50}, headers=H).status_code == 400          # more than a test may send
    j = client.post("/api/stress", json={"radio": rid, "nodes": ["!demo0001", "!demo0002"], "rounds": 2, "gap_s": 1, "kind": "message"}, headers=H).json()
    assert j["running"] and j["total"] == 4
    assert client.post("/api/stress", json={"radio": rid, "nodes": ["!demo0001"]}, headers=H).status_code == 400                               # one at a time
    done = wait(lambda: (lambda v: v if v["state"] == "done" else None)(client.get("/api/stress", headers=H).json()), 30)
    assert done["sent"] == 4 and done["answered"] == 4 and done["rate"] == 100 and done["verdict"] == "Stable" and len(done["nodes"]) == 2
    assert any("stress test" in (a["what"] + " " + (a.get("detail") or "")) for a in client.get("/api/audit", headers=H).json())
    client.post("/api/dark", json={"on": True}, headers=H)
    assert client.post("/api/stress", json={"radio": rid, "nodes": ["!demo0001"]}, headers=H).status_code == 400
