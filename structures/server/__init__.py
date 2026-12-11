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
from .shelters import OpenShelters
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
    open_now = OpenShelters(ctx, lambda host: has("internet:fetch@" + host))
    lands = Lands(ctx)
    ctx.structures, ctx.places_store, ctx.open_shelters, ctx.lands = st, pl, open_now, lands      # for tests
    job = {"file": "", "step": "", "done": 0, "total": 0, "error": ""}
    starting = threading.Lock()

    def layers():
        """The map layers, with the sources of what is here as their attribution (offered again when that changes).
        Every layer is off on the map until someone ticks it. The gauges' layer fetches their latest readings."""
        credit = "; ".join(pl.credits()) or "Places: nothing downloaded yet"
        for lid, (name, color) in LAYERS.items():
            if lid == "gauges":
                ctx.overlay(lid, name, "live", shapes=lambda view, c=color: gauges.layer(pl.gauge_rows(view), view, c), color=color, attribution=credit)
            else:
                ctx.overlay(lid, name, "live", shapes=lambda view, l=lid: pl.layer(l, view), color=color, attribution=credit)
        ctx.overlay("outlines", "Building outlines (zoom in close)", "live", shapes=lambda view: st.outlines(view), color="#8c8c8c", attribution=CREDIT, minzoom=14)
        # shelters open now: FEMA's list, fetched by this plugin when online (its age in the attribution and the popups)
        ctx.overlay("open_shelters", "Shelters open now (FEMA, when online)", "live", shapes=lambda view: open_now.layer(view, "#e4572e"),
                    color="#e4572e", attribution=open_now.credit())
        # public lands from PAD-US, coloured by public access
        ctx.overlay("lands", "Public lands (PAD-US, coloured by public access)", "live", shapes=lambda view: lands.layer(view), color="#2e8b57",
                    attribution="; ".join(lands.credits()) or LANDS_CREDIT + ": nothing here yet")
    layers()
    open_now.on_new = layers                            # a new list of open shelters: the layer offered again with its time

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
                "gauges": gauges.can(), "shelters": open_now.can()}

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
                "has_overture": pl.has_source("overture"), "lands": lands.files(), "open_shelters": open_now.status()}

    # ---- shelters open now
    @ctx.router.post("/api/structures/open-shelters/refresh")
    def open_shelters_refresh(who=admin):
        """Ask FEMA for the shelters open now at once (otherwise every few hours while the layer is on a map)."""
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so FEMA isn't asked.")
        if not open_now.can():
            raise HTTPException(409, "Allow Places to reach gis.fema.gov first (Plugin manager, Places, Permissions…).")
        open_now.refresh(force=True)
        return {"open_shelters": open_now.status()}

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
            raise HTTPException(409, "This server's position isn't known here. Choose a town.")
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
            raise HTTPException(409, "MeshFu is dark, so nothing is downloaded.")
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
            out = [f for f in data.get("files", []) if isinstance(f, dict) and re.fullmatch(PLAIN_NAME, str(f.get("file", "")))]
        except (ValueError, AttributeError):
            raise HTTPException(502, "The MeshFu project's list of place files couldn't be read.")
        return {"files": out}

    @ctx.router.post("/api/structures/files/get")
    def files_get(body: dict = Body(...), who=admin):
        """Download one of the project's place files in the background: {file}."""
        name = str(body.get("file") or "")
        if not re.fullmatch(PLAIN_NAME, name):
            raise HTTPException(400, "Choose a place file.")
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so nothing is downloaded.")
        if not can()["fetch"]:
            raise HTTPException(409, "Allow Places to reach github.com first (Plugin manager, Places, Permissions…).")
        with starting:
            if job["step"] == "downloading":
                raise HTTPException(409, "A place file is still being downloaded.")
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
    async def offered(who=admin):
        """The states USGS offers, with their download sizes (asks The National Map)."""
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so USGS isn't asked.")
        try:
            return {"offered": await asyncio.to_thread(st.offered)}
        except Exception as e:
            raise HTTPException(502, "The National Map couldn't be reached (%s)." % (str(e)[:120] or e.__class__.__name__))

    @ctx.router.post("/api/structures/get")
    async def get(body: dict = Body(...), who=admin):
        """Download a state from USGS in the background: {"state", "outlines": bool}."""
        state = str(body.get("state") or "")
        if st.job and st.job.get("step") in ("downloading", "unpacking", "reading"):
            raise HTTPException(409, "%s is still being downloaded." % st.job["state"])
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so nothing is downloaded.")
        st.job = {"state": state, "step": "downloading", "done": 0, "total": 0, "error": ""}

        def run():
            try:
                st.get(state, bool(body.get("outlines")))
                layers()
                ctx.audit("structures downloaded: %s%s" % (state, " with building outlines" if body.get("outlines") else ""), who["name"])
            except Exception:
                pass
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
        return {"states": st.states()}
