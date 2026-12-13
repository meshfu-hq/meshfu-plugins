"""Parts B and C of the Drones plugin: one vehicle's MAVLink telemetry, read; and the control framework, which passes
on a small fixed set of commands from one named pilot. Written without access to a vehicle: everything here was
checked only against a simulated vehicle in the tests.

PART B, reading. MeshFu connects to ONE telemetry address an administrator names (TCP, opened by MeshFu through
ctx.connect) and reads what the vehicle sends: heartbeat, position, GPS, battery, home, landed state, texts, and what
the camera and gimbal report. While control is disabled MeshFu sends the vehicle nothing at all. The first autopilot
heard on the link is the vehicle; a second one is ignored, and control is refused while two are heard.

PART C, control. Disabled until an administrator enables it and names the pilot, one MeshFu account. While it is
enabled MeshFu sends, by itself, only three things, none of which flies the vehicle:
  a heartbeat once a second       so that the vehicle's own link-loss failsafe notices when this link is lost
  parameter reads                 the failsafe's settings (PARAM_REQUEST_READ), to show and check them
  a request for the home position (MAV_CMD_REQUEST_MESSAGE for HOME_POSITION), which the fence is measured from
Everything else is a command the pilot just gave on the page, checked again at the moment it is sent, sent once, and
written to the log with the vehicle's answer. Nothing is queued, nothing is repeated, and when the link is lost
whatever was waiting is dropped. What may leave on the link at all is decided in one place, allowed_out(): servos,
relays, grippers, parameter writes, missions, fences, flight termination, forced arming or disarming, manual control
and setpoints are not in it, so no route and no mistake elsewhere in this file can send them.

The commands and what is sent for each (https://mavlink.io/en/messages/common.html, the MAV_CMD entries; the command
protocol, https://mavlink.io/en/services/command.html):
  arm            MAV_CMD_COMPONENT_ARM_DISARM (400), param1 1, param2 0 (never 21196, which forces it)
  take off       MAV_CMD_NAV_TAKEOFF (22). ArduPilot Copter takes the height above home in param7 and takes off only in
                 Guided mode (ardupilot.org/dev/docs/copter-commands-in-guided-mode.html); PX4 takes an altitude above
                 mean sea level (docs.px4.io, flight modes "Takeoff"), so home's altitude is added.
  hold position  MAV_CMD_DO_SET_MODE (176) to the autopilot's own holding mode: ArduPilot Copter's Brake (mode 17), PX4's
                 Hold (main mode 4, sub mode 3)
  return         MAV_CMD_NAV_RETURN_TO_LAUNCH (20)
  land           MAV_CMD_NAV_LAND (21): where it is
  go to a point  MAV_CMD_DO_REPOSITION (192) as COMMAND_INT, frame MAV_FRAME_GLOBAL, default speed, "change mode" flag
  change height  the same, to the place the vehicle last reported, with the new height
  disarm         MAV_CMD_COMPONENT_ARM_DISARM (400), param1 0, param2 0; refused here unless the vehicle reports it is on
                 the ground (EXTENDED_SYS_STATE)
For ArduPilot, arming and taking off first ask for Guided mode (MAV_CMD_DO_SET_MODE, mode 4) when the vehicle is in
another mode, and go on only when the vehicle accepts that.

The link-loss failsafe, read from the vehicle's parameters:
  ArduPilot Copter   FS_GCS_ENABLE (0 disabled), FS_GCS_TIMEOUT, FS_OPTIONS, and the ground station ID it watches,
                     MAV_GCS_SYSID (SYSID_MYGCS in older versions): ardupilot.org/copter/docs/parameters.html and
                     ardupilot.org/copter/docs/gcs-failsafe.html
  PX4                NAV_DLL_ACT (0 disabled) and COM_DL_LOSS_T: docs.px4.io/main/en/advanced_config/parameter_reference.html
Another autopilot: MeshFu cannot tell, and refuses.
"""
import math, socket, threading, time

from . import mavlink as M

ROTARY = {2: "quadcopter", 3: "coaxial helicopter", 4: "helicopter", 13: "hexacopter", 14: "octocopter", 15: "tricopter", 29: "dodecacopter", 35: "decacopter",
          43: "multirotor"}
OTHER_TYPES = {0: "generic vehicle", 1: "fixed-wing aircraft", 7: "airship", 8: "free balloon", 9: "rocket", 10: "ground rover", 11: "boat", 12: "submarine",
               16: "flapping wing", 17: "kite", 19: "VTOL aircraft", 20: "VTOL aircraft", 21: "VTOL aircraft", 22: "VTOL aircraft", 23: "VTOL aircraft",
               24: "VTOL aircraft", 25: "VTOL aircraft", 28: "parafoil"}
FIXED_WING = {1, 19, 20, 21, 22, 23, 24, 25}
# the marker's type. Friendly, because it is the team's own vehicle. A-M-H-Q is the rotary-wing drone of MIL-STD-2525
# (air, rotary wing, drone/UAV) and the type TAK's own drone tools give a small multirotor, so TAK apps draw the drone
# symbol and accept a camera's field of view on it; A-M-F-Q is the fixed-wing drone. Ground, sea and underwater
# vehicles get the plain friendly type of their kind, nothing more claimed.
TYPE_ROTARY, TYPE_FIXED, TYPE_AIR, TYPE_GROUND, TYPE_SEA, TYPE_SUB = "a-f-A-M-H-Q", "a-f-A-M-F-Q", "a-f-A", "a-f-G", "a-f-S", "a-f-U"
TYPE_VIEW = "b-m-p-s-p-i"                         # "sensor point of interest": where a camera looks
COPTER_MODES = {0: "Stabilize", 1: "Acro", 2: "Altitude Hold", 3: "Auto", 4: "Guided", 5: "Loiter", 6: "RTL", 7: "Circle", 9: "Land", 11: "Drift", 13: "Sport",
                14: "Flip", 15: "AutoTune", 16: "PosHold", 17: "Brake", 18: "Throw", 19: "Avoid ADS-B", 20: "Guided (no GPS)", 21: "Smart RTL", 22: "FlowHold",
                23: "Follow", 24: "ZigZag", 25: "System ID", 26: "Autorotate", 27: "Auto RTL", 28: "Turtle"}
PX4_MAIN = {1: "Manual", 2: "Altitude", 3: "Position", 4: "Auto", 5: "Acro", 6: "Offboard", 7: "Stabilized"}
PX4_AUTO = {1: "Ready", 2: "Takeoff", 3: "Hold", 4: "Mission", 5: "Return", 6: "Land", 8: "Follow", 9: "Precision landing", 10: "VTOL takeoff"}
COPTER_GUIDED, COPTER_BRAKE, PX4_AUTO_MAIN, PX4_HOLD_SUB = 4, 17, 4, 3

CMD_RTL, CMD_LAND, CMD_TAKEOFF, CMD_SET_MODE, CMD_REPOSITION, CMD_ARM, CMD_REQUEST_MESSAGE = 20, 21, 22, 176, 192, 400, 512
COMMANDS = ("arm", "takeoff", "hold", "rtl", "land", "goto", "height", "disarm")
PLAIN = {"arm": "Arm", "takeoff": "Take off", "hold": "Hold position", "rtl": "Return to launch", "land": "Land", "goto": "Go to a point", "height": "Change height", "disarm": "Disarm"}
COMMAND_WORDS = {CMD_RTL: "return to launch", CMD_LAND: "land", CMD_TAKEOFF: "take off", CMD_SET_MODE: "set mode", CMD_REPOSITION: "go to", CMD_ARM: "arm or disarm"}
# what became of one step of a command, in whole sentences (the page looks each sentence up whole to translate it): for
# the words of each step, (not sent; sent, but the link was lost; sent, but no answer within %d seconds; not accepted)
STEP_LINES = {
    "set Guided mode": ("The request for Guided mode was not sent.", "The request for Guided mode was sent, but the link was lost before the vehicle answered.",
                        "The request for Guided mode was sent, but the vehicle did not answer within %d seconds.", "The vehicle did not accept the request for Guided mode."),
    "arm": ("The arming command was not sent.", "The arming command was sent, but the link was lost before the vehicle answered.",
            "The arming command was sent, but the vehicle did not answer within %d seconds.", "The vehicle did not accept the arming command."),
    "disarm": ("The disarming command was not sent.", "The disarming command was sent, but the link was lost before the vehicle answered.",
               "The disarming command was sent, but the vehicle did not answer within %d seconds.", "The vehicle did not accept the disarming command."),
    "take off": ("The takeoff command was not sent.", "The takeoff command was sent, but the link was lost before the vehicle answered.",
                 "The takeoff command was sent, but the vehicle did not answer within %d seconds.", "The vehicle did not accept the takeoff command."),
    "hold position": ("The request for Hold mode was not sent.", "The request for Hold mode was sent, but the link was lost before the vehicle answered.",
                      "The request for Hold mode was sent, but the vehicle did not answer within %d seconds.", "The vehicle did not accept the request for Hold mode."),
    "hold position (Brake mode)": ("The request for Brake mode was not sent.", "The request for Brake mode was sent, but the link was lost before the vehicle answered.",
                                   "The request for Brake mode was sent, but the vehicle did not answer within %d seconds.", "The vehicle did not accept the request for Brake mode."),
    "return to launch": ("The return-to-launch command was not sent.", "The return-to-launch command was sent, but the link was lost before the vehicle answered.",
                         "The return-to-launch command was sent, but the vehicle did not answer within %d seconds.", "The vehicle did not accept the return-to-launch command."),
    "land": ("The landing command was not sent.", "The landing command was sent, but the link was lost before the vehicle answered.",
             "The landing command was sent, but the vehicle did not answer within %d seconds.", "The vehicle did not accept the landing command."),
    "go to the point": ("The go-to command was not sent.", "The go-to command was sent, but the link was lost before the vehicle answered.",
                        "The go-to command was sent, but the vehicle did not answer within %d seconds.", "The vehicle did not accept the go-to command."),
    "change height": ("The command to change height was not sent.", "The command to change height was sent, but the link was lost before the vehicle answered.",
                      "The command to change height was sent, but the vehicle did not answer within %d seconds.", "The vehicle did not accept the command to change height."),
}
STEP_ANY = ("The command was not sent.", "The command was sent, but the link was lost before the vehicle answered.",
            "The command was sent, but the vehicle did not answer within %d seconds.", "The vehicle did not accept the command.")
# the vehicle's answer when it did not accept a step (MAV_RESULT, as mavlink.py's RESULT words it), each a whole sentence
ANSWERS = {1: "Its answer: temporarily rejected.", 2: "Its answer: denied.", 3: "Its answer: unsupported.", 4: "Its answer: failed.", 5: "Its answer: in progress.",
           6: "Its answer: cancelled.", 7: "Its answer: accepted only as COMMAND_LONG.", 8: "Its answer: accepted only as COMMAND_INT.", 9: "Its answer: unsupported frame.",
           10: "Its answer: not in control."}
# the link-loss failsafe's parameters, by autopilot: those that must answer (any one name of each group) and those that add words
FAILSAFE = {"ardupilot": {"need": (("FS_GCS_ENABLE",), ("MAV_GCS_SYSID", "SYSID_MYGCS")), "more": ("FS_GCS_TIMEOUT", "MAV_GCS_SYSID_HI", "FS_OPTIONS")},
            "px4": {"need": (("NAV_DLL_ACT",),), "more": ("COM_DL_LOSS_T",)}}
# what each value of the failsafe's setting makes the vehicle do, each a whole sentence (ArduPilot Copter's FS_GCS_ENABLE;
# PX4's NAV_DLL_ACT), from the parameter references named at the top of this file
COPTER_FS = {1: "When this link is lost, the vehicle is set to return to launch.",
             2: "When this link is lost, the vehicle is set to return to launch, or to continue its mission in Auto mode.",
             3: "When this link is lost, the vehicle is set to return along its own path (SmartRTL), or else to return to launch.",
             4: "When this link is lost, the vehicle is set to return along its own path (SmartRTL), or else to land.",
             5: "When this link is lost, the vehicle is set to land.",
             6: "When this link is lost, the vehicle is set to fly to its mission's landing sequence, or else to return to launch.",
             7: "When this link is lost, the vehicle is set to brake, or else to land."}
PX4_FS = {1: "When this link is lost, the vehicle is set to hold its position (Hold mode).",
          2: "When this link is lost, the vehicle is set to return (Return mode).",
          3: "When this link is lost, the vehicle is set to land (Land mode).",
          5: "When this link is lost, the vehicle is set to terminate the flight: its motors stop.",
          6: "When this link is lost, the vehicle is set to disarm: its motors stop."}
NAN = float("nan")
INT32_MAX, INT32_MIN = 2147483647, -2147483648


class Refused(Exception):
    def __init__(self, status, line):
        super().__init__(line)
        self.status, self.line = status, line


def distance_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371008.8 * 2 * math.asin(min(1.0, math.sqrt(a)))


def bearing(lat1, lon1, lat2, lon2):
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    return math.degrees(math.atan2(math.sin(dl) * math.cos(p2), math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl))) % 360


def family(autopilot):
    return {M.MAV_AUTOPILOT_ARDUPILOT: "ardupilot", M.MAV_AUTOPILOT_PX4: "px4"}.get(autopilot)


def family_name(autopilot):
    return {"ardupilot": "ArduPilot", "px4": "PX4"}.get(family(autopilot), "an autopilot MeshFu does not know" if autopilot is not None else "")


def kind_name(mav_type):
    return ROTARY.get(mav_type) or OTHER_TYPES.get(mav_type) or ("vehicle type %s" % mav_type if mav_type is not None else "")


def marker_type(mav_type):
    if mav_type in ROTARY:
        return TYPE_ROTARY
    if mav_type in FIXED_WING:
        return TYPE_FIXED
    return {10: TYPE_GROUND, 11: TYPE_SEA, 12: TYPE_SUB}.get(mav_type, TYPE_AIR)


def mode_name(autopilot, mav_type, custom_mode):
    """The flight mode in the autopilot's own word, where this file knows it."""
    fam = family(autopilot)
    if fam == "ardupilot" and mav_type in ROTARY:
        return COPTER_MODES.get(custom_mode, "mode %d" % custom_mode)
    if fam == "px4":
        main, sub = (custom_mode >> 16) & 0xFF, (custom_mode >> 24) & 0xFF
        if main == PX4_AUTO_MAIN:
            return PX4_AUTO.get(sub, "Auto")
        return PX4_MAIN.get(main, "mode %d" % main)
    return "mode %d" % custom_mode


def allowed_out(msgid, values, fam=None):
    """Why a message may not leave on the vehicle's link, or None when it may. The whole list of what MeshFu sends a
    vehicle is here: its own heartbeat, a parameter read, and the commands below with their dangerous options pinned."""
    if msgid == M.HEARTBEAT:
        return None if values.get("type") == M.MAV_TYPE_GCS and not values.get("base_mode") else "Only a ground station's heartbeat is sent."
    if msgid == M.PARAM_REQUEST_READ:
        return None
    if msgid not in (M.COMMAND_LONG, M.COMMAND_INT):
        return "MeshFu does not send that message to a vehicle."
    cmd = values.get("command")
    if msgid == M.COMMAND_INT:
        ok = cmd == CMD_REPOSITION and values.get("frame") == M.MAV_FRAME_GLOBAL and values.get("param1") == -1 and values.get("param2") == 1
        return None if ok else "Only a go-to (MAV_CMD_DO_REPOSITION) at the default speed is sent as COMMAND_INT."
    if cmd == CMD_ARM:
        return None if values.get("param1") in (0, 1) and not values.get("param2") else "Arming and disarming are never forced."
    if cmd == CMD_SET_MODE:
        mode = (values.get("param1"), values.get("param2"), values.get("param3") or 0)
        ok = {"ardupilot": ((1, COPTER_GUIDED, 0), (1, COPTER_BRAKE, 0)), "px4": ((1, PX4_AUTO_MAIN, PX4_HOLD_SUB),)}.get(fam, ())
        return None if mode in ok else "Only the Guided and holding modes are asked for."
    if cmd == CMD_REQUEST_MESSAGE:
        return None if values.get("param1") == M.HOME_POSITION else "Only the home position is asked for."
    if cmd in (CMD_RTL, CMD_LAND, CMD_TAKEOFF):
        return None
    return "MeshFu does not send that command to a vehicle."


def empty():
    """What is known of the vehicle on a new connection: nothing."""
    return {"hb_at": 0.0, "type": None, "autopilot": None, "base_mode": 0, "custom_mode": 0, "system_status": None, "version": 2, "signed": False,
            "lat": None, "lon": None, "alt_msl": None, "rel_alt": None, "vx": None, "vy": None, "vz": None, "hdg": None, "pos_at": 0.0,
            "fix": None, "sats": None, "gps_alt": None, "gps_ell": None, "gps_at": 0.0, "battery": None, "voltage": None, "bat_at": 0.0,
            "home": None, "home_at": 0.0, "landed": None, "landed_at": 0.0, "yaw": None, "climb": None, "texts": [],
            "cam": None, "cam_at": 0.0, "mount": None, "mount_at": 0.0, "gimbal": None, "gimbal_at": 0.0, "video": {}, "frames": 0}


class Vehicle:
    HEARTBEAT_FRESH_S, DATA_FRESH_S, RECONNECT_S, CONNECT_S = 3.0, 5.0, 5.0, 3.0
    PUT_EVERY_S, STALE_S, LOST_STALE_S = 2.0, 15, 1800
    ACK_WAIT_S, PROGRESS_WAIT_S, COMMAND_EVERY_S = 3.0, 10.0, 1.0
    PARAM_EVERY_S, PARAM_TRIES, PARAM_CYCLE_S, PARAM_FRESH_S = 2.0, 3, 30.0, 90.0
    HOME_EVERY_S, HOME_FRESH_S, OTHER_S = 5.0, 30.0, 10.0
    SILENT_S = 5.0                                     # no heartbeat this long on an open connection: the vehicle's link counts as lost
    MIN_HEIGHT_M = 2.0

    def __init__(self, ctx, conf, db_mu, grants):
        self.ctx, self.conf, self.db_mu, self.grants = ctx, conf, db_mu, grants          # grants(): the plugin's permissions now, as text
        self.mu, self.send_mu, self.cmd_mu = threading.RLock(), threading.Lock(), threading.Lock()
        self.sock, self.endpoint, self.tried, self.parser = None, None, None, M.Parser()
        self.link, self.note, self.since, self.retry_at, self.blocked = "off", "", 0.0, 0.0, None
        self.v, self.sysid, self.others = empty(), None, {}
        self.lost_at, self.last_fix, self.lost_fs = 0.0, None, []
        self.alerted = False                               # an urgent alert was raised for the present loss: once per loss
        self.seq, self.sent, self.beat_at = 0, {}, 0.0
        self.params, self.param_tries, self.param_at, self.param_cycle_at = {}, {}, 0.0, 0.0
        self.home_req_at = 0.0
        self.shown, self.put_at = set(), 0.0
        self.waiting, self.command_at, self.refusal_at = None, 0.0, {}
        with self.db_mu:
            db = ctx.db()
            db.execute("CREATE TABLE IF NOT EXISTS log (n INTEGER PRIMARY KEY AUTOINCREMENT, cmd INTEGER NOT NULL, t REAL NOT NULL, who TEXT NOT NULL, what TEXT NOT NULL, stage TEXT NOT NULL, result TEXT NOT NULL)")
            # the log is only ever added to: a change or a removal is refused by the database itself
            db.execute("CREATE TRIGGER IF NOT EXISTS log_no_update BEFORE UPDATE ON log BEGIN SELECT RAISE(ABORT, 'the command log is never changed'); END")
            db.execute("CREATE TRIGGER IF NOT EXISTS log_no_delete BEFORE DELETE ON log BEGIN SELECT RAISE(ABORT, 'the command log is never changed'); END")
            row = db.execute("SELECT MAX(cmd) FROM log").fetchone()
            self.cmd_n = int(row[0] or 0)

    def has(self, scope):
        return any(g.split("?", 1)[0].partition("@")[0] == scope for g in self.grants())

    # ---- the link
    def control_on(self, c):
        return bool(c["control_on"] and c["pilot"] and c["mav_on"])

    def step(self, now=None):
        """One turn of the worker: connect if it should be connected, read what arrived, do what is due. Never blocks long."""
        now = now or time.time()
        c = self.conf()
        want = c["mav_on"] and c["mav_host"]
        if not want or self.ctx.dark():
            if self.sock is not None or self.link not in ("off", "dark"):
                self._close()
            self.link, self.note, self.blocked = ("dark" if want else "off"), "", None
            self._markers_off()
            time.sleep(0.2)
            return
        end = (c["mav_host"], c["mav_port"])
        if self.sock is not None and end != self.endpoint:
            self._close()                                                # the address was changed
            self.link, self.note = "connecting", ""
        if self.sock is None:
            self._open(end, now)
            if self.sock is None:
                time.sleep(0.2)
            return
        try:
            data = self.sock.recv(4096)
        except socket.timeout:
            data = None
        except OSError as e:
            self._lost("The connection to the vehicle was lost: %s" % (str(e)[:120] or e.__class__.__name__), time.time())
            return
        now = time.time()                                                # recv waits up to 0.2 s: what arrived, arrived now
        if data == b"":
            self._lost("The other side closed the connection to the vehicle.", now)
            return
        if data:
            for frame in self.parser.feed(data):
                try:
                    self._handle(frame, now)
                except Exception:                                        # one odd message never ends the link
                    self.ctx.log.exception("a MAVLink message could not be handled")
        self._due(now, c)

    def _open(self, end, now):
        if not self.has("network:connect"):
            self.link, self.note = "not_allowed", ""
            return
        if end != self.tried:                                            # another address: tried at once
            self.tried, self.retry_at = end, 0.0
        asked = (end, tuple(self.grants()))
        if self.blocked == asked or now < self.retry_at:
            return
        if self.link not in ("lost",):
            self.link = "connecting"
        try:
            sock = self.ctx.connect(end[0], end[1], timeout=self.CONNECT_S)
            sock.settimeout(0.2)
        except Exception as e:
            self.retry_at = now + self.RECONNECT_S
            words = str(e)[:200] or e.__class__.__name__
            if e.__class__.__name__ == "PermissionDenied":               # asked once, not every few seconds: each refusal is written to MeshFu's audit log
                self.blocked, self.link = asked, "not_allowed"
            self.note = words
            return
        with self.mu:
            self.sock, self.endpoint, self.parser = sock, end, M.Parser()
            self.v, self.sysid, self.others = empty(), None, {}
            self.params, self.param_tries, self.param_at, self.param_cycle_at, self.home_req_at, self.beat_at = {}, {}, 0.0, 0.0, 0.0, 0.0
            self.link, self.note, self.since = "connected", "", now
            self.alerted = False                           # a link that is back: a later loss is told again
        self.ctx.emit("changed", None)

    def _close(self):
        with self.send_mu:
            sock, self.sock = self.sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        self._drop_waiting("lost")

    def _alert_loss(self, why, now):
        """The link to the vehicle is lost: an urgent alert in MeshFu (its list of alerts, and every notification set for
        alerts), with the last place the vehicle reported, and a line in MeshFu's audit log. Once per loss; again only
        after the link was back. Never sends anything to the vehicle."""
        if self.alerted:
            return
        self.alerted = True
        c = self.conf()
        name, fix = (c["name"] or "Vehicle")[:40], self.last_fix
        at = time.strftime("%H:%M:%S", time.gmtime(now))
        where = ("Its last reported position was %.5f, %.5f%s." % (fix["lat"], fix["lon"], (", %d m above sea level" % round(fix["alt"])) if fix.get("alt") is not None else "")
                 if fix else "No position of it is known.")
        text = "The link to %s was lost at %s UTC. %s %s" % (name, at, why, where)
        fs = " ".join(self.lost_fs) if self.lost_fs else ""
        if fs:
            text += " " + fs
        try:
            self.ctx.audit("drones: link to %s lost at %s UTC; %s" % (name, at, where))
        except Exception:
            pass
        if not self.has("alerts:raise"):
            self.ctx.log.warning("link to the vehicle lost (no alert: raising alerts is not allowed): %s", text)
            return
        try:
            self.ctx.alert("drone", text[:300], title="Drone link lost: %s" % name, level="urgent",
                           **({"lat": fix["lat"], "lon": fix["lon"]} if fix else {}))
        except Exception as e:
            self.ctx.log.warning("the link-loss alert could not be raised: %s", e)

    def _lost(self, note, now):
        """The link is gone. Nothing was queued and nothing is kept to send later: what was waiting for an answer is
        told so, and the last place the vehicle reported stays on the TAK maps, named as lost."""
        self._close()
        c = self.conf()
        fs = self.failsafe(c, now)
        with self.mu:
            was = self.link
            self.link, self.note, self.lost_at, self.retry_at = "lost", note, now, now + self.RECONNECT_S
            self.lost_fs = fs["lines"] if self.control_on(c) else []         # MeshFu sent no heartbeat while control was disabled: its loss sets off nothing
            fix = self.last_fix
        if was == "connected":
            self._alert_loss(note, now)
        if fix and self.has("tak:write"):
            name = (c["name"] or "Vehicle")[:40]
            try:
                self.ctx.tak_put("vehicle", name=name + " (link lost)", lat=fix["lat"], lon=fix["lon"], type=marker_type(fix["type"]), how="m-g", stale=self.LOST_STALE_S,
                                 remarks="The link to %s was lost at %s UTC. This is the last place it reported, not where it is now." % (name, time.strftime("%H:%M:%S", time.gmtime(now))),
                                 **({"alt": fix["alt"]} if fix.get("alt") is not None else {}))
                self.shown.add("vehicle")
            except Exception as e:
                self.ctx.log.warning("the vehicle's last place could not be shown: %s", e)
            self._drop("vehicle-view")
        self.ctx.emit("changed", None)

    def _send(self, msgid, values):
        """The one way out to the vehicle. Refuses whatever allowed_out() does not list."""
        with self.mu:
            fam, version, c = family(self.v["autopilot"]), self.v["version"], self.conf()
        why = allowed_out(msgid, values, fam)
        if why:
            raise Refused(500, why)
        frame = None
        with self.send_mu:
            if self.sock is None:
                raise Refused(409, "The link to the vehicle is lost.")
            frame = M.pack(msgid, values, c["gcs_sysid"], M.MAV_COMP_GCS, self.seq, version if msgid < 256 else 2)
            self.seq = (self.seq + 1) & 255
            try:
                self.sock.sendall(frame)
            except OSError as e:
                raise Refused(409, "The link to the vehicle is lost (%s)." % (str(e)[:80] or e.__class__.__name__))
            key = values.get("command", "") if msgid in (M.COMMAND_LONG, M.COMMAND_INT) else M.MESSAGES[msgid].name
            self.sent[key] = self.sent.get(key, 0) + 1

    # ---- what the vehicle says
    def _handle(self, f, now):
        with self.mu:
            v, d = self.v, f.fields
            if f.id == M.HEARTBEAT:
                if f.compid != M.MAV_COMP_AUTOPILOT or d["autopilot"] == M.MAV_AUTOPILOT_INVALID or d["type"] == M.MAV_TYPE_GCS:
                    return                                               # a camera, a gimbal, another ground station: not the vehicle
                if self.sysid is None:
                    self.sysid = f.sysid
                elif f.sysid != self.sysid:
                    if len(self.others) < 8 or f.sysid in self.others:
                        self.others[f.sysid] = now
                    return
                changed = (v["base_mode"] & M.MAV_MODE_FLAG_ARMED, v["custom_mode"], v["hb_at"] == 0) != (d["base_mode"] & M.MAV_MODE_FLAG_ARMED, d["custom_mode"], False)
                v.update(hb_at=now, type=d["type"], autopilot=d["autopilot"], base_mode=d["base_mode"], custom_mode=d["custom_mode"], system_status=d["system_status"],
                         version=f.version, signed=f.signed)
                if changed:
                    self.ctx.emit("changed", None)
                return
            if self.sysid is None or f.sysid != self.sysid:
                return
            v["frames"] += 1
            if f.id == M.VIDEO_STREAM_INFORMATION:
                if len(v["video"]) < 4 or d["stream_id"] in v["video"]:
                    v["video"][d["stream_id"]] = {"name": d["name"][:32], "uri": d["uri"][:160], "hfov": d["hfov"] or None, "at": now}
                return
            if f.id == M.CAMERA_FOV_STATUS:
                v["cam"], v["cam_at"] = d, now
                return
            if f.id == M.GIMBAL_DEVICE_ATTITUDE_STATUS:
                v["gimbal"], v["gimbal_at"] = d, now
                return
            if f.id == M.MOUNT_ORIENTATION:
                v["mount"], v["mount_at"] = d, now
                return
            if f.compid != M.MAV_COMP_AUTOPILOT:
                return                                                   # the vehicle's state is the autopilot's to tell
            if f.id == M.GLOBAL_POSITION_INT:
                if (d["lat"] or d["lon"]) and abs(d["lat"]) <= 900000000 and abs(d["lon"]) <= 1800000000:
                    v.update(lat=d["lat"] / 1e7, lon=d["lon"] / 1e7, alt_msl=d["alt"] / 1000.0, rel_alt=d["relative_alt"] / 1000.0, vx=d["vx"] / 100.0, vy=d["vy"] / 100.0,
                             vz=d["vz"] / 100.0, hdg=None if d["hdg"] == 65535 else (d["hdg"] / 100.0) % 360, pos_at=now)
                    self.last_fix = {"lat": v["lat"], "lon": v["lon"], "alt": self._hae(now), "type": v["type"], "at": now}
            elif f.id == M.GPS_RAW_INT:
                v.update(fix=d["fix_type"], sats=None if d["satellites_visible"] == 255 else d["satellites_visible"], gps_alt=d["alt"] / 1000.0,
                         gps_ell=d["alt_ellipsoid"] / 1000.0 if d["alt_ellipsoid"] else None, gps_at=now)
            elif f.id == M.SYS_STATUS:
                if d["battery_remaining"] >= 0:
                    v.update(battery=min(100, d["battery_remaining"]), bat_at=now)
                if d["voltage_battery"] != 65535:
                    v["voltage"] = d["voltage_battery"] / 1000.0
            elif f.id == M.BATTERY_STATUS:
                if d["id"] == 0 and d["battery_remaining"] >= 0:
                    v.update(battery=min(100, d["battery_remaining"]), bat_at=now)
            elif f.id == M.HOME_POSITION:
                if (d["latitude"] or d["longitude"]) and abs(d["latitude"]) <= 900000000 and abs(d["longitude"]) <= 1800000000:
                    v.update(home={"lat": d["latitude"] / 1e7, "lon": d["longitude"] / 1e7, "alt": d["altitude"] / 1000.0}, home_at=now)
            elif f.id == M.EXTENDED_SYS_STATE:
                v.update(landed=d["landed_state"], landed_at=now)
            elif f.id == M.ATTITUDE:
                if math.isfinite(d["yaw"]):
                    v["yaw"] = math.degrees(d["yaw"]) % 360
            elif f.id == M.VFR_HUD:
                if math.isfinite(d["climb"]):
                    v["climb"] = d["climb"]
            elif f.id == M.STATUSTEXT:
                if d["text"]:
                    v["texts"] = (v["texts"] + [{"t": now, "severity": M.SEVERITY.get(d["severity"], ""), "text": d["text"][:50]}])[-8:]
            elif f.id == M.PARAM_VALUE:
                names = self._param_names()
                if d["param_id"] in names:
                    value = M.param_number(f, bytewise=family(v["autopilot"]) == "px4")
                    if value is not None:
                        self.params[d["param_id"]] = (value, now)
            elif f.id == M.COMMAND_ACK:
                w = self.waiting
                mine = d["target_system"] in (0, self.conf()["gcs_sysid"])
                if w is not None and mine and d["command"] == w["command"] and w["result"] is None:
                    if d["result"] == M.IN_PROGRESS:
                        w["progress"] = True
                    else:
                        w["result"] = d["result"]
                        w["event"].set()

    def _hae(self, now):
        """The vehicle's height above the WGS84 ellipsoid, which is what a TAK event carries: its altitude above mean
        sea level plus the difference its own GPS reports between the two; not known when the GPS does not say."""
        v = self.v
        if v["alt_msl"] is None or v["gps_ell"] is None or v["gps_alt"] is None or now - v["gps_at"] > 30:
            return None
        return v["alt_msl"] + (v["gps_ell"] - v["gps_alt"])

    # ---- what MeshFu sends by itself while control is enabled: a heartbeat, parameter reads, a request for home
    def _param_names(self):
        spec = FAILSAFE.get(family(self.v["autopilot"]))
        return [n for group in spec["need"] for n in group] + list(spec["more"]) if spec else []

    def _due(self, now, c):
        with self.mu:
            v, sysid = self.v, self.sysid
        if v["hb_at"] and now - v["hb_at"] > self.SILENT_S:     # the connection is open but the vehicle says nothing: its own link is gone
            self._alert_loss("It has sent nothing for %d seconds." % int(now - v["hb_at"]), now)
        elif v["hb_at"] and self.alerted and now - v["hb_at"] <= self.HEARTBEAT_FRESH_S:
            self.alerted = False                               # heard again
        with self.mu:
            for other, at in list(self.others.items()):
                if now - at > self.OTHER_S:
                    del self.others[other]
        if self.control_on(c):
            try:
                if now - self.beat_at >= 1.0:
                    self.beat_at = now
                    self._send(M.HEARTBEAT, {"type": M.MAV_TYPE_GCS, "autopilot": M.MAV_AUTOPILOT_INVALID, "base_mode": 0, "custom_mode": 0, "system_status": 4, "mavlink_version": 3})
                if sysid is not None and now - v["hb_at"] <= self.HEARTBEAT_FRESH_S:
                    names = self._param_names()
                    if names and now - self.param_cycle_at >= self.PARAM_CYCLE_S:
                        self.param_cycle_at, self.param_tries = now, {}                # read them all again: a setting may have been changed elsewhere
                    if names and now - self.param_at >= self.PARAM_EVERY_S:
                        self.param_at = now
                        for name in names:
                            got = self.params.get(name)
                            if (got is None or got[1] < self.param_cycle_at) and self.param_tries.get(name, 0) < self.PARAM_TRIES:
                                self.param_tries[name] = self.param_tries.get(name, 0) + 1
                                self._send(M.PARAM_REQUEST_READ, {"target_system": sysid, "target_component": M.MAV_COMP_AUTOPILOT, "param_id": name, "param_index": -1})
                    if (v["home"] is None or now - v["home_at"] > self.HOME_FRESH_S) and now - self.home_req_at >= self.HOME_EVERY_S:
                        self.home_req_at = now
                        self._send(M.COMMAND_LONG, {"target_system": sysid, "target_component": M.MAV_COMP_AUTOPILOT, "command": CMD_REQUEST_MESSAGE, "param1": M.HOME_POSITION})
            except Refused as r:
                if r.status == 409:
                    self._lost(r.line, now)
                    return
                self.ctx.log.error("not sent to the vehicle: %s", r.line)
        self._marker(now, c)

    def read_again(self):
        """Ask the vehicle for the failsafe's settings again now."""
        with self.mu:
            self.param_cycle_at, self.param_tries, self.param_at = time.time(), {}, 0.0

    def failsafe(self, c, now):
        """What the vehicle's own link-loss failsafe is set to do: {"state": ok | disabled | mismatch | unknown,
        "lines": [whole sentences], "line": the same in one text, "read": {name: value}}. Only "ok" lets the vehicle be
        armed from this page."""
        with self.mu:
            v = self.v
            fam = family(v["autopilot"])
            got = {n: val for n, (val, at) in self.params.items() if now - at <= self.PARAM_FRESH_S}
        read = {n: (int(val) if float(val).is_integer() else round(val, 3)) for n, val in sorted(got.items())}
        said = lambda state, *lines: {"state": state, "lines": list(lines), "line": " ".join(lines), "read": read}
        if v["autopilot"] is None:
            return said("unknown", "The vehicle has not been heard yet, so its link-loss failsafe is not known.")
        if fam is None:
            return said("unknown", "This vehicle reports an autopilot MeshFu does not know, so MeshFu cannot tell what it does when the link is lost.")
        if fam == "ardupilot" and v["type"] not in ROTARY:
            return said("unknown", "MeshFu knows the link-loss failsafe of ArduPilot's Copter only: it cannot tell what this vehicle does when the link is lost.")
        if not self.control_on(c):
            return said("unknown", "The vehicle's link-loss failsafe is read from its parameters only while control is enabled.")
        for group in FAILSAFE[fam]["need"]:
            if not any(n in got for n in group):
                return said("unknown", "The vehicle has not sent its parameter %s, so MeshFu cannot tell what it does when the link is lost." % " or ".join(group))
        if fam == "ardupilot":
            act, gcs = int(got["FS_GCS_ENABLE"]), int(got["MAV_GCS_SYSID"] if "MAV_GCS_SYSID" in got else got["SYSID_MYGCS"])
            if act == 0:
                return said("disabled", "The vehicle's link-loss failsafe is disabled (ArduPilot FS_GCS_ENABLE is 0).", "Enable it on the vehicle with its own setup program.")
            hi = int(got["MAV_GCS_SYSID_HI"]) if "MAV_GCS_SYSID_HI" in got else None
            if not (c["gcs_sysid"] == gcs or (hi is not None and hi >= gcs and gcs <= c["gcs_sysid"] <= hi)):
                return said("mismatch", "The vehicle's link-loss failsafe watches for a ground station with system ID %d, but MeshFu uses system ID %d: the failsafe would not notice if this link were lost." % (gcs, c["gcs_sysid"]))
            lines = [COPTER_FS.get(act) or "When this link is lost, the vehicle does what its FS_GCS_ENABLE value of %d says." % act]
            if "FS_GCS_TIMEOUT" in got:
                lines.append("It does so after %d seconds without MeshFu's heartbeat (ArduPilot FS_GCS_ENABLE is %d, FS_GCS_TIMEOUT is %d)." % (int(got["FS_GCS_TIMEOUT"]), act, int(got["FS_GCS_TIMEOUT"])))
            else:
                lines.append("It does so after its set time without MeshFu's heartbeat (ArduPilot FS_GCS_ENABLE is %d)." % act)
            if int(got.get("FS_OPTIONS", 0)) & 0b11010:
                lines.append("Its FS_OPTIONS value (%d) lets it carry on in some flight modes." % int(got["FS_OPTIONS"]))
            return said("ok", *lines)
        act = int(got["NAV_DLL_ACT"])
        if act == 0:
            return said("disabled", "The vehicle's link-loss failsafe is disabled (PX4 NAV_DLL_ACT is 0).", "Enable it on the vehicle with its own setup program.")
        lines = [PX4_FS.get(act) or "When this link is lost, the vehicle does what its NAV_DLL_ACT value of %d says." % act]
        if "COM_DL_LOSS_T" in got:
            lines.append("It does so after %d seconds without a ground station's heartbeat (PX4 NAV_DLL_ACT is %d, COM_DL_LOSS_T is %d)." % (int(got["COM_DL_LOSS_T"]), act, int(got["COM_DL_LOSS_T"])))
        else:
            lines.append("It does so after its set time without a ground station's heartbeat (PX4 NAV_DLL_ACT is %d)." % act)
        return said("ok", *lines)

    # ---- the vehicle on the TAK maps
    def camera(self, now):
        """Where the camera looks and how wide, from what the vehicle reports (nothing is guessed): any of
        {"azimuth", "elevation", "hfov", "vfov", "range", "target": {"lat", "lon"}}."""
        v, out = self.v, {}
        ok = lambda x, lo, hi: isinstance(x, (int, float)) and math.isfinite(x) and lo <= x <= hi
        place = lambda la, lo: abs(la) <= 900000000 and abs(lo) <= 1800000000 and (la or lo) and INT32_MIN < la < INT32_MAX and INT32_MIN < lo < INT32_MAX
        cam = v["cam"] if now - v["cam_at"] <= 10 else None
        if cam:
            if ok(cam["hfov"], 0.1, 360):
                out["hfov"] = cam["hfov"]
            if ok(cam["vfov"], 0.1, 360):
                out["vfov"] = cam["vfov"]
            if place(cam["lat_image"], cam["lon_image"]):
                out["target"] = {"lat": cam["lat_image"] / 1e7, "lon": cam["lon_image"] / 1e7}
                here = (cam["lat_camera"] / 1e7, cam["lon_camera"] / 1e7) if place(cam["lat_camera"], cam["lon_camera"]) else (v["lat"], v["lon"]) if v["lat"] is not None else None
                if here:
                    far = distance_m(here[0], here[1], out["target"]["lat"], out["target"]["lon"])
                    out["azimuth"], out["range"] = bearing(here[0], here[1], out["target"]["lat"], out["target"]["lon"]), far
                    if INT32_MIN < cam["alt_camera"] < INT32_MAX and INT32_MIN < cam["alt_image"] < INT32_MAX and far > 0:
                        out["elevation"] = math.degrees(math.atan2((cam["alt_image"] - cam["alt_camera"]) / 1000.0, far))
        heading = v["hdg"] if v["hdg"] is not None else v["yaw"]
        if "azimuth" not in out and v["gimbal"] and now - v["gimbal_at"] <= 10:
            w, x, y, z = v["gimbal"]["q"]
            if all(math.isfinite(n) for n in (w, x, y, z)) and abs(w * w + x * x + y * y + z * z - 1) < 0.05:
                yaw = math.degrees(math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z)))
                pitch = math.degrees(math.asin(max(-1.0, min(1.0, 2 * (w * y - z * x)))))
                flags = v["gimbal"]["flags"]
                earth = bool(flags & 64) or (not flags & 32 and bool(flags & 16))     # GIMBAL_DEVICE_FLAGS: yaw in earth frame; else, as before those flags, yaw lock means earth frame
                if earth:
                    out["azimuth"], out["elevation"] = yaw % 360, pitch
                elif heading is not None:
                    out["azimuth"], out["elevation"] = (heading + yaw) % 360, pitch
        if "azimuth" not in out and v["mount"] and now - v["mount_at"] <= 10:
            m = v["mount"]
            if ok(m["yaw_absolute"], -360, 360) and m["yaw_absolute"] != 0:
                out["azimuth"] = m["yaw_absolute"] % 360
            elif ok(m["yaw"], -360, 360) and heading is not None:
                out["azimuth"] = (heading + m["yaw"]) % 360
            if "azimuth" in out and ok(m["pitch"], -180, 180):
                out["elevation"] = m["pitch"]
        if "hfov" not in out:
            wide = [s["hfov"] for s in v["video"].values() if s["hfov"] and now - s["at"] <= 600]
            if wide:
                out["hfov"] = float(wide[0])
        return out

    def remarks(self, c, now):
        v = self.v
        armed = bool(v["base_mode"] & M.MAV_MODE_FLAG_ARMED)
        state = ["armed" if armed else "disarmed"]
        if v["landed"] and now - v["landed_at"] <= self.DATA_FRESH_S:
            state.append(M.LANDED[v["landed"]])
        if v["system_status"] in (5, 6, 8):
            state.append(M.MAV_STATE[v["system_status"]])
        lines = ["Flight mode: %s. %s." % (mode_name(v["autopilot"], v["type"], v["custom_mode"]), ", ".join(state).capitalize())]
        if v["rel_alt"] is not None:
            lines.append("Height: %d m (%d ft) above home. Altitude: %d m above mean sea level." % (round(v["rel_alt"]), round(v["rel_alt"] * 3.28084), round(v["alt_msl"])))
        speed = math.hypot(v["vx"] or 0, v["vy"] or 0)
        move = "Speed: %.1f m/s (%d mph)" % (speed, round(speed * 2.236936))
        if speed >= 0.5:
            move += ", course %d°" % round(math.degrees(math.atan2(v["vy"], v["vx"])) % 360)
        if v["vz"] is not None and abs(v["vz"]) >= 0.3:
            move += ", %s %.1f m/s" % ("climbing" if v["vz"] < 0 else "descending", abs(v["vz"]))
        lines.append(move + ".")
        if v["battery"] is not None:
            lines.append("Battery: %d %%%s." % (v["battery"], ", %.1f V" % v["voltage"] if v["voltage"] else ""))
        if v["fix"] is not None:
            lines.append("GPS: %s%s." % (M.FIX.get(v["fix"], "fix type %d" % v["fix"]), ", %d satellites" % v["sats"] if v["sats"] is not None else ""))
        view = self.camera(now)
        if "azimuth" in view:
            lines.append("Camera: looks toward %d°%s%s." % (round(view["azimuth"]) % 360, ", %d° %s" % (abs(round(view["elevation"])), "down" if view["elevation"] < 0 else "up") if "elevation" in view else "",
                                                           ", field of view %d°" % round(view["hfov"]) if "hfov" in view else ""))
        lines.append("From its own MAVLink telemetry (%s, %s). Updated %s UTC." % (family_name(v["autopilot"]), kind_name(v["type"]), time.strftime("%H:%M:%S", time.gmtime(now))))
        return "\n".join(lines)[:1000]

    def _marker(self, now, c):
        with self.mu:
            v = self.v
            if v["lat"] is None or now - v["pos_at"] > self.DATA_FRESH_S or now - self.put_at < self.PUT_EVERY_S or not self.has("tak:write"):
                return
            self.put_at = now
            name = (c["name"] or "Vehicle")[:40]
            speed = math.hypot(v["vx"] or 0, v["vy"] or 0)
            course = math.degrees(math.atan2(v["vy"], v["vx"])) % 360 if speed >= 0.5 else (v["hdg"] if v["hdg"] is not None else 0.0)
            spec = {"name": name, "lat": v["lat"], "lon": v["lon"], "type": marker_type(v["type"]), "how": "m-g", "stale": self.STALE_S, "course": course, "speed": min(speed, 2000.0),
                    "remarks": self.remarks(c, now)}
            hae = self._hae(now)
            if hae is not None and -1000 <= hae <= 100000:
                spec["alt"] = hae
            if v["battery"] is not None:
                spec["battery"] = v["battery"]
            view = self.camera(now)
            if "azimuth" in view and "hfov" in view:                     # the camera's cone, as TAK apps draw it for a sensor
                attrs = [("azimuth", round(view["azimuth"]) % 360), ("fov", max(1, min(360, round(view["hfov"]))))]
                if "vfov" in view:
                    attrs.append(("vfov", max(1, min(360, round(view["vfov"])))))
                if "elevation" in view:
                    attrs.append(("elevation", max(-90, min(90, round(view["elevation"])))))
                if "range" in view:
                    attrs.append(("range", max(1, min(20000, round(view["range"])))))
                spec["detail"] = "<sensor %s/>" % " ".join('%s="%d"' % a for a in attrs)
            target = view.get("target")
        try:
            self.ctx.tak_put("vehicle", **spec)
            self.shown.add("vehicle")
            if target:
                self.ctx.tak_put("vehicle-view", name=name + " camera view", lat=target["lat"], lon=target["lon"], type=TYPE_VIEW, how="m-g", stale=self.STALE_S,
                                 remarks="Where the camera of %s looks, as the vehicle reports it." % name)
                self.shown.add("vehicle-view")
            else:
                self._drop("vehicle-view")
        except Exception as e:
            self.ctx.log.warning("the vehicle's marker could not be shown: %s", e)

    def _drop(self, thing):
        if thing in self.shown:
            self.shown.discard(thing)
            try:
                self.ctx.tak_drop(thing)
            except Exception:
                pass

    def _markers_off(self):
        for thing in list(self.shown):
            self._drop(thing)
        self.last_fix = None

    # ---- control: the checks
    def is_pilot(self, who, c):
        """Whether the signed-in person is the pilot: the account of that name, signed in with its own password. MeshFu's
        program token and a break-glass session are never the pilot, whatever they are called."""
        who = who or {}
        name = who.get("name")
        return bool(c["pilot"]) and isinstance(name, str) and name == c["pilot"] and name not in RESERVED_NAMES and who.get("kind") == "password"     # an account's own sign-in, said by MeshFu

    def _gate(self, c, now):
        """What every command needs at the moment it is sent, as lines for what is missing."""
        with self.mu:
            v, lines = self.v, []
            if self.ctx.dark():
                lines.append("MeshFu is dark: nothing is sent.")
            if self.sock is None:
                lines.append("The link to the vehicle is lost." if self.link == "lost" else "There is no link to the vehicle.")
            elif now - v["hb_at"] > self.HEARTBEAT_FRESH_S:
                lines.append("No heartbeat from the vehicle in the last 3 seconds.")
            else:
                fam = family(v["autopilot"])
                if fam is None:
                    lines.append("MeshFu knows the commands of ArduPilot and PX4 only: this vehicle reports another autopilot.")
                if v["type"] not in ROTARY:
                    lines.append("Control is offered for multirotors and helicopters only.")
                if self.others:
                    lines.append("More than one vehicle is heard on this link: MeshFu sends commands only when there is one.")
            return lines

    def fence(self, c):
        return {"radius": c["fence_radius_m"], "height": c["fence_height_m"]} if c["fence_radius_m"] > 0 and c["fence_height_m"] > 0 else None

    def _from_home(self, lat, lon):
        home = self.v["home"]
        return distance_m(home["lat"], home["lon"], lat, lon) if home else None

    def arm_checks(self, c, now):
        """Everything that must hold before arming: [{"key", "ok", "lines", "line"}], the lines (whole sentences, and the
        same in one text) saying what is missing."""
        with self.mu:
            v = self.v
            gate = self._gate(c, now)
            fs = self.failsafe(c, now)
            fence = self.fence(c)
            fresh = now - v["hb_at"] <= self.HEARTBEAT_FRESH_S and self.sock is not None
            fix = v["fix"] is not None and v["fix"] >= 3 and v["fix"] != 7 and now - v["gps_at"] <= self.DATA_FRESH_S
            where = v["lat"] is not None and now - v["pos_at"] <= self.DATA_FRESH_S
            far = self._from_home(v["lat"], v["lon"]) if where else None
            battery = v["battery"] if now - v["bat_at"] <= 30 else None
            checks = [
                ("heartbeat", fresh and not gate, gate or ["No heartbeat from the vehicle in the last 3 seconds."]),      # and what every command needs
                ("fix", fix, "The vehicle has no 3D position fix."),
                ("home", v["home"] is not None, "The vehicle has not reported its home position."),
                ("battery", battery is not None and battery > c["battery_min"],
                 "The vehicle does not report its battery level." if battery is None else "The battery is at %d %%: it must be above %d %%." % (battery, c["battery_min"])),
                ("failsafe", fs["state"] == "ok", fs["lines"]),
                ("fence", fence is not None, "No fence is set on this page: an administrator sets a radius around home and a maximum height."),
                ("inside", fence is not None and far is not None and far <= fence["radius"],
                 "The vehicle is outside the fence: %d m from home, and the fence is %d m." % (round(far), fence["radius"]) if fence and far is not None else "MeshFu cannot tell whether the vehicle is inside the fence."),
                ("name", bool(c["name"]), "The vehicle has no name on this page: an administrator gives it one."),
                ("disarmed", not v["base_mode"] & M.MAV_MODE_FLAG_ARMED, "The vehicle is already armed."),
            ]
            out = []
            for k, ok, said in checks:
                lines = list(said) if isinstance(said, list) else [said]
                out.append({"key": k, "ok": bool(ok), "lines": lines, "line": " ".join(lines)})
            return out

    NUMBERS = {"height": (0, 100000, "The height is a number from 0 to 100000."), "lat": (-90, 90, "The latitude is a number from -90 to 90."),
               "lon": (-180, 180, "The longitude is a number from -180 to 180.")}

    def _number(self, body, key):
        lo, hi, why = self.NUMBERS[key]
        x = body.get(key)
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or not lo <= x <= hi:
            raise Refused(400, why)
        return float(x)

    def _steps(self, name, body, c, now):
        """The checks of one command, and what to send for it: (the command in words, [(message, values, words)]).
        Raises Refused with every line that stands in the way."""
        with self.mu:
            v = self.v
            fam, sysid = family(v["autopilot"]), self.sysid
            lines = self._gate(c, now)
            armed = bool(v["base_mode"] & M.MAV_MODE_FLAG_ARMED)
            landed = v["landed"] if now - v["landed_at"] <= self.DATA_FRESH_S else None
            fence, home = self.fence(c), v["home"]
            where = v["lat"] is not None and now - v["pos_at"] <= self.DATA_FRESH_S
            px4 = fam == "px4"
            long = lambda cmd, words, **p: (M.COMMAND_LONG, dict({"target_system": sysid, "target_component": M.MAV_COMP_AUTOPILOT, "command": cmd, "confirmation": 0}, **p), words)
            guided = [] if px4 or v["custom_mode"] == COPTER_GUIDED else [long(CMD_SET_MODE, "set Guided mode", param1=1, param2=COPTER_GUIDED)]

            def height(key="height"):
                if fence is None:
                    lines.append("No fence is set on this page.")
                    return 0.0
                h = self._number(body, key)
                if h < self.MIN_HEIGHT_M or h > fence["height"]:
                    lines.append("The height must be from %d m to the fence's maximum height, %d m: %s m is refused." % (self.MIN_HEIGHT_M, fence["height"], ("%.1f" % h).rstrip("0").rstrip(".")))
                return h

            def inside(lat, lon, point):
                far = self._from_home(lat, lon)
                if fence is None or far is None:
                    return
                if far > fence["radius"]:
                    lines.append(("That point is outside the fence: %d m from home, and the fence is %d m." if point else
                                  "The vehicle is outside the fence: %d m from home, and the fence is %d m.") % (round(far), fence["radius"]))

            def reposition(lat, lon, h, words):
                return (M.COMMAND_INT, {"target_system": sysid, "target_component": M.MAV_COMP_AUTOPILOT, "frame": M.MAV_FRAME_GLOBAL, "command": CMD_REPOSITION, "current": 0,
                                        "autocontinue": 0, "param1": -1, "param2": 1, "param3": 0, "param4": NAN, "x": int(round(lat * 1e7)), "y": int(round(lon * 1e7)),
                                        "z": (home["alt"] if home else 0.0) + h}, words)
            if name == "arm":
                lines[:] = [ch["line"] for ch in self.arm_checks(c, now) if not ch["ok"]]
                typed = body.get("name")
                if not c["name"] or not isinstance(typed, str) or typed.strip() != c["name"]:
                    lines.append("Type the vehicle's name exactly as it is on this page to arm it.")
                what, steps = "Arm", guided + [long(CMD_ARM, "arm", param1=1, param2=0)]
            elif name == "disarm":
                if not armed:
                    lines.append("The vehicle is not armed.")
                if landed != M.ON_GROUND:
                    lines.append("The vehicle does not report that it is on the ground: MeshFu never stops motors in the air.")
                what, steps = "Disarm", [long(CMD_ARM, "disarm", param1=0, param2=0)]
            elif name == "takeoff":
                h = height()
                if not armed:
                    lines.append("The vehicle is not armed.")
                if landed != M.ON_GROUND:
                    lines.append("The vehicle does not report that it is on the ground.")
                if home is None:
                    lines.append("The vehicle has not reported its home position.")
                if not where:
                    lines.append("The vehicle has not reported its position in the last 5 seconds.")
                else:
                    inside(v["lat"], v["lon"], False)
                what = "Take off to %s m" % ("%.1f" % h).rstrip("0").rstrip(".")
                takeoff = long(CMD_TAKEOFF, "take off", param1=-1, param4=NAN, param5=NAN, param6=NAN, param7=(home["alt"] if home else 0.0) + h) if px4 else long(CMD_TAKEOFF, "take off", param7=h)
                steps = guided + [takeoff]
            elif name in ("hold", "rtl", "land"):
                if not armed:
                    lines.append("The vehicle is not armed.")
                if name == "hold":
                    what = "Hold position"
                    steps = [long(CMD_SET_MODE, "hold position", param1=1, param2=PX4_AUTO_MAIN, param3=PX4_HOLD_SUB) if px4 else long(CMD_SET_MODE, "hold position (Brake mode)", param1=1, param2=COPTER_BRAKE)]
                elif name == "rtl":
                    what, steps = "Return to launch", [long(CMD_RTL, "return to launch")]
                else:
                    what, steps = "Land", [long(CMD_LAND, "land", param4=NAN, param5=NAN, param6=NAN) if px4 else long(CMD_LAND, "land")]
            else:                                                        # goto, height
                h = height()
                if not armed:
                    lines.append("The vehicle is not armed.")
                if landed == M.ON_GROUND:
                    lines.append("The vehicle is on the ground: take off first.")
                if home is None:
                    lines.append("The vehicle has not reported its home position.")
                if name == "goto":
                    lat, lon = self._number(body, "lat"), self._number(body, "lon")
                    inside(lat, lon, True)
                    what = "Go to %.5f, %.5f at %s m" % (lat, lon, ("%.1f" % h).rstrip("0").rstrip("."))
                    steps = [reposition(lat, lon, h, "go to the point")]
                else:
                    if not where:
                        lines.append("The vehicle has not reported its position in the last 5 seconds.")
                        lat = lon = 0.0
                    else:
                        lat, lon = v["lat"], v["lon"]
                        inside(lat, lon, False)
                    what = "Change height to %s m" % ("%.1f" % h).rstrip("0").rstrip(".")
                    steps = [reposition(lat, lon, h, "change height")]
            if lines:
                raise Refused(409, " ".join(dict.fromkeys(lines)))
            return what, steps

    # ---- control: the log (only ever added to)
    def _log(self, cmd, who, what, stage, result, now=None):
        with self.db_mu:
            self.ctx.db().execute("INSERT INTO log (cmd, t, who, what, stage, result) VALUES (?,?,?,?,?,?)", (cmd, now or time.time(), str(who)[:64], str(what)[:120], stage, str(result)[:400]))

    def log(self, limit=300):
        """The newest commands, each with its result: [{"n", "t", "who", "what", "result", "stage", "ok", "steps"}]. stage is
        the last line's: refused (by MeshFu, before anything was sent), sent (no last line was written), done (accepted),
        not_sent, lost, no_answer or not_accepted (failed, in lines written before these were told apart)."""
        with self.db_mu:
            rows = self.ctx.db().execute("SELECT n, cmd, t, who, what, stage, result FROM log ORDER BY n DESC LIMIT ?", (max(1, min(int(limit), 500)) * 6,)).fetchall()
        by = {}
        for r in reversed(rows):
            e = by.setdefault(r["cmd"], {"n": r["cmd"], "t": r["t"], "who": r["who"], "what": r["what"], "result": "", "stage": "", "ok": False, "steps": []})
            e["steps"].append({"t": r["t"], "stage": r["stage"], "result": r["result"]})
            e["result"], e["stage"], e["ok"] = r["result"], r["stage"], r["stage"] == "done"
        return sorted(by.values(), key=lambda e: -e["n"])[:max(1, min(int(limit), 500))]

    # ---- control: a command from the pilot
    def command(self, who, body):
        """One command from the page: checked, sent once, logged with the vehicle's answer. Returns {"ok", "result"}.
        Raises Refused for whatever stands in the way."""
        name = body.get("command")
        if name not in COMMANDS:
            raise Refused(400, "That is not a command this page offers. The commands are: %s." % ", ".join(COMMANDS))
        c = self.conf()
        person = str((who or {}).get("name") or "?")[:64]
        if not self.control_on(c):
            raise Refused(409, "Control is disabled.")
        if not self.is_pilot(who, c):
            now = time.time()
            if now - self.refusal_at.get(person, 0) >= 60:               # written once a minute for each account, so the log cannot be flooded
                if len(self.refusal_at) >= 50:
                    self.refusal_at.clear()
                self.refusal_at[person] = now
                self._log(self._next(), person, PLAIN[name], "refused", "Refused: only the pilot, %s, can send a command." % c["pilot"], now)
            raise Refused(403, "Only the pilot, %s, can send a command. You see the state only." % c["pilot"])
        if not self.cmd_mu.acquire(blocking=False):
            raise Refused(429, "Another command is waiting for the vehicle's answer.")
        try:
            now = time.time()
            if now - self.command_at < self.COMMAND_EVERY_S:
                raise Refused(429, "At most one command a second.")
            self.command_at = now
            cmd = self._next()
            try:
                what, steps = self._steps(name, body, c, now)
            except Refused as r:
                if r.status == 409:
                    self._log(cmd, person, PLAIN[name], "refused", "Refused: " + r.line, now)
                raise
            return self._run(cmd, person, what, steps, who, name, body)
        finally:
            self.cmd_mu.release()
            self.ctx.emit("changed", None)

    def _next(self):
        with self.mu:
            self.cmd_n += 1
            return self.cmd_n

    def _drop_waiting(self, why):
        w = self.waiting
        if w is not None and w["result"] is None:
            w["result"] = why
            w["event"].set()

    def _run(self, cmd, person, what, steps, who, name, body):
        """Send the command's messages one after the other, each only when the vehicle accepted the one before, and
        each checked again at the moment it is sent: control enabled, the pilot, the link, a fresh heartbeat, the
        fence and the height. Each is sent once. The result is whole sentences; the log's last line for the command has
        the stage done (accepted), not_sent, lost, no_answer or not_accepted."""
        result, ok, stage = "", False, "not_sent"
        for i in range(len(steps)):
            msgid, values, words = steps[i]
            said = STEP_LINES.get(words, STEP_ANY)
            c, now = self.conf(), time.time()
            if not self.control_on(c) or not self.is_pilot(who, c):
                result = said[0] + " Control was disabled or the pilot was changed."
                break
            if i:                                                        # the first was checked a moment ago; this one again, whole
                try:
                    msgid, values, words = self._steps(name, body, c, now)[1][-1]
                except Refused as r:
                    result = said[0] + " " + r.line
                    break
                said = STEP_LINES.get(words, STEP_ANY)
            w = {"command": values["command"], "event": threading.Event(), "result": None, "progress": False}
            self.waiting = w
            try:
                self._send(msgid, values)
            except Refused as r:
                self.waiting = None
                result = said[0] + " " + r.line
                break
            self._log(cmd, person, what, "sent", "Sent: %s." % words, now)
            if not w["event"].wait(self.ACK_WAIT_S) and w["progress"]:
                w["event"].wait(self.PROGRESS_WAIT_S - self.ACK_WAIT_S)
            self.waiting = None
            got, last = w["result"], i == len(steps) - 1
            if got == "lost":
                result, stage = said[1] + " Nothing is sent again.", "lost"
                break
            if got is None and w["progress"] and last:
                result, ok = "The vehicle answered that it is carrying the command out.", True
                break
            if got is None:
                result, stage = (said[2] % (self.PROGRESS_WAIT_S if w["progress"] else self.ACK_WAIT_S)) + " Nothing is sent again.", "no_answer"
                break
            if got != M.ACCEPTED:
                result, stage = said[3] + " " + (ANSWERS.get(got) or "Its answer: result %d." % got), "not_accepted"
                break
            if last:
                result, ok = "Accepted by the vehicle.", True
        self._log(cmd, person, what, "done" if ok else stage, result)
        return {"ok": ok, "result": result, "what": what}

    # ---- for the page
    def view(self, c, now, role="viewer"):
        with self.mu:
            v = self.v
            fresh = self.sock is not None and now - v["hb_at"] <= self.HEARTBEAT_FRESH_S
            speed = math.hypot(v["vx"] or 0, v["vy"] or 0) if v["vx"] is not None else None
            view = self.camera(now)
            video = [{"name": s["name"], "uri": s["uri"] if role in ("operator", "admin") else "", "hidden": role not in ("operator", "admin")}
                     for _, s in sorted(v["video"].items()) if s["uri"]]
            state = None
            if self.sysid is not None:
                state = {"system": self.sysid, "heartbeat": v["hb_at"], "fresh": fresh, "autopilot": family_name(v["autopilot"]), "family": family(v["autopilot"]) or "",
                         "kind": kind_name(v["type"]), "rotary": v["type"] in ROTARY, "armed": bool(v["base_mode"] & M.MAV_MODE_FLAG_ARMED),
                         "mode": mode_name(v["autopilot"], v["type"], v["custom_mode"]), "status": M.MAV_STATE.get(v["system_status"], ""),
                         "landed": M.LANDED.get(v["landed"], "") if now - v["landed_at"] <= self.DATA_FRESH_S else "",
                         "lat": v["lat"], "lon": v["lon"], "height": v["rel_alt"], "alt_msl": v["alt_msl"], "speed": speed, "climb": -v["vz"] if v["vz"] is not None else None,
                         "heading": v["hdg"] if v["hdg"] is not None else v["yaw"], "position_at": v["pos_at"],
                         "fix": M.FIX.get(v["fix"], "") if v["fix"] is not None else "", "satellites": v["sats"], "battery": v["battery"], "voltage": v["voltage"],
                         "home": dict(v["home"]) if v["home"] else None, "from_home": self._from_home(v["lat"], v["lon"]) if v["lat"] is not None else None,
                         "texts": list(v["texts"]), "signed": v["signed"], "others": len(self.others),
                         "camera": {k: (round(x, 1) if isinstance(x, float) else x) for k, x in view.items()}, "video": video,
                         "type": marker_type(v["type"])}
            return {"link": self.link, "note": self.note, "since": self.since, "lost_at": self.lost_at, "loss_alerts": self.has("alerts:raise"), "lost_failsafe": list(self.lost_fs) if self.link == "lost" else [],
                    "state": state, "on_map": sorted(self.shown),
                    "bad_frames": self.parser.bad, "frames": self.parser.good}

    def stop(self):
        self._close()
        self._markers_off()
        self.link, self.note = "off", ""


RESERVED_NAMES = ("api", "break-glass")           # MeshFu's program token and its emergency sessions sign in under these names
