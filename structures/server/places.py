"""Places: points with a name, a kind and, where any source has one, a phone number, an address and a website. They
come from place files (one per state, made by tools/places/build_places.py from government lists and OpenStreetMap),
from lists a person brings in (a CSV in the template's columns, or the CMS "Hospital General Information" file), and
from the USGS structures downloaded here. Nothing is asked of the internet to show them.

The same place in several sources is shown once: places of the same kind (or of kinds that can be the same place,
such as a clinic and a doctor's office) are matched by distance and by how alike their names, phone numbers and
addresses are. Each value of the merged place keeps the source it came from, and that source's date.
"""
import csv, datetime, difflib, gzip, io, json, math, re, sqlite3, threading, time, unicodedata, zlib

from .fema import CAVEAT as SHELTER_CAVEAT        # "Unknown status, may not be open.", said of every shelter
from .kinds import (KIND_COLORS, KINDS, LAYERS, NUMBER_KINDS, PRIORITY, USGS, US_STATES, WHERE_PRIORITY, default_icon, family, kinds_to_read, layer_kinds,
                    source_family, usgs_codes)

USGS_SOURCE = {"name": "USGS National Structures Dataset", "licence": "Public domain (U.S. Government work)",
               "credit": "USGS National Structures Dataset", "url": "https://www.usgs.gov/national-structures-dataset"}
CMS_SOURCE = {"name": "CMS Hospital General Information", "licence": "Public domain (U.S. Government work)",
              "credit": "Centers for Medicare & Medicaid Services, Hospital General Information",
              "url": "https://data.cms.gov/provider-data/dataset/xubh-q36u"}
STATE_CODE = {v: k for k, v in US_STATES.items()}
MAX_FEATURES, MAX_READ, MAX_FILE = 3000, 40000, 300 * 1024 * 1024
TEMPLATE_COLUMNS = ["name", "kind", "phone", "address", "city", "state", "zip", "lat", "lon", "website", "note"]


class PlacesError(Exception):
    pass


# ---- comparing places
STOP = {"the", "of", "and", "inc", "llc", "at", "a", "an", "corp", "co"}
NAME_ABBR = {"st": "saint", "mt": "mount", "ctr": "center", "centre": "center", "hosp": "hospital", "med": "medical", "dept": "department",
             "hlth": "health", "svc": "services", "svcs": "services", "pd": "police", "fd": "fire", "vfd": "fire", "ems": "ambulance",
             "drs": "doctors", "dr": "doctor", "ctr.": "center", "assoc": "associates", "univ": "university", "elem": "elementary"}
# words that say what a place is rather than which one it is
GENERIC = {"police", "department", "fire", "station", "rescue", "ambulance", "emergency", "hospital", "medical", "center", "health",
           "healthcare", "clinic", "services", "service", "volunteer", "company", "community", "school", "elementary", "middle", "high",
           "pharmacy", "office", "care", "urgent", "family", "practice", "associates", "doctor", "doctors", "primary", "memorial"}
STREET_ABBR = {"street": "st", "road": "rd", "avenue": "ave", "av": "ave", "drive": "dr", "lane": "ln", "highway": "hwy", "route": "rte",
               "rt": "rte", "north": "n", "south": "s", "east": "e", "west": "w", "court": "ct", "place": "pl", "boulevard": "blvd",
               "parkway": "pkwy", "terrace": "ter", "circle": "cir", "square": "sq", "suite": "ste", "turnpike": "tpke", "extension": "ext"}


def _plain(text):
    t = unicodedata.normalize("NFKD", str(text or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower().replace("&", " and ").replace("'", "").replace("’", "")
    return re.sub(r"[^a-z0-9]+", " ", t).split()


def name_words(name):
    words = set()
    for w in _plain(name):
        w = NAME_ABBR.get(w, w)
        if len(w) > 4 and w.endswith("s") and w[:-1] in GENERIC:          # "Centers", "Services"
            w = w[:-1]
        words.add(w)
    return words - STOP


def name_sim(a, b):
    """How alike two names are, 0 to 1: the words that say which place it is (not what kind), and the spelling."""
    return _words_sim(name_words(a), name_words(b))


def _jaccard(ta, tb):
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def _words_sim(ta, tb):
    if not ta or not tb:
        return 0.0
    if ta == tb:
        return 1.0
    whole = _jaccard(ta, tb)
    da, db = ta - GENERIC, tb - GENERIC
    if not da or not db:
        return whole
    inter = len(da & db)
    small, big = min(len(da), len(db)), max(len(da), len(db))
    sim = inter / small if small >= 2 else inter / big                  # "Riverside" in "Riverside Hospital Emergency"; not "North" in "North Town"
    if whole < 0.5:
        sim = min(sim, 0.75)                                            # "Example Primary Care" and "Example Medical Center": maybe not one place
    seq = difflib.SequenceMatcher(None, " ".join(sorted(da)), " ".join(sorted(db))).ratio()
    if seq >= 0.85:                                                     # a spelling slip, not two names sharing a word
        sim = max(sim, seq)
    return max(sim, whole)


def street_key(address):
    """(house number, street words) of an address's first part, or None."""
    first = str(address or "").split(",")[0]
    words = [STREET_ABBR.get(w, w) for w in _plain(first)]
    if not words or not words[0][:1].isdigit():
        return None
    number = re.match(r"\d+", words[0]).group(0)
    return number, frozenset(w for w in words[1:] if w not in ("ste", "unit", "apt") and not (w.isdigit() and len(w) > 3))


def same_address(a, b):
    return _same_street(street_key(a), street_key(b))


def _same_street(ka, kb):
    if not ka or not kb or ka[0] != kb[0] or not ka[1] or not kb[1]:
        return False
    return len(ka[1] & kb[1]) / len(ka[1] | kb[1]) >= 0.5


def phone_digits(p):
    d = re.sub(r"\D", "", str(p or "").split("x")[0].split("ext")[0])
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return d if len(d) >= 7 else ""


def phones_of(text):
    return [p.strip() for p in re.split(r"[;|]| or ", str(text or "")) if phone_digits(p)]


def phone_text(p):
    """A US number written one way (802-555-0123); anything else as it came."""
    raw = str(p).strip()
    d = re.sub(r"\D", "", raw)
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    if len(d) == 10 and not re.search(r"(?i)x|ext", raw):
        return "%s-%s-%s" % (d[:3], d[3:6], d[6:])
    return raw


def metres(lat1, lon1, lat2, lon2):
    r = math.pi / 180
    h = math.sin((lat2 - lat1) * r / 2) ** 2 + math.cos(lat1 * r) * math.cos(lat2 * r) * math.sin((lon2 - lon1) * r / 2) ** 2
    return 12742017.6 * math.asin(min(1.0, math.sqrt(h)))


def prep(r):
    """A record with what matching reads worked out once: its phone digits, name words, street and kind family."""
    r["_ph"] = {phone_digits(p) for p in phones_of(r["phone"])} - {""}
    r["_nw"] = name_words(r["name"])
    r["_sk"] = street_key(r["address"])
    r["_fam"] = family(r["kind"])
    return r


def same_place(a, b):
    """Whether two records (prepared with prep) are one place: near each other, and alike in name, phone number or
    address."""
    if a["_fam"] != b["_fam"]:
        return False
    d = metres(a["lat"], a["lon"], b["lat"], b["lon"])
    if a["approx"] or b["approx"]:                                      # placed at its town: the name must say it
        if d > 20000:
            return False
        ns = _words_sim(a["_nw"], b["_nw"])
        return ns >= 0.85 or bool(a["_ph"] & b["_ph"]) or (ns >= 0.5 and _same_street(a["_sk"], b["_sk"]))
    if d > 1500:
        return False
    phone = bool(a["_ph"] & b["_ph"])
    if not a["name"] or not b["name"]:                                  # an unnamed tap or fountain: only the same spot
        if phone and d <= 60:
            return True
        return a["kind"] == b["kind"] and d <= (40 if (a["name"] or b["name"]) else 25)
    ns = _words_sim(a["_nw"], b["_nw"])
    addr = _same_street(a["_sk"], b["_sk"])
    if a["kind"] != b["kind"]:                                          # a clinic and a doctor's office, say: the name must say so
        if "hospital" in (a["kind"], b["kind"]):                        # a hospital and the clinic beside it are two places
            return d <= 300 and (_jaccard(a["_nw"], b["_nw"]) >= 0.8 or (phone and ns >= 0.5))
        return d <= 300 and (ns >= 0.8 or (phone and ns >= 0.3) or (addr and ns >= 0.6))
    if d <= 60:
        return ns >= 0.6 or phone or (addr and ns >= 0.3)
    if d <= 300:
        return ns >= 0.8 or (phone and ns >= 0.3) or (addr and ns >= 0.5)
    return ns >= 0.9 and (phone or addr)


def merge(records):
    """The records as places: each group of records of one place made into one, its values from the best source, each
    value with the source it came from."""
    records = sorted((prep(r) for r in records), key=lambda r: (PRIORITY.get(source_family(r["src"]), 3.5), r["approx"]))
    cell = 0.02
    grid, groups = {}, []
    for r in records:
        if r["approx"]:
            continue
        cy, cx = int(math.floor(r["lat"] / cell)), int(math.floor(r["lon"] / cell))
        best = None
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for gi in grid.get((cy + dy, cx + dx), ()):
                    if any(same_place(r, m) for m in groups[gi]):
                        d = metres(r["lat"], r["lon"], groups[gi][0]["lat"], groups[gi][0]["lon"])
                        if best is None or d < best[0]:
                            best = (d, gi)
        if best:
            groups[best[1]].append(r)
        else:
            groups.append([r])
            grid.setdefault((cy, cx), []).append(len(groups) - 1)
    # the ones placed only at their town: joined to a place nearby with the same name, or shown at the town
    for r in records:
        if not r["approx"]:
            continue
        cy, cx = int(math.floor(r["lat"] / cell)), int(math.floor(r["lon"] / cell))
        hit = None
        for dy in range(-10, 11):
            for dx in range(-10, 11):
                for gi in grid.get((cy + dy, cx + dx), ()):
                    if any(same_place(r, m) for m in groups[gi]):
                        hit = gi
                        break
                if hit is not None:
                    break
            if hit is not None:
                break
        if hit is not None:
            groups[hit].append(r)
        else:
            groups.append([r])
            grid.setdefault((cy, cx), []).append(len(groups) - 1)
    return [_one(g) for g in groups]


def _one(group):
    """One place from the records of it (best source first)."""
    out = {"kind": None, "label": "", "name": "", "address": "", "website": "", "er": None, "note": "", "phones": [], "from": {}, "sources": [],
           "names": []}
    for r in group:
        if r["name"] and r["name"] not in out["names"]:
            out["names"].append(r["name"])                                                      # name, kind, address, website: the first that has one
        src = {"name": r["src_name"], "as_of": r["as_of"]}
        if src not in out["sources"]:
            out["sources"].append(src)
        for field in ("name", "address", "website", "note"):
            if r[field] and not out[field]:
                out[field] = r[field]
                out["from"][field] = src
        if out["kind"] is None:
            out["kind"], out["label"] = r["kind"], r["label"] or KINDS.get(r["kind"], ("",))[0]
        if out["er"] is None and r["er"] is not None:
            out["er"] = bool(r["er"])
            out["from"]["er"] = src
        for p in phones_of(r["phone"]):
            if phone_digits(p) not in {phone_digits(x["phone"]) for x in out["phones"]}:
                out["phones"].append(dict(src, phone=phone_text(p)))
    where = min(group, key=lambda r: (r["approx"], WHERE_PRIORITY.get(source_family(r["src"]), 3.5)))
    out.update(lat=where["lat"], lon=where["lon"], approx=bool(where["approx"]))
    out["fcode"] = next((r.get("fcode") for r in group if r.get("fcode") is not None), None)   # the USGS feature code, when one of them has it
    out["from"]["position"] = {"name": where["src_name"], "as_of": where["as_of"]}
    return out




def feature(p, color):
    """A place as a map feature: its name, what it is and where each value came from; phone, address and website under
    the names the map's popups read."""
    lines = [p["label"]] if p["name"] else []
    note = p["note"]
    if p["kind"] == "shelter":                  # the files list where shelters can be, never whether one is open
        lines.append(SHELTER_CAVEAT)
        note = " ".join(note.replace(SHELTER_CAVEAT, " ").split())   # the files carry it in the note too (for older versions)
    if p["er"]:
        lines.append("Emergency department")
    if note:
        lines.append(note)
    if p["approx"]:
        lines.append("Shown at its municipality: the exact spot is not known")
    for s in p["sources"]:
        lines.append("Source: %s" % (s["name"] + (", " + s["as_of"] if s["as_of"] else "")))
    props = {"title": p["name"] or p["label"], "lines": lines, "color": color, "kind": p["kind"]}
    if p["phones"]:
        props["phone"] = "; ".join(x["phone"] for x in p["phones"])
    if p["address"]:
        props["address"] = p["address"]
    if p["website"]:
        props["website"] = p["website"]
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [round(p["lon"], 6), round(p["lat"], 6)]}, "properties": props}


# ---- reading files
def _text(blob):
    if blob[:2] == b"\x1f\x8b":
        with gzip.GzipFile(fileobj=io.BytesIO(blob)) as g:
            blob = g.read(MAX_FILE + 1)
        if len(blob) > MAX_FILE:
            raise PlacesError("That file is too large.")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return blob.decode(enc)
        except UnicodeDecodeError:
            continue
    raise PlacesError("That file isn't text.")


def _clean(v, n=200):
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def _num(v):
    try:
        x = float(str(v).strip())
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _site(v):
    v = _clean(v, 300)
    if v and not re.match(r"(?i)https?://", v) and re.match(r"(?i)www\.|[a-z0-9-]+\.[a-z]{2,}(/|$)", v):
        v = "https://" + v
    return v if re.match(r"(?i)https?://[^\s]+$", v) else ""


def _kind(v):
    t = str(v or "").strip().lower()
    if t in KINDS:
        return t
    for k, (label, _l) in KINDS.items():
        if t == label.lower() or t.replace(" ", "_") == k:
            return k
    return "other"


def _flag(v):
    t = str(v if v is not None else "").strip().lower()
    return True if t in ("1", "true", "yes", "y") else False if t in ("0", "false", "no", "n") else None


# what a damaged or odd file can raise while it is read (a bad gzip, a huge CSV field, a JSON value of the wrong type)
READ_ERRORS = (ValueError, TypeError, AttributeError, KeyError, csv.Error, OSError, EOFError, zlib.error)


def read_place_file(blob):
    """A place file, or PlacesError (never another exception, so the upload is answered with a message)."""
    try:
        return _read_place_file(blob)
    except PlacesError:
        raise
    except READ_ERRORS:
        raise PlacesError("That file isn't a MeshFu place file.")


def read_list(blob):
    """A list of places, or PlacesError (never another exception, so the upload is answered with a message)."""
    try:
        return _read_list(blob)
    except PlacesError:
        raise
    except READ_ERRORS:
        raise PlacesError("That file couldn't be read.")


def _read_place_file(blob):
    """A place file: the JSON MeshFu's builder makes ({format: "meshfu-places", fields, places, sources, ...}), or a CSV
    with the columns kind, name, lat, lon, phone, address, website, source, as_of. Returns (about, rows)."""
    text = _text(blob)
    if text.lstrip().startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            raise PlacesError("That file isn't a MeshFu place file.")
        if not isinstance(data, dict) or data.get("format") != "meshfu-places" or not isinstance(data.get("places"), list) or not isinstance(data.get("fields"), list):
            raise PlacesError("That file isn't a MeshFu place file.")
        if int(data.get("version") or 0) > 1:
            raise PlacesError("That place file is from a newer MeshFu; update Places to read it.")
        fields = [str(f) for f in data["fields"]]
        rows = [dict(zip(fields, r)) for r in data["places"] if isinstance(r, list)]
        sources = {}
        for k, s in (data.get("sources") or {}).items():
            if isinstance(s, dict) and re.fullmatch(r"[a-z0-9:_-]{1,40}", str(k)):
                sources[str(k)] = {f: _clean(s.get(f), 300) for f in ("name", "as_of", "licence", "credit", "url")}
        about = {"area": _clean(data.get("area"), 80), "code": _clean(data.get("code"), 20), "built": _clean(data.get("built"), 20), "sources": sources}
    else:
        rows = list(csv.DictReader(io.StringIO(text)))
        if not rows or not {"kind", "name", "lat", "lon"} <= {str(k).strip().lower() for k in rows[0]}:
            raise PlacesError("That file isn't a MeshFu place file.")
        rows = [{str(k).strip().lower(): v for k, v in r.items() if k} for r in rows]
        about = {"area": "", "code": "", "built": "", "sources": {}}
    out = []
    for r in rows:
        lat, lon = _num(r.get("lat")), _num(r.get("lon"))
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        src = _clean(r.get("source"), 40).lower() or "file"
        if not re.fullmatch(r"[a-z0-9:_-]{1,40}", src):
            src = "file"
        out.append({"kind": _kind(r.get("kind")), "name": _clean(r.get("name")), "lat": lat, "lon": lon,
                    "phone": "; ".join(phones_of(_clean(r.get("phone"), 120))), "address": _clean(r.get("address"), 300),
                    "website": _site(r.get("website")), "src": src, "as_of": _clean(r.get("as_of"), 20) or about["sources"].get(src, {}).get("as_of", ""),
                    "er": _flag(r.get("er")), "note": _clean(r.get("note"), 400), "ref": _clean(r.get("ref"), 80)})
    if not out:
        raise PlacesError("That file has no places in it.")
    return about, out


ALIASES = {"latitude": "lat", "y": "lat", "longitude": "lon", "lng": "lon", "long": "lon", "x": "lon", "telephone": "phone",
           "phone number": "phone", "tel": "phone", "street": "address", "street address": "address", "town": "city",
           "postcode": "zip", "zip code": "zip", "postal code": "zip", "url": "website", "web": "website", "type": "kind",
           "category": "kind", "notes": "note"}


def is_cms(header):
    h = {str(x).strip().lower() for x in header}
    return "facility id" in h and "facility name" in h


def _read_list(blob):
    """A person's own list or the CMS hospital file: (kind of list, rows), each row with what it says of where the
    place is (lat/lon if it has them; address, city, state and zip if not)."""
    text = _text(blob)
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        raise PlacesError("That file is empty.")
    if is_cms(header):
        return "cms", _read_cms(header, reader)
    cols = [ALIASES.get(h.strip().lower(), h.strip().lower()) for h in header]
    if "name" not in cols or "phone" not in cols:
        raise PlacesError("The first line must name the columns; name and phone are needed (download the template).")
    out = []
    for row in reader:
        r = dict(zip(cols, row))
        if not _clean(r.get("name")):
            continue
        state = _clean(r.get("state"), 40)
        out.append({"kind": _kind(r.get("kind")), "name": _clean(r.get("name")), "phone": "; ".join(phones_of(r.get("phone"))),
                    "street": _clean(r.get("address"), 200), "city": _clean(r.get("city"), 80), "state": _state_code(state),
                    "zip": _clean(r.get("zip"), 10), "lat": _num(r.get("lat")), "lon": _num(r.get("lon")), "website": _site(r.get("website")),
                    "note": _clean(r.get("note"), 120), "er": None})
    return "list", out


def _state_code(s):
    s = str(s or "").strip()
    if s.upper() in US_STATES:
        return s.upper()
    return next((k for k, v in US_STATES.items() if v.lower() == s.lower()), s)


def _read_cms(header, reader):
    """The CMS Hospital General Information file. Its columns have been named two ways over the years ("City" and
    "City/Town", "Phone Number" and "Telephone Number"); both are read. Older copies have a Location column with the
    position in it."""
    idx = {h.strip().lower(): i for i, h in enumerate(header)}

    def col(row, *names):
        for n in names:
            i = idx.get(n)
            if i is not None and i < len(row) and row[i].strip():
                return row[i].strip()
        return ""
    out = []
    for row in reader:
        name = title_case(col(row, "facility name"))
        if not name:
            continue
        lat = lon = None
        loc = col(row, "location")
        m = re.search(r"POINT\s*\(\s*(-?\d+\.?\d*)\s+(-?\d+\.?\d*)\s*\)", loc) or None
        if m:
            lon, lat = float(m.group(1)), float(m.group(2))
        else:
            m = re.search(r"\(\s*(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+)\s*\)", loc)
            if m:
                lat, lon = float(m.group(1)), float(m.group(2))
        htype = col(row, "hospital type")
        note = {"critical access hospitals": "Critical access hospital", "childrens": "Children's hospital", "psychiatric": "Psychiatric hospital",
                "acute care - veterans administration": "Veterans hospital", "acute care - department of defense": "Military hospital",
                "long-term": "Long-term care hospital", "rural emergency hospital": "Rural emergency hospital"}.get(htype.strip().lower(), "")
        out.append({"kind": "hospital", "name": name, "phone": "; ".join(phones_of(col(row, "telephone number", "phone number"))),
                    "street": title_case(col(row, "address"))[:200], "city": title_case(col(row, "city/town", "city"))[:80],
                    "state": _state_code(col(row, "state")), "zip": _clean(col(row, "zip code"), 10)[:5], "lat": lat, "lon": lon,
                    "website": "", "note": note, "er": _flag(col(row, "emergency services"))})
    return out


def title_case(text):
    """A name or address written in capitals (as CMS and HIFLD do) written the usual way; state codes stay capitals."""
    text = _clean(text)
    if not (text and text == text.upper() and re.search(r"[A-Z]{3}", text)):
        return text
    keep = set(US_STATES) | {"US", "PD", "FD", "EMS", "VFD", "II", "III", "IV", "PO"}
    small = {"OF", "AND", "THE", "AT", "IN", "ON", "FOR"}
    return " ".join(w if w in keep else w.lower() if (w in small and i) else w.capitalize() for i, w in enumerate(text.split()))


def full_address(r):
    town = " ".join(x for x in (r.get("city"), r.get("state"), r.get("zip")) if x)
    return ", ".join(x for x in (r.get("street"), town) if x)


def style_of(p, styles):
    """A place's look from the styles: its kind's, then its USGS feature code's on top."""
    out = dict(styles.get("kind:" + str(p.get("kind")), {}))
    if p.get("fcode") is not None:
        out.update(styles.get("usgs:%s" % p["fcode"], {}))
    return out


def check_style_key(key):
    key = str(key or "")
    if key.startswith("kind:") and key[5:] in KINDS:
        return key
    if key.startswith("usgs:") and key[5:].isdigit() and len(key) <= 12:
        return key
    raise PlacesError("Unknown feature type.")


def check_color(c):
    c = str(c or "").strip()
    if c == "":
        return ""
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", c):
        raise PlacesError("A color is written #rrggbb.")
    return c.lower()


ICON_PLAIN = re.compile(r"[A-Za-z0-9<>&\"'\\]")


def check_icon(icon):
    """One emoji or symbol (a few code points at most: flags, skin tones and joined emoji take more than one), or ""."""
    icon = str(icon or "").strip()
    if icon == "":
        return ""
    if len(icon) > 8 or any(ch.isspace() for ch in icon) or ICON_PLAIN.search(icon):
        raise PlacesError("An icon is one emoji or symbol.")
    return icon


def _has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


# ---- the store
class Places:
    def __init__(self, ctx, db_path, lock):
        self.ctx, self.db_path, self.lock = ctx, db_path, lock
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sets (id TEXT PRIMARY KEY, name TEXT, origin TEXT, area TEXT, built TEXT, sources TEXT,
                                                 points INTEGER, phones INTEGER, at REAL, report TEXT);
                CREATE TABLE IF NOT EXISTS places (set_id TEXT, src TEXT, kind TEXT, label TEXT, name TEXT, lat REAL, lon REAL, phone TEXT,
                                                   address TEXT, website TEXT, as_of TEXT, er INTEGER, note TEXT, approx INTEGER);
                CREATE INDEX IF NOT EXISTS places_at ON places (lat, lon);
                CREATE INDEX IF NOT EXISTS places_set ON places (set_id);
                CREATE INDEX IF NOT EXISTS points_ll ON points (lat, lon);
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
            """)
            if "ref" not in [r[1] for r in db.execute("PRAGMA table_info(places)")]:
                db.execute("ALTER TABLE places ADD COLUMN ref TEXT")     # ids (a gauge's) since 1.2.0

    def has_source(self, src):
        with self._db() as db:
            return db.execute("SELECT 1 FROM places WHERE src = ? LIMIT 1", (src,)).fetchone() is not None

    # settings: Overture's places are used only when an administrator chooses
    def settings(self):
        with self._db() as db:
            got = dict(db.execute("SELECT key, value FROM settings").fetchall())
        return {"overture": got.get("overture") == "1"}

    def set_settings(self, body):
        with self.lock, self._db() as db:
            if "overture" in body:
                db.execute("INSERT OR REPLACE INTO settings VALUES ('overture', ?)", ("1" if body["overture"] else "0",))
        return self.settings()

    # how each feature type is shown: "kind:<kind>" for every source's places of a kind, "usgs:<code>" for one USGS
    # feature code (which wins over its kind). Each: hidden, color ("#rrggbb"), icon (one emoji or symbol).
    def styles(self):
        with self._db() as db:
            got = db.execute("SELECT value FROM settings WHERE key = 'styles'").fetchone()
        try:
            out = json.loads(got[0]) if got else {}
        except ValueError:
            out = {}
        return out if isinstance(out, dict) else {}

    def hidden_codes(self):
        return {int(k[5:]) for k, v in self.styles().items() if k.startswith("usgs:") and v.get("hidden") and k[5:].isdigit()}

    def set_style(self, key, hidden=None, color=None, icon=None, reset=False):
        """Change one feature type's look; reset brings back its default. Returns every style."""
        key = check_style_key(key)
        with self.lock, self._db() as db:
            got = db.execute("SELECT value FROM settings WHERE key = 'styles'").fetchone()
            try:
                styles = json.loads(got[0]) if got else {}
            except ValueError:
                styles = {}
            if reset:
                styles.pop(key, None)
            else:
                cur = dict(styles.get(key) or {})
                if hidden is not None:
                    cur["hidden"] = bool(hidden)
                if color is not None:
                    cur["color"] = check_color(color)
                if icon is not None:
                    cur["icon"] = check_icon(icon)
                cur = {k: v for k, v in cur.items() if v}             # nothing set: the default
                if cur:
                    styles[key] = cur
                else:
                    styles.pop(key, None)
            db.execute("INSERT OR REPLACE INTO settings VALUES ('styles', ?)", (json.dumps(styles, sort_keys=True),))
        return styles

    def feature_types(self):
        """Every kind, and every USGS feature code known or present, with how many are here, its layer and its look."""
        styles = self.styles()
        with self._db() as db:
            by_kind = dict(db.execute("SELECT kind, COUNT(*) FROM places GROUP BY kind").fetchall())
            by_code = dict(db.execute("SELECT fcode, COUNT(*) FROM points GROUP BY fcode").fetchall()) if _has_table(db, "points") else {}
        for code, n in by_code.items():
            k = USGS.get(code, ("other", ""))[0]
            by_kind[k] = by_kind.get(k, 0) + n
        rows = []
        for k, (label, lay) in KINDS.items():
            rows.append({"key": "kind:" + k, "level": "kind", "code": k, "label": label, "layer": LAYERS.get(lay, (lay,))[0],
                         "count": by_kind.get(k, 0), "default_color": KIND_COLORS.get(k) or LAYERS.get(lay, ("", "#7a6a55"))[1],
                         "default_icon": default_icon(k), "style": styles.get("kind:" + k, {})})
        for code in sorted(set(USGS) | {c for c in by_code if c is not None}):
            k, label = USGS.get(code, ("other", "Structure"))
            lay = KINDS.get(k, ("", "other"))[1]
            rows.append({"key": "usgs:%d" % code, "level": "usgs", "code": str(code), "label": label, "kind": k, "layer": LAYERS.get(lay, (lay,))[0],
                         "count": by_code.get(code, 0), "default_color": KIND_COLORS.get(k) or LAYERS.get(lay, ("", "#7a6a55"))[1],
                         "default_icon": default_icon(k, code), "style": styles.get("usgs:%d" % code, {})})
        return rows

    def _db(self):
        return sqlite3.connect(self.db_path, timeout=30)

    # what is here
    def sets(self):
        with self._db() as db:
            rows = db.execute("SELECT id, name, origin, area, built, sources, points, phones, at, report FROM sets ORDER BY name").fetchall()
        return [{"id": r[0], "name": r[1], "origin": r[2], "area": r[3], "built": r[4], "sources": list(json.loads(r[5] or "{}").values()),
                 "points": r[6], "phones": r[7], "at": r[8], "report": json.loads(r[9] or "null")} for r in rows]

    def credits(self):
        """The sources of everything here, for the layers' attribution: each once, with its licence and dates."""
        seen = {}
        for s in self.sets():
            for src in s["sources"]:
                text = src.get("credit") if "©" in (src.get("credit") or "") else (src.get("name") or src.get("credit") or "")
                lic = src.get("licence") or ""
                if lic and lic.split(" (")[0].lower() not in text.lower():
                    text += " (%s)" % ("public domain" if lic.lower().startswith("public domain") else lic)
                if text:
                    dates = seen.setdefault(text, [])
                    if src.get("as_of") and src["as_of"] not in dates:
                        dates.append(src["as_of"])
        with self._db() as db:
            usgs = db.execute("SELECT MAX(published) FROM states").fetchone()
        if usgs and usgs[0] is not None:
            seen.setdefault("USGS National Structures Dataset (public domain)", []).extend([usgs[0]] if usgs[0] else [])
        return [t + (" " + ", ".join(sorted(d)) if d else "") for t, d in seen.items()]

    def _save(self, set_id, name, origin, about, rows, report=None):
        sources = dict(about.get("sources") or {})
        phones = sum(1 for r in rows if r["phone"])
        with self.lock, self._db() as db:
            db.execute("DELETE FROM places WHERE set_id = ?", (set_id,))
            db.executemany("INSERT INTO places (set_id, src, kind, label, name, lat, lon, phone, address, website, as_of, er, note, approx, ref) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
                (set_id, r["src"], r["kind"], r.get("label", ""), r["name"], r["lat"], r["lon"], r["phone"], r["address"], r["website"],
                 r["as_of"], None if r["er"] is None else int(r["er"]), r["note"], int(bool(r.get("approx"))), r.get("ref", "")) for r in rows])
            db.execute("INSERT OR REPLACE INTO sets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (set_id, name, origin, about.get("area", ""), about.get("built", ""), json.dumps(sources), len(rows), phones, time.time(),
                        json.dumps(report) if report is not None else None))
        return {"id": set_id, "name": name, "points": len(rows), "phones": phones, "report": report}

    def add_file(self, blob, name=""):
        """A place file (a state's, from the MeshFu project or made with the builder) taken in; it replaces the one for
        the same area."""
        about, rows = read_place_file(blob)
        for r in rows:
            if r["src"] not in about["sources"]:
                about["sources"][r["src"]] = {"name": r["src"], "as_of": r["as_of"], "licence": "", "credit": "", "url": ""}
        key = about["code"] or about["area"] or re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-")[:40] or "file"
        return self._save("file:" + key, about["area"] or name or key, "file", about, rows)

    def replace_source(self, set_id, src, blob):
        """One source's rows in a stored place file replaced by those of a small place file (FEMA's shelter locations
        fetched again): the other sources' rows stay; the set's counts and that source's date follow."""
        about, rows = read_place_file(blob)
        rows = [r for r in rows if r["src"] == src]
        with self.lock, self._db() as db:
            got = db.execute("SELECT sources FROM sets WHERE id = ?", (set_id,)).fetchone()
            if not got:
                raise PlacesError("That place file is not installed.")
            sources = json.loads(got[0] or "{}")
            db.execute("DELETE FROM places WHERE set_id = ? AND src = ?", (set_id, src))
            db.executemany("INSERT INTO places (set_id, src, kind, label, name, lat, lon, phone, address, website, as_of, er, note, approx, ref) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
                (set_id, r["src"], r["kind"], r.get("label", ""), r["name"], r["lat"], r["lon"], r["phone"], r["address"], r["website"],
                 r["as_of"], None if r["er"] is None else int(r["er"]), r["note"], int(bool(r.get("approx"))), r.get("ref", "")) for r in rows])
            sources[src] = dict(sources.get(src) or {}, **(about["sources"].get(src) or {}))
            points, phones = db.execute("SELECT COUNT(*), SUM(phone != '') FROM places WHERE set_id = ?", (set_id,)).fetchone()
            db.execute("UPDATE sets SET sources = ?, points = ?, phones = ? WHERE id = ?", (json.dumps(sources), points, phones or 0, set_id))
        return {"set": set_id, "rows": len(rows), "as_of": sources[src].get("as_of", "")}

    def source_dates(self, src):
        """{set id: (area, that source's date)} for the stored place files holding src (or able to: every US file)."""
        out = {}
        for s in self.sets():
            if s["origin"] != "file":
                continue
            with self._db() as db:
                got = json.loads(db.execute("SELECT sources FROM sets WHERE id = ?", (s["id"],)).fetchone()[0] or "{}")
            out[s["id"]] = (s["name"], (got.get(src) or {}).get("as_of", ""))
        return out

    def remove(self, set_id):
        with self.lock, self._db() as db:
            db.execute("DELETE FROM places WHERE set_id = ?", (set_id,))
            n = db.execute("DELETE FROM sets WHERE id = ?", (set_id,)).rowcount
        return bool(n)

    # a person's own list, or the CMS file
    def add_list(self, blob, name, town=None, today=None):
        """A CSV list taken in. Rows without a position are matched to a place already here (by name, phone and address),
        or put at their town with this server's place names (town(city, state) gives (lat, lon) or None), or left out;
        the answer says which."""
        what, rows = read_list(blob)
        today = today or datetime.date.today().isoformat()
        if what == "cms":
            set_id, title, src = "cms", "CMS Hospital General Information", "cms"
            about = {"area": "", "built": today, "sources": {"cms": dict(CMS_SOURCE, as_of=today)}}
        else:
            title = _clean(name, 80) or "My list"
            set_id, src = "import:" + (re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "list"), "import"
            about = {"area": "", "built": today, "sources": {"import": {"name": title, "as_of": today, "licence": "", "credit": "", "url": ""}}}
        pool = self._pool({r["kind"] for r in rows}) if any(r["lat"] is None for r in rows) else []
        out, report = [], {"what": what, "rows": len(rows), "given": 0, "matched": 0, "at_town": 0, "left_out": 0, "matches": [], "not_placed": []}
        cache = {}
        for r in rows:
            rec = {"kind": r["kind"], "name": r["name"], "phone": r["phone"], "address": full_address(r), "website": r["website"],
                   "src": src, "as_of": today, "er": r["er"], "note": r["note"], "approx": False}
            if r["lat"] is not None and r["lon"] is not None and -90 <= r["lat"] <= 90 and -180 <= r["lon"] <= 180:
                rec.update(lat=r["lat"], lon=r["lon"])
                report["given"] += 1
            else:
                hit = _match(r, rec, pool)
                if hit:
                    rec.update(lat=hit["lat"], lon=hit["lon"])
                    report["matched"] += 1
                    if len(report["matches"]) < 200:
                        report["matches"].append({"name": r["name"], "to": hit["name"], "source": hit["src_name"]})
                else:
                    k = (r["city"].lower(), r["state"])
                    if k not in cache:
                        cache[k] = town(r["city"], r["state"]) if (town and r["city"]) else None
                    if cache[k]:
                        rec.update(lat=cache[k][0], lon=cache[k][1], approx=True)
                        report["at_town"] += 1
                    else:
                        report["left_out"] += 1
                        if len(report["not_placed"]) < 200:
                            report["not_placed"].append(r["name"])
                        continue
            out.append(rec)
        if not out:
            raise PlacesError("None of the places in that file could be put on the map (no position, no matching place here, and no municipality found).")
        saved = self._save(set_id, title, what, about, out, report)
        return dict(saved, report=report)

    def _pool(self, kinds):
        """Every place here of these kinds' families, for matching a list's rows that have no position."""
        fams = {family(k) for k in kinds}
        want = [k for k in KINDS if family(k) in fams]
        return [prep(r) for r in self.records(None, want)]

    # reading
    def _source_names(self):
        names = {}
        with self._db() as db:
            for set_id, sources in db.execute("SELECT id, sources FROM sets"):
                for k, v in json.loads(sources or "{}").items():
                    names[(set_id, k)] = v.get("name") or k
        return names

    def records(self, view, kinds, margin=0.0):
        """The records of these kinds within view (west, south, east, north), or everywhere when view is None: from
        place files and lists, and from the USGS structures."""
        names = self._source_names()
        where, args = "", []
        if view:
            w, s, e, n = view
            where = " AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?"
            args = [s - margin, n + margin, w - margin, e + margin]
        out = []
        kinds = list(kinds)
        only = "" if self.settings()["overture"] else " AND src <> 'overture'"      # Overture's places only when chosen
        with self._db() as db:
            q = ("SELECT set_id, src, kind, label, name, lat, lon, phone, address, website, as_of, er, note, approx, ref FROM places WHERE kind IN (%s)%s%s LIMIT %d"
                 % (",".join("?" * len(kinds)), where, only, MAX_READ))
            for set_id, src, kind, label, name, lat, lon, phone, address, website, as_of, er, note, approx, ref in db.execute(q, kinds + args):
                out.append({"src": src, "src_name": names.get((set_id, src), src), "kind": kind, "label": label or KINDS.get(kind, ("",))[0],
                            "name": name or "", "lat": lat, "lon": lon, "phone": phone or "", "address": address or "", "website": website or "",
                            "as_of": as_of or "", "er": None if er is None else bool(er), "note": note or "", "approx": bool(approx), "ref": ref or "",
                            "fcode": None})
            codes = usgs_codes(set(kinds))
            cond = "fcode IN (%s)" % ",".join(str(c) for c in codes) if codes else "0"
            if "other" in kinds:
                cond = "(%s OR fcode NOT IN (%s))" % (cond, ",".join(str(c) for c in USGS))
            q = ("SELECT p.fcode, p.name, p.address, p.city, p.zip, p.lat, p.lon, s.published, s.name FROM points p LEFT JOIN states s ON s.name = p.state "
                 "WHERE %s%s LIMIT %d" % (cond, where.replace("lat", "p.lat").replace("lon", "p.lon"), MAX_READ))
            hidden = self.hidden_codes()
            for fcode, name, address, city, zipc, lat, lon, published, state in db.execute(q, args):
                if fcode in hidden:                          # a feature type an administrator chose not to show
                    continue
                kind, label = USGS.get(fcode, ("other", "Structure"))
                state_code = STATE_CODE.get(state, "")
                town = " ".join(x for x in (city, state_code, zipc) if x)
                out.append({"src": "usgs", "src_name": USGS_SOURCE["name"], "kind": kind, "label": label, "name": name or "", "lat": lat, "lon": lon,
                            "phone": "", "address": ", ".join(x for x in (address, town) if x), "website": "", "as_of": published or "",
                            "er": None, "note": "", "approx": False, "ref": "", "fcode": fcode})
        return out

    def layer(self, layer, view):
        """GeoJSON of a layer's places in view, each place once."""
        if not view:
            return {"type": "FeatureCollection", "features": []}
        w, s, e, n = view
        want = layer_kinds(layer)
        merged = merge(self.records(view, kinds_to_read(layer), margin=0.01))
        feats, styles = [], self.styles()
        for p in merged:
            if p["kind"] not in want or not (s <= p["lat"] <= n and w <= p["lon"] <= e):
                continue
            if layer == "numbers" and not p["phones"]:
                continue
            look = style_of(p, styles)
            if look.get("hidden"):
                continue
            color = LAYERS["numbers"][1] if layer == "numbers" else KIND_COLORS.get(p["kind"]) or LAYERS[KINDS[p["kind"]][1]][1]
            f = feature(p, look.get("color") or color)
            icon = look.get("icon") or default_icon(p["kind"], p.get("fcode"))     # the kind's own unless another was chosen
            if icon:
                f["properties"]["icon"] = icon
                if look.get("color"):                    # a colour chosen for this type: the icon stands on a disc of it
                    f["properties"]["icon_bg"] = look["color"]
            feats.append(f)
            if len(feats) >= MAX_FEATURES:
                break
        return {"type": "FeatureCollection", "features": feats}

    def gauge_rows(self, view):
        """The stream gauges in view, one per id: never matched by name (two gauges on one river have alike names)."""
        if not view:
            return []
        seen, out = set(), []
        for r in self.records(view, ["gauge"]):
            key = r["ref"] or "%.5f,%.5f" % (r["lat"], r["lon"])
            if key not in seen:
                seen.add(key)
                out.append(r)
        return out

    def numbers(self, lat, lon, km=40, limit=300):
        """Police, fire, ambulance, hospitals, urgent care and clinics with a phone number, nearest first."""
        km = max(1.0, min(float(km), 300.0))
        dlat = km / 111.0
        dlon = km / (111.0 * max(0.1, math.cos(math.radians(lat))))
        view = (lon - dlon, lat - dlat, lon + dlon, lat + dlat)
        out = []
        styles = self.styles()
        for p in merge(self.records(view, kinds_to_read("numbers"), margin=0.01)):
            if p["kind"] not in NUMBER_KINDS or not p["phones"] or style_of(p, styles).get("hidden"):
                continue
            d = metres(lat, lon, p["lat"], p["lon"])
            if d > km * 1000:
                continue
            out.append({"name": p["name"] or p["label"], "kind": p["kind"], "label": p["label"], "er": p["er"], "phones": p["phones"],
                        "address": p["address"], "lat": round(p["lat"], 6), "lon": round(p["lon"], 6), "metres": round(d), "approx": p["approx"],
                        "sources": p["sources"], "from": p["from"]})
        out.sort(key=lambda x: x["metres"])
        return out[:max(1, min(int(limit), 1000))]


def _match(row, rec, pool):
    """The place already here that a list's row without a position is: same family, and the name with the address,
    the phone number or the town to back it up."""
    best, score = None, 0.0
    zipc, city = row.get("zip", "")[:5], " ".join(_plain(row.get("city")))
    words, street, fam = name_words(row["name"]), street_key(row.get("street")), family(rec["kind"])
    phones = {phone_digits(p) for p in phones_of(row["phone"])} - {""}
    for c in pool:
        if c["_fam"] != fam or c.get("approx"):
            continue
        ns = _words_sim(words, c["_nw"])
        if ns < 0.3:
            continue
        caddr = " " + " ".join(_plain(c["address"])) + " "
        in_town = bool((zipc and zipc in c["address"]) or (city and (" " + city + " ") in caddr))
        phone = bool(phones & c["_ph"])
        addr = _same_street(street, c["_sk"])
        ok = (addr and ns >= 0.4) or phone or (in_town and ns >= 0.8)
        sc = ns + addr + phone + in_town * 0.5
        if ok and sc > score:
            best, score = c, sc
    return best
