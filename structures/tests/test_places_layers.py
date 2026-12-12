"""Places 1.3: libraries (IMLS), FEMA's shelter locations, dams (National Inventory of Dams) and power plants (EIA-860)
read by the builder from small made-up samples (no network); dams coloured by hazard potential and libraries kept out
of the emergency numbers; shelters always shown with "Unknown status, may not be open."; FEMA's shelter list fetched
again only when an administrator asks (from a stand-in service: status and contact fields never kept); and the public
lands (PAD-US) tiles brought in, served and taken away. Every place, number and
name here is made up (555 numbers), around Boston."""
import csv, gzip, io, json, math, os, struct, time, types, zipfile

import pytest

from test_places import H, builder, client, pkg, shapes  # noqa: F401  (client is a fixture)
from test_places_sources import FakeCtx


# ---- the builder's readers
def test_libraries_from_the_imls_survey(tmp_path):
    B = builder()
    head = ["STABR", "FSCSKEY", "FSCS_SEQ", "LIBNAME", "ADDRESS", "CITY", "ZIP", "PHONE", "C_OUT_TY", "LONGITUD", "LATITUDE"]
    rows = [["MA", "MA0001", "002", "EXAMPLE PUBLIC", "1 EXAMPLE ST.", "BOSTON", "02108", "6175550100", "CE", "-71.0600", "42.3580"],
            ["MA", "MA0001", "003", "EXAMPLE PUBLIC LIBRARY - NORTH BRANCH", "2 EXAMPLE ST.", "BOSTON", "02109", "6175550101", "BR", "-71.0550", "42.3650"],
            ["MA", "MA0001", "004", "EXAMPLE BOOKMOBILE", "", "BOSTON", "02108", "6175550102", "BS", "-71.0600", "42.3580"],
            ["MA", "MA0002", "002", "NOWHERE LIBRARY", "3 EXAMPLE ST.", "BOSTON", "02110", "", "CE", "", ""],
            ["RI", "RI0001", "002", "OTHER STATE LIBRARY", "4 EXAMPLE ST.", "EXAMPLETON", "02900", "4015550100", "CE", "-71.4", "41.8"]]
    text = io.StringIO()
    csv.writer(text).writerows([head] + rows)
    path = tmp_path / "pls_fy2024_csv.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("CSV/pls_fy24_outlet_pud24i.csv", text.getvalue().encode("latin-1"))
        z.writestr("CSV/PLS_FY24_AE_pud24i.csv", "STABR\nMA\n")
    got, as_of = B.read_imls(str(path), "MA")
    assert as_of == "FY 2024"
    assert [(r["name"], r["phone"], r["note"]) for r in got] == [("Example Public Library", "617-555-0100", ""),
                                                                 ("Example Public Library - North Branch", "617-555-0101", "Branch library")]
    assert got[0]["kind"] == "library" and got[0]["source"] == "imls" and got[0]["address"] == "1 Example St., Boston MA 02108"
    assert got[0]["ref"] == "imls:MA0001-002" and (got[0]["lat"], got[0]["lon"]) == (42.358, -71.06)


def test_fema_shelter_locations_without_contact_people():
    B = builder()
    assert not any(f.startswith("org_poc") or "email" in f for f in B.FEMA_FIELDS.split(","))
    pages = [{"features": [{"attributes": {"shelter_id": 101, "shelter_name": "EXAMPLE HIGH SCHOOL", "address_1": "5 Example Ave", "city": "Boston",
                                           "state": "MA", "zip": "02115", "evacuation_capacity": 350, "wheelchair_accessible": "YES",
                                           "pet_accommodations_desc": "Service animals only", "generator_onsite": "YES", "in_100_yr_floodplain": "NO",
                                           "org_organization_name": "Example Red Cross Chapter", "org_main_phone": "617-555-0140",
                                           "latitude": 42.3400, "longitude": -71.1000}},
                           {"attributes": {"shelter_id": 102, "shelter_name": "Nowhere Church", "latitude": 0, "longitude": 0}}],
              "exceededTransferLimit": True},
             {"features": [{"attributes": {"shelter_id": 103, "shelter_name": "Example Community Hall", "address_1": "", "city": "Boston", "state": "MA",
                                           "zip": "02116", "post_impact_capacity": 40, "in_100_yr_floodplain": "YES", "latitude": 42.3500, "longitude": -71.0700}}]}]
    asked = []

    def get(url):
        asked.append(url)
        return pages[len(asked) - 1]
    got = B.read_fema_shelters("MA", get)
    assert len(asked) == 2 and "resultOffset=2" in asked[1] and "state%3D%27MA%27" in asked[0]
    assert [r["name"] for r in got] == ["Example High School", "Example Community Hall"]
    a, b = got
    assert a["kind"] == "shelter" and a["source"] == "fema-shelters" and a["phone"] == "617-555-0140" and a["ref"] == "fema:101"
    assert a["note"] == ("A place that can be opened as a shelter. Unknown status, may not be open. Room for about 350 people. "
                         "Wheelchair accessible. Pets: Service animals only. Generator on site. Run by Example Red Cross Chapter.")
    assert "Room for about 40 people." in b["note"] and "In the 100-year floodplain." in b["note"] and b["phone"] == ""


def test_every_shelter_in_a_file_carries_the_caveat(tmp_path, monkeypatch):
    """In the note too, so Places versions that do not add it themselves (1.1.1) show it; the new popup shows it once."""
    B = builder()
    fema = B.FEMA.row({"shelter_id": 7, "shelter_name": "Example Gym", "latitude": 42.34, "longitude": -71.1, "evacuation_capacity": 80}, "MA")
    other = dict(fema, name="Example Night Shelter", note="", ref="", source="fema-shelters", lat=42.35)
    monkeypatch.setattr(B, "read_fema_shelters", lambda sub, get=None: [fema, other])
    out = tmp_path / "out"
    B.main(["--state", "MA", "--fema", "--out", str(out)])
    P, _K = pkg()
    _about, rows = P.read_place_file((out / "places-US-MA.json.gz").read_bytes())
    notes = {r["name"]: r["note"] for r in rows}
    assert notes == {"Example Gym": "A place that can be opened as a shelter. Unknown status, may not be open. Room for about 80 people.",
                     "Example Night Shelter": "Unknown status, may not be open."}
    for r in rows:
        r.update(label="Shelter", sources=[], phones=[], approx=False)
        lines = P.feature(r, "#000")["properties"]["lines"]
        assert lines[1] == "Unknown status, may not be open." and " ".join(lines).count("Unknown status") == 1


def test_dams_from_the_national_inventory(tmp_path):
    B = builder()
    head = ["Dam Name", "NID ID", "Latitude", "Longitude", "State", "City", "River or Stream Name", "Primary Purpose", "NID Height (Ft)",
            "Year Completed", "Hazard Potential Classification", "Condition Assessment", "Condition Assessment Date"]
    rows = [["EXAMPLE POND DAM", "MA00001", "42.3700", "-71.1000", "Massachusetts", "Boston", "Example Brook", "Recreation", "31", "1920", "High", "Fair", "07/10/2018"],
            ["Example Mill Dam", "MA00002", "42.3600", "-71.0900", "Massachusetts", "", "", "Hydroelectric", "12", "", "Significant", "Not Rated", ""],
            ["Example Farm Pond", "MA00003", "42.3500", "-71.0800", "Massachusetts", "Boston", "", "", "", "", "Low", "", ""],
            ["Example Old Dam", "MA00004", "42.3550", "-71.0850", "Massachusetts", "", "", "", "", "", "", "", ""],
            ["Elsewhere Dam", "RI00001", "41.8", "-71.4", "Rhode Island", "", "", "", "", "", "High", "", ""]]
    path = tmp_path / "nid-nation.csv"
    with open(path, "w", newline="", encoding="utf-8") as fh:
        fh.write("Data Last Updated:,2026-12-11\n")
        csv.writer(fh).writerows([head] + rows)
    got, as_of = B.read_nid(str(path), "Massachusetts", "MA")
    assert as_of == "2026-12-11"
    assert [(r["name"], r["kind"]) for r in got] == [("Example Pond Dam", "dam_high"), ("Example Mill Dam", "dam_significant"),
                                                     ("Example Farm Pond", "dam_low"), ("Example Old Dam", "dam_undetermined")]
    assert got[0]["note"] == ("High hazard potential: if it failed, people would probably die. This says nothing about its condition. "
                              "Condition: Fair (2018). 31 ft high, built 1920. On Example Brook. Main purpose: recreation.")
    assert got[0]["address"] == "Near Boston, MA" and got[0]["ref"] == "nid:MA00001" and got[0]["source"] == "usace-nid"
    assert "Condition" not in got[1]["note"] and got[3]["note"] == "Hazard potential not determined."


def test_power_plants_from_eia_860(tmp_path, monkeypatch):
    B = builder()
    gens = [{"Plant Code": 9001, "State": "MA", "Nameplate Capacity (MW)": 40.0, "Energy Source 1": "WAT"},
            {"Plant Code": 9001, "State": "MA", "Nameplate Capacity (MW)": 5.5, "Energy Source 1": "DFO"},
            {"Plant Code": 9002, "State": "MA", "Nameplate Capacity (MW)": 2.2, "Energy Source 1": "SUN"},
            {"Plant Code": 9004, "State": "RI", "Nameplate Capacity (MW)": 100, "Energy Source 1": "NG"}]
    plants = [{"Plant Code": 9001, "Plant Name": "Example Falls Hydro", "Street Address": "1 River Rd", "City": "Boston", "State": "MA", "Zip": 2108,
               "Latitude": 42.3601, "Longitude": -71.0589},
              {"Plant Code": 9002, "Plant Name": "Example Solar", "Street Address": "", "City": "Boston", "State": "MA", "Zip": "02109",
               "Latitude": 42.3650, "Longitude": -71.0500},
              {"Plant Code": 9003, "Plant Name": "Example Retired Plant", "State": "MA", "Latitude": 42.37, "Longitude": -71.05},
              {"Plant Code": 9004, "Plant Name": "Elsewhere Gas", "State": "RI", "Latitude": 41.8, "Longitude": -71.4}]
    monkeypatch.setattr(B, "_sheet", lambda z, prefix, sheet: iter(gens if prefix.startswith("3_1") else plants))
    path = tmp_path / "eia8602025.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("LayoutY2025.xlsx", b"")
    got, year = B.read_eia860(str(path), "MA")
    assert year == "2025"
    assert [(r["name"], r["note"]) for r in got] == [("Example Falls Hydro", "Hydro, 46 MW (also oil)."), ("Example Solar", "Solar, 2.2 MW.")]
    assert got[0]["kind"] == "power_plant" and got[0]["ref"] == "eia:9001" and got[0]["source"] == "eia-860"
    assert got[0]["address"] == "1 River Rd, Boston MA 02108" and got[1]["address"] == "Boston MA 02109"      # a ZIP kept as a number gets its 0 back


def test_public_lands_from_the_padus_service(tmp_path):
    B = builder()
    ring = [[-71.10, 42.30], [-71.05, 42.30], [-71.05, 42.35], [-71.10, 42.35], [-71.10, 42.30]]
    pages = [{"type": "FeatureCollection", "exceededTransferLimit": True, "features": [
                 {"properties": {"OBJECTID": 7, "Unit_Nm": "Example State Forest", "Mang_Type": "STAT", "Mang_Name": "SDNR", "Loc_Mang": "Example Parks Department",
                                 "Des_Tp": "SF", "Loc_Ds": "SF", "Pub_Access": "OA", "GIS_Acres": 1234.4, "Src_Date": "2024/02/12"},
                  "geometry": {"type": "Polygon", "coordinates": [ring]}}]},
             {"type": "FeatureCollection", "features": [
                 {"properties": {"OBJECTID": 8, "Unit_Nm": "Example National Forest", "Mang_Type": "FED", "Mang_Name": "USFS", "Loc_Mang": "Region 09",
                                 "Des_Tp": "NF", "Loc_Ds": "National Forest Land", "Pub_Access": "XA", "GIS_Acres": 50, "Src_Date": "2022/05/01"},
                  "geometry": {"type": "MultiPolygon", "coordinates": [[ring]]}},
                 {"properties": {"OBJECTID": 9, "Unit_Nm": "No shape"}, "geometry": None}]}]
    asked = []

    def get(url):
        asked.append(url)
        return pages[len(asked) - 1]
    out = tmp_path / "lands.geojsonl"
    n, latest = B.read_padus("MA", str(out), get)
    assert n == 2 and latest == "2024-02-12" and len(asked) == 2 and "State_Nm%3D%27MA%27" in asked[0] and "f=geojson" in asked[0]
    feats = [json.loads(line) for line in out.read_text().splitlines()]
    assert [f["id"] for f in feats] == [7, 8]
    assert feats[0]["properties"] == {"n": "Example State Forest", "m": "Example Parks Department", "t": "State", "d": "State Forest", "a": "o", "ac": 1234}
    assert feats[1]["properties"] == {"n": "Example National Forest", "m": "U.S. Forest Service", "t": "Federal", "d": "National Forest Land", "a": "x", "ac": 50}

    # the service's gateway gives up on a heavy page (504): the page is asked again for fewer areas; a refusal (4xx) is not
    import urllib.error
    asked.clear()
    calls = []

    def slow(url):
        calls.append(url)
        if len(calls) == 1:
            raise urllib.error.HTTPError(url, 504, "Gateway Timeout", {}, None)
        return get(url)
    B.time = types.SimpleNamespace(sleep=lambda s: None)
    try:
        n, _latest = B.read_padus("MA", str(out), slow)
    finally:
        B.time = time
    assert n == 2 and "resultRecordCount=500" in calls[0] and "resultRecordCount=125" in calls[1] and "resultOffset=1" in calls[2]

    def refused(url):
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
    with pytest.raises(urllib.error.HTTPError):
        B.read_padus("MA", str(out), refused)


def test_index_keeps_place_and_lands_files_apart(tmp_path):
    B = builder()
    B.write_index(str(tmp_path), {"area": "Massachusetts", "code": "US-MA", "file": "places-US-MA.json.gz", "bytes": 10})
    B.write_index(str(tmp_path), {"area": "Massachusetts", "code": "US-MA", "kind": "lands", "file": "padus-US-MA.pmtiles", "bytes": 20})
    B.write_index(str(tmp_path), {"area": "Massachusetts", "code": "US-MA", "kind": "lands", "file": "padus-US-MA.pmtiles", "bytes": 30})
    # public lands files go under "lands": Places 1.1.1 (MeshFu 0.99.1.3) offers every "files" entry as a place file
    index = json.loads((tmp_path / "index.json").read_text())
    assert [(f["file"], f["bytes"]) for f in index["files"]] == [("places-US-MA.json.gz", 10)]
    assert [(f["file"], f["bytes"]) for f in index["lands"]] == [("padus-US-MA.pmtiles", 30)]
    # an older list with a lands entry among the files is sorted out the same way
    (tmp_path / "index.json").write_text(json.dumps({"format": "meshfu-places-index", "version": 1, "files": [
        {"area": "Vermont", "code": "US-VT", "kind": "lands", "file": "padus-US-VT.pmtiles", "bytes": 5}]}))
    B.write_index(str(tmp_path), {"area": "Vermont", "code": "US-VT", "file": "places-US-VT.json.gz", "bytes": 6})
    index = json.loads((tmp_path / "index.json").read_text())
    assert [f["file"] for f in index["files"]] == ["places-US-VT.json.gz"] and [f["file"] for f in index["lands"]] == ["padus-US-VT.pmtiles"]


def test_new_kinds_are_known_to_the_plugin():
    B = builder()
    _P, K = pkg()
    named = set(B.NID_HAZARD.values()) | {"dam_undetermined", "power_plant", "library", "shelter"}
    assert named <= set(K.KINDS) and {K.KINDS[k][1] for k in B.NID_SAYS} == {"dams"} and K.KINDS["power_plant"][1] == "power"
    assert set(K.KIND_COLORS) == set(B.NID_SAYS) and len(set(K.KIND_COLORS.values())) == 4
    assert {K.source_family(s) for s in ("imls", "fema-shelters", "usace-nid", "eia-860")} == {"imls", "fema", "usace", "eia"}


# ---- in Places: dams by hazard, power plants, libraries kept out of the emergency numbers
FIELDS = ["kind", "name", "lat", "lon", "phone", "address", "website", "source", "as_of", "er", "note", "ref"]


def new_file():
    note = "High hazard potential: if it failed, people would probably die. This says nothing about its condition. " + "Condition: Fair (2018). " * 6
    rows = [["dam_high", "Example Pond Dam", 42.3700, -71.1000, "", "Near Boston, MA", "", "usace-nid", "2026-12-11", None, note.strip(), "nid:MA00001"],
            ["dam_low", "Example Farm Pond", 42.3500, -71.0800, "", "", "", "usace-nid", "2026-12-11", None, "Low hazard potential.", "nid:MA00003"],
            ["power_plant", "Example Falls Hydro", 42.3601, -71.0589, "", "", "", "eia-860", "2025", None, "Hydro, 46 MW (also oil).", "eia:9001"],
            ["library", "Example Public Library", 42.3580, -71.0600, "617-555-0100", "1 Example St., Boston MA 02108", "", "imls", "FY 2024", None, "", "imls:MA0001-002"],
            ["shelter", "Example High School", 42.3400, -71.1000, "617-555-0140", "", "", "fema-shelters", "2026-12-11", None, "A place that can be opened as a shelter.", "fema:101"]]
    data = {"format": "meshfu-places", "version": 1, "area": "Massachusetts", "code": "US-MA", "built": "2026-12-11", "fields": FIELDS,
            "sources": {"usace-nid": {"name": "National Inventory of Dams", "as_of": "2026-12-11", "licence": "Public domain (U.S. Government work)"},
                        "eia-860": {"name": "EIA-860 power plants", "as_of": "2025", "licence": "Public domain"},
                        "imls": {"name": "IMLS Public Libraries Survey", "as_of": "FY 2024", "licence": "Public domain (U.S. Government work)"},
                        "fema-shelters": {"name": "FEMA shelter locations", "as_of": "2026-12-11", "licence": "Public domain (U.S. Government work)"}},
            "places": rows}
    return gzip.compress(json.dumps(data).encode()), note.strip()


def test_dams_power_plants_and_libraries_on_the_map(client):
    blob, note = new_file()
    assert client.put("/api/structures/places?name=ma.json.gz", content=blob, headers=H).status_code == 200
    dams = {f["properties"]["title"]: f["properties"] for f in shapes(client, "dams")}
    assert dams["Example Pond Dam"]["color"] == "#c62828" and dams["Example Farm Pond"]["color"] == "#f2c200"
    assert note in dams["Example Pond Dam"]["lines"]                       # the whole note (longer than 120 characters)
    power = shapes(client, "power")
    assert [f["properties"]["title"] for f in power] == ["Example Falls Hydro"] and "Hydro, 46 MW (also oil)." in power[0]["properties"]["lines"]
    lib = shapes(client, "community")
    assert lib[0]["properties"]["title"] == "Example Public Library" and lib[0]["properties"]["phone"] == "617-555-0100"
    assert [f["properties"]["title"] for f in shapes(client, "shelters")] == ["Example High School"]
    near = client.get("/api/structures/numbers?lat=42.36&lon=-71.06", headers=H).json()["places"]
    assert near == []                                                       # a library's or shelter's number is not an emergency number
    layers = {l["id"]: l for l in client.get("/api/layers", headers=H).json()["layers"]}
    for lid in ("dams", "power", "lands"):
        assert "structures." + lid in layers
    assert "structures.open_shelters" not in layers                        # no live "open now" layer: nothing asks FEMA by itself
    shelter = shapes(client, "shelters")[0]["properties"]
    assert shelter["lines"][:2] == ["Shelter", "Unknown status, may not be open."]


# ---- FEMA's shelter list fetched again, only when an administrator asks
STATUS = {"shelter_status": "OPEN", "evac_status": "OPEN", "total_population": 22, "org_poc_name": "Somebody", "org_poc_phone": "617-555-0199",
          "org_poc_email": "x@example.org"}


def fema_page(*names):
    return {"features": [{"attributes": dict(STATUS, shelter_id=200 + i, shelter_name=n.upper(), address_1="%d Example Rd" % (i + 1), city="Boston",
                                             state="MA", zip="02118", evacuation_capacity=100 + i, wheelchair_accessible="YES",
                                             latitude=42.33 + i / 1000, longitude=-71.07)} for i, n in enumerate(names)]}


def test_fema_rows_never_keep_status_or_contact_people():
    _P, _K = pkg()
    import importlib
    F = importlib.import_module("mfp_structures_pkg.fema")
    for f in ("shelter_status", "evac_status", "total_population", "org_poc_name", "org_poc_phone", "org_poc_email"):
        assert f not in F.FIELDS.split(",") and f not in F.query_url("MA", 0)
    rows = F.read_shelters("MA", lambda url: fema_page("New Example Gym"))
    flat = json.dumps(rows)
    assert len(rows) == 1 and "OPEN" not in flat and "Somebody" not in flat and "617-555-0199" not in flat and "x@example.org" not in flat
    assert rows[0]["note"] == "A place that can be opened as a shelter. Unknown status, may not be open. Room for about 100 people. Wheelchair accessible."
    with pytest.raises(ValueError):
        F.read_shelters("Massachusetts", lambda url: {})


def test_fema_shelter_list_fetched_again_only_when_asked(client):
    blob, _note = new_file()
    assert client.put("/api/structures/places", content=blob, headers=H).status_code == 200
    ctx = client.app.state.phost.ctxs["structures"]
    asked = []
    ctx.fema_get = lambda url: asked.append(url) or fema_page("New Example Gym", "New Example Hall")
    st = client.get("/api/structures", headers=H).json()
    assert st["fema"]["areas"] == [{"set": "file:US-MA", "area": "Massachusetts", "as_of": "2026-12-11"}] and asked == []   # never by itself
    # not allowed: refused, nothing asked
    r = client.post("/api/structures/fema-shelters/refresh", headers=H)
    assert r.status_code == 409 and "gis.fema.gov" in r.json()["detail"] and asked == [] and st["can"]["fema"] is False
    assert client.put("/api/plugins/v2/structures/permissions", json={"optional": ["internet:fetch@gis.fema.gov"]}, headers=H).status_code == 200
    # dark: refused, nothing asked
    ctx.dark = lambda: True
    r = client.post("/api/structures/fema-shelters/refresh", headers=H)
    assert r.status_code == 409 and "dark" in r.json()["detail"] and asked == []
    del ctx.dark
    # asked: only the shelter rows are replaced, the others stay; the date follows; status and contact fields are not kept
    assert client.post("/api/structures/fema-shelters/refresh", headers=H).status_code == 200
    for _ in range(50):
        st = client.get("/api/structures", headers=H).json()
        if st["fema"]["job"]["step"] in ("done", "failed"):
            break
        time.sleep(0.1)
    assert st["fema"]["job"]["step"] == "done" and st["fema"]["job"]["got"] == {"Massachusetts": 2} and len(asked) == 1
    import datetime
    assert st["fema"]["areas"][0]["as_of"] == datetime.date.today().isoformat()
    names = [f["properties"]["title"] for f in shapes(client, "shelters")]
    assert sorted(names) == ["New Example Gym", "New Example Hall"]                       # the old shelter row is gone
    assert [f["properties"]["title"] for f in shapes(client, "power")] == ["Example Falls Hydro"]   # other sources stay
    props = shapes(client, "shelters")[0]["properties"]
    flat = json.dumps(props)
    assert props["lines"][1] == "Unknown status, may not be open." and flat.count("Unknown status, may not be open.") == 1 and "OPEN" not in flat and "Somebody" not in flat and "617-555-0199" not in flat
    assert st["sets"][0]["points"] == 6


def test_fema_shelter_list_needs_a_united_states_place_file(client):
    assert client.put("/api/plugins/v2/structures/permissions", json={"optional": ["internet:fetch@gis.fema.gov"]}, headers=H).status_code == 200
    r = client.post("/api/structures/fema-shelters/refresh", headers=H)
    assert r.status_code == 409 and "United States place file" in r.json()["detail"]


# ---- public lands: a small PMTiles file made here
def _v(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _f(field, wt, payload):
    key = _v((field << 3) | wt)
    return key + (_v(payload) if wt == 0 else _v(len(payload)) + payload)


def _zz(n):
    return (n << 1) ^ (n >> 31)


def mvt(features):
    """A tile with one layer "padus": features (id, props, ring in tile coordinates)."""
    keys, values, feats = [], [], b""
    for fid, props, ring in features:
        tags = []
        for k, v in props.items():
            if k not in keys:
                keys.append(k)
            if v not in values:
                values.append(v)
            tags += [keys.index(k), values.index(v)]
        cmds, x, y = [9, _zz(ring[0][0]), _zz(ring[0][1])], ring[0][0], ring[0][1]
        cmds.append(2 | ((len(ring) - 1) << 3))
        for px, py in ring[1:]:
            cmds += [_zz(px - x), _zz(py - y)]
            x, y = px, py
        cmds.append(15)
        body = _f(1, 0, fid) + _f(2, 2, b"".join(_v(t) for t in tags)) + _f(3, 0, 3) + _f(4, 2, b"".join(_v(c) for c in cmds))
        feats += _f(2, 2, body)
    vals = b"".join(_f(4, 2, _f(1, 2, v.encode()) if isinstance(v, str) else _f(5, 0, v)) for v in values)
    layer = _f(15, 0, 2) + _f(1, 2, b"padus") + feats + b"".join(_f(3, 2, k.encode()) for k in keys) + vals + _f(5, 0, 4096)
    return _f(3, 2, layer)


def pmtiles(tiles, z, meta):
    """A PMTiles v3 file (no compression) with tiles {(x, y): bytes} at zoom z."""
    import importlib
    pkg()
    L = importlib.import_module("mfp_structures_pkg.lands")
    entries = sorted((L.tile_id(z, x, y), data) for (x, y), data in tiles.items())
    data, offs = b"", []
    for _tid, d in entries:
        offs.append(len(data))
        data += d
    d = _v(len(entries))
    last = 0
    for tid, _d in entries:
        d += _v(tid - last)
        last = tid
    d += b"".join(_v(1) for _ in entries) + b"".join(_v(len(x)) for _t, x in entries) + b"".join(_v(o + 1) for o in offs)
    m = json.dumps(meta).encode()
    root_off, meta_off = 127, 127 + len(d)
    data_off = meta_off + len(m)
    head = b"PMTiles" + bytes([3]) + struct.pack("<11Q", root_off, len(d), meta_off, len(m), 0, 0, data_off, len(data), len(entries), len(entries), len(entries))
    head += bytes([0, 1, 1, 1, z, z]) + struct.pack("<4i", int(-72 * 1e7), int(42 * 1e7), int(-70 * 1e7), int(43 * 1e7)) + bytes([z]) + struct.pack("<2i", 0, 0)
    assert len(head) == 127
    return head + d + m + data


def tile_of(lon, lat, z):
    k = 1 << z
    return int((lon + 180) / 360 * k), int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * k)


def lands_file():
    z = 10
    x, y = tile_of(-71.06, 42.36, z)
    forest = (7, {"n": "Example State Forest", "m": "Example Parks Department", "t": "State", "d": "State Forest", "a": "o", "ac": 1234},
              [(1000, 1000), (3000, 1000), (3000, 3000), (1000, 3000)])
    base = (8, {"n": "Example Training Area", "m": "Department of Defense", "t": "Federal", "d": "Military land", "a": "x", "ac": 50},
            [(500, 500), (900, 500), (900, 900), (500, 900)])
    meta = {"vector_layers": [{"id": "padus", "fields": {}}], "name": "PAD-US 4.1 public lands: Massachusetts", "attribution": "USGS PAD-US 4.1 (public domain)",
            "description": json.dumps({"format": "meshfu-lands", "area": "Massachusetts", "code": "US-MA", "built": "2026-12-11", "as_of": "",
                                       "source": {"name": "USGS PAD-US 4.1", "licence": "Public domain (U.S. Government work)", "credit": "U.S. Geological Survey"}})}
    # the forest is in both tiles (made without clipping): drawn once
    return pmtiles({(x, y): mvt([forest, base]), (x + 1, y): mvt([forest])}, z, meta), (x, y, z)


def test_public_lands_brought_in_served_and_removed(client):
    blob, (x, y, z) = lands_file()
    assert client.put("/api/structures/lands?name=padus-US-MA.pmtiles", content=b"not a tile file", headers=H).status_code == 400
    r = client.put("/api/structures/lands?name=padus-US-MA.pmtiles", content=blob, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["area"] == "Massachusetts" and r.json()["key"] == "US-MA"
    st = client.get("/api/structures", headers=H).json()
    assert [(f["key"], f["name"], f["licence"]) for f in st["lands"]] == [("US-MA", "USGS PAD-US 4.1", "Public domain (U.S. Government work)")]
    # a view the size of a town around the tiles: both areas, each once, coloured by public access
    k = 1 << z
    w, e = x / k * 360 - 180, (x + 2) / k * 360 - 180
    n = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / k))))
    s = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / k))))
    feats = shapes(client, "lands", w=w, s=s, e=e, n=n)
    got = {f["properties"]["title"]: f for f in feats}
    assert sorted(got) == ["Example State Forest", "Example Training Area"]
    forest, base = got["Example State Forest"]["properties"], got["Example Training Area"]["properties"]
    assert (forest["color"], forest["access"], base["color"], base["access"]) == ("#2e8b57", "open", "#c0392b", "closed")
    assert forest["lines"] == ["Public access: open (rules may apply).", "Managed by Example Parks Department (state).", "Designation: State Forest.",
                               "About 1,234 acres.", "Outline and access as recorded in PAD-US: check the signs and rules on the ground.", "Source: USGS PAD-US 4.1"]
    ring = got["Example State Forest"]["geometry"]["coordinates"][0]
    assert got["Example State Forest"]["geometry"]["type"] == "Polygon" and ring[0] == ring[-1] and len(ring) == 5
    assert w < ring[0][0] < e and s < ring[0][1] < n
    # far away: nothing
    assert shapes(client, "lands", w=-100.2, s=40.0, e=-100.0, n=40.1) == []
    layers = {l["id"]: l for l in client.get("/api/layers", headers=H).json()["layers"]}
    assert "USGS PAD-US 4.1 (public domain)" in layers["structures.lands"]["attribution"]
    # taken away
    assert client.delete("/api/structures/lands?key=US-MA", headers=H).json()["lands"] == []
    assert shapes(client, "lands", w=w, s=s, e=e, n=n) == []
    assert client.delete("/api/structures/lands?key=US-MA", headers=H).status_code == 404
    assert client.delete("/api/structures/lands?key=../x", headers=H).status_code == 404


def test_public_lands_need_an_administrator(client, tmp_path):
    blob, _t = lands_file()
    assert client.put("/api/structures/lands", content=blob).status_code in (401, 403)


def test_a_lands_file_removed_while_a_map_reads_it(tmp_path):
    import importlib
    pkg()
    L = importlib.import_module("mfp_structures_pkg.lands")
    blob, (x, y, z) = lands_file()
    p = tmp_path / "in.pmtiles"
    p.write_bytes(blob)
    lands = L.Lands(types.SimpleNamespace(data_dir=str(tmp_path)))
    lands.add(str(p), "padus-US-MA.pmtiles")
    held = lands.open["US-MA"]["archive"]                  # what a map request on another thread holds
    assert lands.remove("US-MA")
    assert held.tile(z, x, y)                              # still readable: not closed under the request
    lands.add(str((tmp_path / "again.pmtiles").write_bytes(blob) and tmp_path / "again.pmtiles"), "padus-US-MA.pmtiles")
    held = lands.open["US-MA"]["archive"]
    p2 = tmp_path / "other.pmtiles"
    p2.write_bytes(blob)
    lands.add(str(p2), "padus-US-MA.pmtiles")              # adding reopens every file
    assert held.tile(z, x, y)


def test_fema_answering_no_shelters_for_an_area_keeps_its_list(client):
    blob, _note = new_file()
    assert client.put("/api/structures/places", content=blob, headers=H).status_code == 200
    ctx = client.app.state.phost.ctxs["structures"]
    ctx.fema_get = lambda url: fema_page()
    assert client.put("/api/plugins/v2/structures/permissions", json={"optional": ["internet:fetch@gis.fema.gov"]}, headers=H).status_code == 200
    assert client.post("/api/structures/fema-shelters/refresh", headers=H).status_code == 200
    for _ in range(50):
        st = client.get("/api/structures", headers=H).json()
        if st["fema"]["job"]["step"] in ("done", "failed"):
            break
        time.sleep(0.1)
    assert st["fema"]["job"]["step"] == "done" and st["fema"]["job"]["got"] == {"Massachusetts": 0}, st["fema"]["job"]
    assert [f["properties"]["title"] for f in shapes(client, "shelters")] == ["Example High School"]
