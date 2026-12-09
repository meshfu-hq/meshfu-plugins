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

Each aircraft or ship becomes a node with a position. They are told to the core without a packet log entry, and a
position is passed on only when it is at least 20 seconds newer and has moved, so a busy sky does not fill the disk.
"""
import json, math, socket, threading, time, urllib.request

from meshfu.drivers.base import Driver, RadioError

EVERY_S, MOVED_M, POLL_S = 20, 150, 5


def _moved(a, b):
    r = math.pi / 180
    h = math.sin((b[0] - a[0]) * r / 2) ** 2 + math.cos(a[0] * r) * math.cos(b[0] * r) * math.sin((b[1] - a[1]) * r / 2) ** 2
    return 12742017.6 * math.asin(min(1.0, math.sqrt(h)))


def aircraft_rows(doc):
    """Rows from an aircraft.json document: (id, name, lat, lon, alt_m, facts)."""
    out = []
    for a in (doc or {}).get("aircraft") or []:
        if a.get("lat") is None or a.get("lon") is None or not a.get("hex") or (a.get("seen_pos") or 0) > 60:
            continue
        alt = a.get("alt_geom", a.get("alt_baro", a.get("altitude")))
        alt_m = round(alt * 0.3048) if isinstance(alt, (int, float)) else (0 if alt == "ground" else None)
        speed, track = a.get("gs", a.get("speed")), a.get("track")
        extra = {k: v for k, v in (("speed_kn", speed), ("track", track), ("squawk", _num(a.get("squawk"))), ("climb_fpm", a.get("baro_rate", a.get("geom_rate")))) if isinstance(v, (int, float))}
        out.append((str(a["hex"]).strip().lower().lstrip("~"), (a.get("flight") or "").strip() or None, float(a["lat"]), float(a["lon"]), alt_m, a.get("t") or a.get("category"), extra, a.get("rssi")))
    return out


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def ship_rows(doc):
    """Rows from AIS-catcher's ships JSON."""
    out = []
    for s in (doc or {}).get("ships") or (doc if isinstance(doc, list) else []):
        if not isinstance(s, dict) or s.get("lat") is None or s.get("lon") is None or not s.get("mmsi"):
            continue
        if abs(s["lat"]) > 90 or abs(s["lon"]) > 180:
            continue
        extra = {k: v for k, v in (("speed_kn", s.get("speed")), ("track", s.get("cog")), ("heading", s.get("heading"))) if isinstance(v, (int, float)) and v < 511}
        out.append((str(s["mmsi"]), (s.get("shipname") or "").strip() or None, float(s["lat"]), float(s["lon"]), None, s.get("shiptype"), extra, s.get("level")))
    return out


class _Feed(Driver):
    """What ADS-B and AIS have in common: a source that is read again and again, and targets that become nodes."""
    capabilities = ("receive_only",)
    max_text = 0
    role, hw = "", ""

    def start(self):
        self.kind, self.addr = self.parse(self.conn)
        self.me = {"id": self.protocol + "-feed", "name": self.title}
        self.last, self.named, self.alive = {}, {}, True
        self.set_state("connecting")
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.alive = False
        self.set_state("disconnected")

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        raise RadioError("%s is receive-only." % self.title)

    def tell(self, tid, name, lat, lon, alt, kind, extra, level=None):
        """One sighting of one aircraft or ship."""
        now = time.time()
        facts = []
        if name and self.named.get(tid) != name or tid not in self.named:
            self.named[tid] = name
            facts.append({"fact": "node", "node_id": tid, "long_name": name or tid.upper(), "short_name": (name or tid)[:4].upper(), "hw": str(kind or self.hw)[:24], "role": self.role, "rssi": level})
        seen = self.last.get(tid)
        if not seen or (now - seen[0] >= EVERY_S and _moved(seen[1], (lat, lon)) >= MOVED_M) or now - seen[0] >= 300:
            self.last[tid] = (now, (lat, lon))
            facts.append({"fact": "node", "node_id": tid, "rssi": level})
            facts.append({"fact": "position", "node_id": tid, "lat": lat, "lon": lon, "alt": alt, "precision": 32})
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
            self.set_state("connected")
            buf = b""
            while self.alive:
                data = s.recv(4096)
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
            if f[14].strip() and f[15].strip():
                alt = _num(f[11])
                extra = {k: a[k] for k in ("speed_kn", "track") if a.get(k) is not None}
                self.tell(tid, a.get("name"), float(f[14]), float(f[15]), None if alt is None else round(alt * 0.3048), None, extra)
            if len(seen) > 5000:
                seen.clear()


class AisDriver(_Feed):
    protocol, title, mark, role, hw = "ais", "Ships (AIS)", "SH", "ship", "vessel"

    @staticmethod
    def parse(conn):
        return _split(conn, "ais", ("tcp", "udp"))

    def read(self):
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
                    parts.setdefault(seq, []).append(line)
                    if num < total:
                        continue
                    msg = decode(*parts.pop(seq))
                else:
                    msg = decode(line)
                d = msg.asdict()
            except Exception:
                continue
            tid = str(d.get("mmsi") or "")
            if not tid:
                continue
            if d.get("shipname"):
                names[tid] = str(d["shipname"]).strip("@ ").strip() or names.get(tid)
            lat, lon = d.get("lat"), d.get("lon")
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and abs(lat) <= 90 and abs(lon) <= 180:
                extra = {k: v for k, v in (("speed_kn", d.get("speed")), ("track", d.get("course")), ("heading", d.get("heading"))) if isinstance(v, (int, float)) and v < 511}
                self.tell(tid, names.get(tid), float(lat), float(lon), None, d.get("ship_type"), extra)
            elif tid in names and self.named.get(tid) != names[tid]:
                self.named[tid] = names[tid]
                self.emit("packet", {"nolog": True, "t": time.time(), "facts": [{"fact": "node", "node_id": tid, "long_name": names[tid], "short_name": names[tid][:4], "role": self.role}]})
