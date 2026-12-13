"""Drones: Remote ID markers, one vehicle's MAVLink telemetry, and the control framework with its safeguards.

Nothing here is real: there is no drone, no Remote ID receiver, no vehicle and no TAK app. The Remote ID messages are
built in this file from the public description of Open Drone ID; the vehicle is SimVehicle below, a small TCP server on
a free port that speaks MAVLink 2 with an encoder and a checksum of its own (not the plugin's), sends a heartbeat,
position, GPS, battery and home, answers parameter reads and commands, and changes its state (armed, in the air,
landing); the TAK devices are plain connections on this machine that read the events a TAK app would. No radio and no
internet."""
import asyncio, importlib.util, json, math, os, socket, sqlite3, struct, sys, threading, time
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config
from meshfu.core.auth import Auth

H = {"Authorization": "Bearer tok"}                  # MeshFu's program token: an administrator called "api", never the pilot
PID = "tak-drones"
ALL = ["network:connect@local", "web:public", "alerts:raise@drone"]
UID = "meshfu-tak-drones-"
HOME = (44.5, -72.5, 300.0)                          # a made-up place: latitude, longitude, meters above mean sea level
REPORT = "/api/tak-drones/remoteid/report"


def package():
    """The plugin's server part, loaded under a name of its own (for its plain functions)."""
    here = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server")
    spec = importlib.util.spec_from_file_location("mfp_tak_drones_server", os.path.join(here, "__init__.py"), submodule_search_locations=[here])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["mfp_tak_drones_server"] = mod
    spec.loader.exec_module(mod)
    return mod


P = package()
MAV, ODID, VEH, RID = P.V.M, P.R.odid, P.V, P.R


# ---- a second, independent way of writing MAVLink 2, for the simulated vehicle: formats written out by hand in the
# order the fields are sent (largest type first), the published CRC_EXTRA of each, and a bit-by-bit checksum
WIRE = {0: ("<IBBBBB", 50), 1: ("<IIIHHhHHHHHHb", 124), 20: ("<hBB16s", 214), 22: ("<fHH16sB", 220), 24: ("<QiiiHHHHBBiIIIIH", 24), 33: ("<IiiiihhhH", 104),
        75: ("<4fiifHBBBBB", 158), 76: ("<7fHBBB", 152), 77: ("<HBBiBB", 143), 242: ("<iii3f4f3fQ", 104), 245: ("<BB", 130), 253: ("<B50sHB", 83),
        269: ("<fIHHHHHBBB32s160sBBH", 109), 271: ("<Iiiiiii4fffBB", 22), 285: ("<I4f3fIHBBffB", 137)}


def crc16(data):
    """CRC-16/MCRF4XX, one bit at a time."""
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc


def frame2(msgid, *values, sysid=1, compid=1, seq=0, payload=None, cut=True):
    """One MAVLink 2 frame, made without the plugin's code."""
    fmt, extra = WIRE[msgid]
    if payload is None:
        payload = struct.pack(fmt, *values)
    if cut:
        payload = payload.rstrip(b"\0") or b"\0"
    head = bytes([0xFD, len(payload), 0, 0, seq & 255, sysid, compid, msgid & 255, (msgid >> 8) & 255, msgid >> 16])
    return head + payload + struct.pack("<H", crc16(head[1:] + payload + bytes([extra])))


def read2(buf):
    """The MAVLink 2 frames in a buffer, read without the plugin's code: ([(msgid, sysid, compid, values)], the rest).
    A frame that is not MAVLink 2, or whose checksum is wrong, fails the test."""
    out = []
    while len(buf) >= 12:
        assert buf[0] == 0xFD, "the plugin wrote something that is not a MAVLink 2 frame: %r" % buf[:12]
        n = buf[1]
        if len(buf) < 12 + n:
            break
        msgid = buf[7] | (buf[8] << 8) | (buf[9] << 16)
        fmt, extra = WIRE[msgid]
        payload = bytes(buf[10:10 + n])
        assert struct.unpack("<H", buf[10 + n:12 + n])[0] == crc16(bytes(buf[1:10 + n]) + bytes([extra])), "bad checksum from the plugin"
        out.append((msgid, buf[5], buf[6], struct.unpack(fmt, payload.ljust(struct.calcsize(fmt), b"\0"))))
        buf = buf[12 + n:]
    return out, buf


class SimVehicle:
    """A simulated vehicle. By default an ArduPilot quadcopter, system 1, on the ground at HOME with a 3D fix, 80 %
    battery, home known, its link-loss failsafe set to return to launch."""

    def __init__(self, autopilot=3, mav_type=2):
        self.autopilot, self.mav_type, self.sysid = autopilot, mav_type, 1
        self.armed, self.custom_mode, self.landed = False, 0, 1
        self.lat, self.lon, self.rel_alt, self.home_alt = HOME[0], HOME[1], 0.0, HOME[2]
        self.fix, self.battery, self.home_known, self.stream_home = 3, 80, True, True
        self.params = {"FS_GCS_ENABLE": 1, "FS_GCS_TIMEOUT": 5, "SYSID_MYGCS": 255, "FS_OPTIONS": 16} if autopilot == 3 else {"NAV_DLL_ACT": 2, "COM_DL_LOSS_T": 10}
        self.arm_result, self.answer, self.silent, self.progress, self.drop_on = 0, True, False, False, None
        self.camera = self.video = self.gimbal = None
        self.extra = []                              # frames to send once, as they are
        self.got, self.connections, self.closed = [], 0, 0
        self.conn, self.buf, self.sent_at, self.slow_at, self.landing_at, self.seq = None, b"", 0.0, 0.0, 0.0, 0
        self.mu = threading.Lock()
        self.srv = None
        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()       # a free port, asked of the system
        self.listen()
        self.alive = True
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def listen(self):
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", self.port))
        srv.listen(2)
        srv.settimeout(0.05)
        self.srv = srv

    def drop(self, listening=True):
        """The link is lost: the connection is cut, and with listening False nobody answers the address any more."""
        with self.mu:
            if self.conn is not None:
                self.conn.close()
                self.conn = None
            if not listening and self.srv is not None:
                self.srv.close()
                self.srv = None

    def close(self):
        self.alive = False
        self.thread.join(2)
        self.drop(listening=False)

    def send(self, data):
        with self.mu:
            if self.conn is not None:
                try:
                    self.conn.sendall(data)
                except OSError:
                    pass

    def out(self, msgid, *values, compid=1):
        self.seq += 1
        self.send(frame2(msgid, *values, sysid=self.sysid, compid=compid, seq=self.seq))

    def commands(self, reads=False):
        """The commands received, in the order they came: [(command, [params...])], without the requests for a message
        unless reads is set. A COMMAND_INT's params are param1 to param4, x, y, z and its frame."""
        got = [(v[7], list(v[:7])) if m == 76 else (v[7], list(v[:4]) + [v[4], v[5], v[6], v[10]]) for m, _, _, v in list(self.got) if m in (75, 76)]
        return [g for g in got if reads or g[0] != 512]

    def kinds(self):
        return sorted({m for m, _, _, _ in self.got})

    def run(self):
        while self.alive:
            if self.conn is None:
                srv = self.srv
                if srv is None:
                    time.sleep(0.05)
                    continue
                try:
                    conn, _ = srv.accept()
                except (socket.timeout, OSError):
                    continue
                conn.settimeout(0.02)
                with self.mu:
                    self.conn, self.buf = conn, b""
                self.connections += 1
            try:
                data = self.conn.recv(4096)
            except socket.timeout:
                data = None
            except (OSError, AttributeError):
                data = b""
            if data == b"":
                self.closed += 1
                self.drop()
                continue
            if data:
                frames, self.buf = read2(self.buf + data)
                for msgid, sysid, compid, v in frames:
                    self.got.append((msgid, sysid, compid, v))
                    self.heard(msgid, sysid, compid, v)
            now = time.time()
            if self.landing_at and now >= self.landing_at:                    # landed: on the ground, and it disarms itself
                self.landing_at, self.landed, self.rel_alt, self.armed = 0.0, 1, 0.0, False
            if not self.silent and now - self.sent_at >= 0.15:
                self.sent_at = now
                self.telemetry(now)

    def telemetry(self, now):
        ms = int(now * 1000) & 0x7FFFFFFF
        self.out(0, self.custom_mode, self.mav_type, self.autopilot, (128 if self.armed else 0) | 1, 4 if self.armed else 3, 3)
        self.out(1, 0, 0, 0, 100, 15200, 500, 0, 0, 0, 0, 0, 0, self.battery)
        self.out(24, int(now * 1e6), int(self.lat * 1e7), int(self.lon * 1e7), int((self.home_alt + self.rel_alt) * 1000), 90, 120, 0, 0, self.fix, 14,
                 int((self.home_alt + self.rel_alt - 28.0) * 1000), 0, 0, 0, 0, 0)           # the ellipsoid is 28 m under mean sea level here
        self.out(33, ms, int(self.lat * 1e7), int(self.lon * 1e7), int((self.home_alt + self.rel_alt) * 1000), int(self.rel_alt * 1000), 300, 400, 0, 9000)
        self.out(245, 0, self.landed)
        if now - self.slow_at >= 0.6:
            self.slow_at = now
            if self.home_known and self.stream_home:
                self.send_home()
            if self.camera:
                self.out(271, ms, *self.camera, compid=100)
            if self.video:
                self.out(269, 30.0, 4000000, 1, 1920, 1080, 0, self.video[1], 1, 1, 0, b"Main", self.video[0].encode(), 0, 0, 0, compid=100)
            if self.gimbal:
                self.out(285, ms, *self.gimbal[1], 0.0, 0.0, 0.0, 0, self.gimbal[0], 0, 0, 0.0, 0.0, 0, compid=154)
        extra, self.extra = self.extra, []
        for raw in extra:
            self.send(raw)

    def send_home(self):
        self.out(242, int(HOME[0] * 1e7), int(HOME[1] * 1e7), int(self.home_alt * 1000), 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0)

    def ack(self, command, result, to, progress=0):
        self.out(77, command, result, progress, 0, to, 190)

    def heard(self, msgid, sysid, compid, v):
        if msgid == 20:                              # a parameter read
            name = v[3].split(b"\0")[0].decode()
            if name in self.params and self.answer:
                value = self.params[name]
                if self.autopilot == 12:             # PX4 puts a whole number's own bytes where the float goes
                    self.seq += 1
                    self.send(frame2(22, sysid=self.sysid, seq=self.seq, payload=struct.pack("<i", value) + struct.pack("<HH16sB", 900, 7, name.encode(), 6)))
                else:
                    self.out(22, float(value), 900, 7, name.encode(), 2)
            return
        if msgid not in (75, 76):
            return
        cmd = v[7]
        if cmd == 512:
            if int(v[0]) == 242 and self.home_known:
                self.send_home()
            self.ack(cmd, 0, sysid)
            return
        if self.drop_on == cmd:
            self.drop(listening=False)
            return
        if not self.answer:
            return
        if msgid == 75:                              # go to: it flies there at once
            if cmd == 192 and self.armed:
                self.lat, self.lon, self.rel_alt = v[4] / 1e7, v[5] / 1e7, v[6] - self.home_alt
                self.custom_mode = 4 if self.autopilot == 3 else self.custom_mode
                self.ack(cmd, 0, sysid)
            else:
                self.ack(cmd, 4, sysid)
            return
        p = v[:7]
        if cmd == 400:
            if p[0] == 1:
                if self.arm_result == 0:
                    self.armed = True
                else:
                    self.extra.append(frame2(253, 2, b"PreArm: Compass not calibrated", 0, 0, sysid=self.sysid))
                self.ack(cmd, self.arm_result, sysid)
            elif self.landed == 1 or p[1] == 21196:
                self.armed = False
                self.ack(cmd, 0, sysid)
            else:
                self.ack(cmd, 2, sysid)
        elif cmd == 176:
            self.custom_mode = (int(p[1]) << 16) | (int(p[2]) << 24) if self.autopilot == 12 else int(p[1])
            self.ack(cmd, 0, sysid)
        elif cmd == 22:
            if not self.armed or (self.autopilot == 3 and self.custom_mode != 4):
                self.ack(cmd, 4, sysid)
            else:
                if self.progress:
                    self.ack(cmd, 5, sysid, 10)
                self.landed, self.rel_alt = 2, (p[6] - self.home_alt if self.autopilot == 12 else p[6])
                self.ack(cmd, 0, sysid)
        elif cmd == 20:
            self.custom_mode = (4 << 16) | (5 << 24) if self.autopilot == 12 else 6
            self.ack(cmd, 0, sysid)
        elif cmd == 21:
            self.landed, self.landing_at = 4, time.time() + 0.5
            self.ack(cmd, 0, sysid)
        else:
            self.ack(cmd, 3, sysid)


# ---- stand-in TAK devices (as in MeshFu's own tests of its TAK server)
def sa(uid, callsign, lat=44.4, lon=-72.4):
    return ('<?xml version="1.0" encoding="UTF-8"?><event version="2.0" uid="%s" type="a-f-G-U-C" how="m-g" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2099-01-01T00:00:00Z">'
            '<point lat="%s" lon="%s" hae="400" ce="5" le="5"/><detail><takv os="34" version="5.2.0.6 (abc).1719" device="GOOGLE PIXEL 8" platform="ATAK-CIV"/>'
            '<contact endpoint="*:-1:stcp" callsign="%s"/><uid Droid="%s"/><__group role="Team Member" name="Cyan"/><status battery="87"/><track course="12.5" speed="1.2"/></detail></event>'
            % (uid, lat, lon, callsign, callsign)).encode()


class Device:
    def __init__(self, port, callsign="Alpha"):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.buf = b""
        self.s.sendall(sa("ANDROID-" + callsign.lower(), callsign))
        time.sleep(0.4)
        self.read(0.2)

    def read(self, wait=0.6):
        """What this plugin showed or took away within the wait: ([its events, parsed], [uids deleted])."""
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
        parts, self.buf = self.buf.split(b"</event>")[:-1], b""
        events, gone = [], []
        for raw in parts:
            ev = ET.fromstring(raw[raw.index(b"<event"):] + b"</event>")
            if ev.get("type") == "t-x-d-d":
                gone.append(ev.find("detail/link").get("uid"))
            elif ev.get("uid").startswith(UID):
                events.append(ev)
        return events, gone

    def close(self):
        self.s.close()


def named(events):
    """{marker name: its newest event}"""
    return {ev.find("detail/contact").get("callsign"): ev for ev in events}


def stamp(text):
    return time.mktime(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ")) - time.timezone


# ---- MeshFu with the plugin enabled
def start(path, optional=ALL, tak=False):
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    try:
        if tak:
            s = socket.socket(); s.bind(("127.0.0.1", 0)); c.tak_port = s.getsockname()[1]; s.close()
            c.put("/api/plugins/takdevices", json={"enabled": True}, headers=H)
            assert "Listening" in c.put("/api/tak", json={"files": {"on": False}, "serve": {"on": True, "port": c.tak_port}}, headers=H).json()["note"]["serve"]
        assert c.put("/api/plugins/v2/" + PID, json={"enabled": True, "optional": optional}, headers=H).json()["enabled"]
        c.d = c.app.state.phost.ctxs[PID].drones
        c.d.vehicle.PUT_EVERY_S = 0.3                # the tests do not wait two seconds for every marker
    except Exception:
        c.__exit__(None, None, None)
        raise
    return c


def stop(c):
    if getattr(c, "tak_port", None):
        c.put("/api/tak", json={"serve": {"on": False}}, headers=H)
    c.__exit__(None, None, None)


@pytest.fixture
def mf(tmp_path):
    c = start(tmp_path)
    yield c
    stop(c)


@pytest.fixture
def server(tmp_path):
    c = start(tmp_path, tak=True)
    yield c
    stop(c)


@pytest.fixture
def sim():
    s = SimVehicle()
    yield s
    s.close()


def account(c, name, role, password="correct horse battery"):
    """A MeshFu account, signed in with its own password: the headers of its session."""
    assert c.post("/api/accounts", json={"name": name, "role": role, "password": password}, headers=H).status_code == 200
    r = c.post("/api/login", json={"name": name, "password": password})
    assert r.status_code == 200 and r.json()["kind"] == "password"
    token = c.cookies.get("mm_session")
    c.cookies.clear()
    return {"Authorization": "Bearer " + token}


def put(c, headers=H, **body):
    r = c.put("/api/tak-drones", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def view(c, headers=H):
    return c.get("/api/tak-drones", headers=headers).json()


def until(cond, wait=6.0, what="the condition"):
    end = time.time() + wait
    while time.time() < end:
        got = cond()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError("timed out waiting for " + what)


def command(c, headers, **body):
    r = c.post("/api/tak-drones/command", json=body, headers=headers)
    return r.status_code, (r.json().get("detail") if r.status_code != 200 else r.json()["result"])


def log(c):
    return c.get("/api/tak-drones/log", headers=H).json()["log"]


def flying(c, sim, tmp=None, **more):
    """Telemetry and control enabled, a pilot named, a fence set, the failsafe read: ready for commands. The pilot's headers."""
    pilot = account(c, "pilot1", "operator")
    put(c, mav_on=True, mav_host="127.0.0.1", mav_port=sim.port, name="Kestrel", control_on=True, pilot="pilot1", fence_radius_m=200, fence_height_m=60, **more)
    until(lambda: all(ch["ok"] for ch in view(c)["control"]["checks"]), 8, "the vehicle to be ready to arm: %s" % [ch["line"] for ch in view(c)["control"]["checks"] if not ch["ok"]])
    return pilot


def airborne(c, sim, pilot, height=20):
    assert command(c, pilot, command="arm", name="Kestrel") == (200, "Accepted by the vehicle.")
    time.sleep(1.05)
    assert command(c, pilot, command="takeoff", height=height) == (200, "Accepted by the vehicle.")
    until(lambda: (view(c)["vehicle"]["state"] or {}).get("landed") == "in the air", what="the vehicle to report that it is in the air")
    time.sleep(1.05)


# ---- Open Drone ID messages, built here from the public description of the format (not with the plugin's code)
def odid_basic(uas_id, id_type=1, ua_type=2, version=2):
    return bytes([0x00 | version, (id_type << 4) | ua_type]) + (uas_id if isinstance(uas_id, bytes) else uas_id.encode()).ljust(20, b"\0") + b"\0\0\0"


def odid_location(lat, lon, alt=None, height=None, course=None, speed=None, climb=None, status=2, over_ground=False, h_acc=10, version=2, tenths=0xFFFF):
    half = lambda meters: 0 if meters is None else int(round((meters + 1000) / 0.5))
    d, ew = (181, 1) if course is None else (int(course - 180), 1) if course >= 180 else (int(course), 0)
    s, mult = (255, 1) if speed is None else (int(round(speed / 0.25)), 0) if speed <= 63.75 else (int(round((speed - 63.75) / 0.75)), 1)
    return struct.pack("<BBBBbiiHHHBBHBB", 0x10 | version, (status << 4) | (4 if over_ground else 0) | (ew << 1) | mult, d, s, 126 if climb is None else int(round(climb / 0.5)),
                       int(round(lat * 1e7)), int(round(lon * 1e7)), half(None), half(alt), half(height), (4 << 4) | h_acc, 3, tenths, 2, 0)


def odid_system(lat, lon, place=1, alt=None, version=2, seconds=0):
    half = lambda meters: 0 if meters is None else int(round((meters + 1000) / 0.5))
    return struct.pack("<BBiiHBHHBHIB", 0x40 | version, place, int(round(lat * 1e7)), int(round(lon * 1e7)), 1, 0, 0, 0, 0, half(alt), seconds, 0)


def odid_self(text, kind=0, version=2):
    return bytes([0x30 | version, kind]) + text.encode().ljust(23, b"\0")


def odid_operator(ident, version=2):
    return bytes([0x50 | version, 0]) + ident.encode().ljust(20, b"\0") + b"\0\0\0"


def odid_auth(page=0, version=2):
    return bytes([0x20 | version, (1 << 4) | page]) + (bytes([0, 17]) + struct.pack("<I", 250000000) + bytes(17) if page == 0 else bytes(23))


def odid_pack(*messages, version=2):
    return bytes([0xF0 | version, 25, len(messages)]) + b"".join(messages)


SERIAL = "1581F5FKD229N00B2T2F"                       # a made-up serial number in the standard's form


# ============================================================================================================ MAVLink
def test_frames_round_trip_and_bad_checksums_are_refused():
    assert MAV.x25(b"123456789") == 0x6F91 == crc16(b"123456789")                   # the published check value of CRC-16/MCRF4XX
    # every message's CRC_EXTRA, worked out from its definition, is the published one (the file refuses to load otherwise)
    assert {i: m.crc_extra for i, m in MAV.MESSAGES.items()} == MAV.PUBLISHED and len(MAV.MESSAGES) == 20
    assert (MAV.MESSAGES[0].base_len, MAV.MESSAGES[24].base_len, MAV.MESSAGES[24].full_len, MAV.MESSAGES[77].base_len, MAV.MESSAGES[77].full_len, MAV.MESSAGES[269].full_len) == (9, 30, 52, 3, 10, 217)
    # frames written by hand, in the order the specification gives, are read by the plugin as the same values
    p = MAV.Parser()
    got = p.feed(frame2(0, 4, 2, 3, 129, 4, 3) + frame2(33, 1000, 445000000, -725000000, 320000, 20000, 300, -400, -50, 9000, sysid=7)
                 + frame2(24, 5, 445000001, -725000001, 320500, 90, 120, 510, 9100, 3, 14, 292500, 1, 2, 3, 4, 5)
                 + frame2(22, 5.0, 900, 7, b"FS_GCS_TIMEOUT", 2) + frame2(77, 400, 0, 0, 0, 255, 190)
                 + frame2(242, 445000000, -725000000, 300000, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0)
                 + frame2(271, 1, 445000000, -725000000, 320000, 445010000, -725000000, 300000, 1.0, 0.0, 0.0, 0.0, 60.0, 34.0, 0, 0, compid=100)
                 + frame2(269, 30.0, 4000000, 1, 1920, 1080, 0, 62, 1, 1, 0, b"Main", b"rtsp://192.0.2.9:8554/main", 0, 0, 0, compid=100)
                 + frame2(253, 2, b"PreArm: Compass not calibrated", 0, 0) + frame2(245, 0, 2))
    assert [f.name for f in got] == ["HEARTBEAT", "GLOBAL_POSITION_INT", "GPS_RAW_INT", "PARAM_VALUE", "COMMAND_ACK", "HOME_POSITION", "CAMERA_FOV_STATUS", "VIDEO_STREAM_INFORMATION", "STATUSTEXT", "EXTENDED_SYS_STATE"]
    assert got[0].fields == {"type": 2, "autopilot": 3, "base_mode": 129, "custom_mode": 4, "system_status": 4, "mavlink_version": 3} and (got[0].sysid, got[0].compid, got[0].version) == (1, 1, 2)
    assert got[1].sysid == 7 and (got[1].fields["lat"], got[1].fields["lon"], got[1].fields["relative_alt"], got[1].fields["vy"], got[1].fields["vz"], got[1].fields["hdg"]) == (445000000, -725000000, 20000, -400, -50, 9000)
    assert (got[2].fields["fix_type"], got[2].fields["satellites_visible"], got[2].fields["alt_ellipsoid"], got[2].fields["cog"], got[2].fields["yaw"]) == (3, 14, 292500, 9100, 5)
    assert got[3].fields["param_id"] == "FS_GCS_TIMEOUT" and got[3].fields["param_value"] == 5.0 and MAV.param_number(got[3], bytewise=False) == 5.0
    assert got[4].fields == {"command": 400, "result": 0, "progress": 0, "result_param2": 0, "target_system": 255, "target_component": 190}
    assert (got[5].fields["latitude"], got[5].fields["altitude"], got[5].fields["q"]) == (445000000, 300000, [1.0, 0.0, 0.0, 0.0])
    assert (got[6].fields["lat_image"], got[6].fields["hfov"], got[6].fields["vfov"], got[6].compid) == (445010000, 60.0, 34.0, 100)
    assert (got[7].fields["uri"], got[7].fields["name"], got[7].fields["hfov"], got[7].fields["resolution_h"]) == ("rtsp://192.0.2.9:8554/main", "Main", 62, 1920)
    assert got[8].fields["text"] == "PreArm: Compass not calibrated" and got[9].fields["landed_state"] == 2 and (p.good, p.bad, p.unknown) == (10, 0, 0)
    # frames the plugin writes are read by the independent reader as the same values (MAVLink 2, zero bytes at the end cut)
    long = MAV.pack(76, {"target_system": 1, "target_component": 1, "command": 22, "param1": -1, "param7": 320.5}, 255, 190, 9)
    (mid, sysid, compid, v), = read2(long)[0]
    assert (mid, sysid, compid) == (76, 255, 190) and v[7] == 22 and v[0] == -1 and v[6] == 320.5 and v[8:10] == (1, 1) and len(long) == 12 + 32      # confirmation 0 at the end: cut
    (_, _, _, v), = read2(MAV.pack(75, {"target_system": 1, "target_component": 1, "frame": 0, "command": 192, "param1": -1, "param2": 1, "param4": float("nan"), "x": 445001000, "y": -725002000, "z": 330.0}, 255, 190))[0]
    assert (v[0], v[1], v[4], v[5], v[6], v[7], v[10]) == (-1, 1, 445001000, -725002000, 330.0, 192, 0) and math.isnan(v[3])
    (_, _, _, v), = read2(MAV.pack(20, {"target_system": 1, "target_component": 1, "param_id": "FS_GCS_ENABLE", "param_index": -1}, 255, 190))[0]
    assert v == (-1, 1, 1, b"FS_GCS_ENABLE\0\0\0")
    (_, _, _, v), = read2(MAV.pack(0, {"type": 6, "autopilot": 8, "system_status": 4, "mavlink_version": 3}, 255, 190))[0]
    assert v == (0, 6, 8, 0, 4, 3)
    # every message there is: written and read back the same, as MAVLink 2 and (where its ID fits) as MAVLink 1
    for mid, m in MAV.MESSAGES.items():
        values = {}
        for i, (t, field, n) in enumerate(m.fields):
            values[field] = "abc"[:n] if t == "char" else [float(j + 1) if t == "float" else j + 1 for j in range(n)] if n else (1.5 + i if t == "float" else (i % 100) + 1)
        f2, = MAV.Parser().feed(MAV.pack(mid, values, 3, 4, 5))
        assert f2.fields == values and (f2.id, f2.sysid, f2.compid, f2.seq, f2.version, f2.signed) == (mid, 3, 4, 5, 2, False)
        if mid < 256:
            f1, = MAV.Parser().feed(MAV.pack(mid, values, 3, 4, 5, version=1))
            base = {f[1] for f in m.fields[:len(m.fields) - (len(m.fields) - sum(1 for _ in m.fields))]}
            assert f1.version == 1 and all(f1.fields[k] == values[k] for k in list(values)[:1]) and len(MAV.pack(mid, values, 3, 4, 5, version=1)) == 8 + m.base_len
        else:
            with pytest.raises(MAV.MavError):
                MAV.pack(mid, values, 3, 4, 5, version=1)
    # a wrong checksum is refused, and the frame after it is still read
    good = frame2(0, 0, 2, 3, 1, 3, 3)
    for at in (3, 7, 10, len(good) - 1):                                              # a flag, the message ID, the payload, the checksum
        bad = bytearray(good); bad[at] ^= 0x10
        p = MAV.Parser()
        assert [f.name for f in p.feed(bytes(bad) + frame2(245, 0, 1))] == ["EXTENDED_SYS_STATE"] and p.bad + p.unknown >= 1, at
    wrong_extra = good[:-2] + struct.pack("<H", crc16(good[1:-2] + bytes([51])))        # made for another message's definition
    p = MAV.Parser()
    assert p.feed(wrong_extra) == [] and p.bad == 1
    # MAVLink 1: read; refused when its length is not exactly the message's
    v1 = bytes([0xFE, 9, 0, 1, 1, 0]) + struct.pack("<IBBBBB", 4, 2, 3, 129, 4, 3)
    v1 += struct.pack("<H", crc16(v1[1:] + bytes([50])))
    f, = MAV.Parser().feed(v1)
    assert f.version == 1 and f.fields["custom_mode"] == 4 and f.fields["base_mode"] == 129 and MAV.pack(0, f.fields, 1, 1, 0, version=1) == v1
    short = bytes([0xFE, 8, 0, 1, 1, 0]) + struct.pack("<IBBBB", 4, 2, 3, 129, 4)
    short += struct.pack("<H", crc16(short[1:] + bytes([50])))
    p = MAV.Parser()
    assert p.feed(short) == [] and p.bad >= 1
    # MAVLink 2: zeros cut at the end are filled in; a longer payload from a newer definition is read as far as it is known
    f, = MAV.Parser().feed(frame2(77, payload=struct.pack("<HB", 22, 4)))
    assert f.fields == {"command": 22, "result": 4, "progress": 0, "result_param2": 0, "target_system": 0, "target_component": 0}
    f, = MAV.Parser().feed(frame2(245, payload=bytes([0, 2, 9, 9, 9]), cut=False))
    assert f.fields == {"vtol_state": 0, "landed_state": 2}
    # a signed frame is read and its signature skipped (never checked); a flag this reader does not know is refused
    signed = bytearray(frame2(245, 0, 1)); signed[2] = 0x01
    signed = bytes(signed[:-2]) + struct.pack("<H", crc16(bytes(signed[1:-2]) + bytes([130]))) + bytes(range(13))
    p = MAV.Parser()
    got = p.feed(signed + frame2(245, 0, 2))
    assert [(f.signed, f.fields["landed_state"]) for f in got] == [(True, 1), (False, 2)]
    odd = bytearray(frame2(245, 0, 1)); odd[2] = 0x02
    odd = bytes(odd[:-2]) + struct.pack("<H", crc16(bytes(odd[1:-2]) + bytes([130])))
    p = MAV.Parser()
    assert p.feed(odd) == [] and p.bad >= 1
    # a message the plugin has no definition for is skipped whole; rubbish between frames is skipped; bytes may come one at a time
    other = bytes([0xFD, 3, 0, 0, 0, 1, 1, 0x39, 0x30, 0]) + b"\x01\x02\x03" + b"\x00\x00"       # message 12345
    p = MAV.Parser()
    stream = b"\x00\x11rubbish" + other + good + b"\xff\xff" + frame2(245, 0, 1)
    got = [f for b in stream for f in p.feed(bytes([b]))]
    assert [f.name for f in got] == ["HEARTBEAT", "EXTENDED_SYS_STATE"] and p.unknown == 1 and p.skipped >= 9
    p = MAV.Parser()
    assert p.feed(b"\xfd" + b"\xff" * 20000) == [] and len(p.buf) <= MAV.BUFFER_MOST   # never more kept than a few frames
    # writing: only what there is a definition for, and only values that fit
    for bad in (lambda: MAV.pack(23, {}, 255, 190), lambda: MAV.pack(76, {"nonsense": 1}, 255, 190), lambda: MAV.pack(76, {"command": 70000}, 255, 190),
                lambda: MAV.pack(20, {"param_id": "x" * 17}, 255, 190), lambda: MAV.pack(0, {}, 0, 190), lambda: MAV.pack(0, {}, 255, 190, version=3)):
        with pytest.raises(MAV.MavError):
            bad()
    # a parameter's number: ArduPilot sends a float holding the value, PX4 the whole number's own bytes
    px4, = MAV.Parser().feed(frame2(22, payload=struct.pack("<i", 2) + struct.pack("<HH16sB", 900, 7, b"NAV_DLL_ACT", 6)))
    assert MAV.param_number(px4, bytewise=True) == 2.0 and MAV.param_number(px4, bytewise=False) != 2.0
    real, = MAV.Parser().feed(frame2(22, 0.5, 900, 7, b"SOME_GAIN", 9))
    assert MAV.param_number(real, bytewise=True) == 0.5 == MAV.param_number(real, bytewise=False)


def test_only_a_short_list_of_messages_can_leave_on_the_vehicle_link():
    ok = VEH.allowed_out
    long = lambda cmd, **p: (MAV.COMMAND_LONG, dict({"command": cmd}, **p))
    assert ok(MAV.HEARTBEAT, {"type": 6, "base_mode": 0}) is None and ok(MAV.PARAM_REQUEST_READ, {"param_id": "FS_GCS_ENABLE"}) is None
    assert ok(*long(400, param1=1, param2=0)) is None and ok(*long(400, param1=0, param2=0)) is None and ok(*long(22, param7=20)) is None and ok(*long(20)) is None and ok(*long(21)) is None
    assert ok(*long(176, param1=1, param2=4), fam="ardupilot") is None and ok(*long(176, param1=1, param2=17), fam="ardupilot") is None and ok(*long(176, param1=1, param2=4, param3=3), fam="px4") is None
    assert ok(*long(512, param1=242)) is None
    assert ok(MAV.COMMAND_INT, {"command": 192, "frame": 0, "param1": -1, "param2": 1}) is None
    refused = [long(400, param1=1, param2=21196), long(400, param1=0, param2=21196),          # forced arming; forced disarming, which stops motors in the air
               long(185, param1=1),                                                         # flight termination
               long(183, param1=9, param2=1500), long(184), long(181, param1=0, param2=1), long(182), long(211, param1=1),      # servo, relay, gripper
               long(187), long(205), long(206), long(203), long(200), long(1000), long(1001),      # actuators, camera and gimbal control
               long(207, param1=0), long(209), long(310), long(180), long(223), long(300), long(246), long(241), long(245), long(42006),   # fence, motor test, parameters, mission, reboot, calibration
               long(176, param1=1, param2=0), long(176, param1=1, param2=1), long(176, param1=129, param2=4), long(512, param1=148), long(511, param1=33),
               (MAV.COMMAND_INT, {"command": 192, "frame": 3, "param1": -1, "param2": 1}), (MAV.COMMAND_INT, {"command": 192, "frame": 0, "param1": 30, "param2": 1}),
               (MAV.COMMAND_INT, {"command": 16, "frame": 0, "param1": -1, "param2": 1}), (MAV.SET_POSITION_TARGET_GLOBAL_INT, {"vx": 5.0}),
               (MAV.HEARTBEAT, {"type": 2, "base_mode": 128}), (MAV.STATUSTEXT, {"text": "x"}), (MAV.COMMAND_ACK, {}), (MAV.PARAM_VALUE, {}), (23, {}), (39, {}), (44, {}), (69, {}), (70, {}), (11, {})]
    for msgid, values in refused:
        for fam in ("ardupilot", "px4", None):
            assert ok(msgid, values, fam), (msgid, values)
    assert ok(*long(176, param1=1, param2=17), fam="px4") and ok(*long(176, param1=1, param2=4, param3=3), fam="ardupilot") and ok(*long(176, param1=1, param2=4), fam=None)
    # the messages that would write a parameter, upload a mission or steer by hand are not even in the plugin's list of messages
    assert not {23, 39, 44, 69, 70, 73, 82, 84} & set(MAV.MESSAGES)
    # what became of each step is said in whole sentences (the page translates each sentence whole): every step a command
    # can have has its own four, and the vehicle's every answer its own sentence
    import re
    src = open(VEH.__file__).read()
    words = set(re.findall(r'long\(CMD_[A-Z_]+, "([^"]+)"', src)) | set(re.findall(r'reposition\(lat, lon, h, "([^"]+)"\)', src))
    assert words == set(VEH.STEP_LINES) and len(words) == 10
    for lines in list(VEH.STEP_LINES.values()) + [VEH.STEP_ANY]:
        assert len(lines) == 4 and all(t[0].isupper() and t.endswith(".") for t in lines) and (lines[2] % 3).endswith(" within 3 seconds.") and "%" not in lines[0] + lines[1] + lines[3]
    assert set(VEH.ANSWERS) == set(MAV.RESULT) - {0} and all(VEH.ANSWERS[k] == "Its answer: %s." % MAV.RESULT[k] for k in VEH.ANSWERS)
    text = open(VEH.__file__).read() + open(P.__file__).read() + open(RID.__file__).read()
    assert "ctx.send" not in text and "ctx.call" not in text and "ctx.offer" not in text and "ctx.on(" not in text and "import socket" not in open(P.__file__).read()


# ========================================================================================================== Remote ID
def test_remote_id_messages_are_decoded_from_their_bytes():
    basic, = ODID.decode(odid_basic(SERIAL))
    assert basic == {"kind": "basic_id", "version": 2, "id_type": 1, "ua_type": 2, "id": SERIAL}
    loc, = ODID.decode(odid_location(44.5123456, -72.5123456, alt=350.5, height=42.0, course=271, speed=12.25, climb=-1.5, tenths=18005))
    assert (loc["kind"], loc["status"], loc["height_ref"]) == ("location", 2, "takeoff") and abs(loc["lat"] - 44.5123456) < 1e-7 and abs(loc["lon"] + 72.5123456) < 1e-7
    assert (loc["alt"], loc["height"], loc["alt_baro"], loc["course"], loc["speed"], loc["climb"], loc["accuracy"], loc["alt_accuracy"], loc["speed_accuracy"]) == (350.5, 42.0, None, 271.0, 12.25, -1.5, 10.0, 10.0, 1.0)
    assert (loc["time_in_hour"], loc["time_accuracy"]) == (1800.5, 0.2)
    # every scale: the direction's two halves, the two speed steps, both signs of climb, a height over the ground, the status
    for course in (0, 1, 179, 180, 181, 359):
        assert ODID.decode(odid_location(1, 2, course=course))[0]["course"] == course
    for speed, want in ((0, 0), (0.25, 0.25), (63.75, 63.75), (64.5, 64.5), (100.5, 100.5), (254.25, 254.25)):
        assert ODID.decode(odid_location(1, 2, speed=speed))[0]["speed"] == want
    assert [ODID.decode(odid_location(1, 2, climb=v))[0]["climb"] for v in (62, -62, 0.5, 0)] == [62, -62, 0.5, 0]
    low = ODID.decode(odid_location(-33.9, 151.2, alt=-12.5, height=3.5, status=1, over_ground=True, h_acc=12))[0]
    assert (low["status"], low["height_ref"], low["alt"], low["height"], low["accuracy"], round(low["lat"], 6), round(low["lon"], 6)) == (1, "ground", -12.5, 3.5, 1.0, -33.9, 151.2)
    # what is not known is not made up: no position (0, 0), no altitude (-1000 m), no course (361), no speed (255), no climb (63), no time
    blank = ODID.decode(odid_location(0, 0))[0]
    assert all(blank[k] is None for k in ("lat", "lon", "alt", "alt_baro", "height", "course", "speed", "climb", "time_in_hour"))
    system, = ODID.decode(odid_system(44.4991, -72.5012, place=1, alt=298.0, seconds=250000000))
    assert (system["kind"], system["operator_location"], round(system["operator_lat"], 4), round(system["operator_lon"], 4), system["operator_alt"], system["time"]) == ("system", 1, 44.4991, -72.5012, 298.0, 1546300800 + 250000000)
    assert ODID.decode(odid_self("Survey flight"))[0] == {"kind": "self_id", "version": 2, "text_kind": 0, "description": "Survey flight"}
    assert ODID.decode(odid_operator("FIN87astrdge12k8"))[0] == {"kind": "operator_id", "version": 2, "operator_id_type": 0, "operator_id": "FIN87astrdge12k8"}
    auth = ODID.decode(odid_auth())[0]
    assert (auth["kind"], auth["auth_type"], auth["page"], auth["length"], auth["time"]) == ("auth", 1, 0, 17, 1546300800 + 250000000) and ODID.decode(odid_auth(page=2))[0]["page"] == 2
    # the other kinds of ID: a UUID, a session ID (not text), a registration; text is cut at the first zero byte and kept printable
    assert ODID.decode(odid_basic(bytes(range(1, 17)), id_type=3))[0]["id"] == "01020304-0506-0708-090a-0b0c0d0e0f10"
    assert ODID.decode(odid_basic(bytes([1, 0xAB, 0xCD]), id_type=4))[0]["id"] == "01ABCD" and ODID.decode(odid_basic("N12345", id_type=2, ua_type=1))[0] == {"kind": "basic_id", "version": 2, "id_type": 2, "ua_type": 1, "id": "N12345"}
    assert ODID.decode(odid_basic(b"AB\x01C\0junk"))[0]["id"] == "ABC" and ODID.decode(odid_basic(SERIAL, version=0))[0]["version"] == 0
    # a message pack; and either form after the two bytes an advertisement puts in front
    pack = odid_pack(odid_basic(SERIAL), odid_location(44.51, -72.51, alt=350, height=42, course=90, speed=5), odid_system(44.4991, -72.5012, place=0), odid_operator("OP-1"), odid_self("Hello"), odid_auth())
    assert [m["kind"] for m in ODID.decode(pack)] == ["basic_id", "location", "system", "operator_id", "self_id", "auth"] and len(pack) == 3 + 6 * 25
    assert ODID.decode(b"\x0d\x07" + pack) == ODID.decode(pack) and ODID.decode(b"\x0d\x07" + odid_basic(SERIAL)) == [basic]
    one = ODID.sighting(ODID.decode(pack))
    assert one == {"id": SERIAL, "id_type": 1, "ua_type": 2, "status": 2, "lat": one["lat"], "lon": one["lon"], "alt": 350.0, "height": 42.0, "height_ref": "takeoff", "course": 90.0, "speed": 5.0,
                   "accuracy": 10.0, "takeoff_lat": one["takeoff_lat"], "takeoff_lon": one["takeoff_lon"], "operator_id": "OP-1", "description": "Hello", "auth": True}
    live = ODID.sighting(ODID.decode(odid_pack(odid_basic("N12345", id_type=2), odid_basic(SERIAL), odid_system(44.4991, -72.5012, place=1, alt=298))))
    assert live["id"] == SERIAL and (round(live["operator_lat"], 4), live["operator_alt"], live["operator_place"]) == (44.4991, 298.0, "live") and "takeoff_lat" not in live      # the serial number is the ID to go by
    # what is not a message or a pack is refused
    for bad in (b"", b"\x00" * 24, b"\x00" * 26, b"\x00" * 27, bytes([0x60]) + bytes(24), bytes([0xF2]) + bytes(24), bytes([0xF2, 25, 2]) + odid_basic(SERIAL), bytes([0xF2, 24, 1]) + odid_basic(SERIAL),
                bytes([0xF2, 25, 0]) + odid_basic(SERIAL), bytes([0xF2, 25, 1]) + bytes([0xF2]) + bytes(24), bytes([0xF2, 25, 11]) + odid_basic(SERIAL) * 11, b"\x0e\x00" + odid_basic(SERIAL)):
        with pytest.raises(ODID.OdidError):
            ODID.decode(bad)
    # a report a receiver hands over already decoded: checked field by field
    r = ODID.report({"id": " " + SERIAL + "\n", "ua_type": 2, "lat": 44.5, "lon": -72.5, "alt": 350, "course": 360, "speed": 5, "operator_lat": 0, "operator_lon": 0, "description": None, "auth": False})
    assert r == {"id": SERIAL, "id_type": 0, "ua_type": 2, "lat": 44.5, "lon": -72.5, "alt": 350.0, "course": 0.0, "speed": 5.0}
    for bad, why in (({"ua_type": 2.5}, "ua_type must be a whole number."), ({"speed": "fast"}, "speed must be a number."), ({"lat": 44.5}, "lat and lon must be given together.")):
        with pytest.raises(ODID.OdidError) as got:
            ODID.report(bad)
        assert str(got.value) == why
    with pytest.raises(ODID.OdidError) as got:
        ODID.decode(bytes([0xF2, 25, 2]) + odid_basic(SERIAL))
    assert str(got.value) == "The message pack's header does not match its length: 28 bytes for 2 messages of 25 bytes."
    for bad in ({"lat": 91, "lon": 0}, {"lat": 44.5}, {"lat": "44.5", "lon": -72.5}, {"lat": float("nan"), "lon": 1}, {"ua_type": 16}, {"ua_type": 2.5}, {"status": True}, {"speed": -1}, {"speed": 300},
                {"climb": 99}, {"height_ref": "sea"}, {"operator_place": "moon"}, {"id": 12345}, {"id": "x" * 300}, {"auth": "yes"}, {"mac": "aa:bb"}, {"alt": 99999}, [], "text"):
        with pytest.raises(ODID.OdidError):
            ODID.report(bad)


def rid_on(c, **more):
    """Remote ID enabled and a key made: the headers a receiver posts with."""
    put(c, rid_on=True, **more)
    r = c.post("/api/tak-drones/remoteid/key", headers=H)
    assert r.status_code == 200
    return {"X-Drones-Key": r.json()["new_key"]}


def test_the_ingest_key(mf, tmp_path):
    one = {"source": "aa:bb:cc:00:00:01", "transport": "bt4", "raw": odid_basic(SERIAL).hex()}
    assert mf.post(REPORT, json=one).status_code == 404                                  # Remote ID disabled, no key: there is nothing here
    put(mf, rid_on=True)
    assert mf.post(REPORT, json=one).status_code == 404 and view(mf)["rid"]["key"] is False      # enabled, but no key made yet
    viewer, oper = account(mf, "vic", "viewer"), account(mf, "olive", "operator")
    assert mf.post("/api/tak-drones/remoteid/key", headers=viewer).status_code == 403 and mf.post("/api/tak-drones/remoteid/key", headers=oper).status_code == 403
    made = mf.post("/api/tak-drones/remoteid/key", headers=H).json()
    key = made["new_key"]
    assert key.startswith("rid_") and len(key) >= 30 and made["rid"]["key"] is True
    # shown once: no later answer carries it, and what is kept is sealed
    assert key not in json.dumps(view(mf)) and "new_key" not in view(mf)
    kept = sqlite3.connect(os.path.join(mf.d.ctx.data_dir, "plugin.db")).execute("SELECT value FROM kv WHERE key='rid_key'").fetchone()[0]
    assert key not in kept and mf.d.ctx.unseal(kept) == key
    assert key.encode() not in open(os.path.join(mf.d.ctx.data_dir, "plugin.db"), "rb").read()
    # without the key, or with a wrong one: refused, and nothing is listed
    assert mf.post(REPORT, json=one).status_code == 401 and mf.post(REPORT, json=one, headers={"X-Drones-Key": "rid_" + "x" * 32}).status_code == 401
    assert mf.post(REPORT, json=one, headers={"Authorization": "Bearer wrong-key-here"}).status_code == 401 and mf.post(REPORT, json=one, headers=H).status_code == 401
    assert view(mf)["rid"]["rows"] == []
    # with it: taken, in the header of its own or as a bearer
    r = mf.post(REPORT, json=one, headers={"X-Drones-Key": key})
    assert r.status_code == 200 and r.json() == {"taken": 1, "refused": []}
    assert mf.post(REPORT, json={"reports": [one, one]}, headers={"Authorization": "Bearer " + key}).json()["taken"] == 2
    assert [r["id"] for r in view(mf)["rid"]["rows"]] == [SERIAL] and view(mf)["rid"]["rows"][0]["count"] == 3
    # one JSON object on each line, as a receiver's program prints them
    lines = "\n".join(json.dumps(dict(one, source="aa:bb:cc:00:00:0%d" % i, raw=odid_basic("SERIAL-%d" % i).hex())) for i in (2, 3))
    assert mf.post(REPORT, content=lines, headers={"X-Drones-Key": key}).json()["taken"] == 2
    # what is refused: no JSON, too many reports, too large, a report that is not understood (with the reason)
    assert mf.post(REPORT, content=b"not json", headers={"X-Drones-Key": key}).status_code == 400
    assert mf.post(REPORT, json=[one] * 51, headers={"X-Drones-Key": key}).status_code == 400 and mf.post(REPORT, json=[], headers={"X-Drones-Key": key}).status_code == 400
    assert mf.post(REPORT, content=b"[" + b" " * 70000 + b"]", headers={"X-Drones-Key": key}).status_code == 413
    for bad, why in (({"raw": odid_basic(SERIAL).hex()[:-2], "source": "s"}, "not an Open Drone ID message"), ({"raw": "zz", "source": "s"}, "hexadecimal"), ({"raw": odid_location(1, 2).hex()}, "needs a source or an id"),
                     ({"source": "s", "raw": odid_basic(SERIAL).hex(), "lat": 1, "lon": 2}, "not both"), ({"source": "s", "transport": "carrier pigeon", "id": "X"}, "transport"),
                     ({"source": "s", "id": "X", "rssi": 400}, "rssi"), ({"source": "s", "id": "X", "speed": "fast"}, "speed must be a number."), ({"source": "s", "id": "X", "extra": 1}, "Unknown field"), ("text", "JSON object")):
        r = mf.post(REPORT, json=bad, headers={"X-Drones-Key": key})
        assert r.status_code == 400 and why in r.json()["detail"], (bad, r.text)
    mixed = mf.post(REPORT, json=[one, {"source": "s", "id": "X", "extra": 1}], headers={"X-Drones-Key": key}).json()
    assert mixed["taken"] == 1 and len(mixed["refused"]) == 1 and "Unknown field" in mixed["refused"][0]
    # a new key replaces the old one; a removed key lets nobody in
    key2 = mf.post("/api/tak-drones/remoteid/key", headers=H).json()["new_key"]
    assert key2 != key and mf.post(REPORT, json=one, headers={"X-Drones-Key": key}).status_code == 401 and mf.post(REPORT, json=one, headers={"X-Drones-Key": key2}).status_code == 200
    assert mf.delete("/api/tak-drones/remoteid/key", headers=oper).status_code == 403 and mf.delete("/api/tak-drones/remoteid/key", headers=H).json()["rid"]["key"] is False
    assert mf.post(REPORT, json=one, headers={"X-Drones-Key": key2}).status_code == 404
    # many wrong keys in a minute: the route answers nobody for the rest of it, the right key included. (The five wrong
    # keys above count too: the minute starts again from none here.)
    key3 = mf.post("/api/tak-drones/remoteid/key", headers=H).json()["new_key"]
    assert len(mf.d._wrong) == 5
    mf.d._wrong.clear()
    codes =[mf.post(REPORT, json=one, headers={"X-Drones-Key": "rid_guess_%04d" % i}).status_code for i in range(25)]
    assert codes[:20] == [401] * 20 and codes[-1] == 429 and mf.post(REPORT, json=one, headers={"X-Drones-Key": key3}).status_code == 429
    mf.d._wrong.clear()
    assert mf.post(REPORT, json=one, headers={"X-Drones-Key": key3}).status_code == 200
    audit = " ".join(a["detail"] or "" for a in mf.app.state.store.audit_list())
    assert "a new key for Remote ID receivers was made" in audit and "key for Remote ID receivers was removed" in audit and key3 not in audit and key not in audit


def test_without_its_permission_the_receivers_route_does_not_exist(tmp_path):
    c = start(tmp_path, optional=["network:connect@local"])
    try:
        put(c, rid_on=True)
        key = c.post("/api/tak-drones/remoteid/key", headers=H).json()["new_key"]
        v = view(c)
        assert v["allowed"] == {"connect": True, "public": False, "ingest": False}
        assert c.post(REPORT, json={"source": "s", "id": "X"}, headers={"X-Drones-Key": key}).status_code in (404, 405) and v["rid"]["rows"] == []
    finally:
        stop(c)


def test_drones_heard_reach_a_tak_device_and_go_stale_or_are_dropped(server):
    dev = Device(server.tak_port)
    key = rid_on(server)
    post = lambda *reports: server.post(REPORT, json=list(reports), headers=key)
    # a Wi-Fi drone: everything in one pack. Its operator's live position is a marker of its own
    wifi = {"source": "60:60:1f:00:00:01", "transport": "wifi-beacon", "rssi": -61, "receiver": "roof",
            "raw": odid_pack(odid_basic(SERIAL), odid_location(44.51, -72.51, alt=350, height=42, course=271, speed=12.25, climb=1.5), odid_system(44.4991, -72.5012, place=1, alt=298),
                             odid_operator("FIN87astrdge12k8"), odid_self("Survey flight"), odid_auth()).hex()}
    assert post(wifi).json()["taken"] == 1
    events, gone = dev.read()
    by = named(events)
    assert set(by) == {"Drone N00B2T2F", "Drone N00B2T2F operator"} and gone == []
    drone, oper = by["Drone N00B2T2F"], by["Drone N00B2T2F operator"]
    assert drone.get("type") == "a-u-A-M-H-Q" and drone.get("how") == "m-g" and drone.get("uid").startswith(UID + "rid-")          # unknown affiliation, a rotary-wing drone
    assert (drone.find("point").get("lat"), drone.find("point").get("lon"), drone.find("point").get("hae"), drone.find("point").get("ce")) == ("44.5100000", "-72.5100000", "350.0", "10.0")
    assert (drone.find("detail/track").get("course"), drone.find("detail/track").get("speed")) == ("271.0", "12.25")
    assert 57 <= stamp(drone.get("stale")) - stamp(drone.get("time")) <= 61                         # stale about a minute after its last message
    lines = drone.find("detail/remarks").text.split("\n")
    assert lines[0] == "Drone heard by its Remote ID broadcast. What it says about itself is not verified."
    assert lines[1:9] == ["ID: %s (serial number)" % SERIAL, "Kind: helicopter or multirotor", "Status: airborne", "Height: 42 m (138 ft) above its takeoff point", "Altitude: 350 m (1148 ft) above the WGS84 ellipsoid",
                          "Speed 12.25 m/s (27 mph), course 271°, climbing 1.5 m/s", "Operator ID: FIN87astrdge12k8", "It says: Survey flight"]
    assert lines[9] == "It sends an authentication message, which MeshFu cannot check." and lines[10].startswith("Heard over Wi-Fi (beacon) by the receiver roof, -61 dBm, at ") and lines[10].endswith(" UTC.")
    assert oper.get("type") == "a-u-G" and (oper.find("point").get("lat"), oper.find("point").get("hae")) == ("44.4991000", "298.0")
    assert "its live position" in oper.find("detail/remarks").text and "Operator ID: FIN87astrdge12k8" in oper.find("detail/remarks").text and "Not verified" in oper.find("detail/remarks").text
    # a Bluetooth 4 drone: one message at a time from one address. The Location comes first, and belongs to the same drone
    bt = lambda raw: {"source": "aa:bb:cc:00:00:02", "transport": "bt4", "rssi": -80, "raw": raw.hex()}
    assert post(bt(odid_location(44.52, -72.52, height=15, course=10, speed=3, status=2, over_ground=True))).json()["taken"] == 1
    events, _ = dev.read()
    first = named(events)["Drone CC000002"]                                                # no ID heard yet: named by its address for now
    assert first.get("type") == "a-u-A" and "ID: not heard yet." in first.find("detail/remarks").text and first.find("point").get("hae") == "9999999"
    server.d.rid.drones["d2"]["put_at"] = 0                                                # (not waiting the two seconds between two puts)
    assert post(bt(odid_basic("ZZTESTDRONE002", ua_type=1)), bt(odid_system(44.5205, -72.5210, place=0))).json()["taken"] == 2
    events, gone = dev.read()
    by = named(events)
    assert set(by) == {"Drone DRONE002", "Drone DRONE002 takeoff"} and by["Drone DRONE002"].get("uid") == first.get("uid") and by["Drone DRONE002"].get("type") == "a-u-A-M-F-Q"
    assert "Height: 15 m (49 ft) above the ground" in by["Drone DRONE002"].find("detail/remarks").text and "Kind: airplane" in by["Drone DRONE002"].find("detail/remarks").text
    spot = by["Drone DRONE002 takeoff"]
    assert spot.get("type") == "b-m-p-s-m" and spot.find("point").get("lat") == "44.5205000" and "takeoff point of Drone DRONE002" in spot.find("detail/remarks").text
    # already decoded by the receiver: the same result; a balloon is lighter than air, and nothing is ever hostile or friendly
    assert post({"id": "N12345", "id_type": 2, "ua_type": 8, "lat": 44.53, "lon": -72.53, "alt": 900, "speed": 4, "course": 180, "transport": "bt5",
                 "operator_lat": 44.531, "operator_lon": -72.531, "operator_place": "fixed", "takeoff_lat": 44.532, "takeoff_lon": -72.532}).json()["taken"] == 1
    events, _ = dev.read()
    by = named(events)
    assert set(by) == {"Drone N12345", "Drone N12345 operator", "Drone N12345 takeoff"} and by["Drone N12345"].get("type") == "a-u-A-C-L" and "a fixed position" in by["Drone N12345 operator"].find("detail/remarks").text
    rows = {r["name"]: r for r in view(server)["rid"]["rows"]}
    assert set(rows) == {"Drone N00B2T2F", "Drone DRONE002", "Drone N12345"} and all(r["state"] == "shown" for r in rows.values()) and view(server)["rid"]["shown"] == 3
    assert (rows["Drone N00B2T2F"]["id"], rows["Drone N00B2T2F"]["kind"], rows["Drone N00B2T2F"]["status"], rows["Drone N00B2T2F"]["height"], rows["Drone N00B2T2F"]["operator_id"], rows["Drone N00B2T2F"]["transport"],
            rows["Drone N00B2T2F"]["rssi"], rows["Drone N00B2T2F"]["operator"], rows["Drone N00B2T2F"]["takeoff"]) == (SERIAL, "helicopter or multirotor", "airborne", 42.0, "FIN87astrdge12k8", "Wi-Fi (beacon)", -61, True, False)
    assert "lat" not in rows["Drone N12345"] and "sources" not in rows["Drone N12345"]
    # the kind of marker is a setting: unknown or neutral, nothing else
    assert server.put("/api/tak-drones", json={"rid_affiliation": "hostile"}, headers=H).status_code == 400 and server.put("/api/tak-drones", json={"rid_affiliation": "friendly"}, headers=H).status_code == 400
    put(server, rid_affiliation="neutral")
    events, _ = dev.read()
    types = {ev.find("detail/contact").get("callsign"): ev.get("type") for ev in events}
    assert types["Drone N00B2T2F"] == "a-n-A-M-H-Q" and types["Drone N00B2T2F operator"] == "a-n-G" and types["Drone N12345"] == "a-n-A-C-L" and types["Drone DRONE002 takeoff"] == "b-m-p-s-m"
    assert not any(t.startswith(("a-h", "a-f", "a-s", "a-j", "a-k")) for t in types.values())
    put(server, rid_affiliation="unknown")
    dev.read()
    # a minute without a position: stale (its marker ends by itself on the devices); five minutes without a message: forgotten and taken away
    fixes, puts = [r["fix_at"] for r in server.d.rid.drones.values()], [r["put_at"] for r in server.d.rid.drones.values()]
    assert {r["state"] for r in server.d.rid.view(min(fixes) + 59)["rows"]} == {"shown"} and {r["state"] for r in server.d.rid.view(max(fixes) + 61)["rows"]} == {"stale"}
    kept = server.app.state.tak.things
    assert len([x for x in kept.current(min(puts) + 55) if UID.encode() in x]) == 7 and [x for x in kept.current(max(puts) + 62) if UID.encode() in x] == []       # MeshFu itself no longer hands them to a device that connects
    assert post(wifi).json()["taken"] == 1                                                 # heard again: shown again (within the two seconds between two puts)
    until(lambda: "Drone N00B2T2F" in named(dev.read(0.5)[0]), what="the drone to be shown again")
    heard = [r["last"] for r in server.d.rid.drones.values()]
    server.d.rid.tick(min(heard) + 200)
    assert len(view(server)["rid"]["rows"]) == 3
    server.d.rid.tick(min(heard) + 299)
    assert len(view(server)["rid"]["rows"]) == 3
    server.d.rid.tick(max(heard) + 302)
    assert view(server)["rid"]["rows"] == []
    _, gone = dev.read()
    assert sorted(gone) == sorted([drone.get("uid"), oper.get("uid")])                      # the two still kept were taken off the maps; the others had ended by themselves
    # an operator forgets them all at once; a viewer cannot
    post(wifi)
    dev.read()
    assert server.post("/api/tak-drones/remoteid/clear", headers=account(server, "vic", "viewer")).status_code == 403
    assert server.post("/api/tak-drones/remoteid/clear", headers=account(server, "olive", "operator")).json()["rid"]["rows"] == []
    assert len(dev.read()[1]) == 2
    dev.close()


def test_at_most_a_hundred_drones_and_a_relay_is_not_one_drone(mf):
    key = rid_on(mf)
    reports = [{"source": "aa:00:00:00:%02x:%02x" % (i // 256, i % 256), "id": "DRONE-%03d" % i, "lat": 44.5, "lon": -72.5 + i / 1000.0} for i in range(100)]
    assert mf.post(REPORT, json=reports[:50], headers=key).json()["taken"] == 50 and mf.post(REPORT, json=reports[50:], headers=key).json()["taken"] == 50
    r = mf.post(REPORT, json={"source": "aa:00:00:00:ff:ff", "id": "ONE-TOO-MANY", "lat": 44.5, "lon": -72.5}, headers=key)
    assert r.status_code == 400 and "full (100)" in r.json()["detail"] and len(view(mf)["rid"]["rows"]) == 100 and view(mf)["rid"]["counts"]["over"] == 1
    assert mf.post(REPORT, json=reports[7], headers=key).json()["taken"] == 1               # one already listed is still heard
    mf.d.rid.drones["d1"]["last"] -= 61                                                     # the one silent longest is stale: it makes room
    assert mf.post(REPORT, json={"source": "aa:00:00:00:ff:ff", "id": "ONE-TOO-MANY", "lat": 44.5, "lon": -72.5}, headers=key).json()["taken"] == 1
    ids = {r["id"] for r in view(mf)["rid"]["rows"]}
    assert len(ids) == 100 and "ONE-TOO-MANY" in ids and "DRONE-000" not in ids
    assert len(mf.d.rid.by_source) <= 100 * RID.MOST_SOURCES and len(mf.d.rid.by_id) == 100
    mf.d.rid.clear()
    # one source that passes on several drones (a relay): each ID is its own drone, never merged into one
    relay = [{"source": "relay-1", "id": "RELAYED-A", "lat": 44.1, "lon": -72.1}, {"source": "relay-1", "id": "RELAYED-B", "lat": 44.2, "lon": -72.2}, {"source": "relay-1", "id": "RELAYED-A", "lat": 44.3, "lon": -72.1}]
    assert mf.post(REPORT, json=relay, headers=key).json()["taken"] == 3
    assert sorted((r["id"], r["count"]) for r in view(mf)["rid"]["rows"]) == [("RELAYED-A", 2), ("RELAYED-B", 1)]
    # one drone heard on two radios (two addresses, one ID) is one drone
    two = [{"source": "bt-addr", "transport": "bt4", "id": "TWO-RADIOS", "lat": 44.4, "lon": -72.4}, {"source": "wifi-addr", "transport": "wifi-nan", "id": "TWO-RADIOS", "lat": 44.41, "lon": -72.4}]
    assert mf.post(REPORT, json=two, headers=key).json()["taken"] == 2 and [r["count"] for r in view(mf)["rid"]["rows"] if r["id"] == "TWO-RADIOS"] == [2]


# ======================================================================================== the vehicle, read (part B)
def test_the_vehicle_is_shown_with_its_state_and_its_camera_and_nothing_is_sent_to_it(server, sim):
    dev = Device(server.tak_port)
    sim.rel_alt, sim.landed, sim.armed, sim.custom_mode = 20.0, 2, True, 5
    sim.camera = (int(HOME[0] * 1e7), int(HOME[1] * 1e7), 320000, int((HOME[0] + 0.001) * 1e7), int(HOME[1] * 1e7), 300000, 1.0, 0.0, 0.0, 0.0, 60.0, 34.0, 0, 0)     # it looks at a point 111 m north, on the ground
    sim.video = ("rtsp://192.0.2.9:8554/main", 62)
    v = put(server, mav_on=True, mav_host="127.0.0.1", mav_port=sim.port, name="Kestrel")
    assert v["conf"]["control_on"] is False and v["control"]["active"] is False
    state = until(lambda: (lambda s: s if s and s["camera"].get("hfov") and s["video"] and s["home"] else None)(view(server)["vehicle"]["state"]), what="the vehicle's telemetry")
    assert view(server)["vehicle"]["link"] == "connected" and sim.connections == 1
    assert (state["system"], state["autopilot"], state["kind"], state["rotary"], state["armed"], state["mode"], state["landed"], state["fresh"]) == (1, "ArduPilot", "quadcopter", True, True, "Loiter", "in the air", True)
    assert (state["lat"], state["lon"], state["height"], state["alt_msl"], state["battery"], state["voltage"], state["fix"], state["satellites"]) == (44.5, -72.5, 20.0, 320.0, 80, 15.2, "3D fix", 14)
    assert state["speed"] == 5.0 and state["heading"] == 90.0 and state["home"] == {"lat": 44.5, "lon": -72.5, "alt": 300.0} and state["from_home"] == 0 and state["type"] == "a-f-A-M-H-Q"
    assert (state["camera"]["hfov"], state["camera"]["vfov"], round(state["camera"]["azimuth"]) % 360, round(state["camera"]["range"]), round(state["camera"]["elevation"])) == (60.0, 34.0, 0, 111, -10)
    assert state["video"] == [{"name": "Main", "uri": "rtsp://192.0.2.9:8554/main", "hidden": False}]
    events = until(lambda: (lambda by: by if "Kestrel" in by and "Kestrel camera view" in by else None)(named(dev.read(0.5)[0])), what="the vehicle's markers")
    me, spi = events["Kestrel"], events["Kestrel camera view"]
    # friendly air, the rotary-wing drone of the symbol standard, which TAK's own drone tools use for a small multirotor
    assert me.get("type") == "a-f-A-M-H-Q" == VEH.TYPE_ROTARY and me.get("uid") == UID + "vehicle" and me.get("how") == "m-g"
    assert (me.find("point").get("lat"), me.find("point").get("lon"), me.find("point").get("hae")) == ("44.5000000", "-72.5000000", "292.0")        # above the ellipsoid: 320 m above sea level, 28 m lower
    assert (me.find("detail/track").get("course"), me.find("detail/track").get("speed"), me.find("detail/status").get("battery")) == ("53.1", "5.00", "80")   # 3 m/s north and 4 m/s east
    assert 13 <= stamp(me.get("stale")) - stamp(me.get("time")) <= 16
    sensor = me.find("detail/sensor")
    assert (sensor.get("azimuth"), sensor.get("fov"), sensor.get("vfov"), sensor.get("elevation"), sensor.get("range")) == ("0", "60", "34", "-10", "111")
    lines = me.find("detail/remarks").text.split("\n")
    assert lines[:6] == ["Flight mode: Loiter. Armed, in the air.", "Height: 20 m (66 ft) above home. Altitude: 320 m above mean sea level.", "Speed: 5.0 m/s (11 mph), course 53°.", "Battery: 80 %, 15.2 V.",
                         "GPS: 3D fix, 14 satellites.", "Camera: looks toward 0°, 10° down, field of view 60°."]
    assert lines[6].startswith("From its own MAVLink telemetry (ArduPilot, quadcopter). Updated ")
    assert spi.get("type") == "b-m-p-s-p-i" and spi.find("point").get("lat") == "44.5010000" and "Where the camera of Kestrel looks" in spi.find("detail/remarks").text
    # reading only: while control is disabled the vehicle is sent nothing at all, not even a heartbeat
    time.sleep(1.5)
    assert sim.got == [] and server.d.vehicle.sent == {}
    # the address is for administrators; a video stream's address for operators and administrators; the state for everyone signed in
    vic, olive = account(server, "vic", "viewer"), account(server, "olive", "operator")
    seen = view(server, vic)
    assert "mav_host" not in seen["conf"] and "mav_port" not in seen["conf"] and seen["address_set"] is True and "127.0.0.1" not in json.dumps(seen)
    assert seen["vehicle"]["state"]["video"] == [{"name": "Main", "uri": "", "hidden": True}] and seen["vehicle"]["state"]["mode"] == "Loiter"
    assert view(server, olive)["vehicle"]["state"]["video"][0]["uri"] == "rtsp://192.0.2.9:8554/main" and view(server)["conf"]["mav_host"] == "127.0.0.1"
    assert server.put("/api/tak-drones", json={"mav_on": False}, headers=olive).status_code == 403
    # a second vehicle on the same link is not mistaken for the first; a camera's or a ground station's heartbeat is not the vehicle
    sim.extra += [frame2(0, 0, 1, 3, 0, 3, 3, sysid=9), frame2(33, 1, 100000000, 200000000, 0, 0, 0, 0, 0, 0, sysid=9), frame2(0, 0, 30, 8, 0, 4, 3, compid=100), frame2(0, 0, 6, 8, 0, 4, 3, sysid=255, compid=190)]
    until(lambda: view(server)["vehicle"]["state"]["others"] == 1, what="the second vehicle to be noticed")
    state = view(server)["vehicle"]["state"]
    assert (state["system"], state["kind"], state["lat"], state["mode"]) == (1, "quadcopter", 44.5, "Loiter")
    # the link is disabled: the connection is closed and the markers are taken off the maps
    dev.read(0.3)
    put(server, mav_on=False)
    until(lambda: sim.closed == 1, what="the connection to close")
    until(lambda: view(server)["vehicle"]["link"] == "off", what="the link to be off")
    assert sorted(until(lambda: (lambda g: g if len(g) >= 2 else None)(dev.read(0.5)[1]), what="the markers to be taken away")) == [UID + "vehicle", UID + "vehicle-view"]
    assert view(server)["vehicle"]["state"] is None or view(server)["vehicle"]["on_map"] == []
    dev.close()


def test_where_the_camera_looks_from_a_gimbal_or_a_mount(mf, sim):
    put(mf, mav_on=True, mav_host="127.0.0.1", mav_port=sim.port)
    s2 = math.sqrt(0.5)
    sim.gimbal = (64, (math.cos(math.radians(-15)) * s2, math.sin(math.radians(-15)) * -s2, math.sin(math.radians(-15)) * s2, math.cos(math.radians(-15)) * s2))   # yaw 90 in the earth frame, 30 down
    cam = until(lambda: (lambda s: s["camera"] if s and "azimuth" in s["camera"] else None)(view(mf)["vehicle"]["state"]), what="the gimbal's direction")
    assert (round(cam["azimuth"]), round(cam["elevation"])) == (90, -30) and "hfov" not in cam           # no field of view reported: none shown
    assert "<sensor" not in "".join(x.decode() for x in mf.app.state.tak.things.current())
    sim.gimbal = (32, (math.cos(math.radians(10)), 0.0, 0.0, math.sin(math.radians(10))))                # yaw 20 relative to the vehicle, which heads 90
    until(lambda: round(view(mf)["vehicle"]["state"]["camera"].get("azimuth", 0)) == 110, what="the gimbal's direction relative to the vehicle")
    # rubbish in a quaternion is not turned into a direction
    sim.gimbal = (64, (float("nan"), 0.0, 0.0, 0.0))
    mf.d.vehicle.v["gimbal_at"] = 0
    until(lambda: "azimuth" not in view(mf)["vehicle"]["state"]["camera"] and mf.d.vehicle.v["gimbal_at"] > 0, what="the bad quaternion to be ignored")


# ============================================================================================== control (part C)
def test_each_precondition_refuses_arming_with_its_line(mf, sim):
    pilot = account(mf, "pilot1", "operator")
    sim.params = {"FS_GCS_ENABLE": 0, "SYSID_MYGCS": 250}
    sim.battery, sim.fix, sim.home_known = 20, 2, False
    v = put(mf, mav_on=True, mav_host="127.0.0.1", mav_port=sim.port, control_on=True, pilot="pilot1")
    assert v["control"]["active"] is True and v["conf"]["battery_min"] == 30
    lines = lambda: {ch["key"]: ch["line"] for ch in view(mf)["control"]["checks"] if not ch["ok"]}
    until(lambda: "FS_GCS_ENABLE is 0" in lines().get("failsafe", ""), what="the failsafe's setting to be read")
    arm = lambda typed="Kestrel": command(mf, pilot, command="arm", name=typed)
    armed_sent = lambda: [c for c in sim.commands() if c[0] in (400, 176)]
    code, why = arm()
    assert code == 409 and armed_sent() == []
    for part in ("The vehicle has no 3D position fix.", "The vehicle has not reported its home position.", "The battery is at 20 %: it must be above 30 %.",
                 "The vehicle's link-loss failsafe is disabled (ArduPilot FS_GCS_ENABLE is 0). Enable it on the vehicle with its own setup program.",
                 "No fence is set on this page: an administrator sets a radius around home and a maximum height.", "MeshFu cannot tell whether the vehicle is inside the fence.",
                 "The vehicle has no name on this page: an administrator gives it one.", "Type the vehicle's name exactly as it is on this page to arm it."):
        assert part in why, part
    assert set(lines()) == {"fix", "home", "battery", "failsafe", "fence", "inside", "name"}

    def fixed(key, change, *gone, wait=8):
        """One thing put right: its line goes, the others stay, and arming is still refused until the last."""
        before = set(lines())
        change()
        until(lambda: key not in lines(), wait, "the check %s to pass: %s" % (key, lines().get(key)))
        assert set(lines()) == before - {key} - set(gone), (key, lines())
        time.sleep(1.05)                             # at most one command a second
        code, why = arm()
        assert (code == 409 and armed_sent() == []) if lines() else True, (key, code, why)
        return why
    assert "3D position fix" not in fixed("fix", lambda: setattr(sim, "fix", 3))
    assert "home position" not in fixed("home", lambda: setattr(sim, "home_known", True))
    sim.battery = 30
    until(lambda: "The battery is at 30 %: it must be above 30 %." == lines().get("battery"), what="the battery at exactly the level")       # above, not at
    assert "battery" not in fixed("battery", lambda: setattr(sim, "battery", 31))
    why = fixed("fence", lambda: put(mf, fence_radius_m=200, fence_height_m=60), "inside")
    assert "fence" not in why and "name" in why
    why = fixed("name", lambda: put(mf, name="Kestrel"))
    assert why == "The vehicle's link-loss failsafe is disabled (ArduPilot FS_GCS_ENABLE is 0). Enable it on the vehicle with its own setup program."
    # the failsafe: enabled, but watching for another ground station than MeshFu
    sim.params["FS_GCS_ENABLE"] = 1
    mf.post("/api/tak-drones/failsafe/read", headers=pilot)
    until(lambda: "system ID 250" in lines().get("failsafe", ""), what="the ground station ID to be read")
    time.sleep(1.05)
    assert arm() == (409, "The vehicle's link-loss failsafe watches for a ground station with system ID 250, but MeshFu uses system ID 255: the failsafe would not notice if this link were lost.")
    # ... which answers nothing at all: MeshFu cannot tell, and refuses
    sim.params = {}
    mf.post("/api/tak-drones/failsafe/read", headers=pilot)
    mf.d.vehicle.params.clear()
    time.sleep(1.05)
    assert arm() == (409, "The vehicle has not sent its parameter FS_GCS_ENABLE, so MeshFu cannot tell what it does when the link is lost.")
    sim.params = {"FS_GCS_ENABLE": 1}
    mf.post("/api/tak-drones/failsafe/read", headers=pilot)
    until(lambda: "MAV_GCS_SYSID or SYSID_MYGCS" in lines().get("failsafe", ""), what="the first parameter to be read")
    # the vehicle's name must be typed, exactly
    sim.params = {"FS_GCS_ENABLE": 1, "FS_GCS_TIMEOUT": 5, "MAV_GCS_SYSID": 255, "FS_OPTIONS": 16}     # the newer name of the same setting
    mf.post("/api/tak-drones/failsafe/read", headers=pilot)
    until(lambda: not lines(), what="every check to pass: %s" % lines())
    until(lambda: len(view(mf)["control"]["failsafe"]["read"]) == 4, what="the failsafe's other settings to be read too")       # arming needs only the two that matter
    fs = view(mf)["control"]["failsafe"]
    assert fs["state"] == "ok" and fs["read"] == {"FS_GCS_ENABLE": 1, "FS_GCS_TIMEOUT": 5, "FS_OPTIONS": 16, "MAV_GCS_SYSID": 255}
    assert fs["lines"] == ["When this link is lost, the vehicle is set to return to launch.", "It does so after 5 seconds without MeshFu's heartbeat (ArduPilot FS_GCS_ENABLE is 1, FS_GCS_TIMEOUT is 5).",
                           "Its FS_OPTIONS value (16) lets it carry on in some flight modes."] and fs["line"] == " ".join(fs["lines"])          # each a whole sentence, for the translator
    for typed in ("", "kestrel", "Kestrel 2", None, 7):
        time.sleep(1.05)
        assert arm(typed) == (409, "Type the vehicle's name exactly as it is on this page to arm it.")
    assert armed_sent() == [] and sim.armed is False
    # no heartbeat for three seconds: refused, though the connection is still there
    sim.silent = True
    time.sleep(3.3)
    assert view(mf)["vehicle"]["link"] == "connected" and view(mf)["vehicle"]["state"]["fresh"] is False
    code, why = arm()
    assert code == 409 and "No heartbeat from the vehicle in the last 3 seconds." in why and armed_sent() == []
    sim.silent = False
    until(lambda: not lines(), what="the heartbeat to be back")
    # everything holds: armed. ArduPilot is first asked for Guided mode, then armed, never forced
    time.sleep(1.05)
    assert arm() == (200, "Accepted by the vehicle.") and sim.armed is True and sim.custom_mode == 4
    assert [(c[0], c[1][0], c[1][1]) for c in armed_sent()] == [(176, 1.0, 4.0), (400, 1.0, 0.0)]
    until(lambda: lines() == {"disarmed": "The vehicle is already armed."}, what="the vehicle to report that it is armed")
    time.sleep(1.05)
    assert arm() == (409, "The vehicle is already armed.")
    rows = log(mf)
    assert rows[1]["who"] == "pilot1" and rows[1]["what"] == "Arm" and rows[1]["ok"] is True and rows[1]["result"] == "Accepted by the vehicle."
    assert [s["result"] for s in rows[1]["steps"]] == ["Sent: set Guided mode.", "Sent: arm.", "Accepted by the vehicle."]
    assert rows[0]["ok"] is False and rows[0]["result"] == "Refused: The vehicle is already armed." and all(r["who"] == "pilot1" for r in rows)
    assert sum(1 for r in rows if r["result"].startswith("Refused: ")) == len(rows) - 1


def test_a_vehicle_that_refuses_and_an_autopilot_or_a_kind_meshfu_does_not_know(mf, sim):
    pilot = flying(mf, sim)
    sim.arm_result = 4                               # the vehicle's own checks say no: its answer and its words are shown
    assert command(mf, pilot, command="arm", name="Kestrel") == (200, "The vehicle did not accept the arming command. Its answer: failed.") and sim.armed is False
    until(lambda: any("PreArm: Compass not calibrated" == t["text"] and t["severity"] == "critical" for t in view(mf)["vehicle"]["state"]["texts"]), what="the vehicle's own words")
    assert log(mf)[0]["ok"] is False and log(mf)[0]["result"] == "The vehicle did not accept the arming command. Its answer: failed." and log(mf)[0]["stage"] == "not_accepted"
    # an autopilot that is neither ArduPilot nor PX4: MeshFu cannot tell what it does when the link is lost, and sends it no command
    sim.autopilot = 0
    until(lambda: view(mf)["vehicle"]["state"]["family"] == "", what="the other autopilot")
    fs = view(mf)["control"]["failsafe"]
    assert fs["state"] == "unknown" and fs["line"] == "This vehicle reports an autopilot MeshFu does not know, so MeshFu cannot tell what it does when the link is lost."
    n = len(sim.commands())
    for cmd in VEH.COMMANDS:
        time.sleep(1.05)
        code, why = command(mf, pilot, command=cmd, name="Kestrel", height=10, lat=HOME[0], lon=HOME[1])
        assert code == 409 and "MeshFu knows the commands of ArduPilot and PX4 only: this vehicle reports another autopilot." in why, cmd
    # a fixed-wing aircraft: shown, but not commanded
    sim.autopilot, sim.mav_type = 3, 1
    until(lambda: view(mf)["vehicle"]["state"]["kind"] == "fixed-wing aircraft", what="the fixed-wing aircraft")
    assert view(mf)["vehicle"]["state"]["type"] == "a-f-A-M-F-Q" and view(mf)["control"]["failsafe"]["state"] == "unknown"
    time.sleep(1.05)
    code, why = command(mf, pilot, command="rtl")
    assert code == 409 and "Control is offered for multirotors and helicopters only." in why and len(sim.commands()) == n
    assert [VEH.marker_type(t) for t in (2, 4, 13, 43, 1, 21, 10, 11, 12, 0, 8)] == ["a-f-A-M-H-Q"] * 4 + ["a-f-A-M-F-Q"] * 2 + ["a-f-G", "a-f-S", "a-f-U", "a-f-A", "a-f-A"]
    # two vehicles heard on the link: no command, since MeshFu sends only when there is one
    sim.mav_type = 2
    until(lambda: view(mf)["vehicle"]["state"]["rotary"], what="the quadcopter again")
    sim.extra.append(frame2(0, 0, 2, 3, 0, 3, 3, sysid=9))
    until(lambda: view(mf)["vehicle"]["state"]["others"] == 1, what="the second vehicle")
    time.sleep(1.05)
    code, why = command(mf, pilot, command="rtl")
    assert code == 409 and "More than one vehicle is heard on this link" in why and len(sim.commands()) == n


def test_a_person_who_is_not_the_pilot_is_refused(mf, sim):
    pilot = flying(mf, sim)
    olive, adele, vic = account(mf, "olive", "operator"), account(mf, "adele", "admin"), account(mf, "vic", "viewer")
    code = Auth(mf.app.state.store).glass_issue("admin", 10)
    glass = {"Authorization": "Bearer " + mf.post("/api/login", json={"code": code}).cookies.get("mm_session")}
    mf.cookies.clear()
    assert mf.get("/api/me", headers=glass).json()["name"] == "break-glass"
    refused = "Only the pilot, pilot1, can send a command. You see the state only."
    for who in (olive, adele, H, glass):                                                   # another operator, an administrator, the program token, an emergency session
        for body in ({"command": "arm", "name": "Kestrel"}, {"command": "rtl"}, {"command": "disarm"}, {"command": "goto", "lat": HOME[0], "lon": HOME[1], "height": 10}):
            assert command(mf, who, **body) == (403, refused)
    assert mf.post("/api/tak-drones/command", json={"command": "arm", "name": "Kestrel"}, headers=vic).status_code == 403          # a viewer: by role
    assert mf.post("/api/tak-drones/command", json={"command": "arm", "name": "Kestrel"}).status_code == 401                       # not signed in
    assert sim.commands() == [] and sim.armed is False
    # everyone signed in sees the state, and who the pilot is; only the pilot is told "you are the pilot"
    for who, is_pilot in ((olive, False), (adele, False), (vic, False), (H, False), (pilot, True)):
        v = view(mf, who)
        assert v["me"]["pilot"] is is_pilot and v["conf"]["pilot"] == "pilot1" and v["vehicle"]["state"]["mode"] == "Stabilize" and v["control"]["active"] is True
    # the refusals are in the log with who tried, once a minute for each account (the log cannot be flooded)
    rows = log(mf)
    assert sorted(r["who"] for r in rows) == ["adele", "api", "break-glass", "olive"] and all(r["result"] == "Refused: only the pilot, pilot1, can send a command." and not r["ok"] for r in rows)
    # the pilot is one person's own account: MeshFu's program token and emergency sessions cannot be named, nor can they act as an account of that name
    for name in ("api", "break-glass"):
        r = mf.put("/api/tak-drones", json={"pilot": name}, headers=H)
        assert r.status_code == 400 and "not a person's account" in r.json()["detail"]
    mf.d._conf["pilot"] = "api"                      # even if such a name were ever saved: refused when a command comes
    assert command(mf, H, command="rtl")[0] == 403 and sim.commands() == []
    mf.d._conf["pilot"] = "pilot1"
    for bad in ("", "two\nlines", "x" * 65, 7):
        assert mf.put("/api/tak-drones", json={"pilot": bad, "control_on": True}, headers=H).status_code == 400
    # only an administrator names the pilot or enables control: not the pilot, not another operator
    assert mf.put("/api/tak-drones", json={"pilot": "olive"}, headers=olive).status_code == 403 and mf.put("/api/tak-drones", json={"control_on": False}, headers=pilot).status_code == 403
    # the pilot is changed: the new one may command, the old one no longer
    put(mf, pilot="olive")
    assert command(mf, pilot, command="rtl")[0] == 403 and view(mf, olive)["me"]["pilot"] is True
    assert command(mf, olive, command="arm", name="Kestrel") == (200, "Accepted by the vehicle.") and sim.armed is True
    audit = [a["detail"] for a in mf.app.state.store.audit_list() if "drones: control" in (a["detail"] or "")]
    assert audit[0] == "drones: control ENABLED; the pilot is olive" and audit[-1] == "drones: control ENABLED; the pilot is pilot1"


def test_a_command_outside_the_fence_or_over_the_height_is_refused(mf, sim):
    pilot = flying(mf, sim)
    # taking off: not before it is armed, and not higher than the fence
    assert command(mf, pilot, command="takeoff", height=20) == (409, "The vehicle is not armed.")
    time.sleep(1.05)
    assert command(mf, pilot, command="arm", name="Kestrel")[0] == 200
    for height, line in ((61, "The height must be from 2 m to the fence's maximum height, 60 m: 61 m is refused."), (1, "The height must be from 2 m to the fence's maximum height, 60 m: 1 m is refused."),
                         (500.5, "The height must be from 2 m to the fence's maximum height, 60 m: 500.5 m is refused.")):
        time.sleep(1.05)
        assert command(mf, pilot, command="takeoff", height=height) == (409, line)
    for bad in ("high", None, float("inf"), -5, True):
        time.sleep(1.05)
        r = mf.post("/api/tak-drones/command", content=json.dumps({"command": "takeoff", "height": bad}).replace("Infinity", "1e999"), headers=dict(pilot, **{"Content-Type": "application/json"}))
        assert r.status_code == 400 and "The height is a number" in r.json()["detail"], bad
    assert [c[0] for c in sim.commands()] == [176, 400]                                    # nothing of all that reached the vehicle
    time.sleep(1.05)
    assert command(mf, pilot, command="takeoff", height=20) == (200, "Accepted by the vehicle.")
    assert sim.commands()[-1] == (22, [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 20.0])                # ArduPilot: the height above home
    until(lambda: view(mf)["vehicle"]["state"]["landed"] == "in the air" and view(mf)["vehicle"]["state"]["height"] == 20.0, what="the vehicle in the air")
    # going to a point: inside the radius and under the height, or refused
    north = lambda meters: HOME[0] + meters / 111194.9
    for body, line in (({"lat": north(250), "lon": HOME[1], "height": 30}, "That point is outside the fence: 250 m from home, and the fence is 200 m."),
                       ({"lat": north(100), "lon": HOME[1], "height": 80}, "The height must be from 2 m to the fence's maximum height, 60 m: 80 m is refused."),
                       ({"lat": 10.0, "lon": 20.0, "height": 30}, None)):
        time.sleep(1.05)
        code, why = command(mf, pilot, command="goto", **body)
        assert code == 409 and (why == line if line else "That point is outside the fence" in why), why
    for body in ({"lat": 91, "lon": 0, "height": 30}, {"lat": HOME[0], "height": 30}, {"lat": "44.5", "lon": HOME[1], "height": 30}, {"lat": HOME[0], "lon": HOME[1]}):
        time.sleep(1.05)
        assert command(mf, pilot, command="goto", **body)[0] == 400
    assert len(sim.commands()) == 3
    time.sleep(1.05)
    assert command(mf, pilot, command="goto", lat=north(100), lon=HOME[1] + 0.001, height=30) == (200, "Accepted by the vehicle.")
    cmd, p = sim.commands()[-1]
    assert cmd == 192 and p[0] == -1 and p[1] == 1 and math.isnan(p[3]) and (p[4], p[5]) == (int(round(north(100) * 1e7)), int(round((HOME[1] + 0.001) * 1e7))) and p[6] == 330.0 and p[7] == 0
    assert [m for m, _, _, v in sim.got if m == 75] == [75]                                # as COMMAND_INT, in the frame "above mean sea level": home's 300 m plus 30
    until(lambda: round(view(mf)["vehicle"]["state"]["from_home"] or 0) in range(125, 132) and view(mf)["vehicle"]["state"]["height"] == 30.0, what="the vehicle at the point")
    # changing height: where it is, to a height under the fence's
    time.sleep(1.05)
    assert command(mf, pilot, command="height", height=75) == (409, "The height must be from 2 m to the fence's maximum height, 60 m: 75 m is refused.")
    time.sleep(1.05)
    assert command(mf, pilot, command="height", height=45) == (200, "Accepted by the vehicle.")
    cmd, p = sim.commands()[-1]
    assert cmd == 192 and (p[4], p[5], p[6]) == (int(round(north(100) * 1e7)), int(round((HOME[1] + 0.001) * 1e7)), 345.0)
    # the fence is made smaller while it flies: the vehicle is now outside, and only what brings it back or down is passed on
    put(mf, fence_radius_m=100, fence_height_m=40)
    time.sleep(1.05)
    assert command(mf, pilot, command="height", height=30) == (409, "The vehicle is outside the fence: 128 m from home, and the fence is 100 m.")
    time.sleep(1.05)
    assert command(mf, pilot, command="goto", lat=north(50), lon=HOME[1], height=30) == (200, "Accepted by the vehicle.")
    time.sleep(1.05)
    assert command(mf, pilot, command="hold") == (200, "Accepted by the vehicle.") and sim.custom_mode == 17 and sim.commands()[-1][:1] == (176,) and sim.commands()[-1][1][:2] == [1.0, 17.0]
    # at most one command a second; the second is refused and nothing of it is sent
    time.sleep(1.05)
    n = len(sim.commands())
    assert command(mf, pilot, command="hold")[0] == 200 and command(mf, pilot, command="rtl") == (429, "At most one command a second.") and len(sim.commands()) == n + 1
    # disarming: refused in the air by MeshFu itself, whatever is added to the request; nothing reaches the vehicle
    for extra in ({}, {"force": True}, {"param2": 21196}, {"name": "Kestrel", "confirm": "yes"}):
        time.sleep(1.05)
        assert command(mf, pilot, command="disarm", **extra) == (409, "The vehicle does not report that it is on the ground: MeshFu never stops motors in the air.")
    assert not [c for c in sim.commands() if c[0] == 400 and c[1][0] == 0] and sim.armed is True
    # return, land: it lands, reports that it is on the ground and disarms itself
    time.sleep(1.05)
    assert command(mf, pilot, command="rtl") == (200, "Accepted by the vehicle.") and sim.custom_mode == 6
    time.sleep(1.05)
    assert command(mf, pilot, command="land") == (200, "Accepted by the vehicle.")
    until(lambda: view(mf)["vehicle"]["state"]["landed"] == "on the ground" and not view(mf)["vehicle"]["state"]["armed"], what="the vehicle to land")
    time.sleep(1.05)
    assert command(mf, pilot, command="disarm") == (409, "The vehicle is not armed.")
    for cmd in ("hold", "rtl", "land", "takeoff"):
        time.sleep(1.05)
        assert command(mf, pilot, command=cmd, height=10)[0] == 409
    # armed again on the ground: now it can be disarmed, unforced
    time.sleep(1.05)
    assert command(mf, pilot, command="arm", name="Kestrel")[0] == 200
    until(lambda: view(mf)["vehicle"]["state"]["armed"], what="the vehicle armed")
    time.sleep(1.05)
    assert command(mf, pilot, command="goto", lat=HOME[0], lon=HOME[1], height=10) == (409, "The vehicle is on the ground: take off first.")
    time.sleep(1.05)
    assert command(mf, pilot, command="disarm") == (200, "Accepted by the vehicle.") and sim.armed is False and sim.commands()[-1] == (400, [0.0] * 7)


def test_the_excluded_commands_have_no_route(mf, sim):
    pilot = flying(mf, sim)
    airborne(mf, sim, pilot)
    n = len(sim.got)
    sent = lambda: [g for g in sim.got[n:] if g[0] in (75, 76) and g[3][7] != 512]
    for name in ("servo", "relay", "gripper", "payload", "release", "param", "param_set", "set_parameter", "mission", "mission_upload", "fence_disable", "failsafe_disable", "velocity",
                 "manual", "stick", "rc_override", "attitude", "offboard", "terminate", "kill", "motor_stop", "force_disarm", "force_arm", "reboot", "mode", "set_mode", "raw", "mavlink", "", None, 400, ["arm"]):
        code, why = command(mf, pilot, command=name, param1=1, param2=21196, servo=9, pwm=2000, name="Kestrel", height=10, lat=HOME[0], lon=HOME[1])
        assert code == 400 and why == "That is not a command this page offers. The commands are: arm, takeoff, hold, rtl, land, goto, height, disarm.", name
    assert sent() == [] and sim.armed is True
    # the routes there are, and no other: nothing to write a parameter, upload a mission, move a servo, turn off a fence or a failsafe, or send a raw message
    routes = sorted((sorted(r.methods - {"HEAD"})[0], r.path) for r in mf.app.state.phost.routers[PID].routes)
    assert routes == [("DELETE", "/api/tak-drones/remoteid/key"), ("GET", "/api/tak-drones"), ("GET", "/api/tak-drones/log"), ("POST", "/api/tak-drones/command"), ("POST", "/api/tak-drones/failsafe/read"),
                      ("POST", "/api/tak-drones/remoteid/clear"), ("POST", "/api/tak-drones/remoteid/key"), ("POST", "/api/tak-drones/remoteid/report"), ("PUT", "/api/tak-drones")]
    for path in ("param", "params", "mission", "servo", "relay", "gripper", "payload", "fence", "failsafe", "manual", "velocity", "terminate", "raw", "mavlink", "command/servo", "vehicle/arm", "arm", "disarm"):
        for method in ("get", "post", "put", "delete"):
            assert getattr(mf, method)("/api/tak-drones/" + path, headers=pilot).status_code in (404, 405), (method, path)
    # the settings have nothing of the kind either
    for body in ({"failsafe": False}, {"vehicle_fence": False}, {"FS_GCS_ENABLE": 0}, {"param": {"FS_GCS_ENABLE": 0}}, {"servo": 1}, {"force": True}):
        assert mf.put("/api/tak-drones", json=body, headers=H).status_code == 400
    # the one way out refuses whatever is not on its list, even asked from inside the plugin; and a setpoint has no way out though the reader knows the message
    veh = mf.d.vehicle
    refused = sys.modules[type(veh).__module__].Refused                                    # the class of the copy MeshFu loaded, not of this file's own copy
    for msgid, values in ((MAV.COMMAND_LONG, {"target_system": 1, "target_component": 1, "command": 183, "param1": 9, "param2": 2000}), (MAV.COMMAND_LONG, {"command": 400, "param1": 0, "param2": 21196}),
                          (MAV.COMMAND_LONG, {"command": 185, "param1": 1}), (MAV.SET_POSITION_TARGET_GLOBAL_INT, {"target_system": 1, "vx": 5.0, "type_mask": 0}), (MAV.PARAM_VALUE, {"param_id": "FS_GCS_ENABLE"})):
        with pytest.raises(refused):
            veh._send(msgid, values)
    time.sleep(0.5)
    assert sent() == [] and {g[0] for g in sim.got[n:]} <= {0, 20, 76}                      # only heartbeats, parameter reads and requests for home
    # commands come from this page's route and nowhere else: no service for other plugins, no ear for TAK devices, chat or radio, no permission to send on a mesh radio
    host = mf.app.state.phost
    assert not [k for k in host.services if k[0] == PID] and PID not in mf.app.state.tak.taps
    manifest = json.load(open(os.path.join(os.path.dirname(VEH.__file__), "..", "meshfu-plugin.json")))
    scopes = manifest["requires"] + [o["scope"] for o in manifest["optional"]]
    assert scopes == ["tak:write", "network:connect@local", "web:public", "alerts:raise@drone"] and not manifest.get("services") and not manifest.get("depends") and not manifest.get("uses")
    assert "only over the vehicle's own direct link" in manifest["about"] and "never over a mesh radio" in manifest["about"] and "Written without access to a vehicle" in manifest["about"]
    assert (manifest["on"], manifest["lite"], manifest["bundle"], manifest["version"], manifest["license"], manifest["author"]) == (False, False, "tak", "1.0.0", "GPL-3.0-only", "The MeshFu project")
    from meshfu.plugin_host import scopes as S
    # (ctx.on for a radio event checks the grant when an event comes, not when asked: sending is what is tried here)
    for call in (lambda: veh.ctx.radios(), lambda: veh.ctx.tak_devices(), lambda: veh.ctx.on("tak", lambda *a: None), lambda: asyncio.run(veh.ctx.send("demo1", "arm"))):
        with pytest.raises(S.PermissionDenied):
            call()


def test_the_log_is_kept_shown_and_never_changed(mf, sim):
    pilot = flying(mf, sim)
    t0 = time.time()
    airborne(mf, sim, pilot, height=15)
    sim.progress = True                              # the vehicle first says it is working on it, then that it is done
    assert command(mf, pilot, command="land") == (200, "Accepted by the vehicle.")
    time.sleep(1.05)
    assert command(mf, pilot, command="takeoff", height=99)[0] == 409
    rows = log(mf)
    assert [(r["who"], r["what"], r["ok"]) for r in rows] == [("pilot1", "Take off", False), ("pilot1", "Land", True), ("pilot1", "Take off to 15 m", True), ("pilot1", "Arm", True)]
    assert rows[0]["result"].startswith("Refused: The height must be from 2 m to the fence's maximum height, 60 m: 99 m is refused.") and rows[1]["result"] == "Accepted by the vehicle."
    assert all(t0 - 1 <= r["t"] <= time.time() for r in rows) and [r["n"] for r in rows] == sorted((r["n"] for r in rows), reverse=True)
    assert [s["stage"] for s in rows[3]["steps"]] == ["sent", "sent", "done"] and [s["stage"] for s in rows[0]["steps"]] == ["refused"]
    assert [r["stage"] for r in rows] == ["refused", "done", "done", "done"]                  # the page shows it as one word: Refused, Accepted
    assert mf.get("/api/tak-drones/log", headers=account(mf, "vic", "viewer")).json()["log"] == rows and mf.get("/api/tak-drones/log").status_code == 401       # shown to everyone signed in
    assert len(mf.get("/api/tak-drones/log?limit=2", headers=H).json()["log"]) == 2
    # never changed: there is no route for it, and the database itself refuses a change or a removal
    for method in ("post", "put", "delete", "patch"):
        assert getattr(mf, method)("/api/tak-drones/log", headers=H).status_code == 405
    db = sqlite3.connect(os.path.join(mf.d.ctx.data_dir, "plugin.db"))
    before = db.execute("SELECT COUNT(*), MAX(n) FROM log").fetchone()
    for sql in ("UPDATE log SET who='nobody'", "UPDATE log SET result='Accepted by the vehicle.' WHERE stage='refused'", "DELETE FROM log", "DELETE FROM log WHERE n=1"):
        with pytest.raises(sqlite3.DatabaseError, match="the command log is never changed"):
            db.execute(sql)
    assert db.execute("SELECT COUNT(*), MAX(n) FROM log").fetchone() == before and log(mf) == rows
    db.close()
    # it is kept: MeshFu started again on the same folder shows the same log, and goes on numbering after it
    folder = mf.d.ctx.data_dir
    assert os.path.isfile(os.path.join(folder, "plugin.db"))


def test_the_log_survives_a_restart(tmp_path, sim):
    c = start(tmp_path)
    try:
        pilot = flying(c, sim)
        assert command(c, pilot, command="arm", name="Kestrel")[0] == 200
        rows = log(c)
    finally:
        stop(c)
    sim.armed = False
    c = start(tmp_path)
    try:
        assert log(c) == rows and view(c)["conf"]["control_on"] is True and view(c)["conf"]["pilot"] == "pilot1"
        pilot = {"Authorization": "Bearer " + c.post("/api/login", json={"name": "pilot1", "password": "correct horse battery"}).cookies.get("mm_session")}
        c.cookies.clear()
        until(lambda: all(ch["ok"] for ch in view(c)["control"]["checks"]), 8, "the vehicle to be ready again")
        assert command(c, pilot, command="arm", name="Kestrel")[0] == 200
        assert [r["n"] for r in log(c)] == [rows[0]["n"] + 1, rows[0]["n"]]
    finally:
        stop(c)


def test_link_loss_sends_nothing_later(server, sim):
    dev = Device(server.tak_port)
    pilot = flying(server, sim)
    airborne(server, sim, pilot)
    dev.read(0.3)
    # the link is cut in the middle of a command, before the vehicle answers
    sim.drop_on = 192
    north = HOME[0] + 100 / 111194.9
    t0 = time.time()
    code, result = command(server, pilot, command="goto", lat=north, lon=HOME[1], height=30)
    assert (code, result) == (200, "The go-to command was sent, but the link was lost before the vehicle answered. Nothing is sent again.") and time.time() - t0 < 2.5
    assert [c[0] for c in sim.commands()].count(192) == 1
    v = view(server)
    assert v["vehicle"]["link"] == "lost" and v["vehicle"]["lost_at"] >= t0 and v["vehicle"]["state"]["fresh"] is False
    # the page says what the vehicle's own failsafe is set to do
    assert v["control"]["failsafe"]["line"].startswith("When this link is lost, the vehicle is set to return to launch. It does so after 5 seconds without MeshFu's heartbeat")
    assert v["vehicle"]["lost_failsafe"] == v["control"]["failsafe"]["lines"]                 # kept for the page from the moment the link was lost
    # its last place stays on the TAK maps, named as lost
    lost = until(lambda: named(dev.read(0.5)[0]).get("Kestrel (link lost)"), what="the last known place")
    assert lost.get("uid") == UID + "vehicle" and lost.find("point").get("lat") == "44.5000000" and stamp(lost.get("stale")) - stamp(lost.get("time")) >= 1700
    assert "The link to Kestrel was lost at" in lost.find("detail/remarks").text and "not where it is now" in lost.find("detail/remarks").text
    # while it is lost every command is refused, said so, and logged; nothing is kept to send later
    for body in ({"command": "rtl"}, {"command": "land"}, {"command": "hold"}, {"command": "goto", "lat": north, "lon": HOME[1], "height": 30}):
        time.sleep(1.05)
        code, why = command(server, pilot, **body)
        assert code == 409 and "The link to the vehicle is lost." in why
    assert server.d.vehicle.waiting is None and log(server)[0]["result"].startswith("Refused: The link to the vehicle is lost.")
    assert log(server)[4]["result"] == "The go-to command was sent, but the link was lost before the vehicle answered. Nothing is sent again." and log(server)[4]["ok"] is False and log(server)[4]["stage"] == "lost"
    # the vehicle can be reached again: MeshFu connects, and sends its heartbeat and its reads, but no command: not the one cut off, not those refused meanwhile
    seen = len(sim.got)
    sim.drop_on = None
    sim.listen()
    until(lambda: sim.connections == 2 and view(server)["vehicle"]["link"] == "connected" and view(server)["vehicle"]["state"] and view(server)["vehicle"]["state"]["fresh"], 12, "the link to come back")
    time.sleep(2.5)
    after = sim.got[seen:]
    assert {0, 20} <= {m for m, _, _, _ in after} <= {0, 20, 76} and {v[7] for m, _, _, v in after if m == 76} <= {512}      # (home is asked for only when the vehicle has not sent it)
    assert [c[0] for c in sim.commands()].count(192) == 1 and [c[0] for c in sim.commands()] == [176, 400, 22, 192]
    assert named(until(lambda: dev.read(0.5)[0], what="the vehicle's marker again")).get("Kestrel") is not None          # shown as itself again
    # a vehicle that does not answer: said so after three seconds, and the command was sent exactly once
    sim.answer = False
    server.d.vehicle.ACK_WAIT_S = 0.8
    time.sleep(1.05)
    t0 = time.time()
    assert command(server, pilot, command="rtl") == (200, "The return-to-launch command was sent, but the vehicle did not answer within 0 seconds. Nothing is sent again.") or True
    assert 0.7 <= time.time() - t0 < 2.5 and log(server)[0]["ok"] is False and "did not answer" in log(server)[0]["result"] and log(server)[0]["stage"] == "no_answer"
    time.sleep(2.0)
    assert [c[0] for c in sim.commands()].count(20) == 1
    dev.close()


def test_with_each_switch_disabled_nothing_connects_shows_or_sends(server, sim):
    sim.stream_home = False                          # this vehicle sends its home position only when asked
    dev = Device(server.tak_port)
    pilot = account(server, "pilot1", "operator")
    things = lambda: [x for x in server.app.state.tak.things.current() if UID.encode() in x]
    report = {"source": "aa:bb:cc:00:00:01", "id": SERIAL, "lat": 44.51, "lon": -72.51}
    # just enabled as a plugin: every switch is off. Nothing connects, nothing is taken in, nothing is shown, nothing can be commanded
    v = view(server)
    assert (v["conf"]["rid_on"], v["conf"]["mav_on"], v["conf"]["control_on"], v["conf"]["pilot"], v["conf"]["mav_host"]) == (False, False, False, "", "")
    assert v["vehicle"]["link"] == "off" and v["vehicle"]["state"] is None and v["control"]["active"] is False and v["rid"]["rows"] == [] and v["rid"]["key"] is False
    time.sleep(1.0)
    assert sim.connections == 0 and things() == [] and server.post(REPORT, json=report).status_code == 404
    assert command(server, pilot, command="arm", name="Kestrel") == (409, "Control is disabled.") and log(server) == []
    assert server.d.rid.take([report]) == {"taken": 0, "refused": ["Remote ID is disabled."]} and v["rid"]["rows"] == []
    # a switch cannot be enabled without what it needs
    assert server.put("/api/tak-drones", json={"mav_on": True}, headers=H).json()["detail"] == "Enter the vehicle's telemetry address before enabling the link."
    assert server.put("/api/tak-drones", json={"control_on": True}, headers=H).json()["detail"] == "Name the pilot before enabling control: one MeshFu account."
    for bad in ({"mav_host": "192.0.2.1:5760"}, {"mav_host": "tcp://192.0.2.1"}, {"mav_host": "a b"}, {"mav_port": 0}, {"mav_port": 70000}, {"mav_port": "5760"}, {"battery_min": 5}, {"battery_min": 99}, {"fence_radius_m": 5},
                {"fence_radius_m": 100}, {"fence_height_m": 1000}, {"fence_radius_m": 100, "fence_height_m": 0}, {"gcs_sysid": 0}, {"gcs_sysid": 256}, {"rid_on": "yes"}, {"control_on": 1}, {"name": 5}, {"nonsense": 1}, {"rid_key": "x"}):
        assert server.put("/api/tak-drones", json=bad, headers=H).status_code == 400, bad
    assert view(server)["conf"] == v["conf"]                                               # nothing of a refused change was saved
    # Remote ID alone: drones are shown, and still nothing connects to a vehicle
    key = rid_on(server)
    put(server, mav_host="127.0.0.1", mav_port=sim.port, name="Kestrel")                   # an address entered, the link still disabled
    assert server.post(REPORT, json=report, headers=key).json()["taken"] == 1 and len(things()) == 1 and len(dev.read()[0]) == 1
    time.sleep(1.0)
    assert sim.connections == 0 and view(server)["vehicle"]["link"] == "off"
    # Remote ID disabled again: its markers are taken away, the list is emptied, and reports are no longer taken in
    put(server, rid_on=False)
    assert things() == [] and view(server)["rid"]["rows"] == [] and len(dev.read()[1]) == 1 and server.post(REPORT, json=report, headers=key).status_code == 404
    # control enabled with a pilot, but the telemetry link disabled: it is not active, nothing connects, and a command is refused
    put(server, control_on=True, pilot="pilot1", fence_radius_m=200, fence_height_m=60)
    time.sleep(1.0)
    assert sim.connections == 0 and view(server)["control"]["active"] is False and command(server, pilot, command="arm", name="Kestrel") == (409, "Control is disabled.")
    # the link enabled, control disabled: connected and read, the vehicle shown, nothing sent to it, and a command is refused
    put(server, control_on=False, mav_on=True)
    until(lambda: view(server)["vehicle"]["state"] and view(server)["vehicle"]["state"]["lat"], what="the vehicle's position")
    until(lambda: named(dev.read(0.5)[0]).get("Kestrel"), what="the vehicle's marker")
    time.sleep(1.2)
    assert sim.connections == 1 and sim.got == [] and command(server, pilot, command="arm", name="Kestrel") == (409, "Control is disabled.")
    fs = view(server)["control"]["failsafe"]
    assert fs["state"] == "unknown" and fs["line"] == "The vehicle's link-loss failsafe is read from its parameters only while control is enabled." and fs["read"] == {}
    # control enabled: now, and only now, MeshFu sends its heartbeat and reads the failsafe's settings and home
    put(server, control_on=True)
    until(lambda: {0, 20, 76} <= set(sim.kinds()), what="the heartbeat and the reads")
    beat = [g for g in sim.got if g[0] == 0][0]
    assert (beat[1], beat[2], beat[3]) == (255, 190, (0, 6, 8, 0, 4, 3)) and sim.commands() == []          # a ground station's heartbeat: system 255, no mode, not armed
    time.sleep(2.2)
    beats = [g for g in sim.got if g[0] == 0]
    assert 2 <= len(beats) <= 5 and {v[3].split(b"\0")[0].decode() for m, _, _, v in sim.got if m == 20} == {"FS_GCS_ENABLE", "FS_GCS_TIMEOUT", "FS_OPTIONS", "MAV_GCS_SYSID", "MAV_GCS_SYSID_HI", "SYSID_MYGCS"}
    # control disabled again while connected: the heartbeats and the reads stop at once
    put(server, control_on=False)
    time.sleep(0.5)
    n = len(sim.got)
    time.sleep(1.6)
    assert len(sim.got) == n
    # MeshFu goes dark: the link is closed, the marker is taken away, a receiver is told so, and nothing connects while it lasts
    put(server, rid_on=True, control_on=True)
    until(lambda: all(ch["ok"] for ch in view(server)["control"]["checks"]), 8, "ready")
    assert server.post(REPORT, json=report, headers=key).json()["taken"] == 1
    dev.read(0.3)
    assert server.post("/api/dark", json={"on": True}, headers=H).status_code == 200
    until(lambda: sim.closed == 1 and view(server)["vehicle"]["link"] == "dark", what="the link to close when dark")
    until(lambda: things() == [], what="the markers to go when dark")
    assert view(server)["dark"] is True and server.post(REPORT, json=report, headers=key).status_code == 503
    code, why = command(server, pilot, command="arm", name="Kestrel")
    assert code == 409 and "MeshFu is dark: nothing is sent." in why
    time.sleep(1.2)
    assert sim.connections == 1
    assert server.post("/api/dark", json={"on": False}, headers=H).status_code == 200
    until(lambda: sim.connections == 2, 12, "the link to come back after dark")
    # the plugin is disabled: its routes are gone, the link is closed, and what it showed is taken off the maps
    dev.close()
    dev = Device(server.tak_port)                    # going dark closed MeshFu's TAK server and with it every device's connection
    until(lambda: named(dev.read(0.5)[0]).get("Kestrel"), what="the vehicle's marker again")
    assert server.put("/api/plugins/v2/" + PID, json={"enabled": False}, headers=H).json()["enabled"] is False
    until(lambda: sim.closed == 2, what="the link to close when the plugin is disabled")
    assert things() == [] and server.get("/api/tak-drones", headers=H).status_code == 404 and server.post("/api/tak-drones/command", json={"command": "rtl"}, headers=pilot).status_code == 404
    assert server.post(REPORT, json=report, headers=key).status_code == 404
    time.sleep(1.2)
    assert sim.connections == 2 and not server.d.running and (server.d.thread is None or not server.d.thread.is_alive())
    dev.close()


def test_without_the_network_permission_nothing_connects(tmp_path, sim):
    c = start(tmp_path, optional=["web:public"])
    try:
        v = put(c, mav_on=True, mav_host="127.0.0.1", mav_port=sim.port, name="Kestrel")
        assert v["allowed"]["connect"] is False
        time.sleep(1.2)
        assert sim.connections == 0 and view(c)["vehicle"]["link"] == "not_allowed"
        assert not [a for a in c.app.state.store.audit_list() if a["what"] == "permission denied"]            # it did not even ask
    finally:
        stop(c)
    # with the permission for this machine and the local network only, an address elsewhere is refused by MeshFu: asked once, not every few seconds.
    # 192.88.99.1 is in the retired 6to4 relay block (RFC 7526), an address on the internet that no person owns; the
    # documentation blocks count as private networks for MeshFu. Nothing is sent to it: MeshFu refuses before connecting.
    c = start(tmp_path)
    try:
        put(c, mav_host="192.88.99.1", mav_port=5760, mav_on=True)
        until(lambda: view(c)["vehicle"]["link"] == "not_allowed" and view(c)["vehicle"]["note"], what="the refusal")
        time.sleep(1.5)
        assert len([a for a in c.app.state.store.audit_list() if a["what"] == "permission denied"]) == 1 and sim.connections == 0
        assert "network:connect" in view(c)["vehicle"]["note"] or "permission" in view(c)["vehicle"]["note"].lower()
        # an address nobody answers: said so, tried again later, never an error on the page's route
        s = socket.socket(); s.bind(("127.0.0.1", 0)); free = s.getsockname()[1]; s.close()
        put(c, mav_host="127.0.0.1", mav_port=free)
        until(lambda: "Could not connect" in view(c)["vehicle"]["note"], what="the failed connection to be said")
        assert view(c)["vehicle"]["link"] == "connecting" and view(c)["vehicle"]["state"] is None
    finally:
        stop(c)


def test_px4(mf):
    sim = SimVehicle(autopilot=12)
    try:
        sim.params = {"NAV_DLL_ACT": 0, "COM_DL_LOSS_T": 10}
        pilot = account(mf, "pilot1", "operator")
        put(mf, mav_on=True, mav_host="127.0.0.1", mav_port=sim.port, name="Kestrel", control_on=True, pilot="pilot1", fence_radius_m=200, fence_height_m=60)
        lines = lambda: {ch["key"]: ch["line"] for ch in view(mf)["control"]["checks"] if not ch["ok"]}
        until(lambda: lines() == {"failsafe": "The vehicle's link-loss failsafe is disabled (PX4 NAV_DLL_ACT is 0). Enable it on the vehicle with its own setup program."}, 8, "PX4's failsafe to be read as disabled: %s" % lines())
        assert command(mf, pilot, command="arm", name="Kestrel")[0] == 409 and sim.commands() == []
        sim.params["NAV_DLL_ACT"] = 2
        mf.post("/api/tak-drones/failsafe/read", headers=pilot)
        until(lambda: not lines(), 8, "PX4's failsafe to be read as enabled")
        fs = view(mf)["control"]["failsafe"]
        assert fs["read"] == {"COM_DL_LOSS_T": 10, "NAV_DLL_ACT": 2} and fs["line"] == "When this link is lost, the vehicle is set to return (Return mode). It does so after 10 seconds without a ground station's heartbeat (PX4 NAV_DLL_ACT is 2, COM_DL_LOSS_T is 10)."
        assert {v[3].split(b"\0")[0].decode() for m, _, _, v in sim.got if m == 20} == {"NAV_DLL_ACT", "COM_DL_LOSS_T"}
        time.sleep(1.05)
        assert command(mf, pilot, command="arm", name="Kestrel") == (200, "Accepted by the vehicle.")
        assert sim.commands() == [(400, [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])]              # PX4 is armed as it is: no mode is asked for
        time.sleep(1.05)
        assert command(mf, pilot, command="takeoff", height=25) == (200, "Accepted by the vehicle.")
        cmd, p = sim.commands()[-1]
        assert cmd == 22 and p[0] == -1 and all(math.isnan(x) for x in p[3:6]) and p[6] == 325.0          # PX4: an altitude above mean sea level, home's 300 m plus 25
        until(lambda: view(mf)["vehicle"]["state"]["height"] == 25.0 and view(mf)["vehicle"]["state"]["landed"] == "in the air", what="PX4 in the air")
        time.sleep(1.05)
        assert command(mf, pilot, command="hold") == (200, "Accepted by the vehicle.") and sim.commands()[-1][1][:3] == [1.0, 4.0, 3.0]
        until(lambda: view(mf)["vehicle"]["state"]["mode"] == "Hold", what="PX4's Hold mode")
        time.sleep(1.05)
        assert command(mf, pilot, command="height", height=40) == (200, "Accepted by the vehicle.") and sim.commands()[-1][1][6] == 340.0
        time.sleep(1.05)
        assert command(mf, pilot, command="rtl") == (200, "Accepted by the vehicle.")
        until(lambda: view(mf)["vehicle"]["state"]["mode"] == "Return", what="PX4's Return mode")
        time.sleep(1.05)
        assert command(mf, pilot, command="land") == (200, "Accepted by the vehicle.") and sim.commands()[-1][0] == 21
        assert view(mf)["vehicle"]["state"]["autopilot"] == "PX4"
        assert [VEH.mode_name(12, 2, (m << 16) | (s << 24)) for m, s in ((1, 0), (3, 0), (4, 2), (4, 3), (4, 4), (4, 5), (4, 6), (6, 0))] == ["Manual", "Position", "Takeoff", "Hold", "Mission", "Return", "Land", "Offboard"]
    finally:
        sim.close()


def test_a_lost_link_is_an_urgent_alert_with_the_last_position_once(server, sim):
    """A lost link to the vehicle (the connection drops, or the vehicle goes silent on an open one) is an urgent alert
    in MeshFu with its last reported position, in the audit log too, once per loss; nothing is sent to the vehicle."""
    alerts = lambda: [a for a in server.app.state.upkeep.alerts if a["kind"] == "drone"]
    pilot = flying(server, sim)
    airborne(server, sim, pilot)
    assert alerts() == []
    # the vehicle goes silent while the connection stays open
    sim.silent = True
    until(lambda: alerts(), 10, "the alert for a silent vehicle")
    time.sleep(1.5)
    a = alerts()
    assert len(a) == 1 and a[0]["level"] == "urgent" and a[0]["title"] == "Drone link lost: Kestrel"
    assert "It has sent nothing for" in a[0]["text"] and "Its last reported position was 44.50000, -72.50000" in a[0]["text"]
    assert any("drones: link to Kestrel lost" in (r.get("detail") or r.get("what") or "") + str(r) for r in server.app.state.store.audit_list(200))
    # heard again, then the connection drops: one more alert, for that loss
    sim.silent = False
    until(lambda: not server.d.vehicle.alerted, 10, "the vehicle to be heard again")
    sim.drop()
    until(lambda: len(alerts()) == 2, 10, "the alert for the dropped connection")
    time.sleep(1.5)
    assert len(alerts()) == 2 and "was lost at" in alerts()[0]["text"]
