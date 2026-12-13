"""What a track is to a TAK device: its type, its units and its words. Plain functions: nothing of MeshFu is used here.

Types are the ones TAK apps draw from (MIL-STD-2525 as Cursor on Target writes it). Everything that is not one of
the group's own people is neutral ("a-n-..."): never friendly, never hostile. Only a tracker an administrator marked
as "ours" is friendly. A more exact type is given only where what the source says clearly maps to one.

A track is a dict: id, source, name, type, kind (the word the page shows), lat, lon, alt (meters), course (degrees
from true north), speed (meters a second), heard (seconds since 1970), km (from this server, when known), origin
(the radio's label or the feed's name), lead (the sentences that describe it) and tail (where the data came from).
"""
import hashlib, json, math, re, time

FEET, KNOT = 0.3048, 0.514444                # meters in a foot; meters a second in a knot
OURS, NEUTRAL_UNIT, NEUTRAL_GROUND = "a-f-G-U-C", "a-n-G-U-C", "a-n-G"
FIXED_WING, ROTARY_WING = "a-n-A-C-F", "a-n-A-C-H"
SHIP = "a-n-S-X-M"

# ADS-B's emitter category for a rotorcraft. The Aircraft and ships plugin keeps the aircraft's type designator in
# place of the category when the decoder knows it, so the common helicopter designators (ICAO Doc 8643) are read too.
ROTARY_CATEGORY = "A7"
ROTARY_TYPES = frozenset("""A109 A119 A139 A149 A169 A189 AS32 AS50 AS55 AS65 B06 B212 B222 B230 B407 B412 B429 B430 B505 BK17
    EC20 EC25 EC30 EC35 EC45 EC55 EC75 EH10 EN28 EN48 EXPL G2CA H47 H53 H60 H64 H269 H500 KMAX LYNX MD52 MD60 NH90 R22 R44 R66
    S61 S64 S76 S92 UH1""".split())

# AIS ship types that map clearly to a sea type: (codes, words in a type's name, CoT type, the word for it)
SHIP_TYPES = (
    ((30,), ("fishing",), "a-n-S-X-F", "Fishing vessel"),
    ((31, 32), ("towing",), "a-n-S-X-M-T-O", "Towing vessel"),
    ((35,), ("military",), "a-n-S", "Military vessel"),          # not a merchant ship: neutral sea surface, nothing more claimed
    ((36, 37), ("sailing", "pleasure"), "a-n-S-X-R", "Pleasure craft"),
    ((52,), ("tug",), "a-n-S-X-M-T-U", "Tug"),
    ((55,), ("lawenforcement", "law enforcement"), "a-n-S-X-L", "Law enforcement vessel"),
    (tuple(range(60, 70)), ("passenger",), "a-n-S-X-M-P", "Passenger ship"),
    (tuple(range(70, 80)), ("cargo",), "a-n-S-X-M-C", "Cargo ship"),
    (tuple(range(80, 90)), ("tanker",), "a-n-S-X-M-O", "Tanker"),
)
PLAIN_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def km_between(a, b):
    """Kilometers between two (lat, lon) points, along the earth's surface."""
    r = math.pi / 180
    h = math.sin((b[0] - a[0]) * r / 2) ** 2 + math.cos(a[0] * r) * math.cos(b[0] * r) * math.sin((b[1] - a[1]) * r / 2) ** 2
    return 12742.0176 * math.asin(min(1.0, math.sqrt(h)))


def thing_id(lead, text):
    """An id a TAK thing may have (letters, digits, dots, dashes, underscores), the same every time for the same text."""
    text = str(text)
    if PLAIN_ID.match(text):
        return "%s.%s" % (lead, text)
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_")[:28]
    return "%s.%s.%s" % (lead, clean or "x", hashlib.sha1(text.encode("utf-8")).hexdigest()[:10])


def nearest(track):
    """The order tracks are kept in when there are too many: nearest first; without a distance, newest first, after the rest."""
    return (track.get("km") is None, track.get("km") or 0.0, -(track.get("heard") or 0.0))


def number(v, lo, hi):
    """v as a number within lo..hi, else None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not lo <= v <= hi:
        return None
    return float(v)


# ---- words
def ago(seconds):
    s = max(0, int(seconds))
    if s < 90:
        return "%d s ago" % s
    if s < 5400:
        return "%d min ago" % round(s / 60)
    if s < 129600:
        return "%d h ago" % round(s / 3600)
    return "%d d ago" % round(s / 86400)


def clock(t):
    return time.strftime("%H:%M UTC", time.gmtime(t))


def feet(meters, step=1):
    return "{:,} ft".format(int(round(meters / FEET / step) * step))


def knots(mps):
    kn = mps / KNOT
    return "%d kn" % round(kn) if kn >= 20 else "%.1f kn" % kn


def _moving(n, unit=knots):
    """A sentence for speed and course, from what is known of them."""
    speed, course = number(n.get("speed"), 0, 2000), number(n.get("course"), 0, 360)
    parts = (["Speed %s" % unit(speed)] if speed is not None else []) + (["course %d°" % (round(course) % 360)] if course is not None else [])
    if not parts:
        return ""
    words = ", ".join(parts)
    return words[0].upper() + words[1:] + (" (worked out from its last two positions)." if n.get("motion") == "worked out" else ".")


def _voyage(n):
    v = n.get("voyage")
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            v = None
    return v if isinstance(v, dict) else {}


def _place(v, end):
    code = str(v.get(end) or "").strip()[:40]
    where = str(v.get(end + "_place") or v.get(end + "_name") or "").strip()[:60]
    return "%s (%s)" % (code, where) if code and where else code


def remarks(track, now):
    """The remarks a TAK app shows for a track, in plain words, as things stand at `now`."""
    heard = "%s %s, at %s." % (track.get("heard_as") or "Heard", ago(now - track["heard"]), clock(track["heard"]))
    return " ".join([s for s in track["lead"] if s] + [heard, track["tail"]])[:1000]


def _name(n):
    return " ".join(str(n.get("nickname") or n.get("long_name") or n.get("short_name") or n.get("node_id") or "").split())[:60]


# ---- one track from one node, or from one point of a feed
def air_type(hw):
    """(type, word) for an aircraft, from its category or type designator."""
    hw = str(hw or "").strip().upper()
    if hw == ROTARY_CATEGORY or hw in ROTARY_TYPES:
        return ROTARY_WING, "Helicopter"
    return FIXED_WING, "Aircraft"


def ship_type(hw):
    """(type, word) for a ship, from its AIS ship type: a number, or the type's name."""
    text = str(hw or "").strip().lower().replace("shiptype.", "").replace("_", "")
    code = int(text) if text.isdigit() and len(text) <= 3 else None
    for codes, names, kind, word in SHIP_TYPES:
        if (code is not None and code in codes) or (code is None and any(text.startswith(x) for x in names)):
            return kind, word
    return SHIP, "Ship"


def aircraft(n, radio):
    kind, word = air_type(n.get("hw"))
    hexid, name = str(n.get("node_id") or ""), _name(n)
    flight = name if name.lower() != hexid.lower() else ""
    hw = str(n.get("hw") or "").strip()
    designator = hw.upper() if re.fullmatch(r"[A-Za-z0-9]{3,4}", hw) and hw.lower() != "aircraft" else ""
    first = ("%s %s, ICAO address %s" % (word, flight, hexid.upper()) if flight else "%s with ICAO address %s, which sends no flight number" % (word, hexid.upper()))
    alt = number(n.get("alt"), -1000, 100000)
    v = _voyage(n)
    route = ""
    if v.get("to"):
        route = ("Route for this call sign: %s to %s; looked up, not reported by the aircraft." % (_place(v, "from") or "not known", _place(v, "to"))
                 if v.get("source") != "reported" else "Reported destination: %s." % _place(v, "to"))
    return {"id": thing_id("ac", hexid), "source": "aircraft", "name": name or hexid.upper(), "type": kind, "kind": word, "alt": alt,
            "course": number(n.get("course"), 0, 360), "speed": number(n.get("speed"), 0, 2000),
            "lead": [first + (", type %s." % designator if designator else "."),
                     "" if alt is None else "On the ground." if alt == 0 else "Altitude %s." % feet(alt, 25), _moving(n), route],
            "tail": "Source: ADS-B radio \"%s\" on MeshFu." % radio, "origin": radio}


def ship(n, radio):
    kind, word = ship_type(n.get("hw"))
    mmsi, name = str(n.get("node_id") or ""), _name(n)
    v = _voyage(n)
    going = ""
    if v.get("to"):
        going = "Reported destination: %s%s." % (str(v["to"])[:40], " (expected %s UTC, month-day hour:minute)" % str(v["eta"])[:20] if v.get("eta") else "")
    return {"id": thing_id("sh", mmsi), "source": "ships", "name": name or mmsi, "type": kind, "kind": word, "alt": None,
            "course": number(n.get("course"), 0, 360), "speed": number(n.get("speed"), 0, 2000),
            "lead": ["%s %s, MMSI %s." % (word, name, mmsi) if name and name != mmsi else "%s with MMSI %s, which has sent no name." % (word, mmsi), _moving(n), going],
            "tail": "Source: AIS radio \"%s\" on MeshFu." % radio, "origin": radio}


def aprs(n, radio):
    role, name = str(n.get("role") or ""), _name(n)
    thing = role.startswith("APRS object")
    alt = number(n.get("alt"), -1000, 100000)
    first = "APRS object %s, reported by %s." % (name, role[len("APRS object from "):][:12] or "a station") if thing else "APRS station %s." % name
    return {"id": thing_id("ap", n.get("node_id")), "source": "aprs", "name": name, "type": NEUTRAL_GROUND if thing else NEUTRAL_UNIT,
            "kind": "APRS object" if thing else "APRS station", "alt": alt, "course": None, "speed": None, "heard_as": "Position heard",
            "lead": [first, "" if alt is None else "Elevation %d m (%s)." % (round(alt), feet(alt))],
            "tail": "Source: APRS radio \"%s\" on MeshFu." % radio, "origin": radio}


def tracker(p, feed, fetched=None):
    """A track from one point of a tracker feed. `feed`: its id, its name and whether its trackers are ours."""
    ours = bool(feed.get("ours"))
    alt = number(p.get("alt"), -1000, 100000)
    kmh = lambda mps: "%.1f km/h" % (mps * 3.6)
    return {"id": thing_id("tr%d" % int(feed["id"]), p["name"]), "source": "trackers", "name": p["name"], "type": OURS if ours else NEUTRAL_UNIT,
            "kind": "Tracker (ours)" if ours else "Tracker", "alt": alt, "course": number(p.get("course"), 0, 360), "speed": number(p.get("speed"), 0, 2000),
            "heard_as": "Position reported", "heard": p["t"], "lat": p["lat"], "lon": p["lon"],
            "lead": ["Tracker %s%s." % (p["name"], ", one of ours" if ours else ""), "" if alt is None else "Elevation %d m (%s)." % (round(alt), feet(alt)),
                     _moving(p, kmh), "The feed reports this device in emergency (SOS) mode." if p.get("emergency") else ""],
            "tail": "Source: tracker feed \"%s\"%s." % (feed["name"], ", fetched by MeshFu at %s" % clock(fetched) if fetched else ""), "origin": feed["name"]}
