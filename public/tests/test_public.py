import time

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}


GRANTS = ["nodes:read", "positions:read@all?precision=exact", "maps:use"]


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c0:          # switched on, then MeshFu restarted
        assert c0.put("/api/plugins/v2/public", json={"enabled": True, "optional": GRANTS}, headers=H).json()["enabled"]
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        yield c


def switch(c, on):
    body = {"enabled": True, "optional": GRANTS} if on else {"enabled": False}
    assert c.put("/api/plugins/v2/public", json=body, headers=H).status_code == 200


def heard(c, rid, src, name, lat=None, lon=None, t=None, text=None):
    facts = [{"fact": "node", "node_id": src, "long_name": name}]
    if lat is not None:
        facts.append({"fact": "position", "node_id": src, "lat": lat, "lon": lon, "precision": 32})
    if text:
        facts.append({"fact": "message", "direction": "rx", "channel": 0, "from_id": src, "from_name": name, "text": text})
    c.app.state.radios.record(rid, {"t": t or time.time(), "dir": "rx", "src": src, "dst": "^all", "channel": 0, "kind": "text", "facts": facts})


def test_public_page(client):
    rid = client.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
    heard(client, rid, "!ours", "Hilltop relay", 47.123456, 8.654321, text="a private word")
    heard(client, rid, "!other", "Somebody", 47.2, 8.7)
    heard(client, rid, "!stale", "Old one", 47.3, 8.8, t=time.time() - 5 * 86400)
    client.app.state.store.edit_node(rid, "!ours", owned=1, notes="key under the mat")
    client.put("/api/location", json={"lat": 47.111111, "lon": 8.111111, "name": "Home base"}, headers=H)
    switch(client, False)
    assert client.get("/api/public", headers=H).status_code == 404                       # the plugin is off
    switch(client, True)
    token = client.get("/api/public", headers=H).json()["conf"]["token"]
    url = "/public/%s/" % token
    switch(client, False)
    assert client.get(url).status_code == 404 and client.get(url + "data.json").status_code == 404
    switch(client, True)
    page = client.get(url)
    assert page.status_code == 200 and "default-src 'none'" in page.headers["content-security-policy"] and "http" not in page.text.split("<script>")[1]
    assert client.get(url + "data.json").json()["nodes"] == []                           # on, but nothing chosen: nothing shown
    client.put("/api/public", json={"nodes": "ours", "title": "Valley mesh <b>"}, headers=H)
    d = client.get(url + "data.json").json()
    assert [n["name"] for n in d["nodes"]] == ["Hilltop relay"] and (d["nodes"][0]["lat"], d["nodes"][0]["lon"]) == (47.12, 8.65)     # rounded to about 1 km
    client.put("/api/public", json={"nodes": "all", "names": False, "precision": 1}, headers=H)
    d = client.get(url + "data.json").json()
    assert len(d["nodes"]) >= 2 and all("name" not in n for n in d["nodes"]) and not any(n.get("lat") == 47.3 for n in d["nodes"])
    text = client.get(url + "data.json").text + client.get(url).text
    for secret in ("a private word", "key under the mat", "47.1111", "8.1111", "Home base", "!ours"):
        assert secret not in text, secret
    assert "Valley mesh &lt;b&gt;" in client.get(url).text and "Valley mesh <b>" not in client.get(url).text
    assert client.get("/public/wrong/").status_code == 404 and client.get("/public/wrong/data.json").status_code == 404
    assert client.get("/api/public").status_code == 401
    new = client.put("/api/public", json={"new_link": True}, headers=H).json()["conf"]["token"]
    assert new != token and client.get(url).status_code == 404 and client.get("/public/%s/" % new).status_code == 200
    assert client.get("/public/%s/tiles/3/1/2" % new).status_code == 404                 # no map is configured on this server


def test_boards_on_the_public_page(client):
    client.post("/api/board/general", json={"text": "Net tonight at 1900"}, headers=H)
    token = client.get("/api/public", headers=H).json()["conf"]["token"]
    assert client.get("/public/%s/data.json" % token).json()["boards"] == []
    client.put("/api/public", json={"boards": ["general"]}, headers=H)
    b = client.get("/public/%s/data.json" % token).json()["boards"]
    assert b[0]["board"] == "general" and b[0]["posts"][0]["text"] == "Net tonight at 1900"
