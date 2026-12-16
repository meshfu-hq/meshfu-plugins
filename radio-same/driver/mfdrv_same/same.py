"""Weather radio alerts: the SAME codes NOAA Weather Radio (and Weatheradio Canada, and broadcast stations' EAS
equipment) send before each alert, decoded by multimon-ng (GPL-2.0, https://github.com/EliasOenal/multimon-ng) and
raised as MeshFu alerts. Receive only.

multimon-ng is a program of its own; MeshFu either runs it here, fed by rtl_fm tuned to a weather radio channel, or
reads what it already puts out elsewhere. Written:
  same:sdr                MeshFu runs rtl_fm (from the rtl-sdr package) and multimon-ng here, with the SDR receiver
                          plugged into this server. Options: frequency ("162.550M"...), device, gain, ppm.
  same:tcp:HOST:PORT      multimon-ng's output lines over TCP (multimon-ng -a EAS, passed on by a program such as socat)
  same:udp:PORT           multimon-ng's output lines sent to this server by UDP
Options for every source: areas (SAME location codes to keep; empty keeps every alert heard), ring (which alerts
ring MeshFu's alert: "watches" warnings, emergencies and watches; "warnings"; "all", statements and tests too;
"none", messages only).

Each alert heard is a message on the radio's channel, from the station that sent it (its SAME sender ID is a node),
and, as chosen, a MeshFu alert. The same alert repeated (the header is sent three times, and stations repeat
alerts) is said once. The end-of-message code is not shown. A header names an event (TOR, a Tornado Warning), who
sent it, the areas (six-digit codes: a part of the county, the state and the county, as FIPS numbers), how long it is
valid and when it was issued (day of the year and time, UTC).
"""
import datetime, gzip, json, os, re, shutil, signal, socket, subprocess, threading, time
from collections import deque

from meshfu.drivers.base import Driver, RadioError

FREQUENCIES = ("162.550M", "162.400M", "162.475M", "162.425M", "162.450M", "162.500M", "162.525M")
HEADER = re.compile(r"ZCZC-([A-Z]{3})-([A-Z]{3})-((?:\d{6}-?){1,31})\+(\d{4})-(\d{7})-([^-]{1,8})-")

EVENTS = {
    "EAN": "Emergency Action Notification", "EAT": "Emergency Action Termination", "NIC": "National Information Center",
    "NPT": "National Periodic Test", "RMT": "Required Monthly Test", "RWT": "Required Weekly Test", "NAT": "National Audible Test",
    "NST": "National Silent Test", "NMN": "Network Message Notification", "DMO": "Practice/Demo Warning",
    "ADR": "Administrative Message", "AVA": "Avalanche Watch", "AVW": "Avalanche Warning", "BHW": "Biological Hazard Warning",
    "BLU": "Blue Alert", "BWW": "Boil Water Warning", "BZW": "Blizzard Warning", "CAE": "Child Abduction Emergency",
    "CDW": "Civil Danger Warning", "CEM": "Civil Emergency Message", "CFA": "Coastal Flood Watch", "CFW": "Coastal Flood Warning",
    "CHW": "Chemical Hazard Warning", "CWW": "Contaminated Water Warning", "DBA": "Dam Watch", "DBW": "Dam Break Warning",
    "DEW": "Contagious Disease Warning", "DSW": "Dust Storm Warning", "EQW": "Earthquake Warning", "EVA": "Evacuation Watch",
    "EVI": "Evacuation Immediate", "EWW": "Extreme Wind Warning", "FCW": "Food Contamination Warning", "FFA": "Flash Flood Watch",
    "FFS": "Flash Flood Statement", "FFW": "Flash Flood Warning", "FLA": "Flood Watch", "FLS": "Flood Statement", "FLW": "Flood Warning",
    "FRW": "Fire Warning", "FSW": "Flash Freeze Warning", "FZW": "Freeze Warning", "HLS": "Hurricane Statement",
    "HMW": "Hazardous Materials Warning", "HUA": "Hurricane Watch", "HUW": "Hurricane Warning", "HWA": "High Wind Watch",
    "HWW": "High Wind Warning", "IBW": "Iceberg Warning", "IFW": "Industrial Fire Warning", "LAE": "Local Area Emergency",
    "LEW": "Law Enforcement Warning", "LSW": "Land Slide Warning", "MEP": "Missing and Endangered Persons",
    "NUW": "Nuclear Power Plant Warning", "POS": "Power Outage Statement", "RHW": "Radiological Hazard Warning",
    "SMW": "Special Marine Warning", "SPS": "Special Weather Statement", "SPW": "Shelter in Place Warning",
    "SQW": "Snow Squall Warning", "SSA": "Storm Surge Watch", "SSW": "Storm Surge Warning", "SVA": "Severe Thunderstorm Watch",
    "SVR": "Severe Thunderstorm Warning", "SVS": "Severe Weather Statement", "TOA": "Tornado Watch", "TOR": "Tornado Warning",
    "TRA": "Tropical Storm Watch", "TRW": "Tropical Storm Warning", "TSA": "Tsunami Watch", "TSW": "Tsunami Warning",
    "VOW": "Volcano Warning", "WFA": "Wildfire Watch", "WFW": "Wildfire Warning", "WSA": "Winter Storm Watch",
    "WSW": "Winter Storm Warning", "TXB": "Transmitter Backup On", "TXF": "Transmitter Carrier Off", "TXO": "Transmitter Carrier On",
    "TXP": "Transmitter Primary On",
}
TESTS = {"RWT", "RMT", "NPT", "NAT", "NST", "NMN", "DMO", "TXB", "TXF", "TXO", "TXP", "EAT"}
URGENT = {"EAN", "EVI", "CEM", "TOR", "SVR"}       # besides every warning (…W) and emergency (…E)
WATCH = {"BLU", "MEP"}                               # besides every watch (…A)
ORIGINATORS = {"WXR": "the weather service", "CIV": "civil authorities", "EAS": "a broadcast station or cable system",
               "PEP": "national authorities (Primary Entry Point)", "EAN": "national authorities"}
STATES = {"01": "Alabama", "02": "Alaska", "04": "Arizona", "05": "Arkansas", "06": "California", "08": "Colorado", "09": "Connecticut",
          "10": "Delaware", "11": "the District of Columbia", "12": "Florida", "13": "Georgia", "15": "Hawaii", "16": "Idaho", "17": "Illinois",
          "18": "Indiana", "19": "Iowa", "20": "Kansas", "21": "Kentucky", "22": "Louisiana", "23": "Maine", "24": "Maryland",
          "25": "Massachusetts", "26": "Michigan", "27": "Minnesota", "28": "Mississippi", "29": "Missouri", "30": "Montana",
          "31": "Nebraska", "32": "Nevada", "33": "New Hampshire", "34": "New Jersey", "35": "New Mexico", "36": "New York",
          "37": "North Carolina", "38": "North Dakota", "39": "Ohio", "40": "Oklahoma", "41": "Oregon", "42": "Pennsylvania",
          "44": "Rhode Island", "45": "South Carolina", "46": "South Dakota", "47": "Tennessee", "48": "Texas", "49": "Utah",
          "50": "Vermont", "51": "Virginia", "53": "Washington", "54": "West Virginia", "55": "Wisconsin", "56": "Wyoming",
          "60": "American Samoa", "66": "Guam", "69": "the Northern Mariana Islands", "72": "Puerto Rico", "78": "the U.S. Virgin Islands"}
PARTS = {"1": "northwest", "2": "north", "3": "northeast", "4": "west", "5": "central", "6": "east", "7": "southwest", "8": "south", "9": "southeast"}
_COUNTIES = None


def counties():
    """County names by FIPS number (US Census Bureau, 2020 county codes, public domain): {"29095": "Jackson County, MO"}."""
    global _COUNTIES
    if _COUNTIES is None:
        try:
            with gzip.open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "counties.json.gz"), "rt", encoding="utf-8") as f:
                _COUNTIES = json.load(f)
        except (OSError, ValueError):
            _COUNTIES = {}
    return _COUNTIES


def level(event):
    """How pressing an event is: urgent (warnings, emergencies), attention (watches), info (statements, tests)."""
    if event in TESTS:
        return "info"
    if event in URGENT or event[-1] in "WE":
        return "urgent"
    if event in WATCH or event[-1] == "A":
        return "attention"
    return "info"


def area_name(code):
    """A SAME location code in words: "Jackson County, MO", "northwest Jackson County, MO", "all of Missouri"."""
    part, fips = code[0], code[1:]
    if fips == "00000":
        return "the whole country"
    if fips[2:] == "000":
        state = STATES.get(fips[:2])
        return "all of " + state if state else "area " + code
    name = counties().get(fips)
    if not name:
        return "area " + code
    return (PARTS[part] + " " + name) if part in PARTS else name


def in_areas(locations, wanted):
    """Whether an alert's locations reach one of the areas kept: the same code; a whole county kept and a part of it
    named; a whole state, or the whole country, named or kept (a code whose county part is 000 covers every county in it)."""
    if not wanted:
        return True
    for loc in locations:
        for w in wanted:
            if loc == w or loc[1:] == "00000":
                return True
            if (w[0] == "0" or loc[0] == "0") and loc[1:] == w[1:]:     # a whole county and a part of it
                return True
            if loc[3:] == "000" and loc[1:3] == w[1:3]:     # the whole state is named
                return True
            if w[1:] == "00000" or (w[3:] == "000" and w[1:3] == loc[1:3]):     # the whole state (or country) is kept: every county in it
                return True
    return False


def issued(jjjhhmm, now=None):
    """The issue time (day of the year, hour and minute, UTC) as a Unix time, in the year that puts it nearest now."""
    now = now or time.time()
    day, hh, mm = int(jjjhhmm[:3]), int(jjjhhmm[3:5]), int(jjjhhmm[5:7])
    year = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).year
    best = None
    for y in (year - 1, year, year + 1):
        t = (datetime.datetime(y, 1, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(days=day - 1, hours=hh, minutes=mm)).timestamp()
        if best is None or abs(t - now) < abs(best - now):
            best = t
    return best


def parse_header(text, now=None):
    """One SAME header from a line of multimon-ng's output (or the header alone): a dict, or None."""
    text = str(text or "")
    if "(part)" in text:                                  # one of the three copies, not yet confirmed by a second
        return None
    m = HEADER.search(text)
    if not m:
        return None
    org, event, locs, purge, when, sender = m.groups()
    t = issued(when, now)
    return {"header": m.group(0), "originator": org, "event": event, "locations": [c for c in locs.split("-") if c], "purge": purge,
            "issued": t, "expires": t + int(purge[:2]) * 3600 + int(purge[2:]) * 60, "sender": sender.strip() or sender}


def _clock(t, now=None):
    lt, today = time.localtime(t), time.localtime(now or time.time())
    return time.strftime("%H:%M %Z" if lt[:3] == today[:3] else "%a %d %b %H:%M %Z", lt).strip()


def describe(h, now=None):
    """(title, text) of an alert, in plain words."""
    title = EVENTS.get(h["event"]) or "Alert code %s" % h["event"]
    names = [area_name(c) for c in h["locations"]]
    if len(names) > 3:
        areas = "%s and %d more areas" % (", ".join(names[:2]), len(names) - 2)
    else:
        areas = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    who = ORIGINATORS.get(h["originator"], h["originator"])
    if h["event"] in TESTS:
        text = "%s for %s. From %s (%s)." % (title, areas, who, h["sender"])
    else:
        text = "%s for %s until %s. From %s (%s)." % (title, areas, _clock(h["expires"], now), who, h["sender"])
    return title, text


def rings(event, choice):
    """Whether this event rings MeshFu's alert, as the radio is set."""
    lv = level(event)
    if choice == "none":
        return False
    if choice == "all":
        return True
    if event in TESTS:
        return False
    if choice == "warnings":
        return lv == "urgent"
    return lv in ("urgent", "attention")


def parse_conn(conn):
    conn = (conn or "").strip()
    if conn in ("same:sdr", "same:"):
        return "sdr", None
    try:
        if conn.startswith("same:udp:") and 1 <= int(conn[9:]) <= 65535:
            return "udp", ("", int(conn[9:]))
        if conn.startswith("same:tcp:"):
            host, _, port = conn[9:].rpartition(":")
            if host and 1 <= int(port) <= 65535:
                return "tcp", (host.strip("[]"), int(port))
    except ValueError:
        pass
    raise RadioError("Enter the source as same:sdr, same:tcp:HOST:PORT or same:udp:PORT.")


def device_arg(device):
    d = str(device or "").strip().lstrip(":")
    if not d:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", d):
        raise RadioError("The receiver is its number (0 for the first one) or its serial number.")
    return d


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
    return "%g" % v


def die_with_parent():
    """In a program MeshFu runs: be stopped when the driver's process ends, however it ends (Linux)."""
    try:
        import ctypes
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)       # PR_SET_PDEATHSIG
    except Exception:
        pass


TROUBLE = (("No supported devices found", "No SDR receiver was found on this server. Plug one in, or in a container hand it in (docs/CONTAINER.md, SDR receivers)."),
           ("No matching devices found", "No SDR receiver with that number or serial number was found on this server."),
           ("usb_claim_interface error", "The SDR receiver is in use by another program: another radio here, or a program outside MeshFu. A receiver serves one program at a time."),
           ("LIBUSB_ERROR_BUSY", "The SDR receiver is in use by another program: another radio here, or a program outside MeshFu. A receiver serves one program at a time."),
           ("LIBUSB_ERROR_ACCESS", "MeshFu may not open the SDR receiver (docs/CONTAINER.md, SDR receivers)."),
           ("usb_open error", "MeshFu may not open the SDR receiver (docs/CONTAINER.md, SDR receivers)."),
           ("Kernel driver is active", "The computer's TV driver holds the SDR receiver. Keep it off the receiver: docs/CONTAINER.md, SDR receivers."))


def trouble(lines):
    text = "\n".join(lines)
    for needle, said in TROUBLE:
        if needle in text:
            return said
    last = [l for l in lines if l.strip()]
    return last[-1][:200] if last else ""


class SameDriver(Driver):
    protocol, title, mark = "same", "Weather radio alerts", "WX"
    capabilities = ("receive_only",)
    max_text = 0

    def start(self):
        self.kind, self.addr = parse_conn(self.conn)
        o = self.options
        self.areas = []
        for a in o.get("areas") or []:
            a = str(a).strip()
            if not re.fullmatch(r"\d{6}", a):
                raise RadioError("Each area is a six-digit SAME code, such as 029095.")
            self.areas.append(a)
        self.ring = o.get("ring") if o.get("ring") in ("watches", "warnings", "all", "none") else "watches"
        if self.kind == "sdr":
            self.args = self.commands()
        self.me = {"id": "same", "name": o.get("name") or self.title}
        self.seen, self.named, self.alive, self.procs, self.err = {}, set(), True, [], deque(maxlen=30)
        self.set_state("connecting")
        threading.Thread(target=self._run, daemon=True, name="same").start()

    def commands(self):
        """rtl_fm tuned to the weather radio channel, its sound into multimon-ng's SAME decoder."""
        fm = os.environ.get("MESHFU_RTL_FM") or shutil.which("rtl_fm")
        mm = os.environ.get("MESHFU_MULTIMON") or shutil.which("multimon-ng")
        if not fm or not mm:
            raise RadioError("%s is not installed on this server. MeshFu Super's container has it; elsewhere install the %s package, "
                             "or run it on another computer and read its output from there." % (("rtl_fm", "rtl-sdr") if not fm else ("multimon-ng", "multimon-ng")))
        o = self.options
        freq = str(o.get("frequency") or FREQUENCIES[0])
        if freq not in FREQUENCIES:
            raise RadioError("Choose one of the offered frequencies.")
        radio = [fm, "-f", freq, "-M", "fm", "-s", "22050", "-E", "dc"]
        dev = device_arg(o.get("device"))
        if dev is not None:
            radio += ["-d", dev]
        gain = gain_arg(o.get("gain"))
        if gain:
            radio += ["-g", gain]
        try:
            ppm = int(float(o.get("ppm") or 0))
        except (TypeError, ValueError):
            raise RadioError("The frequency correction is a whole number (ppm).")
        if ppm:
            radio += ["-p", str(max(-200, min(200, ppm)))]
        return radio + ["-"], [mm, "-q", "-c", "-a", "EAS", "-t", "raw", "-"]

    def stop(self):
        self.alive = False
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
        for p in self.procs:
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
        self.set_state("disconnected")

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        raise RadioError("Weather radio alerts are receive-only.")

    def channels(self):
        return [{"index": 0, "used": True, "name": "Alerts", "primary": True, "private": False, "key_b64": "", "fp": "", "precision": None}]

    # ---- what comes in
    def take(self, line, now=None):
        """One line of multimon-ng's output."""
        now = now or time.time()
        h = parse_header(line, now)
        if not h:
            return None
        # one alert is one whole header: its three bursts and a station's repeats of it are the same alert; two alerts
        # that differ in any field (issue time, areas, how long valid...) are two, even with the same event and sender
        key = "|".join((h["originator"], h["event"], "-".join(h["locations"]), h["purge"], str(int(h["issued"])), h["sender"]))
        for k in [k for k, until in self.seen.items() if until < now]:
            del self.seen[k]
        if key in self.seen:
            return None                                    # said already
        self.seen[key] = max(h["expires"], now) + 3600
        if not in_areas(h["locations"], self.areas):
            return None
        title, text = describe(h, now)
        facts = []
        if h["sender"] not in self.named:
            self.named.add(h["sender"])
            facts.append({"fact": "node", "node_id": h["sender"], "long_name": h["sender"], "short_name": h["sender"][:4], "role": "station"})
        facts.append({"fact": "message", "direction": "rx", "channel": 0, "from_id": h["sender"], "from_name": h["sender"], "text": text})
        info = {"header": h["header"], "event": h["event"], "title": title, "originator": h["originator"], "areas": h["locations"],
                "issued": h["issued"], "expires": h["expires"], "level": level(h["event"])}
        self.emit("packet", {"t": now, "dir": "rx", "src": h["sender"], "channel": 0, "kind": "same", "info": info, "facts": facts})
        if rings(h["event"], self.ring):
            self.emit("alert", {"key": key, "kind": "same", "level": level(h["event"]), "title": title, "text": text, "node_id": h["sender"]})
        return h

    def _run(self):
        wait = 2
        while self.alive:
            began = time.time()
            try:
                for line in self.lines():
                    if not self.alive:
                        return
                    if self.state != "connected" and line.strip():
                        self.set_state("connected")           # it is hearing: the programs are running
                    self.take(line)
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
            yield from self.programs()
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
                    yield from data.decode("utf-8", "replace").splitlines()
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

    def programs(self):
        """rtl_fm into multimon-ng; multimon-ng's lines; when either ends, why."""
        self.err.clear()
        radio, decoder = self.args
        fm = subprocess.Popen(radio, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, preexec_fn=die_with_parent)
        mm = subprocess.Popen(decoder, stdin=fm.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, preexec_fn=die_with_parent)
        fm.stdout.close()                                  # multimon-ng holds it now: it ends when rtl_fm does
        self.procs = [fm, mm]
        for p, name in ((fm, "rtl_fm"), (mm, "multimon-ng")):
            threading.Thread(target=self._errors, args=(p, name), daemon=True, name="same-err").start()
        threading.Thread(target=self._up, args=(fm, mm), daemon=True, name="same-up").start()
        try:
            for raw in mm.stdout:
                yield raw.decode("utf-8", "replace")
        finally:
            for p in (fm, mm):
                if p.poll() is None:
                    p.terminate()
        codes = (fm.wait(), mm.wait())
        if self.alive:
            time.sleep(0.2)
            raise RadioError(trouble(list(self.err)) or "rtl_fm or multimon-ng stopped (exit codes %s and %s)." % codes)

    def _errors(self, proc, name):
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                self.err.append(line)

    def _up(self, fm, mm):
        time.sleep(3)
        if self.alive and fm.poll() is None and mm.poll() is None and self.procs == [fm, mm]:
            self.set_state("connected")
