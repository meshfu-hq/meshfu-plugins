"""The route planner: BRouter-Web, served by MeshFu itself, behind its sign-in.

BRouter-Web (github.com/nrenner/brouter-web, MIT) is the planner people already know: profiles for walking, cycling
and driving, areas to avoid, alternatives, elevation, GPX in and out. MeshFu does not copy it: a build of it is put
in a folder and MeshFu serves that folder at /plan/, with these parts answered by MeshFu in place of files:

  /plan/config.js      written here: the route engine, the tiles and the place search all go through MeshFu
  /plan/keys.js        written here: no keys of outside services
  /plan/route/...      passed to the BRouter engine (MESHFU_ROUTER)
  /plan/tiles/...      passed to the tile server the map tiles come from
  /plan/profiles2/...  the engine's profile files, for the profile editor
  /plan/print/...      passed to the map print worker (MESHFU_PRINTER), for the planner's own print button
  /plan/geocode/...    place search from MeshFu's own place names, in the form the page expects

Folders: <data folder>/plan/site (the build), <data folder>/plan/profiles2 (the profiles), and optionally
<data folder>/plan/layers.json: {"base": {name: address}, "overlays": {name: address}} where an address starting
with / is on the tile server. MESHFU_PLANNER_SITE and MESHFU_PLANNER_PROFILES name other folders.

While MeshFu is dark the engine and the tile server are not asked for anything.
"""
import asyncio, gzip, json, mimetypes, os, re, urllib.error, urllib.parse, urllib.request

SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ /\-]*$")
DEFAULT_PROFILES = ["trekking", "hiking-mountain", "fastbike", "shortest", "car-fast", "car-eco", "moped", "river"]
RASTER = ("xyz", "wms", "mbtiles", "pmtiles", "geotiff", "raster")
PRINTS = re.compile(r"api/(route-print|print)")              # what makes the print worker draw a map (operators only)
HASH_KEYS = ("lonlats", "profile", "alternativeidx", "nogos", "polylines", "polygons", "pois", "straight")


class PlannerError(Exception):
    def __init__(self, text, status=400):
        super().__init__(text)
        self.status = status


def parse_hash(text):
    """What a planner address says about a route: {stops: [[lon, lat], ...], profile, alt, nogos, planner}.
    `planner` is the part of the address that brings the same route back for editing."""
    parts = urllib.parse.parse_qs(str(text or "").lstrip("#").replace(";", "%3B"), keep_blank_values=False)
    get = lambda k: (parts.get(k) or [""])[0]
    stops = []
    for pair in get("lonlats").split(";"):
        try:
            lon, lat = (float(x) for x in pair.split(",")[:2])
        except ValueError:
            continue
        if abs(lat) <= 90 and abs(lon) <= 180:
            stops.append([lon, lat])
    nogos = []
    for item in get("nogos").split(";"):
        try:
            lon, lat, r = (float(x) for x in item.split(",")[:3])
            nogos.append([lon, lat, r])
        except ValueError:
            continue
    keep = "&".join("%s=%s" % (k, urllib.parse.quote(get(k), safe=",;|")) for k in HASH_KEYS if get(k))
    try:
        alt = max(0, min(3, int(get("alternativeidx") or 0)))
    except ValueError:
        alt = 0
    return {"stops": stops, "profile": re.sub(r"[^A-Za-z0-9_\-]", "", get("profile"))[:60], "alt": alt, "nogos": nogos, "planner": keep[:20000]}


class Planner:
    def __init__(self, cfg, places, layers_of=lambda: [], home=lambda: None, is_dark=lambda: False):
        self.cfg, self.places, self.layers_of, self.home, self.is_dark = cfg, places, layers_of, home, is_dark
        base = cfg.planner_base                     # the plugin's own folder (MeshFu's planner folder is taken over)
        self.site = getattr(cfg, "planner_site", "") or os.path.join(base, "site")
        self.profiles = getattr(cfg, "planner_profiles", "") or os.path.join(base, "profiles2")
        self.layers_file = os.path.join(base, "layers.json")
        self.tile = getattr(cfg, "tile", None)       # this server's map tiles, through MeshFu (maps:use)

    def about(self):
        return {"installed": os.path.isfile(os.path.join(self.site, "index.html")), "router": bool(getattr(self.cfg, "has_router", None) if hasattr(self.cfg, "has_router") else self.cfg.router), "profiles": self.profile_names()}

    def profile_names(self):
        try:
            return sorted(f[:-4] for f in os.listdir(self.profiles) if f.endswith(".brf")) or DEFAULT_PROFILES
        except OSError:
            return DEFAULT_PROFILES

    # ---- the two files written here
    def config_js(self):
        base, overlays = {}, {}
        try:
            conf = json.load(open(self.layers_file))
            fix = lambda a: ("/plan/tiles" + a) if str(a).startswith("/") else str(a)
            base = {str(k)[:80]: fix(v) for k, v in (conf.get("base") or {}).items()}
            overlays = {str(k)[:80]: fix(v) for k, v in (conf.get("overlays") or {}).items()}
        except (OSError, ValueError, AttributeError):
            pass
        for layer in self.layers_of():              # the picture layers MeshFu's own map has, under the same names
            if not layer.get("enabled") or layer.get("weather") or layer.get("vector_layers") or layer.get("type") not in RASTER:
                continue
            side = base if layer.get("role") == "base" else overlays
            side.setdefault(str(layer.get("name") or layer["id"])[:80], "/api/layers/%s/{z}/{x}/{y}" % layer["id"])
        home = self.home()
        conf = {"transit": False, "profilesUrl": "/plan/profiles2/", "privacyPolicyUrl": "", "profiles": self.profile_names(), "clearBaseLayers": bool(base),
                "initialMapLocation": [round(home["lat"], 2), round(home["lon"], 2)] if home else [20, 0], "initialMapZoom": 10 if home else 3,
                "defaultBaseLayerIndex": 0, "defaultOpacity": 0.67, "minOpacity": 0.3, "tracknameAllowedChars": "a-zA-Z0-9 \\._\\-", "trackSizeLimit": 10240,
                "routingStyles": {"trailer": {"weight": 5, "dashArray": [10, 10], "color": "#000000", "opacity": 0.67}, "track": {"weight": 5, "dashArray": [0, 0], "color": "#ff0000", "opacity": 0.67},
                                  "trackCasing": {"weight": 8, "dashArray": [0, 0], "color": "#ffffff", "opacity": 0.67}, "trackPainted": {"weight": 5, "dashArray": [10, 10], "color": "#ff0000", "opacity": 0.67}},
                "markerColors": {"start": "#2aad27", "stop": "#cb2b3e", "via": "#9c2bcb", "beeline": "#4284dd", "pois": "#ffbf00"}}
        return """(function () {
    // Written by MeshFu for each visit: every request of the planner goes through MeshFu.
    var o = window.location.origin, conf = %s, base = %s, overlays = %s, abs = function (m) { var out = {}; for (var k in m) out[k] = m[k].charAt(0) === '/' ? o + m[k] : m[k]; return out; };
    BR.conf = BR.conf || {};
    for (var k in conf) BR.conf[k] = conf[k];
    BR.conf.host = o + '/plan/route';
    BR.conf.baseLayers = abs(base);
    BR.conf.overlays = abs(overlays);
    // the search box asks an outside service; send those calls to MeshFu's own place names instead
    var outside = 'https://nominatim.openstreetmap.org/', open = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function (method, url) {
        if (typeof url === 'string' && url.indexOf(outside) === 0) arguments[1] = o + '/plan/geocode/' + url.slice(outside.length);
        return open.apply(this, arguments);
    };
})();
""" % (json.dumps(conf), json.dumps(base), json.dumps(overlays))

    @staticmethod
    def keys_js():
        return "(function () { BR.keys = { bing: '', digitalGlobe: '', thunderforest: '', strava: '', openrouteservice: '', mapillary: '' }; })();\n"

    # ---- files
    def file(self, path):
        """(bytes, content type) of one file of the build. Two files of our own additions are corrected for where they are served from."""
        path = path or "index.html"
        full = os.path.realpath(os.path.join(self.site, path))
        root = os.path.realpath(self.site)
        m = re.fullmatch(r"(dist/locales/[a-z]{2})-[A-Za-z]{2,4}\.json", path)
        if m and not os.path.isfile(full):          # "en-US" where the build has "en"
            full = os.path.realpath(os.path.join(self.site, m.group(1) + ".json"))
        if not SAFE.match(path) or ".." in path or not (full == root or full.startswith(root + os.sep)) or not os.path.isfile(full):
            raise PlannerError("Not found.", 404)
        with open(full, "rb") as fh:
            data = fh.read()
        if path == "trails-identify.js":            # our own addition asks the tile server directly; here it asks through MeshFu
            data = re.sub(rb"var tilesBase = [^;]*;", b"var tilesBase = window.location.origin + '/plan/tiles/data/';", data, count=1, flags=re.S)
        if path == "send-device.js":                # likewise the map printer, and its message names no machine
            data = re.sub(rb"var PRINT = [^;]*;", b"var PRINT = window.location.origin + '/plan/print';", data, count=1, flags=re.S)
            data = re.sub(rb"The Map printer does not answer \([^)]*\)\.", b"The map printer does not answer.", data)
        return data, mimetypes.guess_type(full)[0] or "application/octet-stream"

    def profile(self, name):
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,80}\.(brf|dat)", name or ""):
            raise PlannerError("Not found.", 404)
        try:
            with open(os.path.join(self.profiles, name), "rb") as fh:
                return fh.read()
        except OSError:
            raise PlannerError("Not found.", 404)

    # ---- passing requests on
    async def _pass(self, url, data=None, content_type=None, timeout=90):
        if self.is_dark():
            raise PlannerError("MeshFu is dark: nothing is fetched from outside.", 503)

        def job():
            req = urllib.request.Request(url, data=data, headers={"User-Agent": "MeshFu", **({"Content-Type": content_type} if content_type else {})})
            try:
                with self.cfg.routed(), urllib.request.urlopen(req, timeout=timeout) as r:
                    body = r.read(64 * 1024 ** 2)
                    if (r.headers.get("Content-Encoding") or "").lower() == "gzip" or (body[:2] == b"\x1f\x8b" and url.split("?")[0].endswith(".pbf")):
                        body = gzip.decompress(body)        # vector tiles are kept gzipped; a browser is handed them plain
                    return r.status, r.headers.get("Content-Type") or "application/octet-stream", body
            except urllib.error.HTTPError as e:
                return e.code, e.headers.get("Content-Type") or "text/plain", e.read(1024 ** 2)
            except Exception as e:                  # MeshFu's routed connection says "could not connect" as a RuntimeError, not an OSError
                raise PlannerError("The server behind the planner did not answer (%s)." % (str(e)[:80] or e.__class__.__name__), 502)
        return await asyncio.get_running_loop().run_in_executor(None, job)

    async def route(self, path, query, data=None, content_type=None):
        if not self.cfg.router:
            raise PlannerError("No routing server is set up: add one in Settings, Server (MESHFU_ROUTER).", 503)
        if not re.fullmatch(r"brouter(/[A-Za-z0-9_\-]{1,40}){0,2}", path or ""):
            raise PlannerError("Not found.", 404)
        return await self._pass("%s/%s%s" % (self.cfg.router.rstrip("/"), path, ("?" + query) if query else ""), data, content_type)

    async def tile_at(self, path, query=""):
        """A tile of this server's own map: the last three parts of the path are z/x/y (with any extension)."""
        m = re.search(r"(\d{1,2})/(\d{1,7})/(\d{1,7})(\.(png|jpg|jpeg|webp))?$", path or "")       # pictures only
        if not m or not self.cfg.tiles:
            raise PlannerError("Not found.", 404)
        try:
            data, kind = await self.tile(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except Exception:
            raise PlannerError("Not found.", 404)
        return 200, kind, data

    async def printer(self, path, data=None, content_type=None):
        """The planner's own "print this route" button, passed to the map print worker."""
        if not self.cfg.printer:
            raise PlannerError("No print service is set up: add one in Settings, Server (MESHFU_PRINTER).", 503)
        if not re.fullmatch(r"api/(route-plan|route-print|print)|api/job/[A-Za-z0-9_\-]{1,64}|maps/[A-Za-z0-9][A-Za-z0-9._ \-]{0,120}\.pdf", path or ""):
            raise PlannerError("Not found.", 404)
        return await self._pass("%s/%s" % (self.cfg.printer.rstrip("/"), urllib.parse.quote(path)), data, content_type, timeout=120)

    # ---- place search, in the form the planner's search box expects
    def geocode(self, q, limit=8):
        out = []
        for i, p in enumerate(self.places.search(q, limit=limit) if q else []):
            where = ", ".join(x for x in (p.get("name"), p.get("admin"), p.get("country")) if x)
            out.append({"place_id": i + 1, "lat": str(p["lat"]), "lon": str(p["lon"]), "display_name": where, "type": p.get("kind") or "place", "class": "place",
                        "boundingbox": [str(p["lat"] - 0.02), str(p["lat"] + 0.02), str(p["lon"] - 0.03), str(p["lon"] + 0.03)], "address": {"city": p.get("name"), "state": p.get("admin"), "country": p.get("country")}})
        return out

    def reverse(self, lat, lon):
        near = self.places.near(lat, lon) if hasattr(self.places, "near") else None
        if not near:
            return {"error": "Unable to geocode"}
        p = near if isinstance(near, dict) else near[0] if near else None
        if not p:
            return {"error": "Unable to geocode"}
        where = ", ".join(x for x in (p.get("name"), p.get("admin"), p.get("country")) if x)
        return {"place_id": 1, "lat": str(lat), "lon": str(lon), "display_name": where, "address": {"city": p.get("name"), "state": p.get("admin"), "country": p.get("country")}}
