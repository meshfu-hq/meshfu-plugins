"""Places: place files and lists read, the same place from several sources shown once with each value's source, the
emergency numbers near a point, the CMS hospital file matched to hospitals already here, and the builder's readers.
Every place, number and name here is made up (555 numbers), around Boston."""
import gzip, importlib, importlib.util, json, os, sqlite3, struct, sys, threading, types

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}
HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)


def pkg():
    """The plugin's server package, loaded under a name of its own."""
    name = "mfp_structures_pkg"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, os.path.join(PLUGIN, "server", "__init__.py"),
                                                      submodule_search_locations=[os.path.join(PLUGIN, "server")])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return importlib.import_module(name + ".places"), importlib.import_module(name + ".kinds")


def builder():
    spec = importlib.util.spec_from_file_location("mfp_places_builder", os.path.join(PLUGIN, "..", "tools", "places", "build_places.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FIELDS = ["kind", "name", "lat", "lon", "phone", "address", "website", "source", "as_of", "er", "note"]
PLACES = [
    ["police", "Example Police District A", 42.3612, -71.0580, "+1 617-555-0110", "40 Example Sq, Boston MA 02114", "", "osm", "2026-12-01", None, ""],
    ["clinic", "Example Community Health Center", 42.3500, -71.0600, "(617) 555-0120", "10 Example St, Boston MA 02111", "", "hrsa", "2026-12-02", None, "At a school"],
    ["doctor", "Example Community Health Ctr", 42.35005, -71.06005, "", "", "https://example.org", "osm", "2026-12-01", None, ""],
    ["fire", "Engine 10", 42.3550, -71.0550, "", "", "", "osm", "2026-12-01", None, ""],
    ["hospital", "Example General Hospital", 42.3630, -71.0690, "617-555-0130", "55 Fruit St, Boston MA 02114", "", "osm", "2026-12-01", True, ""],
    ["police", "North Town Police", 42.3700, -71.0500, "617-555-0150", "", "", "osm", "2026-12-01", None, ""],
    ["police", "North City Police", 42.3709, -71.0500, "617-555-0151", "", "", "osm", "2026-12-01", None, ""],
    ["water", "", 42.3580, -71.0640, "", "", "", "osm", "2026-12-01", None, ""],
    ["water", "", 42.35801, -71.06401, "", "", "", "osm", "2026-12-01", None, ""],
    ["water", "", 42.3583, -71.0640, "", "", "", "osm", "2026-12-01", None, ""],
    ["police", "Faraway Police", 42.1015, -72.5898, "413-555-0160", "", "", "osm", "2026-12-01", None, ""],
]


def place_file(places=PLACES, code="US-MA"):
    data = {"format": "meshfu-places", "version": 1, "area": "Massachusetts", "code": code, "built": "2026-12-03", "fields": FIELDS,
            "sources": {"osm": {"name": "OpenStreetMap", "as_of": "2026-12-01", "licence": "ODbL 1.0", "credit": "© OpenStreetMap contributors (ODbL 1.0)"},
                        "hrsa": {"name": "HRSA health center sites", "as_of": "2026-12-02", "licence": "Public domain (U.S. Government work)",
                                 "credit": "Health Resources and Services Administration"}},
            "places": places}
    return gzip.compress(json.dumps(data).encode())


def gp_point(lon, lat):
    return b"GP" + bytes([0, 0]) + struct.pack("<i", 4269) + struct.pack("<BIdd", 1, 1, lon, lat)


def usgs_gpkg(path):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE Struct_Point (fcode INTEGER, name TEXT, address TEXT, city TEXT, zipcode TEXT, Shape BLOB)")
    db.executemany("INSERT INTO Struct_Point VALUES (?, ?, ?, ?, ?, ?)", [
        (80012, "Example General Hospital", "55 Fruit Street", "Boston", "02114", gp_point(-71.0691, 42.3631)),
        (74034, "Example Police District A", "40 Example Square", "Boston", "02114", gp_point(-71.0581, 42.3613))])
    db.commit()
    db.close()


CMS = ('"Facility ID","Facility Name","Address","City/Town","State","ZIP Code","County/Parish","Telephone Number","Hospital Type",'
       '"Hospital Ownership","Emergency Services"\r\n'
       '"990001","EXAMPLE GENERAL HOSPITAL","55 FRUIT STREET","BOSTON","MA","02114","SUFFOLK","(617) 555-0131","Acute Care Hospitals","Voluntary non-profit - Private","Yes"\r\n'
       '"990002","FARAWAY HOSPITAL","1 FAR ROAD","SPRINGFIELD","MA","01103","HAMPDEN","(413) 555-0170","Critical Access Hospitals","Government - State","No"\r\n')


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c0:
        assert c0.put("/api/plugins/v2/structures", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
    c = TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok")))
    c.__enter__()
    yield c
    c.__exit__(None, None, None)


def shapes(c, lid, w=-71.2, s=42.3, e=-71.0, n=42.4):
    r = c.get("/api/layers/structures.%s/shapes?w=%s&s=%s&e=%s&n=%s" % (lid, w, s, e, n), headers=H)
    assert r.status_code == 200, r.text
    return r.json()["features"]


# ---- comparing
def test_names_addresses_and_phones():
    P, _K = pkg()
    assert P.name_sim("Example Community Health Center", "Example Community Health Ctr") == 1.0
    assert P.name_sim("Riverside Hospital", "Riverside Hospital Emergency Department") == 1.0
    assert P.name_sim("North Town Police", "North City Police") < 0.6            # two departments, one word alike
    assert P.name_sim("Riverside Pharmacy", "Riverisde Pharmacy") >= 0.85        # a spelling slip
    assert P.same_address("55 Fruit Street, Boston MA", "55 Fruit St, Boston MA 02114")
    assert not P.same_address("55 Fruit St", "57 Fruit St")
    assert P.phone_text("+1 (617) 555-0110") == "617-555-0110" and P.phone_text("617-555-0110 ext 4") == "617-555-0110 ext 4"
    assert P.phones_of("617-555-0110; 617-555-0111|none") == ["617-555-0110", "617-555-0111"]


def test_read_place_file_json_and_csv():
    P, _K = pkg()
    about, rows = P.read_place_file(place_file())
    assert about["code"] == "US-MA" and about["sources"]["osm"]["licence"] == "ODbL 1.0" and len(rows) == len(PLACES)
    assert rows[0]["phone"] == "+1 617-555-0110" and rows[4]["er"] is True and rows[1]["note"] == "At a school"
    csv_ = b"kind,name,lat,lon,phone,address,website,source,as_of\npolice,Example PD,42.36,-71.05,617-555-0199,,example.org,osm,2026-12-01\nnot a kind,Thing,42.37,-71.06,,,,,\nfire,Off the map,99,0,,,,,\n"
    about, rows = P.read_place_file(csv_)
    assert [r["kind"] for r in rows] == ["police", "other"] and rows[0]["website"] == "https://example.org"
    for bad in (b"hello", b"{\"format\": \"other\"}", b"name,phone\nx,1\n", gzip.compress(b"{}")):
        with pytest.raises(P.PlacesError):
            P.read_place_file(bad)


def test_read_lists_and_the_cms_file():
    P, _K = pkg()
    what, rows = P.read_list(CMS.encode())
    assert what == "cms" and rows[0]["name"] == "Example General Hospital" and rows[0]["street"] == "55 Fruit Street"
    assert rows[0]["er"] is True and rows[1]["er"] is False and rows[1]["note"] == "Critical access hospital" and rows[0]["state"] == "MA"
    old = CMS.replace("City/Town", "City").replace("Telephone Number", "Phone Number").encode()     # the older column names
    assert P.read_list(old)[1][0]["phone"] == "(617) 555-0131" and P.read_list(old)[1][0]["city"] == "Boston"
    what, rows = P.read_list(b"Name,Type,Telephone,Street,Town,State,Latitude,Longitude\nMy Doctor,doctor,617-555-0190,1 Elm St,Boston,Massachusetts,,\n")
    assert what == "list" and rows[0]["kind"] == "doctor" and rows[0]["state"] == "MA" and rows[0]["lat"] is None
    with pytest.raises(P.PlacesError):
        P.read_list(b"just,some,columns\n1,2,3\n")


def test_the_same_place_from_several_sources_is_shown_once():
    P, _K = pkg()
    _about, rows = P.read_place_file(place_file())
    for r in rows:
        r.update(src_name={"osm": "OpenStreetMap", "hrsa": "HRSA health center sites"}[r["src"]], label="", approx=False)
    merged = P.merge(rows)
    names = sorted(p["name"] for p in merged)
    assert names.count("Example Community Health Center") == 1 and "Example Community Health Ctr" not in names
    assert "North Town Police" in names and "North City Police" in names       # alike, near, but different numbers
    assert sum(1 for p in merged if p["kind"] == "water") == 2                  # the two at one spot are one; the third is 30 m off
    clinic = next(p for p in merged if p["name"] == "Example Community Health Center")
    assert clinic["kind"] == "clinic" and [x["phone"] for x in clinic["phones"]] == ["617-555-0120"] and clinic["website"] == "https://example.org"
    assert clinic["from"]["name"]["name"] == "HRSA health center sites" and clinic["from"]["website"]["name"] == "OpenStreetMap"
    assert clinic["from"]["position"]["name"] == "OpenStreetMap" and (clinic["lat"], clinic["lon"]) == (42.35005, -71.06005)
    assert clinic["phones"][0]["name"] == "HRSA health center sites" and clinic["phones"][0]["as_of"] == "2026-12-02"


def test_a_hospital_and_the_clinic_beside_it_stay_two():
    P, _K = pkg()
    rec = lambda kind, name, lat, phone, src: {"kind": kind, "name": name, "lat": lat, "lon": -71.06, "phone": phone, "address": "1 Example St, Boston MA",
                                               "website": "", "src": src, "src_name": src, "as_of": "", "er": None, "note": "", "label": "", "approx": False}
    merged = P.merge([rec("clinic", "Example Primary Care", 42.3500, "617-555-0101", "hrsa"), rec("hospital", "Example Medical Center", 42.3502, "617-555-0100", "osm"),
                      rec("doctor", "Example Primary Care", 42.3501, "", "osm")])
    assert sorted((p["kind"], p["name"]) for p in merged) == [("clinic", "Example Primary Care"), ("hospital", "Example Medical Center")]


# ---- the plugin
def test_place_file_layers_and_emergency_numbers(client, tmp_path):
    r = client.put("/api/structures/places?name=ma", content=place_file(), headers=H)
    assert r.status_code == 200 and r.json()["points"] == len(PLACES), r.text
    g = tmp_path / "ma.gpkg"
    usgs_gpkg(str(g))
    assert client.put("/api/structures/file?state=Massachusetts", content=g.read_bytes(), headers=H).status_code == 200
    layers = {l["id"]: l for l in client.get("/api/layers", headers=H).json()["layers"] if l.get("plugin") == "structures"}
    assert {"structures.numbers", "structures.emergency", "structures.hospitals", "structures.clinics", "structures.water"} <= set(layers)
    assert "OpenStreetMap" in layers["structures.numbers"]["attribution"] and "ODbL" in layers["structures.numbers"]["attribution"]

    nums = {f["properties"]["title"]: f["properties"] for f in shapes(client, "numbers")}
    assert {"Example Police District A", "Example Community Health Center", "Example General Hospital"} <= set(nums) and "Engine 10" not in nums
    hosp = nums["Example General Hospital"]                                    # OpenStreetMap and USGS: one place
    assert hosp["phone"] == "617-555-0130" and hosp["address"] == "55 Fruit St, Boston MA 02114" and "Emergency department" in hosp["lines"]
    assert "Source: OpenStreetMap, 2026-12-01" in hosp["lines"] and "Source: USGS National Structures Dataset" in hosp["lines"]
    assert sum(1 for f in shapes(client, "hospitals") if f["properties"]["title"] == "Example General Hospital") == 1
    clinic = nums["Example Community Health Center"]
    assert clinic["website"] == "https://example.org" and "Source: HRSA health center sites, 2026-12-02" in clinic["lines"]
    assert [f["properties"]["title"] for f in shapes(client, "emergency")].count("Example Police District A") == 1

    r = client.get("/api/structures/numbers?lat=42.3601&lon=-71.0589&km=10", headers=H).json()
    names = [p["name"] for p in r["places"]]
    assert names[0] == "Example Police District A" and "Faraway Police" not in names and "Engine 10" not in names
    assert [p["metres"] for p in r["places"]] == sorted(p["metres"] for p in r["places"])
    assert r["places"][0]["phones"][0] == {"phone": "617-555-0110", "name": "OpenStreetMap", "as_of": "2026-12-01"}
    assert client.get("/api/structures/numbers", headers=H).status_code == 409      # no position allowed, none given
    st = client.get("/api/structures", headers=H).json()
    assert st["sets"][0]["id"] == "file:US-MA" and st["sets"][0]["phones"] == 6 and st["can"] == {"location": False, "places": False, "fetch": False, "gauges": False, "fema": False}
    assert client.get("/api/structures/towns?q=Boston", headers=H).status_code == 409
    assert client.get("/api/structures/files", headers=H).status_code == 409

    # the same area again replaces it; removed, it is gone
    smaller = place_file(PLACES[:1])
    assert client.put("/api/structures/places", content=smaller, headers=H).json()["points"] == 1
    assert len(client.get("/api/structures", headers=H).json()["sets"]) == 1
    assert client.delete("/api/structures/sets?id=file:US-MA", headers=H).json()["sets"] == []
    assert client.delete("/api/structures/sets?id=file:US-MA", headers=H).status_code == 404


def test_cms_file_matched_to_hospitals_here(client, tmp_path):
    client.put("/api/structures/places", content=place_file(), headers=H)
    r = client.put("/api/structures/list?name=cms", content=CMS.encode(), headers=H)
    assert r.status_code == 200, r.text
    rep = r.json()["report"]
    assert rep["what"] == "cms" and rep["matched"] == 1 and rep["left_out"] == 1 and rep["towns"] is False
    assert rep["matches"] == [{"name": "Example General Hospital", "to": "Example General Hospital", "source": "OpenStreetMap"}]
    assert rep["not_placed"] == ["Faraway Hospital"]
    hosp = next(f["properties"] for f in shapes(client, "hospitals") if f["properties"]["title"] == "Example General Hospital")
    assert hosp["phone"] == "617-555-0131; 617-555-0130"                     # CMS's first, then OpenStreetMap's
    assert any(l.startswith("Source: CMS Hospital General Information") for l in hosp["lines"])
    assert [s["id"] for s in client.get("/api/structures", headers=H).json()["sets"]] == ["cms", "file:US-MA"]


def test_own_list_with_the_template(client):
    t = client.get("/api/structures/template.csv", headers=H)
    assert t.status_code == 200 and t.text.startswith("name,kind,phone,address,city,state,zip,lat,lon,website,note") and "555" in t.text
    client.put("/api/structures/places", content=place_file(), headers=H)
    body = ("name,kind,phone,address,city,state,zip,lat,lon\n"
            "Neighbourhood Clinic,clinic,617-555-0180,,,,,42.3450,-71.0700\n"
            "Example Community Health Center,clinic,617-555-0121,10 Example Street,Boston,MA,02111,,\n"
            "Nowhere Clinic,clinic,617-555-0182,,Nowhere,MA,,,\n")
    rep = client.put("/api/structures/list?name=My%20numbers", content=body.encode(), headers=H).json()["report"]
    assert (rep["given"], rep["matched"], rep["left_out"]) == (1, 1, 1)
    nums = {f["properties"]["title"]: f["properties"] for f in shapes(client, "numbers")}
    assert nums["Neighbourhood Clinic"]["phone"] == "617-555-0180"
    assert nums["Example Community Health Center"]["phone"].split("; ")[0] == "617-555-0121"   # a person's own number comes first
    assert client.put("/api/structures/list", content=b"name,phone\n", headers=H).status_code == 400
    assert client.delete("/api/structures/sets?id=import:my-numbers", headers=H).status_code == 200


def test_rows_put_at_their_town(tmp_path):
    P, _K = pkg()
    ctx = types.SimpleNamespace(data_dir=str(tmp_path))
    db = sqlite3.connect(str(tmp_path / "s.db"))
    db.executescript("CREATE TABLE states (name TEXT PRIMARY KEY, outlines INTEGER, points INTEGER, bytes INTEGER, published TEXT, at REAL);"
                     "CREATE TABLE points (state TEXT, fcode INTEGER, grp TEXT, name TEXT, address TEXT, city TEXT, zip TEXT, lat REAL, lon REAL);")
    db.close()
    pl = P.Places(ctx, str(tmp_path / "s.db"), threading.Lock())
    out = pl.add_list(CMS.encode(), "cms", town=lambda city, state: (42.1015, -72.5898) if (city, state) == ("Springfield", "MA") else None, today="2026-12-11")
    assert out["report"]["at_town"] == 1 and out["report"]["left_out"] == 1           # Boston: nothing here to match, no town given
    far = [p for p in P.merge(pl.records(None, ["hospital"])) if p["name"] == "Faraway Hospital"][0]
    assert far["approx"] and far["er"] is False and far["note"] == "Critical access hospital"
    f = P.feature(far, "#000")
    assert "Shown at its municipality: the exact spot is not known" in f["properties"]["lines"]


# ---- the builder
def test_builder_readers(tmp_path):
    B = builder()
    _P, K = pkg()
    t = {"amenity": "clinic", "name": "Example Urgent Care", "phone": "617-555-0100;617-555-0101", "addr:housenumber": "1", "addr:street": "Example St",
         "addr:city": "Boston", "website": "example.org"}
    assert B.osm_kind(t) == "urgent_care" and B.osm_kind({"amenity": "doctors"}) == "doctor" and B.osm_kind({"amenity": "bench"}) is None
    assert B.osm_kind({"amenity": "shelter", "shelter_type": "picnic_shelter"}) is None and B.osm_kind({"man_made": "water_well", "drinking_water": "yes"}) == "water"
    row = B.osm_row("urgent_care", t, 42.36, -71.06, "MA")
    assert row["phone"] == "617-555-0100; 617-555-0101" and row["address"] == "1 Example St, Boston MA" and row["website"] == "https://example.org"
    assert B.osm_row("hospital", {"amenity": "hospital", "emergency": "yes"}, 42, -71, "MA")["er"] is True
    kinds = {B.osm_kind(x) for x in ({"amenity": a} for a in ("police", "fire_station", "hospital", "clinic", "doctors", "pharmacy", "school", "college", "fuel",
                                                              "drinking_water", "townhall", "post_office", "courthouse", "ranger_station"))}
    assert kinds <= set(K.KINDS)                                                 # the builder names only kinds the plugin knows
    assert B.title("NORTH CITY POLICE DEPARTMENT OF MA") == "North City Police Department of MA"

    hrsa = tmp_path / "hrsa.csv"
    hrsa.write_text("Site Name,Site Address,Site City,Site State Abbreviation,Site Postal Code,Site Telephone Number,Site Web Address,"
                    "Site Status Description,Health Center Location Type Description,Health Center Service Delivery Site Location Setting Description,"
                    "Geocoding Artifact Address Primary X Coordinate,Geocoding Artifact Address Primary Y Coordinate,Data Warehouse Record Create Date\n"
                    "Example Health,1 Example St,Boston,MA,02108-1234,(617) 555-0100,,Active,Permanent,Co-located with School,-71.06,42.36,12/1/2026\n"
                    "Example Van,1 Example St,Boston,MA,02108,(617) 555-0101,,Active,Mobile,Freestanding,-71.06,42.36,12/1/2026\n"
                    "Example North,2 Example St,Concord,NH,03301,(603) 555-0102,,Active,Permanent,Freestanding,-71.5,43.2,12/1/2026\n")
    rows, as_of = B.read_hrsa(str(hrsa), "MA")
    assert as_of == "2026-12-01" and len(rows) == 1 and rows[0]["address"] == "1 Example St, Boston MA 02108" and rows[0]["note"] == "At a school"

    hifld = tmp_path / "hospitals.csv"
    hifld.write_text("NAME,ADDRESS,CITY,STATE,ZIP,TELEPHONE,TYPE,STATUS,LATITUDE,LONGITUDE,WEBSITE\n"
                     "EXAMPLE GENERAL HOSPITAL,55 FRUIT STREET,BOSTON,MA,02114,(617) 555-0130,GENERAL ACUTE CARE,OPEN,42.363,-71.069,NOT AVAILABLE\n"
                     "OLD HOSPITAL,1 GONE ST,BOSTON,MA,02114,(617) 555-0139,GENERAL ACUTE CARE,CLOSED,42.36,-71.06,\n"
                     "EXAMPLE CRITICAL ACCESS,1 MAIN ST,TOWN,MA,01000,NOT AVAILABLE,CRITICAL ACCESS,OPEN,42.4,-72.0,\n")
    rows = B.read_hifld(str(hifld), "hospital", "hifld-hospitals", "MA")
    assert [r["name"] for r in rows] == ["Example General Hospital", "Example Critical Access"] and rows[1]["phone"] == "" and rows[1]["note"] == "Critical access hospital"

    out = tmp_path / "out"
    B.main(["--state", "MA", "--hrsa", str(hrsa), "--hifld-hospitals", str(hifld), "--hifld-date", "2022-03-01", "--out", str(out)])
    P, _K = pkg()
    about, rows = P.read_place_file((out / "places-US-MA.json.gz").read_bytes())
    assert about["code"] == "US-MA" and {r["src"] for r in rows} == {"hrsa", "hifld-hospitals"} and about["sources"]["hifld-hospitals"]["as_of"] == "2022-03-01"
    index = json.loads((out / "index.json").read_text())
    assert index["files"][0]["file"] == "places-US-MA.json.gz" and index["files"][0]["phones"] == 2


def test_malformed_uploads_answer_400_with_a_message(client):
    def pf(**over):
        return json.dumps(dict({"format": "meshfu-places", "version": 1, "fields": FIELDS, "places": PLACES[:1]}, **over)).encode()
    big = ("name,kind,lat,lon,phone\n" + "x" * 200000 + ",police,42.3,-71.0,617-555-0100\n").encode()
    bad_gz = gzip.compress(pf())[:40]
    for body in (pf(version="abc"), pf(sources=[1]), big, bad_gz):
        r = client.put("/api/structures/places", content=body, headers=H)
        assert r.status_code == 400 and r.json()["detail"], (body[:30], r.text)
    for body in (big, bad_gz):
        r = client.put("/api/structures/list?name=x", content=body, headers=H)
        assert r.status_code == 400 and r.json()["detail"], (body[:30], r.text)
