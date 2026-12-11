#!/usr/bin/env python3
"""Makes a MeshFu place file for one administrative division (a US state or a Canadian province): points with a kind,
a name, a position and, where the source has them, a phone number, an address, a website and an id. The Places plugin
reads these files (and matches the same place across sources when it shows them); nothing here is needed on a MeshFu
server.

Sources, each kept in the file with its own date and licence (rows are never merged here, so each keeps its licence):
  - OpenStreetMap, from a Geofabrik extract (.osm.pbf): police, fire, hospitals, clinics, pharmacies, shelters, schools,
    groceries, fuel, drinking water, defibrillators, fire hydrants, sirens, emergency phones, named peaks, passes, falls
    and springs, and more. ODbL 1.0: credit "(c) OpenStreetMap contributors". The OpenStreetMap rows stay under the ODbL;
    the file is a collection of independent databases, so the other sources' rows keep their own licences.
  - HRSA health center sites (US): clinics with phone numbers. Public domain (U.S. Government work).
  - Overture Maps Places (--overture): businesses and services with phone numbers, only places Overture rates at
    confidence 0.90 or more and not permanently closed, inside the area's outline. Read by bounding box from Overture's
    public GeoParquet with DuckDB; nothing else is downloaded. Each place keeps Overture's licence for its sources
    (CDLA-Permissive-2.0, Apache-2.0 or CC0-1.0); Overture's places hold no OpenStreetMap data.
  - Statistics Canada's open databases (Canada): healthcare facilities, educational facilities, cultural and art
    facilities. Open Government Licence - Canada.
  - NCES EDGE school locations (US): public (2024-25), private (2023-24) and post-secondary (2025-26). Public domain.
  - USGS GNIS named features (US): summits, gaps, falls, springs, cliffs, pillars, arches, ridges, rapids, crossings and
    glaciers. Public domain.
  - NREL Alternative Fuels Data Center (US and Canada): public EV charging, propane and other fuel stations; from the
    bulk CSV a person downloads from afdc.energy.gov (--afdc), or the API with a key (--afdc-key or NREL_API_KEY).
    "May be used for any purpose" (AFDC terms), no endorsement implied.
  - Stream gauges (--gauges): USGS gauges reporting now (api.waterdata.usgs.gov) and NOAA's NWS forecast gauges
    (api.water.noaa.gov), public domain; Water Survey of Canada real-time stations (api.weather.gc.ca), Environment and
    Climate Change Canada Data Servers End-use Licence ("Data Source: Environment and Climate Change Canada"). Only
    where they are; MeshFu fetches their readings itself, when online and allowed.
  - Optional: the archived HIFLD (Homeland Infrastructure Foundation-Level Data) law enforcement, hospital and urgent
    care files, as CSV or GeoJSON downloaded by hand (HIFLD Open closed in 2025; its 2022 data is in archives such as
    the Data Rescue Project's). U.S. Government work, public domain. Labelled with the date given (--hifld-date).
  - IMLS Public Libraries Survey (US, --imls, fetched with --fetch): central and branch libraries with their phone
    numbers (not bookmobiles). Public domain (U.S. Government work).
  - FEMA shelter locations (US, --fema): places that can be opened as shelters, with their capacity, wheelchair access,
    pets and generator where FEMA lists them; never the contact people's names, emails or phones. From FEMA's public
    ESF#6 Shelter System service; no licence is stated. Whether one is open now the Places plugin asks FEMA itself.
  - National Inventory of Dams (US, --nid, fetched with --fetch): dams with their hazard potential (what a failure
    would cost, not the dam's condition), height, river and purpose. USACE; no licence is stated (U.S. Government work).
  - EIA-860 (US, --eia860, fetched with --fetch): power plants with operating generators, their total capacity and
    main fuel. Public domain.
  - PAD-US 4.1 public lands (US, --padus): fee lands (forests, parks, refuges, conservation land) with their manager,
    designation and public access, as a PMTiles file beside the place file (needs tippecanoe). From USGS's PAD-US
    feature service. Public domain.

Needs pyosmium (and duckdb for --overture, pyshp for the private-school shapefile, openpyxl for EIA-860), installed
only where this runs:
    python3 -m venv venv && venv/bin/pip install -r requirements.txt
    venv/bin/python build_places.py --area US-VT --fetch work/ --overture --gauges --out out/
    venv/bin/python build_places.py --area CA-NB --fetch work/ --overture --gauges --out out/
"""
import argparse, csv, datetime, gzip, io, json, math, os, re, shlex, subprocess, sys, time, urllib.parse, urllib.request, zipfile

HRSA_URL = "https://data.hrsa.gov/DataDownload/DD_Files/Health_Center_Service_Delivery_and_LookAlike_Sites.csv"
GEOFABRIK = {"US": "https://download.geofabrik.de/north-america/us/%s-latest.osm.pbf",
             "CA": "https://download.geofabrik.de/north-america/canada/%s-latest.osm.pbf"}
FIELDS = ["kind", "name", "lat", "lon", "phone", "address", "website", "source", "as_of", "er", "note", "ref"]
STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado", "CT": "Connecticut",
    "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming", "PR": "Puerto Rico",
}
PROVINCES = {
    "AB": "Alberta", "BC": "British Columbia", "MB": "Manitoba", "NB": "New Brunswick", "NL": "Newfoundland and Labrador",
    "NS": "Nova Scotia", "NT": "Northwest Territories", "NU": "Nunavut", "ON": "Ontario", "PE": "Prince Edward Island",
    "QC": "Quebec", "SK": "Saskatchewan", "YT": "Yukon",
}
OVERTURE_MIN_CONFIDENCE = 0.90       # chosen from the data: from 0.90 up, half or more of Overture's emergency, health,
                                     # food and fuel places in Vermont were confirmed by an OpenStreetMap or HRSA place of
                                     # the same kind within 200 m; below 0.65 under a third were
SOURCES = {
    "hrsa": {"name": "HRSA health center sites", "licence": "Public domain (U.S. Government work)",
             "credit": "Health Resources and Services Administration, Health Center Service Delivery and Look-Alike Sites", "url": HRSA_URL},
    "osm": {"name": "OpenStreetMap", "licence": "ODbL 1.0", "credit": "© OpenStreetMap contributors (ODbL 1.0)",
            "url": "https://www.openstreetmap.org/copyright"},
    "overture": {"name": "Overture Maps Places", "licence": "CDLA-Permissive-2.0, Apache-2.0 or CC0-1.0, by each place's sources; no OpenStreetMap data",
                 "credit": "Overture Maps Foundation, Places", "url": "https://docs.overturemaps.org/guides/places/"},
    "statcan-odhf": {"name": "Statistics Canada, Open Database of Healthcare Facilities", "licence": "Open Government Licence - Canada",
                     "credit": "Contains information licensed under the Open Government Licence - Canada (Statistics Canada, Open Database of Healthcare Facilities)",
                     "url": "https://www.statcan.gc.ca/en/lode/databases/odhf"},
    "statcan-odef": {"name": "Statistics Canada, Open Database of Educational Facilities", "licence": "Open Government Licence - Canada",
                     "credit": "Contains information licensed under the Open Government Licence - Canada (Statistics Canada, Open Database of Educational Facilities)",
                     "url": "https://www.statcan.gc.ca/en/lode/databases/odef"},
    "statcan-odcaf": {"name": "Statistics Canada, Open Database of Cultural and Art Facilities", "licence": "Open Government Licence - Canada",
                      "credit": "Contains information licensed under the Open Government Licence - Canada (Statistics Canada, Open Database of Cultural and Art Facilities)",
                      "url": "https://www.statcan.gc.ca/en/lode/databases/odcaf"},
    "nces-public": {"name": "NCES EDGE public school locations", "licence": "Public domain (U.S. Government work)",
                    "credit": "National Center for Education Statistics, EDGE school locations", "url": "https://nces.ed.gov/programs/edge/Geographic/SchoolLocations"},
    "nces-private": {"name": "NCES EDGE private school locations", "licence": "Public domain (U.S. Government work)",
                     "credit": "National Center for Education Statistics, EDGE school locations", "url": "https://nces.ed.gov/programs/edge/Geographic/SchoolLocations"},
    "nces-postsec": {"name": "NCES EDGE post-secondary school locations", "licence": "Public domain (U.S. Government work)",
                     "credit": "National Center for Education Statistics, EDGE school locations", "url": "https://nces.ed.gov/programs/edge/Geographic/SchoolLocations"},
    "gnis": {"name": "USGS Geographic Names Information System", "licence": "Public domain (USGS)",
             "credit": "U.S. Geological Survey, Geographic Names Information System", "url": "https://www.usgs.gov/us-board-on-geographic-names/download-gnis-data"},
    "nrel-afdc": {"name": "Alternative Fuels Data Center stations", "licence": "Free to use for any purpose under AFDC's terms; no endorsement implied",
                  "credit": "U.S. Department of Energy, Alternative Fuels Data Center (NREL)", "url": "https://afdc.energy.gov/data_download"},
    "usgs-water": {"name": "USGS stream gauges", "licence": "Public domain (U.S. Government work)",
                   "credit": "U.S. Geological Survey, Water Data for the Nation", "url": "https://api.waterdata.usgs.gov/"},
    "nws": {"name": "NOAA NWS forecast gauges", "licence": "Public domain (U.S. Government work)",
            "credit": "NOAA National Weather Service, National Water Prediction Service", "url": "https://water.noaa.gov/"},
    "wsc": {"name": "Water Survey of Canada stations", "licence": "Environment and Climate Change Canada Data Servers End-use Licence",
            "credit": "Data Source: Environment and Climate Change Canada", "url": "https://eccc-msc.github.io/open-data/licence/readme_en/"},
    "hifld-police": {"name": "HIFLD local law enforcement (archived)", "licence": "Public domain (U.S. Government work)",
                     "credit": "Homeland Infrastructure Foundation-Level Data, Local Law Enforcement Locations (archived copy)", "url": ""},
    "hifld-hospitals": {"name": "HIFLD hospitals (archived)", "licence": "Public domain (U.S. Government work)",
                        "credit": "Homeland Infrastructure Foundation-Level Data, Hospitals (archived copy)", "url": ""},
    "hifld-urgent-care": {"name": "HIFLD urgent care (archived)", "licence": "Public domain (U.S. Government work)",
                          "credit": "Homeland Infrastructure Foundation-Level Data, Urgent Care Facilities (archived copy)", "url": ""},
    "imls": {"name": "IMLS Public Libraries Survey", "licence": "Public domain (U.S. Government work)",
             "credit": "Institute of Museum and Library Services, Public Libraries Survey", "url": "https://www.imls.gov/research-evaluation/surveys/public-libraries-survey-pls"},
    "fema-shelters": {"name": "FEMA shelter locations", "licence": "Published by FEMA as a public map service; no licence stated (data from FEMA, Mass Care and the American Red Cross)",
                      "credit": "FEMA ESF#6 Shelter System (FEMA, Mass Care, American Red Cross)", "url": "https://gis.fema.gov/arcgis/rest/services/NSS/FEMA_NSS/FeatureServer"},
    "usace-nid": {"name": "National Inventory of Dams", "licence": "Published by USACE for public download; no licence stated (U.S. Government work)",
                  "credit": "U.S. Army Corps of Engineers, National Inventory of Dams", "url": "https://nid.sec.usace.army.mil/"},
    "eia-860": {"name": "EIA-860 power plants", "licence": "Public domain (EIA: U.S. government publications are not subject to copyright)",
                "credit": "U.S. Energy Information Administration, Form EIA-860", "url": "https://www.eia.gov/electricity/data/eia860/"},
}
# Statistics Canada's files (their LODE pages and Canada's open data catalogue link these)
STATCAN = {"odhf": "https://www150.statcan.gc.ca/n1/en/pub/13-26-0001/2020001/ODHF_v1.1.zip",
           "odef": "https://www150.statcan.gc.ca/n1/en/pub/37-26-0001/2022001/ODEF_v2.1.zip",
           "odcaf": "https://www150.statcan.gc.ca/n1/en/pub/21-26-0001/2020001/ODCAF_V1.0.zip"}
NCES = {"public": "https://nces.ed.gov/programs/edge/data/EDGE_GEOCODE_PUBLICSCH_2425.zip",
        "private": "https://nces.ed.gov/programs/edge/data/EDGE_GEOCODE_PRIVATESCH_2324.zip",
        "postsec": "https://nces.ed.gov/programs/edge/data/EDGE_GEOCODE_POSTSECSCH_2526.zip"}
GNIS_URL = "https://prd-tnm.s3.amazonaws.com/StagedProducts/GeographicNames/DomesticNames/DomesticNames_%s_Text.zip"
USGS_WATER = "https://api.waterdata.usgs.gov/ogcapi/v1/collections"
NWPS = "https://api.water.noaa.gov/nwps/v1"
WSC = "https://api.weather.gc.ca/collections"
AFDC_API = "https://developer.nlr.gov/api/alt-fuel-stations/v1.csv"
IMLS_URL = "https://www.imls.gov/sites/default/files/2026-06/pls_fy2024_csv.zip"
NID_URL = "https://nid.sec.usace.army.mil/api/nation/csv"
EIA860_URL = "https://www.eia.gov/electricity/data/eia860/xls/eia8602025.zip"
FEMA_SHELTERS = "https://gis.fema.gov/arcgis/rest/services/NSS/FEMA_NSS/FeatureServer/5/query"


def area_of(code):
    """("US"|"CA", two-letter code, name) for an area code such as US-VT or CA-NB (or a bare US state code)."""
    code = str(code or "").strip().upper()
    if "-" not in code:
        code = "US-" + code
    country, _, sub = code.partition("-")
    names = STATES if country == "US" else PROVINCES if country == "CA" else {}
    if sub not in names:
        raise ValueError("unknown area " + code)
    return country, sub, names[sub]


def clean(v, n=200):
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def title(name):
    """HIFLD writes names in capitals: written as a name instead (state codes and the like stay in capitals)."""
    name = clean(name)
    if not (name and name == name.upper() and re.search(r"[A-Z]{3}", name)):
        return name
    keep = set(STATES) | {"US", "PD", "FD", "EMS", "VFD", "II", "III", "IV"}
    small = {"OF", "AND", "THE", "AT", "IN", "ON", "FOR"}
    words = name.split()
    cap = lambda w: "-".join(x.capitalize() for x in w.split("-"))      # VERMONT-NEW HAMPSHIRE: Vermont-New Hampshire
    return " ".join(w if w in keep else w.lower() if (w in small and i) else cap(w) for i, w in enumerate(words))


def has_phone(p):
    return len(re.sub(r"\D", "", str(p or ""))) >= 7


def addr(street, city, state, zipc):
    z = clean(zipc).upper()
    z = z[:5] if re.match(r"\d{5}", z) else (z[:3] + " " + z[-3:] if re.fullmatch(r"[A-Z]\d[A-Z] ?\d[A-Z]\d", z) else z[:10])
    town = " ".join(x for x in (clean(city), clean(state), z) if x)
    return ", ".join(x for x in (clean(street), town) if x)


def site(v):
    v = clean(v, 300)
    if v and not re.match(r"(?i)https?://", v) and re.match(r"(?i)www\.|[a-z0-9-]+\.[a-z]{2,}(/|$)", v):
        v = "https://" + v
    return v if re.match(r"(?i)https?://\S+$", v) else ""


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---- HRSA
def read_hrsa(path, abbr):
    rows, as_of = [], ""
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        for r in csv.DictReader(fh):
            if r.get("Site State Abbreviation") != abbr or r.get("Site Status Description") != "Active":
                continue
            if r.get("Health Center Location Type Description") == "Mobile":
                continue                                    # a van: the address is only where it is kept
            lon, lat = num(r.get("Geocoding Artifact Address Primary X Coordinate")), num(r.get("Geocoding Artifact Address Primary Y Coordinate"))
            if lat is None or lon is None:
                continue
            m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", r.get("Data Warehouse Record Create Date") or "")
            if m and not as_of:
                as_of = "%s-%02d-%02d" % (m.group(3), int(m.group(1)), int(m.group(2)))
            note = []
            if "School" in (r.get("Health Center Service Delivery Site Location Setting Description") or ""):
                note.append("At a school")
            if r.get("Health Center Location Type Description") == "Seasonal":
                note.append("Seasonal")
            rows.append({"kind": "clinic", "name": clean(r.get("Site Name")), "lat": round(lat, 6), "lon": round(lon, 6),
                         "phone": clean(r.get("Site Telephone Number"), 60), "address": addr(r.get("Site Address"), r.get("Site City"), abbr, r.get("Site Postal Code")),
                         "website": site(r.get("Site Web Address")), "source": "hrsa", "er": None, "note": ", ".join(note)})
    return rows, as_of or datetime.date.fromtimestamp(os.path.getmtime(path)).isoformat()


# ---- OpenStreetMap
def osm_kind(t):
    a, hc, shop, em, tour = t.get("amenity"), t.get("healthcare"), t.get("shop"), t.get("emergency"), t.get("tourism")
    nat, named = t.get("natural"), bool(t.get("name"))
    # emergency equipment (emergency=yes and the like are access tags, not things)
    if em == "defibrillator":
        return "aed"
    if em == "fire_hydrant":
        return "hydrant"
    if em in ("suction_point", "water_tank", "fire_water_pond"):
        return "fire_water"
    if em == "siren":
        return "siren"
    if em in ("lifeguard", "lifeguard_tower", "lifeguard_base", "lifeguard_platform"):
        return "lifeguard"
    if em in ("phone", "emergency_phone"):
        return "emergency_phone"
    if a == "police":
        return "police"
    if a == "fire_station":
        return "fire"
    if em == "ambulance_station":
        return "ambulance"
    if a == "hospital" or hc == "hospital":
        return "hospital"
    if a in ("clinic", "doctors") or hc in ("clinic", "centre", "doctor"):
        if t.get("urgent_care") == "yes" or "urgent_care" in (t.get("healthcare:speciality") or "") or "urgent care" in (t.get("name") or "").lower():
            return "urgent_care"
        return "clinic" if (a == "clinic" or hc in ("clinic", "centre")) else "doctor"
    if a == "pharmacy" or hc == "pharmacy":
        return "pharmacy"
    if a == "social_facility" and t.get("social_facility") == "shelter":
        return "shelter"
    if em == "assembly_point":
        return "assembly_point"
    if (a == "shelter" and t.get("shelter_type") in ("basic_hut", "lean_to")) or tour in ("alpine_hut", "wilderness_hut"):
        return "hut"
    if a == "school":
        return "school"
    if a in ("college", "university"):
        return "college"
    if shop in ("supermarket", "grocery", "greengrocer", "general"):
        return "grocery"
    if shop == "convenience":
        return "convenience"
    if a == "fuel":
        return "fuel"
    if a in ("drinking_water", "water_point") or (t.get("drinking_water") == "yes" and (t.get("man_made") in ("water_well", "water_tap") or t.get("natural") == "spring")):
        return "water"
    if a == "charging_station":
        return "ev_charging"
    if a == "library":
        return "library"
    if a == "community_centre":
        return "community_center"
    if a == "food_bank" or t.get("social_facility") == "food_bank":
        return "food_bank"
    if tour == "museum" or a in ("arts_centre", "theatre"):
        return "culture"
    if a == "townhall":
        return "town_hall"
    if a == "post_office":
        return "post_office"
    if a == "courthouse":
        return "courthouse"
    if a == "ranger_station":
        return "ranger"
    if tour == "camp_site":
        return "campground"
    if t.get("highway") == "trailhead":
        return "trailhead"
    # named natural features (the US has GNIS for these too; elsewhere OpenStreetMap is the source)
    if named and nat in ("peak", "volcano"):
        return "summit"
    if named and (nat == "saddle" or t.get("mountain_pass") == "yes"):
        return "gap"
    if named and (nat == "waterfall" or t.get("waterway") == "waterfall"):
        return "falls"
    if named and nat == "spring":
        return "spring"
    if named and nat in ("cliff", "arch", "rock", "stone", "cave_entrance", "glacier"):
        return "landmark"
    return None


WANTED_KEYS = ("amenity", "healthcare", "shop", "emergency", "tourism", "highway", "man_made", "natural", "mountain_pass", "waterway", "social_facility")


def osm_row(kind, t, lat, lon, abbr):
    phones = []
    for k in ("phone", "contact:phone", "contact:mobile"):
        for p in str(t.get(k) or "").split(";"):
            if has_phone(p) and p.strip() not in phones:
                phones.append(p.strip())
    street = " ".join(x for x in (t.get("addr:housenumber"), t.get("addr:street")) if x)
    er = None
    if kind == "hospital" and t.get("emergency") in ("yes", "no"):
        er = t.get("emergency") == "yes"
    note = ""
    if kind == "landmark":
        note = {"cliff": "Cliff", "arch": "Arch", "rock": "Rock", "stone": "Stone", "cave_entrance": "Cave entrance", "glacier": "Glacier"}.get(t.get("natural"), "")
    elif kind == "summit" and num(t.get("ele")) is not None:
        note = "Elevation %d m (%d ft)" % (round(num(t.get("ele"))), round(num(t.get("ele")) / 0.3048))
    elif kind == "aed" and t.get("indoor") == "yes":
        note = "Indoors"
    return {"kind": kind, "name": clean(t.get("name") or t.get("official_name")), "lat": round(lat, 6), "lon": round(lon, 6),
            "phone": "; ".join(phones)[:120], "address": addr(street, t.get("addr:city"), t.get("addr:state") or t.get("addr:province") or (abbr if street else ""), t.get("addr:postcode")),
            "website": site(t.get("website") or t.get("contact:website") or t.get("url")), "source": "osm", "er": er, "note": note}


def read_osm(path, abbr):
    import osmium                                       # pyosmium: only in the builder's own environment

    class Handler(osmium.SimpleHandler):
        def __init__(self):
            super().__init__()
            self.rows = []

        def tags(self, o):
            if not o.tags or not any(k in o.tags for k in WANTED_KEYS):
                return None
            return {k: v for k, v in o.tags}

        def node(self, n):
            t = self.tags(n)
            k = osm_kind(t) if t else None
            if k and n.location.valid():
                self.rows.append(osm_row(k, t, n.location.lat, n.location.lon, abbr))

        def area(self, a):                              # closed ways and multipolygons: their middle
            t = self.tags(a)
            k = osm_kind(t) if t else None
            if not k:
                return
            pts = [(nd.lat, nd.lon) for ring in a.outer_rings() for nd in ring if nd.location.valid()]
            if pts:
                self.rows.append(osm_row(k, t, sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts), abbr))

    h = Handler()
    h.apply_file(path, locations=True)
    stamp = osmium.io.Reader(path, osmium.osm.osm_entity_bits.NOTHING).header().get("osmosis_replication_timestamp") or ""
    as_of = stamp[:10] if re.match(r"\d{4}-\d\d-\d\d", stamp) else datetime.date.fromtimestamp(os.path.getmtime(path)).isoformat()
    return h.rows, as_of


# ---- HIFLD (archived copies, read from files a person downloaded)
def read_table(path):
    """Rows of a CSV, or the features of a GeoJSON file (properties, with the point's position as LONGITUDE/LATITUDE)."""
    if path.lower().endswith((".geojson", ".json")):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        out = []
        for f in data.get("features", []):
            p = {str(k).upper(): v for k, v in (f.get("properties") or {}).items()}
            g = f.get("geometry") or {}
            if g.get("type") == "Point":
                p.setdefault("LONGITUDE", g["coordinates"][0])
                p.setdefault("LATITUDE", g["coordinates"][1])
            out.append(p)
        return out
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        return [{str(k).strip().upper(): v for k, v in r.items() if k} for r in csv.DictReader(fh)]


def read_hifld(path, kind, source, abbr):
    rows = []
    for r in read_table(path):
        if clean(r.get("STATE")).upper() != abbr:
            continue
        if clean(r.get("STATUS")).upper() in ("CLOSED", "NOT AVAILABLE - CLOSED"):
            continue
        lat, lon = num(r.get("LATITUDE") or r.get("Y")), num(r.get("LONGITUDE") or r.get("X"))
        if lat is None or lon is None:
            continue
        phone = clean(r.get("TELEPHONE"), 60)
        note = ""
        if kind == "hospital":
            t = clean(r.get("TYPE")).upper()
            note = {"CRITICAL ACCESS": "Critical access hospital", "PSYCHIATRIC": "Psychiatric hospital", "CHILDREN": "Children's hospital",
                    "MILITARY": "Military hospital", "REHABILITATION": "Rehabilitation hospital", "LONG TERM CARE": "Long-term care hospital"}.get(t, "")
        rows.append({"kind": kind, "name": title(r.get("NAME")), "lat": round(lat, 6), "lon": round(lon, 6), "phone": phone if has_phone(phone) else "",
                     "address": addr(title(r.get("ADDRESS")), title(r.get("CITY")), abbr, r.get("ZIP")), "website": site(r.get("WEBSITE")),
                     "source": source, "er": None, "note": note})
    return rows


# ---- Overture Maps Places (by the area's outline, read from Overture's public GeoParquet with DuckDB)
# the finest category in Overture's taxonomy -> a kind; only what Places shows
OVERTURE_KINDS = {
    "hospital": "hospital", "emergency_department": "hospital", "emergency_or_urgent_care_facility": "urgent_care",
    "urgent_care_clinic": "urgent_care", "walk_in_clinic": "urgent_care", "primary_care_or_general_clinic": "clinic",
    "pediatric_clinic": "clinic", "community_health_center": "clinic", "medical_center": "clinic", "clinic": "clinic",
    "pharmacy_and_drug_store": "pharmacy", "pharmacy": "pharmacy", "police_station": "police", "fire_station": "fire",
    "ambulance_and_ems_service": "ambulance", "grocery_store": "grocery", "supermarket": "grocery", "convenience_store": "convenience",
    "gas_station": "fuel", "fueling_station": "fuel", "ev_charging_station": "ev_charging", "elementary_school": "school",
    "middle_school": "school", "high_school": "school", "college_university": "college", "post_office": "post_office",
    "town_hall": "town_hall", "courthouse": "courthouse", "homeless_shelter": "shelter", "food_bank": "food_bank",
    "library": "library", "community_center": "community_center", "campground": "campground",
}


def overture_release():
    """The newest Overture release, from the list of its public bucket."""
    with urllib.request.urlopen("https://overturemaps-us-west-2.s3.amazonaws.com/?list-type=2&prefix=release/&delimiter=/", timeout=60) as r:
        names = re.findall(r"<Prefix>release/([0-9][^<]*)/</Prefix>", r.read().decode())
    if not names:
        raise SystemExit("Overture's list of releases could not be read")
    return sorted(names)[-1]


def read_overture(country, sub, release, work):
    import duckdb                                       # only in the builder's own environment
    con = duckdb.connect()
    ext = os.path.join(work, "duckdb-ext")
    os.makedirs(ext, exist_ok=True)
    con.execute("SET home_directory=?", [work])
    con.execute("SET extension_directory=?", [ext])
    con.execute("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial; SET s3_region='us-west-2'")
    base = "s3://overturemaps-us-west-2/release/%s/theme=%%s/type=%%s/*" % release
    # the area: Overture's own outline of the state or province (its land and its waters)
    con.execute("CREATE TABLE area AS SELECT ST_Union_Agg(geometry) AS g FROM read_parquet(?, hive_partitioning=1) WHERE subtype='region' AND region=?",
                [base % ("divisions", "division_area"), "%s-%s" % (country, sub)])
    box = con.execute("SELECT ST_XMin(g), ST_YMin(g), ST_XMax(g), ST_YMax(g) FROM area").fetchone()
    if not box or box[0] is None:
        raise SystemExit("Overture has no outline for %s-%s" % (country, sub))
    leaves = list(OVERTURE_KINDS)
    q = """SELECT names.primary, taxonomy.hierarchy[-1], phones, websites, addresses, ST_Y(p.geometry), ST_X(p.geometry), confidence
           FROM read_parquet(?, hive_partitioning=1) p, area
           WHERE p.bbox.xmin BETWEEN ? AND ? AND p.bbox.ymin BETWEEN ? AND ? AND confidence >= ?
             AND coalesce(operating_status, 'open') <> 'permanently_closed' AND taxonomy.hierarchy[-1] IN (SELECT unnest(?))
             AND ST_Intersects(area.g, p.geometry)"""
    rows = []
    for name, leaf, phones, sites, addrs, lat, lon, conf in con.execute(q, [base % ("places", "place"), box[0], box[2], box[1], box[3],
                                                                           OVERTURE_MIN_CONFIDENCE, leaves]).fetchall():
        kind = OVERTURE_KINDS.get(leaf)
        if not kind or lat is None:
            continue
        a = (addrs or [{}])[0] or {}
        rows.append({"kind": kind, "name": clean(name), "lat": round(lat, 6), "lon": round(lon, 6),
                     "phone": "; ".join(p for p in (phones or []) if has_phone(p))[:120],
                     "address": addr(a.get("freeform"), a.get("locality"), a.get("region") or sub, a.get("postcode")),
                     "website": site((sites or [""])[0]), "source": "overture", "er": True if leaf == "emergency_department" else None, "note": ""})
    return rows, release[:10]


# ---- Statistics Canada's open databases (Canada)
def _csv_in(path, name_like):
    """The rows of the CSV whose name contains name_like, from a zip or a CSV file (StatCan writes Windows-1252)."""
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            # by the file's own name: the folder's name (ODCAF_V1.0/) would match its Data_Sources.csv too
            inner = next(n for n in z.namelist() if n.lower().endswith(".csv") and name_like in n.rsplit("/", 1)[-1].lower())
            blob = z.read(inner)
    else:
        blob = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return list(csv.DictReader(io.StringIO(blob.decode(enc), newline="")))
        except UnicodeDecodeError:
            continue
    return []


def _sc(v):
    """A Statistics Canada value: ".." and "..." mean "not given"."""
    v = clean(v)
    return "" if not v.strip(".") else v


def _title_town(s):
    s = _sc(s)
    return s.title() if s and s == s.lower() else s


def read_odhf(path, sub):
    kinds = {"hospitals": "hospital", "ambulatory health care services": "clinic", "nursing and residential care facilities": "care_home"}
    rows = []
    for r in _csv_in(path, "odhf"):
        if clean(r.get("province")).upper() != sub:
            continue
        kind, lat, lon = kinds.get(clean(r.get("odhf_facility_type")).lower()), num(r.get("latitude")), num(r.get("longitude"))
        if not kind or lat is None or lon is None:
            continue
        street = " ".join(x for x in (_sc(r.get("street_no")), _title_town(r.get("street_name"))) if x)
        rows.append({"kind": kind, "name": clean(r.get("facility_name")), "lat": round(lat, 6), "lon": round(lon, 6), "phone": "",
                     "address": addr(street, _title_town(r.get("city")), sub, _sc(r.get("postal_code"))), "website": "", "source": "statcan-odhf", "er": None, "note": ""})
    return rows


def read_odef(path, sub):
    rows = []
    for r in _csv_in(path, "odef"):
        if clean(r.get("Prov_Terr")).upper() != sub:
            continue
        lat, lon = num(r.get("Latitude")), num(r.get("Longitude"))
        if lat is None or lon is None:
            continue
        kind = "college" if clean(r.get("ISCED4Plus")) == "1" else "school"
        street = " ".join(x for x in (_sc(r.get("Street_No")), _title_town(r.get("Street_Name"))) if x)
        rows.append({"kind": kind, "name": clean(r.get("Facility_Name")), "lat": round(lat, 6), "lon": round(lon, 6), "phone": "",
                     "address": addr(street, _title_town(r.get("City")), sub, _sc(r.get("Postal_Code"))), "website": "", "source": "statcan-odef", "er": None, "note": ""})
    return rows


def read_odcaf(path, sub):
    kinds = {"library or archives": "library", "museum": "culture", "gallery": "culture", "theatre/performance and concert hall": "culture",
             "art or cultural centre": "culture", "heritage or historic site": "culture"}
    rows = []
    for r in _csv_in(path, "odcaf"):
        if clean(r.get("Prov_Terr")).upper() != sub:
            continue
        kind, lat, lon = kinds.get(clean(r.get("ODCAF_Facility_Type")).lower()), num(r.get("Latitude")), num(r.get("Longitude"))
        if not kind or lat is None or lon is None:
            continue
        street = " ".join(x for x in (_sc(r.get("Street_No")), _title_town(r.get("Street_Name"))) if x)
        rows.append({"kind": kind, "name": clean(r.get("Facility_Name")), "lat": round(lat, 6), "lon": round(lon, 6), "phone": "",
                     "address": addr(street, _title_town(r.get("City")), sub, _sc(r.get("Postal_Code"))), "website": "", "source": "statcan-odcaf", "er": None, "note": ""})
    return rows


# ---- NCES school locations (US): pipe-delimited text without a header, or (private schools) a shapefile's table
def _nces_lines(path):
    with zipfile.ZipFile(path) as z:
        inner = next((n for n in z.namelist() if n.lower().endswith(".txt")), None)
        if inner:
            return [l.split("|") for l in z.read(inner).decode("utf-8", "replace").splitlines() if l.strip()]
    return None


def read_nces(path, which, sub):
    """which: public (id|lea|name|opstfips|street|city|state|zip|...|lat|lon at 12, 13), postsec (id|name|street|city|state|zip|...|lat|lon
    at 10, 11), private (a shapefile: NAME, STREET, CITY, STATE, ZIP, LAT, LON)."""
    rows = []
    lines = _nces_lines(path)
    if lines is not None:
        cols = {"public": (2, 4, 5, 6, 7, 12, 13), "postsec": (1, 2, 3, 4, 5, 10, 11)}[which]
        for f in lines:
            if len(f) <= max(cols) or f[cols[3]] != sub:
                continue
            lat, lon = num(f[cols[5]]), num(f[cols[6]])
            if lat is None or lon is None:
                continue
            rows.append({"kind": "college" if which == "postsec" else "school", "name": clean(f[cols[0]]), "lat": round(lat, 6), "lon": round(lon, 6),
                         "phone": "", "address": addr(f[cols[1]], f[cols[2]], sub, f[cols[4]]), "website": "", "source": "nces-" + which, "er": None, "note": ""})
        return rows
    import shapefile                                    # pyshp, only in the builder's own environment
    with zipfile.ZipFile(path) as z:
        dbf = next(n for n in z.namelist() if n.lower().endswith(".dbf"))
        rd = shapefile.Reader(dbf=io.BytesIO(z.read(dbf)))
        names = [f[0] for f in rd.fields[1:]]
        for rec in rd.iterRecords():
            r = dict(zip(names, rec))
            if str(r.get("STATE", "")).strip() != sub:
                continue
            lat, lon = num(r.get("LAT")), num(r.get("LON"))
            if lat is None or lon is None:
                continue
            rows.append({"kind": "school", "name": clean(r.get("NAME")), "lat": round(lat, 6), "lon": round(lon, 6), "phone": "",
                         "address": addr(r.get("STREET"), r.get("CITY"), sub, r.get("ZIP")), "website": "", "source": "nces-private", "er": None, "note": ""})
    return rows


# ---- USGS GNIS named natural features (US)
GNIS_KINDS = {"Summit": "summit", "Gap": "gap", "Falls": "falls", "Spring": "spring", "Cliff": "landmark", "Pillar": "landmark",
              "Arch": "landmark", "Ridge": "landmark", "Rapids": "landmark", "Crossing": "landmark", "Glacier": "landmark"}


def read_gnis(path, name):
    with zipfile.ZipFile(path) as z:
        inner = next(n for n in z.namelist() if n.lower().endswith(".txt"))
        text = z.read(inner).decode("utf-8-sig", "replace")
    rows, as_of = [], ""
    for r in csv.DictReader(io.StringIO(text), delimiter="|"):
        kind = GNIS_KINDS.get(r.get("feature_class"))
        if not kind or r.get("state_name") != name:
            continue
        lat, lon = num(r.get("prim_lat_dec")), num(r.get("prim_long_dec"))
        if lat is None or lon is None or (lat == 0 and lon == 0):
            continue
        m = re.match(r"(\d\d)/(\d\d)/(\d{4})", r.get("date_edited") or r.get("date_created") or "")
        if m and ("%s-%s-%s" % (m.group(3), m.group(1), m.group(2))) > as_of:
            as_of = "%s-%s-%s" % (m.group(3), m.group(1), m.group(2))
        rows.append({"kind": kind, "name": clean(r.get("feature_name")), "lat": round(lat, 6), "lon": round(lon, 6), "phone": "", "address": "",
                     "website": "", "source": "gnis", "er": None, "note": r["feature_class"] if kind == "landmark" else "", "ref": "gnis:" + clean(r.get("feature_id"), 20)})
    return rows, as_of


# ---- NREL Alternative Fuels Data Center (public stations; US and Canada)
AFDC_FUELS = {"ELEC": ("ev_charging", ""), "LPG": ("alt_fuel", "Propane"), "CNG": ("alt_fuel", "Compressed natural gas"),
              "LNG": ("alt_fuel", "Liquefied natural gas"), "E85": ("alt_fuel", "E85 ethanol"), "BD": ("alt_fuel", "Biodiesel"),
              "HY": ("alt_fuel", "Hydrogen"), "RD": ("alt_fuel", "Renewable diesel")}


def read_afdc(blob, sub):
    rows = []
    for r in csv.DictReader(io.StringIO(blob.decode("utf-8-sig", "replace"))):
        if clean(r.get("State")).upper() != sub or clean(r.get("Status Code")) not in ("E", "T"):
            continue
        if clean(r.get("Groups With Access Code")).lower().startswith("private"):
            continue
        kind, fuel = AFDC_FUELS.get(clean(r.get("Fuel Type Code")), (None, ""))
        lat, lon = num(r.get("Latitude")), num(r.get("Longitude"))
        if not kind or lat is None or lon is None:
            continue
        note = [fuel] if fuel else []
        if kind == "ev_charging":
            dc, l2 = int(num(r.get("EV DC Fast Count")) or 0), int(num(r.get("EV Level2 EVSE Num")) or 0)
            note.append(", ".join(x for x in (("%d fast" % dc) if dc else "", ("%d level 2" % l2) if l2 else "") if x))
            if clean(r.get("EV Network")):
                note.append(clean(r.get("EV Network")))
        if clean(r.get("Status Code")) == "T":
            note.append("Temporarily unavailable")
        phone = clean(r.get("Station Phone"), 60)
        rows.append({"kind": kind, "name": clean(r.get("Station Name")), "lat": round(lat, 6), "lon": round(lon, 6),
                     "phone": phone if has_phone(phone) else "", "address": addr(r.get("Street Address"), r.get("City"), sub, r.get("ZIP")),
                     "website": "", "source": "nrel-afdc", "er": None, "note": "; ".join(x for x in note if x)[:120], "ref": "afdc:" + clean(r.get("ID"), 20)})
    return rows


# ---- stream gauges (where they are; MeshFu fetches the readings itself)
def get_json(url, timeout=120):
    req = urllib.request.Request(url, headers={"User-Agent": "MeshFu places builder", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _paged(url):
    """Every feature of an OGC API Features answer, following its "next" links."""
    out = []
    while url:
        d = get_json(url)
        out += d.get("features") or []
        url = next((l["href"] for l in d.get("links") or [] if l.get("rel") == "next"), None)
    return out


def gauge_name(s):
    """USGS writes station names in capitals with abbreviations: "BLACK RIVER NR COVENTRY, VT" -> "Black River near Coventry, VT"."""
    s = clean(s)
    if s != s.upper():
        return s
    small = {"AT": "at", "NEAR": "near", "NR": "near", "BELOW": "below", "BL": "below", "ABOVE": "above", "AB": "above", "OF": "of",
             "AND": "and", "THE": "the", "IN": "in", "ON": "on", "TO": "to", "TRIB": "tributary", "BR": "Brook", "R": "River", "CR": "Creek"}
    out, words = [], s.split()
    for i, w in enumerate(words):
        core = w.rstrip(",.")
        tail = w[len(core):]
        after_comma = i and words[i - 1].endswith(",")
        if (after_comma and (core in STATES or core in PROVINCES)) or re.fullmatch(r"\d+[A-Z]?|I{1,3}|IV|[A-Z]\d+", core):
            out.append(core + tail)
        elif core in small and i:
            out.append(small[core] + tail)
        else:
            out.append(core.capitalize() + tail)
    return " ".join(out)


def read_gauges_us(sub, name, box, since_days=60):
    """USGS gauges in the state that report now (a gauge height or a flow in the last since_days days), and NOAA's NWS forecast
    gauges there; an NWS gauge at a USGS one is the same gauge (one row, both ids)."""
    w, s, e, n = box
    recent = {}
    for code in ("00065", "00060"):
        for f in _paged("%s/latest-continuous/items?f=json&limit=10000&bbox=%f,%f,%f,%f&parameter_code=%s&properties=monitoring_location_id,time"
                        % (USGS_WATER, w, s, e, n, code)):
            p = f.get("properties") or {}
            recent[p.get("monitoring_location_id")] = max(recent.get(p.get("monitoring_location_id"), ""), p.get("time") or "")
    cutoff = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=since_days)).strftime("%Y-%m-%dT%H:%M")
    rows = []
    for st in ("ST", "LK"):
        for f in _paged("%s/monitoring-locations/items?f=json&limit=10000&state_name=%s&site_type_code=%s"
                        % (USGS_WATER, urllib.parse.quote(name), st)):
            p, g = f.get("properties") or {}, f.get("geometry") or {}
            mid = f.get("id") or p.get("id")
            if recent.get(mid, "") < cutoff or g.get("type") != "Point":
                continue
            lon, lat = g["coordinates"][:2]
            rows.append({"kind": "gauge", "name": gauge_name(p.get("monitoring_location_name")), "lat": round(lat, 6), "lon": round(lon, 6),
                         "phone": "", "address": "", "website": "https://waterdata.usgs.gov/monitoring-location/%s/" % mid,
                         "source": "usgs-water", "er": None, "note": "Lake gauge" if st == "LK" else "", "ref": "usgs:" + mid})
    nws = get_json("%s/gauges?bbox.xmin=%f&bbox.ymin=%f&bbox.xmax=%f&bbox.ymax=%f&srid=EPSG_4326" % (NWPS, w, s, e, n))
    for g in nws.get("gauges", nws) if isinstance(nws, dict) else nws:
        if (g.get("state") or {}).get("abbreviation") != sub or g.get("latitude") is None:
            continue
        lat, lon, lid = g["latitude"], g["longitude"], clean(g.get("lid"), 10)
        near = [r for r in rows if r["source"] == "usgs-water" and _metres(lat, lon, r["lat"], r["lon"]) <= 300]
        if near:
            best = min(near, key=lambda r: _metres(lat, lon, r["lat"], r["lon"]))
            best["ref"] += " nws:" + lid
            continue
        rows.append({"kind": "gauge", "name": clean(g.get("name")), "lat": round(lat, 6), "lon": round(lon, 6), "phone": "", "address": "",
                     "website": "https://water.noaa.gov/gauges/%s" % lid.lower(), "source": "nws", "er": None, "note": "", "ref": "nws:" + lid})
    return rows


def read_gauges_ca(sub):
    rows = []
    for f in _paged("%s/hydrometric-stations/items?f=json&limit=10000&PROV_TERR_STATE_LOC=%s&STATUS_EN=Active" % (WSC, sub)):
        p, g = f.get("properties") or {}, f.get("geometry") or {}
        if p.get("REAL_TIME") != 1 or g.get("type") != "Point":
            continue
        lon, lat = g["coordinates"][:2]
        sid = clean(p.get("STATION_NUMBER"), 12)
        rows.append({"kind": "gauge", "name": gauge_name(p.get("STATION_NAME")), "lat": round(lat, 6), "lon": round(lon, 6), "phone": "", "address": "",
                     "website": "https://wateroffice.ec.gc.ca/report/real_time_e.html?stn=%s" % sid, "source": "wsc", "er": None, "note": "", "ref": "wsc:" + sid})
    return rows


def _metres(lat1, lon1, lat2, lon2):
    r = math.pi / 180
    h = math.sin((lat2 - lat1) * r / 2) ** 2 + math.cos(lat1 * r) * math.cos(lat2 * r) * math.sin((lon2 - lon1) * r / 2) ** 2
    return 12742017.6 * math.asin(min(1.0, math.sqrt(h)))


# ---- libraries: the IMLS Public Libraries Survey's outlets (central libraries and branches; bookmobiles and
# books-by-mail have no fixed place)
def _phone10(v):
    d = re.sub(r"\D", "", str(v or ""))
    return "%s-%s-%s" % (d[:3], d[3:6], d[6:]) if len(d) == 10 else ""


def read_imls(path, sub):
    """(rows, as_of) from the survey's zip (or its outlet CSV)."""
    if path.lower().endswith(".zip"):
        z = zipfile.ZipFile(path)
        name = next(n for n in z.namelist() if re.search(r"outlet.*\.csv$", n, re.I))
        text = io.TextIOWrapper(z.open(name), encoding="latin-1")
        year = re.search(r"fy_?(\d{2,4})", path, re.I) or re.search(r"fy_?(\d{2,4})", name, re.I)
    else:
        text, year = open(path, encoding="latin-1"), re.search(r"fy_?(\d{2,4})", path, re.I)
    rows = []
    for r in csv.DictReader(text):
        if clean(r.get("STABR")).upper() != sub or clean(r.get("C_OUT_TY")).upper() not in ("CE", "BR"):
            continue
        lat, lon = num(r.get("LATITUDE")), num(r.get("LONGITUD"))
        if lat is None or lon is None:
            continue
        nm = title(r.get("LIBNAME"))
        if "librar" not in nm.lower():
            nm += " Library"
        rows.append({"kind": "library", "name": nm, "lat": round(lat, 6), "lon": round(lon, 6), "phone": _phone10(r.get("PHONE")),
                     "address": addr(title(r.get("ADDRESS")), title(r.get("CITY")), sub, clean(r.get("ZIP"), 5)), "website": "",
                     "source": "imls", "er": None, "note": "Branch library" if clean(r.get("C_OUT_TY")).upper() == "BR" else "",
                     "ref": "imls:%s-%s" % (clean(r.get("FSCSKEY"), 10), clean(r.get("FSCS_SEQ"), 4))})
    y = year.group(1) if year else ""
    return rows, ("FY 20" + y[-2:]) if y else ""


# ---- FEMA shelter locations: places that can be opened as shelters (schools, churches, community halls...), from
# FEMA's ESF#6 Shelter System. Whether one is open is a different, live question (the Places plugin asks FEMA). The
# contact people's names, emails and phones are left out; only the organization's main number is kept.
FEMA_FIELDS = ("shelter_id,shelter_name,address_1,city,state,zip,evacuation_capacity,post_impact_capacity,wheelchair_accessible,"
               "ada_compliant,pet_accommodations_desc,generator_onsite,in_100_yr_floodplain,org_organization_name,org_main_phone,latitude,longitude")


def _yes(v):
    return clean(v).upper() in ("YES", "Y", "TRUE", "1")


def fema_note(a):
    """A shelter location's facts as whole sentences."""
    out = ["A place that can be opened as a shelter: it is not open unless it is on the map of shelters open now."]
    cap = a.get("evacuation_capacity") or a.get("post_impact_capacity")
    if isinstance(cap, (int, float)) and cap > 0:
        out.append("Room for about %d people." % int(cap))
    if _yes(a.get("wheelchair_accessible")) or _yes(a.get("ada_compliant")):
        out.append("Wheelchair accessible.")
    if clean(a.get("pet_accommodations_desc")):
        out.append("Pets: %s." % clean(a.get("pet_accommodations_desc"), 60).rstrip("."))
    if _yes(a.get("generator_onsite")):
        out.append("Generator on site.")
    if _yes(a.get("in_100_yr_floodplain")):
        out.append("In the 100-year floodplain.")
    if clean(a.get("org_organization_name")):
        out.append("Run by %s." % title(clean(a.get("org_organization_name"), 80)).rstrip("."))
    return " ".join(out)


def fema_row(a, sub):
    lat, lon = num(a.get("latitude")), num(a.get("longitude"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    phone = _phone10(a.get("org_main_phone"))
    return {"kind": "shelter", "name": title(a.get("shelter_name")), "lat": round(lat, 6), "lon": round(lon, 6), "phone": phone,
            "address": addr(title(a.get("address_1")), title(a.get("city")), sub, clean(a.get("zip"), 5)), "website": "",
            "source": "fema-shelters", "er": None, "note": fema_note(a)[:400], "ref": "fema:%s" % clean(a.get("shelter_id"), 12)}


def read_fema_shelters(sub, get=None):
    """The state's shelter locations from FEMA's public service, a page at a time."""
    get = get or get_json
    rows, offset = [], 0
    while True:
        q = urllib.parse.urlencode({"where": "state='%s'" % sub, "outFields": FEMA_FIELDS, "returnGeometry": "false", "orderByFields": "shelter_id",
                                    "resultOffset": offset, "resultRecordCount": 2000, "f": "json"})
        d = get(FEMA_SHELTERS + "?" + q)
        if d.get("error"):
            raise RuntimeError("FEMA's shelter service: %s" % (d["error"].get("message") or d["error"]))
        feats = d.get("features") or []
        for f in feats:
            r = fema_row(f.get("attributes") or {}, sub)
            if r:
                rows.append(r)
        if not feats or not d.get("exceededTransferLimit"):
            break
        offset += len(feats)
    return rows


# ---- dams: the National Inventory of Dams. A dam's hazard potential says what its failure would cost, not how likely
# it is to fail; each class is its own kind, so the map draws it in its own colour.
NID_HAZARD = {"high": "dam_high", "significant": "dam_significant", "low": "dam_low"}
NID_SAYS = {"dam_high": "High hazard potential: if it failed, people would probably die. This says nothing about its condition.",
            "dam_significant": "Significant hazard potential: if it failed, no deaths are expected, but damage could be serious. This says nothing about its condition.",
            "dam_low": "Low hazard potential: if it failed, little damage and no deaths are expected.",
            "dam_undetermined": "Hazard potential not determined."}


def read_nid(path, name, sub):
    """(rows, as_of) for a state from the national CSV (its first line: "Data Last Updated:,2026-12-11")."""
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        first = fh.readline()
        as_of = clean(first.split(",", 1)[1]) if first.lower().startswith("data last updated") else ""
        if not as_of:
            fh.seek(0)
        rows = []
        for r in csv.DictReader(fh):
            if clean(r.get("State")) not in (name, sub):
                continue
            lat, lon = num(r.get("Latitude")), num(r.get("Longitude"))
            if lat is None or lon is None:
                continue
            kind = NID_HAZARD.get(clean(r.get("Hazard Potential Classification")).lower(), "dam_undetermined")
            note = [NID_SAYS[kind]]
            cond = clean(r.get("Condition Assessment"))
            if cond and cond.lower() not in ("not available", "not rated"):
                when = clean(r.get("Condition Assessment Date"))[-4:]
                note.append("Condition: %s%s." % (cond, " (%s)" % when if when.isdigit() else ""))
            h, yr = num(r.get("NID Height (Ft)")), clean(r.get("Year Completed"))
            if h:
                note.append("%d ft high%s." % (h, ", built %s" % yr if yr.isdigit() else ""))
            if clean(r.get("River or Stream Name")):
                note.append("On %s." % clean(r.get("River or Stream Name"), 60))
            if clean(r.get("Primary Purpose")):
                note.append("Main purpose: %s." % clean(r.get("Primary Purpose"), 40).lower())
            town = title(r.get("City"))
            rows.append({"kind": kind, "name": title(r.get("Dam Name")) or "Dam", "lat": round(lat, 6), "lon": round(lon, 6), "phone": "",
                         "address": ("Near " + town + ", " + sub) if town else "", "website": "", "source": "usace-nid", "er": None,
                         "note": " ".join(note)[:400], "ref": "nid:" + clean(r.get("NID ID"), 12)})
    return rows, as_of


# ---- power plants: EIA-860 plants with their operating generators' capacity and main fuel
EIA_FUEL = {"NG": "Natural gas", "SUN": "Solar", "WND": "Wind", "WAT": "Hydro", "NUC": "Nuclear", "MWH": "Battery storage",
            "BIT": "Coal", "SUB": "Coal", "LIG": "Coal", "RC": "Coal", "ANT": "Coal", "WC": "Coal", "SGC": "Coal",
            "DFO": "Oil", "RFO": "Oil", "KER": "Oil", "JF": "Oil", "WO": "Oil", "PC": "Petroleum coke",
            "WDS": "Wood", "WDL": "Wood", "BLQ": "Biomass", "OBS": "Biomass", "OBL": "Biomass", "AB": "Biomass", "MSW": "Municipal waste",
            "LFG": "Landfill gas", "OBG": "Biogas", "GEO": "Geothermal", "PUR": "Purchased steam", "WH": "Waste heat",
            "OG": "Other gas", "BFG": "Blast furnace gas", "PG": "Propane", "H2": "Hydrogen", "OTH": "Other", "TDF": "Tire-derived fuel"}


def _sheet(z, prefix, sheet):
    import openpyxl                                  # the builder's own venv only
    name = next(n for n in z.namelist() if n.startswith(prefix))
    wb = openpyxl.load_workbook(io.BytesIO(z.read(name)), read_only=True, data_only=True)
    ws = wb[sheet] if sheet in wb.sheetnames else wb.worksheets[0]
    it = ws.iter_rows(values_only=True)
    next(it)                                          # the sheet's own title
    head = [str(h or "").strip() for h in next(it)]
    for row in it:
        yield dict(zip(head, row))


def _zip5(v):
    """A ZIP code a spreadsheet kept as a number (5701 for 05701) written as one again."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(int(v)).zfill(5)
    s = clean(v, 10)
    return s.zfill(5) if s.isdigit() and len(s) < 5 else s


def read_eia860(path, sub):
    """(rows, as_of) for a state: each plant with operating generators, its total nameplate capacity and main fuel."""
    z = zipfile.ZipFile(path)
    gens = {}
    for g in _sheet(z, "3_1_Generator", "Operable"):
        if clean(g.get("State")).upper() != sub:
            continue
        code = clean(g.get("Plant Code"), 12)
        mw = num(g.get("Nameplate Capacity (MW)")) or 0.0
        fuel = EIA_FUEL.get(clean(g.get("Energy Source 1")).upper(), "Other")
        p = gens.setdefault(code, {"mw": 0.0, "by": {}})
        p["mw"] += mw
        p["by"][fuel] = p["by"].get(fuel, 0.0) + mw
    rows = []
    for p in _sheet(z, "2___Plant", "Plant"):
        code = clean(p.get("Plant Code"), 12)
        if clean(p.get("State")).upper() != sub or code not in gens:
            continue
        lat, lon = num(p.get("Latitude")), num(p.get("Longitude"))
        if lat is None or lon is None:
            continue
        g = gens[code]
        main = max(g["by"].items(), key=lambda kv: kv[1])[0] if g["by"] else "Other"
        others = [f for f, _mw in sorted(g["by"].items(), key=lambda kv: -kv[1]) if f != main]
        mw = g["mw"]
        size = ("%.1f MW" % mw) if mw < 10 else ("%d MW" % round(mw))
        note = "%s, %s%s." % (main, size, (" (also %s)" % ", ".join(o.lower() for o in others[:2])) if others else "")
        rows.append({"kind": "power_plant", "name": clean(p.get("Plant Name")), "lat": round(lat, 6), "lon": round(lon, 6), "phone": "",
                     "address": addr(clean(p.get("Street Address")), clean(p.get("City")), sub, _zip5(p.get("Zip"))), "website": "",
                     "source": "eia-860", "er": None, "note": note, "ref": "eia:" + code})
    year = re.search(r"(20\d\d)", os.path.basename(path))
    return rows, year.group(1) if year else ""


# ---- public lands: PAD-US fee lands (owned land: forests, parks, refuges, conservation land...) as a PMTiles file the
# Places plugin draws, coloured by public access. From USGS's own PAD-US feature service (the state downloads on
# ScienceBase now ask for a sign-in). Tiles are made with tippecanoe, without clipping, so each area can be drawn whole.
PADUS_SERVICE = "https://services.arcgis.com/v01gqwM5QqNysAAi/arcgis/rest/services/Fee_Managers_PADUS/FeatureServer/0"
PADUS_SOURCE = {"name": "USGS PAD-US 4.1", "licence": "Public domain (U.S. Government work)",
                "credit": "U.S. Geological Survey, Gap Analysis Project, Protected Areas Database of the United States (PAD-US) 4.1",
                "url": "https://www.usgs.gov/programs/gap-analysis-project/science/protected-areas"}
PADUS_ACCESS = {"OA": "o", "RA": "r", "XA": "x", "UK": "u"}
PADUS_MTYPE = {"FED": "Federal", "STAT": "State", "LOC": "Local", "NGO": "Non-profit", "PVT": "Private", "TRIB": "Tribal",
               "JNT": "Joint", "DIST": "Regional district", "TERR": "Territorial", "UNK": ""}
PADUS_MANAGER = {"USFS": "U.S. Forest Service", "FWS": "U.S. Fish and Wildlife Service", "NPS": "National Park Service",
                 "BLM": "Bureau of Land Management", "DOD": "Department of Defense", "USACE": "U.S. Army Corps of Engineers",
                 "BOR": "Bureau of Reclamation", "NRCS": "Natural Resources Conservation Service", "TVA": "Tennessee Valley Authority",
                 "NOAA": "NOAA", "DOE": "Department of Energy", "BIA": "Bureau of Indian Affairs", "ARS": "Agricultural Research Service",
                 "SDNR": "State natural resources agency", "SFW": "State fish and wildlife agency", "SPR": "State parks agency",
                 "SDC": "State conservation agency", "SLB": "State land board", "SDOL": "State lands agency", "SDA": "State agriculture agency",
                 "CITY": "City or town", "CNTY": "County", "REG": "Regional agency", "RWD": "Regional water district",
                 "NGO": "Non-profit", "PVT": "Private owner", "TRIB": "Tribal", "UNK": "", "UNKL": "", "OTHF": "Other federal",
                 "OTHS": "Other state"}
PADUS_DESIGNATION = {"NF": "National Forest", "NWR": "National Wildlife Refuge", "NP": "National Park", "NM": "National Monument",
                     "NRA": "National Recreation Area", "WA": "Wilderness Area", "WSA": "Wilderness Study Area", "MIL": "Military land",
                     "SP": "State Park", "SF": "State Forest", "SW": "State Wilderness", "SCA": "State Conservation Area",
                     "SREC": "State Recreation Area", "SHCA": "State Historic or Cultural Area", "SRMA": "State Resource Management Area",
                     "LP": "Local Park", "LCA": "Local Conservation Area", "LREC": "Local Recreation Area", "LHCA": "Local Historic or Cultural Area",
                     "LRMA": "Local Resource Management Area", "PCON": "Private conservation land", "PREC": "Private recreation or education",
                     "PHCA": "Private historic or cultural land", "PFP": "Private forest stewardship", "PAGR": "Private agricultural land",
                     "NG": "National Grassland", "RNA": "Research Natural Area", "ACC": "Access area", "REC": "Recreation Management Area",
                     "HCA": "Historic or Cultural Area", "TRIBL": "Tribal land", "FOTH": "Federal other", "SOTH": "State other",
                     "LOTH": "Local other", "POTH": "Private other", "UNK": ""}


def padus_props(a):
    """A PAD-US record's attributes for the tiles: n name, m manager, t manager type, d designation, a access, ac acres."""
    mtype, mcode = clean(a.get("Mang_Type")).upper(), clean(a.get("Mang_Name")).upper()
    local = clean(a.get("Loc_Mang"), 80)
    manager = PADUS_MANAGER.get(mcode, mcode) if mtype == "FED" or not local else local
    des = clean(a.get("Loc_Ds"), 60)
    if not (des and " " in des):
        des = PADUS_DESIGNATION.get(clean(a.get("Des_Tp")).upper(), des or clean(a.get("Des_Tp"), 20))
    acres = num(a.get("GIS_Acres"))
    return {"n": clean(a.get("Unit_Nm"), 100) or clean(a.get("Loc_Nm"), 100), "m": manager, "t": PADUS_MTYPE.get(mtype, mtype.title()),
            "d": des, "a": PADUS_ACCESS.get(clean(a.get("Pub_Access")).upper(), "u"), "ac": int(round(acres)) if acres else 0}


def read_padus(sub, path, get=None):
    """The state's PAD-US fee lands, written to path as GeoJSON lines (one feature a line). Returns (count, as_of)."""
    get = get or get_json
    fields = "OBJECTID,Unit_Nm,Loc_Nm,Mang_Type,Mang_Name,Loc_Mang,Des_Tp,Loc_Ds,Pub_Access,GIS_Acres,Src_Date"
    n, offset, latest = 0, 0, ""
    with open(path, "w", encoding="utf-8") as out:
        while True:
            q = urllib.parse.urlencode({"where": "State_Nm='%s'" % sub, "outFields": fields, "outSR": 4326, "geometryPrecision": 6,
                                        "maxAllowableOffset": 0.00002, "orderByFields": "OBJECTID", "resultOffset": offset,
                                        "resultRecordCount": 500, "f": "geojson"})
            d = get(PADUS_SERVICE + "/query?" + q)
            if d.get("error"):
                raise RuntimeError("USGS's PAD-US service: %s" % (d["error"].get("message") or d["error"]))
            feats = d.get("features") or []
            for f in feats:
                a, g = f.get("properties") or {}, f.get("geometry")
                if not g or g.get("type") not in ("Polygon", "MultiPolygon"):
                    continue
                latest = max(latest, clean(a.get("Src_Date"), 10).replace("/", "-"))
                out.write(json.dumps({"type": "Feature", "id": int(a.get("OBJECTID") or n + 1), "properties": padus_props(a), "geometry": g},
                                     separators=(",", ":")) + "\n")
                n += 1
            more = d.get("exceededTransferLimit") or (d.get("properties") or {}).get("exceededTransferLimit")
            if not feats or not more:
                break
            offset += len(feats)
    return n, latest


def make_padus_tiles(sub, name, out_dir, tippecanoe):
    """padus-US-XX.pmtiles in out_dir, and its line in index.json. tippecanoe: the command, split on spaces (it can
    be a Docker command; out_dir must then be mounted at the same path)."""
    code = "US-" + sub
    src = os.path.join(out_dir, "padus-%s.geojsonl" % code)
    fname = "padus-%s.pmtiles" % code
    dest = os.path.join(out_dir, fname)
    try:
        count, latest = read_padus(sub, src)
        if not count:
            raise SystemExit("PAD-US has no lands for %s" % sub)
        built = datetime.date.today().isoformat()
        about = {"format": "meshfu-lands", "version": 1, "area": name, "code": code, "built": built, "as_of": "", "areas": count, "source": PADUS_SOURCE,
                 "newest_record": latest}
        cmd = shlex.split(tippecanoe) + ["-q", "-o", dest + ".part.pmtiles", "--force", "-l", "padus", "-Z", "5", "-z", "12", "--no-clipping",
                                         "--no-tile-size-limit", "--detect-shared-borders", "--simplification=2", "--no-tiny-polygon-reduction",
                                         "-n", "PAD-US 4.1 public lands: " + name, "-A", PADUS_SOURCE["name"] + " (public domain)",
                                         "-N", json.dumps(about, separators=(",", ":")), "-P", src]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
        os.replace(dest + ".part.pmtiles", dest)
    finally:
        for f in (src, dest + ".part.pmtiles"):
            if os.path.exists(f):
                os.remove(f)
    entry = {"area": name, "code": code, "kind": "lands", "file": fname, "bytes": os.path.getsize(dest), "built": built, "areas": count,
             "sources": [{"name": PADUS_SOURCE["name"], "as_of": "", "licence": PADUS_SOURCE["licence"]}]}
    write_index(out_dir, entry)
    return entry


def write_index(out_dir, entry):
    index_path = os.path.join(out_dir, "index.json")
    index = {"format": "meshfu-places-index", "version": 1, "files": []}
    if os.path.exists(index_path):
        with open(index_path, encoding="utf-8") as fh:
            index = json.load(fh)
    kind = entry.get("kind", "places")
    index["files"] = sorted([f for f in index.get("files", []) if not (f.get("code") == entry["code"] and f.get("kind", "places") == kind)] + [entry],
                            key=lambda f: (f["area"], f.get("kind", "places") != "places"))     # an area's place file first
    with open(index_path, "w", encoding="utf-8") as fh:
        json.dump(index, fh, indent=1, ensure_ascii=False)


# ---- getting the inputs
def fetch(url, path):
    if os.path.exists(path):
        return path
    print("downloading", url, file=sys.stderr)
    req = urllib.request.Request(url, headers={"User-Agent": "MeshFu places builder"})
    with urllib.request.urlopen(req, timeout=120) as r, open(path + ".part", "wb") as fh:
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            fh.write(b)
    os.replace(path + ".part", path)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="Make a MeshFu place file for one US state or Canadian province.")
    ap.add_argument("--area", help="the area's code: US-VT, CA-NB, ...")
    ap.add_argument("--state", help="a US state's two-letter code (the same as --area US-XX)")
    ap.add_argument("--osm", help="the area's OpenStreetMap extract (.osm.pbf)")
    ap.add_argument("--hrsa", help="HRSA's Health_Center_Service_Delivery_and_LookAlike_Sites.csv (US)")
    ap.add_argument("--fetch", metavar="DIR", help="download the inputs for the area into DIR first (when not there yet): OpenStreetMap, "
                                                   "HRSA, NCES and GNIS for a US state; Statistics Canada's databases for a province")
    ap.add_argument("--overture", action="store_true", help="add Overture's places at confidence %.2f or more (reads Overture's public data)" % OVERTURE_MIN_CONFIDENCE)
    ap.add_argument("--overture-release", help="an Overture release, such as 2026-11-18.0 (the newest when not given)")
    ap.add_argument("--gauges", action="store_true", help="add the stream gauges (asks USGS and NOAA, or the Water Survey of Canada)")
    ap.add_argument("--afdc", help="the Alternative Fuels Data Center's station CSV, downloaded from afdc.energy.gov/data_download")
    ap.add_argument("--afdc-key", default=os.environ.get("NREL_API_KEY", ""), help="an NREL API key, to ask the station API instead (or NREL_API_KEY)")
    ap.add_argument("--odhf", help="Statistics Canada's ODHF zip or CSV (Canada)")
    ap.add_argument("--odef", help="Statistics Canada's ODEF zip or CSV (Canada)")
    ap.add_argument("--odcaf", help="Statistics Canada's ODCAF zip or CSV (Canada)")
    ap.add_argument("--nces", metavar="DIR", help="a folder with the NCES EDGE zips (US)")
    ap.add_argument("--gnis", help="GNIS DomesticNames_XX_Text.zip for the state (US)")
    ap.add_argument("--hifld-police", help="archived HIFLD Local Law Enforcement Locations (CSV or GeoJSON)")
    ap.add_argument("--hifld-hospitals", help="archived HIFLD Hospitals (CSV or GeoJSON)")
    ap.add_argument("--hifld-urgent-care", help="archived HIFLD Urgent Care Facilities (CSV or GeoJSON)")
    ap.add_argument("--hifld-date", default="2022", help="the date of the HIFLD data, as the archive gives it")
    ap.add_argument("--imls", help="IMLS Public Libraries Survey zip (pls_fy2024_csv.zip) or its outlet CSV (US)")
    ap.add_argument("--nid", help="the National Inventory of Dams' national CSV (US)")
    ap.add_argument("--eia860", help="EIA-860 zip (eia8602025.zip): power plants with their capacity and fuel (US)")
    ap.add_argument("--fema", action="store_true", help="add FEMA's shelter locations (asks FEMA's public shelter service) (US)")
    ap.add_argument("--padus", action="store_true", help="also make the state's public lands file (padus-US-XX.pmtiles) from USGS's PAD-US service (US; needs tippecanoe)")
    ap.add_argument("--tippecanoe", default="tippecanoe", help="the tippecanoe command (it can be a Docker command; --out must then be mounted at the same path)")
    ap.add_argument("--out", required=True, help="the folder for the place file and index.json")
    a = ap.parse_args(argv)
    try:
        country, sub, name = area_of(a.area or a.state or "")
    except ValueError as e:
        ap.error(str(e) + " (give --area US-VT, CA-NB, ...)")
    work = a.fetch or os.path.join(a.out, "work")
    os.makedirs(work, exist_ok=True)
    slug = name.lower().replace(" ", "-")
    if a.fetch:
        a.osm = a.osm or fetch(GEOFABRIK[country] % slug, os.path.join(a.fetch, slug + "-latest.osm.pbf"))
        if country == "US":
            a.hrsa = a.hrsa or fetch(HRSA_URL, os.path.join(a.fetch, "hrsa-sites.csv"))
            a.nces = a.nces or a.fetch
            for which, url in NCES.items():
                fetch(url, os.path.join(a.fetch, url.rsplit("/", 1)[1]))
            a.gnis = a.gnis or fetch(GNIS_URL % sub, os.path.join(a.fetch, "DomesticNames_%s_Text.zip" % sub))
            a.imls = a.imls or fetch(IMLS_URL, os.path.join(a.fetch, IMLS_URL.rsplit("/", 1)[1]))
            a.nid = a.nid or fetch(NID_URL, os.path.join(a.fetch, "nid-nation.csv"))
            a.eia860 = a.eia860 or fetch(EIA860_URL, os.path.join(a.fetch, EIA860_URL.rsplit("/", 1)[1]))
        else:
            a.odhf = a.odhf or fetch(STATCAN["odhf"], os.path.join(a.fetch, STATCAN["odhf"].rsplit("/", 1)[1]))
            a.odef = a.odef or fetch(STATCAN["odef"], os.path.join(a.fetch, STATCAN["odef"].rsplit("/", 1)[1]))
            a.odcaf = a.odcaf or fetch(STATCAN["odcaf"], os.path.join(a.fetch, STATCAN["odcaf"].rsplit("/", 1)[1]))

    rows, sources, box = [], {}, None

    def add(key, got, as_of, **extra):
        rows.extend(dict(r, as_of=as_of) for r in got)
        sources[key] = dict(SOURCES[key], as_of=as_of, **extra)
        print("%-16s %6d places" % (key, len(got)), file=sys.stderr)

    if a.hrsa and country == "US":
        got, as_of = read_hrsa(a.hrsa, sub)
        add("hrsa", got, as_of)
    if a.osm:
        got, as_of = read_osm(a.osm, sub)
        add("osm", got, as_of)
        try:                                            # the extract's box, for asking the gauge services
            import osmium
            b = osmium.io.Reader(a.osm, osmium.osm.osm_entity_bits.NOTHING).header().box()
            box = (b.bottom_left.lon, b.bottom_left.lat, b.top_right.lon, b.top_right.lat)
        except Exception:
            box = None
    if a.overture:
        rel = a.overture_release or overture_release()
        got, as_of = read_overture(country, sub, rel, work)
        add("overture", got, as_of, credit=SOURCES["overture"]["credit"] + ", release " + rel)
    for key, path, reader, made in (("statcan-odhf", a.odhf, read_odhf, "2020-08-06"), ("statcan-odef", a.odef, read_odef, "2022-11-21"),
                                    ("statcan-odcaf", a.odcaf, read_odcaf, "2020-10-01")):
        if path and country == "CA":
            add(key, reader(path, sub), made)
    if a.nces and country == "US":
        for which, url in NCES.items():
            path = os.path.join(a.nces, url.rsplit("/", 1)[1])
            if os.path.exists(path):
                year = re.search(r"(\d\d)_?(\d\d)\.zip$", path)
                add("nces-" + which, read_nces(path, which, sub), "20%s-%s" % (year.group(1), year.group(2)) if year else "")
    if a.gnis and country == "US":
        got, as_of = read_gnis(a.gnis, name)
        add("gnis", got, as_of)
    if a.afdc or a.afdc_key:
        if a.afdc:
            blob = open(a.afdc, "rb").read()
            as_of = datetime.date.fromtimestamp(os.path.getmtime(a.afdc)).isoformat()
        else:
            q = {"api_key": a.afdc_key, "status": "E,T", "access": "public", "state": sub, "country": country}
            req = urllib.request.Request(AFDC_API + "?" + urllib.parse.urlencode(q), headers={"User-Agent": "MeshFu places builder"})
            with urllib.request.urlopen(req, timeout=120) as r:
                blob = r.read()
            as_of = datetime.date.today().isoformat()
        add("nrel-afdc", read_afdc(blob, sub), as_of)
    if a.gauges:
        today = datetime.date.today().isoformat()
        if country == "US":
            if not box:
                ap.error("--gauges needs the area's OpenStreetMap extract (for its box)")
            got = read_gauges_us(sub, name, box)
            add("usgs-water", [r for r in got if r["source"] == "usgs-water"], today)
            if any(r["source"] == "nws" or " nws:" in r.get("ref", "") for r in got):
                add("nws", [r for r in got if r["source"] == "nws"], today)
        else:
            add("wsc", read_gauges_ca(sub), today)
    if a.imls and country == "US":
        got, as_of = read_imls(a.imls, sub)
        add("imls", got, as_of)
    if a.fema and country == "US":
        add("fema-shelters", read_fema_shelters(sub), datetime.date.today().isoformat())
    if a.nid and country == "US":
        got, as_of = read_nid(a.nid, name, sub)
        add("usace-nid", got, as_of)
    if a.eia860 and country == "US":
        got, as_of = read_eia860(a.eia860, sub)
        add("eia-860", got, as_of)
    for key, kind, path in (("hifld-police", "police", a.hifld_police), ("hifld-hospitals", "hospital", a.hifld_hospitals),
                            ("hifld-urgent-care", "urgent_care", a.hifld_urgent_care)):
        if path and country == "US":
            add(key, read_hifld(path, kind, key, sub), a.hifld_date)
            sources[key]["url"] = ""
    if a.padus and country == "US":
        os.makedirs(a.out, exist_ok=True)
        print(json.dumps({"lands": make_padus_tiles(sub, name, a.out, a.tippecanoe)}, indent=1))
    if not rows and a.padus:
        return
    if not rows:
        ap.error("no places: give --osm, --fetch or another source")

    built = datetime.date.today().isoformat()
    code = "%s-%s" % (country, sub)
    lics = sorted({s["licence"] for s in sources.values()})
    data = {"format": "meshfu-places", "version": 1, "area": name, "code": code, "built": built,
            "licence": lics[0] if len(lics) == 1 else
            "Each source keeps its own licence (see sources); the file is a collection of independent databases. The OpenStreetMap rows are under the ODbL 1.0.",
            "attribution": "; ".join(s["credit"] for s in sources.values()), "sources": sources, "fields": FIELDS,
            "places": [[r.get(f) for f in FIELDS] for r in rows]}
    os.makedirs(a.out, exist_ok=True)
    fname = "places-%s.json.gz" % code
    path = os.path.join(a.out, fname)
    with gzip.open(path + ".part", "wt", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(path + ".part", path)

    counts = {}
    for r in rows:
        c = counts.setdefault(r["kind"], {"places": 0, "phones": 0})
        c["places"] += 1
        c["phones"] += bool(r["phone"])
    entry = {"area": name, "code": code, "file": fname, "bytes": os.path.getsize(path), "built": built,
             "places": len(rows), "phones": sum(1 for r in rows if r["phone"]), "sources": [dict(name=s["name"], as_of=s["as_of"], licence=s["licence"]) for s in sources.values()]}
    write_index(a.out, entry)
    print(json.dumps({"file": path, "bytes": entry["bytes"], "places": entry["places"], "phones": entry["phones"],
                      "by_source": {k: sum(1 for r in rows if r["source"] == k) for k in sources}, "by_kind": counts}, indent=1))


if __name__ == "__main__":
    main()
