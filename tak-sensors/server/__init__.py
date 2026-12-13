"""Sensors to TAK: the readings MeshFu collects, shown as sensor markers on the TAK devices' maps. Uses only ctx
(interface version 2).

What mesh nodes report about themselves (battery, voltage, temperature, humidity, pressure and more) and what wireless
sensors send (weather stations, thermometers, rain gauges, heard by the Wireless sensors plugin) is kept by MeshFu as
readings. For each chosen node this plugin puts one marker at the node's position, named "<node> sensor", with the
chosen readings in its remarks: each with its unit and how long ago it was read.

The marker   Type a-n-G-E-S: neutral, ground, equipment, sensor. Neutral, because a thermometer or a relay's battery is
             neither one of the team's people nor something unknown to look into. MeshFu's own marker for a mesh node
             is a friendly unit named after the node; this one has another id, another symbol and "sensor" in its
             name, so the two can sit on the same spot and be told apart.
Where        The node's position as MeshFu gives it to this plugin: exact, or made coarser by the plugin's permission
             or by the mesh itself (the remarks then say "position approximate"). A node with no position is not
             shown, unless an administrator placed it by hand here (wireless sensors report no position).
When         Every few minutes (a setting) every marker is put again with the newest readings and a stale time a little
             longer than that. A marker is taken away when the node's readings are older than allowed, when the node
             or its radio is no longer chosen, and when showing is disabled. When the plugin itself is disabled in
             the Plugin manager, MeshFu takes its markers off the devices at once.

Nothing is shown until an administrator enables it and chooses the radios; nothing is shown while MeshFu is dark.
Nothing is fetched from anywhere and nothing is sent over a radio.
"""
import asyncio, hashlib, json, math, re, threading, time

from fastapi import Body, HTTPException

TYPE = "a-n-G-E-S"                                # neutral, ground, equipment, sensor (the CoT type list's "Gnd/Equip/Sensor")

# what each kind of reading is called and its unit as MeshFu keeps it: the same words and units as the Telemetry
# plugin (its page's NAMES and its server's UNITS; keep them the same). The order is the order on the page and in a
# marker's remarks: what a sensor measures first, then what a radio says about its own traffic.
NAMES = {"battery": "Battery", "voltage": "Voltage", "temperature": "Temperature", "relative_humidity": "Humidity", "barometric_pressure": "Pressure",
         "wind_speed": "Wind", "wind_gust": "Wind gusts", "wind_direction": "Wind direction", "rain_total": "Rain (total)", "rain_rate": "Rain rate",
         "lux": "Light", "uv_index": "UV index", "soil_moisture": "Soil moisture", "iaq": "Air quality index", "co2": "CO₂", "pm2_5": "PM2.5", "pm10": "PM10",
         "gas_resistance": "Gas resistance", "depth": "Depth", "tire_pressure": "Tire pressure", "battery_ok": "Sensor battery", "setpoint": "Set point",
         "current": "Current", "power": "Power", "uptime_seconds": "Uptime", "channel_utilization": "Channel use", "air_util_tx": "Airtime sending",
         "snr": "Signal to noise", "rssi": "Signal strength", "noise_floor": "Noise floor", "num_online_nodes": "Nodes online", "num_total_nodes": "Nodes known",
         "num_packets_rx": "Packets received", "num_packets_tx": "Packets sent", "num_packets_rx_bad": "Bad packets", "num_rx_dupe": "Duplicate packets"}
UNITS = {"battery": "%", "voltage": "V", "channel_utilization": "%", "air_util_tx": "%", "temperature": "°C", "relative_humidity": "%",
         "barometric_pressure": "hPa", "snr": "dB", "rssi": "dBm", "noise_floor": "dBm", "current": "mA", "lux": "lx", "uptime_seconds": "s",
         "gas_resistance": "MΩ", "wind_speed": "m/s", "wind_direction": "°", "wind_gust": "m/s", "rain_total": "mm", "rain_rate": "mm/h",
         "tire_pressure": "kPa", "soil_moisture": "%", "co2": "ppm", "pm2_5": "µg/m³", "pm10": "µg/m³", "depth": "cm", "power": "W", "setpoint": "°C"}
# the readings written in US units when those are chosen: (from MeshFu's unit, the unit's name, decimals)
IMPERIAL = {"temperature": (lambda v: v * 9 / 5 + 32, "°F", 1), "setpoint": (lambda v: v * 9 / 5 + 32, "°F", 1),
            "wind_speed": (lambda v: v * 2.236936, "mph", 1), "wind_gust": (lambda v: v * 2.236936, "mph", 1),
            "rain_total": (lambda v: v / 25.4, "in", 2), "rain_rate": (lambda v: v / 25.4, "in/h", 2),
            "barometric_pressure": (lambda v: v / 33.8639, "inHg", 2), "tire_pressure": (lambda v: v / 6.894757, "psi", 1), "depth": (lambda v: v / 2.54, "in", 1)}

DEFAULTS = {"on": False,                          # show anything at all
            "radios": [],                         # the radios whose nodes may be shown: none until chosen
            "which": "all",                       # all: every node with a position and readings; list: only those in "nodes"
            "nodes": [],                          # the chosen list: "<radio id>|<node id>"
            # what a sensor measures. Battery and voltage can be chosen too, but nearly every mesh node reports them, so with
            # them every positioned node would get a sensor marker beside its own
            "readings": ["temperature", "relative_humidity", "barometric_pressure"],
            "max_age_min": 120,                   # a reading older than this is left out
            "units": "",                          # metric or imperial; empty: not chosen yet, which means metric
            "low_battery": 20,                    # below this level (%) the marker says "low battery"; 0: never
            "refresh_min": 5,                     # how often every marker is put again
            "most": 200,                          # the marker limit: how many markers at once
            "places": {}}                         # positions an administrator set by hand, for nodes that have none
RANGES = {"max_age_min": (5, 7 * 1440, "Enter a reading age from 5 minutes to 7 days."), "low_battery": (0, 100, "The low battery level is 0 to 100 percent."),
          "refresh_min": (1, 60, "Markers are refreshed every 1 to 60 minutes."), "most": (1, 1000, "The marker limit is a number from 1 to 1000.")}
RADIO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
KEY = re.compile(r"^[a-z0-9_]{1,40}$")
MOST_RADIOS, MOST_NODES, MOST_READINGS, MOST_PLACES = 50, 500, 60, 200
MOST_ROWS, MOST_LATEST, MOST_LINES, REMARKS = 300, 50000, 24, 1000      # rows for the page, readings looked at for one radio, lines and length of one marker's remarks

# positions made coarser: Meshtastic's grid, the same as MeshFu's own (bits kept -> about how many meters)
GRID = [(32, 0), (19, 45), (18, 91), (17, 182), (16, 364), (15, 729), (14, 1458), (13, 2916), (12, 5832), (11, 11664), (10, 23328)]


class SensorsError(Exception):
    pass


def grants(ctx):
    """The plugin's grants as text, read from ctx.granted() alone (asking never raises, and no refusal is logged)."""
    try:
        return [str(g) for g in ctx.granted()]
    except Exception:
        return []


def granted(have, want):
    """Whether one of those grants is for a scope (metrics:read, radios:read...), whatever radio or precision it names."""
    return any(g.split("?", 1)[0].partition("@")[0] == want for g in have)


def precision_bits(text):
    """How many bits of a position a permission's precision keeps: exact 32, none 0, a size in m or km the next coarser step."""
    t = str(text or "exact").strip().lower()
    if t == "exact":
        return 32
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(m|km)", t)
    if not m:
        return 0
    meters = float(m.group(1)) * (1000 if m.group(2) == "km" else 1)
    return next((bits for bits, size in GRID[1:] if size >= meters), GRID[-1][0])


def position_bits(have, radio):
    """The bits of a node's position this plugin is given on one radio, from its grants (the narrowest one that covers
    the radio counts, as in MeshFu): 32 exact, 0 none."""
    best, best_len = None, -2
    for g in have:
        head, _, query = str(g).partition("?")
        area, _, target = head.partition("@")
        if area != "positions:read":
            continue
        if target in ("", "all"):
            n = -1
        elif radio in [t.strip() for t in target.split(",")]:
            n = len(target)
        else:
            continue
        if n > best_len:
            best, best_len = query, n
    if best is None:
        return 0
    params = dict(p.partition("=")[::2] for p in best.split("&") if p)
    return precision_bits(params.get("precision", "exact"))


def within_m(bits):
    """About how far off a position kept to that many bits may be, in meters (0 when exact)."""
    return 0 if bits >= 32 or bits <= 0 else int(round(23_600_000 / 2 ** bits))


def far(meters, units):
    if units == "imperial":
        return "%d ft" % (round(meters * 3.28084 / 10) * 10) if meters < 800 else "%s mi" % _n(meters / 1609.344)
    return "%d m" % meters if meters < 1000 else "%s km" % _n(meters / 1000)


def _n(v, digits=1):
    """A number as a person writes it: no decimals from 100 up, else up to `digits`, without zeros at the end."""
    s = "%d" % round(v) if abs(v) >= 100 and digits <= 1 else ("%.*f" % (digits, v)).rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def label(key):
    """What a kind of reading is called; a sensor's second probe (temperature_2) is the first one's name and its number."""
    if key in NAMES:
        return NAMES[key]
    m = re.fullmatch(r"(.+)_(\d)", key)
    if m and m.group(1) in NAMES:
        return "%s %s" % (NAMES[m.group(1)], m.group(2))
    return key.replace("_", " ").strip().capitalize() or key


def unit(key, units="metric"):
    """The unit a kind of reading is written in (none for those written in words or in hours and days)."""
    base = key if key in UNITS else re.sub(r"_\d$", "", key)
    if base == "uptime_seconds":
        return ""
    return IMPERIAL[base][1] if units == "imperial" and base in IMPERIAL else UNITS.get(base, "")


def reading_text(key, value, units="metric"):
    """One reading with its unit, as the Telemetry page writes it: "87 %", "21.5 °C", "70.7 °F", "OK"."""
    base = key if key in UNITS or key in NAMES else re.sub(r"_\d$", "", key)
    if base == "battery" and value > 100:
        return "external power"                   # Meshtastic reports 101 for a node on outside power
    if base == "battery_ok":                      # wireless sensors: good or low, or a level
        return "OK" if value >= 1 else "low" if value <= 0 else "%d %%" % round(value * 100)
    if base == "uptime_seconds":
        return "%d d" % round(value / 86400) if value > 172800 else "%d h" % round(value / 3600) if value >= 3600 else "%d min" % round(value / 60)
    digits, u = 1, UNITS.get(base, "")
    if units == "imperial" and base in IMPERIAL:
        convert, u, digits = IMPERIAL[base]
        value = convert(value)
    return _n(value, digits) + ("" if not u else u if u == "°" else " " + u)


def ago(seconds):
    seconds = int(seconds)
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return "%d min ago" % (seconds // 60)
    return "%d h ago" % (seconds // 3600) if seconds < 172800 else "%d d ago" % (seconds // 86400)


def clean(text, most=80):
    """A name as it can stand in a TAK event: one line, without the characters XML does not allow (names come from
    anyone on the mesh)."""
    text = "".join(ch for ch in str(text or "") if ch in "\t\n\r" or (ord(ch) >= 32 and not 0x7F <= ord(ch) <= 0x9F and not 0xD800 <= ord(ch) <= 0xDFFF and ord(ch) not in (0xFFFE, 0xFFFF)))
    return " ".join(text.split())[:most]


def stale_after(refresh_min):
    """A marker's stale time in seconds: a little longer than the refresh, so it never lapses between two."""
    every = int(refresh_min) * 60
    return every + max(60, every // 2)


def marker_id(radio, node):
    """A marker's id from its radio and node: always the same, and only letters and digits whatever the node is called."""
    return "n" + hashlib.sha256(("%s\n%s" % (radio, node)).encode("utf-8")).hexdigest()[:24]


def marker_name(name):
    """The marker's name on the TAK map: the node's name followed by "sensor" (MeshFu's own marker for a mesh node has
    the node's name alone). 60 characters at most, as a TAK name."""
    name = clean(name) or "Unnamed"
    return name[:60] if name.lower().endswith("sensor") else name[:53].rstrip() + " sensor"


def _whole(value, key):
    lo, hi, why = RANGES[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or int(value) != value or not lo <= value <= hi:
        raise SensorsError(why)
    return int(value)


def _place(value):
    """A position set by hand: {"lat", "lon"}, both numbers in range and not the empty 0, 0."""
    try:
        lat, lon = value["lat"], value["lon"]
        ok = all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in (lat, lon))
    except (TypeError, KeyError):
        ok = False
    if not ok or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        raise SensorsError("A position is a latitude from -90 to 90 and a longitude from -180 to 180.")
    return {"lat": round(float(lat), 6), "lon": round(float(lon), 6)}


def node_key(text):
    """A node as the settings name it, "<radio id>|<node id>", or None when it is not one."""
    if not isinstance(text, str) or len(text) > 170 or any(ord(ch) < 32 for ch in text):
        return None
    radio, bar, node = text.partition("|")
    return text if bar and RADIO.match(radio) and 0 < len(node) <= 100 else None


class Sensors:
    def __init__(self, ctx):
        self.ctx = ctx
        self.shown = {}                              # marker id -> {"name", "remarks", "at"}: what is on the TAK maps now
        self.note, self.at, self.due = "", 0.0, 0.0  # what the last refresh said, when it was, when the next is due
        self.tick, self.loop, self._task, self.running = 5.0, None, None, False
        self._mu = threading.RLock()                 # one refresh, or one change of settings, at a time
        self._db_mu = threading.RLock()              # the one database connection is used from routes' threads and the refresh
        with self._db_mu:
            ctx.db().execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")

    # ---- settings
    def conf(self):
        with self._db_mu:
            row = self.ctx.db().execute("SELECT value FROM kv WHERE key='conf'").fetchone()
        try:
            saved = json.loads(row[0]) if row else {}
        except ValueError:
            saved = {}
        out = json.loads(json.dumps(DEFAULTS))
        if isinstance(saved, dict):
            out.update({k: v for k, v in saved.items() if k in DEFAULTS and type(v) is type(DEFAULTS[k])})
        return out

    def _save(self, c):
        with self._db_mu:
            self.ctx.db().execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))

    def set_conf(self, body):
        """Change settings: only what the request names; everything it sends is checked first, and nothing is saved
        when any of it is refused. The markers follow at once."""
        with self._mu:
            c = self.conf()
            unknown = sorted(k for k in body if k not in DEFAULTS)
            if unknown:
                raise SensorsError("Unknown setting: %s." % ", ".join(str(k)[:40] for k in unknown[:5]))
            if "on" in body:
                if not isinstance(body["on"], bool):
                    raise SensorsError("Enabled must be true or false.")
                c["on"] = body["on"]
            if "radios" in body:
                radios = body["radios"]
                if not isinstance(radios, list) or len(radios) > MOST_RADIOS or any(not isinstance(r, str) or not RADIO.match(r) for r in radios):
                    raise SensorsError("Choose radios from the list (%d at most)." % MOST_RADIOS)
                c["radios"] = list(dict.fromkeys(radios))
            if "which" in body:
                if body["which"] not in ("all", "list"):
                    raise SensorsError("Show every node with a position and readings (all), or the selected ones (list).")
                c["which"] = body["which"]
            if "nodes" in body:
                nodes = body["nodes"]
                if not isinstance(nodes, list) or len(nodes) > MOST_NODES or any(node_key(n) is None for n in nodes):
                    raise SensorsError("Select nodes from the list (%d at most)." % MOST_NODES)
                c["nodes"] = list(dict.fromkeys(nodes))
            if "readings" in body:
                keys = body["readings"]
                if not isinstance(keys, list) or len(keys) > MOST_READINGS or any(not isinstance(k, str) or not KEY.match(k) for k in keys):
                    raise SensorsError("Choose readings from the list (%d at most)." % MOST_READINGS)
                order = list(NAMES)
                c["readings"] = sorted(dict.fromkeys(keys), key=lambda k: (order.index(k) if k in order else len(order), k))
            if "units" in body:
                if body["units"] not in ("", "metric", "imperial"):
                    raise SensorsError("Units are metric or imperial.")
                c["units"] = body["units"]
            for k in RANGES:
                if k in body:
                    c[k] = _whole(body[k], k)
            if "places" in body:                     # each named node: a position to set, or null to remove the one it has
                places = body["places"]
                if not isinstance(places, dict) or len(places) > MOST_PLACES or any(node_key(k) is None for k in places):
                    raise SensorsError("Choose a node from the list to set its position.")
                for k, v in places.items():
                    if v is None:
                        c["places"].pop(k, None)
                    else:
                        c["places"][k] = _place(v)
                if len(c["places"]) > MOST_PLACES:
                    raise SensorsError("Positions can be set by hand for %d nodes at most." % MOST_PLACES)
            self._save(c)
            self.refresh()
            return c

    # ---- reading (changes nothing)
    def labels(self, have):
        """{radio id: its name}, with radios:read; without it nothing (a radio is then called by its id)."""
        if not granted(have, "radios:read"):
            return {}
        try:
            return {r["id"]: clean(r.get("label") or r["id"], 60) or r["id"] for r in self.ctx.radios()[:200]}
        except Exception:
            return {}

    def radios(self, named, chosen=()):
        """The radios to choose from, [{"id", "label"}]: by name (labels()) with radios:read, else the ids of the radios
        nodes were heard on; and the chosen ones, so that one that is gone can still be taken out."""
        if named:
            return [{"id": r, "label": l} for r, l in named.items()] + [{"id": r, "label": r} for r in chosen if r not in named]
        ids = list(chosen)
        try:
            for n in self.ctx.nodes():
                if n.get("radio_id") and n["radio_id"] not in ids:
                    ids.append(n["radio_id"])
                    if len(ids) >= 200:
                        break
        except Exception:
            pass
        return [{"id": r, "label": r} for r in sorted(ids)]

    def survey(self, now=None, c=None):
        """Every node with readings on the chosen radios and what would become of it: {"rows", "markers", "seen",
        "notes", "bits", "have", "labels"}. A row's state is ready (it gets a marker), over (past the marker limit),
        no_position, not_chosen or old (selected or placed by hand, but without a reading young enough)."""
        now, c = now or time.time(), c or self.conf()
        units, since = c["units"] or "metric", now - c["max_age_min"] * 60
        have = grants(self.ctx)
        labels = self.labels(have)
        chosen, listed = set(c["nodes"]), c["which"] == "list"
        rows, seen, notes, bits_of = [], {}, [], {}
        for rid in c["radios"][:MOST_RADIOS]:
            bits = bits_of[rid] = position_bits(have, rid)
            try:
                latest = self.ctx.metrics_latest(rid, since)
                nodes = {n["node_id"]: n for n in self.ctx.nodes(rid)}
            except Exception as e:
                notes.append("The readings of the radio %s could not be read: %s" % (labels.get(rid, rid), str(e)[:120] or e.__class__.__name__))
                continue
            values = {}
            for m in latest[:MOST_LATEST]:
                if isinstance(m.get("value"), (int, float)) and isinstance(m.get("t"), (int, float)) and isinstance(m.get("key"), str) and m.get("node_id"):
                    values.setdefault(m["node_id"], {})[m["key"]] = (float(m["value"]), float(m["t"]))
            for nid, vals in values.items():
                for k in vals:
                    seen[k] = seen.get(k, 0) + 1
                key = rid + "|" + nid
                if any(k in vals for k in c["readings"]) or (listed and key in chosen) or key in c["places"]:
                    rows.append(self._row(rid, nid, nodes.get(nid), vals, c, chosen, labels, bits, units, now))
            # selected nodes, and nodes placed by hand, with no reading young enough: listed, so they can be found and taken out
            for key in dict.fromkeys((c["nodes"] if listed else []) + list(c["places"])):
                r, _, nid = key.partition("|")
                if r == rid and nid not in values:
                    rows.append(self._row(rid, nid, nodes.get(nid), {}, c, chosen, labels, bits, units, now))
        ready = sorted((r for r in rows if r["state"] == "ready"), key=lambda r: -r["t"])
        for r in ready[c["most"]:]:
            r["state"] = "over"
        return {"rows": rows, "markers": ready[:c["most"]], "seen": seen, "notes": notes, "bits": list(bits_of.values()) or [position_bits(have, "")],
                "have": have, "labels": labels}

    def _row(self, rid, nid, node, vals, c, chosen, labels, bits, units, now):
        node, key = node or {}, rid + "|" + nid
        name = clean(node.get("nickname") or node.get("long_name") or node.get("short_name") or nid) or clean(nid) or "Unnamed"
        readings = [{"key": k, "label": label(k), "text": reading_text(k, vals[k][0], units), "t": vals[k][1]} for k in c["readings"] if k in vals]
        # where: the node's own position as this plugin is given it, else one set by hand here
        lat, lon, position, off = node.get("lat"), node.get("lon"), None, 0
        if all(isinstance(v, (int, float)) for v in (lat, lon)) and -90 <= lat <= 90 and -180 <= lon <= 180 and not (lat == 0 and lon == 0):
            p = node.get("precision")
            off = within_m(min(bits, int(p) if isinstance(p, (int, float)) and 0 < p < 32 else 32))
            position = "approximate" if off else "exact"
        elif key in c["places"]:
            lat, lon, position = c["places"][key]["lat"], c["places"][key]["lon"], "hand"
        else:
            lat = lon = None
        # its battery: a level a mesh node reports, or what a wireless sensor says of its own (good, low, or a level)
        level, low, battery_text = None, False, ""
        if "battery" in vals:
            v = vals["battery"][0]
            battery_text = reading_text("battery", v, units)
            if v <= 100:
                level = max(0, int(round(v)))
        elif "battery_ok" in vals:
            v = vals["battery_ok"][0]
            battery_text = reading_text("battery_ok", v, units)
            if 0 < v < 1:
                level = int(round(v * 100))
            low = v <= 0
        if c["low_battery"] <= 0:
            low = False
        elif level is not None:
            low = level < c["low_battery"]
        t = max((r["t"] for r in readings), default=0)
        state = "old" if not readings else "not_chosen" if c["which"] == "list" and key not in chosen else "no_position" if lat is None else "ready"
        row = {"id": key, "radio_id": rid, "radio": labels.get(rid, rid), "node_id": nid, "name": name, "marker_id": marker_id(rid, nid), "marker": marker_name(name),
               "readings": readings, "t": t, "battery": level, "battery_text": battery_text, "low": low, "position": position, "within_m": off,
               "selected": key in chosen, "state": state, "lat": lat, "lon": lon, "alt": node.get("alt") if position == "exact" else None}
        row["remarks"] = self.remarks(row, units, now) if readings else ""
        return row

    @staticmethod
    def remarks(row, units, now):
        """What a TAK user reads on the marker: a low battery first, then each reading on a line of its own with its unit
        and how long ago it was read, then what to know about the position, where it comes from and when it was written."""
        head = []
        if row["low"]:
            head.append("Low battery: %d %%." % row["battery"] if row["battery"] is not None else "Low battery.")
        tail = []
        if row["position"] == "approximate":
            tail.append("Position approximate: within about %s." % far(row["within_m"], units))
        elif row["position"] == "hand":
            tail.append("Position set by hand.")
        tail.append("From MeshFu, radio %s. Updated %s UTC." % (str(row["radio"])[:60], time.strftime("%H:%M", time.gmtime(now))))
        lines = ["%s: %s, %s" % (r["label"], r["text"], ago(now - r["t"])) for r in row["readings"]]
        room = REMARKS - sum(len(x) + 1 for x in head + tail) - 30
        kept = []
        for line in lines:
            if len(kept) >= MOST_LINES or room - len(line) - 1 < 0:      # what a TAK app shows in one box: the rest is counted
                break
            kept.append(line)
            room -= len(line) + 1
        if len(kept) < len(lines):
            more = len(lines) - len(kept)
            kept.append("And 1 more reading." if more == 1 else "And %d more readings." % more)
        return "\n".join(head + kept + tail)[:REMARKS]

    # ---- showing
    def refresh(self, now=None):
        """Put every marker again with the newest readings, and take away those whose node is no longer shown."""
        with self._mu:
            now, c = now or time.time(), self.conf()
            every = c["refresh_min"] * 60
            self.due = time.time() + every
            dark = bool(self.ctx.dark())
            s = self.survey(now, c) if c["on"] and c["radios"] and not dark else {"markers": [], "notes": []}
            want = {m["marker_id"]: m for m in s["markers"]}
            for mid in [m for m in self.shown if m not in want]:
                try:
                    self.ctx.tak_drop(mid)
                except Exception as e:               # it ends by itself at its stale time
                    self.ctx.log.warning("a marker could not be taken away: %s", e)
                self.shown.pop(mid, None)
            stale, failed = stale_after(c["refresh_min"]), ""
            for mid, m in want.items():
                spec = {"name": m["marker"], "lat": m["lat"], "lon": m["lon"], "type": TYPE, "how": "h-e" if m["position"] == "hand" else "m-g",
                        "remarks": m["remarks"], "stale": stale}
                if m["alt"] is not None and isinstance(m["alt"], (int, float)) and -1000 <= m["alt"] <= 100000:
                    spec["alt"] = m["alt"]
                if m["battery"] is not None:
                    spec["battery"] = min(100, m["battery"])
                if m["within_m"]:
                    spec["ce"] = m["within_m"]       # how far off the position may be, as TAK writes it
                try:
                    self.ctx.tak_put(mid, **spec)
                    self.shown[mid] = {"name": m["marker"], "remarks": m["remarks"], "at": now}
                except Exception as e:
                    failed = str(e)[:160] or e.__class__.__name__
            self.at = now
            notes = list(s["notes"])
            if failed:
                notes.append("Some markers could not be shown: %s" % failed)
            self.note = " ".join(notes)
            return len(self.shown)

    def view(self, admin=False, now=None):
        """What the page shows: the settings, what there is to choose from, and every sensor with what became of it."""
        with self._mu:
            now, c = now or time.time(), self.conf()
            s = self.survey(now, c)
            dark, units = bool(self.ctx.dark()), c["units"] or "metric"
            counts = {k: 0 for k in ("shown", "no_position", "not_chosen", "over", "old", "waiting")}
            for r in s["rows"]:
                sent = self.shown.get(r["marker_id"])
                if r["state"] == "ready":
                    r["state"] = "shown" if sent else "off" if not c["on"] else "dark" if dark else "pending"
                if sent and r["state"] == "shown":
                    r["marker"], r["remarks"], r["sent"] = sent["name"], sent["remarks"], sent["at"]      # exactly what the devices were given
                counts["waiting" if r["state"] in ("off", "dark", "pending") else r["state"]] += 1
                for k in ("lat", "lon", "alt", "marker_id"):
                    r.pop(k, None)                   # the page needs no coordinates: whether the position is known is enough
            order = {"shown": 0, "pending": 1, "off": 1, "dark": 1, "no_position": 2, "over": 3, "not_chosen": 4, "old": 5}
            rows = sorted(s["rows"], key=lambda r: (order.get(r["state"], 9), -r["t"]))
            keys = list(dict.fromkeys(list(NAMES) + sorted(s["seen"]) + c["readings"]))[:150]
            bits = s["bits"]
            how = "none" if not any(bits) else "approximate" if any(0 < b < 32 for b in bits) else "exact"
            off = max((within_m(b) for b in bits), default=0)
            conf = dict(c) if admin else {k: v for k, v in c.items() if k != "places"}       # where hand-placed sensors are is for administrators
            return {"conf": conf, "units": units, "type": TYPE, "radios": self.radios(s["labels"], c["radios"]), "rows": rows[:MOST_ROWS], "more": max(0, len(rows) - MOST_ROWS), "counts": counts,
                    "kinds": [{"key": k, "label": label(k), "unit": unit(k, units), "nodes": s["seen"].get(k, 0)} for k in keys],
                    "positions": {"how": how, "within": far(off, units) if off else "", "allowed": how != "none"},
                    "names": granted(s["have"], "radios:read"), "note": self.note, "at": self.at, "dark": dark, "stale_s": stale_after(c["refresh_min"])}

    # ---- life (started by MeshFu when the plugin is on and MeshFu is not dark; stopped when it is disabled or MeshFu stops)
    def start(self):
        self.running, self.due = True, 0.0
        if self._task:
            self._task.cancel()
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def _run(self):
        while self.running:
            if time.time() >= self.due or (self.shown and self.ctx.dark()):      # when due; and at once when MeshFu goes dark
                try:
                    await asyncio.to_thread(self.refresh)
                except Exception:
                    self.due = time.time() + 60
                    self.ctx.log.exception("the sensor markers could not be refreshed")
            await asyncio.sleep(self.tick)

    def stop(self):
        self.running = False
        if self._task:
            self._task.cancel()
            self._task = None
        got = self._mu.acquire(timeout=1.0)          # not in the middle of a refresh, and never waiting long for one
        try:
            # MeshFu stopping: the devices are told now. The plugin disabled: MeshFu has taken its markers off the devices
            # already, and the plugin has no grants left to ask with
            if self.shown and granted(grants(self.ctx), "tak:write"):
                for mid in list(self.shown):
                    try:
                        self.ctx.tak_drop(mid)
                    except Exception:
                        pass
            self.shown.clear()
        finally:
            if got:
                self._mu.release()


def setup(ctx):
    viewer, operator, admin = ctx.need("viewer"), ctx.need("operator"), ctx.need("admin")
    sensors = Sensors(ctx)
    ctx.sensors = sensors                            # for tests

    def started():
        sensors.loop = asyncio.get_running_loop()
        sensors.start()
    ctx.on_start(started)
    ctx.on_stop(sensors.stop)

    @ctx.router.get("/api/tak-sensors")
    def view(who=viewer):
        """The settings, the radios and readings to choose from, and every sensor with its readings, whether it is on
        the TAK maps and what its marker says. Positions set by hand are given to administrators only."""
        return sensors.view(admin=(who or {}).get("role") == "admin")

    @ctx.router.put("/api/tak-sensors")
    def change(body: dict = Body(...), who=admin):
        """Change settings: {on, radios, which (all or list), nodes, readings, max_age_min, units (metric or imperial),
        low_battery, refresh_min, most, places ({"<radio>|<node>": {lat, lon} or null})}. What is left out stays."""
        try:
            sensors.set_conf(body)
        except SensorsError as e:
            raise HTTPException(400, str(e))
        ctx.audit("sensors to TAK: settings changed (%s)" % ", ".join(sorted(str(k) for k in body)[:12]), (who or {}).get("name"))
        return sensors.view(admin=True)

    @ctx.router.post("/api/tak-sensors/refresh")
    def refresh(who=operator):
        """Put every marker again now, with the newest readings."""
        sensors.refresh()
        return sensors.view(admin=(who or {}).get("role") == "admin")
