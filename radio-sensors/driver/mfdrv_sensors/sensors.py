"""Wireless sensors heard by rtl_433: weather stations, thermometers, rain gauges, soil probes and the like, each a
node of this radio, with its readings in MeshFu's telemetry. Receive only.

rtl_433 (GPL-2.0, https://github.com/merbanan/rtl_433) decodes the sensors; it is a program of its own, and MeshFu
either runs it on this server or reads what it already puts out elsewhere. Written:
  rtl433:sdr                 MeshFu runs rtl_433 here, with the SDR receiver (an RTL-SDR) plugged into this server.
                             Options: frequency ("433.92M"...), device (index, or the receiver's serial number), gain
                             ("auto" or dB), ppm (frequency correction).
  rtl433:http://HOST:PORT    rtl_433 running elsewhere with its HTTP output (-F http:0.0.0.0:8433): its event stream
  rtl433:udp:PORT            rtl_433's syslog output sent to this server (-F syslog:THIS-SERVER:PORT)
  rtl433:tcp:HOST:PORT       one JSON event a line over TCP (rtl_433 -F json, passed on by a program such as socat)
Options for every source: tpms (tire pressure sensors, off: they belong to cars passing by), only (sensor IDs or
models to keep; empty keeps every sensor that reports readings), every_s (how often a sensor's readings are kept).

A sensor's ID is its model, then its subtype, channel and id as rtl_433 gives them (Acurite-Tower-A-11942). Some
sensors pick a new id when their battery is changed. Readings are converted to MeshFu's units (°C, %, hPa, m/s, mm,
kPa for tire pressure) and named as other radios name them (temperature, relative_humidity, barometric_pressure,
wind_speed...). Events without a reading (a door sensor, a doorbell, a remote) are not kept.
"""
import json, math, os, re, shutil, signal, socket, subprocess, threading, time, urllib.parse, urllib.request
from collections import deque

from meshfu.drivers.base import Driver, RadioError

FREQUENCIES = ("433.92M", "915M", "868M", "315M", "345M")
EVERY_DEFAULT = 300


def _f2c(v):
    return (v - 32) * 5 / 9


# rtl_433 field -> (MeshFu reading, conversion); fields in other units are converted to the first one's
FIELDS = {
    "temperature_C": ("temperature", None), "temperature_F": ("temperature", _f2c),
    "humidity": ("relative_humidity", None),
    "pressure_hPa": ("barometric_pressure", None), "pressure_inHg": ("barometric_pressure", lambda v: v * 33.8639),
    "wind_avg_m_s": ("wind_speed", None), "wind_avg_km_h": ("wind_speed", lambda v: v / 3.6), "wind_avg_mi_h": ("wind_speed", lambda v: v * 0.44704),
    "wind_max_m_s": ("wind_gust", None), "wind_max_km_h": ("wind_gust", lambda v: v / 3.6), "wind_max_mi_h": ("wind_gust", lambda v: v * 0.44704),
    "wind_dir_deg": ("wind_direction", None),
    "rain_mm": ("rain_total", None), "rain_in": ("rain_total", lambda v: v * 25.4),
    "rain_rate_mm_h": ("rain_rate", None), "rain_rate_in_h": ("rain_rate", lambda v: v * 25.4),
    "light_lux": ("lux", None), "uvi": ("uv_index", None),          # "uv" is a raw sensor value on some models, not the index
    "moisture": ("soil_moisture", None),
    "battery_ok": ("battery_ok", None), "battery_V": ("voltage", None), "battery_mV": ("voltage", lambda v: v / 1000),
    "co2_ppm": ("co2", None), "pm2_5_ug_m3": ("pm2_5", None), "pm10_ug_m3": ("pm10", None),
    "depth_cm": ("depth", None), "power_W": ("power", None),
    "setpoint_C": ("setpoint", None), "setpoint_F": ("setpoint", _f2c),
}
TIRE = {"pressure_kPa": None, "pressure_hPa": lambda v: v / 10, "pressure_PSI": lambda v: v * 6.894757, "pressure_psi": lambda v: v * 6.894757,
        "pressure_bar": lambda v: v * 100}
NUMBERED = re.compile(r"^(temperature|humidity)_(\d)(?:_([CF]))?$")


def _number(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if math.isfinite(v) else None


def readings(ev):
    """MeshFu's readings from one rtl_433 event: {key: number} in MeshFu's units."""
    out = {}
    tpms = str(ev.get("type") or "").upper() == "TPMS"
    for k, v in ev.items():
        v = _number(v)
        if v is None:
            continue
        if tpms and k in TIRE:
            _put(out, "tire_pressure", TIRE[k](v) if TIRE[k] else v)
            continue
        if k in FIELDS:
            name, conv = FIELDS[k]
            _put(out, name, conv(v) if conv else v)
            continue
        m = NUMBERED.match(k)                                  # sensors with several probes: temperature_1_C, humidity_2
        if m:
            base = "temperature" if m.group(1) == "temperature" else "relative_humidity"
            _put(out, "%s_%s" % (base, m.group(2)), _f2c(v) if m.group(3) == "F" else v)
    return out


def _put(out, key, v):
    """A reading kept only while it is a real number after conversion (a huge value can become infinite, which no page
    or JSON answer can carry)."""
    if math.isfinite(v):
        out[key] = round(v, 2)


def sensor_id(ev):
    """A sensor's node ID: its model, subtype, channel and id (Acurite-Tower-A-11942)."""
    parts = [str(ev.get("model") or "").strip()] + [str(ev[k]).strip() for k in ("subtype", "channel", "id") if ev.get(k) not in (None, "")]
    return "-".join(re.sub(r"[^A-Za-z0-9_.-]+", "_", p) for p in parts if p)[:64]


def sensor_names(ev):
    """(long name, short name) as the node list shows them before anyone gives the sensor a nickname."""
    model = str(ev.get("model") or "").strip()
    rest = " ".join(str(ev[k]).strip() for k in ("channel", "id") if ev.get(k) not in (None, ""))
    letters = re.sub(r"[^A-Za-z0-9]", "", model) or "SENS"
    return ((model + " " + rest).strip()[:40], letters[:4].upper())


def keeps(ev, only=(), tpms=False):
    """Whether this event is kept: a sensor with readings, tire pressure sensors only when asked for, and only the sensors
    named in "only" when that is given (their ID, their model, or rtl_433's id)."""
    if not str(ev.get("model") or "").strip():
        return False
    if str(ev.get("type") or "").upper() == "TPMS" and not tpms:
        return False
    if only:
        names = {sensor_id(ev).lower(), str(ev.get("model") or "").strip().lower(), str(ev.get("id") or "").strip().lower()}
        if not names & {str(o).strip().lower() for o in only}:
            return False
    return True


def event_from_line(line):
    """One rtl_433 event from a line of its JSON output, of its event stream, or a syslog datagram (JSON after the
    syslog header). None for anything else (keep-alive lines, rtl_433's own reports)."""
    line = (line or "").strip()
    i = line.find("{")
    if i < 0:
        return None
    try:
        ev = json.loads(line[i:])
    except ValueError:
        return None
    return ev if isinstance(ev, dict) and ev.get("model") else None


def parse_conn(conn):
    conn = (conn or "").strip()
    if conn in ("rtl433:sdr", "rtl433:"):
        return "sdr", None
    if conn.startswith(("rtl433:http://", "rtl433:https://")):
        u = urllib.parse.urlsplit(conn[7:])
        if u.hostname:
            path = u.path if u.path not in ("", "/") else "/stream"
            return "http", urllib.parse.urlunsplit((u.scheme, u.netloc, path, u.query, ""))
    try:
        if conn.startswith("rtl433:udp:") and 1 <= int(conn[11:]) <= 65535:
            return "udp", ("", int(conn[11:]))
        if conn.startswith("rtl433:tcp:"):
            host, _, port = conn[11:].rpartition(":")
            if host and 1 <= int(port) <= 65535:
                return "tcp", (host.strip("[]"), int(port))
    except ValueError:
        pass
    raise RadioError("Enter the source as rtl433:sdr, rtl433:http://HOST:PORT, rtl433:udp:PORT or rtl433:tcp:HOST:PORT.")


def device_arg(device, serial_prefix=""):
    """The receiver to use: an index (0 is the first) or a serial number. None for the first one."""
    d = str(device or "").strip()
    if not d:
        return None
    if d.isdigit() and len(d) <= 2:                           # an index; a serial number is longer (00000001)
        return str(int(d))
    d = d.lstrip(":")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", d):
        raise RadioError("The receiver is its number (0 for the first one) or its serial number.")
    return serial_prefix + d


def gain_arg(gain):
    g = str(gain if gain is not None else "").strip().lower()
    if g in ("", "auto", "0"):
        return None
    try:
        v = float(g)
    except ValueError:
        raise RadioError("The gain is a number of decibels, or auto.")
    if not 0 < v <= 60:
        raise RadioError("The gain is a number of decibels, or auto.")
    return ("%g" % v)


def die_with_parent():
    """In a program MeshFu runs: be stopped when the driver's process ends, however it ends (Linux)."""
    try:
        import ctypes
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)       # PR_SET_PDEATHSIG
    except Exception:
        pass


# what the receiver's library says when it fails, and what that means here
TROUBLE = (("No supported devices found", "No SDR receiver was found on this server. Plug one in, or in a container hand it in (docs/CONTAINER.md, SDR receivers)."),
           ("No matching devices found", "No SDR receiver with that number or serial number was found on this server."),
           ("usb_claim_interface error", "The SDR receiver is in use by another program: another radio here, or a program outside MeshFu. A receiver serves one program at a time."),
           ("LIBUSB_ERROR_BUSY", "The SDR receiver is in use by another program: another radio here, or a program outside MeshFu. A receiver serves one program at a time."),
           ("LIBUSB_ERROR_ACCESS", "MeshFu may not open the SDR receiver (docs/CONTAINER.md, SDR receivers)."),
           ("usb_open error", "MeshFu may not open the SDR receiver (docs/CONTAINER.md, SDR receivers)."),
           ("Kernel driver is active", "The computer's TV driver holds the SDR receiver. Keep it off the receiver: docs/CONTAINER.md, SDR receivers."))


def trouble(lines):
    """What went wrong, from the last lines a program wrote to its error output."""
    text = "\n".join(lines)
    for needle, said in TROUBLE:
        if needle in text:
            return said
    last = [l for l in lines if l.strip()]
    return last[-1][:200] if last else ""


class SensorsDriver(Driver):
    protocol, title, mark = "rtl433", "Wireless sensors", "WS"
    capabilities = ("receive_only",)
    max_text = 0

    def start(self):
        self.kind, self.addr = parse_conn(self.conn)
        o = self.options
        self.tpms = bool(o.get("tpms"))
        self.only = [str(x) for x in (o.get("only") or []) if str(x).strip()]
        try:
            self.every = max(30, min(3600, int(float(o.get("every_s") or EVERY_DEFAULT))))
        except (TypeError, ValueError):
            self.every = EVERY_DEFAULT
        if self.kind == "sdr":
            self.args = self.command()
        self.me = {"id": "rtl433", "name": o.get("name") or self.title}
        self.kept, self.named, self.alive, self.proc, self.err = {}, {}, True, None, deque(maxlen=30)
        self.set_state("connecting")
        threading.Thread(target=self._run, daemon=True, name="rtl433").start()

    def command(self):
        """rtl_433 as MeshFu runs it: JSON out, units converted to metric, reception levels."""
        exe = os.environ.get("MESHFU_RTL433") or shutil.which("rtl_433")
        if not exe:
            raise RadioError("rtl_433 is not installed on this server. MeshFu Super's container has it; elsewhere install the rtl-433 package, "
                             "or run rtl_433 on another computer and read its output from there.")
        o = self.options
        freq = str(o.get("frequency") or FREQUENCIES[0])
        if freq not in FREQUENCIES:
            raise RadioError("Choose one of the offered frequencies.")
        args = [exe, "-F", "json", "-F", "log", "-M", "level", "-C", "si", "-f", freq]      # log: its messages, on its output
        dev = device_arg(o.get("device"), ":")
        if dev is not None:
            args += ["-d", dev]
        gain = gain_arg(o.get("gain"))
        if gain:
            args += ["-g", gain]
        try:
            ppm = int(float(o.get("ppm") or 0))
        except (TypeError, ValueError):
            raise RadioError("The frequency correction is a whole number (ppm).")
        if ppm:
            args += ["-p", str(max(-200, min(200, ppm)))]
        return args

    def stop(self):
        self.alive = False
        p = self.proc
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
        self.set_state("disconnected")

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        raise RadioError("Wireless sensors are receive-only.")

    # ---- what comes in
    def take(self, ev, now=None):
        """One event from rtl_433: the sensor as a node, and its readings, kept at most once every so often."""
        if not keeps(ev, self.only, self.tpms):
            return
        values = readings(ev)
        if not values:
            return
        now = now or time.time()
        sid = sensor_id(ev)
        if now - self.kept.get(sid, 0) < self.every:
            return
        self.kept[sid] = now
        long_name, short = sensor_names(ev)
        node = {"fact": "node", "node_id": sid, "snr": _number(ev.get("snr"))}
        if self.named.get(sid) != long_name:
            self.named[sid] = long_name
            node.update(long_name=long_name, short_name=short, hw=str(ev.get("model"))[:24], role="sensor")
        self.emit("packet", {"nolog": True, "t": now, "facts": [node, {"fact": "metric", "node_id": sid, "values": values}]})
        if len(self.kept) > 2000:                                  # forget sensors long gone
            for k in [k for k, t in self.kept.items() if now - t > 86400]:
                self.kept.pop(k, None)
                self.named.pop(k, None)

    def _run(self):
        wait = 2
        while self.alive:
            began = time.time()
            try:
                for line in self.lines():
                    if not self.alive:
                        return
                    ev = event_from_line(line)
                    if ev:
                        if self.state != "connected":
                            self.set_state("connected")       # it is hearing: the receiver is open
                        self.take(ev)
                if self.alive:
                    raise RadioError("The source ended.")
            except Exception as e:
                if not self.alive:
                    return
                self.set_state("error", "%s (trying again in %d s)" % (str(e)[:200] or e.__class__.__name__, wait))
            if time.time() - began > 120:
                wait = 2
            time.sleep(wait)
            wait = min(wait * 2, 120)

    def lines(self):
        if self.kind == "sdr":
            yield from self.program()
        elif self.kind == "http":
            req = urllib.request.Request(self.addr, headers={"User-Agent": "MeshFu"})
            with urllib.request.urlopen(req, timeout=90) as r:      # rtl_433 sends a keep-alive line every 60 s
                self.set_state("connected")
                while self.alive:
                    raw = r.readline(65536)
                    if not raw:
                        return
                    yield raw.decode("utf-8", "replace")
        elif self.kind == "udp":
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("0.0.0.0", self.addr[1]))
            s.settimeout(5)
            self.set_state("connected")
            try:
                while self.alive:
                    try:
                        data, _ = s.recvfrom(65536)
                    except socket.timeout:
                        continue
                    yield data.decode("utf-8", "replace")
            finally:
                s.close()
        else:
            with socket.create_connection(self.addr, timeout=15) as s:
                s.settimeout(None)
                self.set_state("connected")
                buf = b""
                while self.alive:
                    data = s.recv(65536)
                    if not data:
                        return
                    buf += data
                    *whole, buf = buf.split(b"\n")
                    for line in whole:
                        yield line.decode("utf-8", "replace")
                    if len(buf) > 1 << 20:
                        buf = b""

    def program(self):
        """Runs rtl_433 and gives its lines; when it ends, says why."""
        self.err.clear()
        self.proc = subprocess.Popen(self.args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     preexec_fn=die_with_parent)
        threading.Thread(target=self._errors, args=(self.proc,), daemon=True, name="rtl433-err").start()
        threading.Thread(target=self._up, args=(self.proc,), daemon=True, name="rtl433-up").start()
        for raw in self.proc.stdout:
            line = raw.decode("utf-8", "replace")
            if line.lstrip().startswith("{"):
                yield line
            elif line.strip():
                self.err.append(line.rstrip())                     # rtl_433's own messages ("SDR: No supported devices found.")
        code = self.proc.wait()
        if self.alive:
            time.sleep(0.2)                                        # the last error lines
            raise RadioError(trouble(list(self.err)) or "rtl_433 stopped (exit code %s)." % code)

    def _errors(self, proc):
        for raw in proc.stderr:
            self.err.append(raw.decode("utf-8", "replace").rstrip())

    def _up(self, proc):
        """Connected once rtl_433 has kept running for a few seconds (it has opened the receiver by then)."""
        time.sleep(3)
        if self.alive and proc.poll() is None and proc is self.proc:
            self.set_state("connected")
