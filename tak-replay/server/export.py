"""The record as files for other programs: GPX (one track for each device) and KML (the trails, and the events as
placemarks). Both are written from what record.py gives for a time span: tracks() and placed_events()."""
import time
from xml.sax.saxutils import escape

MAKER = "MeshFu TAK record and replay"
EVENT_NAMES = {"chat": "Chat", "alert": "Alert", "cancel": "Alert canceled", "gone": "Left the server", "event": "Event"}


def stamp(t):
    """A time as both formats write it: 2026-01-01T00:00:00.000Z."""
    ms = int(round(float(t) * 1000))
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms // 1000)) + ".%03dZ" % (ms % 1000)


def file_name(t0, t1, ending):
    day = lambda t: time.strftime("%Y%m%d-%H%MZ", time.gmtime(t))       # in UTC, as the times inside the file
    return "tak-record-%s-to-%s.%s" % (day(t0), day(t1), ending)


def _about(tr):
    return " · ".join(x for x in ("Team %s" % tr["team"] if tr["team"] else "", "TAK uid %s" % tr["uid"]) if x)


def gpx(tracks, t0, t1):
    """GPX 1.1: one track for each device, a new segment where the device was not heard for ten minutes."""
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="%s" xmlns="http://www.topografix.com/GPX/1/1">\n' % MAKER,
           "<metadata><name>TAK record %s to %s</name><desc>Positions the TAK devices connected to a MeshFu server reported, thinned. Elevations are heights above the ellipsoid, as TAK reports them.</desc>"
           "<time>%s</time></metadata>\n" % (stamp(t0), stamp(t1), stamp(time.time()))]
    for tr in tracks:
        out.append("<trk><name>%s</name><desc>%s</desc>\n" % (escape(tr["name"]), escape(_about(tr))))
        for seg in tr["segments"]:
            out.append("<trkseg>\n")
            for t, lat, lon, alt in seg:
                out.append('<trkpt lat="%.7f" lon="%.7f">%s<time>%s</time></trkpt>\n' % (lat, lon, "<ele>%.1f</ele>" % alt if alt is not None else "", stamp(t)))
            out.append("</trkseg>\n")
        out.append("</trk>\n")
    out.append("</gpx>\n")
    return "".join(out)


def _kml_color(rgb):
    """#rrggbb as KML writes a color: opacity, blue, green, red."""
    return "ff" + rgb[5:7] + rgb[3:5] + rgb[1:3]


def kml(tracks, events, t0, t1):
    """KML 2.2: a folder of trails (one placemark for each device) and a folder of events (one placemark each, at the
    place it has, or without a place when none is known)."""
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>TAK record %s to %s</name>'
           "<description>What the TAK devices connected to a MeshFu server reported, written by %s.</description>\n" % (stamp(t0), stamp(t1), MAKER), "<Folder><name>Trails</name>\n"]
    for tr in tracks:
        segs = [s for s in tr["segments"] if s]
        if not segs:
            continue
        shapes = []
        for s in segs:
            coords = " ".join("%.7f,%.7f" % (lon, lat) for _t, lat, lon, _alt in s)
            shapes.append("<LineString><tessellate>1</tessellate><coordinates>%s</coordinates></LineString>" % coords if len(s) > 1 else "<Point><coordinates>%s</coordinates></Point>" % coords)
        shape = shapes[0] if len(shapes) == 1 else "<MultiGeometry>%s</MultiGeometry>" % "".join(shapes)
        out.append("<Placemark><name>%s</name><description>%s</description><TimeSpan><begin>%s</begin><end>%s</end></TimeSpan>"
                   "<Style><LineStyle><color>%s</color><width>3</width></LineStyle></Style>%s</Placemark>\n"
                   % (escape(tr["name"]), escape(_about(tr)), stamp(segs[0][0][0]), stamp(segs[-1][-1][0]), _kml_color(tr["color"]), shape))
    out.append("</Folder>\n<Folder><name>Events</name>\n")
    for e in events:
        kind = EVENT_NAMES.get(e["kind"], "Event")
        if e["kind"] == "event":
            name, words = "%s: %s" % (kind, e["words"] or e["type"]), " · ".join(x for x in ("From %s" % e["name"] if e["name"] else "", "Type %s" % e["type"], "TAK uid %s" % e["ref"]) if x)
        else:
            name, words = "%s: %s" % (kind, e["name"]), e["words"]
        place = "<Point><coordinates>%.7f,%.7f</coordinates></Point>" % (e["lon"], e["lat"]) if e["lat"] is not None and e["lon"] is not None else ""
        out.append("<Placemark><name>%s</name><description>%s</description><TimeStamp><when>%s</when></TimeStamp>%s</Placemark>\n" % (escape(name), escape(words), stamp(e["t"]), place))
    out.append("</Folder></Document></kml>\n")
    return "".join(out)
