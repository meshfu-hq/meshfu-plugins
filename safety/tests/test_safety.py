"""The Safety plugin: a missed check-in is told once, a duress code never shows on its owner's screen, a sweep tallies its
answers, geofences tell entering and leaving, drills are marked, the monthly drill, battery nudges, net control, the
ready-made cabin and vehicle rules in Automation, and who may do what."""
import json, time

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}
SAFETY = ["messages:send?rate=lora:60/h,hf:6/h,ip:240/h,other:60/h", "positions:read@all?precision=exact"]
AUTOMATION = ["positions:read@all?precision=exact", "messages:send?rate=lora:6/h,hf:3/h,ip:60/h,other:10/h", "alerts:raise", "metrics:read"]
ADMIN = {"name": "api", "role": "admin"}
ANN, BOB = {"name": "ann", "role": "viewer"}, {"name": "bob", "role": "viewer"}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c0:
        assert c0.put("/api/plugins/v2/automation", json={"enabled": True, "optional": AUTOMATION}, headers=H).json()["enabled"]
        assert c0.put("/api/plugins/v2/safety", json={"enabled": True, "optional": SAFETY}, headers=H).json()["enabled"]
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
        for _ in range(100):
            if (c.app.state.host.get(rid).status or {}).get("state") == "connected":
                break
            time.sleep(0.1)
        c.rid = rid
        c.s = c.app.state.phost.ctxs["safety"].safety
        c.s.pace = 0
        for node, name in (("!a1", "Ann radio"), ("!b1", "Bob radio")):
            heard(c, node, name=name)
        c.ann = c.post("/api/people", json={"name": "Ann", "nodes": [{"radio": rid, "node_id": "!a1"}]}, headers=H).json()
        c.bob = c.post("/api/people", json={"name": "Bob", "nodes": [{"radio": rid, "node_id": "!b1"}]}, headers=H).json()
        people = {p["name"]: p["id"] for p in c.get("/api/people", headers=H).json()}
        c.a, c.b = people["Ann"], people["Bob"]
        c.cid = c.post("/api/people", json={"name": "Cid"}, headers=H).json() and {p["name"]: p["id"] for p in c.get("/api/people", headers=H).json()}["Cid"]
        c.s.setup({"circles": [{"id": "home", "name": "Household", "members": [c.a, c.b, c.cid]}], "links": {"ann": c.a, "bob": c.b}}, ADMIN)
        c.s.people(fresh=True)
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


def to(c, node, part):
    return [t for p, _, t in tx(c) if p == node and part in t]


def test_missed_checkin_is_told_once_then_the_late_check_in(client):
    c, s = client, client.s
    heard(c, "!a1", lat=44.3, lon=-72.8)
    s._nodes = {}
    t = s.timer_add(ANN, {"due": time.time() + 3600, "what": "Going up the mountain", "where": "Camel's Hump", "grace_min": 15, "circle": "home"})
    s.tick(now=t["due"] + 10 * 60)                         # due, but within the grace time
    assert s._timer(t["id"])["state"] == "open"
    s.tick(now=t["due"] + 16 * 60)
    s.tick(now=t["due"] + 30 * 60)                         # a second look tells nobody again
    assert wait(lambda: to(c, "!b1", "has not checked in"))
    time.sleep(0.3)
    told = to(c, "!b1", "has not checked in")
    assert len(told) == 1 and "Ann has not checked in" in told[0] and "Going up the mountain" in told[0] and "44.30000,-72.80000" in told[0]
    assert not to(c, "!a1", "has not checked in")         # never to the person it is about
    assert [n["kind"] for n in s.notices(ADMIN)] == ["missed"]
    assert s._timer(t["id"])["state"] == "missed"
    assert s.checkin(ANN, t["id"]) == {"ok": True}
    assert wait(lambda: to(c, "!b1", "has checked in now"))
    assert s._timer(t["id"])["state"] == "done"
    with pytest.raises(Exception):
        s.checkin(ANN, t["id"])
    with pytest.raises(Exception):
        s.checkin(BOB, s.timer_add(ANN, {"due": time.time() + 600, "circle": "home"})["id"])     # someone else's


def test_ok_by_message_checks_in(client):
    c, s = client, client.s
    t = s.timer_add(ANN, {"due": time.time() + 3600, "circle": "home"})
    heard(c, "!a1", "OK back home", peer=True)
    assert wait(lambda: s._timer(t["id"])["state"] == "done")
    s.tick(now=t["due"] + 3600)
    time.sleep(0.2)
    assert not to(c, "!b1", "has not checked in")


def test_duress_never_shows_on_the_senders_screen(client):
    c, s = client, client.s
    s.set_profile(ANN, {"duress": "Blue heron", "duress_circle": "home"})
    with pytest.raises(Exception):
        s.set_profile(ANN, {"duress": "ok"})              # a word that answers sweeps can't be a code
    before = json.dumps(s.view(ANN)), json.dumps(s.bar(ANN))
    heard(c, "!a1", "all quiet, a blue heron flew by", peer=True)
    assert wait(lambda: to(c, "!b1", "URGENT"))
    assert "Ann may be in danger" in to(c, "!b1", "URGENT")[0]
    assert not to(c, "!a1", "URGENT")
    seen = json.dumps(s.view(ANN)) + json.dumps(s.bar(ANN))
    assert "URGENT" not in seen and '"kind": "duress"' not in seen
    assert json.dumps(s.bar(ANN)) == before[1]
    assert any(n["kind"] == "duress" for n in s.notices(ADMIN))
    assert any(n["kind"] == "duress" for n in s.notices(BOB))
    assert not any("duress" in json.dumps(a) for a in c.get("/api/audit", headers=H).json())
    # an administrator's own duress alert is hidden from that administrator too
    s.set_profile(ADMIN, {"duress": "red kite 77"})
    s.duress("api")
    assert not any(n["kind"] == "duress" and n["name"] == "api" for n in s.notices(ADMIN))


def test_duress_code_in_place_of_the_check_in_code(client):
    c, s = client, client.s
    s.set_profile(ANN, {"code": "4321", "duress": "9999", "ask_code": True})
    with pytest.raises(Exception):
        s.status(ANN, "ok", code="1111")                  # a wrong code is refused
    t = s.timer_add(ANN, {"due": time.time() + 3600, "circle": "home"})
    plain = s.status(ANN, "ok", code="4321")
    s._put("status", "a:ann:last", {})
    forced = s.status(ANN, "ok", code="9999")
    assert plain == forced                                # the same answer on the screen
    assert s._timer(t["id"])["state"] == "done"
    assert wait(lambda: to(c, "!b1", "URGENT"))
    assert len(to(c, "!b1", "I'm OK")) == 2
    assert "URGENT" not in json.dumps(s.view(ANN))
    # sent from the page: a message holding the code is its owner's
    s.set_profile(ANN, {"ask_code": False})
    s._duress_t = {}
    before = len(to(c, "!b1", "URGENT"))
    assert c.post("/api/radios/%s/messages" % c.rid, json={"text": "see you at 9999 main st", "peer": "!zz"}, headers=H).status_code == 200
    assert wait(lambda: len(to(c, "!b1", "URGENT")) == before + 1)


def test_sweep_tallies_answers(client):
    c, s = client, client.s
    sw = s.sweep_start(ADMIN, "home")
    assert wait(lambda: to(c, "!a1", "Are you OK?") and to(c, "!b1", "Are you OK?"))
    assert s._sweep(sw["id"])["tally"] == {"ok": 0, "help": 0, "pickup": 0, "none": 3}
    heard(c, "!a1", "ok", peer=True)
    heard(c, "!b1", "HELP twisted ankle", peer=True)
    assert wait(lambda: s._sweep(sw["id"])["tally"]["help"] == 1 and s._sweep(sw["id"])["tally"]["ok"] == 1)
    assert wait(lambda: to(c, "!a1", "Bob NEEDS HELP"))   # a call for help in an answer is told to the circle
    s.sweep_again(ADMIN, sw["id"])                        # Cid has no radio: nobody else is asked again
    s.sweep_mark(ADMIN, sw["id"], c.cid, "pickup")
    assert s._sweep(sw["id"])["tally"] == {"ok": 1, "help": 1, "pickup": 1, "none": 0}
    rows = s.sweep_csv(sw["id"]).splitlines()
    assert rows[1].startswith("Name,Answer") and any(r.startswith("Bob,Need help") for r in rows)
    with pytest.raises(Exception):
        s.sweep_start(ADMIN, "home")                      # one open sweep per circle
    s.sweep_close(ADMIN, sw["id"])
    assert s._sweep(sw["id"])["state"] == "closed"
    assert s.view(ANN)["sweeps"] and not s.view({"name": "zed", "role": "viewer"})["sweeps"]


def test_geofence_enter_and_leave(client, monkeypatch):
    c, s = client, client.s
    import sys
    monkeypatch.setattr(sys.modules[type(s).__module__], "FENCE_REST_S", 0)
    area = c.post("/api/safety/areas", json={"name": "Camp", "lat": 44.0, "lon": -72.0, "radius_m": 500}, headers=H).json()
    s.setup({"fences": [{"area": area["id"], "people": "home", "tell": "home", "when": "both"}]}, ADMIN)
    heard(c, "!a1", lat=44.1, lon=-72.0)                  # first position: only where she is
    heard(c, "!a1", lat=44.0005, lon=-72.0)
    assert wait(lambda: to(c, "!b1", "Ann entered Camp"))
    heard(c, "!a1", lat=44.0006, lon=-72.0)               # still inside: nothing
    heard(c, "!a1", lat=44.0046, lon=-72.0)               # just past the edge, inside the margin: nothing yet
    heard(c, "!a1", lat=44.02, lon=-72.0)
    assert wait(lambda: to(c, "!b1", "Ann left Camp"))
    time.sleep(0.2)
    assert len(to(c, "!b1", "entered Camp")) == 1 and len(to(c, "!b1", "left Camp")) == 1
    assert not to(c, "!a1", "Camp")
    assert [n["kind"] for n in s.notices(ADMIN)] == ["fence", "fence"]


def test_drills_are_marked(client):
    c, s = client, client.s
    sw = s.sweep_start(ADMIN, "home", drill=True)
    assert wait(lambda: to(c, "!a1", "DRILL: Are you OK?"))
    heard(c, "!a1", "HELP", peer=True)
    assert wait(lambda: to(c, "!b1", "DRILL: Ann NEEDS HELP"))
    s.sweep_close(ADMIN, sw["id"])
    s.status(BOB, "ok", drill=True)
    assert wait(lambda: to(c, "!a1", "DRILL: Bob: I'm OK"))
    t = s.timer_add(BOB, {"due": time.time() + 120, "circle": "home", "drill": True})
    s.tick(now=t["due"] + 3600)
    assert wait(lambda: to(c, "!a1", "DRILL: Bob has not checked in"))
    assert all(n["drill"] for n in s.notices(ADMIN))
    assert s.view(ADMIN)["board"]["c:%d" % c.b]["drill"] is True
    # a duress code is never a drill
    s.set_profile(ANN, {"duress": "blue heron"})
    s.status(ANN, "ok", drill=True, code="blue heron")
    assert wait(lambda: to(c, "!b1", "URGENT"))
    assert not any(t.startswith("DRILL") and "URGENT" in t for _, _, t in tx(c))


def test_monthly_practice(client):
    c, s = client, client.s
    s.setup({"practice": {"on": True, "day": 3, "time": "19:00", "circle": "home"}}, ADMIN)
    from datetime import datetime
    at = datetime.now().replace(day=3, hour=19, minute=0, second=0, microsecond=0).timestamp()
    s.tick(now=at - 60)
    assert not s._rows("sweeps")
    s.tick(now=at + 30)
    s.tick(now=at + 90)
    sweeps = s._rows("sweeps")
    assert len(sweeps) == 1 and sweeps[0]["drill"] and sweeps[0]["practice"]
    assert wait(lambda: to(c, "!a1", "DRILL: Monthly practice"))
    assert s.next_practice() > at


def test_battery_nudges(client):
    c, s = client, client.s
    heard(c, "!a1", battery=15)
    time.sleep(0.2)
    assert not s.notices(ADMIN)                          # off until switched on
    s.setup({"nudge": {"on": True, "below": 20, "self": True, "circle": "home"}}, ADMIN)
    heard(c, "!a1", battery=50)
    heard(c, "!a1", battery=15)
    assert wait(lambda: to(c, "!a1", "Your radio is at 15%") and to(c, "!b1", "Ann's radio is at 15%"))
    heard(c, "!a1", battery=14)
    heard(c, "!a1", battery=35)
    heard(c, "!a1", battery=10)
    assert wait(lambda: len(to(c, "!a1", "Your radio is at")) == 2)
    assert [n["kind"] for n in s.notices(ADMIN)] == ["battery", "battery"]


def test_help_by_message_only_when_switched_on(client):
    c, s = client, client.s
    heard(c, "!a1", "help", peer=True)
    time.sleep(0.3)
    assert not to(c, "!b1", "NEEDS HELP")
    heard(c, "!a1", "help me find the shed key, it is somewhere in the house", peer=True)
    s.setup({"help_words": True}, ADMIN)
    heard(c, "!a1", "help me find the shed key, it is somewhere in the house", peer=True)
    time.sleep(0.3)
    assert not to(c, "!b1", "NEEDS HELP")                # a long message is talk, not a call for help
    heard(c, "!a1", "SOS", peer=True)
    assert wait(lambda: to(c, "!b1", "Ann NEEDS HELP"))


def test_net_control(client):
    c, s = client, client.s
    n = s.net_open(ADMIN, {"name": "Tuesday net", "radio": c.rid, "channel": 0, "auto": True, "circle": "home"})
    heard(c, "!b1", "checking in, nothing to report", channel=0, name="Bob radio")
    heard(c, "!b1", "also, the road is open", channel=0, name="Bob radio")
    assert wait(lambda: len(s._net(n["id"])["log"]) == 1)
    s.net_log(ADMIN, n["id"], {"station": "KC1ABC", "name": "Ann", "remarks": "by voice", "traffic": True})
    log = s._net(n["id"])["log"]
    assert [e["station"] for e in log] == ["Bob radio", "KC1ABC"] and log[1]["traffic"]
    s.net_unlog(ADMIN, n["id"], 2)
    s.net_close(ADMIN, n["id"])
    rows = s.net_csv(n["id"]).splitlines()
    assert rows[1].startswith("#,Date,Time,Station") and len(rows) == 3
    with pytest.raises(Exception):
        s.net_log(ADMIN, n["id"], {"station": "late"})


def test_cabin_and_vehicle_watch(client):
    c, s = client, client.s
    heard(c, "!v1", name="Truck", lat=44.2, lon=-72.5)
    s._nodes = {}
    assert s.watch(ADMIN, {"kind": "vehicle", "radio": c.rid, "node": "!v1", "name": "Truck"}) == {"rules": 1}
    assert s.watch(ADMIN, {"kind": "freezer", "radio": c.rid, "node": "!a1", "value": -10})["rules"] == 1
    assert s.watch(ADMIN, {"kind": "door", "radio": c.rid, "node": "!b1"})["rules"] == 1
    auto = c.app.state.phost.ctxs["automation"].automation
    conf = auto.conf()
    assert [a["name"] for a in conf["areas"]] == ["Truck parked"]
    assert [r["when"]["type"] for r in conf["rules"]] == ["leave", "reading", "message"]
    assert conf["rules"][0]["when"]["node"] == "!v1"
    heard(c, "!v1", lat=44.3, lon=-72.5)                  # the truck moved
    assert wait(lambda: any("Truck has moved" in (a.get("text") or "") for a in c.get("/api/upkeep/alerts", headers=H).json()))
    with pytest.raises(Exception):
        s.watch(ADMIN, {"kind": "vehicle", "radio": c.rid, "node": "!b1"})     # no position: where is it parked?


def test_who_may_do_what(client):
    c = client
    c.post("/api/accounts", json={"name": "vic", "role": "viewer", "password": "viewer pass"}, headers=H)
    assert c.post("/api/login", json={"name": "vic", "password": "viewer pass"}).status_code == 200
    assert c.get("/api/safety").status_code == 200
    assert c.post("/api/safety/sweeps", json={"circle": "home"}).status_code == 403
    assert c.put("/api/safety/setup", json={"help_words": True}).status_code == 403
    v = c.get("/api/safety").json()
    assert "setup" not in v and "nets" not in v and v["circles"][0]["members"] == []     # not in the circle: its name only
    assert c.post("/api/safety/status", json={"state": "ok", "circle": "home"}).json()["circle"] == "Household"
    assert c.put("/api/safety/me", json={"duress": "green apple"}).json()["has_duress"] is True
