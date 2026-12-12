"""APRS, SMS and Iridium radio types, each against a stand-in for the thing it talks to."""
import json, os, socket, stat, threading, time

import pytest
from mfdrv_aprs.aprs_driver import AprsDriver, ax25_encode, ax25_to_line, kiss_frames, kiss_wrap, read_line
from meshfu.drivers.base import RadioError
from mfdrv_iridium.iridium_driver import IridiumDriver, parse_sbdix
from mfdrv_sms.sms_driver import SmsDriver


def facts(pkt, kind):
    return [f for f in pkt["facts"] if f["fact"] == kind]


def wait(test, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        if test():
            return True
        time.sleep(0.05)
    return False


# ---- APRS
def test_aprs_positions():
    p = facts(read_line("N0CALL-9>APRS,WIDE1-1*,WIDE2-1:!4903.50N/07201.75W-Test /A=001234"), "position")[0]
    assert (round(p["lat"], 4), round(p["lon"], 4), p["alt"]) == (49.0583, -72.0292, 376)
    p = facts(read_line("N0CALL>APRS:@092345z4903.50S/07201.75E>"), "position")[0]
    assert p["lat"] < 0 and p["lon"] > 0
    p = facts(read_line("N0CALL>APRS:!/5L!!<*e7>7P["), "position")[0]                    # the compressed example of the APRS specification
    assert (round(p["lat"], 2), round(p["lon"], 2)) == (49.5, -72.75)
    p = facts(read_line("N0CALL-7>S32UVT,WIDE1-1:`(_fn\"Oj/"), "position")[0]            # Mic-E: 33 25.64 N, 112 07.74 W
    assert (round(p["lat"], 4), round(p["lon"], 4)) == (33.4273, -112.129)
    obj = read_line("N0CALL>APRS:;SHELTER  *092345z4903.50N/07201.75W-")
    assert facts(obj, "position")[0]["node_id"] == "SHELTER (N0CALL)" and len(facts(obj, "node")) == 2
    assert read_line("N0CALL>APRS,WIDE1-1*,WIDE2-2*,qAR,IGATE:!4903.50N/07201.75W-")["hops"] == 2
    assert read_line("not a packet") is None and read_line("N0CALL>APRS:>just a status")["kind"] == "other"


def test_aprs_messages():
    m = read_line("N0CALL-7>APRS::W1AW-5   :hello there{42", mine="W1AW-5")
    assert facts(m, "message")[0] == {"fact": "message", "direction": "rx", "peer": "N0CALL-7", "from_id": "N0CALL-7", "from_name": "N0CALL-7", "text": "hello there"}
    assert m["info"]["number"] == "42"
    other = read_line("N0CALL-7>APRS::K1ABC    :private{1", mine="W1AW-5")
    assert not facts(other, "message") and other["dst"] == "K1ABC"                        # not ours: logged, not shown
    b = read_line("N0CALL>APRS::BLN1     :Net at 1900")
    assert facts(b, "message")[0]["channel"] == 0 and facts(b, "message")[0]["text"] == "[BLN1] Net at 1900"
    a = read_line("N0CALL-7>APRS::W1AW-5   :ack7", mine="W1AW-5")
    assert facts(a, "ack")[0] == {"fact": "ack", "packet_id": "N0CALL-7:7", "ack": "delivered"}
    t = read_line("N0CALL>APRS:T#005,199,000,255,073,123,01101001")
    assert facts(t, "metric")[0]["values"]["analog_1"] == 199.0


def test_kiss_round_trip():
    frame = ax25_encode("W1AW-5", "APZMFU", ["WIDE1-1", "WIDE2-1"], ":N0CALL-7 :hi{3")
    buf = bytearray(b"\xc0" + kiss_wrap(frame) + kiss_wrap(frame)[:5])
    frames = kiss_frames(buf)
    assert len(frames) == 1 and ax25_to_line(frames[0]) == "W1AW-5>APZMFU,WIDE1-1,WIDE2-1::N0CALL-7 :hi{3"
    assert len(buf) == 4                                                                  # the unfinished frame waits for the rest
    odd = bytes([0xC0, 0xDB, 1, 2])
    assert kiss_frames(bytearray(kiss_wrap(frame[:14] + odd + frame[14:])))[0][14:18] == odd


class FakeIs:
    """A stand-in for an APRS-IS server: one client, what it sent, and lines to hand it."""
    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port, self.got, self.client = self.sock.getsockname()[1], [], None
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        self.client, _ = self.sock.accept()
        self.client.sendall(b"# stand-in server\r\n")
        buf = b""
        while True:
            try:
                data = self.client.recv(1024)
            except OSError:
                return
            if not data:
                return
            buf += data
            *lines, buf = buf.split(b"\n")
            self.got += [x.decode().strip() for x in lines]

    def say(self, line):
        self.client.sendall(line.encode() + b"\r\n")


def test_aprs_is_listens_without_a_call_sign():
    srv, events = FakeIs(), []
    d = AprsDriver("aprs:is:127.0.0.1:%d" % srv.port, lambda ev, data=None: events.append((ev, data)), {"filter": "p/N0", "transmit": True})
    d.start()
    try:
        assert wait(lambda: srv.got)
        import meshfu
        assert srv.got[0] == "user N0CALL pass -1 vers MeshFu %s filter p/N0" % meshfu.__version__
        assert "receive_only" in d.capabilities
        srv.say("N0CALL-9>APRS,qAR,IGATE:!4903.50N/07201.75W-")
        assert wait(lambda: any(ev == "packet" for ev, _ in events))
        pkt = next(data for ev, data in events if ev == "packet")
        assert pkt["via"] == "internet" and pkt["src"] == "N0CALL-9"
        with pytest.raises(RadioError):
            d.send_text("hi", peer="N0CALL-9")
        assert len(srv.got) == 1                                                          # nothing was sent
    finally:
        d.stop()


def test_aprs_call_sign_rules_and_passcode():
    import mfdrv_aprs.aprs_driver as A
    for c in ("W1AW", "W1AW-5", "KC1ABC", "2E0ABC", "VK2ABC-15"):
        assert A.call_kind(c) == "ham", c
    for c in ("WRXX123", "KAB1234"):
        assert A.call_kind(c) == "gmrs", c
    for c in ("", "N0CALL", "N0CALL-9", "W1AW-16", "ABCDEFG", "1234", "W1", "WA1ABCD"):
        assert A.call_kind(c) == "", c                                    # placeholders and malformed signs never send
    assert A.is_passcode("N0CALL") == "13023" and A.is_passcode("W1AW-5") == A.is_passcode("W1AW")      # the published APRS-IS formula
    assert A.gmrs_address("WRXX123") == "WRXX12-3"
    with pytest.raises(RadioError):
        AprsDriver("aprs:is:127.0.0.1:1", lambda *a: None, {"call": "not-a-call"}).start()


def test_aprs_a_call_sign_switches_sending_on_with_its_own_passcode():
    srv, events = FakeIs(), []
    d = AprsDriver("aprs:is:127.0.0.1:%d" % srv.port, lambda ev, data=None: events.append((ev, data)), {"call": "w1aw-5"})
    d.start()
    try:
        assert wait(lambda: srv.got and d.state == "connected")
        assert srv.got[0].startswith("user W1AW-5 pass %s vers MeshFu" % __import__("mfdrv_aprs.aprs_driver", fromlist=["x"]).is_passcode("W1AW"))
        assert "direct" in d.capabilities and "receive_only" not in d.capabilities
        d.send_text("hi", peer="N0CALL-7")
        assert wait(lambda: len(srv.got) == 2)
    finally:
        d.stop()


def test_aprs_is_messages_with_a_call_sign():
    srv, events = FakeIs(), []
    d = AprsDriver("aprs:is:127.0.0.1:%d" % srv.port, lambda ev, data=None: events.append((ev, data)), {"call": "w1aw-5", "passcode": "12345"})            # a passcode given by hand is used
    d.start()
    try:
        assert wait(lambda: srv.got and d.state == "connected")
        assert srv.got[0].startswith("user W1AW-5 pass 12345 vers MeshFu")
        sent = d.send_text("on my way", peer="n0call-7")
        assert wait(lambda: len(srv.got) == 2)
        assert srv.got[1] == "W1AW-5>APZMFU,TCPIP*::N0CALL-7 :on my way{%s" % sent["packet_id"].split(":")[1]
        srv.say("N0CALL-7>APRS::W1AW-5   :copy{9")
        assert wait(lambda: len(srv.got) == 3)
        assert srv.got[2] == "W1AW-5>APZMFU,TCPIP*::N0CALL-7 :ack9"                       # a numbered message is acknowledged
        with pytest.raises(RadioError):
            d.send_text("to everyone")
        with pytest.raises(RadioError):
            d.send_text("x" * 68, peer="N0CALL-7")
    finally:
        d.stop()


class FakeKiss:
    """A stand-in for a KISS modem over TCP: what MeshFu sent it, as text lines."""
    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port, self.lines = self.sock.getsockname()[1], []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        c, _ = self.sock.accept()
        buf = bytearray()
        while True:
            try:
                data = c.recv(1024)
            except OSError:
                return
            if not data:
                return
            buf += data
            self.lines += [ax25_to_line(f) for f in kiss_frames(buf)]


def test_gmrs_call_sign_sends_only_on_a_radio_modem():
    import mfdrv_aprs.aprs_driver as A
    with pytest.raises(RadioError):                                        # never on the internet service
        AprsDriver("aprs:is:127.0.0.1:1", lambda *a: None, {"call": "wrxx123"}).start()
    gm = {"call": "wrxx123", "station": "base1", "licensed": True, "transmit": True}
    modem = FakeKiss()
    d = AprsDriver("aprs:kiss:127.0.0.1:%d" % modem.port, lambda *a: None, {"gmrs": gm})      # settings saved before 0.9 still work
    d.start()
    try:
        assert wait(lambda: d.state == "connected") and d.me["id"] == "WRXX12-3"
    finally:
        d.stop()
    modem = FakeKiss()
    d = AprsDriver("aprs:kiss:127.0.0.1:%d" % modem.port, lambda *a: None, {"call": "wrxx123"})
    d.start()
    try:
        assert wait(lambda: d.state == "connected") and d.capabilities == ("channels", "direct") and d.me["id"] == "WRXX12-3"
        d.send_text("at the gate", peer="CAMP2")
        assert wait(lambda: modem.lines)
        assert modem.lines[0] == "WRXX12-3>APZMFU,WIDE1-1,WIDE2-1::CAMP2    :at the gate de WRXX123"        # the call sign in every text, no number to acknowledge
        with pytest.raises(RadioError) as e:
            d.send_text("again", peer="CAMP2")                              # not twice within thirty seconds
        assert "30 seconds" in str(e.value)
        with pytest.raises(RadioError):
            d.send_text("x" * (A.GMRS_TEXT + 1), peer="CAMP2")
        d._last_tx = 0
        d._heard("CAMP2>APRS::WRXX12-3:copy{7")
        time.sleep(0.3)
        assert len(modem.lines) == 1                                        # nothing is sent back unasked
    finally:
        d.stop()


# ---- SMS: a stand-in for mmcli that keeps its texts in a folder
FAKE_MMCLI = r'''#!/usr/bin/env python3
import json, os, sys
d = os.path.dirname(os.path.abspath(__file__))
a = sys.argv[1:]
open(os.path.join(d, "calls.log"), "a").write(json.dumps(a) + "\n")
box = json.load(open(os.path.join(d, "box.json")))
M = "/org/freedesktop/ModemManager1/Modem/0"
if a[0] == "-L":
    print(json.dumps({"modem-list": [M]}))
elif a[0] == "-m" and len(a) == 3 and a[2] == "-J":
    print(json.dumps({"modem": {"generic": {"own-numbers": ["+15550100"], "signal-quality": {"value": "71"}, "state": "registered"}}}))
elif a[0] == "-m" and a[2] == "--messaging-list-sms":
    print(json.dumps({"modem.messaging.sms": sorted(box)}))
elif a[0] == "-m" and a[2].startswith("--messaging-create-sms="):
    path = "/org/freedesktop/ModemManager1/SMS/%d" % (len(box) + 50)
    box[path] = {"content": {"number": "", "text": a[2]}, "properties": {"state": "unknown"}}
    json.dump(box, open(os.path.join(d, "box.json"), "w"))
    print("Successfully created new SMS: " + path)
elif a[0] == "-m" and a[2].startswith("--messaging-delete-sms="):
    box.pop(a[2].split("=", 1)[1], None)
    json.dump(box, open(os.path.join(d, "box.json"), "w"))
elif a[0] == "-s" and a[2] == "--send":
    print("successfully sent the SMS")
elif a[0] == "-s":
    print(json.dumps({"sms": box[a[1]]}))
else:
    sys.exit(1)
'''


@pytest.fixture
def modem(tmp_path, monkeypatch):
    tool = tmp_path / "mmcli"
    tool.write_text(FAKE_MMCLI)
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    box = {"/org/freedesktop/ModemManager1/SMS/1": {"content": {"number": "+15550123", "text": "are you ok?"}, "properties": {"state": "received"}},
           "/org/freedesktop/ModemManager1/SMS/2": {"content": {"number": "+15550999", "text": "win a prize"}, "properties": {"state": "received"}},
           "/org/freedesktop/ModemManager1/SMS/3": {"content": {"number": "+15550123", "text": "part one"}, "properties": {"state": "receiving"}}}
    (tmp_path / "box.json").write_text(json.dumps(box))
    monkeypatch.setenv("MESHFU_MMCLI", str(tool))
    monkeypatch.delenv("MESHFU_DATA", raising=False)                                      # what was read is kept only in memory here
    monkeypatch.delenv("MULTIMESH_DATA", raising=False)
    return tmp_path


def test_sms(modem):
    events = []
    d = SmsDriver("sms:mm", lambda ev, data=None: events.append((ev, data)), {"allow": ["+1 (555) 0123"], "delete_read": True})
    d.start()
    try:
        assert wait(lambda: len([1 for ev, _ in events if ev == "packet"]) == 2, 10)
        pkts = [data for ev, data in events if ev == "packet"]
        assert d.me["id"] == "+15550100"
        assert facts(pkts[0], "message")[0]["text"] == "are you ok?" and facts(pkts[0], "message")[0]["peer"] == "+15550123"
        assert not facts(pkts[1], "message") and pkts[1]["info"]["not_allowed"]           # a number not on the list is logged, not shown
        assert not facts(pkts[1], "node")                                                 # and does not become a node
        assert wait(lambda: len(json.loads((modem / "box.json").read_text())) == 1, 10)   # the delete follows the packet: give it its moment
        box = json.loads((modem / "box.json").read_text())
        assert sorted(k[-1] for k in box) == ["3"]                                        # read ones deleted as asked; the unfinished one left
        sent = d.send_text("I'm fine, \"home\" soon", peer="+15550123")
        calls = [json.loads(x) for x in (modem / "calls.log").read_text().splitlines()]
        create = next(c for c in calls if len(c) > 2 and c[2].startswith("--messaging-create-sms="))
        assert create[2] == "--messaging-create-sms=text=\"I'm fine, ”home” soon\",number='+15550123'"      # the apostrophe kept: the text stays in the 7-bit alphabet
        assert ["-s", "/org/freedesktop/ModemManager1/SMS/%s" % sent["packet_id"], "--send"] in calls
        with pytest.raises(RadioError):
            d.send_text("hello", peer="+15550999")                                        # not on the list
        with pytest.raises(RadioError):
            d.send_text("hello", peer="bob")
        assert d.action("signal") == "Signal 71%, registered"
        assert d.channels() == []
    finally:
        d.stop()
    # the allowed numbers as one group channel
    (modem / "calls.log").write_text("")
    box = {"/org/freedesktop/ModemManager1/SMS/7": {"content": {"number": "+15550123", "text": "at the bridge"}, "properties": {"state": "received"}}}
    (modem / "box.json").write_text(json.dumps(box))
    events = []
    d = SmsDriver("sms:mm", lambda ev, data=None: events.append((ev, data)), {"allow": ["+15550123", "+15550456"], "group": True})
    d.start()
    try:
        assert wait(lambda: any(ev == "packet" for ev, _ in events), 10)
        m = facts(next(data for ev, data in events if ev == "packet"), "message")[0]
        assert m["channel"] == 0 and "peer" not in m and m["from_id"] == "+15550123"
        ch = d.channels()[0]
        assert ch["private"] and ch["fp"] and ch["name"] == "Text group (2 numbers)"
        d.send_text("moving to camp 2", channel=0)
        calls = [json.loads(x) for x in (modem / "calls.log").read_text().splitlines()]
        made = [c[2] for c in calls if len(c) > 2 and c[2].startswith("--messaging-create-sms=")]
        assert [x.split("number=")[1] for x in made] == ["'+15550123'", "'+15550456'"]
    finally:
        d.stop()


# ---- Iridium: a stand-in for the modem on the serial port
class FakeModem:
    def __init__(self):
        self.out, self.sent, self.sky, self.waiting, self.mo, self.sessions = b"", [], True, ["RV at camp 2"], "", 0

    @property
    def in_waiting(self):
        return len(self.out)

    def write(self, data):
        line = data.decode().strip()
        self.sent.append(line)
        if line.startswith("AT+SBDWT="):
            self.mo = line[9:]
            answer = "OK"
        elif line == "AT+SBDIX":
            self.sessions += 1
            if not self.sky:
                answer = "+SBDIX: 32, 5, 2, 0, 0, 0\r\nOK"
            else:
                mt = 1 if self.waiting else 0
                self.now = self.waiting.pop(0) if mt else ""
                answer = "+SBDIX: 0, 6, %d, 3, %d, %d\r\nOK" % (mt, len(self.now), len(self.waiting))
        elif line == "AT+SBDRT":
            answer = "+SBDRT:\r\n%s\r\nOK" % self.now
        elif line == "AT+SBDD0":
            self.mo, answer = "", "0\r\nOK"
        elif line == "AT+CGSN":
            answer = "300234010753370\r\nOK"
        elif line == "AT+CSQ":
            answer = "+CSQ:4\r\nOK"
        else:
            answer = "OK"
        self.out += ("\r\n" + answer + "\r\n").encode()

    def read(self, n):
        chunk, self.out = self.out[:n], self.out[n:]
        return chunk

    def close(self):
        pass


def test_iridium():
    assert parse_sbdix("+SBDIX: 0, 12, 1, 4, 22, 0") == {"mo": 0, "momsn": 12, "mt": 1, "mtmsn": 4, "length": 22, "queued": 0}
    events, port = [], FakeModem()
    d = IridiumDriver("iridium:serial:/dev/ttyUSB7", lambda ev, data=None: events.append((ev, data)), {})
    d.start(port)
    try:
        assert d.channels()[0]["fp"] and d.channels()[0]["private"]
        assert d.me["id"] == "iridium-753370" and d.state == "connected" and "AT+SBDMTA=1" in port.sent
        assert port.sessions == 0                                                         # nothing that costs a credit happens by itself
        assert d.action("signal") == "Signal 4 of 5"
        sent = d.send_text("All well at camp")
        assert sent["ack"] == "delivered" and "AT+SBDWT=All well at camp" in port.sent and port.mo == ""
        msg = [f for ev, data in events if ev == "packet" for f in data["facts"] if f["fact"] == "message"]
        assert [m["text"] for m in msg] == ["RV at camp 2"]                               # the text that was waiting came down in the same session
        assert d.action("check") == "The mailbox is empty."
        port.sky = False
        with pytest.raises(RadioError) as e:
            d.send_text("anyone there")
        assert "Nothing was charged" in str(e.value) and port.mo == ""                    # and it does not go out later unasked
        assert d.action("check") == "No satellite answered. Nothing was charged."
        with pytest.raises(RadioError):
            d.send_text("x" * 121)
        with pytest.raises(RadioError):
            d.send_text("hi", peer="someone")
    finally:
        d.stop()


def test_aprs_through_the_server(tmp_path):
    from fastapi.testclient import TestClient
    from meshfu.api.app import create_app
    from meshfu.config import Config
    H = {"Authorization": "Bearer tok"}
    srv = FakeIs()
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        c.post("/api/kinds/aprs", json={}, headers=H)
        r = c.post("/api/radios", json={"protocol": "aprs", "conn": "aprs:is:127.0.0.1:%d" % srv.port, "options": {"call": "W1AW-5", "passcode": "12345"}}, headers=H).json()
        assert r["id"] == "ap1"
        assert wait(lambda: (c.get("/api/radios", headers=H).json()[0]["status"] or {}).get("state") == "connected", 10)
        assert "direct" in c.get("/api/radios", headers=H).json()[0]["about"]["capabilities"]
        srv.say("N0CALL-9>APRS,qAR,IGATE:!4903.50N/07201.75W-")
        srv.say("N0CALL-9>APRS::W1AW-5   :checking in{3")
        assert wait(lambda: any(n["node_id"] == "N0CALL-9" and n["lat"] for n in c.get("/api/radios/ap1/nodes", headers=H).json()))
        assert wait(lambda: [m["text"] for m in c.get("/api/radios/ap1/messages?peer=N0CALL-9", headers=H).json()] == ["checking in"])
        m = c.post("/api/radios/ap1/messages", json={"text": "copy", "peer": "N0CALL-9"}, headers=H).json()
        assert wait(lambda: any(x.endswith(":copy{%s" % m["packet_id"].split(":")[1]) for x in srv.got))
        srv.say("N0CALL-9>APRS::W1AW-5   :ack%s" % m["packet_id"].split(":")[1])
        assert wait(lambda: c.get("/api/radios/ap1/messages?peer=N0CALL-9", headers=H).json()[-1]["ack"] == "delivered")
        raw = c.app.state.store._one("SELECT options FROM radios")["options"]
        assert "12345" not in raw                                                         # the passcode is stored sealed


def test_mesh_channel_bridged_to_phones(modem, tmp_path):
    """The MeshSat-style gateway: a private mesh channel and the SMS group channel as the two ends of a bridge."""
    from fastapi.testclient import TestClient
    from meshfu.api.app import create_app
    from meshfu.config import Config
    H = {"Authorization": "Bearer tok"}
    (modem / "box.json").write_text("{}")
    with TestClient(create_app(Config(data_dir=str(tmp_path / "srv"), demo=True, token="tok"))) as c:
        mesh = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
        c.post("/api/kinds/sms", json={}, headers=H)
        sms = c.post("/api/radios", json={"protocol": "sms", "conn": "sms:mm", "options": {"allow": ["+15550123"], "group": True}}, headers=H).json()["id"]
        state = lambda rid: (next(r for r in c.get("/api/radios", headers=H).json() if r["id"] == rid)["status"] or {}).get("state")
        assert wait(lambda: state(mesh) == "connected" and state(sms) == "connected", 15)
        private = next(ch for ch in c.get("/api/radios/%s/channels" % mesh, headers=H).json() if ch["private"])
        b = c.post("/api/bridges", json={"a": {"radio": mesh, "index": private["index"]}, "b": {"radio": sms, "index": 0}}, headers=H)
        assert b.status_code == 200, b.text
        c.portal.call(c.app.state.radios.record, mesh, {"t": time.time(), "dir": "rx", "src": "!field", "dst": "^all", "channel": private["index"], "kind": "text",
                                         "facts": [{"fact": "node", "node_id": "!field", "long_name": "Field team"},
                                                   {"fact": "message", "direction": "rx", "channel": private["index"], "from_id": "!field", "from_name": "Field team", "text": "at the trailhead"}]})
        made = lambda: [json.loads(x)[2] for x in (modem / "calls.log").read_text().splitlines() if "--messaging-create-sms=" in x]
        assert wait(lambda: made(), 10)
        assert "at the trailhead" in made()[0] and "number='+15550123'" in made()[0]
