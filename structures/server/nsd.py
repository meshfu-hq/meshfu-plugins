"""USGS National Structures Dataset (NSD), from The National Map: structure points (schools, fire and police stations,
hospitals, government buildings, campgrounds, shelters...) and, optionally, the FEMA building outlines that come with
it, for the states an administrator downloads. Public domain (U.S. Government work).

Each state comes from USGS as a GeoPackage in a zip. The points are copied into this plugin's own database (they are
small); the GeoPackage is kept only when building outlines are wanted, and read through its own spatial index. A
GeoPackage is SQLite, so nothing beyond Python is needed.
"""
import json, os, re, sqlite3, struct, threading, time, urllib.parse, zipfile

PRODUCTS = "https://tnmaccess.nationalmap.gov/api/v1/products?datasets=%s&max=300" % urllib.parse.quote("National Structures Dataset (NSD)")
CREDIT = "USGS National Structures Dataset; building outlines: FEMA USA Structures"

# USGS feature codes (fcode), named as on The National Map's structures service, in groups shown as separate layers
GROUPS = {
    "emergency": ("Emergency services", "#d62728"),
    "schools": ("Schools", "#1f6fd0"),
    "government": ("Government", "#7b3fb5"),
    "outdoors": ("Outdoors and shelter", "#2a8a3e"),
    "other": ("Other structures", "#7a6a55"),
}
CODES = {
    80012: ("Hospital or medical center", "emergency"), 74001: ("Ambulance service", "emergency"),
    74026: ("Fire station or EMS station", "emergency"), 74034: ("Police station", "emergency"),
    73002: ("School", "schools"), 73003: ("Elementary school", "schools"), 73004: ("Middle school", "schools"),
    73005: ("High school", "schools"), 73006: ("College or university", "schools"), 73007: ("Technical or trade school", "schools"),
    78006: ("Post office", "government"), 83044: ("City or town hall", "government"), 83011: ("Courthouse", "government"),
    83006: ("State capitol", "government"), 83010: ("State supreme court", "government"), 83023: ("Headquarters", "government"),
    83033: ("Ranger station", "government"),
    82008: ("Campground or shelter", "outdoors"), 82047: ("Trailhead", "outdoors"), 82007: ("Cabin", "outdoors"),
    82040: ("Picnic area", "outdoors"), 82048: ("Visitor or information center", "outdoors"),
    82010: ("Cemetery", "other"), 82018: ("Historic site or point of interest", "other"), 74036: ("Prison or correctional facility", "other"),
}
OCCUPANCY = {"Residential": "#8c8c8c", "Commercial": "#e67e22", "Education": "#1f6fd0", "Government": "#7b3fb5", "Industrial": "#8e5a2b",
             "Agriculture": "#2a8a3e", "Assembly": "#16a085", "Utility and Misc": "#c9a400", "Unclassified": "#b0b0b0"}
MAX_POINTS, MAX_OUTLINES = 3000, 4000


class NSDError(Exception):
    pass


# ---- geometry: GeoPackage binary (header, then WKB)
def _wkb(buf, off=0):
    """(geometry, next offset) for WKB at off: Point, LineString, Polygon and their Multi forms, 2D/Z/M/ZM."""
    end = "<" if buf[off] == 1 else ">"
    t = struct.unpack_from(end + "I", buf, off + 1)[0]
    off += 5
    dims = 2
    if t & 0x80000000 or t & 0x40000000:             # EWKB flags
        dims += bool(t & 0x80000000) + bool(t & 0x40000000)
        t &= 0xFFFF
    else:
        dims += {0: 0, 1: 1, 2: 1, 3: 2}[t // 1000]
        t %= 1000

    def pts(o):
        n = struct.unpack_from(end + "I", buf, o)[0]
        o += 4
        out = []
        for _ in range(n):
            x, y = struct.unpack_from(end + "dd", buf, o)
            out.append([round(x, 6), round(y, 6)])
            o += 8 * dims
        return out, o

    def rings(o):
        n = struct.unpack_from(end + "I", buf, o)[0]
        o += 4
        out = []
        for _ in range(n):
            r, o = pts(o)
            out.append(r)
        return out, o

    if t == 1:
        x, y = struct.unpack_from(end + "dd", buf, off)
        return {"type": "Point", "coordinates": [round(x, 6), round(y, 6)]}, off + 8 * dims
    if t == 2:
        c, off = pts(off)
        return {"type": "LineString", "coordinates": c}, off
    if t == 3:
        c, off = rings(off)
        return {"type": "Polygon", "coordinates": c}, off
    if t in (4, 5, 6):
        n = struct.unpack_from(end + "I", buf, off)[0]
        off += 4
        parts = []
        for _ in range(n):
            g, off = _wkb(buf, off)
            parts.append(g["coordinates"])
        return {"type": {4: "MultiPoint", 5: "MultiLineString", 6: "MultiPolygon"}[t], "coordinates": parts}, off
    raise NSDError("Geometry type %d is not read." % t)


def gpkg_geometry(blob):
    if not blob or blob[:2] != b"GP":
        return None
    env = (blob[3] >> 1) & 7
    return _wkb(blob, 8 + (0, 32, 48, 48, 64)[env])[0]


# ---- the plugin's data
class Structures:
    def __init__(self, ctx):
        self.ctx, self.dir = ctx, ctx.data_dir
        self.db_path = os.path.join(self.dir, "structures.db")
        self.lock = threading.Lock()
        self.job = None                                   # {state, step, done, total, error}
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS states (name TEXT PRIMARY KEY, outlines INTEGER, points INTEGER, bytes INTEGER, published TEXT, at REAL);
                CREATE TABLE IF NOT EXISTS points (state TEXT, fcode INTEGER, grp TEXT, name TEXT, address TEXT, city TEXT, zip TEXT, lat REAL, lon REAL);
                CREATE INDEX IF NOT EXISTS points_at ON points (grp, lat, lon);
            """)

    def _db(self):
        return sqlite3.connect(self.db_path, timeout=30)

    # what USGS offers
    def offered(self):
        """[{state, bytes, published, url}] (GeoPackages), from The National Map's product list."""
        status, _, body = self.ctx.fetch(PRODUCTS, timeout=60)
        if status != 200:
            raise NSDError("The National Map answered %s." % status)
        out = {}
        for it in json.loads(body).get("items", []):
            if it.get("format") != "GeoPackage" or not str(it.get("downloadURL", "")).startswith("https://prd-tnm.s3.amazonaws.com/"):
                continue
            m = re.search(r"\(NSD\) (.+?) \(published", it.get("title", ""))
            if m:
                out[m.group(1)] = {"state": m.group(1), "bytes": it.get("sizeInBytes") or 0, "published": it.get("publicationDate") or "", "url": it["downloadURL"]}
        return sorted(out.values(), key=lambda r: r["state"])

    def states(self):
        with self._db() as db:
            return [dict(zip(("name", "outlines", "points", "bytes", "published", "at"), r)) for r in db.execute("SELECT name, outlines, points, bytes, published, at FROM states ORDER BY name")]

    @staticmethod
    def _file(state):
        return re.sub(r"[^A-Za-z0-9]+", "_", state).strip("_") + ".gpkg"

    # getting a state
    def get(self, state, outlines=False):
        """Download one state from USGS and take it in (run on a worker thread; progress in self.job)."""
        row = next((r for r in self.offered() if r["state"] == state), None)
        if not row:
            raise NSDError("USGS doesn't list %s." % state)
        name = self._file(state)[:-5] + ".zip"
        self.job = {"state": state, "step": "downloading", "done": 0, "total": row["bytes"], "error": ""}
        try:
            self.ctx.download(row["url"], name, max_bytes=8 * 1024 ** 3, progress=lambda d, t: self.job.update(done=d, total=t or row["bytes"]))
            return self.take(state, os.path.join(self.dir, name), outlines, row["published"])
        except Exception as e:
            self.job = dict(self.job, step="failed", error=str(e)[:200] or e.__class__.__name__)
            raise
        finally:
            if os.path.exists(os.path.join(self.dir, name)):
                os.remove(os.path.join(self.dir, name))

    def take(self, state, path, outlines=False, published=""):
        """Take in a state's file (the USGS zip, or the GeoPackage itself): points into this plugin's database, the
        GeoPackage kept only for building outlines."""
        self.job = dict(self.job or {"state": state, "done": 0, "total": 0, "error": ""}, state=state, step="unpacking")
        gpkg = os.path.join(self.dir, self._file(state))
        try:
            if zipfile.is_zipfile(path):
                with zipfile.ZipFile(path) as z:
                    member = next((n for n in z.namelist() if n.lower().endswith(".gpkg") and "/" not in n.strip("/")), None)
                    if not member:
                        raise NSDError("That zip holds no GeoPackage.")
                    with z.open(member) as src, open(gpkg + ".part", "wb") as dst:
                        while True:
                            block = src.read(1 << 20)
                            if not block:
                                break
                            dst.write(block)
                os.replace(gpkg + ".part", gpkg)
            elif os.path.abspath(path) != gpkg:
                os.replace(path, gpkg)
            self.job["step"] = "reading"
            src = sqlite3.connect("file:%s?mode=ro&immutable=1" % gpkg, uri=True)
            try:
                if not src.execute("SELECT 1 FROM sqlite_master WHERE name='Struct_Point'").fetchone():
                    raise NSDError("That file isn't a USGS structures GeoPackage.")
                rows = []
                for fcode, name, address, city, zipc, blob in src.execute("SELECT fcode, name, address, city, zipcode, Shape FROM Struct_Point"):
                    g = gpkg_geometry(blob)
                    if not g or g["type"] != "Point":
                        continue
                    rows.append((state, fcode, CODES.get(fcode, (None, "other"))[1], name or "", address or "", city or "", zipc or "",
                                 g["coordinates"][1], g["coordinates"][0]))
                has_outlines = bool(src.execute("SELECT 1 FROM sqlite_master WHERE name='Struct_Poly_FEMA'").fetchone())
            finally:
                src.close()
            with self.lock, self._db() as db:
                db.execute("DELETE FROM points WHERE state = ?", (state,))
                db.executemany("INSERT INTO points VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
                keep = bool(outlines and has_outlines)
                db.execute("INSERT OR REPLACE INTO states VALUES (?, ?, ?, ?, ?, ?)", (state, int(keep), len(rows), os.path.getsize(gpkg) if keep else 0, published, time.time()))
            if not (outlines and has_outlines):
                os.remove(gpkg)
            self.job = dict(self.job, step="done")
            return {"state": state, "points": len(rows), "outlines": bool(outlines and has_outlines)}
        except Exception as e:
            for p in (gpkg + ".part",):
                if os.path.exists(p):
                    os.remove(p)
            self.job = dict(self.job, step="failed", error=str(e)[:200] or e.__class__.__name__)
            raise

    def remove(self, state):
        with self.lock, self._db() as db:
            db.execute("DELETE FROM points WHERE state = ?", (state,))
            db.execute("DELETE FROM states WHERE name = ?", (state,))
        gpkg = os.path.join(self.dir, self._file(state))
        if os.path.exists(gpkg):
            os.remove(gpkg)

    # the map
    def points(self, grp, view):
        """GeoJSON of one group's points in view (west, south, east, north)."""
        feats = []
        if view:
            w, s, e, n = view
            with self._db() as db:
                rows = db.execute("SELECT fcode, name, address, city, zip, lat, lon FROM points WHERE grp = ? AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? LIMIT ?",
                                  (grp, s, n, w, e, MAX_POINTS)).fetchall()
            color = GROUPS[grp][1]
            for fcode, name, address, city, zipc, lat, lon in rows:
                kind = CODES.get(fcode, ("Structure", grp))[0]
                where = ", ".join(x for x in (address, " ".join(y for y in (city, zipc) if y)) if x)
                feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]},
                              "properties": {"title": name or kind, "lines": [x for x in (kind if name else "", where) if x], "color": color,
                                             "address": where}})                  # for the map's "Copy address" (the data has no phones)
        return {"type": "FeatureCollection", "features": feats}

    def outlines(self, view):
        """GeoJSON of FEMA building outlines in view, from the states kept with outlines; nothing when zoomed out."""
        feats = []
        if view:
            w, s, e, n = view
            if (e - w) * (n - s) <= 0.0025:             # about a 5 km square: closer than that
                for st in [r for r in self.states() if r["outlines"]]:
                    path = os.path.join(self.dir, self._file(st["name"]))
                    if not os.path.isfile(path):
                        continue
                    src = sqlite3.connect("file:%s?mode=ro&immutable=1" % path, uri=True)
                    try:
                        q = ("SELECT t.occ_cls, t.prim_occ, t.prop_addr, t.prop_city, t.height, t.sqfeet, t.Shape FROM Struct_Poly_FEMA t "
                             "JOIN rtree_Struct_Poly_FEMA_Shape r ON t.rowid = r.id WHERE r.maxx >= ? AND r.minx <= ? AND r.maxy >= ? AND r.miny <= ? LIMIT ?")
                        for occ, prim, addr, city, height, sqft, blob in src.execute(q, (w, e, s, n, MAX_OUTLINES - len(feats))):
                            g = gpkg_geometry(blob)
                            if not g:
                                continue
                            lines = [x for x in (occ, ", ".join(y for y in (addr, city) if y),
                                                 ("%.0f m tall" % height) if height else "", ("%s sq ft" % format(int(sqft), ",")) if sqft else "") if x]
                            feats.append({"type": "Feature", "geometry": g, "properties": {"title": prim or "Building", "lines": lines,
                                                                                         "color": OCCUPANCY.get(occ, "#b0b0b0")}})
                    finally:
                        src.close()
                    if len(feats) >= MAX_OUTLINES:
                        break
        return {"type": "FeatureCollection", "features": feats}
