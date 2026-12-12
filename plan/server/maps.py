"""Routes, maps on paper, and map segments to carry.

Three optional helpers, each named by a setting and each on the local network; nothing here uses the internet:
  a BRouter server plans routes (by trail, by road, by bicycle);
  the map print worker draws topographic PDFs (with UTM grid and declination) of a place or along a route;
  the tile server already behind the map is read to cut a chosen area into an MBTiles file.
Finished PDFs can be sent to a paper printer through CUPS on this server. An MBTiles file can be wrapped as a TAK
data package (which map formats each TAK client takes is still to be confirmed on real clients)."""
import asyncio, io, json, math, os, re, shutil, sqlite3, threading, time, urllib.parse, urllib.request, uuid, zipfile
from xml.sax.saxutils import escape

try:
    from . import sheets as SH
except ImportError:                                  # loaded on its own (as some tests do): its neighbour, by path
    import importlib.util as _u
    _spec = _u.spec_from_file_location("mfp_plan_sheets", os.path.join(os.path.dirname(os.path.abspath(__file__)), "sheets.py"))
    SH = _u.module_from_spec(_spec)
    _spec.loader.exec_module(SH)

# travel modes: the routing engine's profiles, and "direct", which is worked out here without any road data
PROFILES = (("car-fast", "Driving (fastest)"), ("car-eco", "Driving (economical)"), ("moped", "Moped or small motorcycle"), ("fastbike", "Cycling (roads)"),
            ("trekking", "Hiking or touring bike (trails)"), ("hiking-mountain", "Hiking (mountain paths)"), ("mtb", "Mountain bike"), ("gravel", "Gravel bike"),
            ("shortest", "Shortest route (any road)"), ("direct", "Direct (off-road, straight lines)"))
PROFILE_GROUPS = (("On road", ("car-fast", "car-eco", "moped", "fastbike")), ("Trails and off road", ("trekking", "hiking-mountain", "mtb", "gravel", "shortest", "direct")))
DIRECT_KMH = 4.0                        # walking pace across country, before climbing is counted
PAVED = ("asphalt", "paved", "concrete", "paving_stones", "sett", "chipseal", "concrete:plates", "concrete:lanes", "metal", "wood")


def _m(a, b):
    r = math.pi / 180
    h = math.sin((b[1] - a[1]) * r / 2) ** 2 + math.cos(a[1] * r) * math.cos(b[1] * r) * math.sin((b[0] - a[0]) * r / 2) ** 2
    return 12742017.6 * math.asin(min(1.0, math.sqrt(h)))


def _bearing(a, b):
    r = math.pi / 180
    y = math.sin((b[0] - a[0]) * r) * math.cos(b[1] * r)
    x = math.cos(a[1] * r) * math.sin(b[1] * r) - math.sin(a[1] * r) * math.cos(b[1] * r) * math.cos((b[0] - a[0]) * r)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def turns_of(line, step=30.0, least=38.0):
    """Turn-by-turn directions worked out from the shape of the path: where its heading changes, by how much, and which way.
    No street names: the routing data does not carry them."""
    if len(line) < 2:
        return []
    pts, along, acc = [line[0]], [0.0], 0.0                      # the path again, as points about `step` meters apart
    for a, b in zip(line, line[1:]):
        acc += _m(a, b)
        if acc - along[-1] >= step:
            pts.append(b)
            along.append(acc)
    if pts[-1] != line[-1]:
        pts.append(line[-1])
        along.append(acc)
    out = [{"at_m": 0, "lon": line[0][0], "lat": line[0][1], "kind": "start", "heading": round(_bearing(pts[0], pts[1])) if len(pts) > 1 else 0}]
    for i in range(1, len(pts) - 1):
        change = (_bearing(pts[i], pts[i + 1]) - _bearing(pts[i - 1], pts[i]) + 540) % 360 - 180
        if abs(change) < least:
            continue
        if out[-1]["kind"] != "start" and along[i] - out[-1]["at_m"] < step * 1.5 and (change > 0) == ("right" in out[-1]["kind"]):
            continue                                              # the same bend, already told
        size = "Slight " if abs(change) < 60 else "Sharp " if abs(change) > 120 else "Turn "
        out.append({"at_m": round(along[i]), "lon": pts[i][0], "lat": pts[i][1], "kind": (size + ("right" if change > 0 else "left")).strip(), "angle": round(change)})
    out.append({"at_m": round(acc), "lon": line[-1][0], "lat": line[-1][1], "kind": "arrive"})
    return out


def elevation_of(coords, most=240):
    """[[meters along, elevation], ...] thinned for a chart, and the climb and descent."""
    acc, rows = 0.0, []
    for i, c in enumerate(coords):
        if i:
            acc += _m(coords[i - 1], c)
        if len(c) > 2 and c[2] is not None:
            rows.append([round(acc), float(c[2])])
    if len(rows) < 2:
        return [], 0.0, 0.0
    up = down = 0.0
    last = rows[0][1]
    for _, e in rows:                                              # steps under 3 m are noise in the height data
        if e - last >= 3:
            up, last = up + e - last, e
        elif last - e >= 3:
            down, last = down + last - e, e
    keep = max(1, len(rows) // most)
    return rows[::keep] + ([rows[-1]] if (len(rows) - 1) % keep else []), up, down


def surfaces_of(messages):
    """Meters of the path by surface, from the routing engine's per-section tags."""
    out = {"paved": 0.0, "unpaved": 0.0, "unknown": 0.0}
    ways = {}
    if not messages or len(messages) < 2:
        return out, []
    head = messages[0]
    try:
        di, wi = head.index("Distance"), head.index("WayTags")
    except ValueError:
        return out, []
    for row in messages[1:]:
        try:
            d = float(row[di])
        except (ValueError, IndexError):
            continue
        tags = dict(t.split("=", 1) for t in row[wi].split() if "=" in t)
        surface, highway = tags.get("surface"), tags.get("highway", "other")
        if surface in PAVED or (not surface and highway in ("motorway", "trunk", "primary", "secondary", "tertiary", "residential", "motorway_link", "trunk_link", "primary_link")):
            out["paved"] += d
        elif surface or highway in ("track", "path", "footway", "bridleway"):
            out["unpaved"] += d
        else:
            out["unknown"] += d
        ways[highway] = ways.get(highway, 0.0) + d
    return {k: round(v) for k, v in out.items()}, [[k, round(v)] for k, v in sorted(ways.items(), key=lambda x: -x[1])[:6]]
SCALES = (24000, 50000, 100000)
BASES = (("topo", "Topographic map"), ("fstopo", "Forest Service topo"), ("street", "Street map"), ("photo", "Aerial imagery"))
OVERLAYS = (("relief", "Relief shading"), ("contours", "Contours"), ("trails", "Official trails"), ("emergency", "Emergency sites"))
MAX_TILES = 20000
PAPERS = (("letter", "Letter"), ("a4", "A4"))
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()-]{0,150}\.(pdf|mbtiles|zip|gpx|kml)$")


class MapsError(Exception):
    pass


CTX = None                                  # the plugin's ctx, set in setup()


def _fetch(url, data=None, timeout=30):
    """A request to the route engine or the print worker this server was set up with: through a connection MeshFu
    opens and checks (network:connect)."""
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", "User-Agent": "meshfu"} if data is not None else {"User-Agent": "meshfu"})
    with CTX.routed():
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()


def tile_xy(lat, lon, z):
    n = 2 ** z
    x = int((lon + 180) / 360 * n)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return max(0, min(n - 1, x)), max(0, min(n - 1, y))


def tiles_count(bounds, minzoom, maxzoom, stop=None):
    """How many tiles tiles_for would give, worked out without listing them (the whole world at zoom 15 is a billion);
    counting ends as soon as it passes `stop`."""
    west, south, east, north = bounds
    n = 0
    for z in range(minzoom, maxzoom + 1):
        x0, y0 = tile_xy(north, west, z)
        x1, y1 = tile_xy(south, east, z)
        n += (x1 - x0 + 1) * (y1 - y0 + 1)
        if stop is not None and n > stop:
            break
    return n


def tiles_for(bounds, minzoom, maxzoom):
    """(z, x, y) covering bounds = [west, south, east, north], one at a time (check tiles_count first)."""
    west, south, east, north = bounds
    for z in range(minzoom, maxzoom + 1):
        x0, y0 = tile_xy(north, west, z)
        x1, y1 = tile_xy(south, east, z)
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                yield (z, x, y)


def gpx(route):
    pts = "".join('<trkpt lat="%.6f" lon="%.6f"/>' % (p[1], p[0]) for p in route["line"])
    wps = "".join('<wpt lat="%.6f" lon="%.6f"><name>%s</name></wpt>' % (s[1], s[0], escape(str(s[2] if len(s) > 2 and s[2] else "Stop %d" % (i + 1)))) for i, s in enumerate(route["stops"]))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="MeshFu" xmlns="http://www.topografix.com/GPX/1/1">%s<trk><name>%s</name><trkseg>%s</trkseg></trk></gpx>\n'
            % (wps, escape(route["name"]), pts))


def kml(route):
    coords = " ".join("%.6f,%.6f,0" % (p[0], p[1]) for p in route["line"])
    marks = "".join("<Placemark><name>%s</name><Point><coordinates>%.6f,%.6f,0</coordinates></Point></Placemark>"
                    % (escape(str(s[2] if len(s) > 2 and s[2] else "Stop %d" % (i + 1))), s[0], s[1]) for i, s in enumerate(route["stops"]))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>%s</name>%s<Placemark><name>%s</name>'
            '<LineString><tessellate>1</tessellate><coordinates>%s</coordinates></LineString></Placemark></Document></kml>\n' % (escape(route["name"]), marks, escape(route["name"]), coords))


def tak_package(name, files, out=None):
    """A TAK data package (a zip with a manifest) holding the given {name in package: bytes or path}: its bytes, or
    written to the file `out` (an MBTiles export can be a gigabyte: not held in memory)."""
    buf = out or io.BytesIO()
    uid = str(uuid.uuid4())
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        contents = "".join('<Content ignore="false" zipEntry="%s"/>' % escape(n) for n in files)
        z.writestr("MANIFEST/manifest.xml", '<MissionPackageManifest version="2"><Configuration><Parameter name="uid" value="%s"/><Parameter name="name" value="%s"/>'
                   '</Configuration><Contents>%s</Contents></MissionPackageManifest>' % (uid, escape(name), contents))
        for n, src in files.items():
            if isinstance(src, (bytes, bytearray)):
                z.writestr(n, src)
            else:
                z.write(src, n)
    return out if out else buf.getvalue()


class Maps:
    def __init__(self, cfg, store, fetch=_fetch):
        self.cfg, self.store, self._fetch = cfg, store, fetch
        self.jobs = {}                           # tile exports under way: id -> {state, done, total, file, error}
        self.sheet_jobs = {}                     # sheets made here: "b..." -> {state, step, done, total, file, result, error}
        self.layer_choices = lambda: {"bases": [], "overlays": []}       # MeshFu's map layers (set by the plugin)
        self.contour_choice = lambda: None       # the Contour lines plugin, when it is on: {"states", "credit"} (set by the plugin)
        self.contour_lines = None                # its "lines" service (set by the plugin)

    def about(self):
        return {"router": bool(getattr(self.cfg, "has_router", None) if hasattr(self.cfg, "has_router") else self.cfg.router), "printer": bool(self.cfg.printer), "builtin": True, "papers": [list(p) for p in PAPERS], "tiles": bool(self.cfg.tiles), "paper": "devices:print" in " ".join(CTX.granted()),
                "profiles": [list(p) for p in PROFILES], "profile_groups": [[g, list(ids)] for g, ids in PROFILE_GROUPS], "scales": list(SCALES), "bases": [list(b) for b in BASES], "overlays": [list(o) for o in OVERLAYS], "max_tiles": MAX_TILES}

    async def _get(self, url, data=None, timeout=30):
        try:
            return await asyncio.get_running_loop().run_in_executor(None, self._fetch, url, data, timeout)
        except Exception as e:
            raise MapsError(str(e)[:160] or e.__class__.__name__)

    # ---- routes
    async def plan(self, stops, profile="trekking", alt=0, nogos=None):
        """A path through the stops. `alt` 1 to 3 asks for another way; `nogos` are circles to keep out of: [[lon, lat, meters], ...]."""
        if profile not in dict(PROFILES):
            raise MapsError("Unknown travel mode.")
        if not 2 <= len(stops) <= 100:
            raise MapsError("A route requires 2 to 100 stops.")
        try:
            pts = [[float(s[0]), float(s[1])] for s in stops]
            nogos = [[float(n[0]), float(n[1]), max(20.0, min(float(n[2]), 20000.0))] for n in (nogos or [])][:20]
        except (TypeError, ValueError, IndexError):
            raise MapsError("A stop or an area to avoid is not a valid position.")
        if profile == "direct":
            legs = [{"m": round(_m(a, b)), "bearing": round(_bearing(a, b))} for a, b in zip(pts, pts[1:])]
            length = sum(l["m"] for l in legs)
            turns = [{"at_m": 0, "lon": pts[0][0], "lat": pts[0][1], "kind": "start", "heading": legs[0]["bearing"]}]
            acc = 0
            for i, l in enumerate(legs[:-1]):
                acc += l["m"]
                turns.append({"at_m": acc, "lon": pts[i + 1][0], "lat": pts[i + 1][1], "kind": "Head %d°" % legs[i + 1]["bearing"], "angle": (legs[i + 1]["bearing"] - l["bearing"] + 540) % 360 - 180})
            turns.append({"at_m": length, "lon": pts[-1][0], "lat": pts[-1][1], "kind": "arrive"})
            return {"line": pts, "length_m": length, "ascend_m": 0, "descend_m": 0, "time_s": round(length / 1000 / DIRECT_KMH * 3600), "profile": [], "turns": turns, "legs": legs,
                    "surfaces": {"paved": 0, "unpaved": 0, "unknown": length}, "ways": [], "direct": True}
        if not self.cfg.router:
            raise MapsError("No routing server is set up: add one in Settings, Server (MESHFU_ROUTER). The direct, off-road mode works without one.")
        lonlats = "|".join("%.6f,%.6f" % (p[0], p[1]) for p in pts)
        url = "%s/brouter?lonlats=%s&profile=%s&alternativeidx=%d&format=geojson" % (self.cfg.router, urllib.parse.quote(lonlats, safe=",|"), profile, max(0, min(int(alt or 0), 3)))
        if nogos:
            url += "&nogos=" + urllib.parse.quote("|".join("%.6f,%.6f,%d" % (n[0], n[1], n[2]) for n in nogos), safe=",|")
        return self._read_route(await self._get(url, timeout=60))

    async def plan_as_planned(self, parsed):
        """The route a planner address describes (services/planner.py parse_hash), asked of the engine exactly as the planner asks:
        any profile the engine has, the alternative chosen, every kind of area to avoid."""
        if not self.cfg.router:
            raise MapsError("No routing server is set up: add one in Settings, Server (MESHFU_ROUTER).")
        if not 2 <= len(parsed.get("stops") or []) <= 200 or not parsed.get("profile"):
            raise MapsError("The planner has no route yet: set at least a start and an end.")
        query = urllib.parse.parse_qs(parsed.get("planner") or "")
        url = "%s/brouter?format=geojson" % self.cfg.router
        for k in ("lonlats", "profile", "alternativeidx", "nogos", "polylines", "polygons", "straight"):
            v = (query.get(k) or [""])[0]
            if v:
                url += "&%s=%s" % (k, urllib.parse.quote(v.replace(";", "|"), safe=",|"))
        return self._read_route(await self._get(url, timeout=90))

    def _read_route(self, raw):
        try:
            f = json.loads(raw)["features"][0]
            num = lambda k: float(f["properties"].get(k) or 0)
            coords = f["geometry"]["coordinates"]
            line = [[c[0], c[1]] for c in coords]
            chart, up, down = elevation_of(coords)
            surfaces, ways = surfaces_of(f["properties"].get("messages"))
            return {"line": line, "length_m": num("track-length"), "ascend_m": num("filtered ascend") or round(up), "descend_m": round(down), "time_s": num("total-time"), "profile": chart,
                    "turns": turns_of(line), "surfaces": surfaces, "ways": ways, "direct": False}
        except (ValueError, KeyError, IndexError):
            raise MapsError("No route found: %s" % raw[:120].decode("utf-8", "replace").strip())

    def routes(self):
        return self.store._all("SELECT id, name, profile, length_m, ascend_m, time_s, created, updated, who, planner IS NOT NULL AND planner != '' AS editable FROM routes ORDER BY COALESCE(updated, created) DESC")

    def route(self, route_id):
        r = self.store._one("SELECT * FROM routes WHERE id=?", (route_id,))
        if r:
            r["stops"], r["line"] = json.loads(r["stops"]), json.loads(r["line"])
        return r

    def save_route(self, body, who):
        name = str(body.get("name") or "").strip()[:60]
        line, stops = body.get("line") or [], body.get("stops") or []
        if not name or len(line) < 2 or len(line) > 60000:
            raise MapsError("A route requires a name and a planned path.")
        return self.store._run("INSERT INTO routes (name, profile, stops, line, length_m, ascend_m, time_s, created, who, planner) VALUES (?,?,?,?,?,?,?,?,?,?)",
                               (name, body.get("profile"), json.dumps(stops), json.dumps(line), body.get("length_m"), body.get("ascend_m"), body.get("time_s"), time.time(), who,
                                str(body.get("planner") or "")[:20000] or None)).lastrowid

    def update_route(self, route_id, body, who):
        """A saved route changed: a new name, or a new path planned for it. The route keeps its number, so what points at it still does."""
        r = self.route(route_id)
        if not r:
            raise MapsError("That route no longer exists.")
        name = str(body.get("name") or r["name"]).strip()[:60]
        line, stops = body.get("line") or r["line"], body.get("stops") or r["stops"]
        if len(line) < 2 or len(line) > 60000:
            raise MapsError("A route requires a planned path.")
        keep = lambda k: body[k] if k in body else r.get(k)
        self.store._run("UPDATE routes SET name=?, profile=?, stops=?, line=?, length_m=?, ascend_m=?, time_s=?, planner=?, updated=?, who=? WHERE id=?",
                        (name, keep("profile"), json.dumps(stops), json.dumps(line), keep("length_m"), keep("ascend_m"), keep("time_s"),
                         (str(body["planner"])[:20000] or None) if "planner" in body else r.get("planner"), time.time(), who, route_id))
        return self.route(route_id)

    def delete_route(self, route_id):
        self.store._run("DELETE FROM routes WHERE id=?", (route_id,))

    # ---- paper
    def _print_spec(self, body):
        scale = int(body.get("scale") or 24000)
        if scale not in SCALES:
            raise MapsError("The scale must be 1:24,000, 1:50,000 or 1:100,000.")
        return {"scale": scale, "base": body.get("base") if body.get("base") in dict(BASES) else "topo",
                "overlays": [o for o in body.get("overlays") or [] if o in dict(OVERLAYS)], "title": str(body.get("title") or "")[:60]}

    async def _printer(self, path, body=None):
        if not self.cfg.printer:
            raise MapsError("No print service is set up: add one in Settings, Server (MESHFU_PRINTER).")
        raw = await self._get(self.cfg.printer + path, json.dumps(body).encode() if body is not None else None, timeout=60)
        out = json.loads(raw)
        if isinstance(out, dict) and out.get("error"):
            raise MapsError(out["error"])
        return out

    async def print_place(self, body):
        spec = dict(self._print_spec(body), lat=float(body["lat"]), lon=float(body["lon"]), orient="landscape" if body.get("orient") == "landscape" else "portrait")
        return await self._printer("/api/print", spec)

    async def print_route(self, route, body):
        spec = dict(self._print_spec(body), line=route["line"], stops=[[s[0], s[1], str(s[2] if len(s) > 2 and s[2] else "")] for s in route["stops"]],
                    units="km" if body.get("units") == "km" else "mi", title=str(body.get("title") or route["name"])[:60])
        return await self._printer("/api/route-print", spec)

    async def print_job(self, job_id):
        if job_id in self.sheet_jobs:                 # made here
            return self.sheet_jobs[job_id]
        if not re.fullmatch(r"[0-9]{1,30}", job_id):
            raise MapsError("Job not found.")
        return await self._printer("/api/job/" + job_id)

    # ---- sheets made here (sheets.py): no print service, any platform
    def _sheet_spec(self, body):
        scale = int(body.get("scale") or 24000)
        if scale not in SCALES:
            raise MapsError("The scale must be 1:24,000, 1:50,000 or 1:100,000.")
        choices = self.layer_choices()
        bases = {b["id"]: b for b in choices["bases"]}
        if not bases:
            raise MapsError("There is no base map to print on. Add one under Map layers first.")
        base = bases.get(str(body.get("base") or "")) or next(iter(bases.values()))
        overs = {o["id"]: o for o in choices["overlays"]}
        chosen = [overs[o] for o in (body.get("overlays") or []) if o in overs]
        credits = [base.get("attribution") or base["name"]] + [o.get("attribution") or o["name"] for o in chosen]
        contours = None
        if body.get("contours"):
            about = self.contour_choice()
            if not about or not self.contour_lines:
                raise MapsError("Contour lines can't be printed: the Contour lines plugin is not on.")
            contours = self.contour_lines
            credits.append(about.get("credit") or "Contour lines")
        credit = "; ".join(x for x in credits if x)
        return {"scale": scale, "paper": body.get("paper") if body.get("paper") in dict(PAPERS) else "letter",
                "orient": "landscape" if body.get("orient") == "landscape" else "portrait", "units": "km" if body.get("units") == "km" else "mi",
                "base": base["id"], "overlays": [(o["id"], 0.6) for o in chosen], "attribution": credit[:300], "title": str(body.get("title") or "")[:60],
                "contours": contours}

    def start_sheets(self, body, route=None):
        """Draw the sheets in the background: the area around body's lat, lon, or every sheet a route crosses. The
        PDF goes with the other printed maps, so Open PDF and printing on paper work as for the print service."""
        spec = self._sheet_spec(body)
        if route:
            line = [[p[0], p[1]] for p in route.get("line") or []]
            centres = SH.route_sheets(line, spec["paper"], spec["orient"], spec["scale"])
            stops, title = route.get("stops") or [], spec["title"] or route.get("name") or "Route"
        else:
            centres, line, stops, title = [(float(body["lat"]), float(body["lon"]))], None, None, spec["title"] or "Map"
        safe = re.sub(r"[^A-Za-z0-9 _()-]", "", title).strip()[:60] or "map"
        jid = "b" + uuid.uuid4().hex[:12]
        job = {"state": "working", "step": "Drawing", "done": 0, "total": len(centres), "file": "%s %s.pdf" % (time.strftime("%Y-%m-%d %H%M%S"), safe), "result": {}, "error": "", "log": []}
        self.sheet_jobs[jid] = job
        loop = asyncio.get_running_loop()

        def tile(layer, z, x, y):                    # through MeshFu's store of tiles (maps:use)
            try:
                data, _kind = asyncio.run_coroutine_threadsafe(CTX.layer_tile(layer, z, x, y), loop).result(60)
                return data
            except Exception:
                return None

        def pages():                                 # one sheet at a time, each written to the PDF before the next is drawn
            for i, c in enumerate(centres):
                job.update(step="Drawing sheet %d of %d" % (i + 1, len(centres)) if len(centres) > 1 else "Drawing", done=i)
                yield SH.render(c, spec["scale"], tile, spec["base"], spec["overlays"], spec["paper"], spec["orient"], title, spec["units"],
                                spec["attribution"], line, stops, i + 1, len(centres), contours=spec["contours"])

        def run():
            os.makedirs(self.cfg.export_dir, mode=0o700, exist_ok=True)
            path = os.path.join(self.cfg.export_dir, job["file"])
            part = path + ".part"                    # not listed (NAME_OK) until it is whole
            try:
                SH.pdf(pages(), part)
                os.replace(part, path)
                job.update(state="done", done=len(centres), result={"pages": len(centres)})
            except SH.SheetError as e:
                job.update(state="failed", error=str(e), log=[str(e)])
            except Exception as e:                   # a damaged tile, a full disk: said, not hidden
                job.update(state="failed", error=str(e)[:200] or e.__class__.__name__, log=[str(e)[:200]])
            finally:
                if os.path.exists(part):
                    os.remove(part)
        threading.Thread(target=run, daemon=True).start()
        return {"job": jid, "engine": "builtin", "sheets": len(centres)}

    async def print_file(self, name):
        """The finished PDF, fetched from the print worker and kept here."""
        if not NAME_OK.match(name) or not name.endswith(".pdf"):
            raise MapsError("File not found.")
        path = os.path.join(self.cfg.export_dir, name)
        if not os.path.isfile(path):
            os.makedirs(self.cfg.export_dir, mode=0o700, exist_ok=True)
            data = await self._get(self.cfg.printer + "/maps/" + urllib.parse.quote(name), timeout=120)
            if not data.startswith(b"%PDF"):
                raise MapsError("The print service did not return a PDF.")
            with open(path, "wb") as f:
                f.write(data)
        return path

    async def paper_printers(self):
        try:
            return await asyncio.to_thread(CTX.printers)
        except Exception:
            return []                                # devices:print not allowed, or no printing system

    async def to_paper(self, name, printer, copies=1):
        path = await self.print_file(name)
        try:
            return await asyncio.to_thread(CTX.print_file, path, printer, copies)
        except Exception as e:
            raise MapsError("The printer rejected the job: %s" % str(e)[:160])

    # ---- map segments
    def start_export(self, body):
        if not self.cfg.tiles:
            raise MapsError("No map tile source is set up: add one in Settings, Server (MESHFU_TILES).")
        try:
            b = [float(v) for v in body["bounds"]]
            z0, z1 = int(body["minzoom"]), int(body["maxzoom"])
        except (KeyError, TypeError, ValueError):
            raise MapsError("Provide bounds [west, south, east, north] and a zoom range.")
        if not (-180 <= b[0] < b[2] <= 180 and -85.06 <= b[1] < b[3] <= 85.06 and 0 <= z0 <= z1 <= 19):
            raise MapsError("The bounds or zoom levels are out of range.")
        total = tiles_count(b, z0, z1, MAX_TILES)                 # counted, not listed: a big area at a deep zoom would fill the memory
        if total > MAX_TILES:
            raise MapsError("That is more than %s tiles. Choose less detail or a smaller area." % "{:,}".format(MAX_TILES))
        name = re.sub(r"[^A-Za-z0-9 _()-]", "", str(body.get("name") or "map export")).strip()[:60] or "map export"
        jid = uuid.uuid4().hex[:12]
        self.jobs[jid] = {"state": "working", "done": 0, "total": total, "file": "%s %s z%d-%d.mbtiles" % (time.strftime("%Y-%m-%d %H%M%S"), name, z0, z1), "error": ""}
        asyncio.get_running_loop().create_task(self._export(jid, name, b, z0, z1, total))
        return dict(self.jobs[jid], id=jid)

    async def _export(self, jid, name, bounds, z0, z1, total):
        job = self.jobs[jid]
        os.makedirs(self.cfg.export_dir, mode=0o700, exist_ok=True)
        final = os.path.join(self.cfg.export_dir, job["file"])
        path = final + ".part"                       # written under another name: not listed, fetched or deleted half-made
        if os.path.exists(path):
            os.remove(path)
        db = sqlite3.connect(path)
        try:
            db.executescript("CREATE TABLE metadata (name TEXT, value TEXT); CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB);"
                             "CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row);")
            fmt = "png"
            for k, v in (("name", name), ("format", fmt), ("type", "baselayer"), ("version", "1"), ("minzoom", z0), ("maxzoom", z1),
                         ("bounds", ",".join("%.6f" % x for x in bounds)), ("attribution", self.cfg.tiles_attribution), ("description", "Exported by MeshFu")):
                db.execute("INSERT INTO metadata VALUES (?,?)", (k, str(v)))
            missing = 0
            for z, x, y in tiles_for(bounds, z0, z1):
                try:
                    try:
                        data, kind = await CTX.tile(z, x, y)                 # this server's own map (maps:use)
                    except Exception as e:
                        raise MapsError(str(e))
                    if fmt == "png" and kind and "jpeg" in kind:
                        db.execute("UPDATE metadata SET value='jpg' WHERE name='format'")
                        fmt = "jpg"
                    db.execute("INSERT OR REPLACE INTO tiles VALUES (?,?,?,?)", (z, x, (2 ** z - 1) - y, data))       # MBTiles counts rows from the south
                except MapsError:
                    missing += 1
                job["done"] += 1
                if job["done"] % 200 == 0:
                    db.commit()
            db.commit()
            if missing == total:
                raise MapsError("The tile source returned no tiles.")
            db.close()
            os.replace(path, final)                  # whole now: listed from here on
            job.update(state="done", error="%d tiles were missing at the source." % missing if missing else "")
        except Exception as e:
            job.update(state="failed", error=str(e)[:200])
            db.close()
            if os.path.exists(path):
                os.remove(path)

    def exports(self):
        d = self.cfg.export_dir
        out = []
        for name in sorted(os.listdir(d), reverse=True) if os.path.isdir(d) else []:
            if NAME_OK.match(name):
                st = os.stat(os.path.join(d, name))
                out.append({"file": name, "bytes": st.st_size, "t": st.st_mtime, "kind": name.rsplit(".", 1)[1]})
        return out

    def export_path(self, name):
        path = os.path.join(self.cfg.export_dir, name or "")
        if not NAME_OK.match(name or "") or not os.path.isfile(path):
            raise MapsError("File not found.")
        return path
