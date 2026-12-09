import json, socket, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
import pytest
from mfdrv_traffic import traffic as T
from meshfu.drivers.base import RadioError
from conftest import driver_class as load

AIRCRAFT = {"now": 1.0, "aircraft": [
    {"hex": "abc123", "flight": "TEST12  ", "lat": 39.5, "lon": -98.5, "alt_baro": 35000, "gs": 440.5, "track": 271.3, "squawk": "1200", "seen_pos": 1.2, "rssi": -12.5, "t": "B738"},
    {"hex": "~def456", "lat": 39.6, "lon": -98.6, "alt_baro": "ground", "seen_pos": 3},
    {"hex": "old001", "lat": 39.7, "lon": -98.7, "seen_pos": 300},                       # its position is stale
    {"hex": "nopos1", "flight": "NOPOS"}]}
SHIPS = {"ships": [{"mmsi": 366999001, "shipname": "TEST VESSEL", "lat": 41.5, "lon": -71.3, "speed": 8.4, "cog": 182.0, "heading": 511, "shiptype": 70}, {"mmsi": 1, "lat": 91, "lon": 181}]}


def test_reading_the_decoders_documents():
    rows = T.aircraft_rows(AIRCRAFT)
    assert [r[0] for r in rows] == ["abc123", "def456"] and rows[0][1] == "TEST12" and rows[0][4] == 10668 and rows[1][4] == 0
    assert rows[0][6] == {"speed_kn": 440.5, "track": 271.3, "squawk": 1200.0}
    ships = T.ship_rows(SHIPS)
    assert len(ships) == 1 and ships[0][0] == "366999001" and ships[0][1] == "TEST VESSEL" and ships[0][6] == {"speed_kn": 8.4, "track": 182.0}
    assert T.AdsbDriver.parse("adsb:http://127.0.0.1:8080/data/aircraft.json") == ("json", "http://127.0.0.1:8080/data/aircraft.json")
    assert T.AdsbDriver.parse("adsb:sbs:10.0.0.9:30003") == ("sbs", ("10.0.0.9", 30003)) and T.AisDriver.parse("ais:udp:10110") == ("udp", ("", 10110))
    for bad in ("adsb:nope:x:1", "ais:tcp:host", "tcp:host:1"):
        with pytest.raises(RadioError):
            T.AisDriver.parse(bad) if bad.startswith("ais") else T.AdsbDriver.parse(bad)
    assert load("adsb") is T.AdsbDriver and load("ais") is T.AisDriver


def collect(driver_class, conn, until, seconds=10):
    events = []
    d = driver_class(conn, lambda ev, data=None: events.append((ev, data)))
    d.start()
    end = time.time() + seconds
    while time.time() < end and not until(events):
        time.sleep(0.05)
    d.stop()
    return events


def facts(events, kind):
    return [f for ev, data in events if ev == "packet" for f in data["facts"] if f["fact"] == kind]


def test_aircraft_from_a_decoder_page(monkeypatch):
    monkeypatch.setattr(T, "POLL_S", 0.1)

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(AIRCRAFT).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        ev = collect(T.AdsbDriver, "adsb:http://127.0.0.1:%d/data/aircraft.json" % srv.server_port, lambda e: len(facts(e, "position")) >= 2)
    finally:
        srv.shutdown()
    pos = facts(ev, "position")
    assert {p["node_id"] for p in pos} == {"abc123", "def456"} and len(pos) == 2                       # read many times, told once: nothing moved
    node = next(f for f in facts(ev, "node") if f.get("long_name") == "TEST12")
    assert node["role"] == "aircraft" and node["hw"] == "B738"
    assert all(data.get("nolog") for e, data in ev if e == "packet") and any(e == "status" and d["state"] == "connected" for e, d in ev)


def test_ships_from_sentences_over_tcp():
    lines = [b"!AIVDM,1,1,,A,15M67FC000G?ufbE`FepT@3n00Sa,0*5C\r\n",                                    # a position report
             b"!AIVDM,2,1,3,B,55P5TL01VIaAL@7WKO@mBplU@<PDhh000000001S;AJ::4A80?4i@E53,0*3E\r\n", b"!AIVDM,2,2,3,B,1@0000000000000,2*55\r\n"]   # a name, in two parts
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)

    def serve():
        c, _ = srv.accept()
        for l in lines:
            c.sendall(l)
        time.sleep(3); c.close()
    threading.Thread(target=serve, daemon=True).start()
    ev = collect(T.AisDriver, "ais:tcp:127.0.0.1:%d" % srv.getsockname()[1], lambda e: facts(e, "position") and any(f.get("long_name") for f in facts(e, "node") if f.get("long_name") and not f["long_name"].isdigit()))
    srv.close()
    pos = facts(ev, "position")
    assert len(pos) == 1 and pos[0]["node_id"] == "366053209" and abs(pos[0]["lat"] - 37.8) < 0.1 and abs(pos[0]["lon"] + 122.34) < 0.1
    assert any(f.get("role") == "ship" for f in facts(ev, "node")) and any("MT.MITCHELL" in (f.get("long_name") or "") for f in facts(ev, "node"))


def test_meshcom_messages_and_listening():
    from mfdrv_meshcom import meshcom_driver as M
    m = M.read_json({"type": "msg", "src": "ab1cde-7,xy2z-11", "dst": "20", "msg": "net check-in{042", "snr": 6.5, "rssi": -101, "msg_id": "5F1A"}, now=1.0)
    msg = next(f for f in m["facts"] if f["fact"] == "message")
    assert m["src"] == "AB1CDE-7" and m["hops"] == 1 and m["channel"] == 20 and msg["text"] == "net check-in" and m["info"] == {"relays": ["XY2Z-11"]}
    assert M.read_json({"type": "msg", "src": "AB1CDE-7", "dst": "*", "msg": "hi"})["channel"] == 0
    direct = M.read_json({"type": "msg", "src": "AB1CDE-7", "dst": "XY2Z-1", "msg": "private"})
    assert direct["dst"] == "XY2Z-1" and not [f for f in direct["facts"] if f["fact"] == "message"]              # between two other stations: logged only
    p = M.read_json({"type": "pos", "src": "AB1CDE-7", "lat": 33.5, "lat_dir": "S", "long": 70.6, "long_dir": "W", "alt": 520, "batt": 87})
    pos = next(f for f in p["facts"] if f["fact"] == "position")
    assert (pos["lat"], pos["lon"], pos["alt"]) == (-33.5, -70.6, 520) and any(f.get("battery") == 87 for f in p["facts"])
    assert M.read_json({"type": "tele", "src": "AB1CDE-7", "temp": 21.5, "hum": 40})["facts"][-1]["values"] == {"temp": 21.5, "hum": 40}
    for bad in ({"type": "msg", "src": "not a call sign!", "msg": "x"}, {"type": "other", "src": "AB1CDE"}, {"type": "pos", "src": "AB1CDE", "lat": 0, "long": 0}, "text"):
        r = M.read_json(bad)
        assert r is None or not [f for f in r["facts"] if f["fact"] == "position"]
    assert M.parse_conn("meshcom:udp:1799") == 1799
    with pytest.raises(RadioError):
        M.parse_conn("meshcom:tcp:1")
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    events = []
    d = M.MeshComDriver("meshcom:udp:%d" % port, lambda ev, data=None: events.append((ev, data)))
    d.start()
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    out.sendto(json.dumps({"type": "msg", "src": "AB1CDE-7", "dst": "20", "msg": "hello group"}).encode(), ("127.0.0.1", port)); out.sendto(b"not json", ("127.0.0.1", port))
    end = time.time() + 5
    while time.time() < end and not facts(events, "message"):
        time.sleep(0.05)
    assert facts(events, "message")[0]["text"] == "hello group" and [c["name"] for c in d.channels()] == ["All stations (*)", "Group 20"]
    with pytest.raises(RadioError):
        d.send_text("x")
    d.stop()


def test_meshcom_a_call_sign_switches_sending_on():
    from mfdrv_meshcom import meshcom_driver as M
    with pytest.raises(RadioError):
        M.MeshComDriver("meshcom:udp:1", lambda *a: None, {"call": "WRXX123"}).start()          # GMRS: not on an amateur network
    with pytest.raises(RadioError):
        M.MeshComDriver("meshcom:udp:1", lambda *a: None, {"call": "nonsense!"}).start()
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    node = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); node.bind(("127.0.0.1", 0)); node.settimeout(5)
    events = []
    d = M.MeshComDriver("meshcom:udp:%d" % port, lambda ev, data=None: events.append((ev, data)), {"call": "w1aw-7", "node_port": node.getsockname()[1]})
    d.start()
    try:
        assert "direct" in d.capabilities and d.me["id"] == "W1AW-7"
        with pytest.raises(RadioError):
            d.send_text("before the node has spoken")                       # its address is not known yet
        node.sendto(json.dumps({"type": "msg", "src": "AB1CDE-7", "dst": "W1AW-7", "msg": "for you"}).encode(), ("127.0.0.1", port))
        end = time.time() + 5
        while time.time() < end and not facts(events, "message"):
            time.sleep(0.05)
        assert facts(events, "message")[0]["peer"] == "AB1CDE-7"             # addressed to us: a direct conversation
        d.send_text("hello all")
        d.send_text("for the group", channel=20)
        d.send_text("back to you", peer="ab1cde-7")
        got = [json.loads(node.recv(2048)) for _ in range(3)]
        assert got == [{"type": "msg", "dst": "*", "msg": "hello all"}, {"type": "msg", "dst": "20", "msg": "for the group"},
                       {"type": "msg", "dst": "AB1CDE-7", "msg": "back to you"}]
        with pytest.raises(RadioError):
            d.send_text("x" * 151)
    finally:
        d.stop(); node.close()
