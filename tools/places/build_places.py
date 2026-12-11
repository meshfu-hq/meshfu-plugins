#!/usr/bin/env python3
"""Makes a MeshFu place file for one US state: points with a kind, a name, a position and, where the source has
them, a phone number, an address and a website. The Places plugin reads these files (and matches the same place
across sources when it shows them); nothing here is needed on a MeshFu server.

Sources, each kept with its date and licence in the file:
  - HRSA health center sites (Health_Center_Service_Delivery_and_LookAlike_Sites.csv, data.hrsa.gov): clinics with
    phone numbers and positions. U.S. Government work, public domain.
  - OpenStreetMap, from a Geofabrik state extract (.osm.pbf): police, fire, hospitals, clinics, pharmacies, shelters,
    schools, groceries, fuel, drinking water and more. ODbL 1.0: credit "© OpenStreetMap contributors"; a database
    made from it is shared under the ODbL too, so the place files are offered under the ODbL as a whole.
  - Optional: the archived HIFLD (Homeland Infrastructure Foundation-Level Data) law enforcement, hospital and urgent
    care files, as CSV or GeoJSON downloaded by hand (HIFLD Open closed in 2025; its 2022 data is in archives such as
    the Data Rescue Project's). U.S. Government work, public domain. Labelled with the date given (--hifld-date).

Reading .osm.pbf needs pyosmium, installed only where this runs:
    python3 -m venv venv && venv/bin/pip install -r requirements.txt
    venv/bin/python build_places.py --state VT --fetch work/ --out out/
"""
import argparse, csv, datetime, gzip, json, os, re, sys, urllib.request

HRSA_URL = "https://data.hrsa.gov/DataDownload/DD_Files/Health_Center_Service_Delivery_and_LookAlike_Sites.csv"
GEOFABRIK = "https://download.geofabrik.de/north-america/us/%s-latest.osm.pbf"
FIELDS = ["kind", "name", "lat", "lon", "phone", "address", "website", "source", "as_of", "er", "note"]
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
SOURCES = {
    "hrsa": {"name": "HRSA health center sites", "licence": "Public domain (U.S. Government work)",
             "credit": "Health Resources and Services Administration, Health Center Service Delivery and Look-Alike Sites", "url": HRSA_URL},
    "osm": {"name": "OpenStreetMap", "licence": "ODbL 1.0", "credit": "© OpenStreetMap contributors (ODbL 1.0)",
            "url": "https://www.openstreetmap.org/copyright"},
    "hifld-police": {"name": "HIFLD local law enforcement (archived)", "licence": "Public domain (U.S. Government work)",
                     "credit": "Homeland Infrastructure Foundation-Level Data, Local Law Enforcement Locations (archived copy)", "url": ""},
    "hifld-hospitals": {"name": "HIFLD hospitals (archived)", "licence": "Public domain (U.S. Government work)",
                        "credit": "Homeland Infrastructure Foundation-Level Data, Hospitals (archived copy)", "url": ""},
    "hifld-urgent-care": {"name": "HIFLD urgent care (archived)", "licence": "Public domain (U.S. Government work)",
                          "credit": "Homeland Infrastructure Foundation-Level Data, Urgent Care Facilities (archived copy)", "url": ""},
}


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
    return " ".join(w if w in keep else w.lower() if (w in small and i) else w.capitalize() for i, w in enumerate(words))


def has_phone(p):
    return len(re.sub(r"\D", "", str(p or ""))) >= 7


def addr(street, city, state, zipc):
    town = " ".join(x for x in (clean(city), clean(state), clean(zipc)[:5]) if x)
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
    return None


WANTED_KEYS = ("amenity", "healthcare", "shop", "emergency", "tourism", "highway", "man_made", "natural")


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
    return {"kind": kind, "name": clean(t.get("name") or t.get("official_name")), "lat": round(lat, 6), "lon": round(lon, 6),
            "phone": "; ".join(phones)[:120], "address": addr(street, t.get("addr:city"), t.get("addr:state") or (abbr if street else ""), t.get("addr:postcode")),
            "website": site(t.get("website") or t.get("contact:website") or t.get("url")), "source": "osm", "er": er, "note": ""}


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
    ap = argparse.ArgumentParser(description="Make a MeshFu place file for one US state.")
    ap.add_argument("--state", required=True, help="the state's two-letter code, for example VT")
    ap.add_argument("--osm", help="the state's OpenStreetMap extract (.osm.pbf)")
    ap.add_argument("--hrsa", help="HRSA's Health_Center_Service_Delivery_and_LookAlike_Sites.csv")
    ap.add_argument("--fetch", metavar="DIR", help="download the HRSA list and the Geofabrik extract into DIR first (when not there yet)")
    ap.add_argument("--hifld-police", help="archived HIFLD Local Law Enforcement Locations (CSV or GeoJSON)")
    ap.add_argument("--hifld-hospitals", help="archived HIFLD Hospitals (CSV or GeoJSON)")
    ap.add_argument("--hifld-urgent-care", help="archived HIFLD Urgent Care Facilities (CSV or GeoJSON)")
    ap.add_argument("--hifld-date", default="2022", help="the date of the HIFLD data, as the archive gives it")
    ap.add_argument("--out", required=True, help="the folder for the place file and index.json")
    a = ap.parse_args(argv)
    abbr = a.state.upper()
    if abbr not in STATES:
        ap.error("unknown state code " + a.state)
    if a.fetch:
        os.makedirs(a.fetch, exist_ok=True)
        a.hrsa = a.hrsa or fetch(HRSA_URL, os.path.join(a.fetch, "hrsa-sites.csv"))
        slug = STATES[abbr].lower().replace(" ", "-")
        a.osm = a.osm or fetch(GEOFABRIK % slug, os.path.join(a.fetch, slug + "-latest.osm.pbf"))

    rows, sources = [], {}
    if a.hrsa:
        got, as_of = read_hrsa(a.hrsa, abbr)
        rows += [dict(r, as_of=as_of) for r in got]
        sources["hrsa"] = dict(SOURCES["hrsa"], as_of=as_of)
    if a.osm:
        got, as_of = read_osm(a.osm, abbr)
        rows += [dict(r, as_of=as_of) for r in got]
        sources["osm"] = dict(SOURCES["osm"], as_of=as_of)
    for key, kind, path in (("hifld-police", "police", a.hifld_police), ("hifld-hospitals", "hospital", a.hifld_hospitals),
                            ("hifld-urgent-care", "urgent_care", a.hifld_urgent_care)):
        if path:
            rows += [dict(r, as_of=a.hifld_date) for r in read_hifld(path, kind, key, abbr)]
            sources[key] = dict(SOURCES[key], as_of=a.hifld_date, url="")
    if not rows:
        ap.error("no places: give --osm, --hrsa, --fetch or a HIFLD file")

    built = datetime.date.today().isoformat()
    code = "US-" + abbr
    data = {"format": "meshfu-places", "version": 1, "area": STATES[abbr], "code": code, "built": built,
            "licence": "ODbL 1.0 (it holds OpenStreetMap data)" if "osm" in sources else "Public domain (U.S. Government works)",
            "attribution": "; ".join(s["credit"] for s in sources.values()), "sources": sources, "fields": FIELDS,
            "places": [[r.get(f) for f in FIELDS] for r in rows]}
    os.makedirs(a.out, exist_ok=True)
    name = "places-%s.json.gz" % code
    path = os.path.join(a.out, name)
    with gzip.open(path + ".part", "wt", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(path + ".part", path)

    counts = {}
    for r in rows:
        c = counts.setdefault(r["kind"], {"places": 0, "phones": 0})
        c["places"] += 1
        c["phones"] += bool(r["phone"])
    entry = {"area": STATES[abbr], "code": code, "file": name, "bytes": os.path.getsize(path), "built": built,
             "places": len(rows), "phones": sum(1 for r in rows if r["phone"]), "sources": [dict(name=s["name"], as_of=s["as_of"], licence=s["licence"]) for s in sources.values()]}
    index_path = os.path.join(a.out, "index.json")
    index = {"format": "meshfu-places-index", "version": 1, "files": []}
    if os.path.exists(index_path):
        with open(index_path, encoding="utf-8") as fh:
            index = json.load(fh)
    index["files"] = sorted([f for f in index.get("files", []) if f.get("code") != code] + [entry], key=lambda f: f["area"])
    with open(index_path, "w", encoding="utf-8") as fh:
        json.dump(index, fh, indent=1, ensure_ascii=False)
    print(json.dumps({"file": path, "bytes": entry["bytes"], "places": entry["places"], "phones": entry["phones"],
                      "by_source": {k: sum(1 for r in rows if r["source"] == k) for k in sources}, "by_kind": counts}, indent=1))


if __name__ == "__main__":
    main()
