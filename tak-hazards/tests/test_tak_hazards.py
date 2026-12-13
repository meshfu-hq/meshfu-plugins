"""Hazards to TAK: every feed's answer read from a sample of its documented shape (made-up values), malformed and
empty answers, the distance limit, thinning of long outlines, severity colors, a thing dropped when it leaves its
feed, nothing fetched while a source is off or MeshFu is dark, the pace ("Fetch now" too), what is held after a fetch
that failed, and stand-in TAK devices receiving a warning's drawing and a marker. Nothing here asks the internet: a stand-in answers in its place. The TAK devices are stand-ins
too: plain connections on this machine that send and read what a TAK app does."""
import asyncio, importlib.util, json as J, logging, math, os, socket, sqlite3, sys, time, urllib.error, urllib.parse

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config
from meshfu.plugin_host import manifest as M
from meshfu.services import tak_things as T

HERE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
H = {"Authorization": "Bearer tok"}
HOSTS = ["api.weather.gov", "earthquake.usgs.gov", "services3.arcgis.com", "api.waterdata.usgs.gov"]
PERMISSIONS = "(Plugin manager, Hazards to TAK, Permissions…)"
OPTIONAL = ["location:read", "alerts:read"] + ["internet:fetch@" + h for h in HOSTS]
BASE = (44.5, -72.5)                    # this server, in every test
KM_PER_DEGREE = 111.195                 # of latitude


def pkg():
    """The plugin's server package under a name of its own: (the package, geo, sources)."""
    name = "mfp_tak_hazards_pkg"
    if name not in sys.modules:
        init = os.path.join(HERE_DIR, "server", "__init__.py")
        spec = importlib.util.spec_from_file_location(name, init, submodule_search_locations=[os.path.dirname(init)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name], sys.modules[name + ".geo"], sys.modules[name + ".sources"]


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(t))


# ---- samples of each feed's real shape, written from its documentation with made-up values
SQUARE = [[-72.6, 44.1], [-72.4, 44.1], [-72.4, 44.3], [-72.6, 44.3], [-72.6, 44.1]]          # some 22 km south of the server


def nws_alert(n, event="Flood Warning", severity="Severe", geometry="square", now=None, **more):
    """One feature of api.weather.gov/alerts/active (GeoJSON; the alert is the feature's properties)."""
    now = now or time.time()
    urn = "urn:oid:2.49.0.1.840.0.%040x.001.1" % n
    p = {"@id": "https://api.weather.gov/alerts/" + urn, "@type": "wx:Alert", "id": urn, "areaDesc": "Example County", "geocode": {"SAME": ["099001"], "UGC": ["ZZC001"]},
         "affectedZones": ["https://api.weather.gov/zones/county/ZZC001"], "references": [], "sent": iso(now - 600), "effective": iso(now - 600), "onset": iso(now - 300),
         "expires": iso(now + 1800), "ends": iso(now + 7200), "status": "Actual", "messageType": "Alert", "category": "Met", "severity": severity, "certainty": "Likely",
         "urgency": "Expected", "event": event, "sender": "alerts@example.org", "senderName": "NWS Springfield", "headline": "%s issued for Example County" % event,
         "description": "* WHAT...Water over the low road by the mill.\n\n* WHERE...Example County.", "instruction": "Turn around, don't drown.", "response": "Avoid",
         "parameters": {"AWIPSidentifier": ["FLWXXX"], "VTEC": ["/O.NEW.KXXX.FL.W.0001.000000T0000Z-000000T0000Z/"]}}
    p.update(more)
    return {"id": p["@id"], "type": "Feature", "geometry": {"type": "Polygon", "coordinates": [SQUARE]} if geometry == "square" else geometry, "properties": p}


def nws(*alerts):
    return {"@context": ["https://geojson.org/geojson-ld/geojson-context.jsonld", {"wx": "https://api.weather.gov/ontology#"}], "type": "FeatureCollection",
            "features": list(alerts), "title": "Current watches, warnings, and advisories", "updated": iso(time.time())}


def quake(code, mag, lat, lon, depth=12.3, t=None, kind="earthquake", **more):
    """One feature of an earthquake.usgs.gov summary feed."""
    p = {"mag": mag, "place": "10 km SSW of Springfield", "time": int((t or time.time() - 3600) * 1000), "updated": int(time.time() * 1000), "tz": None,
         "url": "https://earthquake.usgs.gov/earthquakes/eventpage/" + code, "detail": "https://earthquake.usgs.gov/earthquakes/feed/v1.0/detail/%s.geojson" % code,
         "felt": None, "cdi": None, "mmi": None, "alert": None, "status": "reviewed", "tsunami": 0, "sig": 326, "net": code[:2], "code": code[2:], "ids": ",%s," % code,
         "sources": ",%s," % code[:2], "types": ",origin,phase-data,", "nst": 33, "dmin": 0.4, "rms": 0.6, "gap": 74, "magType": "ml", "type": kind,
         "title": "M %s - 10 km SSW of Springfield" % mag}
    p.update(more)
    return {"type": "Feature", "properties": p, "geometry": {"type": "Point", "coordinates": [lon, lat, depth]}, "id": code}


def quakes(*feats):
    return {"type": "FeatureCollection", "metadata": {"generated": int(time.time() * 1000), "url": "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_day.geojson",
                                                      "title": "USGS Magnitude 2.5+ Earthquakes, Past Day", "status": 200, "api": "2.8.2", "count": len(feats)},
            "features": list(feats), "bbox": [-180, -90, 0, 180, 90, 600]}


def circle(lat, lon, km, n):
    """A closed ring of n points around a position (a long outline for the thinning tests)."""
    out = [[lon + km / (KM_PER_DEGREE * math.cos(math.radians(lat))) * math.cos(2 * math.pi * i / n), lat + km / KM_PER_DEGREE * math.sin(2 * math.pi * i / n)] for i in range(n)]
    return out + [list(out[0])]


def fire(name, geometry, acres=1234.0, fid="2026-XXABC-000123", category="WF", **more):
    """One feature of the WFIGS current perimeters service, asked for as GeoJSON (dates are milliseconds; no id)."""
    p = {"poly_IncidentName": name, "attr_IncidentName": name, "poly_GISAcres": acres * 1.01, "attr_IncidentSize": acres, "attr_PercentContained": 40,
         "poly_DateCurrent": int((time.time() - 7200) * 1000), "attr_FireDiscoveryDateTime": int((time.time() - 3 * 86400) * 1000), "attr_UniqueFireIdentifier": fid,
         "attr_IncidentTypeCategory": category, "poly_IRWINID": "{0A1B2C3D-0000-4000-8000-00000000%04d}" % (len(name) * 7)}
    p.update(more)
    return {"type": "Feature", "geometry": geometry, "properties": p}


def fires(*feats):
    return {"type": "FeatureCollection", "crs": {"type": "name", "properties": {"name": "EPSG:4326"}}, "features": list(feats)}


def reading(site, code, value, lat, lon, t=None, unit=None, status="Provisional"):
    """One feature of api.waterdata.usgs.gov's latest-continuous collection (the value is text)."""
    return {"type": "Feature", "id": "00000000-0000-4000-8000-%012d" % (abs(hash((site, code))) % 10 ** 12), "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": {"monitoring_location_id": site, "parameter_code": code, "time": iso(t or time.time() - 900), "value": value,
                           "unit_of_measure": unit or ("ft" if code == "00065" else "ft^3/s"), "approval_status": status}}


def ogc(feats, more=None):
    here = "https://api.waterdata.usgs.gov/ogcapi/v1/collections/latest-continuous/items?f=json"
    return {"type": "FeatureCollection", "features": list(feats), "numberReturned": len(feats), "timeStamp": iso(time.time()),
            "links": ([{"type": "application/geo+json", "rel": "next", "title": "Items (next)", "href": more}] if more else []) + [{"type": "application/geo+json", "rel": "self", "href": here}]}


def gauge_name(site, name):
    """One feature of the monitoring-locations collection, asked without its geometry."""
    return {"type": "Feature", "id": site, "geometry": None, "properties": {"monitoring_location_name": name}}


ARCGIS_ERROR = {"error": {"code": 400, "message": "Unable to complete operation.", "details": ["Invalid query parameters."]}}
MALFORMED = (None, [], "text", 7, {}, {"features": "many"}, {"features": None})


# ---- the manifest
def test_the_manifest_is_valid_and_asks_for_the_hosts_it_uses_and_no_more():
    P, G, S = pkg()
    m = M.load(open(os.path.join(HERE_DIR, "meshfu-plugin.json"), encoding="utf-8").read())
    assert m["id"] == "tak-hazards" == os.path.basename(HERE_DIR) and m["name"] == "Hazards to TAK" and m["bundle"] == "tak" and m["on"] is False and m["lite"] is False
    assert m["version"] == "1.0.0" and m["author"] == "The MeshFu project" and m["license"] == "GPL-3.0-only" and m["kind"] == ["server", "page"] and m["routes"] == ["/api/tak-hazards"]
    assert m["requires"] == ["tak:write"]                                       # all it cannot work without
    scopes = [o["scope"] for o in m["optional"]]
    assert sorted(s[len("internet:fetch@"):] for s in scopes if s.startswith("internet:fetch")) == sorted(S.HOSTS.values()) == sorted(HOSTS)     # one host each, never "any host"
    assert sorted(s for s in scopes if not s.startswith("internet:fetch")) == ["alerts:read", "location:read"]
    assert all(len(o["why"]) > 20 and o["why"] == o["why"].strip() for o in m["optional"]) and len({o["why"] for o in m["optional"]}) == len(scopes)
    # (the Plugin manager shows it as "<what> (to <why>)"); it hears alerts with the permission to read them, never to raise them
    assert {o["scope"]: o["why"] for o in m["optional"]}["alerts:read"] == "show the weather radio alerts MeshFu decodes (this plugin raises no alert itself)"
    assert m["about"].endswith("Each source is enabled separately and starts disabled")
    # every address a source asks is on its own host, over https
    urls = {"weather": [S.weather_url(states=["ZZ"]), S.weather_url(point=(44.5, -72.5))], "quakes": [S.quake_url(f) for f, _ in S.QUAKE_FEEDS], "fires": [S.fires_url((-74, 43, -71, 46))],
            "gauges": [S.gauges_url((-74, 43, -71, 46)), S.gauge_names_url((-74, 43, -71, 46))]}
    for sid, list_ in urls.items():
        for u in list_:
            assert urllib.parse.urlsplit(u).scheme == "https" and urllib.parse.urlsplit(u).hostname == S.HOSTS[sid]
    assert "MeshFu" in S.AGENT and "tak-hazards" in S.AGENT and "@" not in S.AGENT and "http" not in S.AGENT      # names the program; no person, address or e-mail
    for f in ("__init__.py", "geo.py", "sources.py"):                           # a plugin uses nothing of MeshFu but ctx
        assert "meshfu." not in open(os.path.join(HERE_DIR, "server", f), encoding="utf-8").read().replace("meshfu.com", "")


# ---- distances, areas, thinning
def test_the_distance_limit():
    P, G, S = pkg()
    assert abs(G.km_between(44.5, -72.5, 45.5, -72.5) - KM_PER_DEGREE) < 0.1 and G.km_between(44.5, -72.5, 44.5, -72.5) == 0
    assert abs(G.km_between(0, 0, 0, 90) - 10007.5) < 1                         # a quarter of the way around
    a = G.Area(center=BASE, km=150, origin=BASE)
    near, far = BASE[0] + 149 / KM_PER_DEGREE, BASE[0] + 151 / KM_PER_DEGREE
    assert a.has(near, BASE[1]) and not a.has(far, BASE[1]) and abs(a.km_to(near, BASE[1]) - 149) < 0.2
    assert a.has_ring(SQUARE) and 20 < a.km_to_ring(SQUARE) < 23                # its north edge is 0.2 degrees south
    assert a.km_to_ring([[-73, 44], [-72, 44], [-72, 45], [-73, 45], [-73, 44]]) == 0        # the server is inside this one
    away = [[q[0], q[1] + 5] for q in SQUARE]
    assert not a.has_ring(away) and a.km_to_ring(away) > 500
    w, s, e, n = a.box()
    assert abs((n - s) / 2 * KM_PER_DEGREE - 150) < 0.5 and abs((e - w) / 2 * KM_PER_DEGREE * math.cos(math.radians(44.5)) - 150) < 0.5
    assert G.round_out((-74.39, 43.15, -70.61, 45.85)) == (-74.5, 43.0, -70.5, 46.0)          # a service learns the area to half a degree, not its middle
    # a rectangle an administrator entered: inside it, whatever the distance
    b = G.Area(box=(-74.0, 43.0, -71.0, 45.0), origin=None)
    assert b.has(43.1, -73.9) and not b.has(45.1, -72) and b.has_ring(SQUARE) and not b.has_ring(away) and b.origin == (44.0, -72.5)
    assert b.has_ring([[-80, 40], [-60, 40], [-60, 50], [-80, 50], [-80, 40]])                # an outline that holds the whole rectangle
    # which states' warnings to ask for
    assert "VT" in G.states_in(a.box()) and "NH" in G.states_in(a.box()) and "CA" not in G.states_in(a.box()) and G.states_in((0.0, 0.0, 5.0, 5.0)) == []
    assert G.states_in((-125, 24, -66, 50), most=5) == sorted(G.states_in((-125, 24, -66, 50), most=5)) and len(G.states_in((-125, 24, -66, 50))) == G.STATES_MOST
    assert "AK" in G.states_in((175.0, 51.5, 179.0, 53.0))                                    # the far end of the Aleutians


def test_long_outlines_are_thinned_to_200_points():
    P, G, S = pkg()
    long_ring = circle(44.2, -72.5, 10, 5000)
    out = G.thin(long_ring)
    assert len(out) == 200 == G.RING_MOST and out[0] == out[-1] and all(q in long_ring for q in out)       # points taken out, none moved
    assert max(abs(G.km_between(44.2, -72.5, q[1], q[0]) - 10) for q in out) < 0.05                        # still the same circle
    assert G.thin(SQUARE) == SQUARE and G.thin(SQUARE) is not SQUARE                                       # short enough: as it is
    # the corners that matter stay: a square with a thousand points along each side
    side = [[-73 + i / 1000, 44.0] for i in range(1000)] + [[-72.0, 44 + i / 1000] for i in range(1000)] + [[-72 - i / 1000, 45.0] for i in range(1000)] + [[-73.0, 45 - i / 1000] for i in range(1000)]
    out = G.thin(side + [side[0]], most=40)
    assert len(out) <= 40 and all(c in out for c in ([-73.0, 44.0], [-72.0, 44.0], [-72.0, 45.0], [-73.0, 45.0]))
    line = [[-73 + i / 500, 44 + (i % 7) / 1000] for i in range(900)]
    out = G.thin(line, most=50)
    assert len(out) == 50 and out[0] == line[0] and out[-1] == line[-1]                                    # a line keeps its ends
    # the largest part of an area in several parts; junk is no outline
    big, small = circle(44.2, -72.5, 10, 40), circle(44.9, -72.1, 1, 12)
    ring, parts = G.outline({"type": "MultiPolygon", "coordinates": [[small], [big, circle(44.2, -72.5, 1, 8)]]})
    assert parts == 2 and len(ring) == 41 and ring[0] == ring[-1] == big[0]
    for junk in (None, {}, {"type": "Point", "coordinates": [1, 2]}, {"type": "Polygon", "coordinates": []}, {"type": "Polygon", "coordinates": [[[1, 2], [3, 4]]]},
                 {"type": "Polygon", "coordinates": [[["a", "b"], [1, 200], [None, None], [3, 4]]]}, {"type": "MultiPolygon", "coordinates": "x"}):
        assert G.outline(junk) == (None, 0)
    assert G.outline({"type": "Polygon", "coordinates": [[[1, 1], [2, 1], [2, 2]]]})[0] == [[1.0, 1.0], [2.0, 1.0], [2.0, 2.0], [1.0, 1.0]]     # closed when it came open


# ---- the feeds' answers
def test_weather_warnings_are_read_and_colored_by_severity():
    P, G, S = pkg()
    now = time.time()
    assert S.SEVERITY == {"Extreme": "#d6006e", "Severe": "#e02424", "Moderate": "#f08c00", "Minor": "#d4a900", "Unknown": "#5b7fa6"}
    assert len(set(S.SEVERITY.values()) | {S.FIRE, S.GAUGE}) == 7                                          # no two alike
    sample = nws(nws_alert(1, "Flood Warning", "Severe"), nws_alert(2, "Tornado Warning", "Extreme"), nws_alert(3, "Wind Advisory", "Moderate"),
                 nws_alert(4, "Special Weather Statement", "Minor"), nws_alert(5, "Air Quality Alert", "Unknown"), nws_alert(6, "Odd One", "Purple"),
                 nws_alert(7, "Winter Storm Warning", "Severe", geometry=None, ends=None),                 # a warning for zones: no outline; no end, so its expiry counts
                 nws_alert(8, "Monthly Test", status="Test"), nws_alert(9, "Flood Warning", messageType="Cancel"),
                 nws_alert(10, "Old Warning", ends=iso(now - 60)),
                 nws_alert(11, "Flash Flood Warning", geometry={"type": "MultiPolygon", "coordinates": [[circle(44.2, -72.5, 1, 10)], [circle(44.3, -72.4, 6, 700)]]}))
    out = {t["name"]: t for t in S.parse_weather(sample, now)}
    assert set(out) == {"Flood Warning", "Tornado Warning", "Wind Advisory", "Special Weather Statement", "Air Quality Alert", "Odd One", "Winter Storm Warning", "Flash Flood Warning"}
    assert [out[n]["color"] for n in ("Tornado Warning", "Flood Warning", "Wind Advisory", "Special Weather Statement", "Air Quality Alert", "Odd One")] == \
        ["#d6006e", "#e02424", "#f08c00", "#d4a900", "#5b7fa6", "#5b7fa6"]
    fw = out["Flood Warning"]
    assert fw["ring"] == SQUARE and fw["kind"] == "Weather warning" and fw["source"] == "weather" and fw["type"] == "a-u-G" and fw["level"] == "Severe"
    assert abs(fw["until"] - (now + 7200)) < 2 and abs(fw["since"] - (now - 300)) < 2
    for words in ("Flood Warning issued for Example County.", "Severity: Severe. Urgency: Expected. Certainty: Likely.", "Area: Example County.", "Until ", "Turn around, don't drown.", "Water over the low road"):
        assert words in fw["remarks"]
    assert "\n" not in fw["remarks"] and len(fw["remarks"]) <= S.REMARKS_MOST and "example.org" not in fw["remarks"]
    assert T.ID.match(fw["id"]) and fw["id"].startswith("wx-") and len({t["id"] for t in out.values()}) == 8
    ws = out["Winter Storm Warning"]
    assert ws["ring"] is None and abs(ws["until"] - (now + 1800)) < 2                                      # no outline: placed by the caller, or not at all
    ff = out["Flash Flood Warning"]
    assert len(ff["ring"]) == 200 and ff["parts"] == 2 and "The largest of 2 separate areas is drawn." in ff["remarks"]
    # empty, and not what the service documents
    assert S.parse_weather(nws(), now) == [] and S.parse_weather({"features": [None, 5, {"properties": None}, {"properties": {}}, {"properties": {"id": "x"}}]}, now) == []
    for bad in MALFORMED:
        with pytest.raises(S.Unreadable):
            S.parse_weather(bad, now)
    for bad, words in (([1, 2], "api.weather.gov sent an answer in an unexpected format."), ({}, "api.weather.gov sent an answer without the expected list.")):
        with pytest.raises(S.Unreadable) as e:
            S.parse_weather(bad, now)
        assert str(e.value) == words                                                                      # the service named by its host: nothing to translate in it
    assert S.weather_url(states=["VT", "NH"]) == "https://api.weather.gov/alerts/active?status=actual&message_type=alert,update&area=VT,NH"
    assert S.weather_url(point=(44.4567, -72.5432)).endswith("&point=44.46,-72.54")                        # a position goes out to about 1 km, never finer


def test_earthquakes_are_read():
    P, G, S = pkg()
    t = time.time() - 1800
    sample = quakes(quake("zz1000aaaa", 4.6, 45.0, -72.5, t=t), quake("zz1000bbbb", 1.2, 44.6, -72.4, kind="quarry blast"), quake("zz1000cccc", None, 44.7, -72.4),
                    quake("zz1000dddd", 7.1, 44.8, -72.3, depth=35, tsunami=1, alert="orange", status="automatic"), quake("zz1000eeee", 6.2, 44.9, -72.3), quake("zz1000ffff", 0.8, 44.9, -72.2),
                    quake("zz1000gggg", 3.0, 144.9, -72.3), {"type": "Feature", "id": "zz1", "properties": {"type": "earthquake", "mag": 3}, "geometry": {"type": "Point", "coordinates": ["x"]}},
                    {"type": "Feature", "id": "zz2", "properties": {"type": "earthquake"}, "geometry": None})
    out = {t_["id"]: t_ for t_ in S.parse_quakes(sample)}
    assert set(out) == {"eq-zz1000aaaa", "eq-zz1000cccc", "eq-zz1000dddd", "eq-zz1000eeee", "eq-zz1000ffff"}      # a quarry blast is no earthquake; bad positions are left out
    q = out["eq-zz1000aaaa"]
    assert q["name"] == "M 4.6 earthquake" and (q["lat"], q["lon"]) == (45.0, -72.5) and q["kind"] == "Earthquake" and q["type"] == "a-u-G" and abs(q["since"] - t) < 1 and q["until"] is None
    assert q["remarks"].startswith("Magnitude 4.6 (ml). Depth 12.3 km. Time %s. Place: 10 km SSW of Springfield." % S.utc(t))
    assert [out["eq-zz1000" + k]["color"] for k in ("dddd", "eeee", "aaaa", "ffff", "cccc")] == ["#d6006e", "#e02424", "#f08c00", "#d4a900", "#5b7fa6"]      # 7+, 6+, 4.5+, under, not given
    big = out["eq-zz1000dddd"]["remarks"]
    assert "tsunami flag" in big and "Estimated impact (PAGER): orange." in big and "Not yet reviewed" in big and "Depth 35 km." in big
    assert out["eq-zz1000cccc"]["name"] == "Earthquake" and "Magnitude not given." in out["eq-zz1000cccc"]["remarks"]
    assert S.parse_quakes(quakes()) == []
    for bad in MALFORMED:
        with pytest.raises(S.Unreadable):
            S.parse_quakes(bad)
    assert S.quake_url("2.5_day") == "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_day.geojson"
    with pytest.raises(ValueError):
        S.quake_url("../../x")


def test_wildfire_outlines_are_read_and_thinned():
    P, G, S = pkg()
    sample = fires(fire("CEDAR RIDGE", {"type": "Polygon", "coordinates": [circle(44.3, -72.5, 4, 3000)]}),
                   fire("Mill Brook", {"type": "MultiPolygon", "coordinates": [[circle(44.6, -72.2, 0.2, 9)], [circle(44.6, -72.3, 2, 60)], [circle(44.7, -72.3, 0.1, 5)]]},
                        acres=0, fid="2026-XXABC-000124", poly_GISAcres=310.5, attr_PercentContained=None),
                   fire("Planned Unit 7", {"type": "Polygon", "coordinates": [circle(44.1, -72.9, 1, 20)]}, acres=88, fid="2026-XXABC-000125", category="RX"),
                   fire("No Outline", None, fid="2026-XXABC-000126"), fire("", {"type": "Polygon", "coordinates": [circle(44.0, -72.0, 1, 20)]}, fid="", poly_IRWINID="", attr_IncidentName=""))
    out = {t["name"]: t for t in S.parse_fires(sample)}
    assert set(out) == {"Fire: Cedar Ridge", "Fire: Mill Brook", "Prescribed fire: Planned Unit 7", "Fire: Unnamed"}
    c = out["Fire: Cedar Ridge"]
    assert len(c["ring"]) == 200 and c["ring"][0] == c["ring"][-1] and c["id"] == "fire-2026-XXABC-000123" and c["color"] == S.FIRE == "#e8590c" and c["kind"] == "Wildfire"
    assert "Size: 1,234 acres (499 ha)." in c["remarks"] and "Contained: 40%." in c["remarks"] and "Outline mapped " in c["remarks"] and "Discovered " in c["remarks"]
    m = out["Fire: Mill Brook"]
    assert len(m["ring"]) == 61 and m["parts"] == 3 and "The largest of 3 separate areas is drawn." in m["remarks"] and "Size: 310 acres (126 ha)." in m["remarks"] and "Contained" not in m["remarks"]
    assert out["Prescribed fire: Planned Unit 7"]["kind"] == "Prescribed fire" and out["Prescribed fire: Planned Unit 7"]["remarks"].startswith("Prescribed fire, outline as mapped.")
    assert T.ID.match(out["Fire: Unnamed"]["id"]) and len({t["id"] for t in out.values()}) == 4            # no id from the service: a fingerprint
    assert S.parse_fires(fires()) == []
    assert S.cut_short(dict(fires(), properties={"exceededTransferLimit": True})) and S.cut_short(dict(fires(), exceededTransferLimit=True))      # the service had more than it sent
    assert not S.cut_short(fires()) and not S.cut_short(dict(fires(), properties={"exceededTransferLimit": False})) and not S.cut_short(None)
    with pytest.raises(S.Unreadable, match="Unable to complete operation"):
        S.parse_fires(ARCGIS_ERROR)                                                                        # this kind of service says what went wrong inside a normal answer
    for bad in MALFORMED:
        with pytest.raises(S.Unreadable):
            S.parse_fires(bad)
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(S.fires_url((-74.5, 43.0, -70.5, 46.0))).query)
    assert q["geometry"] == ["-74.5,43.0,-70.5,46.0"] and q["f"] == ["geojson"] and q["outSR"] == ["4326"] and q["orderByFields"] == ["poly_GISAcres DESC"]


def test_river_gauges_are_read():
    P, G, S = pkg()
    now = time.time()
    sample = ogc([reading("USGS-01000001", "00065", "4.21", 44.6, -72.4, now - 900), reading("USGS-01000001", "00060", "1230", 44.6, -72.4, now - 1800, status="Approved"),
                  reading("USGS-01000001", "00065", "3.00", 44.6, -72.4, now - 9000),                      # an older reading of the same kind does not win
                  reading("USGS-01000002", "00060", "12.5", 44.4, -72.6, now - 600), reading("USGS-01000002", "00065", None, 44.4, -72.6, now - 600),
                  reading("USGS-01000003", "00065", "2.2", 44.3, -72.6, now - 60 * 86400),                 # two months old: not the latest of anything
                  reading("USGS-01000004", "00010", "7.5", 44.3, -72.7, now - 600, unit="degC"),           # water temperature: not asked for
                  reading("USGS-01000005", "00065", "word", 44.3, -72.7, now - 600), {"type": "Feature", "geometry": None, "properties": {"monitoring_location_id": "USGS-01000006"}}],
                 more="https://api.waterdata.usgs.gov/ogcapi/v1/collections/latest-continuous/items?cursor=abc&f=json")
    names = S.parse_gauge_names(ogc([gauge_name("USGS-01000001", "MILL RIVER AT SPRINGFIELD, VT"), gauge_name("USGS-01000009", ""), {"id": 5, "properties": {"monitoring_location_name": "x"}}]))
    assert names == {"USGS-01000001": "MILL RIVER AT SPRINGFIELD, VT"}
    out = {t["id"]: t for t in S.parse_gauges(sample, names, now)}
    assert set(out) == {"gauge-USGS-01000001", "gauge-USGS-01000002"}
    g = out["gauge-USGS-01000001"]
    assert g["name"] == "Mill River At Springfield, VT" and (g["lat"], g["lon"]) == (44.6, -72.4) and g["type"] == "a-n-G-E-S" and g["color"] == S.GAUGE == "#1c7ed6" and g["kind"] == "River gauge"
    assert g["remarks"].startswith("Stage 4.21 ft at %s. Flow 1,230 ft³/s at %s. Provisional data, subject to revision. Gauge USGS-01000001." % (S.utc(now - 900), S.utc(now - 1800)))
    assert abs(g["since"] - (now - 900)) < 2 and "not a flood warning" in g["remarks"]
    other = out["gauge-USGS-01000002"]
    assert other["name"] == "Gauge USGS-01000002" and other["remarks"].startswith("Flow 12.5 ft³/s at ") and "Stage" not in other["remarks"]
    assert S.next_link(sample, "api.waterdata.usgs.gov").endswith("cursor=abc&f=json")
    for elsewhere in ("https://example.org/next", "http://api.waterdata.usgs.gov/x", "//api.waterdata.usgs.gov/x", 5):
        assert S.next_link({"links": [{"rel": "next", "href": elsewhere}]}, "api.waterdata.usgs.gov") is None      # a next page is followed only on the same host
    assert S.parse_gauges(ogc([]), {}, now) == [] and S.next_link(ogc([]), "api.waterdata.usgs.gov") is None
    for bad in MALFORMED:
        with pytest.raises(S.Unreadable):
            S.parse_gauges(bad, {}, now)
        with pytest.raises(S.Unreadable):
            S.parse_gauge_names(bad)
    u = S.gauges_url((-74.5, 43.0, -70.5, 46.0))
    assert "bbox=-74.5,43.0,-70.5,46.0" in u and "parameter_code=00065,00060" in u and "/latest-continuous/items?" in u
    assert "site_type_code=ST" in S.gauge_names_url((-74.5, 43.0, -70.5, 46.0)) and "skipGeometry=true" in S.gauge_names_url((-74.5, 43.0, -70.5, 46.0))


def test_a_weather_radio_alert_is_read():
    P, G, S = pkg()
    now = time.time()
    heard = {"t": now - 30, "key": "radio|wx1|WXR|TOR|099001|%d|KXXX/NWS" % (now - 60), "kind": "same", "level": "urgent", "title": "Tornado Warning",
             "text": "Tornado Warning for Example County until 14:30. From the National Weather Service (KXXX/NWS).", "radio": "wx1", "node_id": "KXXX/NWS"}
    t = S.radio_alert(heard, now, keep_s=3600)
    assert t["name"] == "Tornado Warning" and t["kind"] == "Weather radio alert" and t["color"] == "#e02424" and t["type"] == "a-u-G" and T.ID.match(t["id"])
    assert abs(t["until"] - (now - 30 + 3600)) < 1 and not t["timed"] and t["remarks"].startswith("Tornado Warning for Example County until 14:30.") and "Heard on weather radio" in t["remarks"]
    timed = S.radio_alert(dict(heard, expires=now + 900, level="attention"), now, keep_s=3600)
    assert abs(timed["until"] - (now + 900)) < 1 and timed["timed"] and timed["color"] == "#f08c00"          # the alert's own end, where MeshFu passes it on
    assert S.radio_alert(dict(heard, level="info"), now)["color"] == "#d4a900"
    for other in (dict(heard, kind="callsign"), dict(heard, title=""), dict(heard, expires=now - 5), dict(heard, t=now - 7200), None, "x", {}):
        assert S.radio_alert(other, now, keep_s=3600) is None                    # any other alert of MeshFu's, or one that is over


# ---- the plugin on a stand-in for MeshFu: what it asks, and what it puts and takes away
class Ctx:
    """What the plugin uses of MeshFu, with nothing behind it. A thing it puts is made into an event by MeshFu's own
    code, so a thing MeshFu would refuse fails here too."""

    def __init__(self, tmp_path, grants=("tak:write",) + tuple(OPTIONAL), here=BASE):
        self.conn = sqlite3.connect(str(tmp_path / "hazards.db"), check_same_thread=False, isolation_level=None)
        self.grants, self.here, self.is_dark, self.log = list(grants), here, False, logging.getLogger("test.tak-hazards")
        self.puts, self.drops, self.emitted, self.heard, self.on_map = [], [], [], {}, {}

    def db(self): return self.conn
    def on(self, event, fn): self.heard[event] = fn
    def granted(self): return list(self.grants)
    def dark(self): return self.is_dark
    def location(self): return {"lat": self.here[0], "lon": self.here[1], "source": "fixed"} if self.here else None
    def emit(self, kind, data=None): self.emitted.append(kind)
    def fetch(self, *a, **k): raise AssertionError("the internet was asked")

    def tak_put(self, id, **spec):
        row = T.build("tak-hazards", id, spec)
        self.puts.append((id, spec))
        self.on_map[id] = dict(spec, xml=row["xml"].decode(), kind=row["type"])
        return {"uid": row["uid"], "until": row["until"]}

    def tak_drop(self, id):
        self.drops.append(id)
        return self.on_map.pop(id, None) is not None


class Web:
    """Stands in for the internet: answers by a piece of the address, and remembers every address asked."""

    def __init__(self, **answers):
        self.asked, self.answers = [], dict(answers)

    def __call__(self, url, max_bytes):
        self.asked.append(url)
        for piece in sorted(self.answers, key=len, reverse=True):
            if piece in url:
                a = self.answers[piece]
                if isinstance(a, Exception):
                    raise a
                return a if isinstance(a, bytes) else J.dumps(a).encode()
        raise urllib.error.URLError("no stand-in answer for " + url)

    def hosts(self):
        return [urllib.parse.urlsplit(u).hostname for u in self.asked]


def bare(tmp_path, web=None, **kw):
    P, G, S = pkg()
    ctx = Ctx(tmp_path, **kw)
    web = web if web is not None else Web()
    return P, P.Hazards(ctx, get=web), ctx, web


def on(hz, *ids, **more):
    return hz.set_conf({"sources": {i: dict({"on": True}, **more) for i in ids}})


def test_enabled_but_every_source_off_fetches_and_shows_nothing(tmp_path):
    P, hz, ctx, web = bare(tmp_path)
    assert all(not c["on"] for c in hz.conf()["sources"].values()) and hz.conf()["area"] == {"mode": "around", "km": 150, "box": None} and hz.conf()["most"] == 200
    out = hz.round()
    assert out["fetched"] == [] and not out["changed"] and web.asked == [] and ctx.puts == [] and ctx.drops == []
    v = hz.view()
    assert [s["state"] for s in v["sources"]] == ["off"] * 5 and v["things"] == [] and [s["id"] for s in v["sources"]] == ["weather", "quakes", "fires", "gauges", "radio"]
    assert not any("helter" in J.dumps(x) for x in (v, hz.conf()))                                           # whether a shelter is open is not this plugin's to show
    ctx.heard["alert"](None, {"t": time.time(), "key": "k", "kind": "same", "level": "urgent", "title": "Tornado Warning", "text": "x"})       # heard, but its switch is off
    assert ctx.puts == [] and hz.view()["things"] == []


def test_only_the_sources_switched_on_are_fetched_and_none_while_dark(tmp_path):
    P, hz, ctx, web = bare(tmp_path, Web(**{"earthquake.usgs.gov": quakes(quake("zz1000aaaa", 4.6, 45.0, -72.5)),
                                            "services3.arcgis.com": fires(fire("CEDAR RIDGE", {"type": "Polygon", "coordinates": [circle(44.3, -72.5, 4, 30)]}))}))
    on(hz, "quakes")
    out = hz.round()
    assert out["fetched"] == ["quakes"] and web.hosts() == ["earthquake.usgs.gov"]                           # one request, to the one source that is on
    assert [i for i, _ in ctx.puts] == ["eq-zz1000aaaa"] and ctx.puts[0][1]["type"] == "a-u-G" and "Source: US Geological Survey. Fetched " in ctx.puts[0][1]["remarks"]
    # dark: nothing is asked and nothing is put, whatever is on and whoever asks
    ctx.is_dark = True
    on(hz, "weather", "fires", "gauges")
    n = len(ctx.puts)
    for t in (time.time() + 10, time.time() + 3600, time.time() + 86400):
        out = hz.round(now=t, force=["weather", "quakes", "fires", "gauges"])
        assert out["dark"] and out["fetched"] == [] and not out["changed"]
    assert web.hosts() == ["earthquake.usgs.gov"] and len(ctx.puts) == n and all(s["state"] == "dark" for s in hz.view()["sources"] if s["id"] != "radio")
    ctx.heard["alert"](None, {"t": time.time(), "key": "k", "kind": "same", "level": "urgent", "title": "Tornado Warning", "text": "x"})
    assert len(ctx.puts) == n
    # light again, with one host not allowed: that source is not asked, and says what it needs
    ctx.is_dark = False
    ctx.grants.remove("internet:fetch@api.weather.gov")
    hz.set_conf({"sources": {"gauges": {"on": False}}})
    out = hz.round(now=time.time() + 7200)
    assert sorted(out["fetched"]) == ["fires", "quakes"] and sorted(set(web.hosts())) == ["earthquake.usgs.gov", "services3.arcgis.com"]
    by = {s["id"]: s for s in hz.view()["sources"]}
    assert by["weather"]["state"] == "problem" and by["weather"]["problems"] == ["Allow Hazards to TAK to reach api.weather.gov first %s." % PERMISSIONS] and not by["weather"]["allowed"]
    assert by["fires"]["state"] == "ok" and by["fires"]["shown"] == 1 and by["gauges"]["state"] == "off"


def test_a_request_names_the_program_and_nobody(tmp_path):
    """Through ctx.fetch, as the plugin asks when no stand-in is put in its place (MeshFu itself is the stand-in here)."""
    P, hz, ctx, web = bare(tmp_path)
    seen = []
    ctx.fetch = lambda url, **kw: seen.append((url, kw)) or (200, {}, J.dumps(quakes(quake("zz1000aaaa", 4.6, 45.0, -72.5))).encode())
    real = P.Hazards(ctx)
    on(real, "quakes")
    assert real.round()["fetched"] == ["quakes"] and list(ctx.on_map) == ["eq-zz1000aaaa"]
    (url, kw), = seen
    agent = kw["headers"]["User-Agent"]
    assert url == "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_day.geojson" and agent == "MeshFu plugin tak-hazards"      # as the National Weather Service asks: the program's name
    assert "@" not in agent and "http" not in agent and kw["timeout"] <= 60 and kw["max_bytes"] <= 64 * 1024 * 1024 and "44.5" not in url   # no person, no address; nothing about where
    ctx.fetch = lambda url, **kw: (204, {}, b"")
    real.round(now=time.time() + 601)
    assert real.view()["sources"][1]["problems"] == ["earthquake.usgs.gov answered with HTTP 204."]


def test_each_source_keeps_its_pace_and_fetch_now_obeys_it(tmp_path):
    Q, F = "earthquake.usgs.gov", "services3.arcgis.com"
    P, hz, ctx, web = bare(tmp_path, Web(**{Q: quakes(), "api.weather.gov": nws(), F: fires()}))
    for sid, least in (("fires", 10), ("gauges", 10), ("weather", 5), ("quakes", 5)):
        with pytest.raises(P.HazardError):
            hz.set_conf({"sources": {sid: {"minutes": least - 1}}})                                        # never more often than that
        assert hz.set_conf({"sources": {sid: {"minutes": least}}})["sources"][sid]["minutes"] == least
    on(hz, "quakes", minutes=5)
    on(hz, "fires", minutes=20)
    t0 = time.time()
    count = lambda: (web.hosts().count(Q), web.hosts().count(F))
    nexts = lambda t: {s["id"]: s["next"] for s in hz.view(now=t)["sources"]}
    for dt in (0, 30, 60, 299):
        hz.round(now=t0 + dt)
    assert count() == (1, 1) and nexts(t0 + 299) == {"weather": None, "quakes": t0 + 300, "fires": t0 + 600, "gauges": None, "radio": None}
    hz.round(now=t0 + 300)
    assert count() == (2, 1)
    for dt in (330, 599):
        hz.round(now=t0 + dt)
    assert count() == (2, 1)
    hz.round(now=t0 + 600)
    assert count() == (3, 1)                                                                               # wildfires are set to every 20 minutes
    # "Fetch now" asks a source no more often than the source may be fetched (5 minutes for earthquakes, 10 for wildfire
    # outlines), whatever its setting, and the page is told when it may be pressed again
    out = hz.round(now=t0 + 601, force=["quakes", "fires"])
    assert out["fetched"] == ["fires"] and out["waiting"] == ["quakes"] and count() == (3, 2)
    assert nexts(t0 + 602) == {"weather": None, "quakes": t0 + 900, "fires": t0 + 1201, "gauges": None, "radio": None}
    out = hz.round(now=t0 + 899, force=["quakes", "fires"])
    assert out["fetched"] == [] and sorted(out["waiting"]) == ["fires", "quakes"] and count() == (3, 2)
    out = hz.round(now=t0 + 900, force=["quakes", "fires"])
    assert out["fetched"] == ["quakes"] and out["waiting"] == ["fires"] and count() == (4, 2) and nexts(t0 + 1201)["fires"] is None
    # the regular pace starts over from a fetch that was asked for
    for dt in (1200, 1500, 1800):
        hz.round(now=t0 + dt)
    assert count() == (7, 2)
    hz.round(now=t0 + 1801)
    assert count() == (7, 3)
    # a failing service is not asked more often either, by the clock or by the button
    web.answers[F] = urllib.error.URLError("timed out")
    for dt in (3001, 3100, 3600):
        hz.round(now=t0 + dt)
    assert web.hosts().count(F) == 4
    out = hz.round(now=t0 + 3600, force=["fires"])
    assert out["waiting"] == ["fires"] and web.hosts().count(F) == 4
    out = hz.round(now=t0 + 3601, force=["fires"])
    assert out["fetched"] == [] and out["waiting"] == [] and web.hosts().count(F) == 5 and hz.view()["sources"][2]["problems"] == ["services3.arcgis.com could not be reached: timed out."]


def test_the_distance_limit_and_the_limit_for_each_source(tmp_path):
    P, hz, ctx, web = bare(tmp_path)
    at = lambda km: BASE[0] + km / KM_PER_DEGREE
    web.answers["earthquake.usgs.gov"] = quakes(quake("zz1000a149", 3.1, at(149), -72.5), quake("zz1000a151", 3.2, at(151), -72.5), quake("zz1000a010", 3.3, at(10), -72.5),
                                               quake("zz1000a080", 3.4, at(-80), -72.5), quake("zz1000a900", 5.5, at(900), -72.5))
    on(hz, "quakes")
    hz.round()
    v = hz.view()
    assert [(t["id"], round(t["km"])) for t in sorted(v["things"], key=lambda t: t["km"])] == [("eq-zz1000a010", 10), ("eq-zz1000a080", 80), ("eq-zz1000a149", 149)]
    assert sorted(ctx.on_map) == ["eq-zz1000a010", "eq-zz1000a080", "eq-zz1000a149"] and v["sources"][1]["shown"] == 3 and v["area"]["from"] == "server"
    # a shorter limit: fetched again (not sooner than earthquakes may be fetched: 5 minutes after the last time), and what is now outside is taken away
    hz.set_conf({"area": {"km": 50}})
    hz.round(now=time.time() + 299)
    assert len(web.asked) == 1 and len(ctx.on_map) == 3
    hz.round(now=time.time() + 301)
    assert len(web.asked) == 2 and sorted(ctx.on_map) == ["eq-zz1000a010"] and sorted(ctx.drops) == ["eq-zz1000a080", "eq-zz1000a149"]
    # the limit for each source keeps the nearest
    hz.set_conf({"area": {"km": 500}, "most": 2})
    hz.round(now=time.time() + 700)
    by = {s["id"]: s for s in hz.view()["sources"]}
    assert sorted(ctx.on_map) == ["eq-zz1000a010", "eq-zz1000a080"] and by["quakes"]["notes"] == ["The nearest 2 of 4 are shown (the limit for each source)."]
    # a rectangle in place of the distance: no position is needed for it
    ctx.grants.remove("location:read")
    assert not hz.view()["area"]["ok"] and "enter a rectangle" in hz.view()["area"]["why"]
    hz.round(now=time.time() + 1400)
    assert len(web.asked) == 3 and {s["id"]: s for s in hz.view()["sources"]}["quakes"]["problems"] == [hz.view()["area"]["why"]]        # no area: nothing is asked
    hz.set_conf({"area": {"mode": "box", "box": {"w": -73, "s": at(140), "e": -72, "n": at(160)}}, "most": 200})
    hz.round(now=time.time() + 2000)
    assert len(web.asked) == 4 and sorted(ctx.on_map) == ["eq-zz1000a149", "eq-zz1000a151"] and hz.view()["area"] == {"ok": True, "why": "", "can_place": False, "placed": False, "from": "middle"}
    # a limit of 1: said in the singular
    hz.set_conf({"most": 1})
    hz.round(now=time.time() + 2400)
    assert len(web.asked) == 5 and len(ctx.on_map) == 1 and {s["id"]: s for s in hz.view()["sources"]}["quakes"]["notes"] == ["The nearest 1 of 2 is shown (the limit for each source)."]


def test_a_thing_is_taken_away_when_its_feed_no_longer_lists_it(tmp_path):
    P, hz, ctx, web = bare(tmp_path)
    now = time.time()
    web.answers["area="] = nws(nws_alert(1, "Flood Warning", "Severe", now=now), nws_alert(2, "Tornado Warning", "Extreme", now=now))
    web.answers["earthquake.usgs.gov"] = quakes(quake("zz1000aaaa", 4.6, 45.0, -72.5), quake("zz1000bbbb", 3.0, 44.4, -72.4))
    on(hz, "weather", "quakes")
    hz.round(now=now)
    flood, tornado = sorted(i for i in ctx.on_map if i.startswith("wx-"))[0], sorted(i for i in ctx.on_map if i.startswith("wx-"))[1]
    names = {ctx.on_map[i]["name"]: i for i in ctx.on_map}
    assert set(names) == {"Flood Warning", "Tornado Warning", "M 4.6 earthquake", "M 3.0 earthquake"} and ctx.drops == []
    # a drawing in its severity's color, with a stale time a little longer than the pace
    spec = ctx.on_map[names["Tornado Warning"]]
    assert spec["kind"] == "u-d-f" and spec["geometry"] == {"type": "Polygon", "coordinates": [SQUARE]} and spec["color"] == "#d6006e" and spec["stale"] == 10 * 60 + 300
    assert '<strokeColor value="%d"/>' % T._argb("#d6006e") in spec["xml"] and "Source: US National Weather Service. Fetched " in spec["remarks"]
    assert ctx.on_map[names["Flood Warning"]]["color"] == "#e02424" and ctx.on_map[names["M 4.6 earthquake"]]["kind"] == "a-u-G"
    # the next fetch: the tornado warning and one earthquake are no longer listed
    web.answers["area="] = nws(nws_alert(1, "Flood Warning", "Severe", now=now))
    web.answers["earthquake.usgs.gov"] = quakes(quake("zz1000aaaa", 4.6, 45.0, -72.5))
    n = len(ctx.puts)
    hz.round(now=now + 601)
    assert sorted(ctx.drops) == sorted([names["Tornado Warning"], names["M 3.0 earthquake"]]) and set(ctx.on_map) == {names["Flood Warning"], names["M 4.6 earthquake"]}
    assert [i for i, _ in ctx.puts[n:]] == [names["Flood Warning"], names["M 4.6 earthquake"]]                 # what is still listed is put again, to keep it
    assert {t["name"] for t in hz.view()["things"]} == {"Flood Warning", "M 4.6 earthquake"}
    # a feed that answers with nothing takes the rest away; a source switched off takes its things away at once
    web.answers["earthquake.usgs.gov"] = quakes()
    hz.round(now=now + 1202)
    assert names["M 4.6 earthquake"] in ctx.drops and set(ctx.on_map) == {names["Flood Warning"]}
    hz.set_conf({"sources": {"weather": {"on": False}}})
    assert ctx.on_map == {} and hz.view()["things"] == [] and flood != tornado


def test_a_warning_ends_by_itself_and_a_failed_fetch_keeps_things_for_a_while(tmp_path):
    P, hz, ctx, web = bare(tmp_path)
    S, first = pkg()[2], time.time()
    now = first
    web.answers["area="] = nws(nws_alert(1, "Flood Warning", now=now, ends=iso(now + 200)), nws_alert(2, "Wind Advisory", "Moderate", now=now, ends=iso(now + 86400)))
    on(hz, "weather")
    hz.round(now=now)
    short = next(i for i, s in ctx.on_map.items() if s["name"] == "Flood Warning")
    assert 195 <= ctx.on_map[short]["stale"] <= 200                                                           # never shown past its own end
    hz.round(now=now + 150)
    assert short in ctx.on_map and len(web.asked) == 1
    hz.round(now=now + 201)                                                                                   # between fetches: it has ended
    assert short not in ctx.on_map and ctx.drops == [short] and len(web.asked) == 1 and [t["name"] for t in hz.view()["things"]] == ["Wind Advisory"]
    # the service cannot be reached: said in plain words, and what was shown is put again for the time being
    for failure, words in ((urllib.error.URLError("timed out"), "api.weather.gov could not be reached: timed out."),
                           (urllib.error.HTTPError("https://api.weather.gov/x", 503, "Service Unavailable", {}, None), "api.weather.gov answered with an error (HTTP 503)."),
                           (urllib.error.HTTPError("https://api.weather.gov/x", 429, "Too Many Requests", {}, None), "api.weather.gov is limiting requests for now (HTTP 429). It will be tried again at the next fetch."),
                           (b"<html>busy</html>", "api.weather.gov sent an answer that could not be read."),
                           ({"type": "FeatureCollection"}, "api.weather.gov sent an answer without the expected list."),
                           (RuntimeError("The answer from api.weather.gov is larger than 16777216 bytes."), "The answer from api.weather.gov was too large to take.")):
        web.answers["area="] = failure
        now += 601
        n = len(ctx.puts)
        hz.round(now=now)
        w = hz.view()["sources"][0]
        assert w["problems"] == [words] and w["state"] == "problem" and w["have"] == 1 and w["held"] and len(ctx.puts) == n + 1 and ctx.puts[-1][1]["name"] == "Wind Advisory"
        # held, and saying so first: nobody reads an old warning as current
        said = ctx.puts[-1][1]["remarks"]
        assert said.startswith("Not confirmed since %s. Wind Advisory issued for Example County." % S.utc(first)) and S.utc(first).endswith(" UTC") and "Fetched" not in said
        assert said.endswith("Source: US National Weather Service.") and hz.view()["things"][0]["notes"] == ["Not confirmed since %s." % S.utc(first)]
    assert w["fetched"] is not None and abs(w["fetched"] - first) < 1 and now - first > 3000                  # the age of the last good fetch stays true
    # held for two hours, no longer: then it is taken away
    assert P.HOLD == 2 * 3600 and now + 601 * 5 < first + P.HOLD
    for later in (now + 601, now + 601 * 5):
        hz.round(now=later)
        assert len(ctx.on_map) == 1 and "Not confirmed since" in ctx.puts[-1][1]["remarks"]
    assert ctx.puts[-1][1]["stale"] == pytest.approx(first + P.HOLD - later, abs=1) and ctx.puts[-1][1]["stale"] < 600      # nor past the hold on a device's map
    hz.round(now=first + P.HOLD + 1)                                                                          # (no fetch is due at this moment)
    assert ctx.on_map == {} and hz.view()["things"] == [] and hz.view()["sources"][0]["problems"] and not hz.view()["sources"][0]["held"]
    # the service answers again: confirmed, and saying when it was fetched
    web.answers["area="] = nws(nws_alert(2, "Wind Advisory", "Moderate", ends=iso(now + 30 * 86400)))
    hz.round(now=first + P.HOLD + 602)
    w = hz.view()["sources"][0]
    assert len(ctx.on_map) == 1 and w["problems"] == [] and w["state"] == "ok" and not w["held"] and hz.view()["things"][0]["notes"] == []
    assert "Not confirmed" not in ctx.puts[-1][1]["remarks"] and "Source: US National Weather Service. Fetched " in ctx.puts[-1][1]["remarks"]


def test_each_note_and_problem_is_a_sentence_of_its_own(tmp_path):
    """The page's translator takes one text at a time: several notes or problems are sent as a list, never joined."""
    P, hz, ctx, web = bare(tmp_path)
    S, now = pkg()[2], time.time()
    # why a service could not be reached: with its reason, or without one (never an empty reason)
    assert P.plain(urllib.error.URLError("timed out"), "api.weather.gov") == "api.weather.gov could not be reached: timed out."
    for none in (urllib.error.URLError(""), urllib.error.URLError(socket.timeout()), TimeoutError(), OSError()):
        assert P.plain(none, "api.weather.gov") == "api.weather.gov could not be reached."
    # the gauges' names cannot be fetched: that, and why, are two notes
    web.answers["latest-continuous"] = ogc([reading("USGS-01000001", "00065", "4.21", 44.6, -72.4, now - 900)])
    web.answers["monitoring-locations"] = urllib.error.URLError("timed out")
    on(hz, "gauges")
    hz.round(now=now)
    g = {s_["id"]: s_ for s_ in hz.view()["sources"]}["gauges"]
    assert g["notes"] == ["The gauges' names could not be fetched, so gauges without a known name go by their numbers.", "api.waterdata.usgs.gov could not be reached: timed out."]
    assert g["problems"] == [] and [t["name"] for t in hz.view()["things"]] == ["Gauge USGS-01000001"]
    # a thing held from before a fetch that failed, which MeshFu would not put on the map either: two notes beside each other
    web.answers["latest-continuous"] = urllib.error.HTTPError("https://api.waterdata.usgs.gov/x", 503, "Service Unavailable", {}, None)

    def refuse(id, **spec):
        raise ValueError("That position is outside the map.")
    ctx.tak_put = refuse
    hz.round(now=now + 1801)
    g = {s_["id"]: s_ for s_ in hz.view()["sources"]}["gauges"]
    t, = hz.view()["things"]
    assert g["problems"] == ["api.waterdata.usgs.gov answered with an error (HTTP 503)."] and g["held"] and not t["on_map"]
    assert t["notes"] == ["Not confirmed since %s." % S.utc(now), "Not on the map: That position is outside the map."]


def test_a_warning_without_an_outline_is_a_marker_at_this_server_only_if_asked_for(tmp_path):
    P, hz, ctx, web = bare(tmp_path, here=(44.4567, -72.5432))
    now = time.time()
    zones = nws_alert(7, "Winter Storm Warning", "Severe", geometry=None, now=now)
    far = nws_alert(8, "Lake Wind Advisory", "Minor", geometry=None, now=now)
    web.answers["area="] = nws(nws_alert(1, "Flood Warning", now=now), zones, far)
    web.answers["point="] = nws(nws_alert(1, "Flood Warning", now=now), zones)
    on(hz, "weather")
    hz.round(now=now)
    assert len(web.asked) == 1 and "area=" in web.asked[0] and "VT" in web.asked[0].split("area=")[1].split(",") and "point" not in web.asked[0]       # the position is not sent
    assert [s["name"] for s in ctx.on_map.values()] == ["Flood Warning"]
    states = web.asked[0].split("area=")[1].replace(",", ", ")
    assert hz.view()["sources"][0]["notes"] == ["2 warnings for %s have no outline and are not on the map." % states]
    hz.set_conf({"sources": {"weather": {"here": True}}})
    hz.round(now=now + 301)
    assert len(web.asked) == 3 and web.asked[2].endswith("&point=44.46,-72.54")                              # to about 1 km, and only now
    marker = next(s for s in ctx.on_map.values() if s["name"] == "Winter Storm Warning")
    assert (marker["lat"], marker["lon"]) == (44.4567, -72.5432) and marker["kind"] == "a-u-G" and marker["color"] == "#e02424" and "geometry" not in marker
    assert marker["remarks"].startswith("In force at this server's position, and shown there: this warning has no outline.")
    assert len(ctx.on_map) == 2 and hz.view()["sources"][0]["notes"] == ["1 warning for %s has no outline and is not on the map." % states]
    kinds = {t["name"]: (t["shape"], t["km"]) for t in hz.view()["things"]}
    assert kinds["Winter Storm Warning"] == ("marker", 0.0) and kinds["Flood Warning"][0] == "outline" and 15 < kinds["Flood Warning"][1] < 20


def test_wildfires_and_gauges_end_to_end_on_the_stand_in(tmp_path):
    P, hz, ctx, web = bare(tmp_path)
    now = time.time()
    web.answers["services3.arcgis.com"] = dict(fires(fire("CEDAR RIDGE", {"type": "Polygon", "coordinates": [circle(44.3, -72.5, 4, 3000)]}),
                                                     fire("Far Away", {"type": "Polygon", "coordinates": [circle(47.5, -72.5, 4, 30)]}, fid="2026-XXABC-000200")),
                                               properties={"exceededTransferLimit": True})
    web.answers["latest-continuous"] = ogc([reading("USGS-01000001", "00065", "4.21", 44.6, -72.4, now - 900), reading("USGS-01000001", "00060", "1230", 44.6, -72.4, now - 900),
                                            reading("USGS-01000007", "00065", "1.1", 46.4, -72.4, now - 900)])
    web.answers["monitoring-locations"] = ogc([gauge_name("USGS-01000001", "MILL RIVER AT SPRINGFIELD, VT")])
    on(hz, "fires", "gauges")
    hz.round(now=now)
    notes = {s["id"]: s["notes"] for s in hz.view()["sources"]}
    assert notes["fires"] == ["The service has more outlines around the area than one answer holds: the largest were read."] and notes["gauges"] == []
    got = {s["name"]: s for s in ctx.on_map.values()}
    assert set(got) == {"Fire: Cedar Ridge", "Mill River At Springfield, VT"}                                    # what is beyond 150 km is left out
    f = got["Fire: Cedar Ridge"]
    assert f["kind"] == "u-d-f" and len(f["geometry"]["coordinates"][0]) == 200 and f["xml"].count("<link point=") == 200 and f["color"] == "#e8590c" and f["stale"] == 30 * 60 + 300
    assert "Size: 1,234 acres (499 ha)." in f["remarks"] and "Source: National Interagency Fire Center (WFIGS). Fetched " in f["remarks"]
    g = got["Mill River At Springfield, VT"]
    assert g["kind"] == "a-n-G-E-S" and "Stage 4.21 ft" in g["remarks"] and "Flow 1,230 ft³/s" in g["remarks"] and g["stale"] == 30 * 60 + 300
    for s in ctx.on_map.values():                                                # never friendly, never hostile; nobody can write to a hazard
        assert s["kind"] in ("u-d-f", "a-n-G-E-S") and "contact" not in s and len(s["remarks"]) <= 1000
    # the services are asked for a box widened to half degrees, never for the server's own position
    for u in web.asked:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)
        box = (q.get("geometry") or q.get("bbox"))[0]
        assert all(float(x) * 2 == int(float(x) * 2) for x in box.split(",")) and "44.5," not in u.replace(box, "")
    # the gauges' names are asked once, not at every fetch
    assert sum("monitoring-locations" in u for u in web.asked) == 1
    hz.round(now=now + 1801)
    assert sum("monitoring-locations" in u for u in web.asked) == 1 and sum("latest-continuous" in u for u in web.asked) == 2
    # a second page of readings is followed, on the same host only
    web.answers["latest-continuous"] = ogc([reading("USGS-01000001", "00065", "4.30", 44.6, -72.4, now)], more="https://api.waterdata.usgs.gov/ogcapi/v1/collections/latest-continuous/items?cursor=p2&f=json")
    web.answers["latest-continuous/items?cursor=p2"] = ogc([reading("USGS-01000008", "00065", "2.5", 44.7, -72.4, now)], more="https://example.org/steal?cursor=p3")
    hz.round(now=now + 3700)
    assert "example.org" not in web.hosts() and {"Mill River At Springfield, VT", "Gauge USGS-01000008"} <= {s["name"] for s in ctx.on_map.values()}


def test_weather_radio_alerts_are_markers_at_this_server_until_they_end(tmp_path):
    P, hz, ctx, web = bare(tmp_path)
    now = time.time()
    alert = {"t": now, "key": "radio|wx1|WXR|TOR|099001|1|KXXX/NWS", "kind": "same", "level": "urgent", "title": "Tornado Warning", "text": "Tornado Warning for Example County.", "radio": "wx1"}
    on(hz, "radio", keep=30)
    ctx.heard["alert"](None, dict(alert, kind="callsign", title="Watched callsign heard"))                    # another kind of alert: not a hazard
    assert ctx.puts == []
    ctx.heard["alert"](None, alert)
    (i, spec), = ctx.puts
    assert (spec["lat"], spec["lon"]) == BASE and spec["type"] == "a-u-G" and spec["color"] == "#e02424" and spec["name"] == "Tornado Warning" and 890 <= spec["stale"] <= 900
    assert "Tornado Warning for Example County." in spec["remarks"] and "Source: this server's weather radio receiver." in spec["remarks"] and "Fetched" not in spec["remarks"]
    assert web.asked == [] and ctx.emitted == ["changed"]
    t = hz.view()["things"][0]
    assert t["kind"] == "Weather radio alert" and t["km"] == 0 and abs(t["until"] - (now + 1800)) < 2 and t["on_map"]
    # it outlasts a restart, is put again while it lasts, and goes when it ends
    again = P.Hazards(ctx, get=web)
    assert list(again.state["radio"]["things"]) == [i]
    again.round(now=now + 700)
    assert len(ctx.puts) == 2 and ctx.puts[1][0] == i
    again.round(now=now + 1790)
    assert 10 <= ctx.puts[-1][1]["stale"] <= 11                                                               # never past the alert's own end
    again.round(now=now + 1801)
    assert ctx.drops == [i] and again.view()["things"] == [] and ctx.on_map == {}
    # an end time the alert carries wins over the setting; without a position it is listed, not placed
    ctx.here = None
    ctx.heard["alert"](None, dict(alert, key="other", t=time.time(), expires=time.time() + 120))       # (the plugin as it runs now: the one started last)
    v = again.view()
    assert len(v["things"]) == 1 and not v["things"][0]["on_map"] and v["things"][0]["notes"] == ["Not on the map: this server's position is not known."] and v["sources"][4]["id"] == "radio"
    assert v["sources"][4]["problems"] == ["This server's position is not known, so a weather radio alert cannot be put on the map: allow Hazards to TAK to read it %s, or give this server a position (Settings, Location)." % PERMISSIONS]
    assert abs(v["things"][0]["until"] - (time.time() + 120)) < 2 and ctx.on_map == {}
    ctx.grants.remove("alerts:read")
    assert again.view()["sources"][4]["problems"] == ["Allow Hazards to TAK to read alerts first %s." % PERMISSIONS] + v["sources"][4]["problems"]      # two problems: two entries


def test_settings_are_checked(tmp_path):
    P, hz, ctx, web = bare(tmp_path)
    before = hz.conf()
    for bad in ("x", [], {"nosuch": 1}, {"most": 0}, {"most": 401}, {"most": 2.5}, {"most": True}, {"most": "20"}, {"area": "big"}, {"area": {"km": 5}}, {"area": {"km": 501}},
                {"area": {"km": "far"}}, {"area": {"mode": "circle"}}, {"area": {"mode": "box"}}, {"area": {"shape": 1}}, {"area": {"box": [1, 2, 3, 4]}},
                {"area": {"box": {"w": -72, "s": 44, "e": -73, "n": 45}}}, {"area": {"box": {"w": -73, "s": 45, "e": -72, "n": 44}}}, {"area": {"box": {"w": -73, "s": 44, "e": -72}}},
                {"area": {"box": {"w": -100, "s": 44, "e": -72, "n": 45}}}, {"area": {"box": {"w": -73, "s": 20, "e": -72, "n": 45}}}, {"area": {"box": {"w": -190, "s": 44, "e": -72, "n": 45}}},
                {"area": {"box": {"w": float("nan"), "s": 44, "e": -72, "n": 45}}}, {"sources": []}, {"sources": {"volcano": {"on": True}}}, {"sources": {"quakes": "on"}},
                {"sources": {"quakes": {"on": "yes"}}}, {"sources": {"quakes": {"on": 1}}}, {"sources": {"quakes": {"minutes": 4}}}, {"sources": {"quakes": {"minutes": 1441}}},
                {"sources": {"quakes": {"minutes": 7.5}}}, {"sources": {"fires": {"minutes": 9}}}, {"sources": {"quakes": {"feed": "all_month"}}}, {"sources": {"quakes": {"feed": 5}}},
                {"sources": {"fires": {"feed": "2.5_day"}}}, {"sources": {"radio": {"minutes": 10}}}, {"sources": {"radio": {"keep": 4}}}, {"sources": {"radio": {"keep": 721}}},
                {"sources": {"weather": {"here": "yes"}}}, {"sources": {"quakes": {"on": True, "color": "red"}}}, {"most": 50, "sources": {"quakes": {"minutes": 1}}}):
        with pytest.raises(P.HazardError):
            hz.set_conf(bad)
        assert hz.conf() == before                                                # refused whole: nothing of it is kept
    for bad, words in (({"sources": {"quakes": {"on": "yes"}}}, "Enabled must be true or false."), ({"sources": {"weather": {"here": 1}}}, "Enabled must be true or false."),
                       ({"sources": []}, "Send the sources as an object."), ({"area": {"box": [1, 2, 3, 4]}}, "Enter the rectangle's west, south, east and north edges in degrees."),
                       ({"area": {"box": {"w": -73, "s": 44, "e": -72}}}, "Enter the rectangle's west, south, east and north edges in degrees: west and east from -180 to 180, south and north from -90 to 90.")):
        with pytest.raises(P.HazardError) as e:
            hz.set_conf(bad)
        assert str(e.value) == words
    c = hz.set_conf({"most": 50, "area": {"mode": "box", "km": 80, "box": {"w": -73.123456, "s": 44, "e": -72, "n": 45}},
                     "sources": {"quakes": {"on": True, "minutes": 5, "feed": "4.5_week"}, "radio": {"on": True, "keep": 90}, "weather": {"here": True}}})
    assert c["most"] == 50 and c["area"] == {"mode": "box", "km": 80, "box": [-73.1235, 44, -72, 45]} and c["sources"]["quakes"] == {"on": True, "minutes": 5, "feed": "4.5_week"}
    assert c["sources"]["radio"] == {"on": True, "keep": 90} and c["sources"]["weather"] == {"on": False, "minutes": 10, "here": True} and hz.conf() == c
    assert P.Hazards(ctx, get=web).conf() == c                                    # kept in the plugin's own database
    assert hz.set_conf({"area": {"mode": "around"}})["area"]["box"] == [-73.1235, 44, -72, 45] and hz.set_conf({"area": {"box": None}})["area"]["box"] is None


def test_the_loop_looks_again_only_while_it_may(tmp_path):
    P, hz, ctx, web = bare(tmp_path, Web(**{"earthquake.usgs.gov": quakes(quake("zz1000aaaa", 4.6, 45.0, -72.5))}))
    on(hz, "quakes")
    waits, real = [], asyncio.sleep

    async def sleep(s):
        waits.append(s)
        await real(0)
        if len(waits) == 2:
            hz.auto = False                                                       # as a test does: the next look is skipped
        if len(waits) > 3:
            raise asyncio.CancelledError
    P.asyncio.sleep = sleep
    try:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(hz._loop())
    finally:
        P.asyncio.sleep = real
    assert waits == [P.TICK] * 4 and P.TICK == 30 and len(web.asked) == 1 and ctx.emitted == ["changed"]      # the second look found nothing due; the third did not look
    # stopping takes what is shown off the maps while that is still allowed; a disabled plugin's things lapse by their stale time
    assert len(ctx.on_map) == 1
    hz.stop()
    assert ctx.on_map == {} and hz.state["quakes"]["shown"] == set()


# ---- inside MeshFu, with stand-in TAK devices
def sa(uid, callsign, lat=44.5, lon=-72.5):
    """A device's own position report, as a TAK app sends it."""
    return ('<?xml version="1.0" encoding="UTF-8"?><event version="2.0" uid="%s" type="a-f-G-U-C" how="m-g" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2099-01-01T00:00:00Z">'
            '<point lat="%s" lon="%s" hae="400" ce="5" le="5"/><detail><takv os="34" version="5.2.0.6 (abc).1719" device="EXAMPLE PHONE" platform="ATAK-CIV"/>'
            '<contact endpoint="*:-1:stcp" callsign="%s"/><uid Droid="%s"/><__group role="Team Member" name="Cyan"/><status battery="87"/><track course="12.5" speed="1.2"/></detail></event>'
            % (uid, lat, lon, callsign, callsign)).encode()


class Device:
    """A stand-in TAK device: a plain connection to this machine."""

    def __init__(self, port):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.buf = b""

    def send(self, xml):
        self.s.sendall(xml)

    def read(self, wait=0.6):
        """Everything that arrives within the wait, as a list of events."""
        end = time.time() + wait
        try:
            while time.time() < end:
                self.s.settimeout(max(0.05, end - time.time()))
                got = self.s.recv(65536)
                if not got:
                    break
                self.buf += got
        except (socket.timeout, OSError):
            pass
        out, self.buf = self.buf.split(b"</event>")[:-1], b""
        return out

    def close(self):
        self.s.close()


def start(path, optional=OPTIONAL):
    """MeshFu with the plugin enabled and those optional permissions allowed; the plugin's own loop is held, so that a
    test decides when a round happens."""
    with TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok"))) as c0:
        assert c0.put("/api/plugins/v2/tak-hazards", json={"enabled": True, "optional": optional}, headers=H).json()["enabled"]
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    hz = c.app.state.phost.ctxs["tak-hazards"].hazards
    hz.auto = False
    web = Web()
    hz._get = web
    return c, hz, web


def test_tak_devices_receive_a_warning_as_a_drawing_and_an_earthquake_as_a_marker(tmp_path):
    c, hz, web = start(tmp_path)
    try:
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()                 # a free port, asked from the system
        c.put("/api/plugins/takdevices", json={"enabled": True}, headers=H)
        assert "Listening" in c.put("/api/tak", json={"files": {"on": False}, "serve": {"on": True, "port": port}}, headers=H).json()["note"]["serve"]
        assert c.put("/api/location", json={"lat": BASE[0], "lon": BASE[1], "name": "Base"}, headers=H).status_code == 200
        a = Device(port)
        a.send(sa("ANDROID-a", "Alpha"))
        time.sleep(0.5); a.read()
        # enabled, every source off: nothing is asked and the devices get nothing
        v = c.get("/api/tak-hazards", headers=H).json()
        assert all(s_["state"] == "off" for s_ in v["sources"]) and v["things"] == [] and v["area"]["ok"] and v["area"]["placed"]
        assert c.post("/api/tak-hazards/fetch", headers=H).status_code == 409 and hz.round()["fetched"] == [] and web.asked == [] and a.read(0.3) == []
        assert c.get("/api/tak", headers=H).json()["things"] == []
        # two sources on, fetched now
        now = time.time()
        web.answers["area="] = nws(nws_alert(1, "Flood Warning", "Severe", now=now), nws_alert(2, "Far Warning", "Minor", now=now, geometry={"type": "Polygon", "coordinates": [[[q[0], q[1] - 6] for q in SQUARE]]}))
        web.answers["earthquake.usgs.gov"] = quakes(quake("zz1000aaaa", 4.6, 45.0, -72.5), quake("zz1000far0", 5.0, 10.0, 10.0))
        v = c.put("/api/tak-hazards", json={"sources": {"weather": {"on": True}, "quakes": {"on": True}}}, headers=H).json()
        assert [s_["state"] for s_ in v["sources"][:2]] == ["waiting", "waiting"] and web.asked == []
        out = c.post("/api/tak-hazards/fetch", headers=H).json()
        assert out["fetched"] == ["weather", "quakes"] and len(web.asked) == 2
        got = b"".join(a.read(1.0))
        assert got.count(b"<event ") == 2 and b"Far Warning" not in got and b"zz1000far0" not in got
        drawing = next(e for e in got.split(b"<event ") if b"Flood Warning" in e)
        assert b'uid="meshfu-tak-hazards-wx-' in drawing and b'type="u-d-f"' in drawing and drawing.count(b"<link point=") == 5 and b'<link point="44.1000000,-72.6000000"/>' in drawing
        assert b'<strokeColor value="%d"/>' % T._argb("#e02424") in drawing and b'callsign="Flood Warning"' in drawing and b"Turn around, don&apos;t drown." in drawing.replace(b"'", b"&apos;")
        assert b"Source: US National Weather Service. Fetched " in drawing
        marker = next(e for e in got.split(b"<event ") if b"earthquake" in e)
        assert b'uid="meshfu-tak-hazards-eq-zz1000aaaa"' in marker and b'type="a-u-G"' in marker and b'lat="45.0000000" lon="-72.5000000"' in marker
        assert b'callsign="M 4.6 earthquake"' in marker and b"Magnitude 4.6 (ml). Depth 12.3 km." in marker and b'<color argb="%d"/>' % T._argb("#f08c00") in marker
        assert b"endpoint" not in marker and b"a-f-" not in marker.split(b"<link uid=")[0] and b"a-h-" not in got       # nobody's friend or foe, and not to be written to
        assert c.get("/api/tak", headers=H).json()["things"] == [{"plugin": "tak-hazards", "things": 2, "contacts": 0}]
        # the page's list: what, kind, distance, since when, until when
        v = out["view"]
        rows = {t["name"]: t for t in v["things"]}
        assert set(rows) == {"Flood Warning", "M 4.6 earthquake"} and rows["Flood Warning"]["kind"] == "Weather warning" and rows["Flood Warning"]["shape"] == "outline"
        assert 20 < rows["Flood Warning"]["km"] < 23 and abs(rows["Flood Warning"]["until"] - (now + 7200)) < 2 and abs(rows["Flood Warning"]["since"] - (now - 300)) < 2
        assert rows["M 4.6 earthquake"]["shape"] == "marker" and 55 < rows["M 4.6 earthquake"]["km"] < 56 and rows["M 4.6 earthquake"]["until"] is None
        by = {s_["id"]: s_ for s_ in v["sources"]}
        assert by["weather"]["state"] == "ok" and by["weather"]["shown"] == 1 and abs(by["weather"]["fetched"] - time.time()) < 10 and by["weather"]["problems"] == [] and by["weather"]["notes"] == []
        # a device that connects later gets them too
        late = Device(port)
        got_late = b"".join(late.read(1.0))
        assert b"meshfu-tak-hazards-wx-" in got_late and b"meshfu-tak-hazards-eq-zz1000aaaa" in got_late
        late.close(); time.sleep(0.3); a.read()
        # a weather radio alert MeshFu raises (as it does for its weather radio receiver): a marker at this server; nothing is fetched for it
        assert c.put("/api/tak-hazards", json={"sources": {"radio": {"on": True}}}, headers=H).status_code == 200
        c.app.state.upkeep.alert("radio|wx1|callsign", "callsign", "attention", "Watched callsign heard", "N0CALL was heard on wx1.", "wx1", None)        # another kind of alert: not a hazard
        c.app.state.upkeep.alert("radio|wx1|WXR|TOR|099001|1|KXXX/NWS", "same", "urgent", "Tornado Warning",
                                 "Tornado Warning for Example County until 14:30. From the National Weather Service (KXXX/NWS).", "wx1", "KXXX/NWS")
        got = b"".join(a.read(1.5))
        assert got.count(b"<event ") == 1 and b'uid="meshfu-tak-hazards-radio-' in got and b'callsign="Tornado Warning"' in got and b'type="a-u-G"' in got
        assert b'lat="44.5000000" lon="-72.5000000"' in got and b"Heard on weather radio" in got and b"Watched callsign" not in got and len(web.asked) == 2
        assert c.put("/api/tak-hazards", json={"sources": {"radio": {"on": False}}}, headers=H).status_code == 200
        assert b'<link uid="meshfu-tak-hazards-radio-' in b"".join(a.read(1.0))                                # switched off: taken away
        # "Fetch now" again at once: no more often than earthquakes may be fetched, and the page is told when it may be pressed again
        out = c.post("/api/tak-hazards/fetch", json={"source": "quakes"}, headers=H).json()
        assert out["fetched"] == [] and out["waiting"] == ["quakes"] and len(web.asked) == 2
        again_at = {s_["id"]: s_["next"] for s_ in out["view"]["sources"]}
        assert 290 < again_at["quakes"] - time.time() <= 300 and 290 < again_at["weather"] - time.time() <= 300 and again_at["fires"] is None and again_at["radio"] is None
        assert c.post("/api/tak-hazards/fetch", json={"source": "radio"}, headers=H).status_code == 400 and c.post("/api/tak-hazards/fetch", json={"source": "fires"}, headers=H).status_code == 409
        # the warning leaves the feed: it is taken off the devices' maps
        web.answers["area="] = nws()
        hz.round(now=time.time() + 601)
        got = b"".join(a.read(1.0))
        gone = next(e for e in got.split(b"<event ") if b"t-x-d-d" in e)
        assert b'<link uid="meshfu-tak-hazards-wx-' in gone and b"__forcedelete" in gone and got.count(b"t-x-d-d") == 1
        assert b'uid="meshfu-tak-hazards-eq-zz1000aaaa"' in got                                               # the earthquake is still listed: put again
        # who may do what: reading for viewers, fetching for operators, settings for administrators
        for name, role in (("vic", "viewer"), ("olga", "operator")):
            c.post("/api/accounts", json={"name": name, "role": role, "password": "a long password"}, headers=H)
        vic, olga = TestClient(c.app), TestClient(c.app)
        assert vic.post("/api/login", json={"name": "vic", "password": "a long password"}).status_code == 200 and olga.post("/api/login", json={"name": "olga", "password": "a long password"}).status_code == 200
        assert vic.get("/api/tak-hazards").status_code == 200 and vic.post("/api/tak-hazards/fetch", json={}).status_code == 403 and vic.put("/api/tak-hazards", json={"most": 5}).status_code == 403
        assert olga.post("/api/tak-hazards/fetch", json={}).status_code == 200 and olga.put("/api/tak-hazards", json={"most": 5}).status_code == 403
        assert TestClient(c.app).get("/api/tak-hazards").status_code in (401, 403)
        assert c.put("/api/tak-hazards", json={"most": 0}, headers=H).status_code == 400 and c.put("/api/tak-hazards", json={"sources": {"fires": {"minutes": 5}}}, headers=H).status_code == 400
        # switched off: off the devices' maps at once
        a.read()
        assert c.put("/api/tak-hazards", json={"sources": {"quakes": {"on": False}}}, headers=H).status_code == 200
        assert b'<link uid="meshfu-tak-hazards-eq-zz1000aaaa"' in b"".join(a.read(1.0)) and c.get("/api/tak", headers=H).json()["things"] == []
        # the plugin disabled in the Plugin manager: what it shows goes at once (MeshFu does that), and its page is gone
        assert c.put("/api/tak-hazards", json={"sources": {"quakes": {"on": True}}}, headers=H).status_code == 200
        assert "quakes" in hz.round(now=time.time() + 3000)["fetched"] and b'uid="meshfu-tak-hazards-eq-zz1000aaaa"' in b"".join(a.read(1.0))
        assert c.put("/api/plugins/v2/tak-hazards", json={"enabled": False}, headers=H).json()["enabled"] is False
        got = b"".join(a.read(1.0))
        assert b"t-x-d-d" in got and b'<link uid="meshfu-tak-hazards-eq-zz1000aaaa"' in got and c.get("/api/tak", headers=H).json()["things"] == []
        assert c.get("/api/tak-hazards", headers=H).status_code == 404 and hz._task is None and not hz.alive
        a.close()
        c.put("/api/tak", json={"serve": {"on": False}}, headers=H)
    finally:
        c.__exit__(None, None, None)


def test_inside_meshfu_nothing_is_fetched_while_dark_or_without_the_permission(tmp_path):
    c, hz, web = start(tmp_path, optional=["location:read", "internet:fetch@earthquake.usgs.gov"])
    try:
        assert c.put("/api/location", json={"lat": BASE[0], "lon": BASE[1], "name": "Base"}, headers=H).status_code == 200
        web.answers["earthquake.usgs.gov"] = quakes(quake("zz1000aaaa", 4.6, 45.0, -72.5))
        web.answers["area="] = nws(nws_alert(1))
        v = c.put("/api/tak-hazards", json={"sources": {"weather": {"on": True}, "quakes": {"on": True}, "radio": {"on": True}}}, headers=H).json()
        by = {s["id"]: s for s in v["sources"]}
        assert by["weather"]["problems"] == ["Allow Hazards to TAK to reach api.weather.gov first %s." % PERMISSIONS] and by["quakes"]["problems"] == []
        assert by["radio"]["problems"] == ["Allow Hazards to TAK to read alerts first %s." % PERMISSIONS]
        assert c.post("/api/dark", json={"on": True}, headers=H).status_code == 200
        assert c.post("/api/tak-hazards/fetch", headers=H).status_code == 409 and hz.round(force=["quakes", "weather"])["dark"] and web.asked == []
        assert c.get("/api/tak-hazards", headers=H).json()["dark"] is True and c.get("/api/tak", headers=H).json()["things"] == []
        assert c.post("/api/dark", json={"on": False}, headers=H).status_code == 200
        out = c.post("/api/tak-hazards/fetch", headers=H).json()
        assert out["fetched"] == ["quakes"] and web.hosts() == ["earthquake.usgs.gov"]                       # the host that was not allowed is never asked
        assert c.get("/api/tak", headers=H).json()["things"] == [{"plugin": "tak-hazards", "things": 1, "contacts": 0}]
        # without the permission to read alerts, a weather radio alert does not reach the plugin
        c.app.state.upkeep.alert("radio|wx1|WXR|TOR|099001|1|KXXX/NWS", "same", "urgent", "Tornado Warning", "Tornado Warning for Example County.", "wx1", "KXXX/NWS")
        time.sleep(0.5)
        assert c.get("/api/tak", headers=H).json()["things"] == [{"plugin": "tak-hazards", "things": 1, "contacts": 0}] and hz.state["radio"]["things"] == {}
        # the real ctx.fetch refuses a host that was not allowed, too (what the plugin would run into without its own check)
        ctx = c.app.state.phost.ctxs["tak-hazards"]
        with pytest.raises(Exception) as e:
            ctx.fetch("https://alerts.example.org/active")
        assert e.type.__name__ == "PermissionDenied"
        P = sys.modules[type(hz).__module__]
        assert "did not allow the request to alerts.example.org" in P.plain(e.value, "alerts.example.org")
    finally:
        c.__exit__(None, None, None)


def test_in_a_process_of_its_own_it_answers_and_shows_a_weather_radio_alert(tmp_path):
    """High-security mode: the plugin runs in its own process and reaches MeshFu only through ctx. No source that is
    fetched is switched on here, and no host is allowed: there is no stand-in for the internet in another process."""
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c0:
        assert c0.put("/api/plugins/v2/mode", json={"mode": "high"}, headers=H).json()["mode"] == "high"
        assert c0.put("/api/plugins/v2/tak-hazards", json={"enabled": True, "optional": ["location:read", "alerts:read"]}, headers=H).json()["enabled"]
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        assert "tak-hazards" not in c.app.state.phost.ctxs                        # not inside MeshFu
        assert c.put("/api/location", json={"lat": BASE[0], "lon": BASE[1], "name": "Base"}, headers=H).status_code == 200

        def until(fn, seconds=20):
            end = time.time() + seconds
            while time.time() < end:
                got = fn()
                if got:
                    return got
                time.sleep(0.2)
            return fn()
        assert until(lambda: c.get("/api/tak-hazards", headers=H).status_code == 200)
        v = c.get("/api/tak-hazards", headers=H).json()
        assert [s["state"] for s in v["sources"]] == ["off"] * 5 and v["things"] == [] and v["area"]["ok"] and not any(s["allowed"] for s in v["sources"] if s["host"])
        assert c.put("/api/tak-hazards", json={"most": 0}, headers=H).status_code == 400 and c.post("/api/tak-hazards/fetch", headers=H).status_code == 409
        v = c.put("/api/tak-hazards", json={"sources": {"radio": {"on": True, "keep": 30}}}, headers=H).json()
        assert v["sources"][4]["id"] == "radio" and v["sources"][4]["state"] == "ok" and v["sources"][4]["allowed"] and v["sources"][4]["problems"] == []
        c.app.state.upkeep.alert("radio|wx1|WXR|TOR|099001|1|KXXX/NWS", "same", "urgent", "Tornado Warning", "Tornado Warning for Example County.", "wx1", "KXXX/NWS")
        assert until(lambda: c.get("/api/tak", headers=H).json()["things"] == [{"plugin": "tak-hazards", "things": 1, "contacts": 0}])
        t, = c.get("/api/tak-hazards", headers=H).json()["things"]
        assert t["name"] == "Tornado Warning" and t["kind"] == "Weather radio alert" and t["on_map"] and t["km"] == 0
        assert c.put("/api/tak-hazards", json={"sources": {"radio": {"on": False}}}, headers=H).status_code == 200
        assert until(lambda: c.get("/api/tak", headers=H).json()["things"] == [])
