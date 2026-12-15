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
    heard(client, "!a", "ping again")
    heard(client, "!a", "MECP/1/M01 ping")                                                       # another feature's line is not a rule's business
    time.sleep(0.5)
    assert len(tx(client)) == 1                                                                  # the rule rests for that sender after firing
    heard(client, "!b", "ping", name="Bo")                                                       # another sender inside the rest is answered
    assert wait(lambda: len(tx(client)) == 2), (client.auto.log, tx(client))
    assert tx(client)[1][0] == "!b" and tx(client)[1][2].startswith("pong Bo")
    heard(client, "!c", "I need help", peer=True, name="Cy")
    assert wait(lambda: len(tx(client)) == 3), (client.auto.log, tx(client))
    assert tx(client)[2] == (None, 1, "Cy asks: I need help")
    assert [x["what"] for x in client.get("/api/automation", headers=H).json()["log"]][:3] == ["message sent", "answered Bo", "answered Ann"]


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


def rule_alerts(c):
    return [a["text"] for a in c.get("/api/upkeep/alerts", headers=H).json() if a["kind"] == "rule"]


def test_message_rule_rests_per_sender_with_a_cap(client):
    """Range testers: each sender is answered once per rest, the rule as a whole at most RULE_BURST times in it."""
    from importlib import import_module
    burst = import_module(type(client.auto).__module__).RULE_BURST
    client.put("/api/automation", json={"rules": [rule("Range", {"type": "message", "match": "regex", "contains": r"^\W*(?:test|seq)\W*(?P<n>\d+)?\W*$"},
                                                        {"type": "reply", "text": "heard {n}"})]}, headers=H)
    heard(client, "!a", "seq 1", name="A")
    assert wait(lambda: len(tx(client)) == 1)
    heard(client, "!a", "seq 2", name="A")                                   # the same tester again inside the rest: not again
    time.sleep(0.4)
    assert len(tx(client)) == 1
    for i in range(burst + 3):                                               # many testers at once: capped
        heard(client, "!t%d" % i, "test %d" % i, name="T%d" % i)
    assert wait(lambda: len(tx(client)) == burst)
    time.sleep(0.4)
    assert len(tx(client)) == burst and tx(client)[0] == ("!a", None, "heard 1")


def test_rest_per_node_burst_cap_and_rearm(client):
    """A rule about every node rests per node: a second node's event inside the rest fires, the same node's does not;
    the rule as a whole fires at most RULE_BURST times in its rest; a level jittering at the threshold is one event."""
    from importlib import import_module
    burst = import_module(type(client.auto).__module__).RULE_BURST
    client.put("/api/automation", json={"rules": [rule("Low", {"type": "battery", "below": 20}, {"type": "alert", "text": "{node} low {battery}"}, rest_s=300)]}, headers=H)
    heard(client, "!a", name="A", battery=15)
    assert wait(lambda: len(rule_alerts(client)) == 1)
    heard(client, "!b", name="B", battery=15)                               # inside the rest, another node: fires
    assert wait(lambda: len(rule_alerts(client)) == 2), rule_alerts(client)
    heard(client, "!a", name="A", battery=30)
    heard(client, "!a", name="A", battery=10)                               # the same node again inside its rest: not again
    time.sleep(0.4)
    assert sorted(rule_alerts(client)) == ["A low 15%", "B low 15%"]
    for i in range(burst + 3):                                              # many nodes at once: capped
        heard(client, "!n%d" % i, name="N%d" % i, battery=5)
    time.sleep(0.6)
    assert len(rule_alerts(client)) == burst
    # jitter at the threshold: 15 (fired), 21, 19 is one event even after the rest; back above by 3 points re-arms it
    client.auto._fired, client.auto._burst = {}, {}
    heard(client, "!b", name="B", battery=21)
    heard(client, "!b", name="B", battery=19)
    time.sleep(0.4)
    assert len(rule_alerts(client)) == burst
    heard(client, "!b", name="B", battery=23)
    heard(client, "!b", name="B", battery=18)
    assert wait(lambda: rule_alerts(client)[0] == "B low 18%"), rule_alerts(client)


def test_area_band_own_radio_and_own_alerts(client):
    v = client.put("/api/automation", json={"areas": [{"name": "Camp", "lat": 47.0, "lon": 8.0, "radius_m": 500}]}, headers=H).json()
    area = v["areas"][0]["id"]
    client.put("/api/automation", json={"rules": [rule("Left", {"type": "leave", "area": area}, {"type": "alert", "text": "{node} left"}),
                                                  rule("Back", {"type": "enter", "area": area}, {"type": "alert", "text": "{node} back"}),
                                                  rule("Ping", {"type": "message"}, {"type": "reply", "text": "pong"})]}, headers=H)
    heard(client, "!t", name="T", lat=47.0, lon=8.0)                       # inside
    heard(client, "!t", name="T", lat=47.0049, lon=8.0)                    # about 545 m: past the radius, inside the 50 m band: still inside
    time.sleep(0.4)
    assert rule_alerts(client) == []
    heard(client, "!t", name="T", lat=47.006, lon=8.0)                     # about 667 m: left
    assert wait(lambda: rule_alerts(client) == ["T left"]), rule_alerts(client)
    # a message from another radio of this server is not answered
    me = next(r for r in client.auto._radios() if r["id"] == client.rid).get("me")
    assert me
    heard(client, me, "ping")
    time.sleep(0.4)
    assert tx(client) == []
    # an alert raised by one of these rules is not "the server raises an alert"
    seen = []
    client.auto._match, real = (lambda kind, *a, **k: seen.append(kind)), client.auto._match
    client.auto._on_event(client.rid, "alert", {"key": "plugin|automation|rule|1.0", "title": "x", "text": "y"})
    client.auto._on_event(client.rid, "alert", {"key": "radio|down", "title": "x", "text": "y"})
    client.auto._match = real
    assert seen == ["alert"]


def test_add_rules_limit_message(client):
    auto = client.auto
    with auto._conf_lock:
        auto.save({"rules": [rule("r%d" % i, {"type": "message"}, {"type": "alert", "text": "x"}) for i in range(38)]})
    with pytest.raises(Exception) as e:
        auto.add_rules([rule("a%d" % i, {"type": "message"}, {"type": "alert", "text": "x"}) for i in range(3)])
    assert "at most 40 rules" in str(e.value) and "already 38" in str(e.value)


def test_containing_modes_captures_and_old_rules(client):
    # a rule saved without a mode keeps the exact-text match; words mode matches whole words; a pattern's groups reach the text
    v = client.put("/api/automation", json={"rules": [
        rule("Old", {"type": "message", "contains": "sos"}, {"type": "alert", "text": "old {text}"}),
        rule("Words", {"type": "message", "contains": "water -test", "match": "words"}, {"type": "alert", "text": "water from {node}"}),
        rule("Weather", {"type": "message", "contains": r"/^WX (\w+)/", "match": "regex"}, {"type": "reply", "text": "Weather for {1} ({match})"})]}, headers=H).json()
    assert [r["when"]["match"] for r in v["rules"]] == ["text", "words", "regex"]
    heard(client, "!a", "wx Barre", name="Ann")
    assert wait(lambda: tx(client)), client.auto.log
    assert tx(client)[0] == ("!a", None, "Weather for Barre (wx Barre)") or tx(client)[0][2] == "Weather for Barre (wx Barre)"
    assert client.put("/api/automation", json={"rules": [rule("Bad", {"type": "message", "contains": "(a+)+", "match": "regex"}, {"type": "alert", "text": "x"})]}, headers=H).status_code == 400
    t = client.post("/api/automation/match-test", json={"match": "words", "contains": '"need water" OR food', "text": "We need water"}, headers=H).json()
    assert t == {"matched": True, "captures": {}}
    t = client.post("/api/automation/match-test", json={"match": "regex", "contains": "(?P<n>\\d+) people", "text": "12 people here"}, headers=H).json()
    assert t["matched"] and t["captures"]["n"] == "12" and t["captures"]["1"] == "12"
    assert "error" in client.post("/api/automation/match-test", json={"match": "regex", "contains": "(x", "text": "x"}, headers=H).json()
