"""Elevation and maps for TAK: elevation files, map sources and map files for the TAK devices connected to this
server (SifuTAK), from public data and open formats only. Uses only ctx (interface version 2).

Elevation   For an area an administrator gives (a box of at most four one-degree cells), DTED files of level 0, 1 or 2
            are written (dted.py, from the public specification MIL-PRF-89020B) from one-degree squares of land
            heights (heights.py). Where a square comes from, in this order: a file an administrator added here (.hgt,
            the public SRTM format); the square the Coverage estimate plugin already keeps offline (the same public
            set, fetched once by it), when that plugin is on and lends it ("coverage.square"); and only then,
            when the online source is enabled and allowed, a fetch from the public Terrain Tiles set. Each job records
            where every cell's heights came from, how far apart they were and how they became posts; a level finer
            than the heights support is refused unless asked for, and then marked.
Map sources A small XML file per map tells a TAK app where to fetch tiles (packs.py). MeshFu's own map layers are
            listed but get none: their tiles need a MeshFu sign-in, which a TAK app cannot give. Two maps of the U.S.
            Geological Survey, whose terms allow any use, can be enabled one by one; MeshFu itself fetches nothing for
            them, the TAK app does. (A layer of this server that is one of those two maps is listed once, as theirs.)
Map files   Offline map files MeshFu has made or holds that a TAK app opens as they are (raster MBTiles, GeoPackage
            with tiles): the exports of Plan and print and the files of this server's map layers.

Everything a device gets is a data package kept for it with ctx.tak_file (the app lists it among the server's data
packages) and can stop being shared. Nothing is fetched, made or shared until a person asks for it; nothing is
fetched while MeshFu is dark; the online source and each third-party map have their own switch, disabled at first.
"""
import asyncio, json, math, os, re, shutil, threading, time, uuid

from fastapi import Body, HTTPException, Request
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask

from . import dted as D, heights as HT, packs as P

MOST_CELLS = 4                                    # one-degree cells in one job
DOOR_MOST = 100 * 1024 * 1024                     # the largest file MeshFu's door for TAK files keeps (its own limit)
MOST_SQUARES, MOST_JOBS, MOST_HANDED, MOST_PACKS, MOST_LAYERS = 40, 30, 100, 200, 200
MOST_UPLOAD = 30 * 1024 * 1024                    # an uploaded square: 26 MB as it is, less when compressed
KEEP_FREE = 512 * 1024 ** 2                       # nothing is written when the disk would have less than this left
LEVEL_WORDS = {0: "about 900 m", 1: "about 90 m", 2: "about 30 m"}

# the one online source of land heights: the Terrain Tiles set on AWS Open Data, its one-degree squares ("skadi")
ELEVATION = {"id": "terrain-tiles", "name": "Terrain Tiles (AWS Open Data)", "host": "s3.amazonaws.com",
             "url": "https://s3.amazonaws.com/elevation-tiles-prod/skadi/%s/%s.hgt.gz",
             "terms": "https://registry.opendata.aws/terrain-tiles/", "credits": "https://github.com/tilezen/joerd/blob/master/docs/attribution.md"}
# the credit its terms ask for (docs/attribution.md of tilezen/joerd, "Required attribution"), put in every package made from it
TERRAIN_CREDIT = """* ArcticDEM terrain data DEM(s) were created from DigitalGlobe, Inc., imagery and
  funded under National Science Foundation awards 1043681, 1559691, and 1542736;
* Australia terrain data (c) Commonwealth of Australia (Geoscience Australia) 2017;
* Austria terrain data (c) offene Daten Oesterreichs - Digitales Gelaendemodell (DGM) Oesterreich;
* Canada terrain data contains information licensed under the Open Government Licence - Canada;
* Europe terrain data produced using Copernicus data and information funded by the European Union - EU-DEM layers;
* Global ETOPO1 terrain data U.S. National Oceanic and Atmospheric Administration
* Mexico terrain data source: INEGI, Continental relief, 2016;
* New Zealand terrain data Copyright 2011 Crown copyright (c) Land Information New Zealand and the New Zealand
  Government (All rights reserved);
* Norway terrain data (c) Kartverket;
* United Kingdom terrain data (c) Environment Agency copyright and/or database right 2015. All rights reserved;
* United States 3DEP (formerly NED) and global GMTED2010 and SRTM terrain data courtesy of the U.S. Geological Survey."""

# third parties' tile servers whose terms plainly allow use from any application: each has its own switch
USGS_TERMS = "https://www.usgs.gov/faqs/what-are-terms-uselicensing-map-services-and-data-national-map"
USGS_CREDIT = "Map services and data available from U.S. Geological Survey, National Geospatial Program."
THIRD = [
    {"key": "usgs-topo", "name": "USGS Topo (United States)", "host": "basemap.nationalmap.gov", "minzoom": 0, "maxzoom": 16, "tile_type": "png",
     "url": "https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{z}/{y}/{x}", "terms": USGS_TERMS, "credit": USGS_CREDIT},
    {"key": "usgs-imagery", "name": "USGS Imagery (United States)", "host": "basemap.nationalmap.gov", "minzoom": 0, "maxzoom": 16, "tile_type": "jpg",
     "url": "https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}", "terms": USGS_TERMS, "credit": USGS_CREDIT},
]
RASTER_LAYERS = ("xyz", "wms", "mbtiles", "pmtiles", "geotiff", "gpkg-tiles")     # the kinds of MeshFu map layer that hand out tiles
JOB_ID = re.compile(r"^[0-9a-f]{12}$")
HASH = re.compile(r"^[0-9a-f]{64}$")
SQUARE_IN_NAME = re.compile(r"([NSns]\d{2}[EWew]\d{3})")


class TerrainError(Exception):
    def __init__(self, text, status=400):
        super().__init__(text)
        self.status = status


def grants(ctx):
    """The plugin's grants as text, read from ctx.granted() alone (asking never raises, and no refusal is logged)."""
    try:
        return [str(g) for g in ctx.granted()]
    except Exception:
        return []


def granted(have, want, target=None):
    """Whether one of those grants is for a scope (maps:use, internet:fetch...); with target, for that host or folder
    (a grant that names none covers all)."""
    for g in have:
        area, _, at = g.split("?", 1)[0].partition("@")
        if area == want and (target is None or at in ("", "all") or target in [t.strip() for t in at.split(",")]):
            return True
    return False


EDGE_WORDS = {"south": "The south edge is a number from %d to %d.", "north": "The north edge is a number from %d to %d.",
              "west": "The west edge is a number from %d to %d.", "east": "The east edge is a number from %d to %d."}


def number(value, lo, hi, edge):
    """One edge of an area (edge: south, north, west or east) as a number from lo to hi, or TerrainError in words."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not lo <= value <= hi:
        raise TerrainError(EDGE_WORDS[edge] % (lo, hi))
    return float(value)


def cells_of(box):
    """The one-degree cells a box touches, as (lat, lon) of their south-west corners, south to north and west to east.
    box: {"south", "west", "north", "east"} in degrees."""
    if not isinstance(box, dict):
        raise TerrainError("Give the area as a box: south, west, north and east, in degrees.")
    s, n = number(box.get("south"), -90, 90, "south"), number(box.get("north"), -90, 90, "north")
    w, e = number(box.get("west"), -180, 180, "west"), number(box.get("east"), -180, 180, "east")
    if not s < n or not w < e:
        raise TerrainError("North must be above south, and east must be right of west.")
    lats = range(int(math.floor(s)), int(math.ceil(n)))
    lons = range(int(math.floor(w)), int(math.ceil(e)))
    count = len(lats) * len(lons)
    if count > MOST_CELLS:
        raise TerrainError("That area covers %d one-degree cells. One job makes at most %d: choose a smaller area." % (count, MOST_CELLS))
    return [(la, lo) for la in lats for lo in lons], [s, w, n, e]


def arcsec(v):
    v = float(v)
    return "%d" % v if v == int(v) else "%.1f" % v


class Terrain:
    def __init__(self, ctx):
        self.ctx = ctx
        self._mu = threading.RLock()                 # the database connection is used from routes' threads and the job's
        self._work = threading.Lock()                # one job at a time
        self.running, self.stopping, self._thread = "", False, None
        self._about = {}                             # what was found out about a map file, by (path, size, time)
        self.squares_dir = os.path.join(ctx.data_dir, "squares")
        self.packages_dir = os.path.join(ctx.data_dir, "packages")
        self.work_dir = os.path.join(ctx.data_dir, "work")
        for d in (self.squares_dir, self.packages_dir):
            os.makedirs(d, mode=0o700, exist_ok=True)
        shutil.rmtree(self.work_dir, ignore_errors=True)         # what a job that never finished left behind
        with self._mu:
            db = ctx.db()
            db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS squares (name TEXT PRIMARY KEY, side INTEGER, source TEXT, note TEXT, t REAL, bytes INTEGER, by TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, t REAL, body TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS handed (hash TEXT PRIMARY KEY, kind TEXT, ref TEXT, name TEXT, size INTEGER, t REAL, by TEXT)")
        for j in self.jobs():                        # a job cut short by a restart says so
            if j["state"] in ("waiting", "working"):
                self._save_job(dict(j, state="failed", error="stopped", step=""))

    # ---- settings: every online source has its own switch, disabled at first
    def conf(self):
        with self._mu:
            row = self.ctx.db().execute("SELECT value FROM kv WHERE key='conf'").fetchone()
        try:
            saved = json.loads(row[0]) if row else {}
        except ValueError:
            saved = {}
        saved = saved if isinstance(saved, dict) else {}
        maps = saved.get("maps") if isinstance(saved.get("maps"), dict) else {}
        return {"fetch_elevation": saved.get("fetch_elevation") is True, "maps": {t["key"]: maps.get(t["key"]) is True for t in THIRD}}

    def set_conf(self, body):
        """Change settings: {"fetch_elevation": true or false, "maps": {"usgs-topo": true or false, ...}}. What is left
        out stays; nothing is saved when any of it is refused."""
        if not isinstance(body, dict):
            raise TerrainError("Settings are sent as names and values.")
        c = self.conf()
        unknown = sorted(str(k)[:40] for k in body if k not in ("fetch_elevation", "maps"))
        if unknown:
            raise TerrainError("Unknown setting: %s." % ", ".join(unknown[:5]))
        if "fetch_elevation" in body:
            if not isinstance(body["fetch_elevation"], bool):
                raise TerrainError("Fetching elevation must be true or false.")
            c["fetch_elevation"] = body["fetch_elevation"]
        if "maps" in body:
            maps = body["maps"]
            if not isinstance(maps, dict) or any(k not in c["maps"] or not isinstance(v, bool) for k, v in maps.items()):
                raise TerrainError("Each map source is given by its name from the list, set to true or false.")
            c["maps"].update(maps)
        with self._mu:
            self.ctx.db().execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))
        return c

    # ---- the squares of land heights kept here
    def squares(self):
        with self._mu:
            rows = [dict(r) for r in self.ctx.db().execute("SELECT name, side, source, note, t, bytes, by FROM squares ORDER BY name")]
        out = []
        for r in rows:
            at = HT.parse_name(r["name"])
            if at and os.path.isfile(HT.store_path(self.squares_dir, r["name"])):
                out.append(dict(r, lat=at[0], lon=at[1], title=D.title(*at), arcsec=HT.SIDES.get(r["side"], 0)))
        return out

    def _room(self, need):
        if shutil.disk_usage(self.ctx.data_dir).free - need < KEEP_FREE:
            raise TerrainError("There is not enough free disk space on this server.", 507)

    def add_square(self, name, data, by="", source="upload"):
        """Keep one square of land heights. name: the file's name, which must hold the square's name (N44W073.hgt,
        N44W073.hgt.gz, N44W073.SRTMGL1.hgt.zip); data: the file's bytes."""
        base = os.path.basename(str(name or "").replace("\\", "/"))[:120]
        m = SQUARE_IN_NAME.match(base)
        at = HT.parse_name(m.group(1).upper()) if m else None
        if not at:
            raise TerrainError("Name the file after its cell, as its source does: N44W073.hgt for the cell from 44 to 45 north and 73 to 72 west.")
        square = HT.square_name(*at)
        try:
            raw = HT.unpack(data)
        except HT.HeightsError as e:
            raise TerrainError(str(e))
        side = HT.side_of(len(raw))
        with self._mu:
            have = {r[0] for r in self.ctx.db().execute("SELECT name FROM squares")}
        if square not in have and len(have) >= MOST_SQUARES:
            raise TerrainError("%d elevation files are kept here already. Remove one first." % MOST_SQUARES)
        self._room(len(raw))
        path = HT.store_path(self.squares_dir, square)
        with open(path + ".part", "wb") as fh:
            fh.write(raw)
        os.replace(path + ".part", path)
        row = (square, side, source, base if source == "upload" else "", time.time(), len(raw), str(by or "")[:60])
        with self._mu:
            self.ctx.db().execute("INSERT OR REPLACE INTO squares (name, side, source, note, t, bytes, by) VALUES (?,?,?,?,?,?,?)", row)
        return {"name": square, "side": side, "arcsec": HT.SIDES[side], "source": source}

    def remove_square(self, name):
        if not HT.parse_name(name):
            raise TerrainError("There is no such elevation file here.", 404)
        with self._mu:
            gone = self.ctx.db().execute("DELETE FROM squares WHERE name=?", (name,)).rowcount
        try:
            os.remove(HT.store_path(self.squares_dir, name))
        except OSError:
            pass
        if not gone:
            raise TerrainError("There is no such elevation file here.", 404)

    def can_fetch(self, have=None):
        """Why elevation cannot be fetched now, or "" when it can: its switch, the permission, and never while dark."""
        if not self.conf()["fetch_elevation"]:
            return "disabled"
        if not granted(have if have is not None else grants(self.ctx), "internet:fetch", ELEVATION["host"]):
            return "not_allowed"
        return "dark" if self.ctx.dark() else ""

    def held_elsewhere(self, name):
        """The square `name` (N44W073) as the Coverage estimate plugin keeps it, lent as its bytes and put in this
        plugin's own borrowed folder (another plugin's folder is not this one's to read); its path, or None: that plugin
        is off, does not lend its squares, has not that one, or it is not a square this plugin takes. Coverage fetches
        its squares from the same public set (Terrain Tiles, "skadi"), so they are used as such, and nothing is
        fetched for them. The borrowed copy is not one of this plugin's kept squares; it is replaced when lent again."""
        import base64 as _b64, re as _re
        if not _re.fullmatch(r"[NS]\d{2}[EW]\d{3}", str(name)):
            return None
        try:
            if not self.ctx.has("coverage"):
                return None
            got = self.ctx.use("coverage.square", name=name)
        except Exception:
            return None
        if not isinstance(got, str) or not got or len(got) > (HT.MOST_RAW * 4) // 3 + 8:
            return None
        try:
            data = _b64.b64decode(got, validate=True)
        except (ValueError, TypeError):
            return None
        if HT.side_of(len(data)) is None:
            return None
        folder = os.path.join(self.ctx.data_dir, "borrowed")
        os.makedirs(folder, mode=0o700, exist_ok=True)
        path = os.path.join(folder, name + ".hgt")
        with open(path + ".part", "wb") as fh:
            fh.write(data)
        os.replace(path + ".part", path)
        return path

    def coverage_lends(self):
        """Whether the Coverage estimate plugin is on and lends the squares it keeps: it answers when asked for one."""
        try:
            if not self.ctx.has("coverage"):
                return False
            self.ctx.use("coverage.square", name="N00E000")
            return True
        except Exception:
            return False

    def fetch_square(self, lat, lon):
        """Fetch one square from the online source and keep it. Only called for a job an administrator started, and
        only while the source is enabled, allowed and MeshFu is not dark."""
        why = self.can_fetch()
        if why:
            raise TerrainError({"disabled": "Fetching elevation is disabled.", "not_allowed": "This plugin is not allowed to fetch elevation from the internet.",
                                "dark": "MeshFu is dark: nothing is fetched from the internet."}[why], 409)
        name = HT.square_name(lat, lon)
        try:
            status, _, body = self.ctx.fetch(ELEVATION["url"] % (name[:3], name), timeout=120, max_bytes=40 * 1024 * 1024)
        except Exception as e:
            raise TerrainError("The elevation for %s could not be fetched: %s" % (D.title(lat, lon), str(e)[:120] or e.__class__.__name__), 502)
        if status != 200:
            raise TerrainError("The source has no elevation for %s (it answered %s)." % (D.title(lat, lon), status), 502)
        return self.add_square(name + ".hgt.gz", body, source=ELEVATION["id"])

    # ---- jobs
    def jobs(self):
        with self._mu:
            rows = self.ctx.db().execute("SELECT body FROM jobs ORDER BY t DESC LIMIT ?", (MOST_JOBS * 2,)).fetchall()
        out = []
        for (body,) in rows:
            try:
                out.append(json.loads(body))
            except ValueError:
                continue
        return out

    def job(self, jid):
        if not JOB_ID.match(str(jid or "")):
            return None
        with self._mu:
            row = self.ctx.db().execute("SELECT body FROM jobs WHERE id=?", (jid,)).fetchone()
        try:
            return json.loads(row[0]) if row else None
        except ValueError:
            return None

    def _save_job(self, job):
        with self._mu:
            self.ctx.db().execute("INSERT OR REPLACE INTO jobs (id, t, body) VALUES (?,?,?)", (job["id"], job["t"], json.dumps(job)))

    def package_path(self, jid):
        return os.path.join(self.packages_dir, jid + ".zip")

    def start_job(self, body, by=""):
        """Start making elevation files: {"box": {"south", "west", "north", "east"}, "level": 0, 1 or 2, "name": "...",
        "allow_finer": false}. Everything is checked before anything is made or fetched; what cannot be made is
        refused here, with the reason."""
        if not isinstance(body, dict):
            raise TerrainError("Give the area and the level.")
        cells, box = cells_of(body.get("box"))
        level = body.get("level")
        if isinstance(level, bool) or level not in (0, 1, 2):
            raise TerrainError("Choose DTED level 0, 1 or 2.")
        finer_ok = body.get("allow_finer", False)
        if not isinstance(finer_ok, bool):
            raise TerrainError("Allowing a finer level than the data is true or false.")
        if any(not -90 <= la <= 89 or not -180 <= lo <= 179 for la, lo in cells):
            raise TerrainError("That area is outside the map.")
        name = body.get("name", "")
        if not isinstance(name, str) or len(name) > 200:
            raise TerrainError("The name must be at most 200 characters.")
        name = P.file_stem(name) if name.strip() else "Elevation %s%s" % (D.title(*cells[0]), " and %d more" % (len(cells) - 1) if len(cells) > 1 else "")
        if self.running:
            raise TerrainError("Another job is still running. Wait for it to finish.", 409)
        if len(self.jobs()) >= MOST_JOBS:
            raise TerrainError("%d jobs are kept here already. Remove one first." % MOST_JOBS)
        kept = {s["name"]: s for s in self.squares()}
        for c in cells:                              # what the Coverage estimate plugin keeps offline, for the cells not kept here
            name_c = HT.square_name(*c)
            other = None if name_c in kept else self.held_elsewhere(name_c)
            if other:
                kept[name_c] = {"name": name_c, "arcsec": HT.SIDES[HT.side_of(os.path.getsize(other))], "source": "coverage"}
        why = self.can_fetch()
        missing = [c for c in cells if HT.square_name(*c) not in kept]
        if missing and why:
            words = {"disabled": "Add its file under Elevation kept on this server, or enable fetching it from the internet.",
                     "not_allowed": "Add its file under Elevation kept on this server, or allow this plugin to fetch it (Permissions).",
                     "dark": "MeshFu is dark, so nothing is fetched. Add its file under Elevation kept on this server."}[why]
            raise TerrainError("No elevation is kept here for %s. %s" % (", ".join(D.title(*c) for c in missing), words), 409)
        for c in cells:                              # a finer level than the squares already here support: said before anything is made
            s = kept.get(HT.square_name(*c))
            if s and D.LAT_STEP[level] < s["arcsec"] and not finer_ok:
                raise TerrainError("The elevation kept here for %s has a height every %d arc seconds, and level %d needs one every %d. Choose a coarser level, "
                                   "or allow a finer level than the data: the file is then marked as such." % (D.title(*c), s["arcsec"], level, D.LAT_STEP[level]), 409)
        self._room(sum(D.size(level, la) for la, _ in cells) * 2 + len(missing) * HT.MOST_RAW)
        job = {"id": uuid.uuid4().hex[:12], "uid": str(uuid.uuid4()), "name": name, "level": level, "box": box, "allow_finer": finer_ok, "t": time.time(), "done_t": 0,
               "state": "waiting", "step": "", "error": "", "bytes": 0, "by": str(by or "")[:60],
               "cells": [{"lat": la, "lon": lo, "title": D.title(la, lo), "state": "waiting", "why": ""} for la, lo in cells]}
        if not self._work.acquire(blocking=False):
            raise TerrainError("Another job is still running. Wait for it to finish.", 409)
        self.running = job["id"]
        self._save_job(job)
        self._thread = threading.Thread(target=self._run, args=(job,), name="tak-terrain-job", daemon=True)
        self._thread.start()
        return job

    def _run(self, job):
        folder = os.path.join(self.work_dir, job["id"])
        try:
            job["state"] = "working"
            files, credits = {}, set()
            for cell in job["cells"]:
                if self.stopping:
                    raise TerrainError("stopped")
                job["step"] = cell["title"]
                self._save_job(job)
                try:
                    cell.update(self._make_cell(job, cell, folder))
                    cell["state"] = "made"
                    files[cell["file"]] = os.path.join(folder, cell["file"])
                    credits.add(cell["source"])
                except TerrainError as e:
                    cell.update(state="failed", why=str(e)[:300])
                except Exception as e:
                    self.ctx.log.exception("the elevation of %s could not be made", cell["title"])
                    cell.update(state="failed", why=str(e)[:200] or e.__class__.__name__)
            if not files:
                raise TerrainError(job["cells"][0]["why"] or "No cell could be made.")
            job["step"] = "package"
            self._save_job(job)
            job["bytes"] = P.package(self.package_path(job["id"]), "meshfu-terrain-" + job["uid"], job["name"], files, {"DTED/about.txt": self.about_text(job, credits).encode("utf-8")})
            job.update(state="done", step="", done_t=time.time(), error="some" if any(c["state"] != "made" for c in job["cells"]) else "")
        except Exception as e:
            job.update(state="failed", step="", done_t=time.time(), error=str(e)[:300] or e.__class__.__name__)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
            try:
                self._save_job(job)
            finally:
                self.running = ""
                self._work.release()

    def _make_cell(self, job, cell, folder):
        """Write one cell's DTED file from its square; what it was made from is returned, to be kept with the job."""
        lat, lon, level = cell["lat"], cell["lon"], job["level"]
        name = HT.square_name(lat, lon)
        kept = {s["name"]: s for s in self.squares()}
        path = HT.store_path(self.squares_dir, name)
        if name in kept:
            source = kept[name]["source"]
        else:
            other = self.held_elsewhere(name)        # kept offline by the Coverage estimate plugin: nothing is fetched
            if other:
                path, source = other, "coverage"
            else:
                self.fetch_square(lat, lon)          # refuses when its switch is disabled, it is not allowed, or MeshFu is dark
                kept = {s["name"]: s for s in self.squares()}
                source = kept[name]["source"]
        grid, side = HT.load(path)
        lat_step, lon_step, n_lat, n_lon = D.shape(level, lat)
        plan = HT.plan(side, lat_step, lon_step)
        if plan["finer"] and not job["allow_finer"]:
            raise TerrainError("Its elevation has a height every %s arc seconds: too coarse for level %d." % (arcsec(plan["source_arcsec"]), level))
        nearest = plan["method"] == "interpolate" and HT.has_unknown(grid)
        method = "nearest" if nearest else plan["method"]
        public = source in (ELEVATION["id"], "coverage")   # Terrain Tiles, fetched here or by the Coverage estimate plugin
        source_words = ("Terrain Tiles (AWS Open Data), square %s" % name if source == ELEVATION["id"]
                        else "Terrain Tiles (AWS Open Data), square %s, as the Coverage estimate plugin keeps it" % name if source == "coverage"
                        else "file %s added on this server" % (kept[name]["note"] or name + ".hgt"))
        comment = "NOT AN OFFICIAL PRODUCT. MADE BY MESHFU FROM PUBLIC DATA: %s, %s ARC SECOND SPACING." % (
            "TERRAIN TILES (AWS OPEN DATA)" if public else "AN HGT FILE", arcsec(plan["source_arcsec"]))
        if plan["finer"]:
            comment += " FINER THAN ITS DATA: NO DETAIL WAS ADDED."
        rel = D.path(lat, lon, level)
        out = os.path.join(folder, rel)
        os.makedirs(os.path.dirname(out), mode=0o700, exist_ok=True)

        def lines():
            for j, column in enumerate(HT.columns(grid, side, lat_step, lon_step, nearest=nearest)):
                if j % 200 == 0:
                    if self.stopping:
                        raise TerrainError("stopped")
                    time.sleep(0)                    # give way to the rest of MeshFu
                yield column
        with open(out, "w+b") as fh:
            stats = D.write(fh, lat, lon, level, lines(), made=job["t"], system="TERR TILES" if public else "HGT FILE", comment=comment)
        return {"file": rel, "source": source, "source_text": source_words, "source_arcsec": plan["source_arcsec"], "lat_arcsec": lat_step, "lon_arcsec": lon_step,
                "method": method, "finer": bool(plan["finer"]), "beyond_survey": public and (lat >= 60 or lat < -56),
                "posts": stats["posts"], "voids": stats["voids"], "min": stats["min"], "max": stats["max"], "bytes": stats["bytes"]}

    @staticmethod
    def about_text(job, credits):
        """The note put in every elevation package: what it is, and where each cell's heights came from."""
        how = {"copy": "every height of the data is a post", "thin": "posts are heights of the data as they are, the others left out",
               "interpolate": "posts were worked out between the heights of the data, which adds no detail", "nearest": "each post is the nearest height of the data, which adds no detail"}
        out = ["Elevation files in the DTED format (MIL-PRF-89020B), level %d, made by MeshFu on %s UTC." % (job["level"], time.strftime("%Y-%m-%d %H:%M", time.gmtime(job["t"]))),
               "They are not an official product. Heights are in meters above mean sea level as the data gives them; no accuracy is claimed.", ""]
        for c in job["cells"]:
            if c["state"] != "made":
                out.append("%s: not made (%s)" % (c["title"], c["why"]))
                continue
            out.append("%s (%s): from %s; the data has a height every %s arc seconds, the file a post every %s (latitude) by %s (longitude); %s."
                       % (c["title"], c["file"], c["source_text"], arcsec(c["source_arcsec"]), c["lat_arcsec"], c["lon_arcsec"], how[c["method"]])
                       + (" THIS LEVEL IS FINER THAN ITS DATA." if c["finer"] else "") + (" 1 of %d posts is unknown." % c["posts"] if c["voids"] == 1 else " %d of %d posts are unknown." % (c["voids"], c["posts"]) if c["voids"] else ""))
        if credits & {ELEVATION["id"], "coverage"}:
            out += ["", "Terrain Tiles (%s) asks for this credit:" % ELEVATION["terms"], TERRAIN_CREDIT,
                    "", "That set has a height every arc second everywhere, but where its makers had only coarser surveys (beyond 60 degrees north and 56 degrees south, "
                    "and the sea floor, which it gives as depths below zero) the heights were filled in from those."]
        out += ["", "To put the files on a device by hand: copy the DTED folder of this zip into the TAK app's own folder (in ATAK: atak/DTED)."]
        return "\r\n".join("\r\n".join(line.splitlines()) for line in out) + "\r\n"

    def remove_job(self, jid):
        job = self.job(jid)
        if not job:
            raise TerrainError("There is no such job.", 404)
        if job["id"] == self.running:
            raise TerrainError("That job is still running.", 409)
        for h in self.handed():                      # what the devices were given of it goes with it
            if h["kind"] == "job" and h["ref"] == jid:
                self.take_back(h["hash"])
        try:
            os.remove(self.package_path(jid))
        except OSError:
            pass
        with self._mu:
            self.ctx.db().execute("DELETE FROM jobs WHERE id=?", (jid,))

    # ---- map sources
    def sources(self, have=None):
        """Every map a TAK app could be pointed at, and whether a map source is offered for it: this server's own
        raster map layers (none is, while their tiles need a MeshFu sign-in) and the third-party maps with their
        switches."""
        have = have if have is not None else grants(self.ctx)
        c = self.conf()
        out = []
        if granted(have, "maps:use"):
            try:
                layers = list(self.ctx.layers())[:MOST_LAYERS]
            except Exception:
                layers = []
            third = {t["key"] for t in THIRD}
            for l in layers:
                if not isinstance(l, dict) or l.get("vector_layers") or not (l.get("type") in RASTER_LAYERS or l.get("kind") == "tiles"):
                    continue
                if l.get("key") in third:            # a layer of this server that is one of the third-party maps: listed once, as theirs
                    continue
                lid = str(l.get("id") or "")[:80]
                out.append({"key": "layer:" + lid, "name": str(l.get("name") or lid)[:80], "kind": "own", "tiles": "/api/layers/%s/{z}/{x}/{y}" % lid,
                            "minzoom": l.get("minzoom") or 0, "maxzoom": l.get("maxzoom") or 19, "state": "sign_in", "terms": "", "credit": str(l.get("attribution") or "")[:200]})
        for t in THIRD:
            out.append({"key": t["key"], "name": t["name"], "kind": "third", "tiles": t["host"], "minzoom": t["minzoom"], "maxzoom": t["maxzoom"],
                        "state": "enabled" if c["maps"][t["key"]] else "disabled", "terms": t["terms"], "credit": t["credit"]})
        return out

    def source_xml(self, key):
        """The map source file of one enabled map: (file name, XML)."""
        t = next((t for t in THIRD if t["key"] == key), None)
        if not t:
            raise TerrainError("There is no map source of that name.", 404)
        if not self.conf()["maps"][key]:
            raise TerrainError("That map source is disabled.", 409)
        return "%s.xml" % P.file_stem(t["name"]), P.map_source(t["name"], t["url"], t["minzoom"], t["maxzoom"], t["tile_type"])

    def sources_package(self, out):
        """A data package of every enabled map source, written to the path `out`. Returns its size."""
        c = self.conf()
        chosen = [t for t in THIRD if c["maps"][t["key"]]]
        if not chosen:
            raise TerrainError("No map source is enabled.", 409)
        files, credit = {}, ["Map sources for TAK apps, made by MeshFu. Each file tells the app where to fetch a map's tiles; the app fetches them itself, from the internet.", ""]
        for t in chosen:
            name, xml = self.source_xml(t["key"])
            files["maps/" + name] = xml.encode("utf-8")
            credit.append("%s: %s (%s)" % (t["name"], t["credit"], t["terms"]))
        return P.package(out, "meshfu-terrain-maps", "Map sources from MeshFu", files, {"maps/about.txt": "\r\n".join(credit).encode("utf-8") + b"\r\n"})

    # ---- map files a TAK app opens as they are
    def _about_file(self, path, kind):
        try:
            st = os.stat(path)
        except OSError:
            return None
        key = (path, st.st_size, st.st_mtime_ns)
        if key not in self._about:
            if len(self._about) > 500:
                self._about.clear()
            self._about[key] = (P.gpkg_about if kind == "gpkg" else P.mbtiles_about)(path)
        return dict(self._about[key], bytes=st.st_size, t=st.st_mtime)

    def packs(self, have=None):
        """The offline map files found: [{"id", "name", "from", "kind", "bytes", "t", "state", "format", "zooms"}],
        and what could not be looked at: (rows, notes). state: ok, too_large, or why a TAK app cannot open it."""
        have = have if have is not None else grants(self.ctx)
        rows, notes = [], []

        def add(pid, name, origin, kind, path):
            about = self._about_file(path, kind)
            if about is None:
                return
            state = about["why"] if not about["ok"] else "too_large" if about["bytes"] + 4096 > DOOR_MOST else "ok"
            rows.append({"id": pid, "name": str(name)[:120], "from": origin, "kind": kind, "bytes": about["bytes"], "t": about["t"], "state": state,
                         "format": about["format"], "zooms": about["zooms"]})
        try:
            plan_on = bool(self.ctx.has("plan"))
        except Exception:
            plan_on = False
        if plan_on:
            try:
                for e in list(self.ctx.use("plan.exports"))[:MOST_PACKS]:
                    if isinstance(e, dict) and str(e.get("file") or "").lower().endswith(".mbtiles"):
                        add("plan:" + e["file"], e["file"], "plan", "mbtiles", self.ctx.use("plan.export_path", name=e["file"]))
            except Exception as e:
                notes.append("plan_failed")
                self.ctx.log.warning("the exports of Plan and print could not be listed: %s", e)
        else:
            notes.append("plan_off")
        if granted(have, "maps:use") and (granted(have, "files:read", "layers") or granted(have, "files:write", "layers")):
            try:
                folder = self.ctx.folder("layers")
                for l in list(self.ctx.layers())[:MOST_LAYERS]:
                    lid = str(l.get("id") or "") if isinstance(l, dict) else ""
                    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", lid):
                        continue                     # the server's own map and layers plugins draw are not files
                    for ext, kind in ((".mbtiles", "mbtiles"), (".gpkg", "gpkg")):
                        if str(l.get("type") or "").startswith(kind) and len(rows) < MOST_PACKS:
                            add("layer:" + lid, "%s%s" % (l.get("name") or lid, ext), "layer", kind, os.path.join(folder, lid + ext))
            except Exception as e:
                notes.append("layers_failed")
                self.ctx.log.warning("the map layer files could not be listed: %s", e)
        else:
            notes.append("layers_not_allowed")
        return rows[:MOST_PACKS], notes

    def _pack_path(self, pid):
        """The file of a map pack from the list, found again from its id alone: (path, name, kind)."""
        origin, _, ref = str(pid or "").partition(":")
        rows, _ = self.packs()
        row = next((r for r in rows if r["id"] == pid), None)
        if not row:
            raise TerrainError("There is no such map file.", 404)
        if row["state"] == "too_large":
            raise TerrainError("That file is larger than the %d MB MeshFu keeps for TAK devices in one file." % (DOOR_MOST // 1048576), 413)
        if row["state"] != "ok":
            raise TerrainError("A TAK app cannot open that file as a map.", 409)
        path = self.ctx.use("plan.export_path", name=ref) if origin == "plan" else os.path.join(self.ctx.folder("layers"), ref + "." + row["kind"])
        return path, row["name"], row["kind"]

    # ---- what the devices were handed
    def handed(self):
        with self._mu:
            return [dict(r) for r in self.ctx.db().execute("SELECT hash, kind, ref, name, size, t, by FROM handed ORDER BY t DESC LIMIT ?", (MOST_HANDED,))]

    def _keep(self, path, name, kind, ref, by):
        size = os.path.getsize(path)
        if size > DOOR_MOST:
            raise TerrainError("That file is %d MB. MeshFu keeps at most %d MB for TAK devices in one file." % (math.ceil(size / 1048576), DOOR_MOST // 1048576), 413)
        if len(self.handed()) >= MOST_HANDED:
            raise TerrainError("%d files are shared already. Stop sharing one first." % MOST_HANDED)
        try:
            row = self.ctx.tak_file(path, name=name, public=True)
        except Exception as e:
            if e.__class__.__name__ == "PermissionDenied":
                raise
            raise TerrainError("The file could not be shared: %s" % (str(e)[:160] or e.__class__.__name__), 502)
        for old in self.handed():                    # the same thing handed over before, in another state: that copy goes
            if old["kind"] == kind and old["ref"] == ref and old["hash"] != row["hash"]:
                self.take_back(old["hash"])
        with self._mu:
            self.ctx.db().execute("INSERT OR REPLACE INTO handed (hash, kind, ref, name, size, t, by) VALUES (?,?,?,?,?,?,?)",
                                  (row["hash"], kind, ref, row["name"], row["size"], time.time(), str(by or "")[:60]))
        return dict(row, kind=kind, ref=ref)

    def hand(self, kind, ref, by=""):
        """Keep something for the TAK devices: a job's package ("job", its id), the enabled map sources ("maps") or a
        map file from the list ("pack", its id). Their apps list it among the server's data packages."""
        if kind == "job":
            job = self.job(ref)
            if not job or job["state"] != "done" or not os.path.isfile(self.package_path(job["id"])):
                raise TerrainError("There is no finished job of that name.", 404)
            return self._keep(self.package_path(job["id"]), job["name"] + ".zip", "job", job["id"], by)
        if kind not in ("maps", "pack"):
            raise TerrainError("Share a job, the map sources or a map file.")
        os.makedirs(self.work_dir, mode=0o700, exist_ok=True)
        tmp = os.path.join(self.work_dir, "hand-%s.zip" % uuid.uuid4().hex[:12])
        try:
            if kind == "maps":
                self.sources_package(tmp)
                return self._keep(tmp, "Map sources from MeshFu.zip", "maps", "maps", by)
            path, name, _ = self._pack_path(ref)
            self._room(os.path.getsize(path) * 2)
            stem = P.file_stem(os.path.splitext(name)[0])
            ext = os.path.splitext(name)[1].lower()
            try:
                P.package(tmp, "meshfu-terrain-map-" + uuid.uuid5(uuid.NAMESPACE_URL, str(ref)).hex[:16], stem, {"maps/%s%s" % (stem, ext): path}, stored=True)
            except OSError as e:
                raise TerrainError("That file could not be read: %s" % (str(e)[:120] or e.__class__.__name__), 502)
            return self._keep(tmp, stem + ".zip", "pack", str(ref)[:200], by)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def take_back(self, digest):
        """Remove a file kept for the devices. True when MeshFu still kept it (it removes files itself after a while)."""
        if not HASH.match(str(digest or "")):
            raise TerrainError("There is no such file.", 404)
        with self._mu:
            known = self.ctx.db().execute("SELECT 1 FROM handed WHERE hash=?", (digest,)).fetchone()
        if not known:
            raise TerrainError("There is no such file.", 404)
        was = bool(self.ctx.tak_file_drop(digest))
        with self._mu:
            self.ctx.db().execute("DELETE FROM handed WHERE hash=?", (digest,))
        return was

    # ---- what the page shows
    def view(self):
        have = grants(self.ctx)
        handed = self.handed()
        on_devices = {(h["kind"], h["ref"]): h["hash"] for h in handed}
        jobs = []
        for j in self.jobs()[:MOST_JOBS]:
            made = [c for c in j["cells"] if c["state"] == "made"]
            j["handed"] = on_devices.get(("job", j["id"]), "")
            j["too_large"] = j["bytes"] > DOOR_MOST
            j["cells_text"] = ", ".join(c["title"] for c in j["cells"])
            j["source"] = "" if not made else "mixed" if len({c["source"] for c in made}) > 1 else made[0]["source"]
            j["source_arcsec"] = max((c["source_arcsec"] for c in made), default=0)
            j["finer"] = any(c["finer"] for c in made)
            jobs.append(j)
        packs, notes = self.packs(have)
        for p in packs:
            p["handed"] = on_devices.get(("pack", p["id"]), "")
        return {"conf": self.conf(), "dark": bool(self.ctx.dark()), "running": self.running,
                "can": {"fetch": granted(have, "internet:fetch", ELEVATION["host"]), "maps": granted(have, "maps:use"), "coverage": self.coverage_lends(),
                        "files": granted(have, "files:read", "layers") or granted(have, "files:write", "layers")},
                "limits": {"cells": MOST_CELLS, "door_mb": DOOR_MOST // 1048576, "squares": MOST_SQUARES, "jobs": MOST_JOBS, "upload_mb": MOST_UPLOAD // 1048576},
                "levels": [{"level": k, "arcsec": v, "words": LEVEL_WORDS[k]} for k, v in D.LAT_STEP.items()],
                "elevation": {k: ELEVATION[k] for k in ("id", "name", "host", "terms", "credits")},
                "squares": self.squares(), "jobs": jobs, "sources": self.sources(have), "maps_handed": on_devices.get(("maps", "maps"), ""),
                "packs": packs, "pack_notes": notes, "handed": handed}

    def stop(self):
        self.stopping = True
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=5)


def setup(ctx):
    viewer, operator, admin = ctx.need("viewer"), ctx.need("operator"), ctx.need("admin")
    terrain = Terrain(ctx)
    ctx.terrain = terrain                            # for tests
    ctx.on_stop(terrain.stop)
    name_of = lambda who: (who or {}).get("name")

    def refuse(e):
        return HTTPException(e.status, str(e))

    @ctx.router.get("/api/tak-terrain")
    def view(who=viewer):
        """Everything the page shows: the settings, the elevation kept here, the jobs, the map sources, the map files
        and what is shared with the TAK devices."""
        return terrain.view()

    @ctx.router.put("/api/tak-terrain")
    def change(body: dict = Body(...), who=admin):
        """Change settings: {"fetch_elevation": true or false, "maps": {"usgs-topo": true or false, ...}}."""
        try:
            terrain.set_conf(body)
        except TerrainError as e:
            raise refuse(e)
        ctx.audit("elevation and maps for TAK: settings changed (%s)" % ", ".join(sorted(str(k) for k in body)[:6]), name_of(who))
        return terrain.view()

    @ctx.router.put("/api/tak-terrain/squares")
    async def add_square(request: Request, name: str = "", who=admin):
        """Keep one square of land heights: an .hgt file (or .hgt.gz, or a zip holding one .hgt) as the body of the
        request, ?name= its file name, which names the square (N44W073.hgt)."""
        try:
            said = int(request.headers.get("content-length") or 0)
        except ValueError:
            said = 0
        if said > MOST_UPLOAD:
            raise HTTPException(413, "That elevation file is too large (%d MB at most)." % (MOST_UPLOAD // 1048576))
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MOST_UPLOAD:
                raise HTTPException(413, "That elevation file is too large (%d MB at most)." % (MOST_UPLOAD // 1048576))
        try:
            row = await asyncio.to_thread(terrain.add_square, name, bytes(data), name_of(who))
        except TerrainError as e:
            raise refuse(e)
        ctx.audit("elevation and maps for TAK: elevation square added (%s)" % row["name"], name_of(who))
        return terrain.view()

    @ctx.router.delete("/api/tak-terrain/squares/{name}")
    def remove_square(name: str, who=admin):
        """Remove a square of land heights kept here."""
        try:
            terrain.remove_square(name)
        except TerrainError as e:
            raise refuse(e)
        return terrain.view()

    @ctx.router.post("/api/tak-terrain/jobs")
    def start(body: dict = Body(...), who=admin):
        """Make elevation files for an area: {"box": {"south", "west", "north", "east"}, "level": 0, 1 or 2, "name",
        "allow_finer"}. At most four one-degree cells. The work goes on after the answer; the list shows how far it is."""
        try:
            job = terrain.start_job(body, name_of(who))
        except TerrainError as e:
            raise refuse(e)
        ctx.audit("elevation and maps for TAK: elevation job started (%s, level %d)" % (", ".join(c["title"] for c in job["cells"]), job["level"]), name_of(who))
        return terrain.view()

    @ctx.router.delete("/api/tak-terrain/jobs/{job_id}")
    def remove_job(job_id: str, who=admin):
        """Remove a job and its package; what was shared of it with the devices stops being shared."""
        try:
            terrain.remove_job(job_id)
        except TerrainError as e:
            raise refuse(e)
        return terrain.view()

    @ctx.router.get("/api/tak-terrain/jobs/{job_id}/file")
    def job_file(job_id: str, who=viewer):
        """A finished job's package: a zip that is a TAK data package and, opened by hand, a DTED folder."""
        job = terrain.job(job_id)
        if not job or job["state"] != "done" or not os.path.isfile(terrain.package_path(job["id"])):
            raise HTTPException(404, "There is no finished job of that name.")
        return FileResponse(terrain.package_path(job["id"]), media_type="application/zip", filename=job["name"] + ".zip")

    @ctx.router.get("/api/tak-terrain/maps/file")
    def maps_file(who=viewer):
        """The enabled map sources as one data package."""
        os.makedirs(terrain.work_dir, mode=0o700, exist_ok=True)
        tmp = os.path.join(terrain.work_dir, "maps-%s.zip" % uuid.uuid4().hex[:12])
        try:
            terrain.sources_package(tmp)
        except TerrainError as e:
            raise refuse(e)
        return FileResponse(tmp, media_type="application/zip", filename="Map sources from MeshFu.zip", background=BackgroundTask(os.remove, tmp))

    @ctx.router.get("/api/tak-terrain/maps/{key}/file")
    def map_file(key: str, who=viewer):
        """One enabled map source as its XML file."""
        try:
            name, xml = terrain.source_xml(key)
        except TerrainError as e:
            raise refuse(e)
        return Response(xml, media_type="application/xml", headers={"Content-Disposition": 'attachment; filename="%s"' % name})

    @ctx.router.post("/api/tak-terrain/hand")
    def hand(body: dict = Body(...), who=operator):
        """Share something with the TAK devices: {"kind": "job", "id": a job's id}, {"kind": "maps"} or {"kind": "pack",
        "id": a map file's id from the list}."""
        kind, ref = body.get("kind"), body.get("id", "")
        if not isinstance(kind, str) or not isinstance(ref, str) or len(ref) > 300:
            raise HTTPException(400, "Share a job, the map sources or a map file.")
        try:
            row = terrain.hand(kind, ref, name_of(who))
        except TerrainError as e:
            raise refuse(e)
        ctx.audit("elevation and maps for TAK: shared with the TAK devices: %s" % row["name"], name_of(who))
        return terrain.view()

    @ctx.router.delete("/api/tak-terrain/hand/{digest}")
    def take_back(digest: str, who=operator):
        """Stop sharing a file with the TAK devices: it leaves their list of the server's data packages. What a
        device has already imported stays on that device."""
        try:
            terrain.take_back(digest)
        except TerrainError as e:
            raise refuse(e)
        ctx.audit("elevation and maps for TAK: no longer shared with the TAK devices", name_of(who))
        return terrain.view()
