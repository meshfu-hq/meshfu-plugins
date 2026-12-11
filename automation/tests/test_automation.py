"""The Automation plugin: message rules, refusals, areas, new nodes, battery, notifications (through connections
MeshFu opens), alerts on the page, dark and off. (moved from MeshFu's own tests with the plugin)"""
import os, sqlite3, time

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}


GRANTS = ["positions:read@all?precision=exact", "messages:send?rate=lora:6/h,hf:3/h,ip:60/h,other:10/h", "alerts:raise", "network:connect@any", "location:read", "metrics:read"]


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c0:          # switched on, then MeshFu restarted
        assert c0.put("/api/plugins/v2/automation", json={"enabled": True, "optional": GRANTS}, headers=H).json()["enabled"]
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
        for _ in range(100):
            if (c.app.state.host.get(rid).status or {}).get("state") == "connected" and len(c.get("/api/radios/%s/channels" % rid, headers=H).json() or []) > 1:
                break                                     # connected, and its channels read (a rule's channel is checked against them)
            time.sleep(0.1)
        c.rid, c.sent = rid, []
        c.auto = c.app.state.phost.ctxs["automation"].automation
        c.auto._notifier = lambda url, title, text: c.sent.append((url, title, text)) or True
        yield c


def heard(c, src, text=None, peer=False, channel=0, name=None, lat=None, lon=None, battery=None):
    facts = [{"fact": "node", "node_id": src, "long_name": name or src, **({"battery": battery} if battery is not None else {})}]
    if lat is not None:
        facts.append({"fact": "position", "node_id": src, "lat": lat, "lon": lon, "precision": 32})
    if text:
        facts.append(dict({"fact": "message", "direction": "rx", "from_id": src, "from_name": name or src, "text": text}, **({"peer": src} if peer else {"channel": channel})))
    c.portal.call(c.app.state.radios.record, c.rid, {"t": time.time(), "dir": "rx", "src": src, "dst": "^all", "channel": None if peer else channel, "kind": "text", "facts": facts})


def tx(c):
    return [(m["peer"], m["channel"], m["text"]) for m in c.app.state.store._all("SELECT peer, channel, text FROM messages WHERE direction='tx' ORDER BY id")]


def wait(test, seconds=4):
    end = time.time() + seconds
    while time.time() < end:
        if test():
            return True
        time.sleep(0.05)
    return False


def rule(name, when, then, **more):
    return dict({"name": name, "when": when, "then": then, "rest_s": 60}, **more)


def test_message_rules(client):
    v = client.put("/api/automation", json={"rules": [
        rule("Ping", {"type": "message", "contains": "ping"}, {"type": "reply", "text": "pong {node}, heard at {time}"}),
        rule("Tell the team", {"type": "message", "where": "direct", "contains": "help"}, {"type": "send", "radio": client.rid, "channel": 1, "text": "{node} asks: {text}"})]}, headers=H).json()
    assert "rules" in v, v
    assert [r["name"] for r in v["rules"]] == ["Ping", "Tell the team"]
    heard(client, "!a", "PING anyone", name="Ann")
    assert wait(lambda: tx(client)), client.auto.log
    assert tx(client)[0][0] == "!a" and tx(client)[0][2].startswith("pong Ann, heard at ")       # answered directly, not on the channel
    heard(client, "!b", "ping again")
    heard(client, "!a", "MECP/1/M01 ping")                                                       # another feature's line is not a rule's business
    time.sleep(0.5)
    assert len(tx(client)) == 1                                                                  # the rule rests after firing
    heard(client, "!c", "I need help", peer=True, name="Cy")
    assert wait(lambda: len(tx(client)) == 2), (client.auto.log, tx(client))
    assert tx(client)[1] == (None, 1, "Cy asks: I need help")
    assert [x["what"] for x in client.get("/api/automation", headers=H).json()["log"]][:2] == ["message sent", "answered Ann"]


def test_refusals(client):
    bad = lambda rules: client.put("/api/automation", json={"rules": rules}, headers=H).status_code
    assert bad([rule("x", {"type": "message"}, {"type": "send", "radio": client.rid, "channel": 0, "text": "hi"})]) == 400      # never onto an open channel
    assert bad([rule("x", {"type": "new_node"}, {"type": "reply", "text": "hi"})]) == 400                                         # only a message can be answered
    assert bad([rule("x", {"type": "enter", "area": "nope"}, {"type": "alert", "text": "hi"})]) == 400
    assert bad([rule("", {"type": "message"}, {"type": "alert", "text": "hi"})]) == 400
    assert bad([rule("x", {"type": "message"}, {"type": "notify", "to": "nope", "text": "hi"})]) == 400
    assert client.put("/api/automation", json={"areas": [{"name": "Camp", "lat": 95, "lon": 0, "radius_m": 100}]}, headers=H).status_code == 400
    assert client.put("/api/automation", json={"notify": [{"name": "x", "url": "not an address"}]}, headers=H).status_code == 400
    v = client.put("/api/automation", json={"rules": [rule("x", {"type": "message"}, {"type": "alert", "text": "hi"}, rest_s=1)]}, headers=H).json()
    assert v["rules"][0]["rest_s"] == 60


def test_areas_new_nodes_battery_and_notifications(client):
    v = client.put("/api/automation", json={"areas": [{"name": "Camp", "lat": 47.0, "lon": 8.0, "radius_m": 500}],
                                            "notify": [{"name": "My phone", "url": "ntfy://secret-topic-123"}]}, headers=H).json()
    area, phone = v["areas"][0]["id"], v["notify"][0]["id"]
    db = os.path.join(client.app.state.phost.ctxs["automation"].data_dir, "plugin.db")
    assert "url" not in v["notify"][0] and "secret-topic-123" not in str(sqlite3.connect(db).execute("SELECT value FROM kv").fetchall())   # sealed, never handed back
    client.put("/api/automation", json={"rules": [
        rule("Left camp", {"type": "leave", "area": area}, {"type": "notify", "to": phone, "text": "{node} left {area}"}),
        rule("Back", {"type": "enter", "area": area}, {"type": "alert", "text": "{node} is back at {area}"}),
        rule("Welcome", {"type": "new_node"}, {"type": "send", "radio": client.rid, "peer": "!boss", "text": "new node {node} ({id})"}),
        rule("Low", {"type": "battery", "below": 20}, {"type": "notify", "to": phone, "text": "{node} battery {battery}"})]}, headers=H)
    heard(client, "!t", name="Tracker", lat=47.0, lon=8.0, battery=80)                  # first position: inside, no event
    assert wait(lambda: any(t[0] == "!boss" for t in tx(client)))
    assert [t for t in tx(client) if t[0] == "!boss"][0][2] == "new node Tracker (!t)"
    heard(client, "!t", name="Tracker", lat=47.05, lon=8.0, battery=18)                 # five kilometers away, and the battery fell
    assert wait(lambda: len(client.sent) == 2)
    assert sorted(x[2] for x in client.sent) == ["Tracker battery 18%", "Tracker left Camp"] and client.sent[0][0] == "ntfy://secret-topic-123"
    heard(client, "!t", name="Tracker", lat=47.0001, lon=8.0, battery=17)
    assert wait(lambda: any(a["kind"] == "rule" for a in client.get("/api/upkeep/alerts", headers=H).json()))
    assert client.get("/api/upkeep/alerts", headers=H).json()[0]["text"] == "Tracker is back at Camp"
    assert len(client.sent) == 2                                                        # still low, said once; and "new node" only once
    assert len([t for t in tx(client) if t[0] == "!boss"]) == 1
    assert client.post("/api/automation/notify/%s/test" % phone, headers=H).json() == {"ok": True} and client.sent[-1][2].startswith("This is a test")
    # an area that goes away switches its rules off; while dark nothing goes out
    client.post("/api/dark", json={"on": True}, headers=H)
    assert client.post("/api/automation/notify/%s/test" % phone, headers=H).status_code == 400
    client.post("/api/dark", json={"on": False}, headers=H)
    v = client.put("/api/automation", json={"areas": []}, headers=H).json()
    assert {r["name"]: r["on"] for r in v["rules"]} == {"Left camp": False, "Back": False, "Welcome": True, "Low": True}


def test_off_means_off(client):
    client.put("/api/automation", json={"rules": [rule("Ping", {"type": "message"}, {"type": "reply", "text": "pong"})]}, headers=H)
    client.put("/api/plugins/v2/automation", json={"enabled": False}, headers=H)
    heard(client, "!a", "ping")
    time.sleep(0.5)
    assert tx(client) == [] and client.get("/api/automation", headers=H).status_code == 404


def test_readings_and_one_node(client):
    """A reading going past a value fires once per crossing; a rule for one node ignores the others; other plugins' services."""
    client.put("/api/automation", json={"rules": [
        rule("Warm", {"type": "reading", "key": "temperature", "op": "above", "value": -10, "node": "!fz"}, {"type": "send", "radio": client.rid, "peer": "!boss", "text": "{node} at {value}"}),
        rule("Low", {"type": "battery", "below": 20, "node": "!t"}, {"type": "send", "radio": client.rid, "peer": "!boss", "text": "{node} low"})]}, headers=H)
    auto = client.auto

    def reading(node, value):
        client.portal.call(client.app.state.radios.record, client.rid, {"t": time.time(), "dir": "rx", "src": node, "dst": "^all", "kind": "telemetry",
                                                                         "facts": [{"fact": "node", "node_id": node, "long_name": "Freezer"}, {"fact": "metric", "node_id": node, "values": {"temperature": value}}]})
        time.sleep(0.01)
        client.portal.call(auto.read_once)

    reading("!fz", -18)
    reading("!other", 5)                                  # another node: not watched
    reading("!fz", -4)
    reading("!fz", -3)                                    # still warm: said once
    reading("!fz", -15)
    auto._fired = {}                                      # (past the rule's rest)
    reading("!fz", -2)                                    # warm again
    assert wait(lambda: len([t for t in tx(client) if t[0] == "!boss"]) == 2)
    assert [t[2] for t in tx(client) if t[0] == "!boss"] == ["Freezer at -4", "Freezer at -2"]
    heard(client, "!x", name="Other", battery=10)
    time.sleep(0.3)
    assert len([t for t in tx(client) if t[0] == "!boss"]) == 2
    # services for other plugins
    area = auto.add_area("Yard", 47.0, 8.0, 100)
    assert auto.areas()[0]["id"] == area["id"]
    ids = auto.add_rules([rule("Gate", {"type": "leave", "area": area["id"], "node": "!t"}, {"type": "alert", "text": "{node} left"})], by="test")
    assert [r["id"] for r in auto.conf()["rules"]][-1] == ids[0]
    with pytest.raises(Exception):
        auto.add_rules([rule("Bad", {"type": "send"}, {"type": "alert", "text": "x"})])
