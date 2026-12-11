"""Places 1.3: libraries (IMLS), FEMA's shelter locations, dams (National Inventory of Dams) and power plants (EIA-860)
read by the builder from small made-up samples (no network); dams coloured by hazard potential and libraries kept out
of the emergency numbers; the shelters open now fetched from a stand-in FEMA service only when allowed and online,
kept with their time; and the public lands (PAD-US) tiles brought in, served and taken away. Every place, number and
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
    assert a["note"] == ("A place that can be opened as a shelter: it is not open unless it is on the map of shelters open now. Room for about 350 people. "
                         "Wheelchair accessible. Pets: Service animals only. Generator on site. Run by Example Red Cross Chapter.")
    assert "Room for about 40 people." in b["note"] and "In the 100-year floodplain." in b["note"] and b["phone"] == ""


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


def test_index_keeps_place_and_lands_files_apart(tmp_path):
    B = builder()
    B.write_index(str(tmp_path), {"area": "Massachusetts", "code": "US-MA", "file": "places-US-MA.json.gz", "bytes": 10})
    B.write_index(str(tmp_path), {"area": "Massachusetts", "code": "US-MA", "kind": "lands", "file": "padus-US-MA.pmtiles", "bytes": 20})
    B.write_index(str(tmp_path), {"area": "Massachusetts", "code": "US-MA", "kind": "lands", "file": "padus-US-MA.pmtiles", "bytes": 30})
    files = json.loads((tmp_path / "index.json").read_text())["files"]
    assert [(f["file"], f["bytes"]) for f in files] == [("places-US-MA.json.gz", 10), ("padus-US-MA.pmtiles", 30)]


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
            "sources": {"usace-nid": {"name": "National Inventory of Dams", "as_of": "2026-12-11", "licence": "Published by USACE for public download; no licence stated"},
                        "eia-860": {"name": "EIA-860 power plants", "as_of": "2025", "licence": "Public domain"},
                        "imls": {"name": "IMLS Public Libraries Survey", "as_of": "FY 2024", "licence": "Public domain (U.S. Government work)"},
                        "fema-shelters": {"name": "FEMA shelter locations", "as_of": "2026-12-11", "licence": "no licence stated"}},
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
    for lid in ("dams", "power", "open_shelters", "lands"):
        assert "structures." + lid in layers


# ---- shelters open now
def open_module():
    import importlib
    pkg()
    return importlib.import_module("mfp_structures_pkg.shelters")


def wait_quiet(o):
    for _ in range(200):
        if not o.busy:
            return
        time.sleep(0.02)


OPEN = {"NSS/OpenShelters": {"features": [
    {"attributes": {"shelter_id": 501, "shelter_name": "Example Middle School", "address": "9 Example Rd", "city": "Boston", "state": "MA", "zip": "02118",
                    "shelter_status": "OPEN", "total_population": 22, "evacuation_capacity": 200, "wheelchair_accessible": "YES", "org_name": "Example Partner"},
     "geometry": {"x": -71.07, "y": 42.34}},
    {"attributes": {"shelter_id": 502, "shelter_name": "Example Closed Hall", "shelter_status": "CLOSED"}, "geometry": {"x": -71.06, "y": 42.35}},
    {"attributes": {"shelter_id": 503, "shelter_name": "Far Away Gym", "shelter_status": "OPEN"}, "geometry": {"x": -94.5, "y": 36.2}}]}}
VIEW = (-71.2, 42.3, -71.0, 42.4)


def test_open_shelters_only_when_allowed_and_online(tmp_path):
    mod = open_module()
    # not allowed: nothing asked, nothing shown
    ctx = FakeCtx(OPEN)
    o = mod.OpenShelters(ctx, lambda host: False, path=str(tmp_path / "open.json"))
    assert o.layer(VIEW, "#e4572e")["features"] == [] and ctx.asked == [] and o.status()["can"] is False
    # dark: nothing asked either
    ctx = FakeCtx(OPEN, dark=True)
    o = mod.OpenShelters(ctx, lambda host: True, path=str(tmp_path / "open.json"))
    o.layer(VIEW, "#e4572e")
    wait_quiet(o)
    assert ctx.asked == [] and o.status()["count"] == 0
    # allowed and online: fetched once, the open ones kept with their time, and shown with it
    ctx = FakeCtx(OPEN)
    o = mod.OpenShelters(ctx, lambda host: True, path=str(tmp_path / "open.json"))
    offered = []
    o.on_new = lambda: offered.append(o.credit())
    o.layer(VIEW, "#e4572e")
    wait_quiet(o)
    assert len(offered) == 1 and "fetched 20" in offered[0]                 # the layer is offered again, its attribution with the time
    assert len(ctx.asked) == 1 and "gis.fema.gov" in ctx.asked[0] and "poc" not in ctx.asked[0] and "email" not in ctx.asked[0]
    feats = o.layer(VIEW, "#e4572e")["features"]
    wait_quiet(o)
    assert [f["properties"]["title"] for f in feats] == ["Example Middle School"] and len(ctx.asked) == 1     # kept: not asked again
    p = feats[0]["properties"]
    assert p["lines"][:4] == ["Open now, as FEMA listed it just now.", "22 people here, room for 200.", "Wheelchair accessible.", "Run by Example Partner."]
    assert p["lines"][-1] == "Source: FEMA open shelters (FEMA, Mass Care, American Red Cross)" and p["address"] == "9 Example Rd, Boston MA 02118"
    assert o.status()["count"] == 2 and "fetched 20" in o.credit()
    # kept on disk: shown offline, with its age; dark says it isn't refreshed
    kept = json.loads((tmp_path / "open.json").read_text())
    kept["at"] -= 3 * 3600
    (tmp_path / "open.json").write_text(json.dumps(kept))
    ctx = FakeCtx(OPEN, dark=True)
    o = mod.OpenShelters(ctx, lambda host: True, path=str(tmp_path / "open.json"))
    p = o.layer(VIEW, "#e4572e")["features"][0]["properties"]
    wait_quiet(o)
    assert ctx.asked == [] and p["lines"][0] == "Open now, as FEMA listed it 3 h ago." and "MeshFu is dark, so this list is not being refreshed." in p["lines"]
    # online again and older than the refresh time: asked again
    ctx = FakeCtx(OPEN)
    o = mod.OpenShelters(ctx, lambda host: True, path=str(tmp_path / "open.json"))
    o.at -= mod.EVERY
    o.layer(VIEW, "#e4572e")
    wait_quiet(o)
    assert len(ctx.asked) == 1 and o.status()["age"] < 60


def test_open_shelters_service_down(tmp_path):
    mod = open_module()
    ctx = FakeCtx({})
    o = mod.OpenShelters(ctx, lambda host: True, path=str(tmp_path / "open.json"))
    o.layer(VIEW, "#e4572e")
    wait_quiet(o)
    assert o.status()["error"] == "HTTP 404" and o.status()["count"] == 0
    assert o.refresh() is False                                             # not asked again at once after a failure


def test_open_shelters_refresh_route(client):
    r = client.post("/api/structures/open-shelters/refresh", headers=H)
    assert r.status_code == 409 and "gis.fema.gov" in r.json()["detail"]   # the permission is off until an administrator allows it
    st = client.get("/api/structures", headers=H).json()
    assert st["can"]["shelters"] is False and st["open_shelters"]["count"] == 0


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
