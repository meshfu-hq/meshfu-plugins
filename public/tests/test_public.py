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


def _bare(tmp_path, radios=()):
    """The Public class on a database of its own, with a ctx that has only what it needs."""
    import importlib.util, os, sqlite3, types
    spec = importlib.util.spec_from_file_location("mfp_public_init", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server", "__init__.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    conn = sqlite3.connect(str(tmp_path / "p.db"), check_same_thread=False, isolation_level=None)
    ctx = types.SimpleNamespace(db=lambda: conn, radios=lambda: list(radios), nodes=lambda rid: [], use=lambda *a, **k: [])
    return mod, mod.Public(ctx), ctx


def test_visitors_at_once_never_reset_the_settings(tmp_path):
    """Visitors arriving together used the one connection from several threads: a read came back empty and the defaults,
    with a new link, were saved over the administrator's settings."""
    import threading
    mod, pub, ctx = _bare(tmp_path)
    pub.set_conf({"nodes": "all", "title": "Valley mesh", "names": False})
    token, errors = pub.conf()["token"], []

    def visit():
        try:
            for i in range(400):
                assert pub.ok(token)
                if i % 50 == 0:
                    pub.set_conf({"note": "busy"})
        except Exception as e:                      # noqa: BLE001 (any error here is the failure)
            errors.append(repr(e))
    threads = [threading.Thread(target=visit) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    c = pub.conf()
    assert errors == [] and c["token"] == token and (c["nodes"], c["title"], c["names"]) == ("all", "Valley mesh", False)
    assert mod.Public(ctx).conf()["token"] == token                         # made once, kept after a restart


def test_own_radio_node_is_never_shown(tmp_path):
    mod, pub, ctx = _bare(tmp_path, [{"id": "r1", "protocol": "meshtastic", "label": "Base", "me": "!base"}])
    nodes = [{"node_id": "!base", "long_name": "Home", "last_heard": time.time(), "lat": 44.2, "lon": -72.5}, {"node_id": "!far", "long_name": "Far", "last_heard": time.time(), "lat": 44.5, "lon": -72.1}]
    ctx.nodes = lambda rid: nodes
    pub.set_conf({"nodes": "all", "precision": 5})
    assert [n["name"] for n in pub.data()["nodes"]] == ["Far"]
    ctx.radios = lambda: [{"id": "r1", "protocol": "meshtastic", "label": "Base", "me": None}]     # radio off: its node is still left out
    pub2 = mod.Public(ctx)
    pub2.set_conf({"nodes": "all"})
    assert [n["name"] for n in pub2.data()["nodes"]] == ["Far"]


def test_tiles_only_in_range_and_limited(client):
    token = client.get("/api/public", headers=H).json()["conf"]["token"]
    for z, x, y in ((18, 0, 0), (0, 0, 0), (3, 8, 0), (3, 0, -1), (2, 1, 9)):
        assert client.get("/public/%s/tiles/%d/%d/%d" % (token, z, x, y)).status_code == 404
    pub = client.app.state.phost.ctxs["public"].public
    assert all(pub.allow_tile("1.2.3.4", 1000.0) for _ in range(300)) and not pub.allow_tile("1.2.3.4", 1001.0)
    assert pub.allow_tile("5.6.7.8", 1001.0) and pub.allow_tile("1.2.3.4", 1061.0)
