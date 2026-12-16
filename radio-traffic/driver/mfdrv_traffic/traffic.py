"""Aircraft (ADS-B) and ships (AIS) on the map. Receive only.

MeshFu does not decode radio itself here: it reads what an existing decoder already produces, on this machine or on
another one.

Aircraft, written adsb:<source>:
  adsb:http://HOST:PORT/data/aircraft.json   the JSON that dump1090, readsb and tar1090 serve (the usual choice)
  adsb:sbs:HOST:PORT                         "BaseStation" lines over TCP (port 30003 on most decoders)
Ships, written ais:<source>:
  ais:http://HOST:PORT/api/ships.json        the JSON that AIS-catcher's web page serves
  ais:tcp:HOST:PORT                          AIS sentences (!AIVDM) over TCP, as rtl_ais, AIS-catcher and others send them
  ais:udp:PORT                               AIS sentences sent to this machine by UDP
Online services, written adsb:online:<service> or ais:online:<service> (adsb.lol, adsb.fi, openwaters): the services,
whether they take a key, their limits and the credit their data needs are listed in this plugin's manifest ("services"
of each kind). The options say the area (radius_km), how often to ask (every_s), the key and its type (key, tier); the
centre is the home base, given by the core when the source follows the server (set_position), rounded to about 5 km
before it is sent. MeshFu never asks more often, or for a larger area, than the service allows for the key in use, and
waits as long as a service asks when it says "too many requests".

Each aircraft or ship becomes a node with a position. They are told to the core without a packet log entry, and a
position is passed on only when it is at least 20 seconds newer and has moved, so a busy sky does not fill the disk.
"""
import json, math, os, re, socket, threading, time, urllib.error, urllib.request

from meshfu.drivers.base import Driver, RadioError

EVERY_S, MOVED_M, POLL_S = 20, 150, 5


def _moved(a, b):
    r = math.pi / 180
    h = math.sin((b[0] - a[0]) * r / 2) ** 2 + math.cos(a[0] * r) * math.cos(b[0] * r) * math.sin((b[1] - a[1]) * r / 2) ** 2
    return 12742017.6 * math.asin(min(1.0, math.sqrt(h)))


def aircraft_rows(doc):
    """Rows from an aircraft.json document: (id, name, lat, lon, alt_m, facts)."""
    out = []
    rows = (doc or {}).get("aircraft") or (doc or {}).get("ac") or [] if isinstance(doc, dict) else []
    for a in rows if isinstance(rows, list) else []:      # "ac": the online services' answer
        if not isinstance(a, dict):
            continue
        lat, lon = _num(a.get("lat")), _num(a.get("lon"))
        if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180 or not a.get("hex") or (_num(a.get("seen_pos")) or 0) > 60:
            continue                                      # one bad row is skipped, not the whole document
        alt = a.get("alt_geom", a.get("alt_baro", a.get("altitude")))
        alt = 0 if alt == "ground" else _num(alt)
        alt_m = None if alt is None else round(alt * 0.3048)
        extra = {k: v for k, v in (("speed_kn", _num(a.get("gs", a.get("speed")))), ("track", _num(a.get("track"))), ("squawk", _num(a.get("squawk"))),
                                   ("climb_fpm", _num(a.get("baro_rate", a.get("geom_rate"))))) if v is not None}
        name = a.get("flight")
        out.append((str(a["hex"]).strip().lower().lstrip("~"), (name.strip() if isinstance(name, str) else "") or None, lat, lon, alt_m, a.get("t") or a.get("category"), extra, _num(a.get("rssi"))))
    return out


KNOT = 0.514444                    # metres a second

# Where a flight comes from and goes to is not in what an aircraft sends: only its call sign is. The Virtual Radar
# Server project publishes the routes its users submit, by call sign, as public-domain files (CC0), one per airline:
# https://github.com/vradarserver/standing-data. With the source's "routes" option on (off unless set), an airline's
# file is fetched the first time one of its call signs is seen, and kept for a day. Best effort: airline flights
# mostly; private flights have no route; a route can be out of date.
STANDING = "https://raw.githubusercontent.com/vradarserver/standing-data/main/"
CALLSIGN = re.compile(r"^([A-Z]{3})(\d[A-Z0-9]{0,5})$")


def flight_key(callsign):
    """A call sign as the route files write it (the airline's three letters, then the number without leading zeros), or None."""
    m = CALLSIGN.match(str(callsign or "").strip().upper())
    return (m.group(1), m.group(1) + (m.group(2).lstrip("0") or "0")) if m else None


def _csv(text):
    import csv, io
    return list(csv.DictReader(io.StringIO(text.lstrip("\ufeff"))))


class Routes:
    """Routes by call sign from the standing data. fetch(url) gives the file's text, or raises."""
    KEEP_S, AGAIN_S = 24 * 3600, 3600          # a file read is kept a day; one that could not be read is tried again after an hour

    def __init__(self, fetch, clock=time.time):
        self.fetch, self.clock = fetch, clock
        self.airlines, self.airports = {}, {}  # code -> (until, {call sign: [airport codes]}); two letters -> (until, {code: what is known of it})

    def _file(self, kept, key, path, read):
        have = kept.get(key)
        if have and self.clock() < have[0]:
            return have[1]
        try:
            rows = read(_csv(self.fetch(STANDING + path)))
            kept[key] = (self.clock() + self.KEEP_S, rows)
        except Exception:
            rows = have[1] if have else {}
            kept[key] = (self.clock() + self.AGAIN_S, rows)
        return rows

    def airport(self, code):
        """What the files say of an airport: {name, place (its city), country (two letters), at ([lat, lon])}, each
        only when known; {} for an airport the files do not have."""
        code = str(code or "").upper()
        if not CODE.match(code):
            return {}

        def read(rows):
            out = {}
            for r in rows:
                one = {"name": " ".join(str(r.get("Name") or "").split())[:80], "place": " ".join(str(r.get("Location") or "").split())[:60],
                       "country": str(r.get("CountryISO2") or "").strip().upper()[:2]}
                try:
                    lat, lon = float(r.get("Latitude")), float(r.get("Longitude"))
                    if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon):
                        one["at"] = [round(lat, 4), round(lon, 4)]
                except (TypeError, ValueError):
                    pass
                out[str(r.get("Code") or r.get("ICAO") or "").upper()] = {k: v for k, v in one.items() if v}
            return out
        return self._file(self.airports, code[:2], "airports/schema-01/%s/%s.csv" % (code[0], code[:2]), read).get(code, {})

    def lookup(self, callsign):
        """Where a flight comes from and is going, by its call sign, or None when the files know no such flight:
        {from, to} (airport codes) and, for each end where the files have it, _name, _place (the city), _country (two
        letters) and _at ([lat, lon]); via and via_names for the stops between."""
        key = flight_key(callsign)
        if not key:
            return None
        rows = self._file(self.airlines, key[0], "routes/schema-01/%s/%s-all.csv" % (key[0][0], key[0]),
                          lambda rows: {str(r.get("Callsign") or "").upper(): [c for c in str(r.get("AirportCodes") or "").upper().split("-") if CODE.match(c)] for r in rows})
        stops = rows.get(key[1]) or []
        if len(stops) < 2:
            return None
        out = {"from": stops[0], "to": stops[-1], "source": "looked up"}
        for end, code in (("from", stops[0]), ("to", stops[-1])):
            for k, v in self.airport(code).items():
                out[end + "_" + k] = v
        if len(stops) > 2:
            out["via"] = stops[1:-1][:4]
            out["via_names"] = [(lambda a: a.get("place") or a.get("name") or c)(self.airport(c)) for c in out["via"]]
        return out


CODE = re.compile(r"^[A-Z0-9]{3,4}$")


def ship_voyage(destination, eta=None):
    """Where a ship says it is going (its crew types it in; AIS pads it with @): {to, eta, source} or None."""
    to = " ".join(str(destination or "").replace("@", " ").split())[:40]
    if not to:
        return None
    out = {"to": to, "source": "reported"}
    if eta:
        out["eta"] = str(eta)[:20]
    return out


def _bearing(a, b):
    """The direction from a to b, in degrees from true north."""
    la1, la2, dlon = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    y, x = math.sin(dlon) * math.cos(la2), math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(dlon)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def motion(extra, seen, now, here):
    """Which way an aircraft or ship is going and how fast: (degrees from true north, metres a second, how known).
    As the source reports them (track or course over ground, else heading; ground speed in knots). What the source
    leaves out is worked out from where it was last seen here, when that was between 5 seconds and 15 minutes ago and
    at least 50 m away; then how is "worked out". (None, None, None) when neither tells anything."""
    course = next((extra[k] for k in ("track", "heading") if isinstance(extra.get(k), (int, float)) and 0 <= extra[k] < 360), None)
    knots = extra.get("speed_kn") if isinstance(extra.get("speed_kn"), (int, float)) and 0 <= extra["speed_kn"] < 5000 else None
    how = "reported" if course is not None or knots is not None else None
    if (course is None or knots is None) and seen and 5 <= now - seen[0] <= 900:
        went = _moved(seen[1], here)
        if went >= 50:
            if course is None:
                course = round(_bearing(seen[1], here), 1)
            if knots is None:
                knots = went / (now - seen[0]) / KNOT
            how = "worked out"
    return course, (None if knots is None else round(knots * KNOT, 2)), how


def _num(v):
    """A real number, or None (text, infinity and not-a-number from a garbled line are not numbers)."""
    if isinstance(v, bool):
        return None
    try:
        v = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _mmsi(v):
    """A ship's MMSI as text, or None (only a whole number above 0, or such a number written as text)."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return str(v) if v > 0 else None
    if isinstance(v, str) and v.strip().isdigit() and int(v.strip()) > 0:
        return v.strip()
    return None


def _ship_row(tid, name, lat, lon, kind, speed, cog, heading, destination, eta, level):
    """One ship's row, or None when its position is not a real one. Every value is checked here: one bad row is
    skipped, never the whole document."""
    lat, lon = _num(lat), _num(lon)
    if tid is None or lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180:
        return None
    extra = {}
    for k, v in (("speed_kn", speed), ("track", cog), ("heading", heading)):
        v = _num(v)
        if v is not None and 0 <= v < 511:                # 511 (and 360 for a course, 102.3 kn): "not available"
            extra[k] = v
    going = ship_voyage(destination if isinstance(destination, (str, int, float)) and not isinstance(destination, bool) else None,
                        eta if isinstance(eta, str) else None)
    if going:
        extra["_voyage"] = going
    kind = kind if isinstance(kind, (str, int)) and not isinstance(kind, bool) else None
    return (tid, (name.strip() if isinstance(name, str) else "") or None, lat, lon, None, kind, extra, _num(level))


def ship_rows(doc):
    """Rows from AIS-catcher's ships JSON."""
    out = []
    rows = doc.get("ships") if isinstance(doc, dict) else doc
    for s in rows if isinstance(rows, list) else []:
        if not isinstance(s, dict):
            continue
        row = _ship_row(_mmsi(s.get("mmsi")), s.get("shipname"), s.get("lat"), s.get("lon"), s.get("shiptype"),
                        s.get("speed"), s.get("cog"), s.get("heading"), s.get("destination"), s.get("eta"), s.get("level"))
        if row:
            out.append(row)
    return out


def openwaters_rows(doc):
    """Rows from Open Waters' vessel positions (GeoJSON points)."""
    out = []
    rows = doc.get("features") if isinstance(doc, dict) else None
    for f in rows if isinstance(rows, list) else []:
        if not isinstance(f, dict):
            continue
        p, g = f.get("properties"), f.get("geometry")
        p, g = p if isinstance(p, dict) else {}, g if isinstance(g, dict) else {}
        c = g.get("coordinates")
        if g.get("type") != "Point" or not isinstance(c, list) or len(c) < 2 or p.get("kind") not in (None, "vessel"):
            continue
        row = _ship_row(_mmsi(p.get("mmsi")), p.get("name"), c[1], c[0], p.get("type"),
                        p.get("sog"), p.get("cog"), p.get("heading"), p.get("destination"), p.get("eta"), None)
        if row:
            out.append(row)
    return out


def services():
    """The online services of each kind, from this plugin's manifest: {kind: {id: service}}."""
    here = os.path.dirname(os.path.abspath(__file__))
    for up in (os.path.join(here, "..", ".."), os.path.join(here, "..", "..", "..")):
        f = os.path.join(up, "meshfu-plugin.json")
        if os.path.isfile(f):
            m = json.load(open(f))
            return {k: {s["id"]: s for s in d.get("services") or []} for k, d in (m.get("protocols") or {}).items()}, m.get("version", "")
    return {}, ""


ROUND = 0.05            # degrees: the home base is sent to a service rounded to about 5 km


class _Feed(Driver):
    """What ADS-B and AIS have in common: a source that is read again and again, and targets that become nodes."""
    capabilities = ("receive_only",)
    max_text = 0
    role, hw = "", ""

    def start(self):
        self.kind, self.addr = self.parse(self.conn)
        self.me = {"id": self.protocol + "-feed", "name": self.title}
        self.center = None
        if self.kind == "online":
            table, self.version = services()
            self.svc = (table.get(self.protocol) or {}).get(self.addr)
            if not self.svc:
                raise RadioError("Unknown online service: %s." % self.addr)
            o = self.options
            if isinstance(o.get("lat"), (int, float)) and isinstance(o.get("lon"), (int, float)):
                self.set_position(o["lat"], o["lon"])
        self.last, self.named, self.alive = {}, {}, True
        self.set_state("connecting")
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.alive = False
        self.set_state("disconnected")

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        raise RadioError("%s is receive-only." % self.title)

    def set_position(self, lat, lon, alt=None):
        """The home base, for an online source: the centre of the area asked for, rounded before it is sent."""
        if getattr(self, "kind", None) != "online":
            raise RadioError("Only an online source takes a position.")
        self.center = (round(round(float(lat) / ROUND) * ROUND, 4), round(round(float(lon) / ROUND) * ROUND, 4))
        return {"ok": True}

    def limits(self):
        """(seconds between requests, radius in km) as the service allows for the key in use."""
        o, svc = self.options, self.svc
        tiers = {t["id"]: t for t in svc.get("tiers") or [{"id": "none", "min_every_s": 60}]}
        tier = str(o.get("tier") or "none") if o.get("key") else "none"
        t = tiers.get(tier) or tiers.get("none") or next(iter(tiers.values()))
        every = max(float(o.get("every_s") or t["min_every_s"]), float(t["min_every_s"]))
        radius = min(max(float(o.get("radius_km") or 100), 5.0), float(svc.get("max_radius_km") or 460))
        if t.get("max_area_sq_deg") and self.center:             # an area limit in square degrees: the box asked for stays inside it
            lat = self.center[0]
            side = math.sqrt(t["max_area_sq_deg"] * max(0.05, math.cos(math.radians(lat))))
            radius = min(radius, side / 2 * 111.0)
        return every, radius

    def online(self, rows_of):
        svc = self.svc
        while self.alive:
            if not self.center:
                # (the page offers it there for a source in this state; it was offered only to connected radios, so a source
                # waiting for its position could never be given one)
                self.set_state("connecting", "Waiting for a position. In Server location (the pin in the top bar), under Radios, press Keep updated for this source.")
                time.sleep(5)
                continue
            every, radius = self.limits()
            lat, lon = self.center
            dlat, dlon = radius / 111.0, radius / (111.0 * max(0.05, math.cos(math.radians(lat))))
            url = svc["url"].format(lat="%.2f" % lat, lon="%.2f" % lon, radius_nm=int(round(radius / 1.852)),
                                    s="%.3f" % (lat - dlat), w="%.3f" % (lon - dlon), n="%.3f" % (lat + dlat), e="%.3f" % (lon + dlon))
            headers = {"User-Agent": "MeshFu/%s (https://meshfu.com)" % (self.version or "0.99")}
            if self.options.get("key") and svc.get("key_header"):
                headers[svc["key_header"]] = svc.get("key_prefix", "") + str(self.options["key"])
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as r:
                    doc = json.loads(r.read(16 * 1024 * 1024))
                rows = rows_of(doc)
            except urllib.error.HTTPError as e:
                if e.code == 429:                                 # too many requests: wait as long as it asks, at least twice the interval
                    try:
                        wait = float(e.headers.get("Retry-After") or 0)
                    except ValueError:
                        wait = 0
                    wait = min(3600, max(wait, every * 2))
                    self.set_state("error", "%s asked MeshFu to slow down. Trying again in %d min." % (svc["name"], math.ceil(wait / 60)))
                    self._sleep(wait)
                    continue
                if e.code in (401, 403):                          # a refused key stays refused: stop asking until the settings change (that restarts the source)
                    self.set_state("error", "%s refused %s (HTTP %d). MeshFu stops asking until the radio's settings are changed." % (
                        svc["name"], "the key" if self.options.get("key") else "access without a key", e.code))
                    while self.alive:
                        self._sleep(60)
                    return
                self._failed(svc, every, "HTTP %d" % e.code)
                continue
            except Exception as e:                                # down, timed out, an unreadable answer: never sooner than the service's interval, then longer
                self._failed(svc, every, str(e)[:80] or e.__class__.__name__)
                continue
            self.fails = 0
            self.set_state("connected")
            for row in rows:
                self.tell(*row)
            self._sleep(every)

    def _failed(self, svc, every, why):
        """A failed request to an online service: wait the service's interval, doubled for each failure in a row, up to an hour."""
        self.fails = getattr(self, "fails", 0) + 1
        wait = min(3600, every * 2 ** (self.fails - 1))
        self.set_state("error", "%s did not answer (%s). Trying again in %d min." % (svc["name"], why, math.ceil(wait / 60)))
        self._sleep(wait)

    def _sleep(self, seconds):
        end = time.time() + seconds
        while self.alive and time.time() < end:
            time.sleep(min(5, end - time.time()))

    def voyage(self, tid, voyage):
        """Say where a craft comes from and is going, when that is news."""
        sent = self.__dict__.setdefault("voyages", {})
        if voyage and sent.get(tid) != voyage:
            sent[tid] = voyage
            if len(sent) > 5000:
                sent.pop(next(iter(sent)))
            self.emit("packet", {"nolog": True, "t": time.time(), "facts": [{"fact": "node", "node_id": tid, "voyage": dict(voyage, t=time.time()), "heard": False}]})

    def _http_text(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": "MeshFu (flight routes, public standing data)"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read(8 * 1024 * 1024).decode("utf-8", "replace")

    def _look_up(self, tid, callsign):
        """A flight's route, asked for once for each call sign an aircraft shows (only with the "routes" option on)."""
        if not self.options.get("routes") or getattr(self, "protocol", "") != "adsb" or not flight_key(callsign):
            return
        asked = self.__dict__.setdefault("_asked", {})
        if asked.get(tid) == callsign:
            return
        asked[tid] = callsign
        if len(asked) > 5000:
            asked.pop(next(iter(asked)))
        if getattr(self, "_routes", None) is None:
            import queue
            self._routes, self._wanted = Routes(self._http_text), queue.Queue()

            def work():
                while self.alive:
                    try:
                        t, c = self._wanted.get(timeout=5)
                    except queue.Empty:
                        continue
                    try:
                        self.voyage(t, self._routes.lookup(c))
                    except Exception:
                        pass                     # a route is a nicety: never in the way of the positions
                    time.sleep(1)                # a file at a time, gently
            threading.Thread(target=work, daemon=True).start()
        self._wanted.put((tid, callsign))

    def tell(self, tid, name, lat, lon, alt, kind, extra, level=None):
        """One sighting of one aircraft or ship."""
        now = time.time()
        facts = []
        extra = dict(extra or {})
        self.voyage(tid, extra.pop("_voyage", None))         # a ship's own destination
        self._look_up(tid, name)                             # a flight's route, when asked for
        if name and self.named.get(tid) != name or tid not in self.named:
            self.named[tid] = name
            facts.append({"fact": "node", "node_id": tid, "long_name": name or tid.upper(), "short_name": (name or tid)[:4].upper(), "hw": str(kind or self.hw)[:24], "role": self.role, "rssi": level})
        seen = self.last.get(tid)
        if not seen or (now - seen[0] >= EVERY_S and _moved(seen[1], (lat, lon)) >= MOVED_M) or now - seen[0] >= 300:
            course, speed, how = motion(extra, seen, now, (lat, lon))
            self.last[tid] = (now, (lat, lon))
            facts.append({"fact": "node", "node_id": tid, "rssi": level})
            facts.append({"fact": "position", "node_id": tid, "lat": lat, "lon": lon, "alt": alt, "precision": 32,
                          "course": course, "speed": speed, "motion": how})
            if extra:
                facts.append({"fact": "metric", "node_id": tid, "values": extra})
        if facts:
            self.emit("packet", {"nolog": True, "t": now, "facts": facts})
        if len(self.last) > 5000:                                 # forget what has long gone
            for k in [k for k, v in self.last.items() if now - v[0] > 3600]:
                self.last.pop(k, None)
                self.named.pop(k, None)

    def _run(self):
        wait = 2
        while self.alive:
            try:
                self.read()                                       # returns only when the source ends or fails
                wait = 2
            except Exception as e:
                self.set_state("error", "%s (trying again in %d s)" % (str(e)[:160] or e.__class__.__name__, wait))
            time.sleep(wait)
            wait = min(wait * 2, 60)

    def poll_json(self, rows_of):
        while self.alive:
            req = urllib.request.Request(self.addr, headers={"User-Agent": "MeshFu"})
            with urllib.request.urlopen(req, timeout=10) as r:
                doc = json.loads(r.read(8 * 1024 * 1024))
            self.set_state("connected")
            for row in rows_of(doc):
                self.tell(*row)
            time.sleep(POLL_S)

    def lines(self):
        """Text lines from a TCP source, or from UDP packets sent to this machine."""
        if self.kind == "udp":
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind(("0.0.0.0", self.addr[1]))
            s.settimeout(120)
            self.set_state("connected")
            while self.alive:
                try:
                    data, _ = s.recvfrom(4096)
                except socket.timeout:
                    continue
                yield from data.decode("ascii", "replace").splitlines()
            return
        with socket.create_connection(self.addr, timeout=15) as s:
            s.settimeout(120)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)     # a quiet source is not an error (no aircraft at night); a dead link is found by keepalive
            self.set_state("connected")
            buf = b""
            while self.alive:
                try:
                    data = s.recv(4096)
                except socket.timeout:
                    continue
                if not data:
                    raise RadioError("The source closed the connection.")
                buf += data
                *whole, buf = buf.split(b"\n")
                for line in whole:
                    yield line.decode("ascii", "replace").strip()


def _split(conn, scheme, kinds):
    conn = (conn or "").strip()
    if not conn.startswith(scheme + ":"):
        raise RadioError("Enter the source as %s:..." % scheme)
    rest = conn[len(scheme) + 1:]
    if rest.startswith(("http://", "https://")):
        return "json", rest
    kind, _, where = rest.partition(":")
    if kind == "online":
        if not where:
            raise RadioError("Name the online service: %s:online:SERVICE." % scheme)
        return "online", where
    if kind not in kinds:
        raise RadioError("That source type is not supported.")
    host, _, port = where.rpartition(":")
    if kind == "udp":
        host, port = "", where
    if not port.isdigit() or (kind != "udp" and not host):
        raise RadioError("Enter the source as %s:%s:HOST:PORT." % (scheme, kind))
    return kind, (host, int(port))


class AdsbDriver(_Feed):
    protocol, title, mark, role, hw = "adsb", "Aircraft (ADS-B)", "AC", "aircraft", "aircraft"

    @staticmethod
    def parse(conn):
        return _split(conn, "adsb", ("sbs",))

    def read(self):
        if self.kind == "online":
            return self.online(aircraft_rows)
        if self.kind == "json":
            return self.poll_json(aircraft_rows)
        seen = {}                                                 # BaseStation lines give the callsign and the position in separate messages
        for line in self.lines():
            f = line.split(",")
            if len(f) < 16 or f[0] != "MSG" or not f[4]:
                continue
            tid = f[4].strip().lower()
            a = seen.setdefault(tid, {})
            if f[10].strip():
                a["name"] = f[10].strip()
            if f[12].strip():
                a["speed_kn"] = _num(f[12])
            if f[13].strip():
                a["track"] = _num(f[13])
            lat, lon = _num(f[14]), _num(f[15])
            if lat is not None and lon is not None and abs(lat) <= 90 and abs(lon) <= 180:     # a garbled line is skipped, not the connection dropped
                alt = _num(f[11])
                extra = {k: a[k] for k in ("speed_kn", "track") if a.get(k) is not None}
                self.tell(tid, a.get("name"), lat, lon, None if alt is None else round(alt * 0.3048), None, extra)
            if len(seen) > 5000:
                seen.clear()


class AisDriver(_Feed):
    protocol, title, mark, role, hw = "ais", "Ships (AIS)", "SH", "ship", "vessel"

    @staticmethod
    def parse(conn):
        return _split(conn, "ais", ("tcp", "udp"))

    def read(self):
        if self.kind == "online":
            return self.online(openwaters_rows if self.addr == "openwaters" else ship_rows)
        if self.kind == "json":
            return self.poll_json(ship_rows)
        try:
            from pyais import decode
        except ImportError:
            raise RadioError("The AIS decoder library (pyais) is not installed on this server.")
        names, parts = {}, {}
        for line in self.lines():
            if not line.startswith(("!AIVDM", "!AIVDO", "!BSVDM")):
                continue
            f = line.split(",")
            try:                                                  # a long message comes as several sentences
                total, num, seq = int(f[1]), int(f[2]), f[3]
                if total > 1:
                    if len(parts) > 64:                   # sequence ids run 0-9: more means a stream of strays; start again
                        parts.clear()
                    got = parts.setdefault(seq, [])
                    got.append(line)
                    if len(got) > total:
                        parts.pop(seq, None)
                        continue
                    if num < total:
                        continue
                    msg = decode(*parts.pop(seq), error_if_checksum_invalid=True)
                else:
                    msg = decode(line, error_if_checksum_invalid=True)
                d = msg.asdict()
            except Exception:
                continue
            tid = str(d.get("mmsi") or "")
            if not tid:
                continue
            if d.get("shipname"):
                names[tid] = str(d["shipname"]).strip("@ ").strip() or names.get(tid)
            if d.get("destination"):             # its voyage message: where it says it is going, and when it expects to be there
                mo, day, hr, mi = (d.get(k) for k in ("month", "day", "hour", "minute"))
                eta = "%02d-%02d %02d:%02d" % (mo, day, hr, mi) if all(isinstance(x, int) for x in (mo, day, hr, mi)) and 1 <= mo <= 12 and 1 <= day <= 31 and hr < 24 and mi < 60 else None
                self.voyage(tid, ship_voyage(d["destination"], eta))
            lat, lon = d.get("lat"), d.get("lon")
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and abs(lat) <= 90 and abs(lon) <= 180:
                extra = {k: v for k, v in (("speed_kn", d.get("speed")), ("track", d.get("course")), ("heading", d.get("heading"))) if isinstance(v, (int, float)) and v < 511}
                self.tell(tid, names.get(tid), float(lat), float(lon), None, d.get("ship_type"), extra)
            elif tid in names and self.named.get(tid) != names[tid]:
                self.named[tid] = names[tid]
                self.emit("packet", {"nolog": True, "t": time.time(), "facts": [{"fact": "node", "node_id": tid, "long_name": names[tid], "short_name": names[tid][:4], "role": self.role}]})
