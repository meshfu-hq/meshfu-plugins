"""Places' newer sources: the builder's readers for OpenStreetMap's emergency tags and named features, Statistics Canada,
NCES, GNIS, NREL's stations and the gauge services (all from small made-up samples, no network), Overture's places kept
off until chosen, and the stream gauges' readings (fetched only when allowed and online, from stand-in answers)."""
import gzip, io, json, sqlite3, threading, time, types, zipfile

import pytest

from test_places import H, builder, client, pkg, shapes  # noqa: F401  (client is a fixture)


def zipped(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, text in files.items():
            z.writestr(name, text.encode("cp1252") if isinstance(text, str) else text)
    return str(path)


def test_area_codes_and_kinds_known_to_the_plugin():
    B = builder()
    _P, K = pkg()
    assert B.area_of("US-VT") == ("US", "VT", "Vermont") and B.area_of("vt") == ("US", "VT", "Vermont")
    assert B.area_of("CA-NB") == ("CA", "NB", "New Brunswick")
    with pytest.raises(ValueError):
        B.area_of("XX-ZZ")
    named = set(B.OVERTURE_KINDS.values()) | set(B.GNIS_KINDS.values()) | {k for k, _f in B.AFDC_FUELS.values()}
    assert named <= set(K.KINDS) and "gauge" in K.KINDS and "care_home" in K.KINDS   # the builder names only kinds the plugin knows
    assert {K.KINDS[k][1] for k in ("aed", "hydrant", "ev_charging", "library", "summit", "gauge")} == {"equipment", "hydrants", "charging", "community", "features", "gauges"}
    assert 0.85 <= B.OVERTURE_MIN_CONFIDENCE <= 0.95


def test_openstreetmap_emergency_tags_and_named_features():
    B = builder()
    k = B.osm_kind
    assert (k({"emergency": "defibrillator"}), k({"emergency": "fire_hydrant"}), k({"emergency": "suction_point"}), k({"emergency": "siren"})) == \
        ("aed", "hydrant", "fire_water", "siren")
    assert k({"emergency": "phone"}) == "emergency_phone" and k({"emergency": "lifeguard"}) == "lifeguard" and k({"amenity": "police", "emergency": "yes"}) == "police"
    assert k({"amenity": "charging_station"}) == "ev_charging" and k({"amenity": "library"}) == "library" and k({"amenity": "food_bank"}) == "food_bank"
    assert k({"natural": "peak", "name": "Example Mountain"}) == "summit" and k({"natural": "peak"}) is None       # only named features
    assert k({"waterway": "waterfall", "name": "Example Falls"}) == "falls" and k({"mountain_pass": "yes", "name": "Example Gap"}) == "gap"
    assert k({"natural": "spring", "name": "Example Spring"}) == "spring" and k({"natural": "spring", "drinking_water": "yes"}) == "water"
    row = B.osm_row("summit", {"natural": "peak", "name": "Example Mountain", "ele": "1339"}, 44.5, -72.8, "VT")
    assert row["note"] == "Elevation 1339 m (4393 ft)"
    assert B.osm_row("landmark", {"natural": "cliff", "name": "Example Cliff"}, 44, -72, "VT")["note"] == "Cliff"
    assert B.addr("1 Example St", "Moncton", "NB", "e1a2b3") == "1 Example St, Moncton NB E1A 2B3"       # a postal code kept whole


def test_statistics_canada(tmp_path):
    B = builder()
    odhf = zipped(tmp_path / "ODHF_v1.1.zip", {"ODHF_v1.1/odhf_v1.1.csv":
        "index,facility_name,source_facility_type,odhf_facility_type,provider,unit,street_no,street_name,postal_code,city,province,source_format_str_address,CSDname,CSDuid,Pruid,latitude,longitude\n"
        "1,Example Regional Hospital,hospital,Hospitals,x,,100,example rd,E1A 2B3,moncton,nb,,,,13,46.1,-64.8\n"
        "2,Example Manor,nursing,Nursing and residential care facilities,x,,,,,moncton,nb,,,,13,46.11,-64.81\n"
        "3,Example Clinic,clinic,Ambulatory health care services,x,,,,,toronto,on,,,,35,43.6,-79.4\n"
        "4,No Position Clinic,clinic,Ambulatory health care services,x,,,,,moncton,nb,,,,13,,\n"})
    rows = B.read_odhf(odhf, "NB")
    assert [(r["kind"], r["name"]) for r in rows] == [("hospital", "Example Regional Hospital"), ("care_home", "Example Manor")]
    assert rows[0]["address"] == "100 Example Rd, Moncton NB E1A 2B3" and rows[0]["source"] == "statcan-odhf"
    odef = zipped(tmp_path / "ODEF_v2.1.zip", {"ODEF_v2.1_EN/ODEF_v2_1.csv":
        "Index,Source_ID,Facility_Name,Facility_Type,Authority_Name,ISCED010,ISCED020,ISCED1,ISCED2,ISCED3,ISCED4Plus,OLMS_Status,Full_Addr,Unit,Street_No,Street_Name,City,Prov_Terr,Postal_Code,PRUID,CSDNAME,CSDUID,Longitude,Latitude,Geo_Source,Provider,CMANAME,CMAUID\n"
        "a,1,École Exemple,Public,,..,0,1,0,0,0,1,,,1,rue exemple,Dieppe,NB,E1A1A1,13,,,-64.7,46.08,x,x,,\n"
        "b,2,Example College,Public,,..,0,0,0,0,1,1,,,2,college st,Moncton,NB,E1A1A2,13,,,-64.78,46.09,x,x,,\n"})
    assert [(r["kind"], r["name"]) for r in B.read_odef(odef, "NB")] == [("school", "École Exemple"), ("college", "Example College")]
    odcaf = zipped(tmp_path / "ODCAF_V1.0.zip", {
        "ODCAF_V1.0/Data_Sources.csv": "Provider,Source\nx,y\n",          # in a folder named after the database: not this one
        "ODCAF_V1.0/ODCAF_v1.0.csv":
        "Index,Facility_Name,Source_Facility_Type,ODCAF_Facility_Type,Provider,Unit,Street_No,Street_Name,Postal_Code,City,Prov_Terr,Source_Format_Address,CSD_Name,CSDUID,PRUID,Latitude,Longitude\n"
        "1,Example Public Library,..,library or archives,x,..,1,main st,E1A 1A3,moncton,nb,,,,13,46.09,-64.77\n"
        "2,Example Museum,..,museum,x,..,..,..,..,saint john,nb,,,,13,45.27,-66.06\n"
        "3,Example Festival,..,festival site,x,..,..,..,..,moncton,nb,,,,13,46.1,-64.8\n"})
    rows = B.read_odcaf(odcaf, "NB")
    assert [(r["kind"], r["name"]) for r in rows] == [("library", "Example Public Library"), ("culture", "Example Museum")]
    assert rows[1]["address"] == "Saint John NB"


def test_nces_gnis_and_fuel_stations(tmp_path):
    B = builder()
    public = zipped(tmp_path / "EDGE_GEOCODE_PUBLICSCH_2425.zip", {"EDGE_GEOCODE_PUBLICSCH_2425.TXT":
        "500000100001|5000001|Example Elementary School|50|1 School St|Exampleton|VT|05999|50|50999|Example County|42|43.50|-73.00|x|x|x|x|x|x|x|x|2024-2025\n"
        "330000100001|3300001|Elsewhere School|33|1 Main St|Concord|NH|03301|33|33013|Merrimack County|12|43.2|-71.5|x|x|x|x|x|x|x|x|2024-2025\n"})
    rows = B.read_nces(public, "public", "VT")
    assert [(r["kind"], r["name"], r["address"]) for r in rows] == [("school", "Example Elementary School", "1 School St, Exampleton VT 05999")]
    post = zipped(tmp_path / "EDGE_GEOCODE_POSTSECSCH_2526.zip", {"EDGE_GEOCODE_POSTSECSCH_2526.TXT":
        "999999|Example State College|1 College Rd|Exampleton|VT|05998|50|50999|Example County|12|43.51|-73.01|x|x|x|x|x|x|x|x|2025-2026\n"})
    assert [(r["kind"], r["source"]) for r in B.read_nces(post, "postsec", "VT")] == [("college", "nces-postsec")]

    cols = ("feature_id|feature_name|feature_class|state_name|state_numeric|county_name|county_numeric|map_name|date_created|date_edited|bgn_type|"
            "bgn_authority|bgn_date|prim_lat_dms|prim_long_dms|prim_lat_dec|prim_long_dec|source_lat_dms|source_long_dms|source_lat_dec|source_long_dec").split("|")

    def line(**v):
        return "|".join(str(v.get(c, "")) for c in cols)
    text = "\n".join(["|".join(cols),
                      line(feature_id=1, feature_name="Example Mountain", feature_class="Summit", state_name="Vermont", date_created="01/02/1980",
                           date_edited="03/04/2026", prim_lat_dec=44.5, prim_long_dec=-72.8),
                      line(feature_id=2, feature_name="Example Cliff", feature_class="Cliff", state_name="Vermont", date_created="01/02/1980", prim_lat_dec=44.6, prim_long_dec=-72.7),
                      line(feature_id=3, feature_name="Example Brook", feature_class="Stream", state_name="Vermont", prim_lat_dec=44.4, prim_long_dec=-72.9),
                      line(feature_id=4, feature_name="Elsewhere Peak", feature_class="Summit", state_name="New Hampshire", prim_lat_dec=44.2, prim_long_dec=-71.3)]) + "\n"
    gnis = zipped(tmp_path / "DomesticNames_VT_Text.zip", {"Text/DomesticNames_VT.txt": ("\ufeff" + text).encode("utf-8")})
    rows, as_of = B.read_gnis(gnis, "Vermont")
    assert [(r["kind"], r["name"], r["note"], r["ref"]) for r in rows] == [("summit", "Example Mountain", "", "gnis:1"), ("landmark", "Example Cliff", "Cliff", "gnis:2")]
    assert as_of == "2026-03-04"

    afdc = ("Fuel Type Code,Station Name,Street Address,City,State,ZIP,Station Phone,Status Code,Groups With Access Code,EV Level2 EVSE Num,"
            "EV DC Fast Count,EV Network,Latitude,Longitude,ID\n"
            "ELEC,Example Charging,1 Main St,Exampleton,VT,05999,802-555-0100,E,Public,4,2,Example Network,43.50,-73.00,111\n"
            "LPG,Example Propane,2 Main St,Exampleton,VT,05999,,T,Public,,,,43.51,-73.01,112\n"
            "ELEC,Fleet Only,3 Main St,Exampleton,VT,05999,,E,Private,2,,,43.52,-73.02,113\n"
            "ELEC,Planned,4 Main St,Exampleton,VT,05999,,P,Public,2,,,43.53,-73.03,114\n").encode()
    rows = B.read_afdc(afdc, "VT")
    assert [(r["kind"], r["name"], r["note"]) for r in rows] == [("ev_charging", "Example Charging", "2 fast, 4 level 2; Example Network"),
                                                                ("alt_fuel", "Example Propane", "Propane; Temporarily unavailable")]
    assert rows[0]["phone"] == "802-555-0100" and rows[0]["ref"] == "afdc:111"


def test_gauges_from_the_services(monkeypatch):
    B = builder()
    assert B.gauge_name("BLACK RIVER NR COVENTRY, VT") == "Black River near Coventry, VT"
    assert B.gauge_name("OTTER CREEK AT CENTER RUTLAND, VT") == "Otter Creek at Center Rutland, VT"
    assert B.gauge_name("ST. FRANCIS RIVER AT OUTLET OF GLASIER LAKE") == "St. Francis River at Outlet of Glasier Lake"
    now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())

    def paged(url):
        if "latest-continuous" in url:
            return [{"properties": {"monitoring_location_id": "USGS-00000001", "time": now}}, {"properties": {"monitoring_location_id": "USGS-00000002", "time": "2019-01-01T00:00:00+00:00"}}]
        if "monitoring-locations" in url and "site_type_code=ST" in url:
            return [{"id": "USGS-00000001", "properties": {"monitoring_location_name": "EXAMPLE RIVER NR EXAMPLETON, VT"}, "geometry": {"type": "Point", "coordinates": [-73.00, 43.50]}},
                    {"id": "USGS-00000002", "properties": {"monitoring_location_name": "OLD GAUGE AT NOWHERE, VT"}, "geometry": {"type": "Point", "coordinates": [-72.0, 44.0]}}]
        if "hydrometric-stations" in url:
            return [{"properties": {"STATION_NUMBER": "01XX001", "STATION_NAME": "EXAMPLE RIVER AT EXAMPLEVILLE", "REAL_TIME": 1}, "geometry": {"type": "Point", "coordinates": [-64.8, 46.1]}},
                    {"properties": {"STATION_NUMBER": "01XX002", "STATION_NAME": "NOT REAL TIME", "REAL_TIME": 0}, "geometry": {"type": "Point", "coordinates": [-64.9, 46.2]}}]
        return []
    monkeypatch.setattr(B, "_paged", paged)
    monkeypatch.setattr(B, "get_json", lambda url, timeout=120: {"gauges": [
        {"lid": "EXMV1", "name": "Example River at Exampleton", "state": {"abbreviation": "VT"}, "latitude": 43.5005, "longitude": -73.0005},
        {"lid": "ELSV1", "name": "Elsewhere Brook", "state": {"abbreviation": "VT"}, "latitude": 44.9, "longitude": -72.1},
        {"lid": "NHXX1", "name": "Over the Line", "state": {"abbreviation": "NH"}, "latitude": 44.5, "longitude": -72.0}]})
    rows = B.read_gauges_us("VT", "Vermont", (-73.4, 42.7, -71.5, 45.0))
    assert [(r["source"], r["name"], r["ref"]) for r in rows] == [("usgs-water", "Example River near Exampleton, VT", "usgs:USGS-00000001 nws:EXMV1"),
                                                                 ("nws", "Elsewhere Brook", "nws:ELSV1")]
    assert rows[0]["website"] == "https://waterdata.usgs.gov/monitoring-location/USGS-00000001/"
    ca = B.read_gauges_ca("NB")
    assert [(r["name"], r["ref"]) for r in ca] == [("Example River at Exampleville", "wsc:01XX001")]


# ---- in Places
class FakeCtx:
    def __init__(self, answers, dark=False):
        self.answers, self.is_dark, self.asked = answers, dark, []

    def dark(self):
        return self.is_dark

    def fetch(self, url, timeout=30):
        self.asked.append(url)
        for key, body in self.answers.items():
            if key in url:
                return 200, {}, json.dumps(body).encode()
        return 404, {}, b"{}"


def wait_quiet(g):
    for _ in range(100):
        if not g.busy:
            return
        time.sleep(0.02)


def test_gauge_readings_only_when_allowed_and_online():
    import importlib
    pkg()
    mod = importlib.import_module("mfp_structures_pkg.gauges")
    now = time.time()
    t = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 15 * 60))
    answers = {"latest-continuous": {"features": [
                   {"properties": {"monitoring_location_id": "USGS-00000001", "parameter_code": "00065", "time": t, "value": "2.70", "unit_of_measure": "ft", "approval_status": "Provisional"}},
                   {"properties": {"monitoring_location_id": "USGS-00000001", "parameter_code": "00060", "time": t, "value": "346", "unit_of_measure": "ft^3/s", "approval_status": "Provisional"}}]},
               "nwps/v1/gauges/EXMV1": {"flood": {"stageUnits": "ft", "categories": {"action": {"stage": 5}, "minor": {"stage": 6}, "moderate": {"stage": 7}, "major": {"stage": 9}}}},
               "nwps/v1/gauges?": {"gauges": [{"lid": "EXMV1", "status": {"observed": {"primary": 2.7, "primaryUnit": "ft", "secondary": 0.346, "secondaryUnit": "kcfs",
                                                                                       "floodCategory": "no_flooding", "validTime": t}}}]},
               "hydrometric-realtime": {"features": [{"properties": {"LEVEL": 1.191, "DISCHARGE": 22.2, "DATETIME": t}}]}}
    rows = [{"ref": "usgs:USGS-00000001 nws:EXMV1", "name": "Example River near Exampleton, VT", "lat": 43.50, "lon": -73.00, "label": "Stream gauge",
             "note": "", "website": "https://waterdata.usgs.gov/monitoring-location/USGS-00000001/", "src_name": "USGS stream gauges", "as_of": "2026-12-11"},
            {"ref": "wsc:01XX001", "name": "Example River at Exampleville", "lat": 46.1, "lon": -64.8, "label": "Stream gauge", "note": "", "website": "",
             "src_name": "Water Survey of Canada stations", "as_of": "2026-12-11"}]
    view = (-73.0, 44.0, -64.0, 47.0)

    # not allowed: nothing asked, and the popup says why
    ctx = FakeCtx(answers)
    g = mod.Gauges(ctx, lambda host: False)
    out = g.layer(rows, view, "#0277bd")
    wait_quiet(g)
    assert ctx.asked == [] and "Readings come when Places may reach the gauge services (Plugin manager, Places, Permissions…)." in out["features"][0]["properties"]["lines"]
    # dark: nothing asked either
    ctx = FakeCtx(answers, dark=True)
    g = mod.Gauges(ctx, lambda host: True)
    out = g.layer(rows, view, "#0277bd")
    wait_quiet(g)
    assert ctx.asked == [] and "MeshFu is dark, so no readings are fetched." in out["features"][0]["properties"]["lines"]
    # allowed and online: the readings are fetched once, kept, and shown
    ctx = FakeCtx(answers)
    g = mod.Gauges(ctx, lambda host: True)
    g.layer(rows, view, "#0277bd")
    wait_quiet(g)
    out = g.layer(rows, view, "#0277bd")
    wait_quiet(g)
    usgs = out["features"][0]["properties"]
    assert "Water level 2.7 ft, 15 min ago." in usgs["lines"] and "Flow rate 346 ft³/s, 15 min ago." in usgs["lines"]
    assert "No flooding (NWS)." in usgs["lines"] and "Action stage begins at 5 ft." in usgs["lines"] and "Provisional data, subject to revision." in usgs["lines"]
    assert "NWS forecast point stage 2.7 ft, 15 min ago." in usgs["lines"]      # NOAA's stage beside NOAA's flood stages (one datum)
    assert usgs["website"].startswith("https://waterdata.usgs.gov/") and usgs["lines"][-1] == "Source: USGS stream gauges, 2026-12-11"
    wsc = out["features"][1]["properties"]
    assert "Water level 1.19 m, 15 min ago." in wsc["lines"] and "Flow rate 22.2 m³/s, 15 min ago." in wsc["lines"]
    asked = len(ctx.asked)
    g.layer(rows, view, "#0277bd")
    wait_quiet(g)
    assert len(ctx.asked) == asked                                           # kept: not asked again within ten minutes
    assert mod.ids("usgs:USGS-1 nws:ABC1 junk") == {"usgs": "USGS-1", "nws": "ABC1"}


def gauge_file():
    fields = ["kind", "name", "lat", "lon", "phone", "address", "website", "source", "as_of", "er", "note", "ref"]
    data = {"format": "meshfu-places", "version": 1, "area": "Massachusetts", "code": "US-MA", "built": "2026-12-11", "fields": fields,
            "sources": {"osm": {"name": "OpenStreetMap", "as_of": "2026-12-01", "licence": "ODbL 1.0", "credit": "© OpenStreetMap contributors (ODbL 1.0)"},
                        "overture": {"name": "Overture Maps Places", "as_of": "2026-11-18", "licence": "CDLA-Permissive-2.0, Apache-2.0 or CC0-1.0", "credit": "Overture Maps Foundation, Places"},
                        "usgs-water": {"name": "USGS stream gauges", "as_of": "2026-12-11", "licence": "Public domain (U.S. Government work)", "credit": "U.S. Geological Survey"}},
            "places": [["pharmacy", "Example Pharmacy", 42.355, -71.06, "617-555-0190", "", "", "overture", "2026-11-18", None, "", ""],
                       ["urgent_care", "Example Walk-in Clinic", 42.354, -71.059, "617-555-0191", "", "", "overture", "2026-11-18", None, "", ""],
                       ["aed", "", 42.356, -71.061, "", "", "", "osm", "2026-12-01", None, "Indoors", ""],
                       ["gauge", "Example River at Boston, MA", 42.357, -71.062, "", "", "https://waterdata.usgs.gov/monitoring-location/USGS-00000009/",
                        "usgs-water", "2026-12-11", None, "", "usgs:USGS-00000009"],
                       ["gauge", "Example River at Boston, MA", 42.3571, -71.0621, "", "", "", "usgs-water", "2026-12-11", None, "", "usgs:USGS-00000010"]]}
    return gzip.compress(json.dumps(data).encode())


def test_overture_off_until_chosen_and_the_new_layers(client):
    assert client.put("/api/structures/places", content=gauge_file(), headers=H).status_code == 200
    st = client.get("/api/structures", headers=H).json()
    assert st["has_overture"] is True and st["settings"] == {"overture": False} and st["can"]["gauges"] is False
    layers = {l["id"] for l in client.get("/api/layers", headers=H).json()["layers"] if l.get("plugin") == "structures"}
    assert {"structures.equipment", "structures.hydrants", "structures.charging", "structures.community", "structures.features", "structures.gauges"} <= layers
    assert shapes(client, "pharmacies") == []                                 # Overture's places: off until chosen
    assert client.get("/api/structures/numbers?lat=42.355&lon=-71.06&km=5", headers=H).json()["places"] == []   # in Emergency numbers too
    assert client.post("/api/structures/settings", json={"overture": True}, headers=H).json() == {"overture": True}
    assert [f["properties"]["title"] for f in shapes(client, "pharmacies")] == ["Example Pharmacy"]
    near = client.get("/api/structures/numbers?lat=42.355&lon=-71.06&km=5", headers=H).json()["places"]
    assert [n["name"] for n in near] == ["Example Walk-in Clinic"] and "617-555-0191" in json.dumps(near[0]["phones"])   # Overture's health places
    assert client.post("/api/structures/settings", json={"overture": False}, headers=H).json() == {"overture": False}
    assert client.get("/api/structures/numbers?lat=42.355&lon=-71.06&km=5", headers=H).json()["places"] == []
    aed = shapes(client, "equipment")[0]["properties"]
    assert aed["title"] == "Defibrillator (AED)" and "Indoors" in aed["lines"]
    gauges = shapes(client, "gauges")
    assert len(gauges) == 2                                                   # two gauges with alike names stay two
    assert "Readings come when Places may reach the gauge services (Plugin manager, Places, Permissions…)." in gauges[0]["properties"]["lines"]


def test_an_older_database_gets_the_id_column(tmp_path):
    P, _K = pkg()
    db = sqlite3.connect(str(tmp_path / "s.db"))
    db.executescript("CREATE TABLE states (name TEXT PRIMARY KEY, outlines INTEGER, points INTEGER, bytes INTEGER, published TEXT, at REAL);"
                     "CREATE TABLE points (state TEXT, fcode INTEGER, grp TEXT, name TEXT, address TEXT, city TEXT, zip TEXT, lat REAL, lon REAL);"
                     "CREATE TABLE places (set_id TEXT, src TEXT, kind TEXT, label TEXT, name TEXT, lat REAL, lon REAL, phone TEXT, address TEXT, website TEXT,"
                     " as_of TEXT, er INTEGER, note TEXT, approx INTEGER);"
                     "INSERT INTO places VALUES ('file:US-MA', 'osm', 'police', '', 'Old Row', 42.36, -71.06, '', '', '', '2026-12-01', NULL, '', 0);")
    db.close()
    pl = P.Places(types.SimpleNamespace(data_dir=str(tmp_path)), str(tmp_path / "s.db"), threading.Lock())
    rows = pl.records(None, ["police"])
    assert [(r["name"], r["ref"]) for r in rows] == [("Old Row", "")]


def test_gauge_with_no_current_reading_and_a_service_down():
    import importlib
    pkg()
    mod = importlib.import_module("mfp_structures_pkg.gauges")
    rows = [{"ref": "usgs:USGS-00000001 wsc:01XX001", "name": "Example", "lat": 43.5, "lon": -73.0, "label": "Stream gauge", "note": "", "website": "",
             "src_name": "USGS stream gauges", "as_of": ""}]
    view = (-73.1, 43.4, -72.9, 43.6)
    # USGS answers, with no current value; the Water Survey is down (404 from the stand-in)
    ctx = FakeCtx({"latest-continuous": {"features": []}})
    g = mod.Gauges(ctx, lambda host: True)
    g.layer(rows, view, "#0277bd")
    wait_quiet(g)
    assert any("latest-continuous" in u for u in ctx.asked) and any("hydrometric" in u for u in ctx.asked)   # one down doesn't stop the other
    out = g.layer(rows, view, "#0277bd")
    wait_quiet(g)
    assert "No current reading." in out["features"][0]["properties"]["lines"]              # not "being fetched" for ever
    asked = len(ctx.asked)
    g.readings.clear()                                                                      # even with nothing kept, the failed service waits
    out = g.layer(rows, view, "#0277bd")
    wait_quiet(g)
    assert not any("hydrometric" in u for u in ctx.asked[asked:])
    assert g.lines("wsc:01XX001") == ["The latest reading couldn't be fetched. MeshFu tries again in a few minutes."]
