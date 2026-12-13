"""The Tracks to TAK plugin: honest types, units and words for each kind of track; the limits (distance, age, the most
shown, nearest first); nothing read, shown or fetched while a switch is off; a track put again and taken away when it
ages out or its source ends; tracker feeds read from KML and GeoJSON and fetched only as set; what stand-in TAK
devices receive; and who may change what.

Nothing here uses the internet, a decoder or a real radio: aircraft, ships and APRS stations are nodes written into
MeshFu's database under radios that are never started, feeds are answered by a stand-in for ctx.fetch, and the TAK
devices are sockets that speak a TAK app's part of the stream."""
import calendar, json, socket, sys, threading, time
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config
from conftest import plugin_module

K, F = plugin_module("tak-tracks", "kinds"), plugin_module("tak-tracks", "feeds")
H = {"Authorization": "Bearer tok"}
ALL = ["nodes:read", "positions:read@all?precision=exact", "location:read", "internet:fetch"]
HERE = (44.5, -72.5)                                  # this server's made-up position
UID = "meshfu-tak-tracks-"
ADDRESS = "https://share.example.org/feed/Share/party?token=token-123"


# ---- stand-ins
class Device:
    """A TAK app's side of the stream (as in MeshFu's own tests of its TAK server)."""

    def __init__(self, port):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.buf = b""

    def send(self, xml):
        self.s.sendall(xml)

    def read(self, wait=0.6):
        end = time.time() + wait
        try:
            while time.time() < end:
                self.s.settimeout(max(0.05, end - time.time()))
                got = self.s.recv(65536)
                if not got:
                    break
                self.buf += got
        except (socket.timeout, OSError):
            pass
        out, self.buf = self.buf.split(b"</event>")[:-1], b""
        return out

    def close(self):
        self.s.close()


def sa(uid, callsign):
    """A device's own position report, as a TAK app sends it."""
    return ('<?xml version="1.0" encoding="UTF-8"?><event version="2.0" uid="%s" type="a-f-G-U-C" how="m-g" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2099-01-01T00:00:00Z">'
            '<point lat="44.5" lon="-72.5" hae="400" ce="5" le="5"/><detail><takv os="34" version="5.2.0.6" device="STAND-IN" platform="ATAK-CIV"/>'
            '<contact endpoint="*:-1:stcp" callsign="%s"/><uid Droid="%s"/><__group role="Team Member" name="Cyan"/></detail></event>' % (uid, callsign, callsign)).encode()


class Clock:
    """The plugin's clock, which a test moves forward."""
    add = 0.0

    def __call__(self):
        return time.time() + self.add


def start(path, optional=ALL):
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    assert c.put("/api/plugins/v2/tak-tracks", json={"enabled": True, "optional": optional}, headers=H).json()["enabled"]
    c.s, c.t = c.app.state.store, c.app.state.phost.ctxs["tak-tracks"].tracks
    c.clock = c.t.clock = Clock()
    c.calls, c.served = [], {"status": 200, "body": b""}

    def fetch(url):                                   # in place of ctx.fetch: nothing is fetched from the internet in a test
        c.calls.append(url)
        return c.served["status"], {}, c.served["body"]
    c.t.fetch = fetch
    return c


@pytest.fixture
def server(tmp_path):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()         # a free port, asked of the system
    c = start(tmp_path)
    try:
        c.put("/api/plugins/takdevices", json={"enabled": True}, headers=H)
        c.put("/api/tak", json={"files": {"on": False}, "serve": {"on": True, "port": port}}, headers=H)
        assert c.put("/api/location", json={"lat": HERE[0], "lon": HERE[1]}, headers=H).status_code == 200
        c.port = port
        yield c
        c.put("/api/tak", json={"serve": {"on": False}}, headers=H)
    finally:
        c.__exit__(None, None, None)


def hold(c):
    """Stop the plugin's own passes and wait for one that is under way, so that the test decides when a pass runs."""
    for task in c.t._tasks:
        c.t.loop.call_soon_threadsafe(task.cancel)
    c.t._halt.set()
    time.sleep(0.2)
    with c.t._mu:
        pass
    with c.t._fetch_mu:
        pass
    return c


def radio(c, protocol, label):
    """A radio of a kind in MeshFu's database. It is never started: no decoder, no connection."""
    conn = {"adsb": "adsb:sbs:192.0.2.1:30003", "ais": "ais:tcp:192.0.2.1:10110", "aprs": "aprs:kiss:192.0.2.1:8001", "meshtastic": "tcp:192.0.2.1:4403"}[protocol]
    return c.s.add_radio(protocol, conn, label)["id"]


def heard(c, rid, node_id, name=None, lat=None, lon=None, ago=0.0, hw=None, role=None, alt=None, course=None, speed=None, voyage=None):
    """A fake node, as the radio's driver would have told it `ago` seconds back."""
    node = {"fact": "node", "node_id": node_id, "long_name": name or node_id.upper(), "short_name": (name or node_id)[:4], "hw": hw, "role": role}
    if voyage:
        node["voyage"] = voyage
    facts = [node]
    if lat is not None:
        facts.append({"fact": "position", "node_id": node_id, "lat": lat, "lon": lon, "alt": alt, "precision": 32})
        if course is not None or speed is not None:
            facts[-1].update(course=course, speed=speed, motion="reported")
    c.s.record_packet(rid, {"nolog": True, "t": time.time() - ago, "facts": facts})


def things(c):
    """What MeshFu holds for the TAK devices from this plugin: {thing id: its event, parsed}."""
    return {k[1]: ET.fromstring(r["xml"]) for k, r in list(c.app.state.tak.things.rows.items()) if k[0] == "tak-tracks"}


def put(c, body):
    r = c.put("/api/tak-tracks", json=body, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def names(v):
    return [t["name"] for t in v["shown"]]


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def kml(*points):
    """A KML feed of (name, seconds since 1970, lat, lon) points."""
    marks = "".join("<Placemark><name>%s</name><TimeStamp><when>%s</when></TimeStamp><Point><coordinates>%s,%s,0</coordinates></Point></Placemark>" % (n, stamp(t), lon, lat)
                    for n, t, lat, lon in points)
    return ('<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document><Folder>%s</Folder></Document></kml>' % marks).encode()


# ---- types, units and words
def test_types_units_and_remarks_of_each_kind(server):
    c = hold(server)
    sky, sea, net, mesh = radio(c, "adsb", "Sky"), radio(c, "ais", "Harbor"), radio(c, "aprs", "Net"), radio(c, "meshtastic", "Mesh")
    heard(c, sky, "abc123", "TEST12", 44.6, -72.4, ago=20, hw="B738", role="aircraft", alt=10668, course=271.3, speed=440.2 * K.KNOT,
          voyage={"from": "KAAA", "to": "KBBB", "to_place": "Springfield", "source": "looked up"})
    heard(c, sky, "def456", None, 44.55, -72.5, hw="A7", role="aircraft", alt=300)                 # the category says rotorcraft; it sends no flight number
    heard(c, sky, "aa0001", "LIFE1", 44.52, -72.5, hw="EC35", role="aircraft", alt=0)                # a helicopter by its type, on the ground
    heard(c, sea, "366999001", "TEST VESSEL", 44.4, -72.5, ago=120, hw="70", role="ship", course=182.0, speed=8.4 * K.KNOT,
          voyage={"to": "SPRINGFIELD", "eta": "12-25 14:00", "source": "reported"})
    heard(c, sea, "366999002", None, 44.41, -72.5, hw="vessel", role="ship")                         # nothing known of its type
    heard(c, sea, "366999003", "NET HAULER", 44.42, -72.5, hw="30", role="ship")
    heard(c, sea, "366999004", "SUNDAY", 44.43, -72.5, hw="ShipType.PleasureCraft", role="ship")
    heard(c, net, "N0CALL-7", None, 44.45, -72.45, ago=600, hw="APRS", role="APRS station", alt=366)
    heard(c, net, "LEADER (N0CALL-7)", "LEADER", 44.46, -72.45, hw="APRS", role="APRS object from N0CALL-7")
    heard(c, mesh, "!0000aa01", "Alpha", 44.5, -72.5, hw="T-Beam", role="CLIENT")                    # a mesh node: MeshFu shows those itself
    v = put(c, {s: {"on": True} for s in ("aircraft", "ships", "aprs")})
    got = things(c)
    obj = K.thing_id("ap", "LEADER (N0CALL-7)")
    assert {tid: ev.get("type") for tid, ev in got.items()} == {
        "ac.abc123": "a-n-A-C-F", "ac.def456": "a-n-A-C-H", "ac.aa0001": "a-n-A-C-H", "sh.366999001": "a-n-S-X-M-C", "sh.366999002": "a-n-S-X-M",
        "sh.366999003": "a-n-S-X-F", "sh.366999004": "a-n-S-X-R", "ap.N0CALL-7": "a-n-G-U-C", obj: "a-n-G"}
    assert all(ev.get("type").startswith("a-n-") for ev in got.values())                              # neutral: nothing friendly, nothing hostile
    assert all(ev.get("uid") == UID + tid and ev.find("detail/contact").get("endpoint") is None for tid, ev in got.items())    # shown, not written to
    assert not any("Alpha" in t["name"] for t in v["shown"]) and v["total"] == 9

    plane = got["ac.abc123"]
    track = plane.find("detail/track")
    assert (track.get("course"), track.get("speed")) == ("271.3", "%.2f" % (440.2 * 0.514444)) and track.get("speed") == "226.46"      # degrees, meters a second
    assert plane.find("point").get("hae") == "10668.0" and plane.find("detail/contact").get("callsign") == "TEST12"                    # meters
    words = plane.find("detail/remarks").text
    assert words.startswith("Aircraft TEST12, ICAO address ABC123, type B738. Altitude 35,000 ft. Speed 440 kn, course 271°. "
                            "Route for this call sign: KAAA to KBBB (Springfield); looked up, not reported by the aircraft. Heard 20 s ago, at ")
    assert words.endswith(' UTC. Source: ADS-B radio "Sky" on MeshFu.')
    stale = calendar.timegm(time.strptime(plane.get("stale"), "%Y-%m-%dT%H:%M:%SZ")) - calendar.timegm(time.strptime(plane.get("time"), "%Y-%m-%dT%H:%M:%SZ"))
    assert stale == 45 and v["refresh"]["aircraft"] == 30                                             # a little longer than its refresh

    silent = got["ac.def456"]
    assert silent.find("detail/track") is None and silent.find("detail/contact").get("callsign") == "DEF456"   # no course or speed known: none claimed
    assert silent.find("detail/remarks").text.startswith("Helicopter with ICAO address DEF456, which sends no flight number. Altitude 975 ft. Heard ")
    assert "On the ground." in got["ac.aa0001"].find("detail/remarks").text and "type EC35" in got["ac.aa0001"].find("detail/remarks").text

    ship = got["sh.366999001"]
    assert (ship.find("detail/track").get("course"), ship.find("detail/track").get("speed")) == ("182.0", "4.32") and ship.find("point").get("hae") == "9999999"
    assert ship.find("detail/remarks").text.startswith("Cargo ship TEST VESSEL, MMSI 366999001. Speed 8.4 kn, course 182°. "
                                                       "Reported destination: SPRINGFIELD (expected 12-25 14:00 UTC, month-day hour:minute). Heard 2 min ago, at ")
    assert ship.find("detail/remarks").text.endswith('Source: AIS radio "Harbor" on MeshFu.')
    assert got["sh.366999002"].find("detail/remarks").text.startswith("Ship with MMSI 366999002, which has sent no name. Heard ")
    assert got["sh.366999003"].find("detail/remarks").text.startswith("Fishing vessel NET HAULER, MMSI 366999003.")

    station = got["ap.N0CALL-7"]
    assert station.find("detail/remarks").text.startswith("APRS station N0CALL-7. Elevation 366 m (1,201 ft). Position heard 10 min ago, at ")
    assert station.find("detail/remarks").text.endswith('Source: APRS radio "Net" on MeshFu.') and station.find("point").get("hae") == "366.0"
    assert got[obj].find("detail/remarks").text.startswith("APRS object LEADER, reported by N0CALL-7.") and got[obj].find("detail/contact").get("callsign") == "LEADER"

    rows = {t["id"]: t for t in v["shown"]}
    assert (rows["ac.abc123"]["kind"], rows["ac.def456"]["kind"], rows["sh.366999001"]["kind"], rows["sh.366999002"]["kind"], rows["ap.N0CALL-7"]["kind"], rows[obj]["kind"]) == (
        "Aircraft", "Helicopter", "Cargo ship", "Ship", "APRS station", "APRS object")
    assert rows["ac.abc123"]["from"] == "Sky" and 13 < rows["ac.abc123"]["km"] < 14.5 and abs(time.time() - 20 - rows["ac.abc123"]["heard"]) < 5
    assert {s: v["sources"][s]["shown"] for s in v["sources"]} == {"aircraft": 3, "ships": 4, "aprs": 2, "trackers": 0}


def test_the_types_a_category_or_a_ship_type_maps_to():
    assert K.air_type("A7") == K.air_type("a7") == K.air_type("R44") == ("a-n-A-C-H", "Helicopter")
    for other in ("A1", "A3", "B738", "C172", "aircraft", "", None, "B2", "C2"):     # two-character values can be a category or a type: nothing more is claimed
        assert K.air_type(other) == ("a-n-A-C-F", "Aircraft"), other
    want = {"30": "a-n-S-X-F", "31": "a-n-S-X-M-T-O", "32": "a-n-S-X-M-T-O", "35": "a-n-S", "36": "a-n-S-X-R", "37": "a-n-S-X-R", "52": "a-n-S-X-M-T-U", "55": "a-n-S-X-L",
            "60": "a-n-S-X-M-P", "69": "a-n-S-X-M-P", "70": "a-n-S-X-M-C", "79": "a-n-S-X-M-C", "80": "a-n-S-X-M-O", "89": "a-n-S-X-M-O",
            "ShipType.Tug": "a-n-S-X-M-T-U", "Cargo_HazardousCategory_A": "a-n-S-X-M-C", "Tanker": "a-n-S-X-M-O", "LawEnforcement": "a-n-S-X-L", "Towing_LengthOver200": "a-n-S-X-M-T-O"}
    assert {k: K.ship_type(k)[0] for k in want} == want
    for other in ("0", "33", "40", "50", "51", "53", "58", "90", "99", "vessel", "", None, "1234", "Portugal"):      # no clear match: a ship, nothing more
        assert K.ship_type(other) == ("a-n-S-X-M", "Ship"), other
    every = [K.air_type(x)[0] for x in ("A7", "B738")] + [K.ship_type(str(n))[0] for n in range(100)] + [K.NEUTRAL_UNIT, K.NEUTRAL_GROUND]
    assert all(t.startswith("a-n-") for t in every) and K.OURS == "a-f-G-U-C"
    # ids a TAK thing may have, the same every time, and never two things under one id
    assert K.thing_id("ac", "abc123") == "ac.abc123" and K.thing_id("ap", "N0CALL-7") == "ap.N0CALL-7"
    odd = K.thing_id("ap", "LEADER (N0CALL-7)")
    assert odd == K.thing_id("ap", "LEADER (N0CALL-7)") != K.thing_id("ap", "LEADER [N0CALL-7]") and odd.startswith("ap.LEADER_N0CALL-7.")
    import re
    for text in ("a b", "ü" * 80, "x" * 200, "", "../..", "<b>"):
        assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", K.thing_id("tr12", text)), text
    assert (K.ago(5), K.ago(89), K.ago(600), K.ago(7200), K.ago(200000)) == ("5 s ago", "89 s ago", "10 min ago", "2 h ago", "2 d ago")
    assert (K.feet(10668, 25), K.feet(366), K.knots(8.4 * K.KNOT), K.knots(226.46)) == ("35,000 ft", "1,201 ft", "8.4 kn", "440 kn")
    assert abs(K.km_between((44.5, -72.5), (45.5, -72.5)) - 111.2) < 0.2


# ---- the limits
def test_the_limits_distance_age_the_most_shown_and_nearest_first(server):
    c = hold(server)
    sky, sky2, sea = radio(c, "adsb", "Sky"), radio(c, "adsb", "Sky two"), radio(c, "ais", "Harbor")
    heard(c, sky, "near01", "NEAR", 44.6, -72.5)                       # 11 km away
    heard(c, sky, "far001", "FAR", 45.6, -72.5)                        # 122 km away: beyond the 100 km a source starts with
    heard(c, sky, "old001", "OLD", 44.7, -72.5, ago=400)               # heard 6 min 40 s ago: aircraft start at 5 minutes
    heard(c, sky, "nopos1", "NOPOS")                                    # never gave a position
    v = put(c, {"aircraft": {"on": True}})
    assert (v["conf"]["aircraft"]["km"], v["conf"]["aircraft"]["minutes"], v["conf"]["ships"]["minutes"], v["conf"]["aprs"]["minutes"], v["conf"]["most"]) == (100, 5, 30, 60, 300)
    assert names(v) == ["NEAR"] and list(things(c)) == ["ac.near01"]
    assert names(put(c, {"aircraft": {"km": 150}})) == ["NEAR", "FAR"]
    assert names(put(c, {"aircraft": {"km": 100, "minutes": 10}})) == ["NEAR", "OLD"]
    assert names(put(c, {"aircraft": {"km": 0}})) == ["NEAR", "OLD", "FAR"]                       # 0: no distance limit
    assert names(put(c, {"aircraft": {"km": 11, "minutes": 5}})) == [] and things(c) == {}         # NEAR is 11.1 km away
    # the same aircraft heard by two radios is one track, from the one that heard it last
    heard(c, sky2, "near01", "NEAR", 44.61, -72.5)
    v = put(c, {"aircraft": {"km": 100}})
    assert names(v) == ["NEAR"] and v["shown"][0]["from"] == "Sky two"
    # which radios: only the chosen ones are read; a radio that is gone is not "all of them"
    for i in range(5):
        heard(c, sky2, "c0000%d" % i, "RING%d" % i, 44.5 + 0.05 * (i + 1) + 0.001, -72.5)        # 5.7, 11.2, 16.8, 22.3, 27.9 km
    v = put(c, {"aircraft": {"radios": [sky]}})
    assert names(v) == ["NEAR"] and v["shown"][0]["from"] == "Sky"
    assert names(put(c, {"aircraft": {"radios": ["ac99"]}})) == []
    # the most of one source, nearest first
    v = put(c, {"aircraft": {"radios": [sky2], "most": 3}})
    assert names(v) == ["RING0", "RING1", "NEAR"] and v["sources"]["aircraft"] == dict(v["sources"]["aircraft"], found=6, shown=3)
    # the most in all, nearest first, whatever the source
    heard(c, sea, "366999001", "CLOSE BY", 44.52, -72.5)                # 2.2 km
    heard(c, sea, "366999002", "FARTHER", 44.65, -72.5)                 # 16.7 km
    v = put(c, {"most": 3, "ships": {"on": True}})
    assert names(v) == ["CLOSE BY", "RING0", "RING1"] and sorted(things(c)) == ["ac.c00000", "ac.c00001", "sh.366999001"]
    assert (v["sources"]["aircraft"]["shown"], v["sources"]["ships"]["found"], v["sources"]["ships"]["shown"]) == (2, 2, 1)
    v = put(c, {"most": 300})
    assert names(v) == ["CLOSE BY", "RING0", "RING1", "NEAR", "FARTHER"]
    # the age that counts is the position's: a station heard a minute ago whose position is two hours old is not on the map
    net = radio(c, "aprs", "Net")
    heard(c, net, "N0CALL-7", None, 44.45, -72.45, ago=7200)
    heard(c, net, "N0CALL-7", ago=60)                                   # heard again, without a position
    assert "N0CALL-7" not in names(put(c, {"aprs": {"on": True}}))      # APRS stations start at 60 minutes
    v = put(c, {"aprs": {"minutes": 180}})
    assert "N0CALL-7" in names(v) and "Position heard 2 h ago" in things(c)["ap.N0CALL-7"].find("detail/remarks").text
    assert abs(time.time() - 7200 - next(t["heard"] for t in v["shown"] if t["name"] == "N0CALL-7")) < 10


def test_without_a_position_of_the_server_a_distance_limit_shows_nothing(server):
    c = hold(server)
    sky = radio(c, "adsb", "Sky")
    heard(c, sky, "abc123", "TEST12", 44.6, -72.4)
    heard(c, sky, "abc124", "TEST13", 10.0, 20.0, ago=30)
    assert c.put("/api/location", json={"fixed": None}, headers=H).status_code == 200
    v = put(c, {"aircraft": {"on": True}})
    assert v["here"] is False and v["shown"] == [] and things(c) == {}                # the limit cannot be measured: nothing, rather than everything
    v = put(c, {"aircraft": {"km": 0}})
    assert names(v) == ["TEST12", "TEST13"] and [t["km"] for t in v["shown"]] == [None, None]     # no limit: shown, newest first


# ---- off means off
def test_nothing_is_read_shown_or_fetched_while_its_switch_is_off(server):
    c = hold(server)
    sky, sea, net = radio(c, "adsb", "Sky"), radio(c, "ais", "Harbor"), radio(c, "aprs", "Net")
    heard(c, sky, "abc123", "TEST12", 44.6, -72.4)
    heard(c, sea, "366999001", "TEST VESSEL", 44.4, -72.5)
    heard(c, net, "N0CALL-7", None, 44.45, -72.45)
    read, real = [], c.t.ctx.nodes
    c.t.ctx.nodes = lambda rid=None, **more: read.append(rid) or real(rid, **more)
    c.served["body"] = kml(("Robin Example", time.time() - 600, 44.55, -72.45))
    fid = c.post("/api/tak-tracks/feeds", json={"name": "Party", "url": ADDRESS, "on": True}, headers=H).json()["added"]
    v = c.get("/api/tak-tracks", headers=H).json()
    assert [v["conf"][s]["on"] for s in ("aircraft", "ships", "aprs", "trackers")] == [False] * 4            # every source starts off
    assert c.t.tick(force=True) is None and c.t.fetch_due() == 0
    assert things(c) == {} and read == [] and c.calls == [] and v["total"] == 0                               # enabled, and nothing read, shown or fetched
    # one source on: that one alone is read and shown
    v = put(c, {"ships": {"on": True}})
    assert names(v) == ["TEST VESSEL"] and read == [sea] and c.t.fetch_due() == 0 and c.calls == []
    v = put(c, {"ships": {"on": False}, "aprs": {"on": True}})
    assert names(v) == ["N0CALL-7"] and sorted(things(c)) == ["ap.N0CALL-7"]                                   # the ship went with its switch
    # tracker feeds: the source's switch and the feed's own
    assert names(put(c, {"aprs": {"on": False}})) == [] and things(c) == {}
    c.put("/api/tak-tracks/feeds/%d" % fid, json={"on": False}, headers=H)
    put(c, {"trackers": {"on": True}})
    assert c.t.fetch_due() == 0 and c.calls == []                                                             # the feed's own switch is off
    put(c, {"trackers": {"on": False}})
    c.put("/api/tak-tracks/feeds/%d" % fid, json={"on": True}, headers=H)
    assert c.t.fetch_due() == 0 and c.calls == []                                                             # the source's switch is off
    c.t.ctx.dark = lambda: True
    put(c, {"trackers": {"on": True}})
    assert c.t.fetch_due() == 0 and c.calls == [] and c.get("/api/tak-tracks", headers=H).json()["dark"]      # dark: nothing is fetched
    c.t.ctx.dark = lambda: False
    assert c.t.fetch_due() == 1 and c.calls == [ADDRESS]
    assert names(put(c, {})) == ["Robin Example"]


# ---- put again, and taken away
def test_a_track_is_put_again_and_dropped_when_it_ages_out_or_its_source_ends(server):
    c = hold(server)
    sky, sea = radio(c, "adsb", "Sky"), radio(c, "ais", "Harbor")
    heard(c, sky, "abc123", "TEST12", 44.6, -72.4)
    heard(c, sea, "366999001", "TEST VESSEL", 44.4, -72.5)
    heard(c, sea, "366999002", "SECOND", 44.41, -72.5)
    put(c, {"aircraft": {"on": True}, "ships": {"on": True}})
    first = {tid: ev.get("time") for tid, ev in things(c).items()}
    assert sorted(first) == ["ac.abc123", "sh.366999001", "sh.366999002"] and c.t.tick() is None            # nothing is due yet
    time.sleep(1.1)
    c.clock.add += 31                                                                                           # the aircraft's refresh has come, the ships' has not
    assert c.t.tick() == {"put": 1, "dropped": 0, "shown": 3}
    again = {tid: ev.get("time") for tid, ev in things(c).items()}
    assert again["ac.abc123"] > first["ac.abc123"] and again["sh.366999001"] == first["sh.366999001"]
    c.clock.add += 30
    assert c.t.tick() == {"put": 3, "dropped": 0, "shown": 3}                                                  # both are due
    # the aircraft was heard more than five minutes ago now: it is taken away, the ships (30 minutes) stay
    c.clock.add += 250
    out = c.t.tick()
    assert out["dropped"] == 1 and sorted(things(c)) == ["sh.366999001", "sh.366999002"]
    # a ship its source no longer has
    c.s.forget_node(sea, "366999002")
    c.clock.add += 61
    assert c.t.tick()["dropped"] == 1 and sorted(things(c)) == ["sh.366999001"]
    # heard again: back on the map
    heard(c, sky, "abc123", "TEST12", 44.62, -72.4)
    c.clock.add = 0.0
    assert c.t.tick(force=True)["shown"] == 2 and things(c)["ac.abc123"].find("point").get("lat") == "44.6200000"
    # the plugin stops: what it showed goes with it
    c.t.stop()
    assert things(c) == {} and c.t.tick(force=True) is None


def test_stand_in_tak_devices_receive_a_track_and_its_removal(server):
    c = hold(server)
    a, b = Device(c.port), Device(c.port)
    a.send(sa("ANDROID-a", "Alpha")); b.send(sa("ANDROID-b", "Bravo"))
    time.sleep(0.5); a.read(); b.read()
    sky = radio(c, "adsb", "Sky")
    heard(c, sky, "abc123", "TEST12", 44.6, -72.4, alt=3048, course=90.0, speed=100.0)
    put(c, {"aircraft": {"on": True}})
    got = b"".join(a.read())
    assert got.count(b"<event ") == 1 and b'uid="meshfu-tak-tracks-ac.abc123"' in got and b'type="a-n-A-C-F"' in got and b'callsign="TEST12"' in got
    assert b'<track course="90.0" speed="100.00"/>' in got and b'hae="3048.0"' in got and b"Altitude 10,000 ft." in got and b"meshfu-tak-tracks-ac.abc123" in b"".join(b.read())
    # a device that connects later gets it too
    late = Device(c.port)
    assert b'uid="meshfu-tak-tracks-ac.abc123"' in b"".join(late.read(1.0))
    late.close(); time.sleep(0.3); a.read(); b.read()
    # put again at its refresh
    c.clock.add += 31
    c.t.tick()
    assert b"".join(a.read()).count(b'uid="meshfu-tak-tracks-ac.abc123"') == 1
    # it is no longer heard: taken off every device's map
    c.clock.add += 300
    c.t.tick()
    for d in (a, b):
        got = b"".join(d.read())
        assert b"t-x-d-d" in got and b'<link uid="meshfu-tak-tracks-ac.abc123" relation="none" type="none"/>' in got and b"__forcedelete" in got
    # shown again, then its source is disabled: taken away at once
    c.clock.add = 0.0
    heard(c, sky, "abc123", "TEST12", 44.61, -72.4)
    put(c, {})
    assert b'uid="meshfu-tak-tracks-ac.abc123"' in b"".join(a.read())
    put(c, {"aircraft": {"on": False}})
    assert b'<link uid="meshfu-tak-tracks-ac.abc123" relation="none" type="none"/>' in b"".join(a.read())
    a.close(); b.close()


def test_the_passes_run_by_themselves(server):
    c = server                                                             # not held: the plugin's own passes do the work here
    sky = radio(c, "adsb", "Sky")
    put(c, {"aircraft": {"on": True}})
    assert things(c) == {}
    heard(c, sky, "abc123", "TEST12", 44.6, -72.4)
    c.clock.add += 31                                                       # the aircraft are due at the next pass
    end = time.time() + 15
    while "ac.abc123" not in things(c) and time.time() < end:
        time.sleep(0.1)
    assert "ac.abc123" in things(c)
    c.served["body"] = kml(("Robin Example", time.time() - 60, 44.55, -72.45))
    c.post("/api/tak-tracks/feeds", json={"name": "Party", "url": ADDRESS, "on": True}, headers=H)
    put(c, {"trackers": {"on": True}})
    end = time.time() + 30
    while not any(t.startswith("tr1.") for t in things(c)) and time.time() < end:
        time.sleep(0.1)
    assert c.calls == [ADDRESS] and things(c)[K.thing_id("tr1", "Robin Example")].get("type") == "a-n-G-U-C"


def test_in_a_process_of_its_own_it_shows_a_track_and_takes_it_away(tmp_path):
    """High-security mode: the plugin runs in a process of its own and reaches MeshFu only through ctx. No feed is
    fetched here: there is no stand-in for the internet in another process, and fetching is not allowed to it."""
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c0:
        assert c0.put("/api/plugins/v2/mode", json={"mode": "high"}, headers=H).json()["mode"] == "high"
        assert c0.put("/api/plugins/v2/tak-tracks", json={"enabled": True, "optional": ALL[:3]}, headers=H).json()["enabled"]
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        assert "tak-tracks" not in c.app.state.phost.ctxs                    # not inside MeshFu
        c.s = c.app.state.store
        assert c.put("/api/location", json={"lat": HERE[0], "lon": HERE[1]}, headers=H).status_code == 200
        end = time.time() + 30
        while c.get("/api/tak-tracks", headers=H).status_code != 200 and time.time() < end:
            time.sleep(0.2)
        v = c.get("/api/tak-tracks", headers=H).json()
        assert v["running"] and v["shown"] == [] and v["missing"] == [] and things(c) == {}
        sky = radio(c, "adsb", "Sky")
        heard(c, sky, "abc123", "TEST12", 44.6, -72.4, alt=3048, course=90.0, speed=100.0)
        assert c.put("/api/tak-tracks", json={"aircraft": {"km": -1}}, headers=H).status_code == 400
        v = put(c, {"aircraft": {"on": True}})
        assert names(v) == ["TEST12"] and v["here"] and 13 < v["shown"][0]["km"] < 14.5 and v["sources"]["aircraft"]["radios"] == [{"id": sky, "label": "Sky", "state": "off"}]
        ev = things(c)["ac.abc123"]
        assert ev.get("type") == "a-n-A-C-F" and ev.find("detail/track").get("speed") == "100.00" and "Altitude 10,000 ft." in ev.find("detail/remarks").text
        assert c.get("/api/tak", headers=H).json()["things"] == [{"plugin": "tak-tracks", "things": 1, "contacts": 0}]
        assert put(c, {"aircraft": {"on": False}})["shown"] == [] and things(c) == {}
        v = c.post("/api/tak-tracks/feeds", json={"name": "Party", "url": ADDRESS, "on": True}, headers=H).json()
        assert v["feeds"][0]["host"] == "share.example.org" and "token-123" not in json.dumps(v)          # sealed through MeshFu from there too


# ---- tracker feeds
NOW = calendar.timegm((2026, 12, 12, 15, 0, 0))
KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <name>Share feed</name>
    <Folder>
      <name>Hiking party</name>
      <Placemark>
        <name>Robin Example</name>
        <TimeStamp><when>2026-12-12T14:00:00Z</when></TimeStamp>
        <ExtendedData>
          <Data name="Time UTC"><value>12/12/2026 2:00:00 PM</value></Data>
          <Data name="Time"><value>12/12/2026 9:00:00 AM</value></Data>
          <Data name="Name"><value>Robin E.</value></Data>
          <Data name="Elevation"><value>120.39 m from MSL</value></Data>
          <Data name="Velocity"><value>3.6 km/h</value></Data>
          <Data name="Course"><value>292.50° True</value></Data>
          <Data name="Valid GPS Fix"><value>True</value></Data>
          <Data name="In Emergency"><value>False</value></Data>
          <Data name="Text"><value>private words</value></Data>
        </ExtendedData>
        <Point><extrude>false</extrude><altitudeMode>absolute</altitudeMode><coordinates>-72.45,44.55,130.5</coordinates></Point>
      </Placemark>
      <Placemark><name>Robin Example</name><TimeStamp><when>2026-12-12T13:00:00Z</when></TimeStamp><Point><coordinates>-72.40,44.50,0</coordinates></Point></Placemark>
      <Placemark>
        <ExtendedData><Data name="Time UTC"><value>12/12/2026 1:30:15 PM</value></Data><Data name="Map Display Name"><value>Sam Sample</value></Data>
          <Data name="Elevation"><value>400 ft</value></Data><Data name="In Emergency"><value>True</value></Data></ExtendedData>
        <Point><coordinates>
          -72.60,44.40,55
        </coordinates></Point>
      </Placemark>
      <Placemark><name>No Time</name><Point><coordinates>-72.6,44.4</coordinates></Point></Placemark>
      <Placemark><name>Only A Date</name><TimeStamp><when>2026-12-12</when></TimeStamp><Point><coordinates>-72.6,44.4</coordinates></Point></Placemark>
      <Placemark><TimeStamp><when>2026-12-12T14:00:00Z</when></TimeStamp><Point><coordinates>-72.6,44.4</coordinates></Point></Placemark>
      <Placemark><name>No Fix</name><TimeStamp><when>2026-12-12T14:00:00Z</when></TimeStamp>
        <ExtendedData><Data name="Valid GPS Fix"><value>False</value></Data></ExtendedData><Point><coordinates>-72.6,44.4</coordinates></Point></Placemark>
      <Placemark><name>Nowhere</name><TimeStamp><when>2026-12-12T14:00:00Z</when></TimeStamp><Point><coordinates>-720,44.4</coordinates></Point></Placemark>
      <Placemark><name>Null Island</name><TimeStamp><when>2026-12-12T14:00:00Z</when></TimeStamp><Point><coordinates>0,0</coordinates></Point></Placemark>
      <Placemark><name>Tomorrow</name><TimeStamp><when>2026-12-13T14:00:00Z</when></TimeStamp><Point><coordinates>-72.6,44.4</coordinates></Point></Placemark>
      <Placemark><name>Robin Example</name><LineString><coordinates>-72.4,44.5,0 -72.45,44.55,0</coordinates></LineString></Placemark>
    </Folder>
  </Document>
</kml>""".encode()
GEOJSON = json.dumps({"type": "FeatureCollection", "features": [
    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-72.45, 44.55, 210.0]}, "properties": {"name": "Robin Example", "time": "2026-12-12T14:00:00+01:00", "course": 90, "speed": 12}},
    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-72.40, 44.50]}, "properties": {"name": "Robin Example", "timestamp": NOW - 3600, "heading": 45.5}},
    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-72.6, 44.4, 12]}, "properties": {"title": "Sam Sample", "t": (NOW - 1800) * 1000}},
    {"type": "Feature", "geometry": {"type": "LineString", "coordinates": [[-72.4, 44.5], [-72.5, 44.6]]}, "properties": {"name": "A line", "time": "2026-12-12T14:00:00Z"}},
    {"type": "Feature", "geometry": {"type": "Point", "coordinates": ["x", 44.4]}, "properties": {"name": "Bad place", "time": "2026-12-12T14:00:00Z"}},
    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-72.6, 44.4]}, "properties": {"name": "No time", "time": "yesterday"}},
    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-72.6, 44.4]}, "properties": {"name": True, "time": "2026-12-12T14:00:00Z"}},
    {"type": "Feature", "geometry": None, "properties": {"name": "Nothing"}},
    "not a feature", 7, None]}).encode()


def test_the_feed_parser_on_kml_and_geojson():
    got = F.parse(KML, NOW)
    assert got["kind"] == "kml" and got["seen"] == 10 and got["left_out"] == {"no_name": 1, "no_time": 2, "future": 1, "bad_position": 3, "more_names": 0}
    assert got["points"] == [
        {"name": "Robin Example", "t": NOW - 3600, "lat": 44.55, "lon": -72.45, "alt": 130.5, "course": 292.5, "speed": 1.0, "emergency": False},     # the newest of its two points
        {"name": "Sam Sample", "t": NOW - 5385, "lat": 44.4, "lon": -72.6, "alt": None, "course": None, "speed": None, "emergency": True}]       # no absolute altitude, and feet are not meters
    assert "private words" not in json.dumps(got)                                             # what a person wrote is not read
    got = F.parse(GEOJSON, NOW)
    assert got["kind"] == "geojson" and got["seen"] == 6 and got["left_out"] == {"no_name": 1, "no_time": 1, "future": 0, "bad_position": 1, "more_names": 0}
    assert got["points"] == [
        {"name": "Sam Sample", "t": NOW - 1800, "lat": 44.4, "lon": -72.6, "alt": 12.0, "course": None, "speed": None, "emergency": False},
        {"name": "Robin Example", "t": NOW - 3600, "lat": 44.5, "lon": -72.4, "alt": None, "course": 45.5, "speed": None, "emergency": False}]   # a speed has no unit: not read
    one = json.dumps({"type": "Feature", "geometry": {"type": "Point", "coordinates": [-72.5, 44.5]}, "properties": {"callsign": "Solo", "when": "2026-12-12 14:59"}}).encode()
    assert [(p["name"], p["t"]) for p in F.parse(one, NOW)["points"]] == [("Solo", NOW - 60)]
    assert F.parse(b"[1, 2, 3]", NOW)["points"] == [] and F.parse(b'\xef\xbb\xbf {"type": "FeatureCollection", "features": []}', NOW)["seen"] == 0
    # times
    for text, want in (("2026-12-12T15:00:00Z", NOW), ("2026-12-12T15:00:00.123Z", NOW), ("2026-12-12T16:00:00+01:00", NOW), ("2026-12-12T09:30:00-0530", NOW), ("2026-12-12 15:00:00", NOW),
                       ("2026-12-12T15:00Z", NOW), (NOW, NOW), (NOW * 1000, NOW), (float(NOW), NOW)):
        assert F.read_time(text) == want, text
    for bad in ("2026-12-12", "2026-13-12T15:00:00Z", "2026-02-30T15:00:00Z", "12/12/2026 3:00:00 PM", "soon", "", None, True, 12, -5, 1e20, [NOW], {"t": NOW}):
        assert F.read_time(bad) is None, bad
    assert F.read_time("12/12/2026 3:00:00 PM", utc_us=True) == NOW and F.read_time("12/12/2026 12:00:00 AM", utc_us=True) == NOW - 15 * 3600
    assert F.read_time("12/12/2026 13:00:00 PM", utc_us=True) is None


def test_the_feed_parser_refuses_what_is_not_a_feed_and_stays_within_bounds():
    laughs = b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">]><kml><Placemark><name>&lol2;</name></Placemark></kml>'
    for bad, why in ((b"", "empty"), (b"   \n", "empty"), (b"hello", "neither"), (b"<html><body><p>Sign in</p></body></html>", "not KML"), (b"<kml><Document>", "not readable KML"),
                     (b"<notes><Placemark>", "neither"), (laughs, "document type"), (b"<kml><!ENTITY x 'y'></kml>", "document type"), (b"PK\x03\x04zipped", "KMZ"),
                     (b'{"type": "Topology"}', "not GeoJSON"), (b'{"type": "FeatureCollection", "features": 5}', "not GeoJSON"), (b'{"type": "FeatureCollection"', "neither"),
                     (b"\xff\xfe<\x00k\x00m\x00l\x00>\x00", "neither"), (b"<\x00k\x00m\x00l\x00>\x00", "neither"), (b"<kml>" + b" " * F.MOST_BYTES, "larger"),
                     (b"[" * 100000 + b"]" * 100000, "neither"), ("<kml></kml>", "not a document"), (None, "not a document")):
        with pytest.raises(F.FeedError) as e:
            F.parse(bad, NOW)
        assert why in str(e.value), (bad[:40] if bad else bad, str(e.value))
    assert F.parse(b"<kml><Document></Document></kml>", NOW)["points"] == []
    # the names kept and the points looked at are bounded
    many = json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-72.5, 44.5]}, "properties": {"name": "Tracker %d" % i, "time": NOW - i}} for i in range(F.MOST_NAMES + 50)]}).encode()
    got = F.parse(many, NOW)
    assert len(got["points"]) == F.MOST_NAMES and got["left_out"]["more_names"] == 50 and got["points"][0]["name"] == "Tracker 0"
    flood = ("<kml>" + "<Placemark><name>One</name><TimeStamp><when>2026-12-12T14:00:00Z</when></TimeStamp><Point><coordinates>-72.5,44.5</coordinates></Point></Placemark>" * (F.MOST_POINTS + 10) + "</kml>").encode()
    got = F.parse(flood, NOW)
    assert got["seen"] == F.MOST_POINTS and len(got["points"]) == 1
    assert len(F.parse(json.dumps({"type": "Feature", "geometry": {"type": "Point", "coordinates": [-72.5, 44.5]}, "properties": {"name": "x" * 500, "time": NOW}}).encode(), NOW)["points"][0]["name"]) == 60
    # addresses: https only, a host, nobody signed in with
    assert F.check_address("  " + ADDRESS + " ") == ADDRESS and F.host_of(ADDRESS) == "share.example.org" and F.check_address("HTTPS://Share.Example.org:8443/f.kml")
    for bad in ("http://share.example.org/feed.kml", "ftp://share.example.org/feed.kml", "file:///etc/hostname", "share.example.org/feed.kml", "https://", "https:///feed.kml",
                "https://user:secret@share.example.org/feed", "https://user@share.example.org/feed", "https://share.example.org/a b", "https://share.example.org/" + "x" * 1000,
                "https://share.example.org:port/x", "javascript:alert(1)", "", None, 5, ["https://share.example.org/x"]):
        with pytest.raises(F.FeedError):
            F.check_address(bad)


def test_tracker_feeds_are_fetched_only_as_set_and_shown_honestly(server):
    c = hold(server)
    now = time.time()
    c.served["body"] = kml(("Robin Example", now - 3600, 44.55, -72.45), ("Sam Sample", now - 60, 44.6, -72.6), ("Long Gone", now - 3 * 86400, 44.5, -72.5), ("Far Away", now - 60, 10.0, 20.0))
    ok = {"name": "Party", "url": ADDRESS}
    for bad in (dict(ok, url="http://share.example.org/feed.kml"), dict(ok, url="https://user:secret@share.example.org/feed"), dict(ok, name=""), {"name": "Party"}, dict(ok, minutes=1),
                dict(ok, minutes=1441), dict(ok, minutes="5"), dict(ok, on="yes"), dict(ok, ours=1), dict(ok, url="file:///etc/hostname")):
        assert c.post("/api/tak-tracks/feeds", json=bad, headers=H).status_code == 400, bad
    v = c.post("/api/tak-tracks/feeds", json=dict(ok, minutes=5), headers=H).json()
    fid = v["added"]
    assert v["feeds"] == [{"id": fid, "name": "Party", "on": False, "ours": False, "minutes": 5, "fetched": None, "ok": None, "note": "", "names": 0, "host": "share.example.org"}]   # it starts disabled
    assert c.post("/api/tak-tracks/feeds", json=dict(ok, name="party"), headers=H).status_code == 400                    # that name is taken
    # the address can carry the feed's secret: sealed where it is kept, and never given back
    kept = c.t.ctx.db().execute("SELECT value FROM kv WHERE key='conf'").fetchone()[0]
    assert "token-123" not in kept and "token-123" not in json.dumps(v) and "share.example.org" in kept
    put(c, {"trackers": {"on": True}})
    assert c.t.fetch_due() == 0 and c.calls == []                                                                         # its own switch is off
    v = c.put("/api/tak-tracks/feeds/%d" % fid, json={"on": True}, headers=H).json()
    assert v["feeds"][0]["on"] and c.t.fetch_due() == 1 and c.calls == [ADDRESS]
    v = put(c, {})
    feed = v["feeds"][0]
    assert feed["ok"] is True and feed["names"] == 4 and feed["note"] == "Points read: 4. Names: 4." and abs(feed["fetched"] - now) < 10
    assert names(v) == ["Robin Example", "Sam Sample"]                                 # within a day and 100 km; nearest first
    got = things(c)
    robin = got[K.thing_id("tr%d" % fid, "Robin Example")]
    assert robin.get("type") == "a-n-G-U-C" and robin.find("detail/contact").get("callsign") == "Robin Example" and robin.find("detail/track") is None
    words = robin.find("detail/remarks").text
    assert words.startswith("Tracker Robin Example. Position reported 60 min ago, at ") and 'Source: tracker feed "Party", fetched by MeshFu at ' in words
    assert [t["kind"] for t in v["shown"]] == ["Tracker", "Tracker"] and v["shown"][0]["from"] == "Party" and v["sources"]["trackers"] == {"found": 2, "shown": 2}
    # not asked again before its time
    assert c.t.fetch_due() == 0
    c.clock.add += 290
    assert c.t.fetch_due() == 0 and len(c.calls) == 1
    c.clock.add += 11
    assert c.t.fetch_due() == 1 and len(c.calls) == 2
    # marked as ours: friendly, and only then
    v = c.put("/api/tak-tracks/feeds/%d" % fid, json={"ours": True}, headers=H).json()
    assert {ev.get("type") for ev in things(c).values()} == {"a-f-G-U-C"} and [t["kind"] for t in v["shown"]] == ["Tracker (ours)"] * 2
    assert "Tracker Robin Example, one of ours." in things(c)[K.thing_id("tr%d" % fid, "Robin Example")].find("detail/remarks").text
    # no change makes the same address be asked twice within two minutes: off and on again, a shorter time, the address typed again
    other = "https://share.example.org/feed/Share/other"
    for body in ({"on": False}, {"on": True}, {"minutes": 2}, {"url": ADDRESS}, {"url": other}, {"url": ADDRESS}):
        v = c.put("/api/tak-tracks/feeds/%d" % fid, json=body, headers=H)
        assert v.status_code == 200 and c.t.fetch_due() == (1 if body == {"url": other} else 0), body
    assert c.calls[2:] == [other] and len(v.json()["shown"]) == 0                     # another address: what the old one said is forgotten
    c.clock.add += 121
    assert c.t.fetch_due() == 1 and c.calls[3:] == [ADDRESS]
    # the feed's server fails: said on the page, what was read before stays until it is too old, and the next try comes later each time
    c.served["status"] = 503
    c.clock.add += 121
    assert c.t.fetch_due() == 1
    v = put(c, {})
    assert v["feeds"][0]["ok"] is False and v["feeds"][0]["note"] == "The feed's server answered 503." and len(v["shown"]) == 2
    assert c.t.view(admin=False)["feeds"][0]["note"] == "The last fetch did not succeed." and "host" not in c.t.view(admin=False)["feeds"][0]
    c.clock.add += 121
    assert c.t.fetch_due() == 1                                                         # after its own time
    c.clock.add += 121
    assert c.t.fetch_due() == 0                                                         # the second failure in a row: twice its time
    c.clock.add += 121
    assert c.t.fetch_due() == 1 and len(c.calls) == 7
    # an answer that is not a feed
    c.served.update(status=200, body=b"<html><body><p>Sign in</p></body></html>")
    c.clock.add += 3601
    assert c.t.fetch_due() == 1 and "not KML" in c.get("/api/tak-tracks", headers=H).json()["feeds"][0]["note"]
    # what a fetch raises is said without the address
    def broken(url):
        raise OSError("could not reach %s" % url)
    c.t.fetch = broken
    c.clock.add += 3601
    assert c.t.fetch_due() == 1
    note = c.get("/api/tak-tracks", headers=H).json()["feeds"][0]["note"]
    assert note == "The feed could not be fetched (could not reach the address)." and "token-123" not in note
    # removed: its trackers go
    assert c.delete("/api/tak-tracks/feeds/%d" % fid, headers=H).json()["feeds"] == [] and things(c) == {}
    assert c.delete("/api/tak-tracks/feeds/%d" % fid, headers=H).status_code == 404 and c.put("/api/tak-tracks/feeds/999", json={"on": True}, headers=H).status_code == 404
    r = c.post("/api/tak-tracks/feeds", json=dict(ok, name="Too often", minutes=1), headers=H)
    assert r.status_code == 400 and r.json()["detail"] == "The number of minutes between fetches must be a whole number from 2 to 1440."    # one whole sentence
    for i in range(20):
        assert c.post("/api/tak-tracks/feeds", json={"name": "Feed %d" % i, "url": "https://share.example.org/%d.kml" % i}, headers=H).status_code == 200
    r = c.post("/api/tak-tracks/feeds", json={"name": "One more", "url": "https://share.example.org/more.kml"}, headers=H)
    assert r.status_code == 400 and r.json()["detail"] == "At most 20 tracker feeds can be added."
    # what a feed's note says was left out: each count with its own words
    c.t.fetch = lambda url: (200, {}, KML)
    assert c.t._fetch_one({"id": 99, "minutes": 10}, ADDRESS, 0, NOW)["note"] == (
        "Points read: 10. Names: 2. Left out: 1 without a name, 2 without a readable time, 1 with a time in the future, 3 without a usable position.")
    many = json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-72.5, 44.5]}, "properties": {"name": "Tracker %d" % i, "time": NOW - i}} for i in range(F.MOST_NAMES + 5)]}).encode()
    c.t.fetch = lambda url: (200, {}, many)
    assert c.t._fetch_one({"id": 99, "minutes": 10}, ADDRESS, 0, NOW)["note"] == "Points read: 205. Names: 200. Left out: 5 over the limit of names per feed."


def test_a_feed_that_answers_too_slowly_does_not_hold_up_the_others(server, monkeypatch):
    c = hold(server)
    monkeypatch.setattr(sys.modules[type(c.t).__module__], "FETCH_S", 0.3)
    slow, quick, gate = "https://slow.example.org/feed.kml", "https://quick.example.org/feed.kml", threading.Event()

    def fetch(url):
        c.calls.append(url)
        if url == slow:
            gate.wait(20)                                                  # a server that does not finish its answer
        return 200, {}, kml(("Robin Example", time.time() - 60, 44.55, -72.45))
    c.t.fetch = fetch
    try:
        for name, url in (("Slow", slow), ("Quick", quick)):
            assert c.post("/api/tak-tracks/feeds", json={"name": name, "url": url, "on": True}, headers=H).status_code == 200
        put(c, {"trackers": {"on": True}})
        assert c.t.fetch_due() == 2 and c.calls == [slow, quick]
        feeds = {f["name"]: f for f in put(c, {})["feeds"]}
        assert feeds["Slow"]["ok"] is False and "took longer" in feeds["Slow"]["note"] and feeds["Quick"]["ok"] is True and feeds["Quick"]["names"] == 1
        c.clock.add += 4000                                                # both are due again; the slow one's fetch is still open
        assert c.t.fetch_due() == 1 and c.calls == [slow, quick, quick]
    finally:
        gate.set()
    time.sleep(0.3)
    c.clock.add += 4000
    assert c.t.fetch_due() == 2 and {f["name"]: f["ok"] for f in c.get("/api/tak-tracks", headers=H).json()["feeds"]} == {"Slow": True, "Quick": True}


# ---- the page's notes, permissions and roles
def test_the_page_is_told_when_a_source_has_no_plugin_or_no_radio(server):
    c = hold(server)
    v = c.get("/api/tak-tracks", headers=H).json()
    for s in ("aircraft", "ships", "aprs"):
        assert v["sources"][s] == {"found": 0, "shown": 0, "plugin": False, "radios": []}              # neither plugin is enabled on this server
    assert v["sources"]["trackers"] == {"found": 0, "shown": 0} and v["missing"] == [] and v["running"] and v["here"]
    assert c.put("/api/plugins/v2/radio-traffic", json={"enabled": True}, headers=H).json()["enabled"]
    v = c.get("/api/tak-tracks", headers=H).json()
    assert v["sources"]["aircraft"]["plugin"] and v["sources"]["ships"]["plugin"] and not v["sources"]["aprs"]["plugin"]
    assert v["sources"]["aircraft"]["radios"] == []                                                      # the plugin is there, a radio is not
    sky = radio(c, "adsb", "Sky")
    v = c.get("/api/tak-tracks", headers=H).json()
    assert v["sources"]["aircraft"]["radios"] == [{"id": sky, "label": "Sky", "state": "off"}] and v["sources"]["ships"]["radios"] == []
    assert c.put("/api/plugins/v2/radio-aprs", json={"enabled": True}, headers=H).json()["enabled"]
    assert c.get("/api/tak-tracks", headers=H).json()["sources"]["aprs"]["plugin"]


def test_without_its_optional_permissions_it_says_what_is_missing_and_asks_for_nothing(tmp_path):
    c = hold(start(tmp_path, optional=[]))
    try:
        c.put("/api/location", json={"lat": HERE[0], "lon": HERE[1]}, headers=H)
        sky = radio(c, "adsb", "Sky")
        heard(c, sky, "abc123", "TEST12", 44.6, -72.4)
        c.post("/api/tak-tracks/feeds", json={"name": "Party", "url": ADDRESS, "on": True}, headers=H)
        assert c.get("/api/tak-tracks", headers=H).json()["missing"] == []                              # nothing is enabled, so nothing is needed
        v = put(c, {"aircraft": {"on": True}, "trackers": {"on": True}})
        assert [m.split("(")[1].rstrip(")") for m in v["missing"]] == ["nodes:read", "positions:read", "location:read", "internet:fetch"]
        assert v["shown"] == [] and v["here"] is False and c.t.fetch_due() == 0 and c.calls == []
        assert "may not fetch" in c.get("/api/tak-tracks", headers=H).json()["feeds"][0]["note"]
        # it never asked MeshFu for what it was not given
        assert not [a for a in c.s.audit_list() if a["who"] == "tak-tracks" and a["what"] == "permission denied"]
        # allowed to read the nodes, but not this server's position: a distance limit shows nothing, no limit shows the track
        assert c.put("/api/plugins/v2/tak-tracks", json={"enabled": True, "optional": ALL[:2]}, headers=H).json()["enabled"]
        v = put(c, {})
        assert v["shown"] == [] and [m.split("(")[1].rstrip(")") for m in v["missing"]] == ["location:read", "internet:fetch"]
        v = put(c, {"aircraft": {"km": 0}, "trackers": {"km": 0}})
        assert names(v) == ["TEST12"] and v["shown"][0]["km"] is None and [m.split("(")[1].rstrip(")") for m in v["missing"]] == ["internet:fetch"]
    finally:
        c.__exit__(None, None, None)


def test_settings_are_checked_and_only_an_administrator_changes_them(server):
    c = hold(server)
    for bad in ({"most": 0}, {"most": 1001}, {"most": "many"}, {"aircraft": {"km": -1}}, {"aircraft": {"km": 1.5}}, {"aircraft": {"km": 20001}}, {"aircraft": {"minutes": 0}},
                {"ships": {"minutes": 10081}}, {"ships": {"on": "yes"}}, {"ships": {"most": 0}}, {"aprs": {"radios": "ap1"}}, {"aprs": {"radios": ["bad id!"]}}, {"aprs": {"radios": [5]}},
                {"aircraft": 5}, {"trackers": {"km": None}}, {"trackers": {"minutes": True}}):
        r = c.put("/api/tak-tracks", json=bad, headers=H)
        assert r.status_code == 400 and r.json()["detail"], bad
    # each refusal is one whole sentence for its setting, the same whether the number is not whole or out of range
    for bad, said in (({"most": 1001}, "The maximum number of tracks shown in total must be a whole number from 1 to 1000."),
                      ({"most": 2.5}, "The maximum number of tracks shown in total must be a whole number from 1 to 1000."),
                      ({"aircraft": {"km": -1}}, "The distance limit in kilometers must be a whole number from 0 to 20000."),
                      ({"ships": {"minutes": 10081}}, "The time limit in minutes must be a whole number from 1 to 10080."),
                      ({"trackers": {"minutes": True}}, "The time limit in minutes must be a whole number from 1 to 10080."),
                      ({"ships": {"most": 0}}, "The maximum number of tracks shown from one source must be a whole number from 1 to 1000.")):
        assert c.put("/api/tak-tracks", json=bad, headers=H).json()["detail"] == said, bad
    before = c.get("/api/tak-tracks", headers=H).json()["conf"]
    assert before["aircraft"] == {"on": False, "radios": [], "km": 100, "minutes": 5, "most": 300} and before["trackers"] == {"on": False, "km": 100, "minutes": 1440, "most": 300}
    v = put(c, {"most": 50, "aircraft": {"km": 25, "radios": ["ac2", "ac1", "ac2"]}, "trackers": {"minutes": 90}, "unknown": {"on": True}})
    assert v["conf"]["most"] == 50 and v["conf"]["aircraft"] == {"on": False, "radios": ["ac1", "ac2"], "km": 25, "minutes": 5, "most": 300} and v["conf"]["trackers"]["minutes"] == 90
    c.post("/api/tak-tracks/feeds", json={"name": "Party", "url": ADDRESS}, headers=H)
    c.post("/api/accounts", json={"name": "vic", "role": "viewer", "password": "viewer pass"}, headers=H)
    c.post("/api/accounts", json={"name": "opal", "role": "operator", "password": "operator pass"}, headers=H)
    for name, pw in (("vic", "viewer pass"), ("opal", "operator pass")):
        p = TestClient(c.app)
        assert p.post("/api/login", json={"name": name, "password": pw}).status_code == 200
        seen = p.get("/api/tak-tracks")
        assert seen.status_code == 200 and seen.json()["conf"]["most"] == 50 and "host" not in seen.json()["feeds"][0] and "example.org" not in seen.text     # everyone reads; not where a feed is
        assert p.put("/api/tak-tracks", json={"aircraft": {"on": True}}).status_code == 403
        assert p.post("/api/tak-tracks/feeds", json={"name": "Mine", "url": "https://share.example.org/mine.kml"}).status_code == 403
        assert p.put("/api/tak-tracks/feeds/1", json={"on": True}).status_code == 403 and p.delete("/api/tak-tracks/feeds/1").status_code == 403
    assert TestClient(c.app).get("/api/tak-tracks").status_code == 401                                   # nobody who is not signed in
    assert c.get("/api/tak-tracks", headers=H).json()["conf"]["aircraft"]["on"] is False
    said = [a["detail"] for a in c.s.audit_list() if a["who"].endswith("(tak-tracks)")]
    assert any("settings changed: most, aircraft, trackers" in w for w in said) and any("tracker feed added (Party)" in w for w in said)
    # the settings last through a restart of the plugin's server part
    again = c.app.state.phost.ctxs["tak-tracks"].tracks.conf()
    assert again["most"] == 50 and again["trackers"]["feeds"][0]["name"] == "Party" and again["trackers"]["feeds"][0]["url"] != ADDRESS
