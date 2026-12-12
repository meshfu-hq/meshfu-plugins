"""The Bulletin board plugin: posts on the page, BB commands from the mesh (only on radios opted in), its services
for the Public page, and taking over MeshFu's posts and settings."""
import asyncio, os, sqlite3, time

from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}


def start(path, before=None, optional=("messages:read", "messages:send?rate=lora:6/h,hf:3/h,ip:60/h,other:10/h")):
    with TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok"))) as c0:
        if before:
            before(c0)
        assert c0.put("/api/plugins/v2/board", json={"enabled": True, "optional": list(optional)}, headers=H).json()["enabled"]
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    return c, c.app.state.phost.ctxs["board"].board


def test_on_the_page_and_over_the_mesh(tmp_path):
    c, b = start(tmp_path)
    try:
        assert [x["board"] for x in c.get("/api/board", headers=H).json()["boards"]] == ["general"]
        assert c.post("/api/board/general", json={"text": "  Water point   moved to the north gate "}, headers=H).json()["text"] == "Water point moved to the north gate"
        assert c.post("/api/board/general", json={"text": ""}, headers=H).status_code == 400 and c.post("/api/board/Bad Name!", json={"text": "x"}, headers=H).status_code == 400
        c.put("/api/board", json={"boards": ["general", "Roads"], "keep_days": 7}, headers=H)
        assert b.answer("r", "!n1", "Amy", "hello") is None
        assert b.answer("r", "!n1", "Amy", "bb") == ["Bulletin board. BB LIST | BB READ board | BB POST board words"]
        assert b.answer("r", "!n1", "Amy", "BB LIST") == ["Boards: general (1), roads (0)"]
        assert b.answer("r", "!n1", "Amy", "bb post roads Bridge out at mile 4") == ["Posted to roads."]
        assert b.answer("r", "!n1", "Amy", "BB POST nosuch hello") == ["There is no board named nosuch."]
        for cmd in ("BB", "BB LIST", "BB READ", "BB POST", "BB POST roads", "BB READ nosuch", "BB WHAT"):    # no answer is a command itself: two boards never talk in a loop
            assert all(not line.split() or line.split()[0].upper() != "BB" for line in b.answer("r", "!n1", "Amy", cmd)), cmd
        got = b.answer("r", "!n1", "Amy", "BB READ roads")
        assert len(got) == 1 and got[0].endswith("Amy: Bridge out at mile 4")
        for i in range(5):
            c.post("/api/board/roads", json={"text": "notice %d" % i}, headers=H)
        assert len(b.answer("r", "!n1", "Amy", "BB READ roads")) == 3
        posts = c.get("/api/board/roads", headers=H).json()
        assert len(posts) == 6 and posts[-1]["via"] == "mesh" and posts[-1]["node_id"] == "!n1"
        c.delete("/api/board/posts/%d" % posts[0]["id"], headers=H)
        assert len(c.get("/api/board/roads", headers=H).json()) == 5
        # the Public page reads it through the board's services
        svc = c.app.state.phost.services
        assert [x["board"] for x in svc[("board", "boards")]()] == ["general", "roads"] and len(svc[("board", "posts")](board="roads", limit=2)) == 2
        # a radio that is not opted in is never answered; one that is, is
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
        for _ in range(100):
            if (c.app.state.host.get(rid).status or {}).get("state") == "connected":
                break
            time.sleep(0.1)
        sent = []

        async def fake(radio, text, **k):
            sent.append(text)
        b.ctx.send = fake
        b._on_event(rid, "message", {"direction": "rx", "peer": "!n1", "from_id": "!n1", "text": "BB LIST"})
        time.sleep(0.3)
        assert sent == []
        c.put("/api/board", json={"radios": {rid: True}}, headers=H)
        b._on_event(rid, "message", {"direction": "rx", "peer": "!n1", "from_id": "!n1", "text": "BB LIST"})
        for _ in range(50):
            if sent:
                break
            time.sleep(0.1)
        assert sent == ["Boards: general (1), roads (5)"]
    finally:
        c.__exit__(None, None, None)


def test_takes_over_the_posts_and_settings(tmp_path):
    from meshfu.core.store import Store
    st = Store(os.path.join(str(tmp_path), "meshfu.db"))          # what MeshFu 0.98 left: posts and settings in its own database
    st.set_pref("board", {"boards": ["general", "water"], "keep_days": 90, "radios": {}})
    st._run("INSERT INTO bulletins (board, text, who, via, t) VALUES ('water', 'Spring at the old mill is clean', 'Bea', 'page', ?)", (time.time(),))
    st.close() if hasattr(st, "close") else None
    c, b = start(tmp_path)
    try:
        v = c.get("/api/board", headers=H).json()
        assert v["conf"]["keep_days"] == 90 and [x["posts"] for x in v["boards"] if x["board"] == "water"] == [1]
        assert c.get("/api/board/water", headers=H).json()[0]["who"] == "Bea"
    finally:
        c.__exit__(None, None, None)


def test_many_at_once(tmp_path):
    """Seen with three browsers opening the board in the same moment: two statements at once on the plugin's one
    database connection, and one request failed. Statements now go one at a time."""
    import threading
    c, b = start(tmp_path)
    try:
        failed, done = [], []

        def use(n):
            try:
                for i in range(40):
                    b.post("general", "post %d of %d" % (i, n), "tester")
                    b.boards()
                    b.posts("general", 20)
                    b.conf()
                done.append(n)
            except Exception as e:                       # noqa: BLE001  (any failure is the fault looked for)
                failed.append(repr(e))
        threads = [threading.Thread(target=use, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        assert failed == [] and len(done) == 8
        assert b.boards()[0]["posts"] == 320
    finally:
        c.__exit__(None, None, None)
