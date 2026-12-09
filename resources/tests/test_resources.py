"""The Resources plugin: MeshFu's processes, the machine, and the managed servers' containers only while someone looks."""
import time

from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}


def test_sizes():
    from meshfu.services.sysstats import parse_size
    assert parse_size("305.8MiB") == 305.8 and parse_size("2.896GiB") == 2965.5 and parse_size("512KiB") == 0.5 and parse_size("nonsense") is None


def test_resources(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
        for _ in range(100):
            if (c.app.state.host.get(rid).status or {}).get("state") == "connected":
                break
            time.sleep(0.1)
        res, ta = c.app.state.phost.ctxs["resources"].sampler, c.app.state.takadmin
        ta.save_server({"id": "tak1", "kind": "freetakserver", "name": "Team server", "containers": ["fts-a"]})
        asked = []

        def fake(*args, **kw):
            asked.append(args[0])
            return "fts-a|12.50%|305.8MiB / 15GiB\nsomething-else|99%|1GiB / 15GiB\n"
        ta._d = fake
        assert c.get("/api/resources", headers=H).json()["every_s"] == 10                  # someone is looking: containers are asked from now on
        c.portal.call(res.sample, time.time())
        c.portal.call(res.sample, time.time() + 10)
        v = c.get("/api/resources", headers=H).json()
        m = v["machine"]
        assert m["cores"] >= 1 and m["memory_total_mb"] > m["memory_used_mb"] > 0 and m["disk_free_gb"] is not None
        names = {r["id"]: r for r in v["meshfu"]}
        assert names["server"]["memory_mb"] > 5 and names[rid]["running"] and names[rid]["memory_mb"] > 1 and names[rid]["cpu"] is not None
        assert names[rid]["kind_name"] == "Demo"
        s = v["servers"][0]
        assert (s["name"], s["running"], s["memory_mb"], s["cpu"]) == ("Team server", 1, 305.8, 12.5) and len(s["containers"]) == 1
        assert v["history"][-1]["servers_mb"] == 305.8 and v["history"][-1]["meshfu_mb"] > 5 and asked.count("stats") == 1
        res._watched = 0                                                                       # nobody looking: the container tool is left alone
        c.portal.call(res.sample, time.time() + 400)
        assert asked.count("stats") == 1 and res.now["containers_asked"] is False
        assert c.get("/api/resources").status_code == 401
        c.put("/api/plugins/v2/resources", json={"enabled": False}, headers=H)
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        assert c.get("/api/resources", headers=H).status_code == 404
