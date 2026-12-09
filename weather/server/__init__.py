"""The Weather plugin: radar, map layers, forecasts and warnings, fetched through MeshFu. Uses only ctx."""
import asyncio, hashlib, os, time

from fastapi import Body, HTTPException

from . import weather as W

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

    def radars():
        return {k: {"name": v["name"], "maxzoom": v["maxzoom"], "credit": v["credit"]} for k, v in W.RADARS.items()}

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

    @ctx.router.get("/api/weather/point")
    async def point(lat: float, lon: float, who=viewer):
        """The weather now and the next days at a point."""
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark: nothing is fetched from outside.")
        try:
            return await w.point(lat, lon)
        except W.WeatherError as e:
            raise HTTPException(502, str(e))
