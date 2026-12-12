"""The Data feed plugin: MQTT out (positions only as granted), send requests in, readings to Harbor Scale, the
abilities it still needs, and taking over the built-in's settings with its sealed password."""
import json as J, os, sqlite3, time as T

from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}
ALL = ["messages:read", "nodes:read", "metrics:read", "messages:send?rate=lora:6/h,hf:3/h,ip:60/h,other:10/h", "network:connect@local",
       "internet:fetch@harborscale.com,telemetryharbor.com"]


class Fake:
    def __init__(self): self.sent, self.subs, self.args = [], [], {}
    def username_pw_set(self, u, p): self.args["login"] = (u, p)
    def tls_set(self): self.args["tls"] = True
    def will_set(self, *a, **k): pass
    def connect_async(self, host, port, keepalive=60): self.args["to"] = (host, port); self.on_connect(self)
    def loop_start(self): pass
    def loop_stop(self): pass
    def disconnect(self): pass
    def subscribe(self, topic): self.subs.append(topic)
    def publish(self, topic, body, qos=0, retain=False): self.sent.append((topic, J.loads(body), retain))


def start(path, optional=ALL, before=None):
    with TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok"))) as c0:
        if before:
            before(c0)
        assert c0.put("/api/plugins/v2/feed", json={"enabled": True, "optional": optional}, headers=H).json()["enabled"]
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    return c, c.app.state.phost.ctxs["feed"].feed


def test_mqtt_harbor_and_send(tmp_path):
    c, f = start(tmp_path)
    try:
        fake = Fake()
        f._make = lambda: fake
        assert c.put("/api/feed", json={"mqtt": {"on": True}}, headers=H).status_code == 400                       # no broker named
        assert c.put("/api/feed", json={"mqtt": {"prefix": "bad prefix!"}}, headers=H).status_code == 400
        v = c.put("/api/feed", json={"mqtt": {"on": True, "host": "broker.test", "port": 1884, "user": "u", "password": "secret-pw", "prefix": "mesh/home", "send": True}}, headers=H).json()
        assert v["conf"]["mqtt"]["has_password"] and "secret-pw" not in J.dumps(v) and v["note"]["mqtt"] == "Connected to broker.test port 1884"
        assert v["missing"] == [] and not v["positions"]
        assert fake.args == {"login": ("u", "secret-pw"), "to": ("broker.test", 1884)} and fake.subs == ["mesh/home/send"]
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
        end = T.time() + 10
        while not [t for t in fake.sent if "/node/" in t[0]] and T.time() < end:
            T.sleep(0.05)
        topic, body, retain = next(t for t in fake.sent if "/node/" in t[0])
        assert topic.startswith("mesh/home/%s/node/demo" % rid) and body["radio"] == rid and not retain          # kept on the broker only if chosen
        assert not any("lat" in t[1] for t in fake.sent)                       # positions:read was not allowed
        assert not [t for t in fake.sent if t[0].endswith("/packet")]

        class Msg: topic, payload = "mesh/home/send", J.dumps({"radio": rid, "text": "from node-red", "channel": 0}).encode()
        for _ in range(100):
            if (c.app.state.host.get(rid).status or {}).get("state") == "connected":
                break
            T.sleep(0.1)
        f._on_mqtt(None, None, Msg)
        end = T.time() + 10
        while "Sent" not in f.note.get("mqtt_in", "") and T.time() < end:
            T.sleep(0.05)
        assert f.note["mqtt_in"] == "Sent a message asked for over MQTT."
        posted = []
        f._post = lambda url, key, points: posted.append((url, key, points))
        assert c.put("/api/feed", json={"harbor": {"on": True, "url": "https://h.test/nothing"}}, headers=H).status_code == 400
        c.put("/api/feed", json={"harbor": {"on": True, "url": "https://harborscale.com/api/v2/ingest/123/", "key": "hs_key"}}, headers=H)
        db = sqlite3.connect(os.path.join(c.app.state.store_dir, "meshfu.db"))
        db.execute("INSERT INTO metrics (radio_id, node_id, t, key, value) VALUES (?,?,?,?,?)", (rid, "!demo0001", T.time() + 1, "battery", 77.0)); db.commit(); db.close()
        out = c.post("/api/feed/push", headers=H).json()
        assert out["pushed"] >= 1 and posted[0][0] == "https://harborscale.com/api/v2/ingest/123/batch" and posted[0][1] == "hs_key"
        assert {"ship_id": "Alpha", "cargo_id": "battery", "value": 77.0} == {k: v for k, v in next(p for p in posted[0][2] if p["value"] == 77.0).items() if k != "time"}
        assert "hs_key" not in J.dumps(c.get("/api/feed", headers=H).json())
    finally:
        c.__exit__(None, None, None)


def test_says_what_is_still_to_be_allowed_and_connects_only_as_granted(tmp_path):
    c, f = start(tmp_path, optional=["messages:read"])
    try:
        v = c.put("/api/feed", json={"mqtt": {"on": True, "host": "127.0.0.1", "port": 9, "kinds": {"node": True}}}, headers=H).json()
        assert any("network:connect" in m for m in v["missing"]) and any("nodes:read" in m for m in v["missing"])
        end = T.time() + 5                                                     # the real client: MeshFu refuses the connection
        while "Not connected" not in f.note["mqtt"] and "could not" not in f.note["mqtt"] and T.time() < end:
            T.sleep(0.05)
        assert f._client is None or "Connected to" not in f.note["mqtt"]
    finally:
        c.__exit__(None, None, None)


def test_takes_over_the_built_in_settings(tmp_path):
    def old_settings(c0):
        vault = c0.app.state.vault if hasattr(c0.app.state, "vault") else None
        sealed = vault.seal("old-pw") if vault else "old-pw"
        c0.app.state.phost.store.set_pref("feed", {"mqtt": {"on": False, "host": "old.broker", "user": "me", "password": sealed}})
    c, f = start(tmp_path, before=old_settings)
    try:
        v = c.get("/api/feed", headers=H).json()
        assert v["conf"]["mqtt"]["host"] == "old.broker" and v["conf"]["mqtt"]["has_password"]
        assert f.ctx.unseal(f.conf()["mqtt"]["password"]) == "old-pw"
    finally:
        c.__exit__(None, None, None)


def _bare(tmp_path, chans=(), granted=()):
    """The Feed class on a database of its own, with a ctx that has only what it needs."""
    import importlib.util, types
    spec = importlib.util.spec_from_file_location("mfp_feed_init", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server", "__init__.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    conn = sqlite3.connect(str(tmp_path / "f.db"), check_same_thread=False, isolation_level=None)
    ctx = types.SimpleNamespace(db=lambda: conn, on=lambda *a: None, dark=lambda: False, channels=lambda rid: list(chans), granted=lambda: list(granted), seal=lambda v: v, unseal=lambda v: v)
    return mod, mod.Feed(ctx), ctx


def test_private_messages_and_retained_nodes_only_when_chosen(tmp_path):
    mod, f, ctx = _bare(tmp_path, chans=[{"index": 0, "name": "LongFast", "private": False}, {"index": 1, "name": "Family", "private": True}])
    fake = Fake()
    f._client = fake
    f._save(dict(mod.DEFAULTS, mqtt=dict(mod.DEFAULTS["mqtt"], on=True, host="b")))
    for d in ({"text": "public hello", "channel": 0}, {"text": "family word", "channel": 1}, {"text": "just to you", "channel": None, "peer": "!a"}, {"text": "unknown slot", "channel": 5}):
        f._on_event("r1", "message", d)
    f._on_event("r1", "node", {"node_id": "!n1", "lat": 1.0, "lon": 2.0})
    assert [t[1].get("text") for t in fake.sent if t[0].endswith("/message")] == ["public hello"]
    assert [t[2] for t in fake.sent if "/node/" in t[0]] == [False]
    f.set_conf({"mqtt": {"private": True, "retain": True}})
    f._client = fake
    f._on_event("r1", "message", {"text": "family word", "channel": 1})
    f._on_event("r1", "node", {"node_id": "!n1"})
    assert fake.sent[-2][1]["text"] == "family word" and fake.sent[-1][2] is True


def test_grants_are_read_from_ctx_alone(tmp_path):
    mod, f, ctx = _bare(tmp_path, granted=["messages:send?rate=lora:6/h", "network:connect@local", "internet:fetch@harborscale.com,telemetryharbor.com", "positions:read@all?precision=exact"])
    assert mod.granted(ctx, "messages:send") and mod.granted(ctx, "network:connect@local") and not mod.granted(ctx, "network:connect@any")
    assert mod.granted(ctx, "internet:fetch@harborscale.com") and not mod.granted(ctx, "internet:fetch@evil.test") and mod.granted(ctx, "positions:read") and not mod.granted(ctx, "nodes:read")
    assert "meshfu.plugin_host" not in open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server", "__init__.py")).read()


def test_harbor_stops_at_once_when_disabled(tmp_path):
    import asyncio
    mod, f, ctx = _bare(tmp_path)
    f._save(dict(mod.DEFAULTS, harbor={"on": True, "url": "https://harborscale.com/api/v2/ingest/1", "key": "k", "minutes": 1}))
    pushed, real_sleep = [], asyncio.sleep

    async def push_now():
        pushed.append(1)

    async def sleep(_s):
        await real_sleep(0)
        if f.conf()["harbor"]["on"]:
            f.set_conf({"harbor": {"on": False}})       # disabled while the loop waited
            return
        raise asyncio.CancelledError                    # the second wait: the test is over
    f.push_now, f.running = push_now, True
    mod.asyncio.sleep = sleep
    try:
        asyncio.run(f._harbor_loop())
    except asyncio.CancelledError:
        pass
    finally:
        mod.asyncio.sleep = real_sleep
    assert pushed == []


def test_events_and_saves_from_several_threads(tmp_path):
    """Events on the loop, paho's thread and the routes used the one connection at once: a save could start from the
    defaults and lose the broker, password and harbor key."""
    import threading
    mod, f, ctx = _bare(tmp_path)
    f.set_conf({"mqtt": {"host": "broker.test", "password": "pw"}})
    errors = []

    def many(i):
        try:
            for n in range(300):
                assert f.conf()["mqtt"]["host"] == "broker.test"
                if n % 30 == 0:
                    f.set_conf({"mqtt": {"user": "u%d" % i}})
        except Exception as e:                      # noqa: BLE001 (any error here is the failure)
            errors.append(repr(e))
    threads = [threading.Thread(target=many, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and f.conf()["mqtt"]["password"] == "pw"
