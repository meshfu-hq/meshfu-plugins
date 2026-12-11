"""FEMA's shelter locations: where shelters can be opened, from FEMA's public ESF#6 Shelter System service. Public domain
(U.S. Government work). Used by the place builder (tools/places) and by the Places plugin's "Get the latest shelter
list from FEMA" button, so both keep exactly the same fields.

Kept: the name, the address, the capacity, wheelchair access, pets, a generator, the 100-year floodplain, the running
organisation and its main phone. Never kept: the contact people (names, phones, emails) and any status field (open,
closed, pre-event, population): this list says where shelters can be, never whether one is open. Only the fields
named in FIELDS are asked for, and only those are read from the answer.

Standard library only: the builder imports this file directly."""
import json, re, urllib.parse

HOST = "gis.fema.gov"
SHELTERS = "https://gis.fema.gov/arcgis/rest/services/NSS/FEMA_NSS/FeatureServer/5/query"
FIELDS = ("shelter_id,shelter_name,address_1,city,state,zip,evacuation_capacity,post_impact_capacity,wheelchair_accessible,"
          "ada_compliant,pet_accommodations_desc,generator_onsite,in_100_yr_floodplain,org_organization_name,org_main_phone,latitude,longitude")
SOURCE = {"name": "FEMA shelter locations", "licence": "Public domain (U.S. Government work)",
          "credit": "FEMA ESF#6 Shelter System (FEMA, Mass Care, American Red Cross)", "url": "https://gis.fema.gov/arcgis/rest/services/NSS/FEMA_NSS/FeatureServer"}
# said of every shelter, wherever it is shown: the list says where shelters can be, never whether one is open
CAVEAT = "Unknown status, may not be open."
# two-letter codes and short words that stay in capitals when a name written in capitals is put in the usual case
KEEP = {"AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
        "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD",
        "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "PR", "VI", "GU", "AS", "MP", "US", "PD", "FD", "EMS", "VFD", "II", "III", "IV"}


def clean(v, n=200):
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def title(name):
    """A name written in capitals written the usual way (state codes and the like stay in capitals)."""
    name = clean(name)
    if not (name and name == name.upper() and re.search(r"[A-Z]{3}", name)):
        return name
    small = {"OF", "AND", "THE", "AT", "IN", "ON", "FOR"}
    cap = lambda w: "-".join(x.capitalize() for x in w.split("-"))
    return " ".join(w if w in KEEP else w.lower() if (w in small and i) else cap(w) for i, w in enumerate(name.split()))


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def addr(street, city, state, zipc):
    z = clean(zipc).upper()
    z = z[:5] if re.match(r"\d{5}", z) else z[:10]
    town = " ".join(x for x in (clean(city), clean(state), z) if x)
    return ", ".join(x for x in (clean(street), town) if x)


def phone10(v):
    d = re.sub(r"\D", "", str(v or ""))
    return "%s-%s-%s" % (d[:3], d[3:6], d[6:]) if len(d) == 10 else ""


def _yes(v):
    return clean(v).upper() in ("YES", "Y", "TRUE", "1")


def note(a):
    """A shelter location's facts as whole sentences (never whether it is open)."""
    out = ["A place that can be opened as a shelter.", CAVEAT]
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


def row(a, sub):
    """One shelter location as a place row, or None without a usable position. Reads only the fields in FIELDS."""
    a = {k: a.get(k) for k in FIELDS.split(",")}
    lat, lon = num(a.get("latitude")), num(a.get("longitude"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    return {"kind": "shelter", "name": title(a.get("shelter_name")), "lat": round(lat, 6), "lon": round(lon, 6), "phone": phone10(a.get("org_main_phone")),
            "address": addr(title(a.get("address_1")), title(a.get("city")), sub, clean(a.get("zip"), 5)), "website": "",
            "source": "fema-shelters", "er": None, "note": note(a)[:400], "ref": "fema:%s" % clean(a.get("shelter_id"), 12)}


def query_url(sub, offset):
    return SHELTERS + "?" + urllib.parse.urlencode({"where": "state='%s'" % sub, "outFields": FIELDS, "returnGeometry": "false",
                                                    "orderByFields": "shelter_id", "resultOffset": offset, "resultRecordCount": 2000, "f": "json"})


def read_shelters(sub, get):
    """A state's shelter locations, a page at a time. get(url) -> the answer's JSON (a dict)."""
    if not re.fullmatch(r"[A-Z]{2}", str(sub)):
        raise ValueError("A state is named by its two-letter code.")
    rows, offset = [], 0
    while True:
        d = get(query_url(sub, offset))
        if not isinstance(d, dict):
            raise RuntimeError("FEMA's shelter service gave an answer that could not be read.")
        if d.get("error"):
            raise RuntimeError("FEMA's shelter service: %s" % clean((d["error"] or {}).get("message") or d["error"], 160))
        feats = d.get("features") or []
        for f in feats:
            r = row((f or {}).get("attributes") or {}, sub)
            if r:
                rows.append(r)
        if not feats or not d.get("exceededTransferLimit"):
            break
        offset += len(feats)
    return rows


def as_place_file(rows, code, area, as_of):
    """The rows as a small place file (the format the plugin reads), so they are cleaned the same way as a file's."""
    fields = ["kind", "name", "lat", "lon", "phone", "address", "website", "source", "as_of", "er", "note", "ref"]
    return json.dumps({"format": "meshfu-places", "version": 1, "area": area, "code": code, "built": as_of, "fields": fields,
                       "sources": {"fema-shelters": dict(SOURCE, as_of=as_of)},
                       "places": [[r.get(f) if f != "as_of" else as_of for f in fields] for r in rows]}).encode()
