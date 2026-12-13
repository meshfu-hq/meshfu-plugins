"""The public feeds Hazards to TAK reads: where each is asked, and how its answer is read. Plain Python, no MeshFu in
it: each `parse_...` takes the answer already read as JSON and gives a list of things in plain values, or raises
Unreadable when the answer is not what the feed's documentation describes.

  Weather warnings      US National Weather Service, api.weather.gov/alerts/active (GeoJSON)
  Earthquakes           US Geological Survey, earthquake.usgs.gov summary feeds (GeoJSON)
  Wildfire perimeters   National Interagency Fire Center, WFIGS current perimeters (an ArcGIS service, asked for GeoJSON)
  River gauges          US Geological Survey Water Data, api.waterdata.usgs.gov latest-continuous (GeoJSON)
  Weather radio alerts  not fetched: what MeshFu's own weather radio receiver decoded

A thing is {"id", "source", "kind", "name", "level", "color", "type", "since", "until", "remarks"} with either
"lat" and "lon" (a marker) or "ring" (an outline, [lon, lat] pairs) and "parts". Whether it is inside the area is
decided by the caller."""
import datetime, hashlib, re, time, urllib.parse

from . import geo as G

AGENT = "MeshFu plugin tak-hazards"        # names the program, as the National Weather Service asks; no person, address or e-mail
FEATURES_MOST = 20000                      # features of one answer that are looked at
REMARKS_MOST = 880                         # leaves room for the source and the time it was fetched or last confirmed (a TAK remark holds 1000)
GAUGE_OLD = 48 * 3600                      # a gauge reading older than this is not "the latest": the gauge is left out

# Severity by color, chosen to stand out on both light maps and aerial pictures (no pale tones, no green or brown).
SEVERITY = {"Extreme": "#d6006e", "Severe": "#e02424", "Moderate": "#f08c00", "Minor": "#d4a900", "Unknown": "#5b7fa6"}
FIRE, GAUGE = "#e8590c", "#1c7ed6"
# CoT types: never friendly or hostile. A warning or an earthquake is an event nobody owns (unknown, ground); a gauge
# is a sensor (neutral). An outline is a drawing (MeshFu gives it the drawing type).
TYPE_EVENT, TYPE_SENSOR = "a-u-G", "a-n-G-E-S"

HOSTS = {"weather": "api.weather.gov", "quakes": "earthquake.usgs.gov", "fires": "services3.arcgis.com", "gauges": "api.waterdata.usgs.gov"}
QUAKE_FEEDS = (("2.5_day", "Magnitude 2.5 and up, past day"), ("all_day", "All magnitudes, past day"), ("4.5_week", "Magnitude 4.5 and up, past 7 days"),
               ("2.5_week", "Magnitude 2.5 and up, past 7 days"), ("significant_month", "Significant earthquakes, past 30 days"))
FIRES = "https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Interagency_Perimeters_Current/FeatureServer/0/query"
FIRE_FIELDS = ("poly_IncidentName,attr_IncidentName,poly_GISAcres,attr_IncidentSize,attr_PercentContained,poly_DateCurrent,"
               "attr_FireDiscoveryDateTime,attr_UniqueFireIdentifier,attr_IncidentTypeCategory,poly_IRWINID")
WATER = "https://api.waterdata.usgs.gov/ogcapi/v1/collections/"


class Unreadable(Exception):
    """An answer that is not what the feed's documentation describes."""


# ---- small helpers
def clean(v, n=200):
    """Text on one line, cut to n characters."""
    return " ".join(str(v if v is not None else "").split())[:n]


def utc(t):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(t))


def iso_time(v):
    """Seconds since 1970 for an ISO 8601 time ("2026-01-01T12:00:00-05:00", "...Z"), or None."""
    if not isinstance(v, str) or not v:
        return None
    try:
        d = datetime.datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)).timestamp()


def ms_time(v):
    """Seconds since 1970 for a time given in milliseconds, or None."""
    t = G.number(v, 0, 4e12)
    return t / 1000 if t else None


def thing_id(lead, raw):
    """An id a TAK thing may have: the feed's own when it is short and plain, else a fingerprint of it."""
    raw = str(raw)
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}", raw):
        return "%s-%s" % (lead, raw)
    return "%s-%s" % (lead, hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:20])


def amount(x):
    """A number as people write it: 1,234 or 4.21."""
    if abs(x) >= 100:
        return "{:,.0f}".format(x)
    return ("%.2f" % x).rstrip("0").rstrip(".")


def features(data, host):
    """The list of features of an answer, or Unreadable. An ArcGIS service says what went wrong inside a normal answer.
    The service is named by its host, as in every other problem the page shows: a name that needs no translating."""
    if not isinstance(data, dict):
        raise Unreadable("%s sent an answer in an unexpected format." % host)
    if isinstance(data.get("error"), (dict, str)):
        err = data["error"]
        why = clean(err.get("message") if isinstance(err, dict) else err, 120)      # the service's own words
        if why:
            raise Unreadable("%s answered with an error: %s" % (host, why))
        raise Unreadable("%s answered with an error." % host)
    feats = data.get("features")
    if not isinstance(feats, list):
        raise Unreadable("%s sent an answer without the expected list." % host)
    return [f for f in feats[:FEATURES_MOST] if isinstance(f, dict)]


def cut_short(data):
    """Whether the wildfire service says it had more than it sent (an ArcGIS service says so at the top of its answer,
    or, in GeoJSON, under "properties")."""
    if not isinstance(data, dict):
        return False
    inner = data.get("properties")
    return data.get("exceededTransferLimit") is True or (isinstance(inner, dict) and inner.get("exceededTransferLimit") is True)


def sentences(parts, most=REMARKS_MOST):
    return clean(" ".join(p for p in parts if p), most)


# ---- weather warnings (US National Weather Service)
def weather_url(states=None, point=None):
    """Active alerts for states (two-letter codes) or for one position. Tests, exercises and cancellations are not asked for."""
    q = "status=actual&message_type=alert,update"
    if point:
        return "https://api.weather.gov/alerts/active?%s&point=%.2f,%.2f" % (q, point[0], point[1])
    return "https://api.weather.gov/alerts/active?%s&area=%s" % (q, ",".join(states))


def parse_weather(data, now=None):
    now = now or time.time()
    out = []
    for f in features(data, HOSTS["weather"]):
        p = f.get("properties")
        if not isinstance(p, dict):
            continue
        raw = p.get("id") or f.get("id")
        if not raw or clean(p.get("status")).lower() != "actual" or clean(p.get("messageType")).lower() == "cancel":
            continue
        until = iso_time(p.get("ends")) or iso_time(p.get("expires"))
        if until is not None and until <= now:
            continue
        level = p.get("severity") if p.get("severity") in SEVERITY else "Unknown"
        ring, parts = G.outline(f.get("geometry"))
        words = [clean(p.get("headline"), 240).rstrip(".") + "." if clean(p.get("headline")) else "",
                 " ".join("%s: %s." % (label, clean(p.get(key), 20)) for label, key in (("Severity", "severity"), ("Urgency", "urgency"), ("Certainty", "certainty"))
                          if clean(p.get(key)) and clean(p.get(key)) != "Unknown"),
                 "Area: %s." % clean(p.get("areaDesc"), 160).rstrip(".") if clean(p.get("areaDesc")) else "",
                 "Until %s." % utc(until) if until else "",
                 "The largest of %d separate areas is drawn." % parts if parts > 1 else "",
                 clean(p.get("instruction"), 280), clean(p.get("description"), 600)]
        out.append({"id": thing_id("wx", raw), "source": "weather", "kind": "Weather warning", "name": clean(p.get("event"), 60) or "Weather warning",
                    "level": level, "color": SEVERITY[level], "type": TYPE_EVENT, "ring": G.thin(ring) if ring else None, "parts": parts,
                    "since": iso_time(p.get("onset")) or iso_time(p.get("effective")) or iso_time(p.get("sent")), "until": until,
                    "remarks": sentences(words)})
    return out


# ---- earthquakes (US Geological Survey)
def quake_url(feed):
    if feed not in dict(QUAKE_FEEDS):
        raise ValueError("That is not one of the earthquake lists.")
    return "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/%s.geojson" % feed


def quake_level(mag):
    if mag is None:
        return "Unknown"
    return "Extreme" if mag >= 7 else "Severe" if mag >= 6 else "Moderate" if mag >= 4.5 else "Minor"


def parse_quakes(data):
    out = []
    for f in features(data, HOSTS["quakes"]):
        p, g = f.get("properties"), f.get("geometry")
        if not isinstance(p, dict) or not isinstance(g, dict) or g.get("type") != "Point" or clean(p.get("type")).lower() != "earthquake":
            continue
        c = g.get("coordinates")
        if not isinstance(c, list) or len(c) < 2 or not f.get("id"):
            continue
        lon, lat = G.number(c[0], -180, 180), G.number(c[1], -90, 90)
        if lon is None or lat is None:
            continue
        mag, depth, t = G.number(p.get("mag"), -5, 12), G.number(c[2], -100, 1000) if len(c) > 2 else None, ms_time(p.get("time"))
        level = quake_level(mag)
        words = ["Magnitude %.1f%s." % (mag, " (%s)" % clean(p.get("magType"), 8) if clean(p.get("magType")) else "") if mag is not None else "Magnitude not given.",
                 "Depth %s km." % amount(depth) if depth is not None else "",
                 "Time %s." % utc(t) if t else "",
                 "Place: %s." % clean(p.get("place"), 120).rstrip(".") if clean(p.get("place")) else "",
                 "The US Geological Survey set its tsunami flag for this earthquake: look for the official tsunami messages." if p.get("tsunami") == 1 else "",
                 "Estimated impact (PAGER): %s." % clean(p.get("alert"), 10) if clean(p.get("alert")) in ("green", "yellow", "orange", "red") else "",
                 "Not yet reviewed by a seismologist." if clean(p.get("status")).lower() == "automatic" else ""]
        out.append({"id": thing_id("eq", f["id"]), "source": "quakes", "kind": "Earthquake", "name": "M %.1f earthquake" % mag if mag is not None else "Earthquake",
                    "level": level, "color": SEVERITY[level], "type": TYPE_EVENT, "lat": lat, "lon": lon, "since": t, "until": None, "remarks": sentences(words)})
    return out


# ---- wildfire perimeters (National Interagency Fire Center)
def fires_url(box, count=500):
    """The current perimeters that reach into a box, the largest first, with their outlines made coarser by the service
    (about 50 m) to keep the answer small."""
    q = {"where": "1=1", "geometry": "%s,%s,%s,%s" % tuple(box), "geometryType": "esriGeometryEnvelope", "inSR": 4326, "spatialRel": "esriSpatialRelIntersects",
         "outFields": FIRE_FIELDS, "outSR": 4326, "geometryPrecision": 5, "maxAllowableOffset": 0.0005, "orderByFields": "poly_GISAcres DESC",
         "resultRecordCount": max(1, min(2000, int(count))), "f": "geojson"}
    return FIRES + "?" + urllib.parse.urlencode(q)


def usual_case(name):
    """A name written in capitals, written the usual way. A state's two letters after a comma or at the end stay."""
    if not (name and name == name.upper() and re.search(r"[A-Z]{3}", name)):
        return name
    codes, words, out = {s[0] for s in G.STATES}, name.split(), []
    for i, w in enumerate(words):
        last = i == len(words) - 1 or (i and words[i - 1].endswith(","))
        out.append(w if last and w.strip(".,") in codes else "-".join(x.capitalize() for x in w.split("-")))
    return " ".join(out)


def parse_fires(data):
    out = []
    for f in features(data, HOSTS["fires"]):
        p = f.get("properties")
        ring, parts = G.outline(f.get("geometry"))
        if not isinstance(p, dict) or not ring:
            continue
        name = usual_case(clean(p.get("poly_IncidentName"), 44) or clean(p.get("attr_IncidentName"), 44)) or "Unnamed"
        planned = clean(p.get("attr_IncidentTypeCategory")).upper() == "RX"
        acres = G.number(p.get("attr_IncidentSize"), 0.001, 1e8) or G.number(p.get("poly_GISAcres"), 0.001, 1e8)
        held = G.number(p.get("attr_PercentContained"), 0, 100)
        mapped, found = ms_time(p.get("poly_DateCurrent")), ms_time(p.get("attr_FireDiscoveryDateTime"))
        raw = clean(p.get("attr_UniqueFireIdentifier"), 60) or clean(p.get("poly_IRWINID"), 60) or clean(f.get("id"), 60) or "%s %s" % (name, ring[0])
        words = ["Prescribed fire, outline as mapped." if planned else "Wildfire, outline as mapped.",
                 "Size: %s acres (%s ha)." % (amount(acres), amount(acres * 0.404686)) if acres else "Size not given.",
                 "Contained: %s%%." % amount(held) if held is not None else "",
                 "Outline mapped %s." % utc(mapped) if mapped else "",
                 "Discovered %s." % utc(found) if found else "",
                 "The largest of %d separate areas is drawn." % parts if parts > 1 else "",
                 "A fire moves: the outline is where it was mapped, not where it is now."]
        out.append({"id": thing_id("fire", raw), "source": "fires", "kind": "Prescribed fire" if planned else "Wildfire",
                    "name": ("Prescribed fire: %s" if planned else "Fire: %s") % name, "level": "", "color": FIRE, "type": "", "ring": G.thin(ring), "parts": parts,
                    "acres": acres, "since": found, "until": None, "remarks": sentences(words)})
    return out


# ---- river gauges (US Geological Survey Water Data)
def gauges_url(box, limit=10000):
    """The latest gauge height (00065) and flow (00060) of every gauge in a box."""
    q = {"f": "json", "bbox": "%s,%s,%s,%s" % tuple(box), "parameter_code": "00065,00060", "limit": limit,
         "properties": "monitoring_location_id,parameter_code,time,value,unit_of_measure,approval_status"}
    return WATER + "latest-continuous/items?" + urllib.parse.urlencode(q, safe=",")


def gauge_names_url(box, limit=10000):
    """The names of the stream gauges in a box (asked rarely: names do not change)."""
    q = {"f": "json", "bbox": "%s,%s,%s,%s" % tuple(box), "site_type_code": "ST", "limit": limit, "properties": "monitoring_location_name", "skipGeometry": "true"}
    return WATER + "monitoring-locations/items?" + urllib.parse.urlencode(q, safe=",")


def next_link(data, host):
    """The address of an answer's next page, if it has one and it is on the same host."""
    for link in data.get("links") if isinstance(data, dict) and isinstance(data.get("links"), list) else []:
        if isinstance(link, dict) and link.get("rel") == "next" and isinstance(link.get("href"), str):
            u = urllib.parse.urlsplit(link["href"])
            if u.scheme == "https" and (u.hostname or "").lower() == host:
                return link["href"]
    return None


def parse_gauge_names(data):
    out = {}
    for f in features(data, HOSTS["gauges"]):
        p = f.get("properties")
        name = clean(p.get("monitoring_location_name"), 60) if isinstance(p, dict) else ""
        if name and isinstance(f.get("id"), str):
            out[clean(f["id"], 40)] = name
    return out


def parse_gauges(data, names=None, now=None):
    now, names, sites = now or time.time(), names or {}, {}
    for f in features(data, HOSTS["gauges"]):
        p, g = f.get("properties"), f.get("geometry")
        if not isinstance(p, dict) or not isinstance(g, dict) or g.get("type") != "Point":
            continue
        c, site, t = g.get("coordinates"), clean(p.get("monitoring_location_id"), 40), iso_time(p.get("time"))
        field = {"00065": "stage", "00060": "flow"}.get(clean(p.get("parameter_code")))
        value = G.number(p.get("value"), -1e6, 1e9)
        if not site or not field or value is None or t is None or now - t > GAUGE_OLD or not isinstance(c, list) or len(c) < 2:
            continue
        lon, lat = G.number(c[0], -180, 180), G.number(c[1], -90, 90)
        if lon is None or lat is None:
            continue
        s = sites.setdefault(site, {"lat": lat, "lon": lon, "provisional": False})
        if field not in s or s[field][2] < t:
            s[field] = (value, clean(p.get("unit_of_measure"), 12).replace("^3", "³"), t)
        if clean(p.get("approval_status")).lower().startswith("prov"):
            s["provisional"] = True
    out = []
    for site, s in sites.items():
        words = ["%s %s %s at %s." % (label, amount(s[k][0]), s[k][1], utc(s[k][2])) for k, label in (("stage", "Stage"), ("flow", "Flow")) if k in s]
        words += ["Provisional data, subject to revision." if s["provisional"] else "", "Gauge %s." % site,
                  "This is a reading, not a flood warning: the stage at which this river floods is not part of it."]
        out.append({"id": thing_id("gauge", site), "source": "gauges", "kind": "River gauge", "name": usual_case(names.get(site, "")) or "Gauge %s" % site,
                    "level": "", "color": GAUGE, "type": TYPE_SENSOR, "lat": s["lat"], "lon": s["lon"],
                    "since": max(s[k][2] for k in ("stage", "flow") if k in s), "until": None, "remarks": sentences(words)})
    return out


# ---- weather radio alerts (decoded by MeshFu's own receiver; nothing is fetched)
RADIO_LEVEL = {"urgent": "Severe", "attention": "Moderate", "info": "Minor"}


def radio_alert(data, now=None, keep_s=3600):
    """A weather radio alert as MeshFu raises it ({"kind": "same", "key", "title", "text", "level", "t"}), as a thing
    without a position yet, or None for any other alert. It lasts until the end time the alert carries ("expires",
    where MeshFu passes it on), else for keep_s from when it was heard."""
    now = now or time.time()
    if not isinstance(data, dict) or data.get("kind") != "same" or not clean(data.get("title")):
        return None
    heard = G.number(data.get("t"), 1, 4e9) or now
    ends = G.number(data.get("expires"), 1, 4e9)
    until = ends if ends else heard + keep_s
    if until <= now:
        return None
    level = RADIO_LEVEL.get(data.get("level"), "Moderate")
    words = [clean(data.get("text"), 600), "Heard on weather radio %s." % utc(heard), "Shown at this server's position, not where the alert applies."]
    return {"id": thing_id("radio", "%s %d" % (clean(data.get("key"), 300) or clean(data.get("title")), heard)), "source": "radio", "kind": "Weather radio alert",
            "name": clean(data.get("title"), 60), "level": level, "color": SEVERITY[level], "type": TYPE_EVENT, "since": heard, "until": until,
            "timed": bool(ends), "remarks": sentences(words)}
