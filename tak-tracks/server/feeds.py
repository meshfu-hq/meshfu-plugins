"""Tracker feeds: points with names and times, read from KML or GeoJSON. Plain functions: nothing is fetched here and
nothing of MeshFu is used.

A feed is what a tracking service hands its owner to share: the share feed of a satellite messenger, for example.
KML    every Placemark with a Point: its name (or the "Map Display Name" or "Name" of its extended data), the time in
       TimeStamp/when (or the extended data's "Time UTC"), the Point's longitude, latitude and, when the altitude mode
       is absolute, its altitude in meters. Extended data named Elevation, Velocity and Course are read when they
       carry their unit ("120.39 m from MSL", "1.0 km/h", "292.50° True"); a point marked as having no valid GPS fix
       is left out. Lines and areas are skipped.
GeoJSON every Feature with a Point geometry: properties.name (or title, callsign, label), properties.time (or
       timestamp, datetime, dateTime, when, t) as ISO 8601 text or as seconds or milliseconds since 1970, and the
       position's longitude, latitude and optional height in meters (RFC 7946). A property course, heading or bearing
       is read as degrees; speeds are not read, since nothing says their unit.
The newest point of each name is kept. A point without a name, without a readable time, with a time in the future or
with a position that cannot be is left out and counted. Sizes are bounded: the document, the points looked at, the
names kept.
"""
import calendar, datetime, json, re, urllib.parse
import xml.etree.ElementTree as ET

MOST_BYTES = 2 * 1024 * 1024       # the largest document read
MOST_POINTS = 5000                 # points looked at in one document
MOST_NAMES = 200                   # names kept from one feed
MOST_ADDRESS = 1000
AHEAD_S = 600                      # a time this far in the future is a mistake, not a position
ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[Tt ](\d{2}):(\d{2})(?::(\d{2})(?:[.,]\d{1,9})?)?\s*([Zz]|[+-]\d{2}(?::?\d{2})?)?$")
US = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4}) (\d{1,2}):(\d{2}):(\d{2}) ([AaPp])[Mm]$")
NUMBER = r"(-?\d+(?:\.\d+)?)"
SPEEDS = (("km/h", 1 / 3.6), ("kph", 1 / 3.6), ("mph", 0.44704), ("knots", 0.514444), ("kn", 0.514444), ("kt", 0.514444), ("m/s", 1.0))
NAME_KEYS, TIME_KEYS, COURSE_KEYS = ("name", "title", "callsign", "label"), ("time", "timestamp", "datetime", "dateTime", "when", "t"), ("course", "heading", "bearing")


class FeedError(ValueError):
    pass


def check_address(url):
    """A feed's address as it will be fetched, or FeedError: https only, a host name, nothing signed in with."""
    url = str(url or "").strip()
    if not url or len(url) > MOST_ADDRESS or any(c.isspace() or ord(c) < 32 for c in url):
        raise FeedError("Give the feed's address: https://… without spaces, up to %d characters." % MOST_ADDRESS)
    try:
        u = urllib.parse.urlsplit(url)
        host, _port = u.hostname, u.port
    except ValueError:
        raise FeedError("That is not an address.")
    if u.scheme.lower() != "https":
        raise FeedError("Only https addresses are fetched.")
    if not host or u.username is not None or u.password is not None:
        raise FeedError("The address must name its host and may not carry a user name or password.")
    return url


def host_of(url):
    return (urllib.parse.urlsplit(str(url)).hostname or "").lower()


def read_time(value, utc_us=False):
    """Seconds since 1970 from ISO 8601 text with a date and a time (no zone means UTC), from a number of seconds or
    milliseconds, or (utc_us) from "5/2/2020 6:01:30 AM" in UTC. None when it is none of these."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if 1e11 < v < 1e14:
            v /= 1000.0
        return v if 1e8 < v < 1e10 else None
    text = str(value or "").strip()
    try:
        m = ISO.match(text)
        if m:
            y, mo, d, h, mi = (int(m.group(i)) for i in range(1, 6))
            s = int(m.group(6) or 0)
            datetime.datetime(y, mo, d, h, mi, min(s, 59))                    # raises for a date that cannot be
            t = calendar.timegm((y, mo, d, h, mi, s))
            zone = m.group(7)
            if zone and zone not in "Zz":
                digits = zone[1:].replace(":", "")
                t -= (1 if zone[0] == "+" else -1) * (int(digits[:2]) * 3600 + int(digits[2:4] or 0) * 60)
            return float(t)
        m = US.match(text) if utc_us else None
        if m:
            mo, d, y, h, mi, s = (int(m.group(i)) for i in range(1, 7))
            if not 1 <= h <= 12:
                return None
            h = h % 12 + (12 if m.group(7) in "Pp" else 0)
            datetime.datetime(y, mo, d, h, mi, s)
            return float(calendar.timegm((y, mo, d, h, mi, s)))
    except (ValueError, OverflowError):
        return None
    return None


def _unit_value(text, units):
    """"1.0 km/h" with units (("km/h", factor), ...) -> the number times its unit's factor, or None."""
    m = re.match(r"^\s*" + NUMBER + r"\s*(.*)$", str(text or ""))
    if not m:
        return None
    rest = m.group(2).strip().lower()
    for unit, factor in units:
        if rest == unit or rest.startswith(unit + " "):
            return float(m.group(1)) * factor
    return None


def _position(lon, lat):
    try:
        lon, lat = float(lon), float(lat)
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0) or lat != lat or lon != lon:
        return None
    return lat, lon


def _local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _kml_points(body):
    head = body[:4096].lower()
    if b"<!doctype" in body.lower() or b"<!entity" in body.lower():
        raise FeedError("The feed is not plain KML (it declares a document type).")
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise FeedError("The feed is not readable KML." if b"<kml" in head else "The feed is neither KML nor GeoJSON.")
    if _local(root.tag) != "kml" and not any(_local(e.tag) == "Placemark" for e in root.iter()):
        raise FeedError("The feed is XML, but not KML.")
    seen = 0
    for pm in root.iter():
        if _local(pm.tag) != "Placemark":
            continue
        point = next((e for e in pm.iter() if _local(e.tag) == "Point"), None)
        if point is None:
            continue                                   # a line or an area
        seen += 1
        if seen > MOST_POINTS:
            return
        name = when = coords = mode = None
        data, own = {}, list(pm)
        for e in pm.iter():
            tag = _local(e.tag)
            if tag == "name" and name is None and e in own:
                name = e.text
            elif tag == "when" and when is None:
                when = e.text
            elif tag == "Data" and e.get("name") and len(data) < 64:
                value = next((x.text for x in e if _local(x.tag) == "value"), None)
                data[str(e.get("name")).strip().lower()] = (value or "").strip()
        for e in point:
            if _local(e.tag) == "coordinates":
                coords = (e.text or "").strip()
            elif _local(e.tag) == "altitudeMode":
                mode = (e.text or "").strip()
        parts = (coords or "").split()[0].split(",") if coords else []
        t = read_time(when) if when else None
        if t is None:
            t = read_time(data.get("time utc"), utc_us=True) or read_time(data.get("timestamp")) or read_time(data.get("time"))
        alt = None
        if mode == "absolute" and len(parts) > 2:
            try:
                alt = float(parts[2])
            except ValueError:
                alt = None
        if alt is None:
            alt = _unit_value(data.get("elevation") or data.get("altitude"), (("m", 1.0),))
        course = _unit_value(data.get("course"), (("° true", 1.0), ("°", 1.0), ("deg", 1.0), ("degrees", 1.0)))
        yield {"name": name or data.get("map display name") or data.get("name"), "t": t, "pos": _position(*parts[:2]) if len(parts) >= 2 else None, "alt": alt,
               "course": course, "speed": _unit_value(data.get("velocity") or data.get("speed"), SPEEDS),
               "valid": data.get("valid gps fix", "true").lower() != "false", "emergency": data.get("in emergency", "").lower() == "true"}


def _geojson_points(body):
    try:
        doc = json.loads(body.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise FeedError("The feed is neither KML nor GeoJSON.")
    if isinstance(doc, dict) and doc.get("type") == "FeatureCollection" and isinstance(doc.get("features"), list):
        features = doc["features"]
    elif isinstance(doc, dict) and doc.get("type") == "Feature":
        features = [doc]
    elif isinstance(doc, list):
        features = doc
    else:
        raise FeedError("The feed is JSON, but not GeoJSON features.")
    seen = 0
    for f in features:
        g = f.get("geometry") if isinstance(f, dict) else None
        if not isinstance(g, dict) or g.get("type") != "Point" or not isinstance(g.get("coordinates"), list):
            continue
        seen += 1
        if seen > MOST_POINTS:
            return
        c, p = g["coordinates"], f.get("properties") if isinstance(f.get("properties"), dict) else {}
        name = next((p[k] for k in NAME_KEYS if isinstance(p.get(k), (str, int)) and not isinstance(p.get(k), bool) and str(p[k]).strip()), None)
        t = next((x for x in (read_time(p.get(k)) for k in TIME_KEYS if p.get(k) is not None) if x is not None), None)
        course = next((float(p[k]) for k in COURSE_KEYS if isinstance(p.get(k), (int, float)) and not isinstance(p.get(k), bool) and 0 <= p[k] <= 360), None)
        alt = float(c[2]) if len(c) > 2 and isinstance(c[2], (int, float)) and not isinstance(c[2], bool) else None
        ok = len(c) >= 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in c[:2])
        yield {"name": name, "t": t, "pos": _position(c[0], c[1]) if ok else None, "alt": alt, "course": course, "speed": None, "valid": True, "emergency": False}


def parse(body, now):
    """The newest point of each name in a KML or GeoJSON document (bytes):
    {"kind": "kml" | "geojson", "points": [{name, t, lat, lon, alt, course, speed, emergency}], "seen": n,
     "left_out": {"no_name": n, "no_time": n, "future": n, "bad_position": n, "more_names": n}}. Raises FeedError."""
    if not isinstance(body, (bytes, bytearray)):
        raise FeedError("The feed is not a document.")
    body = bytes(body)
    if len(body) > MOST_BYTES:
        raise FeedError("The feed is larger than %d KB." % (MOST_BYTES // 1024))
    start = body.lstrip(b"\xef\xbb\xbf \t\r\n")[:1]
    if not start:
        raise FeedError("The feed is empty.")
    if body[:2] == b"PK":
        raise FeedError("The feed is a zipped file (KMZ). Give the address of the KML itself.")
    kind = "kml" if start == b"<" else "geojson" if start in (b"{", b"[") else None
    if kind is None or b"\x00" in body:                # text in UTF-8 (or plain ASCII) only: nothing a check below could not read
        raise FeedError("The feed is neither KML nor GeoJSON.")
    best, seen = {}, 0
    left = {"no_name": 0, "no_time": 0, "future": 0, "bad_position": 0, "more_names": 0}
    for p in (_kml_points(body) if kind == "kml" else _geojson_points(body)):
        seen += 1
        name = " ".join(str(p["name"] if p["name"] is not None else "").split())[:60]
        if not name:
            left["no_name"] += 1
        elif p["pos"] is None or not p["valid"]:
            left["bad_position"] += 1
        elif p["t"] is None:
            left["no_time"] += 1
        elif p["t"] > now + AHEAD_S:
            left["future"] += 1
        elif name not in best and len(best) >= MOST_NAMES:
            left["more_names"] += 1
        elif name not in best or p["t"] > best[name]["t"]:
            alt = round(p["alt"], 1) if p["alt"] is not None and -1000 <= p["alt"] <= 100000 else None
            course = round(p["course"] % 360, 1) if p["course"] is not None and 0 <= p["course"] <= 360 else None
            speed = round(p["speed"], 2) if p["speed"] is not None and 0 <= p["speed"] <= 2000 else None
            best[name] = {"name": name, "t": p["t"], "lat": p["pos"][0], "lon": p["pos"][1], "alt": alt, "course": course, "speed": speed, "emergency": bool(p["emergency"])}
    return {"kind": kind, "points": sorted(best.values(), key=lambda p: -p["t"]), "seen": seen, "left_out": left}
