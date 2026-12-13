"""Open Drone ID messages (what a drone broadcasts as its Remote ID), read from their bytes; and the checking of a
report a receiver hands over already decoded. Nothing here sends anything.

Written for MeshFu from the public description of the format: ASTM F3411 (Remote ID and Tracking) and ASD-STAN prEN
4709-002 (Direct Remote Identification), as the Open Drone ID project documents their message layout and scaling in
its reference implementation (github.com/opendroneid/opendroneid-core-c, libopendroneid/opendroneid.h: the "encoded"
structures; opendroneid.c: the scaling of direction, speed, altitude and time). None of that project's code is used.
It could not be tried on a real drone or receiver: the tests build messages from the same description.

One message is 25 bytes. Byte 0 holds the message type (high four bits) and the protocol version (low four bits).
Numbers of more than one byte are little-endian.

  0  Basic ID        1: ID type (high 4 bits) and UA type (low 4); 2-21: the ID, padded with zero bytes
  1  Location        1: status (high 4), height type (bit 2), direction segment (bit 1), speed multiplier (bit 0)
                     2: direction (degrees; add 180 when the segment bit is set; 361 means not known)
                     3: horizontal speed (0.25 m/s steps; with the multiplier 0.75 m/s steps plus 63.75; 255 not known)
                     4: vertical speed (signed, 0.5 m/s steps; 63 not known)
                     5-8 latitude, 9-12 longitude (signed, 1e-7 degrees; both 0 means not known)
                     13-14 pressure altitude, 15-16 geodetic altitude (WGS84), 17-18 height above the takeoff point or
                     the ground (each: 0.5 m steps, minus 1000 m; minus 1000 means not known)
                     19: vertical (high 4) and horizontal (low 4) accuracy; 20: barometer (high 4) and speed (low 4)
                     21-22: time, tenths of a second after the full hour (0xFFFF not known); 23: time accuracy (low 4)
  2  Authentication  1: type (high 4) and page (low 4); page 0: 2 last page, 3 length, 4-7 time, 8-24 data; other
                     pages: 2-24 data. MeshFu notes that one was heard and checks nothing: it has no keys to check with.
  3  Self-ID         1: kind of text (0 free text, 1 emergency, 2 extended status); 2-24: the text
  4  System          1: classification (bits 2-4) and the kind of operator location (bits 0-1: 0 the takeoff point,
                     1 the operator's live position, 2 a fixed position)
                     2-5 operator latitude, 6-9 operator longitude; 10-11 area count; 12 area radius (10 m steps);
                     13-14 area ceiling, 15-16 area floor; 17: EU category (high 4) and class (low 4);
                     18-19 operator geodetic altitude; 20-23 time (seconds since 2019-01-01 00:00 UTC)
  5  Operator ID     1: kind of operator ID; 2-21: the ID
  15 Message pack    1: the size of one message (25); 2: how many (1 to 9; the first edition allowed 10); then the messages

What a receiver may hand over (decode() takes these, as bytes):
  one message                     25 bytes
  one message pack                3 + 25 x n bytes
  either of them after the two bytes a Bluetooth advertisement or a Wi-Fi frame puts in front (0x0D, the application
  code of Open Drone ID, and a message counter)
Anything else is refused.
"""
import math, struct, uuid

SIZE, ID_SIZE, TEXT_SIZE, PACK_MOST, APP_CODE = 25, 20, 23, 10, 0x0D
EPOCH_2019 = 1546300800                              # 2019-01-01 00:00:00 UTC, where the 32-bit times start
BASIC_ID, LOCATION, AUTH, SELF_ID, SYSTEM, OPERATOR_ID, PACK = 0, 1, 2, 3, 4, 5, 15
KINDS = {BASIC_ID: "basic_id", LOCATION: "location", AUTH: "auth", SELF_ID: "self_id", SYSTEM: "system", OPERATOR_ID: "operator_id"}
ID_TYPES = {0: "", 1: "serial number", 2: "registration ID", 3: "UTM ID", 4: "session ID"}
UA_TYPES = ["not declared", "airplane", "helicopter or multirotor", "gyroplane", "hybrid lift (VTOL)", "ornithopter", "glider", "kite", "free balloon",
            "captive balloon", "airship", "free fall or parachute", "rocket", "tethered powered aircraft", "ground obstacle", "other"]
STATUS = {0: "not declared", 1: "on the ground", 2: "airborne", 3: "emergency", 4: "Remote ID system failure"}
H_ACC = [None, 18520.0, 7408.0, 3704.0, 1852.0, 926.0, 555.6, 185.2, 92.6, 30.0, 10.0, 3.0, 1.0]      # meters; index 0: not known
V_ACC = [None, 150.0, 45.0, 25.0, 10.0, 3.0, 1.0]
S_ACC = [None, 10.0, 3.0, 1.0, 0.3]
ID_ORDER = {1: 0, 2: 1, 3: 2, 4: 3}                  # the ID to call a drone by when it sends several: serial number first
PLACES = ("live", "fixed")
# every field of a decoded report, and what it must be: (kind, least, most); see report()
FIELDS = {"id": ("text", 1, 40), "id_type": ("whole", 0, 4), "ua_type": ("whole", 0, 15), "status": ("whole", 0, 4),
          "lat": ("number", -90, 90), "lon": ("number", -180, 180), "alt": ("number", -1000, 40000), "alt_baro": ("number", -1000, 40000),
          "height": ("number", -1000, 40000), "height_ref": ("word", ("takeoff", "ground"), None), "course": ("number", 0, 360),
          "speed": ("number", 0, 254.25), "climb": ("number", -62, 62), "accuracy": ("number", 0, 20000),
          "operator_id": ("text", 1, 40), "operator_lat": ("number", -90, 90), "operator_lon": ("number", -180, 180),
          "operator_alt": ("number", -1000, 40000), "operator_place": ("word", PLACES, None),
          "takeoff_lat": ("number", -90, 90), "takeoff_lon": ("number", -180, 180), "takeoff_alt": ("number", -1000, 40000),
          "description": ("text", 1, 60), "auth": ("flag", None, None)}
PAIRS = (("lat", "lon"), ("operator_lat", "operator_lon"), ("takeoff_lat", "takeoff_lon"))


class OdidError(ValueError):
    pass


def text(raw):
    """The text in a field: up to the first zero byte, printable ASCII only, without spaces at the ends."""
    raw = bytes(raw).split(b"\0", 1)[0]
    return "".join(chr(b) for b in raw if 32 <= b < 127).strip()


def _altitude(v):
    return None if v == 0 else v * 0.5 - 1000.0      # 0 is minus 1000 m: not known


def _place(lat, lon):
    """A position from two signed 1e-7 degree numbers, or (None, None) when it is not known (0, 0) or impossible."""
    if (lat == 0 and lon == 0) or abs(lat) > 900000000 or abs(lon) > 1800000000:
        return None, None
    return lat / 1e7, lon / 1e7


def _pick(table, i):
    return table[i] if i < len(table) else None


def split(raw):
    """The 25-byte messages in what a receiver handed over (see the top of this file); refused when it is anything else."""
    raw = bytes(raw)
    n = len(raw)
    if n == SIZE:
        if raw[0] >> 4 == PACK:
            raise OdidError("A message pack is longer than one message.")
        return [raw]
    if n >= 3 + SIZE and (n - 3) % SIZE == 0 and raw[0] >> 4 == PACK:
        count = raw[2]
        if raw[1] != SIZE or not 1 <= count <= PACK_MOST or n != 3 + SIZE * count:
            raise OdidError("The message pack's header does not match its length: %d bytes for %d messages of %d bytes." % (n, count, raw[1]))
        out = [raw[3 + i * SIZE:3 + (i + 1) * SIZE] for i in range(count)]
        if any(m[0] >> 4 == PACK for m in out):
            raise OdidError("A message pack cannot hold another pack.")
        return out
    if n > 2 and raw[0] == APP_CODE and (n - 2 == SIZE or (n - 2 >= 3 + SIZE and (n - 5) % SIZE == 0)):
        return split(raw[2:])                        # after the application code and the counter of an advertisement
    raise OdidError("That is not an Open Drone ID message (25 bytes) or message pack (3 + 25 for each message): %d bytes." % n)


def decode_message(m):
    """One 25-byte message in plain values: {"kind", "version", ...}. A kind this file does not know is refused."""
    m = bytes(m)
    if len(m) != SIZE:
        raise OdidError("A message is 25 bytes.")
    kind, version = m[0] >> 4, m[0] & 15
    if kind not in KINDS:
        raise OdidError("Message type %d is not one of Open Drone ID's." % kind)
    out = {"kind": KINDS[kind], "version": version}
    if kind == BASIC_ID:
        id_type, ua_type = m[1] >> 4, m[1] & 15
        body = m[2:2 + ID_SIZE]
        if id_type == 3:                             # a UUID in 16 bytes
            ident = str(uuid.UUID(bytes=body[:16])) if any(body[:16]) else ""
        elif id_type == 4:                           # the first byte says which kind of session ID; the rest is not text
            ident = body.rstrip(b"\0").hex().upper()
        else:
            ident = text(body)
        out.update(id_type=id_type, ua_type=ua_type, id=ident)
    elif kind == LOCATION:
        b = m[1]
        direction = m[2] + (180 if b & 2 else 0)
        speed = m[3] * 0.75 + 63.75 if b & 1 else m[3] * 0.25
        climb = struct.unpack_from("<b", m, 4)[0] * 0.5
        lat, lon = _place(*struct.unpack_from("<ii", m, 5))
        baro, geo, height = struct.unpack_from("<HHH", m, 13)
        stamp = struct.unpack_from("<H", m, 21)[0]
        out.update(status=b >> 4, height_ref="ground" if b & 4 else "takeoff",
                   course=None if direction > 360 else float(direction % 360), speed=None if speed > 254.25 else speed,
                   climb=None if abs(climb) > 62 else climb, lat=lat, lon=lon, alt_baro=_altitude(baro), alt=_altitude(geo), height=_altitude(height),
                   accuracy=_pick(H_ACC, m[19] & 15), alt_accuracy=_pick(V_ACC, m[19] >> 4), baro_accuracy=_pick(V_ACC, m[20] >> 4),
                   speed_accuracy=_pick(S_ACC, m[20] & 15), time_in_hour=None if stamp > 36000 else stamp / 10.0,
                   time_accuracy=(m[23] & 15) / 10.0 or None)
    elif kind == AUTH:
        page = m[1] & 15
        out.update(auth_type=m[1] >> 4, page=page)
        if page == 0:
            out.update(last_page=m[2], length=m[3], time=struct.unpack_from("<I", m, 4)[0] + EPOCH_2019)
    elif kind == SELF_ID:
        out.update(text_kind=m[1], description=text(m[2:2 + TEXT_SIZE]))
    elif kind == SYSTEM:
        lat, lon = _place(*struct.unpack_from("<ii", m, 2))
        count, = struct.unpack_from("<H", m, 10)
        ceiling, floor = struct.unpack_from("<HH", m, 13)
        alt, = struct.unpack_from("<H", m, 18)
        stamp, = struct.unpack_from("<I", m, 20)
        out.update(operator_location=m[1] & 3, classification=(m[1] >> 2) & 7, operator_lat=lat, operator_lon=lon, area_count=count, area_radius=m[12] * 10,
                   area_ceiling=_altitude(ceiling), area_floor=_altitude(floor), category_eu=m[17] >> 4, class_eu=m[17] & 15,
                   operator_alt=_altitude(alt), time=stamp + EPOCH_2019 if stamp else None)
    else:                                            # OPERATOR_ID
        out.update(operator_id_type=m[1], operator_id=text(m[2:2 + ID_SIZE]))
    return out


def decode(raw):
    """Every message in what a receiver handed over, in plain values (see decode_message)."""
    return [decode_message(m) for m in split(raw)]


def sighting(messages):
    """The messages of one drone (one message, or those of one pack) as one report in the form report() checks: only
    what they say, nothing made up. The operator's location is the operator's or the takeoff point, as the drone says."""
    out, best = {}, None
    for m in messages:
        k = m["kind"]
        if k == "basic_id":
            if m["id"] and m["id_type"] in ID_ORDER and (best is None or ID_ORDER[m["id_type"]] < best):
                best = ID_ORDER[m["id_type"]]
                out.update(id=m["id"], id_type=m["id_type"])
            if m["ua_type"] or "ua_type" not in out:
                out["ua_type"] = m["ua_type"]
        elif k == "location":
            out["status"] = m["status"] if m["status"] in STATUS else 0
            for key in ("lat", "lon", "alt", "alt_baro", "height", "course", "speed", "climb", "accuracy"):
                if m.get(key) is not None:
                    out[key] = m[key]
            if m.get("height") is not None:
                out["height_ref"] = m["height_ref"]
        elif k == "auth":
            out["auth"] = True
        elif k == "self_id":
            if m["description"]:
                out["description"] = m["description"]
        elif k == "system":
            if m["operator_lat"] is not None:
                lead = "takeoff" if m["operator_location"] == 0 else "operator"
                out[lead + "_lat"], out[lead + "_lon"] = m["operator_lat"], m["operator_lon"]
                if m["operator_alt"] is not None:
                    out[lead + "_alt"] = m["operator_alt"]
                if lead == "operator" and m["operator_location"] in (1, 2):
                    out["operator_place"] = PLACES[m["operator_location"] - 1]
        elif k == "operator_id":
            if m["operator_id"]:
                out["operator_id"] = m["operator_id"]
    return report(out)


def clean(value, most):
    """Text from outside as it can stand in a list and in a TAK event: one line, no control characters."""
    value = "".join(ch for ch in str(value) if ord(ch) >= 32 and not 0x7F <= ord(ch) <= 0x9F and not 0xD800 <= ord(ch) <= 0xDFFF and ord(ch) not in (0xFFFE, 0xFFFF))
    return " ".join(value.split())[:most]


def report(fields):
    """A decoded report, checked: {id, id_type, ua_type, status, lat, lon, alt, alt_baro, height, height_ref, course,
    speed, climb, accuracy, operator_id, operator_lat, operator_lon, operator_alt, operator_place, takeoff_lat,
    takeoff_lon, takeoff_alt, description, auth}, each optional. Meters, meters per second, degrees; alt is above the
    WGS84 ellipsoid. A field that is not known is left out or null. A field this list does not have, a value of the
    wrong kind or out of range is refused, so that a mistake in a receiver's adapter is seen at once."""
    if not isinstance(fields, dict):
        raise OdidError("A report is an object of fields.")
    unknown = sorted(str(k)[:40] for k in fields if k not in FIELDS)
    if unknown:
        raise OdidError("Unknown field in a report: %s." % ", ".join(unknown[:5]))
    out = {}
    for key, value in fields.items():
        if value is None:
            continue
        kind, lo, hi = FIELDS[key]
        if kind == "text":
            if not isinstance(value, str) or len(value) > 200:
                raise OdidError("%s must be text." % key)
            value = clean(value, hi)
            if not value:
                continue
        elif kind == "flag":
            if not isinstance(value, bool):
                raise OdidError("%s must be true or false." % key)
            if not value:
                continue
        elif kind == "word":
            if value not in lo:
                raise OdidError("%s must be one of: %s." % (key, ", ".join(lo)))
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or (kind == "whole" and int(value) != value):
                raise OdidError(("%s must be a whole number." if kind == "whole" else "%s must be a number.") % key)
            if not lo <= value <= hi:
                raise OdidError("%s must be from %s to %s." % (key, lo, hi))
            value = int(value) if kind == "whole" else float(value)
        out[key] = value
    for a, b in PAIRS:                               # a position is both numbers, and not the empty 0, 0
        if (a in out) != (b in out):
            raise OdidError("%s and %s must be given together." % (a, b))
        if a in out and out[a] == 0 and out[b] == 0:
            del out[a], out[b]
    if out.get("course") == 360:
        out["course"] = 0.0
    if "id" in out and "id_type" not in out:
        out["id_type"] = 0
    return out
