"""The Weather plugin: radar, map layers, forecasts and warnings, and the weather maps an administrator adds,
fetched through MeshFu. Uses only ctx."""
import asyncio, os, time, urllib.parse

from fastapi import Body, HTTPException, Response

from . import custom as C, weather as W

_NOAA = "https://mapservices.weather.noaa.gov/%s?bbox={bbox}&bboxSR=3857&imageSR=3857&size=256,256&format=png32&transparent=true&f=image"
# map layers drawn from public map services (WMS-style: one picture for each tile's square)
PICTURES = [
    ("precip", "Precipitation, last hour (United States)", 10, 900, 0.6, _NOAA.replace("MapServer/export", "ImageServer/exportImage") % "raster/rest/services/obs/mrms_qpe/ImageServer/exportImage", "NOAA MRMS"),
    ("temp", "Temperature forecast (United States)", 10, 3600, 0.55, _NOAA % "raster/rest/services/NDFD/NDFD_temp/MapServer/export", "NOAA NDFD"),
    ("warnings", "Watches, warnings and advisories (United States)", 12, 300, 0.6, _NOAA % "eventdriven/rest/services/WWA/watch_warn_adv/MapServer/export", "NOAA National Weather Service"),
    ("clouds", "Clouds (satellite, infrared)", 8, 900, 0.55, "https://nowcoast.noaa.gov/geoserver/satellite/wms?SERVICE=WMS&VERSION=1.1.1&REQUEST=GetMap&LAYERS=global_longwave_imagery_mosaic"
     "&STYLES=&FORMAT=image/png&TRANSPARENT=true&SRS=EPSG:3857&WIDTH=256&HEIGHT=256&BBOX={bbox}", "Satellite: NOAA nowCOAST"),
    ("fronts", "Fronts and pressure systems (United States, today)", 8, 3600, 0.9, _NOAA % "vector/rest/services/outlooks/natl_fcst_wx_chart/MapServer/export" + "&layers=show:1,2", "NOAA Weather Prediction Center"),
]


def tile_bbox(z, x, y):
    """The square a tile covers, in web-mercator meters: west,south,east,north."""
    half, size = 20037508.342789244, 40075016.68557849 / (2 ** z)
    return "%.6f,%.6f,%.6f,%.6f" % (-half + x * size, half - (y + 1) * size, -half + (x + 1) * size, half - y * size)


def setup(ctx):
    viewer, admin = ctx.need("viewer"), ctx.need("admin")
    W.CTX = ctx
    w = W.Weather(ctx)
    ctx.weather = w                                   # for tests
    cache = os.path.join(ctx.data_dir, "tiles")

    def picture(lid, url, keep, maxzoom):
        def tile(z, x, y):
            if not (0 <= z <= maxzoom and 0 <= x < 2 ** z and 0 <= y < 2 ** z):
                raise W.WeatherError("No tile at that zoom.")
            path = os.path.join(cache, lid, "%d-%d-%d.png" % (z, x, y))
            age = time.time() - os.path.getmtime(path) if os.path.isfile(path) else None
            if age is not None and (age < keep or ctx.dark()):
                with open(path, "rb") as fh:
                    return fh.read(), "image/png"
            try:
                data = W._get(url.replace("{bbox}", tile_bbox(z, x, y)), timeout=20)
            except Exception:
                if age is not None:                   # the service is unreachable: an older picture is better than none
                    with open(path, "rb") as fh:
                        return fh.read(), "image/png"
                raise
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".new", "wb") as fh:
                fh.write(data)
            os.replace(path + ".new", path)
            return data, "image/png"
        return tile

    ctx.overlay("radar", "Precipitation radar", "tiles", tile=lambda z, x, y: (asyncio.run(w.tile(z, x, y)), "image/png"),
                maxzoom=10, refresh_s=300, opacity=0.6, attribution="Radar: NEXRAD via Iowa Environmental Mesonet, or RainViewer")
    for lid, name, maxzoom, keep, opacity, url, credit in PICTURES:
        ctx.overlay(lid, name, "tiles", tile=picture(lid, url, keep, maxzoom), maxzoom=maxzoom, refresh_s=keep, opacity=opacity, attribution=credit)
    ctx.overlay("fire", "Wildfires (United States, current perimeters)", "shapes", shapes=lambda view: asyncio.run(w.wildfires()),
                refresh_s=1800, opacity=0.9, color="#dc2626", attribution="Wildfires: National Interagency Fire Center (WFIGS)")
    ctx.overlay("wind", "Wind (arrows, worldwide)", "live", shapes=lambda view: asyncio.run(w.wind(list(view))) if view else {"type": "FeatureCollection", "features": []},
                refresh_s=900, attribution="Wind: Open-Meteo")

    # ---- weather maps an administrator adds (custom.py): listed in Layers like the ones above
    src = C.Sources(ctx, w.db, lambda url, timeout, max_bytes: W._get(url, timeout, max_bytes), os.path.join(ctx.data_dir, "sources"))
    ctx.sources = src                                 # for tests

    def offer(s):
        sid = s["id"]
        ctx.overlay(sid, s["name"], "tiles", tile=lambda z, x, y: src.tile(sid, z, x, y), minzoom=s["minzoom"], maxzoom=s["maxzoom"],
                    refresh_s=s["refresh_s"], opacity=s["opacity"], attribution=s["credit"])

    def withdraw(sid):
        """A removed source leaves Layers where MeshFu can take a layer back; elsewhere its squares are not found."""
        gone = getattr(ctx, "overlay_remove", None)
        if gone:
            gone(sid)
    for s in src.all():
        offer(s)

    def radars():
        return {k: {"name": v["name"], "maxzoom": v["maxzoom"], "credit": v["credit"]} for k, v in W.RADARS.items()}

    def is_admin(who):
        return (who or {}).get("role") == "admin"

    def problem(e):
        if isinstance(e, KeyError):
            return HTTPException(404, "Source not found.")
        return HTTPException(400 if isinstance(e, W.WeatherError) else 502, str(e)[:300])

    @ctx.router.get("/api/weather/sources")
    def sources(who=viewer):
        """The weather maps added, the presets to start from, and whether loops of map tiles can be put together."""
        try:
            import PIL  # noqa: F401
            pillow = True
        except ImportError:
            pillow = False
        return {"sources": [src.public(s, is_admin(who)) for s in src.all()], "pillow": pillow,
                "presets": [dict(p, allowed=src.allowed(urllib.parse.urlsplit(p["url"]).hostname)) for p in C.PRESETS] if is_admin(who) else []}

    @ctx.router.post("/api/weather/sources")
    def source_add(body: dict = Body(...), who=admin):
        try:
            s = src.add(body)
        except W.WeatherError as e:
            raise problem(e)
        offer(s)
        ctx.audit("weather map added: %s (%s)" % (s["name"], s["host"]), who.get("name"))
        return src.public(s, True)

    @ctx.router.put("/api/weather/sources/{sid}")
    def source_change(sid: str, body: dict = Body(...), who=admin):
        try:
            s = src.change(sid, body)
        except (KeyError, W.WeatherError) as e:
            raise problem(e)
        offer(s)
        ctx.audit("weather map changed: %s (%s)" % (s["name"], s["host"]), who.get("name"))
        return src.public(s, True)

    @ctx.router.delete("/api/weather/sources/{sid}")
    def source_remove(sid: str, who=admin):
        try:
            name = src.one(sid)["name"]
            src.remove(sid)
        except KeyError as e:
            raise problem(e)
        withdraw(sid)
        ctx.audit("weather map removed: %s" % name, who.get("name"))
        return {"removed": sid, "listed_until_restart": not hasattr(ctx, "overlay_remove")}

    @ctx.router.post("/api/weather/sources/test")
    async def source_test(body: dict = Body(...), who=admin):
        """Try a source, saved or not: one map square at its smallest zoom, and its past frames."""
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark: nothing is fetched from outside.")
        try:
            return await asyncio.to_thread(src.test, body)
        except Exception as e:
            raise problem(e)

    @ctx.router.get("/api/weather/sources/{sid}/legend")
    async def source_legend(sid: str, who=viewer):
        try:
            data, kind = await asyncio.to_thread(src.legend, sid)
        except Exception as e:
            raise problem(e)
        return Response(content=data, media_type=kind, headers={"Cache-Control": "private, max-age=3600"})

    @ctx.router.get("/api/weather/sources/{sid}/frames")
    async def source_frames(sid: str, who=viewer):
        """The past frames of a source's loop, oldest first."""
        try:
            s = src.one(sid)
            got = await asyncio.to_thread(src.frames, s)
        except Exception as e:
            raise problem(e)
        return {"frames": [{"id": src.fid(v), "t": t} for t, v in got], "kind": s["kind"], "most": C.MAX_TILES[s["kind"]]}

    @ctx.router.get("/api/weather/sources/{sid}/loop")
    async def source_loop(sid: str, frame: str, z: int, x0: int, y0: int, x1: int, y1: int, who=viewer):
        """One frame of a loop over a block of map squares, as one picture. Frames do not change."""
        try:
            data = await asyncio.to_thread(src.picture, sid, frame, z, x0, y0, x1, y1)
        except Exception as e:
            raise problem(e)
        return Response(content=data, media_type="image/png", headers={"Cache-Control": "private, max-age=7200"})

    @ctx.router.get("/api/weather")
    async def view(who=viewer):
        """The warnings in force for the chosen areas, and the settings."""
        if ctx.dark():
            return {"alerts": [], "problems": ["MeshFu is dark: nothing is fetched from outside."], "t": time.time(), "conf": w.conf(), "radars": radars()}
        return dict(await w.alerts(), conf=w.conf(), radars=radars())

    @ctx.router.put("/api/weather")
    def change(body: dict = Body(...), who=admin):
        """Choose the radar, the forecast service and the warning areas."""
        try:
            c = w.set_conf(body)
        except W.WeatherError as e:
            raise HTTPException(400, str(e))
        ctx.audit("weather settings changed: %s; areas %s" % (c["radar"], ", ".join(c["areas"]) or "none"), who.get("name"))
        return c

    @ctx.router.get("/api/weather/hourly")
    async def hourly(lat: float, lon: float, who=viewer):
        """The next 24 hours at a point."""
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark: nothing is fetched from outside.")
        try:
            return await w.hourly(lat, lon)
        except W.WeatherError as e:
            raise HTTPException(502, str(e))

    @ctx.router.get("/api/weather/soon")
    async def soon(lat: float, lon: float, who=viewer):
        """Rain or snow in the next three hours at a point, for the rain warning a person can switch on."""
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark: nothing is fetched from outside.")
        try:
            return await w.soon(lat, lon)
        except W.WeatherError as e:
            raise HTTPException(502, str(e))

    # for other plugins (the Telemetry plugin's power forecast): the sunshine of the last and next days at a point
    ctx.offer("solar", lambda lat, lon: w.solar(lat, lon))

    @ctx.router.get("/api/weather/point")
    async def point(lat: float, lon: float, who=viewer):
        """The weather now and the next days at a point."""
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark: nothing is fetched from outside.")
        try:
            return await w.point(lat, lon)
        except W.WeatherError as e:
            raise HTTPException(502, str(e))
