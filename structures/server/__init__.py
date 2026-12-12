"""Places (plugin id "structures", which it began as): points on the map with a name, a kind and, where a source has
them, a phone number, an address and a website. From the USGS structures downloaded here, from place files (one per
state: government lists and OpenStreetMap), and from lists a person brings in. Offline once they are here. Uses only
ctx."""
import asyncio, json, os, re, tempfile, threading

from fastapi import Body, HTTPException, Request
from fastapi.responses import Response

from .gauges import HOSTS as GAUGE_HOSTS, Gauges
from .kinds import KINDS, LAYERS, US_STATES
from .lands import CREDIT as LANDS_CREDIT, Lands, LandsError
from . import fema
from .nsd import CREDIT, Structures, NSDError
from .places import Places, PlacesError, TEMPLATE_COLUMNS, _plain

# the MeshFu project's place files: an index, and the files beside it
INDEX_URL = "https://github.com/meshfu-hq/meshfu-plugins/releases/download/places-data/index.json"
HOSTS = ("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com")
PLAIN_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}"


def setup(ctx):
    viewer, admin = ctx.need("viewer"), ctx.need("admin")
    st = Structures(ctx)
    pl = Places(ctx, st.db_path, st.lock)
    gauges = Gauges(ctx, lambda host: has("internet:fetch@" + host))
    lands = Lands(ctx)
    ctx.structures, ctx.places_store, ctx.lands = st, pl, lands      # for tests
    job = {"file": "", "step": "", "done": 0, "total": 0, "error": ""}
    starting = threading.Lock()
    # FEMA's shelter list fetched again, only when an administrator presses the button (never by itself, never dark)
    fema_job = {"step": "", "done": 0, "total": 0, "error": "", "area": "", "got": {}}
    ctx.fema_get = None                                   # tests put a stand-in for FEMA's service here

    def layers():
        """The map layers, with the sources of what is here as their attribution (offered again when that changes).
        Every layer is off on the map until someone ticks it. The gauges' layer fetches their latest readings."""
        credit = "; ".join(pl.credits()) or "Places: nothing here yet"
        for lid, (name, color) in LAYERS.items():
            if lid == "gauges":
                ctx.overlay(lid, name, "live", shapes=lambda view, c=color: gauges.layer(pl.gauge_rows(view), view, c), color=color, attribution=credit)
            else:
                ctx.overlay(lid, name, "live", shapes=lambda view, l=lid: pl.layer(l, view), color=color, attribution=credit)
        ctx.overlay("outlines", "Building outlines (zoom in close)", "live", shapes=lambda view: st.outlines(view), color="#8c8c8c", attribution=CREDIT, minzoom=14)
        # public lands from PAD-US, coloured by public access
        ctx.overlay("lands", "Public lands (PAD-US, colored by public access)", "live", shapes=lambda view: lands.layer(view), color="#2e8b57",
                    attribution="; ".join(lands.credits()) or LANDS_CREDIT + ": nothing here yet")
    layers()

    def has(scope):
        """Whether this plugin may use a permission (a host's internet:fetch is covered by a grant naming it)."""
        base, _, host = scope.partition("@")
        for g in ctx.granted():
            if g == scope or g in (base, base + "@all"):
                return True
            if host and g.startswith(base + "@") and host in g.split("@", 1)[1].split("?")[0].split(","):
                return True
        return False

    def can():
        return {"location": has("location:read"), "places": has("places:read"), "fetch": all(has("internet:fetch@" + h) for h in HOSTS),
                "gauges": gauges.can(), "fema": has("internet:fetch@" + fema.HOST)}

    def town(city, state):
        """A town's centre from this server's place names, or None."""
        if not has("places:read"):
            return None
        want = " ".join(_plain(city))
        found = [p for p in ctx.places(city, 20) if " ".join(_plain(p.get("name"))) == want]
        if state:
            found = [p for p in found if p.get("admin") in (state, US_STATES.get(state))]
        if not found:
            return None
        best = max(found, key=lambda p: p.get("pop") or 0)
        return best["lat"], best["lon"]

    @ctx.router.get("/api/structures")
    def status(who=viewer):
        """What is here: the USGS states, the place files and lists, the sources with their dates and licences, the
        downloads under way, and what this plugin has been allowed to use."""
        return {"states": st.states(), "job": st.job, "sets": pl.sets(), "credits": pl.credits(), "files_job": job,
                "dark": ctx.dark(), "can": can(), "kinds": {k: v[0] for k, v in KINDS.items()}, "settings": pl.settings(),
                "has_overture": pl.has_source("overture"), "lands": lands.files(),
                "fema": {"job": fema_job, "areas": fema_areas()}}

    # ---- FEMA's shelter list, fetched again on request
    def fema_areas():
        """The US place files here and the date of their shelter list (the file's until it is fetched again)."""
        return [{"set": sid, "area": area, "as_of": as_of} for sid, (area, as_of) in sorted(pl.source_dates("fema-shelters").items())
                if re.fullmatch(r"file:US-[A-Z]{2}", sid)]

    def fema_json(url):
        stub = getattr(ctx, "fema_get", None)
        if stub:
            return stub(url)
        code, _h, body = ctx.fetch(url, timeout=60)
        if code != 200:
            raise RuntimeError("FEMA's shelter service answered HTTP %s" % code)
        return json.loads(body)

    @ctx.router.post("/api/structures/fema-shelters/refresh")
    def fema_refresh(who=admin):
        """Get the latest list of shelter locations from FEMA for each United States place file here, replacing only
        those rows. Where shelters can be, never whether one is open. Runs only when asked."""
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so FEMA isn't asked.")
        if not has("internet:fetch@" + fema.HOST):
            raise HTTPException(409, "Allow Places to reach gis.fema.gov first (Plugin manager, Places, Permissions…).")
        areas = fema_areas()
        if not areas:
            raise HTTPException(409, "There is no United States place file here, so there is no shelter list to update.")
        with starting:
            if fema_job["step"] == "fetching":
                raise HTTPException(409, "The shelter list is still being fetched.")
            fema_job.update(step="fetching", done=0, total=len(areas), error="", area="", got={})

        def run():
            import datetime
            try:
                today = datetime.date.today().isoformat()
                for a in areas:
                    sub = a["set"][-2:]
                    fema_job["area"] = a["area"]
                    rows = fema.read_shelters(sub, fema_json)
                    if not rows:                        # FEMA answered with none usable here: the list kept is left as it is, the other areas still done
                        fema_job["got"][a["area"]] = 0
                        fema_job["done"] += 1
                        continue
                    out = pl.replace_source(a["set"], "fema-shelters", fema.as_place_file(rows, "US-" + sub, a["area"], today))
                    fema_job["got"][a["area"]] = out["rows"]
                    fema_job["done"] += 1
                layers()
                fema_job.update(step="done", area="")
                ctx.audit("FEMA shelter list fetched again: %s" % ", ".join("%s %d" % (k, v) for k, v in fema_job["got"].items()), who["name"])
            except Exception as e:
                fema_job.update(step="failed", error=str(e)[:200] or e.__class__.__name__)
        threading.Thread(target=run, daemon=True).start()
        return {"fema": {"job": fema_job, "areas": areas}}

    # ---- public lands (PAD-US tiles from the place builder)
    @ctx.router.put("/api/structures/lands")
    async def lands_file(request: Request, name: str = "", who=admin):
        """A public lands file (the .pmtiles the place builder makes with --padus), sent as the request body."""
        fd, path = tempfile.mkstemp(prefix="lands-", suffix=".part", dir=ctx.data_dir)
        try:
            size = 0
            with os.fdopen(fd, "wb") as fh:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > 1024 ** 3:
                        raise HTTPException(413, "That file is too large.")
                    fh.write(chunk)
            try:
                out = await asyncio.to_thread(lands.add, path, name)
            except LandsError as e:
                raise HTTPException(400, str(e))
            layers()
            ctx.audit("public lands file added: %s" % out.get("area", out.get("key")), who["name"])
            return out
        finally:
            if os.path.exists(path):
                os.remove(path)

    @ctx.router.delete("/api/structures/lands")
    def lands_remove(key: str, who=admin):
        """Remove a public lands file (its key from /api/structures)."""
        if not lands.remove(key):
            raise HTTPException(404, "There is no such public lands file here.")
        layers()
        ctx.audit("public lands file removed: " + key, who["name"])
        return {"lands": lands.files()}

    @ctx.router.post("/api/structures/settings")
    def settings(body: dict = Body(...), who=admin):
        """{"overture": bool}: whether Overture's places are used (off until an administrator chooses)."""
        out = pl.set_settings(body)
        layers()
        ctx.audit("places settings: Overture's places %s" % ("used" if out["overture"] else "not used"), who["name"])
        return out

    # ---- how each feature type is shown: every kind, and each USGS feature code (which wins over its kind)
    @ctx.router.get("/api/structures/feature-types")
    def feature_types(who=viewer):
        """Every kind and every USGS feature code: how many are here, the layer it is on, its default colour and the
        look an administrator gave it (hidden, color, icon)."""
        return {"rows": pl.feature_types()}

    @ctx.router.put("/api/structures/feature-types")
    def feature_type_set(body: dict = Body(...), who=admin):
        """{"key": "kind:<kind>" or "usgs:<code>", "hidden": bool, "color": "#rrggbb" or "", "icon": one emoji or "",
        "reset": true}: change how a feature type is shown. Hidden ones are not sent to maps or lists at all."""
        key = str(body.get("key") or "")
        try:
            styles = pl.set_style(key, hidden=body.get("hidden"), color=body.get("color"), icon=body.get("icon"), reset=bool(body.get("reset")))
        except PlacesError as e:
            raise HTTPException(400, str(e))
        look = styles.get(key, {})
        ctx.audit("places feature type %s: %s" % (key, "default" if not look else ", ".join(
            "hidden" if k == "hidden" else "%s %s" % (k, v) for k, v in sorted(look.items()))), who["name"])
        return {"rows": pl.feature_types()}

    # ---- emergency numbers
    @ctx.router.get("/api/structures/numbers")
    def numbers(lat: float = None, lon: float = None, km: float = 40, who=viewer):
        """Police, fire, ambulance, hospitals, urgent care and clinics with a phone number, nearest first: near lat/lon
        if given, else near this server's position (location:read)."""
        at = None
        if lat is not None and lon is not None:
            at = {"lat": lat, "lon": lon, "from": "given"}
        elif has("location:read"):
            fix = ctx.location()
            if fix and fix.get("lat") is not None:
                at = {"lat": fix["lat"], "lon": fix["lon"], "from": "server"}
        if not at:
            raise HTTPException(409, "This server's position isn't known here. Choose a municipality.")
        if not (-90 <= at["lat"] <= 90 and -180 <= at["lon"] <= 180):
            raise HTTPException(400, "That position is off the map.")
        return {"at": at, "km": km, "places": pl.numbers(at["lat"], at["lon"], km)}

    @ctx.router.get("/api/structures/towns")
    def towns(q: str = "", who=viewer):
        """Towns by name from this server's place names (places:read), to list the numbers near one."""
        if not has("places:read"):
            raise HTTPException(409, "Allow Places to look up place names first (Plugin manager, Places, Permissions…).")
        return {"towns": [{"name": p["name"], "admin": p.get("admin", ""), "lat": p["lat"], "lon": p["lon"]} for p in ctx.places(q, 10)]}

    # ---- place files
    @ctx.router.get("/api/structures/files")
    async def files(who=admin):
        """The place files the MeshFu project offers (its index)."""
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so nothing is fetched.")
        if not can()["fetch"]:
            raise HTTPException(409, "Allow Places to reach github.com first (Plugin manager, Places, Permissions…).")
        try:
            code, _h, body = await asyncio.to_thread(ctx.fetch, INDEX_URL, timeout=30)
        except Exception as e:
            raise HTTPException(502, "The MeshFu project's place files couldn't be reached (%s)." % (str(e)[:120] or e.__class__.__name__))
        if code != 200:
            raise HTTPException(502, "The MeshFu project's place files couldn't be reached (HTTP %s)." % code)
        try:
            data = json.loads(body)
            # place files under "files"; public lands files under "lands" (older lists had them in "files" with kind "lands")
            lands = [dict(f, kind="lands") for f in data.get("lands", []) if isinstance(f, dict)]
            out = [f for f in data.get("files", []) + lands if isinstance(f, dict) and re.fullmatch(PLAIN_NAME, str(f.get("file", "")))]
        except (ValueError, AttributeError, TypeError):
            raise HTTPException(502, "The MeshFu project's list of place files couldn't be read.")
        return {"files": out}

    @ctx.router.post("/api/structures/files/get")
    def files_get(body: dict = Body(...), who=admin):
        """Download one of the project's place files in the background: {file}."""
        name = str(body.get("file") or "")
        if not re.fullmatch(PLAIN_NAME, name):
            raise HTTPException(400, "Choose a place file.")
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so nothing is fetched.")
        if not can()["fetch"]:
            raise HTTPException(409, "Allow Places to reach github.com first (Plugin manager, Places, Permissions…).")
        with starting:
            if job["step"] == "downloading":
                raise HTTPException(409, "A place file is still being fetched.")
            job.update(file=name, step="downloading", done=0, total=0, error="")

        def run():
            part = "dl-" + name
            try:
                ctx.download(INDEX_URL.rsplit("/", 1)[0] + "/" + name, part, max_bytes=(1024 if name.endswith(".pmtiles") else 400) * 1024 ** 2,
                             progress=lambda d, t=None: job.update(done=d, total=t or 0), timeout=120)
                if name.endswith(".pmtiles"):           # a public lands file
                    out = lands.add(os.path.join(ctx.data_dir, part), name)
                    layers()
                    job.update(step="done")
                    ctx.audit("public lands file downloaded: %s" % out.get("area", name), who["name"])
                    return
                with open(os.path.join(ctx.data_dir, part), "rb") as fh:
                    out = pl.add_file(fh.read(), name)
                layers()
                job.update(step="done")
                ctx.audit("place file downloaded: %s (%d places)" % (out["name"], out["points"]), who["name"])
            except Exception as e:
                job.update(step="failed", error=str(e)[:200] or e.__class__.__name__)
            finally:
                if os.path.exists(os.path.join(ctx.data_dir, part)):
                    os.remove(os.path.join(ctx.data_dir, part))
        threading.Thread(target=run, daemon=True).start()
        return {"files_job": job}

    async def body_of(request, limit):
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > limit:
                raise HTTPException(413, "That file is too large.")
        return bytes(data)

    @ctx.router.put("/api/structures/places")
    async def places_file(request: Request, name: str = "", who=admin):
        """A place file brought in (the .json.gz the builder makes, or a CSV in its columns), sent as the request body."""
        blob = await body_of(request, 300 * 1024 * 1024)
        try:
            out = await asyncio.to_thread(pl.add_file, blob, name)
        except PlacesError as e:
            raise HTTPException(400, str(e))
        layers()
        ctx.audit("place file added: %s (%d places)" % (out["name"], out["points"]), who["name"])
        return out

    @ctx.router.put("/api/structures/list")
    async def own_list(request: Request, name: str = "", who=admin):
        """A list of places brought in: a CSV in the template's columns, or the CMS Hospital General Information file.
        Rows without a position are matched to places here, or put at their town."""
        blob = await body_of(request, 50 * 1024 * 1024)
        try:
            out = await asyncio.to_thread(pl.add_list, blob, name, town)
        except PlacesError as e:
            raise HTTPException(400, str(e))
        layers()
        out["report"]["towns"] = has("places:read")
        ctx.audit("place list added: %s (%d places)" % (out["name"], out["points"]), who["name"])
        return out

    @ctx.router.get("/api/structures/template.csv")
    def template(who=viewer):
        """The columns a list of places is read in, with two made-up rows to show the form."""
        rows = [",".join(TEMPLATE_COLUMNS),
                "Example Health Center,clinic,617-555-0100,1 Example St,Boston,MA,02108,,,https://example.org,Rows without lat and lon are placed by name and address",
                "Example Fire Station,fire,617-555-0101,,,,,42.3601,-71.0589,,"]
        return Response("\r\n".join(rows) + "\r\n", media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="places-template.csv"'})

    @ctx.router.delete("/api/structures/sets")
    def remove_set(id: str, who=admin):
        """Remove a place file or list (its id from /api/structures)."""
        if not pl.remove(id):
            raise HTTPException(404, "There is no such place file or list here.")
        layers()
        ctx.audit("places removed: " + id, who["name"])
        return {"sets": pl.sets()}

    # ---- the USGS structures
    @ctx.router.get("/api/structures/offered")
    async def offered(fresh: bool = False, who=admin):
        """The states USGS offers, with their download sizes (asks The National Map; the list is kept for a quarter of an
        hour, ?fresh=1 asks again)."""
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so USGS isn't asked.")
        try:
            return {"offered": await asyncio.to_thread(st.offered, fresh)}
        except Exception as e:
            raise HTTPException(502, "The National Map couldn't be reached (%s)." % (str(e)[:120] or e.__class__.__name__))

    @ctx.router.post("/api/structures/get")
    async def get(body: dict = Body(...), who=admin):
        """Download a state from USGS in the background: {"state", "outlines": bool}."""
        state = str(body.get("state") or "")
        if st.job and st.job.get("step") in ("downloading", "unpacking", "reading"):
            raise HTTPException(409, "%s is still being fetched." % st.job["state"])
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so nothing is fetched.")
        st.job = {"state": state, "step": "downloading", "done": 0, "total": 0, "error": ""}

        def run():
            try:
                st.get(state, bool(body.get("outlines")))
                layers()
                ctx.audit("structures downloaded: %s%s" % (state, " with building outlines" if body.get("outlines") else ""), who["name"])
            except Exception as e:                      # always ends in a state the page shows (else every later one is refused)
                if (st.job or {}).get("step") != "failed":
                    st.job = dict(st.job or {"state": state, "done": 0, "total": 0}, step="failed", error=str(e)[:200] or e.__class__.__name__)
        asyncio.get_running_loop().run_in_executor(None, run)
        return {"job": st.job}

    @ctx.router.put("/api/structures/file")
    async def from_file(request: Request, state: str, outlines: bool = False, who=admin):
        """A state's file fetched elsewhere (the USGS GeoPackage zip, or the .gpkg), sent as the request body."""
        if not state.strip() or len(state) > 60:
            raise HTTPException(400, "Name the state.")
        fd, path = tempfile.mkstemp(prefix="upload-", dir=ctx.data_dir)
        try:
            with os.fdopen(fd, "wb") as fh:
                async for chunk in request.stream():
                    fh.write(chunk)
            try:
                out = await asyncio.to_thread(st.take, state.strip(), path, outlines)
            except (NSDError, OSError, ValueError) as e:
                raise HTTPException(400, str(e))
            except Exception as e:
                raise HTTPException(400, "That file couldn't be read (%s)." % (str(e)[:120] or e.__class__.__name__))
            layers()
            ctx.audit("structures added from file: " + state, who["name"])
            return out
        finally:
            if os.path.exists(path):
                os.remove(path)

    @ctx.router.delete("/api/structures/{state}")
    def remove(state: str, who=admin):
        st.remove(state)
        layers()
        ctx.audit("structures removed: " + state, who["name"])
        return {"states": st.states()}
