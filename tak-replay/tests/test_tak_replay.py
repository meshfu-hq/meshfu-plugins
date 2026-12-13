"""TAK record and replay: what stand-in TAK devices report is kept only while recording is on and only of the kinds
chosen, thinned, within the day and size limits; who may read what; erasing; the GPX and KML files; and the shapes of
one moment for the map. The devices here are stand-ins: plain connections on this machine sending the events a TAK
app sends. No real TAK app was connected."""
import itertools, os, socket, time as T
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from xml.sax.saxutils import escape

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}
P = "/api/tak-replay"
T0 = 1_800_000_000.0                                  # where the stand-in clock starts
GPX, KML = {"g": "http://www.topografix.com/GPX/1/1"}, {"k": "http://www.opengis.net/kml/2.2"}
EMPTY = {"type": "FeatureCollection", "features": []}


# ---- stand-in TAK devices (the events an ATAK sends, as in MeshFu's own tests of its TAK server)
def sa(uid, callsign, lat=44.5, lon=-72.5, team="Cyan"):
    """A device's own position report."""
    return ('<?xml version="1.0" encoding="UTF-8"?><event version="2.0" uid="%s" type="a-f-G-U-C" how="m-g" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2099-01-01T00:00:00Z">'
            '<point lat="%s" lon="%s" hae="400" ce="5" le="5"/><detail><takv os="34" version="5.2.0.6 (abc).1719" device="STAND-IN" platform="ATAK-CIV"/>'
            '<contact endpoint="*:-1:stcp" callsign="%s"/><uid Droid="%s"/><__group role="Team Member" name="%s"/><status battery="87"/><track course="12.5" speed="1.2"/></detail></event>'
            % (uid, lat, lon, escape(callsign), escape(callsign), team)).encode()


def chat(sender_uid, sender, words, to_uid=None, to=None, mid="m1"):
    """A chat line: to everyone ("All Chat Rooms") or, with to, to one contact."""
    room, rid = (to, to_uid) if to else ("All Chat Rooms", "All Chat Rooms")
    dest = '<marti><dest callsign="%s"/></marti>' % to if to else ""
    return ('<?xml version="1.0" encoding="UTF-8"?><event version="2.0" uid="GeoChat.%s.%s.%s" type="b-t-f" how="h-g-i-g-o" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2099-01-01T00:00:00Z">'
            '<point lat="44.5" lon="-72.5" hae="400" ce="5" le="5"/><detail><__chat parent="RootContactGroup" groupOwner="false" messageId="%s" chatroom="%s" id="%s" senderCallsign="%s">'
            '<chatgrp uid0="%s" uid1="%s" id="%s"/></__chat><link uid="%s" type="a-f-G-U-C" relation="p-p"/><remarks source="BAO.F.ATAK.%s" to="%s" time="2026-01-01T00:00:00Z">%s</remarks>%s</detail></event>'
            % (sender_uid, rid, mid, mid, room, rid, sender, sender_uid, rid, rid, sender_uid, sender_uid, rid, words, dest)).encode()


def marker(uid, name, lat=44.52, lon=-72.52, remarks="", stamp="2026-01-01T00:00:00Z"):
    """Something a device put on the map for everyone."""
    return ('<event version="2.0" uid="%s" type="a-h-G" how="h-g-i-g-o" time="%s" start="%s" stale="2099-01-01T00:00:00Z"><point lat="%s" lon="%s" hae="400" ce="5" le="5"/>'
            '<detail><contact callsign="%s"/><remarks>%s</remarks></detail></event>' % (uid, stamp, stamp, lat, lon, name, remarks)).encode()


def alert(uid, kind="b-a-o-tbl", cancel=False):
    return ('<event version="2.0" uid="%s-9-1-1" type="%s" how="m-g" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2099-01-01T00:00:00Z">'
            '<point lat="44.5" lon="-72.5" hae="400" ce="5" le="5"/><detail><link uid="%s" type="a-f-G-U-C" relation="p-p"/><contact callsign="Alert"/>'
            '<emergency %s>Alpha</emergency></detail></event>' % (uid, "b-a-o-can" if cancel else kind, uid, 'cancel="true"' if cancel else 'type="911 Alert"')).encode()


class Device:
    def __init__(self, port):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)

    def send(self, xml):
        self.s.sendall(xml)

    def close(self):
        self.s.close()


class Clock:
    """The time the record is written with, set by the test."""
    def __init__(self):
        self.t = T0

    def __call__(self):
        return self.t


def wait(cond, seconds=10):
    end = T.time() + seconds
    while T.time() < end:
        if cond():
            return True
        T.sleep(0.02)
    return bool(cond())


@pytest.fixture
def server(tmp_path):
    """A MeshFu that lets TAK devices connect (on a port the system chose), with the plugin enabled. Recording is as
    a fresh install has it: off."""
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        c.put("/api/plugins/takdevices", json={"enabled": True}, headers=H)
        assert "Listening" in c.put("/api/tak", json={"files": {"on": False}, "serve": {"on": True, "port": port}}, headers=H).json()["note"]["serve"]
        assert c.put("/api/plugins/v2/tak-replay", json={"enabled": True, "optional": ["map:draw"]}, headers=H).json()["enabled"]
        c.port, c.rec, c.clock = port, c.app.state.phost.ctxs["tak-replay"].rec, Clock()
        c.rec.now = c.clock
        c.rec.limits_every = 10 ** 9                  # the limits are applied when a test says so (the stand-in clock jumps days)
        c.post("/api/accounts", json={"name": "vic", "role": "viewer", "password": "viewer pass"}, headers=H)
        c.post("/api/accounts", json={"name": "olive", "role": "operator", "password": "operator pass"}, headers=H)
        yield c
        c.put("/api/tak", json={"serve": {"on": False}}, headers=H)


def signed_in(c, name, password):
    """A second browser on the same running server."""
    b = TestClient(c.app)
    assert b.post("/api/login", json={"name": name, "password": password}).status_code == 200
    return b


def tell(c, dev, *events, more=0):
    """A stand-in device sends events meant for everyone; returns once the plugin has been told of each."""
    want = c.rec.count["heard"] + len(events) + more
    dev.send(b"".join(events))
    assert wait(lambda: c.rec.count["heard"] >= want), "the plugin was not told of what the device sent"


def leave(c, dev):
    want = c.rec.count["heard"] + 1
    dev.close()
    assert wait(lambda: c.rec.count["heard"] >= want), "the plugin was not told that the device left"


def record(c, **settings):
    r = c.put(P, json=dict({"on": True}, **settings), headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def points_of(c, uid=None, t0=T0 - 1, t1=T0 + 10 ** 7):
    """The points kept, read back from the GPX file: [(uid from the track's description, t, lat, lon)]."""
    r = c.get(P + "/export.gpx", params={"from": t0, "to": t1, **({"uid": uid} if uid else {})}, headers=H)
    assert r.status_code == 200, r.text
    out = []
    for trk in ET.fromstring(r.content).findall("g:trk", GPX):
        for pt in trk.findall("g:trkseg/g:trkpt", GPX):
            when = datetime.strptime(pt.find("g:time", GPX).text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc).timestamp()
            out.append((trk.find("g:desc", GPX).text.split("TAK uid ")[1], round(when - T0, 3), float(pt.get("lat")), float(pt.get("lon"))))
    return out


def events_of(c, **q):
    r = c.get(P + "/events", params=dict({"from": T0 - 1, "to": T0 + 10 ** 7}, **q), headers=H)
    assert r.status_code == 200, r.text
    return sorted(r.json()["events"], key=lambda e: (e["t"], e["id"]))


# ---- recording
def test_nothing_is_recorded_while_recording_is_off(server):
    c = server
    v = c.get(P, headers=H).json()
    assert v["conf"] == {"on": False, "share": False, "days": 7, "max_mb": 200, "kinds": {"positions": True, "chat": False, "alerts": True, "events": False}}
    a = Device(c.port)
    tell(c, a, sa("ANDROID-a", "Alpha"), chat("ANDROID-a", "Alpha", "hello all"), alert("ANDROID-a"), marker("mk1", "Bridge out"))
    leave(c, a)
    v = c.get(P, headers=H).json()
    assert v["count"] == {"devices": 0, "points": 0, "events": 0} and v["span"] is None
    assert c.get(P + "/devices", headers=H).json() == {"devices": []} and events_of(c) == [] and points_of(c) == []
    assert c.rec.count["kept"] == 0 and c.rec._pending == [] and not c.rec._last and not c.rec._names      # nothing waits in memory either
    assert [l["id"] for l in c.get("/api/layers", headers=H).json()["layers"] if l["id"].startswith("tak-replay")] == []
    # the settings are checked: nothing odd is saved
    for bad in ({"on": "yes"}, {"days": 0}, {"days": 91}, {"days": "7"}, {"days": 7.5}, {"max_mb": 0}, {"max_mb": 10001}, {"kinds": {"positions": "yes"}}, {"kinds": {"voice": True}}, {"kinds": []}, {"share": 1}):
        assert c.put(P, json=bad, headers=H).status_code == 400, bad
    assert c.put(P, json={"max_mb": 0}, headers=H).json()["detail"] == "The maximum record size is a whole number of megabytes from 1 to 10000."
    assert c.get(P, headers=H).json()["conf"] == v["conf"]
    # enabling recording keeps positions and alerts; chat and other events stay off until chosen
    v = record(c)
    assert v["conf"]["on"] and v["conf"]["kinds"] == {"positions": True, "chat": False, "alerts": True, "events": False}
    b = Device(c.port)
    tell(c, b, sa("ANDROID-b", "Bravo"))

    def written():
        with c.rec._mu:
            return c.rec.ctx.db().execute("SELECT COUNT(*) FROM points").fetchone()[0]
    assert c.rec._task is not None and wait(lambda: written() == 1)                  # its timer writes what waits, with nobody reading
    assert c.get(P, headers=H).json()["count"] == {"devices": 1, "points": 1, "events": 0}
    # and disabling it again stops at once
    record(c, on=False)
    c.clock.t += 600
    tell(c, b, sa("ANDROID-b", "Bravo", lat=44.6))
    assert c.get(P, headers=H).json()["count"]["points"] == 1
    b.close()


def test_reports_are_thinned(server):
    """A report is kept when the device moved about 10 m, or 60 seconds after the last one kept."""
    c = server
    record(c)
    a = Device(c.port)
    step = 0.00001                                    # of latitude: about 1.1 m
    for after, lat, kept in ((0, 44.5, 1),            # the first report
                             (10, 44.5, 1),           # standing still
                             (20, 44.5 + 4 * step, 1),          # 4 m away
                             (30, 44.5 + 15 * step, 2),         # 17 m from the last one kept
                             (40, 44.5 + 20 * step, 2),         # 6 m on from that one
                             (89, 44.5 + 20 * step, 2),         # 59 seconds after the last one kept
                             (91, 44.5 + 20 * step, 3),         # 61 seconds after it
                             (100, 44.5 + 20 * step, 3)):
        c.clock.t = T0 + after
        tell(c, a, sa("ANDROID-a", "Alpha", lat=lat))
        assert c.get(P, headers=H).json()["count"]["points"] == kept, (after, lat)
    assert [(p[1], round(p[2], 5)) for p in points_of(c)] == [(0.0, 44.5), (30.0, 44.50015), (91.0, 44.5002)]
    assert c.rec.count["thinned"] == 5
    # a second device is thinned by itself; one that says no place (0, 0) has no point to keep
    b, n = Device(c.port), Device(c.port)
    tell(c, b, sa("ANDROID-b", "Bravo", lat=44.5))
    tell(c, n, sa("ANDROID-n", "Nowhere", lat=0, lon=0))
    d = {x["name"]: x for x in c.get(P + "/devices", headers=H).json()["devices"]}
    assert set(d) == {"Alpha", "Bravo"} and d["Alpha"]["points"] == 3 and d["Bravo"]["points"] == 1 and d["Alpha"]["team"] == "Cyan"
    assert (d["Alpha"]["first"], d["Alpha"]["last"]) == (T0, T0 + 91)
    # after it left and came back, its first report is kept though it stands where it stood
    leave(c, a)
    a = Device(c.port)
    tell(c, a, sa("ANDROID-a", "Alpha", lat=44.5 + 20 * step))
    assert c.get(P, headers=H).json()["count"]["points"] == 5
    for d in (a, b, n):
        d.close()


def test_each_switch_stops_its_kind(server):
    c = server
    said = lambda uid, name, n: (sa(uid, name), chat(uid, name, "line %d" % n, mid="c%d" % n), alert(uid), alert(uid), alert(uid, cancel=True), marker("mk-%d" % n, "Marker %d" % n))
    for n, kinds in enumerate(({"positions": True, "chat": False, "alerts": True, "events": False}, {"positions": False, "chat": True, "alerts": False, "events": True},
                               {"positions": False, "chat": False, "alerts": False, "events": False}, {"positions": True, "chat": True, "alerts": True, "events": True})):
        record(c, kinds=kinds)
        uid, name = "ANDROID-%d" % n, "Unit %d" % n
        d = Device(c.port)
        c.clock.t = T0 + 1000 * n
        tell(c, d, *said(uid, name, n))
        leave(c, d)
        want = (["alert", "cancel"] if kinds["alerts"] else []) + (["chat"] if kinds["chat"] else []) + (["event"] if kinds["events"] else []) + (["gone"] if kinds["positions"] else [])
        assert sorted(e["kind"] for e in events_of(c, uid=uid)) == want, kinds          # an alert repeated while it is on is kept once
        assert len(points_of(c, uid=uid)) == (1 if kinds["positions"] else 0), kinds
    # what each kind holds
    ev = {e["kind"]: e for e in events_of(c, uid="ANDROID-3")}
    assert ev["chat"]["words"] == "line 3" and ev["chat"]["name"] == "Unit 3" and ev["alert"]["words"] == "911 Alert" and ev["cancel"]["ref"] == ev["alert"]["ref"] == "ANDROID-3-9-1-1"
    assert (ev["event"]["type"], ev["event"]["ref"], ev["event"]["words"], ev["event"]["lat"], ev["event"]["lon"]) == ("a-h-G", "mk-3", "Marker 3", 44.52, -72.52) and ev["event"]["xml"] is True
    full = c.get(P + "/events/%d" % ev["event"]["id"], headers=H).json()
    assert ET.fromstring(full["xml"]).get("uid") == "mk-3" and "Marker 3" in full["xml"]
    assert c.get(P + "/events/999999", headers=H).status_code == 404
    assert [e["kind"] for e in events_of(c, kind="chat")] == ["chat", "chat"] and c.get(P + "/events", params={"from": T0, "to": T0 + 1, "kind": "voice"}, headers=H).status_code == 400
    # the same marker sent again within a minute is kept once; changed, or a minute later, it is kept again
    d = Device(c.port)
    c.clock.t = T0 + 5000
    tell(c, d, sa("ANDROID-9", "Unit 9"), marker("mk-9", "Tree down", stamp="2026-01-01T00:00:00Z"), marker("mk-9", "Tree down", stamp="2026-01-01T00:00:20Z"), marker("mk-9", "Tree down, cleared"))
    c.clock.t += 61
    tell(c, d, marker("mk-9", "Tree down, cleared"))
    assert [e["words"] for e in events_of(c, uid="ANDROID-9", kind="event")] == ["Tree down", "Tree down, cleared", "Tree down, cleared"]
    # what devices send each other privately never reaches the plugin: it is not in the record
    e = Device(c.port)
    tell(c, e, sa("ANDROID-8", "Unit 8"))
    d.send(chat("ANDROID-9", "Unit 9", "private words", "ANDROID-8", "Unit 8", mid="p1"))
    tell(c, d, chat("ANDROID-9", "Unit 9", "public words", mid="p2"))
    words = [x["words"] for x in events_of(c, kind="chat")]
    assert "public words" in words and "private words" not in words
    with c.rec._mu:
        assert not c.rec.ctx.db().execute("SELECT 1 FROM events WHERE words LIKE '%private%' OR xml LIKE '%private%'").fetchone()
    d.close(); e.close()


def test_the_day_limit_and_the_size_limit_drop_the_oldest(server):
    c = server
    record(c, kinds={"events": True, "chat": True})
    a = Device(c.port)
    for day in range(10):                             # one report and one line a day, for ten days
        c.clock.t = T0 + day * 86400
        tell(c, a, sa("ANDROID-a", "Alpha", lat=44.5 + day * 0.001), chat("ANDROID-a", "Alpha", "day %d" % day, mid="d%d" % day))
    assert c.get(P, headers=H).json()["count"] == {"devices": 1, "points": 10, "events": 10}
    c.clock.t = T0 + 9 * 86400 + 60                   # seven days are kept: days 3 to 9
    c.rec.tick(False)
    assert c.get(P, headers=H).json()["count"]["points"] == 10
    c.rec.tick(True)                                  # the timer's turn that applies the limits (once a minute)
    assert c.rec.count["kept"] == 20
    assert [p[1] for p in points_of(c)] == [d * 86400.0 for d in range(3, 10)] and [e["words"] for e in events_of(c)] == ["day %d" % d for d in range(3, 10)]
    v = record(c, days=2)                             # a shorter time takes effect at once
    assert any("days kept: 2; maximum size: 200 MB;" in x["detail"] for x in c.get("/api/audit", headers=H).json() if x["detail"].startswith("TAK recording settings changed"))
    assert v["count"] == {"devices": 1, "points": 2, "events": 2} and v["span"] == {"from": T0 + 8 * 86400, "to": T0 + 9 * 86400}
    assert c.get(P + "/devices", headers=H).json()["devices"][0]["first"] == T0 + 8 * 86400
    # where no timer applied the limits lately (MeshFu started dark), they are applied before anything is read
    c.clock.t = T0 + 10 * 86400 + 60
    c.rec.limits_every = 0
    assert [p[1] for p in points_of(c)] == [9 * 86400.0] and [e["words"] for e in events_of(c)] == ["day 9"]
    c.rec.limits_every = 10 ** 9
    c.clock.t = T0 + 9 * 86400 + 60
    # the size: 260 markers of about 9 KB each are more than 1 MB; the oldest go until the record fits
    ticks = itertools.count(1)
    c.rec.now = lambda: c.clock.t + next(ticks)
    tell(c, a, *[marker("big-%03d" % i, "Marker %03d" % i, remarks="x" * 9000) for i in range(260)])
    c.rec.now = lambda: c.clock.t + 1000
    v = c.get(P, headers=H).json()
    assert v["count"]["events"] == 261 and v["size"]["bytes"] > 2 * 1024 * 1024
    v = record(c, max_mb=1)
    kept = [e["words"] for e in events_of(c, kind="event")]
    assert v["size"]["bytes"] <= 1024 * 1024 and v["size"]["max"] == 1024 * 1024 and 20 < len(kept) < 130
    assert kept == ["Marker %03d" % i for i in range(260 - len(kept), 260)]          # the newest are the ones still there
    assert events_of(c, kind="chat") == [] and points_of(c) == []                    # older than every marker kept: gone first
    assert c.get(P + "/devices", headers=H).json()["devices"][0]["points"] == 0
    a.close()


# ---- who may read what, and erasing
def scene(c):
    """Alpha walks north for 90 seconds and says a line, raises an alert and marks a bridge; Bravo joins at 200
    seconds; Alpha leaves at 300 seconds, comes back at 2000 seconds elsewhere and moves on."""
    record(c, kinds={"positions": True, "chat": True, "alerts": True, "events": True})
    a, b = Device(c.port), Device(c.port)
    for i in range(4):
        c.clock.t = T0 + 30 * i
        tell(c, a, sa("ANDROID-a", "Alpha", lat=44.5 + 0.0005 * i))
    c.clock.t = T0 + 70
    tell(c, a, chat("ANDROID-a", "Alpha", "at the bridge", mid="s1"))
    c.clock.t = T0 + 100
    tell(c, a, alert("ANDROID-a"), marker("mk-bridge", "Bridge out"))
    for i in range(2):
        c.clock.t = T0 + 200 + 30 * i
        tell(c, b, sa("ANDROID-b", "Bravo <&> Co", lat=44.6, lon=-72.6 - 0.0005 * i, team="Red"))
    c.clock.t = T0 + 300
    leave(c, a)
    a = Device(c.port)
    for i in range(2):
        c.clock.t = T0 + 2000 + 30 * i
        tell(c, a, sa("ANDROID-a", "Alpha", lat=44.7 + 0.0005 * i))
    c.clock.t = T0 + 3000
    return a, b


def test_who_may_read_what(server):
    c = server
    a, b = scene(c)
    vic, olive = signed_in(c, "vic", "viewer pass"), signed_in(c, "olive", "operator pass")
    span = {"from": T0, "to": T0 + 3000}
    # a viewer: which devices were recorded and the time the record spans, nothing of where or what
    v = vic.get(P).json()
    assert v["span"] == {"from": T0, "to": T0 + 2030} and v["count"]["devices"] == 2
    devs = vic.get(P + "/devices").json()["devices"]
    assert [(d["name"], d["team"], d["first"], d["last"], d["points"]) for d in devs] == [("Alpha", "Cyan", T0, T0 + 2030, 6), ("Bravo <&> Co", "Red", T0 + 200, T0 + 230, 2)]
    assert not any(k in d for d in devs for k in ("lat", "lon", "words"))
    for path, q in (("/events", span), ("/events/1", {}), ("/moment", dict(span, at=T0 + 60)), ("/export", span), ("/export.gpx", span), ("/export.kml", span)):
        assert vic.get(P + path, params=q).status_code == 403, path
    assert vic.put(P, json={"on": False}).status_code == 403 and vic.post(P + "/erase", json={"all": True}).status_code == 403
    assert vic.put(P + "/shared", json=dict(span, at=T0 + 60)).status_code == 403 and vic.delete(P + "/shared").status_code == 403
    assert vic.get("/api/layers/tak-replay.shared/shapes").status_code == 404        # no layer of MeshFu's list shows positions by default
    # an operator: positions, events and chat lines; not the settings, not erasing
    ev = olive.get(P + "/events", params=span).json()["events"]
    assert [(e["kind"], e["name"], e["words"]) for e in reversed(ev)] == [("chat", "Alpha", "at the bridge"), ("alert", "Alpha", "911 Alert"), ("event", "Alpha", "Bridge out"), ("gone", "Alpha", "")]
    assert olive.get(P + "/moment", params=dict(span, at=T0 + 60)).status_code == 200 and olive.get(P + "/export.gpx", params=span).status_code == 200 and olive.get(P + "/export.kml", params=span).status_code == 200
    assert olive.put(P, json={"on": False}).status_code == 403 and olive.post(P + "/erase", json={"all": True}).status_code == 403
    assert olive.put(P + "/shared", json=dict(span, at=T0 + 60)).status_code == 409   # the shared layer is not enabled
    # nobody without a sign-in
    assert TestClient(c.app).get(P).status_code == 401 and TestClient(c.app).get(P + "/devices").status_code == 401
    # what is asked for is checked
    for q in ({"from": T0 + 10, "to": T0}, {"from": "x", "to": T0}, {"from": "nan", "to": T0}, {"to": T0}):
        assert c.get(P + "/events", params=q, headers=H).status_code in (400, 422), q
    assert c.get(P + "/moment", params=dict(span, at="inf"), headers=H).status_code == 400
    assert c.get(P + "/export.gpx", params=dict(span, uid=["u%d" % i for i in range(201)]), headers=H).status_code == 400
    a.close(); b.close()


def on_disk(c):
    """Every byte the plugin keeps: its database and the files beside it."""
    folder = c.rec.ctx.data_dir
    return b"".join(open(os.path.join(folder, name), "rb").read() for name in sorted(os.listdir(folder)))


def test_erasing_a_time_span_or_everything_is_for_administrators_and_audited(server):
    c = server
    a, b = scene(c)
    assert c.get(P, headers=H).json()["count"]["events"] == 4 and b"at the bridge" in on_disk(c) and b"Bravo &lt;&amp;&gt; Co" not in on_disk(c) and b"Bravo <&> Co" in on_disk(c)
    assert c.post(P + "/erase", json={}, headers=H).status_code == 400 and c.post(P + "/erase", json={"from": T0 + 50, "to": T0}, headers=H).status_code == 400
    out = c.post(P + "/erase", json={"from": T0 + 25, "to": T0 + 100}, headers=H).json()      # three of Alpha's points, its line, alert and marker
    assert out["erased"] == {"points": 3, "events": 3} and out["view"]["count"] == {"devices": 2, "points": 5, "events": 1}
    assert b"at the bridge" not in on_disk(c) and b"Bridge out" not in on_disk(c) and b"Bravo <&> Co" in on_disk(c)      # overwritten in the files, not only unlinked
    assert [p[1] for p in points_of(c, uid="ANDROID-a")] == [0.0, 2000.0, 2030.0] and [e["kind"] for e in events_of(c)] == ["gone"]
    audit = c.get("/api/audit", headers=H).json()
    line = next(x for x in audit if "TAK record erased" in x["detail"])
    assert "tak-replay" in line["who"] and "2027-01-15T08:00:25.000Z to 2027-01-15T08:01:40.000Z (points: 3, events: 3)" in line["detail"]
    out = c.post(P + "/erase", json={"all": True}, headers=H).json()
    assert out["erased"] == {"points": 5, "events": 1} and out["view"]["count"] == {"devices": 0, "points": 0, "events": 0} and out["view"]["span"] is None
    assert c.get(P + "/devices", headers=H).json() == {"devices": []} and events_of(c) == [] and points_of(c) == []
    assert any("TAK record erased: everything (points: 5, events: 1)" in x["detail"] for x in c.get("/api/audit", headers=H).json())
    with c.rec._mu:                                   # nothing of it is left in the database file's tables, or in memory
        db = c.rec.ctx.db()
        assert [db.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0] for t in ("points", "events", "devices")] == [0, 0, 0]
    assert not c.rec._last and not c.rec._names and not c.rec._spans and c.rec._pending == []
    assert b"Bravo <&> Co" not in on_disk(c) and b"ANDROID-" not in on_disk(c)
    # recording goes on: a device still standing where it stood is kept anew
    tell(c, b, sa("ANDROID-b", "Bravo <&> Co", lat=44.6, lon=-72.6005, team="Red"))
    assert c.get(P, headers=H).json()["count"] == {"devices": 1, "points": 1, "events": 0}
    a.close(); b.close()


# ---- the files
def test_gpx_and_kml_hold_the_points_kept(server):
    c = server
    a, b = scene(c)
    span = {"from": T0, "to": T0 + 3000}
    r = c.get(P + "/export.gpx", params=span, headers=H)
    assert r.headers["content-type"].startswith("application/gpx+xml") and r.headers["content-disposition"] == 'attachment; filename="tak-record-20270115-0800Z-to-20270115-0850Z.gpx"'
    root = ET.fromstring(r.content)                   # well-formed, or this raises
    assert root.tag == "{%s}gpx" % GPX["g"] and root.get("version") == "1.1"
    trks = root.findall("g:trk", GPX)
    assert [t.find("g:name", GPX).text for t in trks] == ["Alpha", "Bravo <&> Co"]                       # one track for each device
    segs = [[(float(p.get("lat")), float(p.get("lon")), p.find("g:time", GPX).text, p.find("g:ele", GPX).text) for p in s.findall("g:trkpt", GPX)] for s in trks[0].findall("g:trkseg", GPX)]
    assert [[(round(la, 4), lo) for la, lo, _t, _e in s] for s in segs] == [[(44.5, -72.5), (44.5005, -72.5), (44.501, -72.5), (44.5015, -72.5)], [(44.7, -72.5), (44.7005, -72.5)]]      # a new segment after it was away
    assert [p[2] for p in segs[0]] == ["2027-01-15T08:00:00.000Z", "2027-01-15T08:00:30.000Z", "2027-01-15T08:01:00.000Z", "2027-01-15T08:01:30.000Z"] and segs[0][0][3] == "400.0"
    assert [(float(p.get("lat")), float(p.get("lon"))) for p in trks[1].findall("g:trkseg/g:trkpt", GPX)] == [(44.6, -72.6), (44.6, -72.6005)]
    # a chosen span and chosen devices
    assert [(p[0], p[1]) for p in points_of(c, t0=T0 + 50, t1=T0 + 210)] == [("ANDROID-a", 60.0), ("ANDROID-a", 90.0), ("ANDROID-b", 200.0)]
    assert {p[0] for p in points_of(c, uid="ANDROID-b")} == {"ANDROID-b"} and points_of(c, uid="ANDROID-z") == []
    # KML: the trails, and the events as placemarks
    r = c.get(P + "/export.kml", params=span, headers=H)
    assert r.headers["content-type"].startswith("application/vnd.google-earth.kml+xml") and r.headers["content-disposition"].endswith('.kml"')
    doc = ET.fromstring(r.content).find("k:Document", KML)
    trails, events = doc.findall("k:Folder", KML)
    assert [f.find("k:name", KML).text for f in (trails, events)] == ["Trails", "Events"]
    marks = {p.find("k:name", KML).text: p for p in trails.findall("k:Placemark", KML)}
    assert sorted(marks) == ["Alpha", "Bravo <&> Co"]
    coords = lambda el: [tuple(round(float(x), 4) for x in pair.split(",")) for pair in el.find("k:coordinates", KML).text.split()]
    lines = marks["Alpha"].findall("k:MultiGeometry/k:LineString", KML)
    assert [coords(l) for l in lines] == [[(-72.5, 44.5), (-72.5, 44.5005), (-72.5, 44.501), (-72.5, 44.5015)], [(-72.5, 44.7), (-72.5, 44.7005)]]
    assert coords(marks["Bravo <&> Co"].find("k:LineString", KML)) == [(-72.6, 44.6), (-72.6005, 44.6)]
    assert marks["Alpha"].find("k:TimeSpan/k:begin", KML).text == "2027-01-15T08:00:00.000Z" and marks["Alpha"].find("k:TimeSpan/k:end", KML).text == "2027-01-15T08:33:50.000Z"
    assert marks["Bravo <&> Co"].find("k:Style/k:LineStyle/k:color", KML).text == "ff2626dc"                # team Red, as KML writes a color
    ev = [(p.find("k:name", KML).text, p.find("k:description", KML).text or "", p.find("k:TimeStamp/k:when", KML).text, coords(p.find("k:Point", KML)) if p.find("k:Point", KML) is not None else None)
          for p in events.findall("k:Placemark", KML)]
    assert ev == [("Chat: Alpha", "at the bridge", "2027-01-15T08:01:10.000Z", [(-72.5, 44.501)]),          # where Alpha was when it said so
                  ("Alert: Alpha", "911 Alert", "2027-01-15T08:01:40.000Z", [(-72.5, 44.5015)]),
                  ("Event: Bridge out", "From Alpha · Type a-h-G · TAK uid mk-bridge", "2027-01-15T08:01:40.000Z", [(-72.52, 44.52)]),      # the marker's own place
                  ("Left the server: Alpha", "", "2027-01-15T08:05:00.000Z", [(-72.5, 44.5015)])]
    only_b = ET.fromstring(c.get(P + "/export.kml", params=dict(span, uid="ANDROID-b"), headers=H).content).find("k:Document", KML).findall("k:Folder", KML)
    assert len(only_b[0].findall("k:Placemark", KML)) == 1 and only_b[1].findall("k:Placemark", KML) == []
    # more points than one file may hold is refused, not cut short
    import sys
    R = sys.modules[type(c.rec).__module__]
    assert c.get(P + "/export", params=span, headers=H).json() == {"points": 8, "events": 0} and c.get(P + "/export", params=dict(span, kind="kml"), headers=H).json() == {"points": 8, "events": 4}
    assert c.get(P + "/export", params=dict(span, kind="pdf"), headers=H).status_code == 400
    was, R.EXPORT_POINTS = R.EXPORT_POINTS, 5
    try:
        for path in ("/export", "/export.gpx", "/export.kml"):
            r = c.get(P + path, params=span, headers=H)
            assert r.status_code == 413 and c.get(P + path, params=dict(span, uid="ANDROID-b"), headers=H).status_code == 200, path
            assert r.json()["detail"] == "This time span holds 8 points, more than one file may hold (5). Choose a shorter span or fewer devices."
    finally:
        R.EXPORT_POINTS = was
    was, R.EXPORT_EVENTS = R.EXPORT_EVENTS, 3
    try:
        r = c.get(P + "/export.kml", params=span, headers=H)
        assert r.status_code == 413 and c.get(P + "/export.gpx", params=span, headers=H).status_code == 200
        assert r.json()["detail"] == "This time span holds 4 events, more than one file may hold (3). Choose a shorter span or fewer devices."
    finally:
        R.EXPORT_EVENTS = was
    said = [x["detail"] for x in c.get("/api/audit", headers=H).json() if "tak-replay" in x["who"]]
    assert any(d.startswith("TAK record written as a KML file") and d.endswith(", all devices") for d in said)
    assert any(d.startswith("TAK record written as a KML file") and d.endswith(", 1 device chosen") for d in said)              # one device: said in the singular
    assert not any("olive" in x["who"] for x in c.get("/api/audit", headers=H).json() if "TAK record written" in x["detail"])
    a.close(); b.close()


# ---- the map
def test_the_shapes_of_a_moment(server):
    c = server
    a, b = scene(c)
    span = {"from": T0, "to": T0 + 3000}

    def at(t, **q):
        m = c.get(P + "/moment", params=dict(span, at=T0 + t, **q), headers=H).json()
        trails = {f["properties"]["name"]: f["geometry"] for f in m["shapes"]["features"] if f["properties"]["kind"] == "trail"}
        places = {f["properties"]["name"]: f for f in m["shapes"]["features"] if f["properties"]["kind"] == "place"}
        return m, trails, places

    # 65 seconds in: Alpha's trail up to its third report, and Alpha there; Bravo has not been heard yet
    m, trails, places = at(65)
    assert m["shapes"]["type"] == "FeatureCollection" and m["at"] == T0 + 65 and m["devices"] == 1 and not m["thinned"]
    assert trails == {"Alpha": {"type": "LineString", "coordinates": [[-72.5, 44.5], [-72.5, 44.5005], [-72.5, 44.501]]}}
    p = places["Alpha"]
    assert set(places) == {"Alpha"} and p["geometry"] == {"type": "Point", "coordinates": [-72.5, 44.501]}
    assert (p["properties"]["uid"], p["properties"]["team"], p["properties"]["color"], p["properties"]["faded"], p["properties"]["left"]) == ("ANDROID-a", "Cyan", "#06b6d4", False, False)
    assert (p["properties"]["t"], p["properties"]["age"], p["properties"]["course"], p["properties"]["speed"], p["properties"]["battery"], p["properties"]["alt"]) == (T0 + 60, 5.0, 12.5, 1.2, 87, 400.0)
    assert [(e["kind"], e["words"]) for e in m["near"]] == [("alert", "911 Alert"), ("chat", "at the bridge")]            # said and alerted within five minutes of it
    # the very start: Alpha's first place, and no trail yet
    m, trails, places = at(0)
    assert trails == {} and places["Alpha"]["geometry"]["coordinates"] == [-72.5, 44.5]
    # 240 seconds in: both; Bravo's trail is in its team's color
    m, trails, places = at(240)
    assert trails["Bravo <&> Co"] == {"type": "LineString", "coordinates": [[-72.6, 44.6], [-72.6005, 44.6]]} and len(trails["Alpha"]["coordinates"]) == 4
    assert places["Bravo <&> Co"]["properties"]["color"] == "#dc2626" and not places["Alpha"]["properties"]["faded"] and places["Alpha"]["properties"]["age"] == 150.0
    # 350 seconds in: Alpha had left, so its last place is drawn faded
    m, trails, places = at(350)
    assert places["Alpha"]["properties"]["left"] and places["Alpha"]["properties"]["faded"] and places["Alpha"]["properties"]["color"] == "#8a8f98" and places["Alpha"]["geometry"]["coordinates"] == [-72.5, 44.5015]
    assert "Left the server before this moment." in places["Alpha"]["properties"]["lines"]
    # 1000 seconds in: Bravo has said nothing for more than ten minutes
    m, trails, places = at(1000)
    assert places["Bravo <&> Co"]["properties"]["faded"] and not places["Bravo <&> Co"]["properties"]["left"] and m["near"] == []
    # 2000 seconds in: Alpha is back elsewhere; no line is drawn across the time it was away
    m, trails, places = at(2000)
    assert trails["Alpha"]["type"] == "LineString" and len(trails["Alpha"]["coordinates"]) == 4 and places["Alpha"]["geometry"]["coordinates"] == [-72.5, 44.7] and not places["Alpha"]["properties"]["faded"]
    m, trails, places = at(2040)
    assert trails["Alpha"] == {"type": "MultiLineString", "coordinates": [[[-72.5, 44.5], [-72.5, 44.5005], [-72.5, 44.501], [-72.5, 44.5015]], [[-72.5, 44.7], [-72.5, 44.7005]]]}
    # chosen devices; a moment outside the span is brought into it
    m, trails, places = at(240, uid="ANDROID-b")
    assert set(places) == {"Bravo <&> Co"} and set(trails) == {"Bravo <&> Co"} and at(99999)[0]["at"] == T0 + 3000
    # a span that starts later: the trail starts there too
    m = c.get(P + "/moment", params={"from": T0 + 50, "to": T0 + 3000, "at": T0 + 95}, headers=H).json()
    assert [f["geometry"]["coordinates"] for f in m["shapes"]["features"] if f["properties"]["kind"] == "trail"] == [[[-72.5, 44.501], [-72.5, 44.5015]]]
    a.close(); b.close()


def test_a_long_trail_is_drawn_with_fewer_points_and_ends_where_the_device_is(server):
    c = server
    record(c)
    import sys
    R = sys.modules[type(c.rec).__module__]
    with c.rec._pmu:                                  # 3,000 reports of one device, a second apart, written as the recorder writes them
        for i in range(3000):
            c.rec._pending.append(("p", T0 + i, "ANDROID-a", 44.5 + i * 0.0001, -72.5, None, None, None, None))
        c.rec._pending.append(("d", "ANDROID-a", "Alpha", "Blue", ""))
    c.clock.t = T0 + 5000
    m = c.get(P + "/moment", params={"from": T0, "to": T0 + 4000, "at": T0 + 2999}, headers=H).json()
    trail = next(f for f in m["shapes"]["features"] if f["properties"]["kind"] == "trail")["geometry"]["coordinates"]
    place = next(f for f in m["shapes"]["features"] if f["properties"]["kind"] == "place")
    assert m["thinned"] and 300 < len(trail) <= R.TRAIL_EACH + 1 and trail[-1] == place["geometry"]["coordinates"] == [-72.5, round(44.5 + 2999 * 0.0001, 6)]
    half = c.get(P + "/moment", params={"from": T0, "to": T0 + 4000, "at": T0 + 1500}, headers=H).json()["shapes"]["features"]
    assert len(half[0]["geometry"]["coordinates"]) < len(trail) and half[1]["geometry"]["coordinates"] == [-72.5, round(44.5 + 1500 * 0.0001, 6)]


def test_the_shared_layer_is_only_there_when_an_administrator_enables_it(server):
    c = server
    a, b = scene(c)
    vic, olive = signed_in(c, "vic", "viewer pass"), signed_in(c, "olive", "operator pass")
    shown = {"from": T0, "to": T0 + 3000, "at": T0 + 65}
    layer = "/api/layers/tak-replay.shared/shapes"
    assert vic.get(layer).status_code == 404 and olive.put(P + "/shared", json=shown).status_code == 409
    record(c, share=True)
    row = next(l for l in vic.get("/api/layers").json()["layers"] if l["id"] == "tak-replay.shared")
    assert row["name"] == "Shared replay" and row["type"] == "live" and row["plugin"] == "tak-replay"
    assert vic.get(layer).json() == EMPTY                                            # nothing until an operator shows something
    out = olive.put(P + "/shared", json=shown)
    assert out.status_code == 200 and out.json() == {"shared": {"by": "olive", "at": T0 + 65}} and vic.get(P).json()["shared"] == {"by": "olive", "at": T0 + 65}
    mine = olive.get(P + "/moment", params=shown).json()["shapes"]
    assert vic.get(layer, params={"w": -73, "s": 44, "e": -72, "n": 45}).json() == mine and len(mine["features"]) == 2
    for bad in ({"from": T0, "to": T0 + 10}, {"from": T0, "to": T0 + 10, "at": "soon"}, dict(shown, uids="ANDROID-a"), dict(shown, uids=[1])):
        assert olive.put(P + "/shared", json=bad).status_code == 400, bad
    assert olive.put(P + "/shared", json=dict(shown, at=T0 + 240, uids=["ANDROID-b"])).status_code == 200
    assert [f["properties"]["name"] for f in vic.get(layer).json()["features"]] == ["Bravo <&> Co", "Bravo <&> Co"]
    # it ends when the operator stops, by itself after ten minutes, and when the administrator disables the layer
    assert olive.delete(P + "/shared").json() == {"shared": None} and vic.get(layer).json() == EMPTY and vic.get(P).json()["shared"] is None
    olive.put(P + "/shared", json=shown)
    c.rec.shared["until"] = T.monotonic() - 1
    assert vic.get(layer).json() == EMPTY and c.rec.shared is None
    olive.put(P + "/shared", json=shown)
    assert len(vic.get(layer).json()["features"]) == 2
    record(c, share=False)
    assert c.rec.shared is None and vic.get(layer).status_code == 404 and not [l for l in vic.get("/api/layers").json()["layers"] if l["id"] == "tak-replay.shared"]
    a.close(); b.close()


def test_disabling_the_plugin_stops_recording_and_keeps_the_record(server):
    c = server
    record(c)
    a = Device(c.port)
    tell(c, a, sa("ANDROID-a", "Alpha"))
    assert c.rec._task is not None
    assert c.put("/api/plugins/v2/tak-replay", json={"enabled": False}, headers=H).json()["enabled"] is False
    assert c.rec._task is None and c.rec._pending == [] and c.get(P, headers=H).status_code == 404           # its timer stopped, what waited is written
    heard = c.rec.count["heard"]
    c.clock.t += 600
    a.send(sa("ANDROID-a", "Alpha", lat=44.6))
    T.sleep(0.5)
    assert c.rec.count["heard"] == heard                                             # a disabled plugin is told nothing
    assert c.put("/api/plugins/v2/tak-replay", json={"enabled": True, "optional": ["map:draw"]}, headers=H).json()["enabled"]
    rec = c.app.state.phost.ctxs["tak-replay"].rec
    rec.now = c.clock
    v = c.get(P, headers=H).json()
    assert v["count"] == {"devices": 1, "points": 1, "events": 0} and v["conf"]["on"] and rec._task is not None      # the record and the settings are as they were
    want = rec.count["heard"] + 1
    a.send(sa("ANDROID-a", "Alpha", lat=44.7))
    assert wait(lambda: rec.count["heard"] >= want) and c.get(P, headers=H).json()["count"]["points"] == 2
    # the listener is set again at every start, so a thing may be told twice: it is taken once
    record(c, kinds={"chat": True})
    line = {"what": "chat", "to": None, "from": {"uid": "ANDROID-a", "callsign": "Alpha"}, "text": "said once", "id": "t1", "room": "All Chat Rooms"}
    rec.take(line); rec.take(line)
    assert [e["words"] for e in events_of(c)] == ["said once"]
    # and what is addressed to a contact some plugin made is not for everyone: not kept
    rec.take(dict(line, to="b1", text="for a contact"))
    assert [e["words"] for e in events_of(c)] == ["said once"]
    a.close()
