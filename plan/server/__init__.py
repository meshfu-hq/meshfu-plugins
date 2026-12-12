"""Plan and print: route planning (BRouter, served from here), saved routes and their guidance, paper maps through the
map print worker, offline map exports. Uses only ctx (interface version 2). Offers its routes and exports to other
plugins and to MeshFu (services plan.routes, plan.route, plan.route_files, plan.exports, plan.export_path)."""
import asyncio, json, os, re, threading, time, types, uuid

from fastapi import Body, HTTPException, Request, Response
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from . import engine as E
from . import maps as M
from . import planner as P

SCHEMA = ("CREATE TABLE IF NOT EXISTS routes (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, profile TEXT, stops TEXT NOT NULL, line TEXT NOT NULL, "
          "length_m REAL, ascend_m REAL, time_s REAL, created REAL, who TEXT, planner TEXT, updated REAL)")


class Db:
    """The plugin's own database, with the few calls the map service uses (as MeshFu's store has them)."""

    def __init__(self, db):
        self.db, self.lock = db, threading.Lock()
        db.execute(SCHEMA)
        have = {r[1] for r in db.execute("PRAGMA table_info(routes)").fetchall()}
        for col, kind in (("planner", "TEXT"), ("updated", "REAL")):        # a table taken over from an older MeshFu
            if col not in have:
                db.execute("ALTER TABLE routes ADD COLUMN %s %s" % (col, kind))

    def _run(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args)

    def _all(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def _one(self, sql, args=()):
        rows = self._all(sql, args)
        return rows[0] if rows else None


class LiveConf(types.SimpleNamespace):
    """The services MeshFu uses (route engine, print service, tile server), read from it as they are now: an
    administrator can change them in Settings, Server, with no restart. Read at most once a second. The route engine
    run by this plugin, while it runs, comes before the one MeshFu was given."""

    def __init__(self, ctx, **fixed):
        super().__init__(**fixed)
        self._ctx, self._dep, self._at = ctx, {}, 0.0
        self.engine_address = lambda use=False: ""
        self.engine_available = lambda: False

    def _d(self):
        now = time.monotonic()
        if now - self._at > 1.0:
            try:
                self._dep = self._ctx.deployment() or {}
            except Exception:
                pass                                        # keep what was read last
            self._at = now
        return self._dep

    @property
    def router(self):
        """The address to ask for a route now. Reading it counts as a use of the engine run here: one that was stopped
        for having had nothing to do is started again. To know only whether routes can be had, read has_router."""
        return self.engine_address(True) or self._d().get("router") or ""

    @property
    def has_router(self):
        return bool(self.engine_available() or self._d().get("router"))

    @property
    def printer(self):
        return self._d().get("printer") or ""

    @property
    def tiles(self):
        return bool(self._d().get("tiles"))

    @property
    def tiles_attribution(self):
        return self._d().get("tiles_attribution") or ""


def setup(ctx):
    viewer, operator = ctx.need("viewer"), ctx.need("operator")
    M.CTX = ctx
    dep = ctx.deployment()
    conf = LiveConf(ctx, export_dir=os.path.join(ctx.data_dir, "exports"), planner_base=ctx.data_dir, planner_site=dep.get("planner_site") or "",
                    planner_profiles=dep.get("planner_profiles") or "", routed=ctx.routed, tile=ctx.tile)
    old_exports = os.path.join(os.path.dirname(os.path.dirname(ctx.data_dir)), "exports")
    if os.path.isdir(old_exports) and not os.path.isdir(conf.export_dir):        # MeshFu's own export folder, taken over once
        try:
            os.rename(old_exports, conf.export_dir)
        except OSError:
            pass
    old_planner = os.path.join(os.path.dirname(os.path.dirname(ctx.data_dir)), "planner")
    for name in ("site", "profiles2", "layers.json"):           # MeshFu's own planner folder (before 0.99), taken over once
        src, dst = os.path.join(old_planner, name), os.path.join(ctx.data_dir, name)
        if os.path.exists(src) and not os.path.exists(dst):
            try:
                os.rename(src, dst)
            except OSError:
                pass
    maps = M.Maps(conf, Db(ctx.db()))

    allowed = lambda scope: any(g == scope or g.startswith(scope + "@") or g.startswith(scope + "?") for g in ctx.granted())

    class Places:                                                  # places:read is optional: not asked when not allowed, so the audit log is not filled with refusals
        @staticmethod
        def search(q, limit=8):
            if not allowed("places:read"):
                return []
            try:
                return ctx.places(q, limit)
            except Exception:
                return []

        @staticmethod
        def near(lat, lon):
            if not allowed("places:read"):
                return None
            try:
                return ctx.place_near(lat, lon)
            except Exception:
                return None

    def home():
        if not allowed("location:read"):                            # not asked for, so the audit log is not filled with refusals
            return None
        try:
            loc = ctx.location()
            return {"lat": loc["lat"], "lon": loc["lon"]} if loc and loc.get("lat") is not None else None
        except Exception:
            return None
    planner = P.Planner(conf, Places(), lambda: ctx.layers(), home, ctx.dark)
    ctx.maps, ctx.planner = maps, planner                           # for tests

    def job(fn):
        try:
            return fn()
        except M.MapsError as e:
            raise HTTPException(400, str(e))

    async def ajob(coro):
        try:
            return await coro
        except M.MapsError as e:
            raise HTTPException(400, str(e))

    def route_or_404(route_id):
        r = maps.route(route_id)
        if not r:
            raise HTTPException(404, "Route not found.")
        return r

    # ---- services for other plugins and for MeshFu (TAK Server packages, Provisioner kits, instance files)
    ctx.offer("routes", lambda: maps.routes())
    ctx.offer("route", lambda route_id: maps.route(int(route_id)))
    ctx.offer("route_files", lambda route_id: (lambda r: {"name": r["name"], "kml": M.kml(r), "gpx": M.gpx(r)} if r else None)(maps.route(int(route_id))))
    ctx.offer("exports", lambda: maps.exports())
    ctx.offer("export_path", lambda name: maps.export_path(name))

    # ---- routes
    @ctx.router.get("/api/plan/about")
    def about(who=viewer):
        """What this server can do for planning and printing (a route engine, a print worker, map tiles, printers), the
        radios that take waypoints, and this server's position (if allowed)."""
        radios = [{"id": r["id"], "label": r.get("label") or r["id"], "channels": radio_channels(r["id"])} for r in ctx.radios() if "send_waypoint" in (r.get("extras") or []) and r.get("state") == "connected"]
        return dict(maps.about(), tiles_url="/api/layers/server/{z}/{x}/{y}" if conf.tiles else "", tiles_attribution=conf.tiles_attribution, waypoint_radios=radios, here=home(),
                    base_maps=base_maps(), overlay_maps=overlay_maps(), contours=contour_choice())

    def radio_channels(radio_id):
        """The channels the page offers for sending waypoints (radios:read, required): as last read from the radio; the
        primary channel alone when none have been read yet, so the radio can still be chosen."""
        try:
            rows = ctx.channels(radio_id) or []
        except Exception:
            rows = []
        out = [{"index": int(c["index"]), "name": str(c.get("name") or "")[:40], "title": str(c.get("title") or "Channel %d" % int(c["index"]))[:60]}
               for c in rows if isinstance(c, dict) and c.get("index") is not None]
        return out or [{"index": 0, "name": "", "title": "Primary channel"}]

    def base_maps():
        """The base maps the page's map can show: this server's tile server if it has one, then the picture base maps
        of MeshFu's own map (Map layers), each through this server."""
        out = [{"id": "server", "name": "This server's map", "url": "/api/layers/server/{z}/{x}/{y}", "attribution": conf.tiles_attribution}] if conf.tiles else []
        try:
            layers = ctx.layers()
        except Exception:
            layers = []
        for l in layers:
            if l.get("enabled") and l.get("role") == "base" and l.get("type") in P.RASTER and not l.get("weather") and not l.get("vector_layers"):
                out.append({"id": str(l["id"]), "name": str(l.get("name") or l["id"])[:80], "url": "/api/layers/%s/{z}/{x}/{y}" % l["id"], "attribution": str(l.get("attribution") or "")[:200]})
        return out

    def overlay_maps():
        """The picture overlays of MeshFu's map (hillshade, for example), for sheets made here."""
        try:
            layers = ctx.layers()
        except Exception:
            layers = []
        return [{"id": str(l["id"]), "name": str(l.get("name") or l["id"])[:80], "attribution": str(l.get("attribution") or "")[:200]}
                for l in layers if l.get("enabled") and l.get("role") == "overlay" and l.get("type") in P.RASTER and not l.get("weather") and not l.get("vector_layers")]

    # sheets made here print on the same base maps as the page's map: this server's tile server, then Map layers
    maps.layer_choices = lambda: {"bases": base_maps(), "overlays": overlay_maps()}

    def contour_choice():
        """Contour lines for sheets made here, when the Contour lines plugin is on: the states it keeps (names) and
        its credit; None when it isn't there."""
        if not ctx.has("contours"):
            return None
        try:
            a = ctx.use("contours.about")
        except Exception:
            return None
        return {"states": [str(s.get("name") or s.get("code"))[:40] for s in a.get("states") or []], "credit": str(a.get("credit") or "")[:160]}
    maps.contour_choice = contour_choice
    maps.contour_lines = lambda **a: ctx.use("contours.lines", **a)

    @ctx.router.post("/api/route")
    async def plan(body: dict = Body(...), who=viewer):
        """Plan a route through stops [[lon, lat, name?], ...]."""
        return await ajob(maps.plan(body.get("stops") or [], body.get("profile") or "trekking", body.get("alt") or 0, body.get("nogos")))

    @ctx.router.get("/api/routes")
    def routes(who=viewer):
        return maps.routes()

    @ctx.router.post("/api/routes")
    def save(body: dict = Body(...), who=operator):
        return job(lambda: maps.route(maps.save_route(body, who["name"])))

    @ctx.router.put("/api/routes/{route_id}")
    def update(route_id: int, body: dict = Body(...), who=operator):
        return job(lambda: maps.update_route(route_id, body, who["name"]))

    @ctx.router.post("/api/routes/from-planner")
    async def from_planner(body: dict = Body(...), who=operator):
        """Save what the planner page shows as a route, or as the new shape of a saved route (`id`)."""
        try:
            parsed = P.parse_hash(body.get("hash"))
        except P.PlannerError as e:
            raise HTTPException(e.status, str(e))
        found = await ajob(maps.plan_as_planned(parsed))
        row = dict(found, stops=parsed["stops"], profile=parsed["profile"], planner=parsed["planner"], name=body.get("name"))
        if body.get("id"):
            return job(lambda: maps.update_route(int(body["id"]), row, who["name"]))
        return job(lambda: maps.route(maps.save_route(row, who["name"])))

    @ctx.router.get("/api/routes/{route_id}")
    def route_get(route_id: int, format: str = "", who=viewer):
        r = route_or_404(route_id)
        if format in ("gpx", "kml"):
            return Response((M.gpx if format == "gpx" else M.kml)(r), media_type="application/gpx+xml" if format == "gpx" else "application/vnd.google-earth.kml+xml",
                            headers={"Content-Disposition": 'attachment; filename="route-%d.%s"' % (route_id, format)})
        if format == "tak":
            return Response(M.tak_package(r["name"], {"route.kml": M.kml(r).encode()}), media_type="application/zip",
                            headers={"Content-Disposition": 'attachment; filename="route-%d-tak.zip"' % route_id})
        return r

    @ctx.router.post("/api/routes/{route_id}/send")
    async def send(route_id: int, body: dict = Body(...), who=operator):
        """Share a route's stops as waypoints on a radio's channel, a few seconds apart (radios:control)."""
        r = route_or_404(route_id)
        radio_id = str(body.get("radio") or "")
        stops = r["stops"][:12]

        async def go():
            for i, s in enumerate(stops):
                name = (str(s[2]) if len(s) > 2 and s[2] else ("Start" if i == 0 else "Destination" if i == len(stops) - 1 else "Stop %d" % (i + 1)))[:29]
                try:
                    await ctx.call(radio_id, "send_waypoint", name=name, lat=s[1], lon=s[0], description=r["name"][:90], icon="🚩" if i in (0, len(stops) - 1) else "📍",
                                   expire_hours=float(body.get("hours") or 48), channel=int(body.get("channel") or 0))
                except Exception as e:                  # the page was answered already: the failure is logged, audited and said on the page
                    ctx.log.warning("route %s: waypoint %d of %d not sent: %s", route_id, i + 1, len(stops), e)
                    ctx.emit("send_failed", {"route": route_id, "sent": i, "stops": len(stops), "error": str(e)[:200] or e.__class__.__name__})
                    ctx.audit("route waypoints stopped after %d of %d on %s: %s" % (i, len(stops), radio_id, str(e)[:120] or e.__class__.__name__), who["name"])
                    break
                await asyncio.sleep(float(body.get("gap") or 4))
        if not any(x["id"] == radio_id for x in ctx.radios()):
            raise HTTPException(404, "Radio not found.")
        if not any(g.split("?")[0] in ("radios:control", "radios:control@all", "radios:control@" + radio_id) for g in ctx.granted()):
            raise HTTPException(403, "Plan and print may not send to this radio. An administrator can allow it in the Plugin manager.")
        asyncio.get_running_loop().create_task(go())
        return {"stops": len(stops), "more": max(0, len(r["stops"]) - len(stops))}

    @ctx.router.delete("/api/routes/{route_id}")
    def delete(route_id: int, who=operator):
        maps.delete_route(route_id)
        return {"ok": True}

    # ---- paper maps
    def builtin(body):
        """Sheets made here unless the print service is asked for (it is the default where one is set up)."""
        engine = body.get("engine") or ("service" if conf.printer else "builtin")
        return engine == "builtin" or not conf.printer

    @ctx.router.post("/api/print")
    async def print_place(body: dict = Body(...), who=operator):
        try:
            if builtin(body):
                return maps.start_sheets(body)
            return await ajob(maps.print_place(body))
        except M.MapsError as e:
            raise HTTPException(400, str(e))
        except (KeyError, TypeError, ValueError):
            raise HTTPException(400, "Provide a location (lat, lon) and a scale.")

    @ctx.router.post("/api/routes/{route_id}/print")
    async def print_route(route_id: int, body: dict = Body(default={}), who=operator):
        if builtin(body):
            try:
                return maps.start_sheets(body, route_or_404(route_id))
            except (M.MapsError, M.SH.SheetError) as e:
                raise HTTPException(400, str(e))
        return await ajob(maps.print_route(route_or_404(route_id), body))

    @ctx.router.get("/api/print/jobs/{job_id}")
    async def print_job(job_id: str, who=viewer):
        return await ajob(maps.print_job(job_id))

    @ctx.router.get("/api/print/files/{name}")
    async def print_file(name: str, who=viewer):
        return FileResponse(await ajob(maps.print_file(name)), media_type="application/pdf", filename=name)

    @ctx.router.get("/api/paper")
    async def paper(who=viewer):
        return await maps.paper_printers() if allowed("devices:print") else []

    @ctx.router.post("/api/print/files/{name}/paper")
    async def to_paper(name: str, body: dict = Body(...), who=operator):
        out = await ajob(maps.to_paper(name, body.get("printer"), body.get("copies") or 1))
        ctx.audit("map sent to a printer: %s on %s" % (name, body.get("printer")), who["name"])
        return {"text": out}

    # ---- offline map exports
    @ctx.router.post("/api/exports")
    async def export_start(body: dict = Body(...), who=operator):
        return job(lambda: maps.start_export(body))

    @ctx.router.get("/api/exports/jobs/{job_id}")
    def export_job(job_id: str, who=viewer):
        if job_id not in maps.jobs:
            raise HTTPException(404, "Job not found.")
        return maps.jobs[job_id]

    @ctx.router.get("/api/exports")
    def exports(who=viewer):
        return maps.exports()

    @ctx.router.get("/api/exports/{name}")
    def export_get(name: str, package: str = "", who=viewer):
        path = job(lambda: maps.export_path(name))
        if package == "tak":                       # zipped to a file of its own, sent, then removed (not built in memory)
            tmp = os.path.join(ctx.data_dir, "tak-%s.zip.part" % uuid.uuid4().hex[:12])
            try:
                M.tak_package(name.rsplit(".", 1)[0], {name: path}, tmp)
            except Exception:
                if os.path.exists(tmp):
                    os.remove(tmp)
                raise HTTPException(500, "The TAK package could not be made.")
            return FileResponse(tmp, media_type="application/zip", filename="%s-tak.zip" % name.rsplit(".", 1)[0], background=BackgroundTask(os.remove, tmp))
        return FileResponse(path, filename=name)

    @ctx.router.delete("/api/exports/{name}")
    def export_delete(name: str, who=operator):
        os.remove(job(lambda: maps.export_path(name)))
        return {"ok": True}

    # ---- the route planner's own engine (BRouter, with its Java runtime), fetched with one press and run here
    engine = E.Engine(ctx, ctx.data_dir, planner.site, planner.profiles)
    admin = ctx.need("admin")

    conf.engine_address = engine.address             # the engine run here, while it runs, comes first
    conf.engine_available = engine.available

    def use_router():
        """The engine run here when it runs, else the one MeshFu was given (now read live by LiveConf)."""
        return conf.has_router

    def start_engine():
        try:
            engine.start()
        except Exception as e:
            engine.job = {"step": "failed", "error": str(e)[:200]}
        use_router()
    threading.Thread(target=start_engine, daemon=True).start()      # also while dark: it routes from data already here
    ctx.on_stop(engine.stop)

    # an engine nobody has asked for a route in a while is stopped (its Java runtime holds memory while it waits); the
    # next route starts it again
    resting = threading.Event()

    def rest_when_idle():
        while not resting.wait(60):
            try:
                engine.rest()
            except Exception:
                pass
    threading.Thread(target=rest_when_idle, daemon=True).start()
    ctx.on_stop(resting.set)

    def busy():
        return bool(engine.job and engine.job.get("step") not in ("done", "failed"))

    def missing():
        """The permissions the one-press install needs that an administrator has not allowed (Plugin manager)."""
        have = ctx.granted()
        out = []
        if not any(g.startswith("internet:fetch") and ("brouter.de" in g or g in ("internet:fetch", "internet:fetch@all")) for g in have):
            out.append("Reach the internet through this server (GitHub and brouter.de)")
        if not can_route():
            out.append("Open network connections through this server (this machine and private networks)")
        if not any(g.startswith("location:read") for g in have):
            out.append("Read this server's position")
        return out

    def can_route():
        return any(g in ("network:connect", "network:connect@local", "network:connect@any", "network:connect@all") for g in ctx.granted())

    def ready_to_fetch():
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so nothing is fetched.")
        if busy():
            raise HTTPException(409, "Something is still being fetched.")
        need = missing()
        if need:
            raise HTTPException(409, "Allow these for Plan and print first (Plugin manager): " + "; ".join(need) + ".")

    def here():
        try:
            loc = ctx.location()
        except Exception:
            loc = None
        if not loc:
            raise HTTPException(409, "Set the home base first (Settings, Location): the routing data is fetched for the area around it.")
        return (loc["lat"], loc["lon"])

    def background(fn, done_text, who_name):
        def run():
            try:
                fn()
                ctx.audit(done_text, who_name)
            except Exception:
                pass
            use_router()
        threading.Thread(target=run, daemon=True).start()

    @ctx.router.get("/api/planner/engine")
    def engine_status(who=viewer):
        return dict(engine.status(), router=conf.has_router and ("here" if engine.available() else "elsewhere"), missing=missing(), can_route=can_route(), dark=ctx.dark())

    @ctx.router.post("/api/planner/install")
    def engine_install(body: dict = Body(default={}), who=admin):
        """One press: BRouter-Web, BRouter, a Java runtime and the routing data around the home base (km, 100 by default)."""
        ready_to_fetch()
        center, km = here(), max(10, min(int(body.get("km") or 100), 500))
        engine.job = {"step": "Starting", "done": 0, "total": 0, "error": ""}
        background(lambda: engine.install(center, km), "route planner installed (BRouter, its Java runtime, routing data around the home base)", who["name"])
        return engine.status()

    @ctx.router.post("/api/planner/area")
    def engine_area(body: dict = Body(default={}), who=admin):
        """More routing data: the squares around the home base, to km (100 by default), not here yet."""
        ready_to_fetch()
        center, km = here(), max(10, min(int(body.get("km") or 100), 1000))
        engine.job = {"step": "Starting", "done": 0, "total": 0, "error": ""}

        def more():
            try:
                engine.add_area(center, km)
                engine.stop()
                engine.start()                            # it reads its routing data when it starts
                engine.job.update(step="done")
            except Exception as e:
                engine.job.update(step="failed", error=str(e)[:200] or e.__class__.__name__)
                raise
        background(more, "routing data added for %d km around the home base" % km, who["name"])
        return engine.status()

    @ctx.router.delete("/api/planner/engine")
    def engine_remove(who=admin):
        """The engine, its Java runtime and routing data removed (the planner page stays)."""
        engine.remove()
        use_router()
        ctx.audit("route engine removed", who["name"])
        return engine.status()

    # ---- the route planner (BRouter-Web, served from here at /plan/)
    def answer(out):
        status, kind, data = out
        return Response(data, status_code=status, media_type=kind.split(";")[0], headers={"Cache-Control": "no-store"})

    async def pjob(fn):
        try:
            out = fn()
            return await out if asyncio.iscoroutine(out) else out
        except P.PlannerError as e:
            raise HTTPException(e.status, str(e))

    @ctx.router.get("/api/planner")
    def planner_about(who=viewer):
        use_router()
        return planner.about()

    @ctx.router.get("/plan/config.js")
    def planner_config(who=viewer):
        return Response(planner.config_js(), media_type="text/javascript", headers={"Cache-Control": "no-store"})

    @ctx.router.get("/plan/keys.js")
    def planner_keys(who=viewer):
        return Response(planner.keys_js(), media_type="text/javascript")

    @ctx.router.api_route("/plan/route/{path:path}", methods=["GET", "POST"])
    async def planner_route(path: str, request: Request, who=viewer):
        data = await request.body() if request.method == "POST" else None
        return answer(await pjob(lambda: planner.route(path, request.url.query, data, request.headers.get("content-type"))))

    @ctx.router.get("/plan/tiles/{path:path}")
    async def planner_tiles(path: str, request: Request, who=viewer):
        return answer(await pjob(lambda: planner.tile_at(path, request.url.query)))

    @ctx.router.api_route("/plan/print/{path:path}", methods=["GET", "POST"])
    async def planner_print(path: str, request: Request, who=viewer):
        if P.PRINTS.fullmatch(path or "") and who.get("role") not in ("operator", "admin"):       # as /api/print: making a print is for operators
            raise HTTPException(403, "This requires the operator role. You are signed in as %s." % who.get("role"))
        data = await request.body() if request.method == "POST" else None
        return answer(await pjob(lambda: planner.printer(path, data, request.headers.get("content-type"))))

    @ctx.router.get("/plan/profiles2/{name}")
    async def planner_profile(name: str, who=viewer):
        return Response(await pjob(lambda: planner.profile(name)), media_type="text/plain")

    @ctx.router.get("/plan/geocode/search")
    def planner_geocode(q: str = "", limit: int = 8, who=viewer):
        return planner.geocode(q, max(1, min(limit, 20)))

    @ctx.router.get("/plan/geocode/reverse")
    def planner_reverse(lat: float = 0, lon: float = 0, who=viewer):
        return planner.reverse(lat, lon)

    @ctx.router.get("/plan/{path:path}")
    async def planner_file(path: str = "", who=viewer):
        data, kind = await pjob(lambda: planner.file(path))
        return Response(data, media_type=kind, headers={"Cache-Control": "no-cache"})
