"""Weather from the internet, for the Weather plugin: a rain radar layer for the map and the warnings in force.

This is the one part of MeshFu that asks the internet, so it is a plugin that is OFF until an administrator
switches it on. The server does the asking and hands the answers to the pages, so a phone that reaches only this
server still gets them when the server has a way out (for example a cellular modem).

What leaves the machine: the map squares of the radar being looked at, and the areas whose warnings are wanted
(two-letter codes an administrator typed in). No position, no node, no name.

A plugin on interface version 2: everything it fetches goes through ctx.fetch, to the hosts in its manifest and
never while MeshFu is dark; its map layers are offered with ctx.overlay and listed under its name in Layers.
"""
import asyncio, hashlib, json, os, time, urllib.parse

from fastapi import Body, HTTPException, Response

AGENT = "MeshFu (weather layer)"
RADARS = {
    "iem": {"name": "United States radar (NEXRAD, Iowa Environmental Mesonet)", "maxzoom": 10,
            "credit": "Radar: NEXRAD via Iowa Environmental Mesonet"},
    "rainviewer": {"name": "World radar (RainViewer)", "maxzoom": 7, "credit": "Radar: RainViewer"},
}
KEEP_S = 300


class WeatherError(Exception):
    pass


CTX = None                                  # the plugin's ctx, set in setup()
WET_MM = 0.1                                # rain or snow in 15 minutes worth a warning (mm of water)


def _get(url, timeout=20, max_bytes=8 * 1024 * 1024):
    status, _h, body = CTX.fetch(url, headers={"Accept": "*/*"}, timeout=timeout, max_bytes=max_bytes)
    if status >= 400:
        raise WeatherError("%s answered %s" % (urllib.parse.urlsplit(url).hostname, status))
    return body


class Weather:
    def __init__(self, ctx):
        self.ctx, self.db = ctx, ctx.db()
        self._tiles, self._frame, self._alerts = {}, (0, None), {}
        self.db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
        if not self.db.execute("SELECT 1 FROM kv WHERE key='conf'").fetchone():
            try:
                old = self.db.execute("SELECT value FROM adopted WHERE name='weather'").fetchone()
            except Exception:
                old = None
            if old:
                self.db.execute("INSERT INTO kv (key, value) VALUES ('conf', ?)", (old[0],))

    def conf(self):
        row = self.db.execute("SELECT value FROM kv WHERE key='conf'").fetchone()
        c = json.loads(row[0]) if row else {}
        return {"radar": c.get("radar") if c.get("radar") in RADARS else "iem", "forecast": c.get("forecast") if c.get("forecast") in ("open-meteo", "nws") else "open-meteo",
                "areas": [a.upper() for a in c.get("areas") or [] if isinstance(a, str) and len(a) == 2 and a.isalpha()][:8]}

    def forget(self):
        """Settings changed: drop what was fetched under the old ones."""
        self._alerts, self._tiles = {}, {}

    def set_conf(self, body):
        c = self.conf()
        if "radar" in body:
            if body["radar"] not in RADARS:
                raise WeatherError("Unknown radar source.")
            c["radar"] = body["radar"]
        if "forecast" in body:
            if body["forecast"] not in ("open-meteo", "nws"):
                raise WeatherError("Unknown forecast service.")
            c["forecast"] = body["forecast"]
        if "areas" in body:
            areas = [str(a).strip().upper() for a in body["areas"] or [] if str(a).strip()]
            if any(len(a) != 2 or not a.isalpha() for a in areas) or len(areas) > 8:
                raise WeatherError("An area must be a two-letter state or marine code, for example KS. Up to eight areas are allowed.")
            c["areas"] = areas
        self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))
        self.forget()
        return c

    async def tile(self, z, x, y):
        c = self.conf()["radar"]
        if not (0 <= z <= RADARS[c]["maxzoom"] and 0 <= x < 2 ** z and 0 <= y < 2 ** z):
            raise WeatherError("No radar available at that zoom level.")
        now, key = time.time(), (c, z, x, y)
        hit = self._tiles.get(key)
        if hit and now - hit[0] < KEEP_S:
            return hit[1]
        try:
            if c == "iem":
                url = "https://mesonet.agron.iastate.edu/cache/tile.py/1.0.0/nexrad-n0q-900913/%d/%d/%d.png" % (z, x, y)
            else:
                if now - self._frame[0] > KEEP_S or not self._frame[1]:
                    d = json.loads(await asyncio.to_thread(_get, "https://api.rainviewer.com/public/weather-maps.json"))
                    self._frame = (now, d["host"] + d["radar"]["past"][-1]["path"])
                url = "%s/256/%d/%d/%d/2/1_1.png" % (self._frame[1], z, x, y)
            data = await asyncio.to_thread(_get, url)
        except Exception as e:
            raise WeatherError("Could not fetch the radar image: %s" % e)
        if len(self._tiles) > 600:
            for k in sorted(self._tiles, key=lambda k: self._tiles[k][0])[:200]:
                del self._tiles[k]
        self._tiles[key] = (now, data)
        return data

    async def wind(self, bounds):
        """Wind now over the area shown, as arrows: GeoJSON lines pointing the way the wind blows, colored by speed.
        The area is rounded outward to whole steps, so what is asked for is a coarse grid, never an exact place."""
        w, s_, e, n = [float(b) for b in bounds]
        if e - w >= 360:                                     # zoomed out past the whole world (the map gives -200..200): the world once
            w, e = -180.0, 180.0
        span = max(e - w, n - s_, 0.01)
        step = next((st for st in (0.1, 0.25, 0.5, 1, 2, 5, 10, 20) if span / st <= 9), 40)
        import math
        w, s_, e, n = math.floor(w / step) * step, max(-85, math.floor(s_ / step) * step), math.ceil(e / step) * step, min(85, math.ceil(n / step) * step)
        key = ("wind", round(w, 3), round(s_, 3), round(e, 3), round(n, 3))
        hit = self._alerts.get(key)
        if hit and time.time() - hit[0] < 900:
            return hit[1]
        pts = [(round(s_ + j * step, 3), round(((w + i * step + 180) % 360) - 180, 3)) for j in range(int(round((n - s_) / step)) + 1) for i in range(int(round((e - w) / step)) + 1)][:150]
        url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&current=wind_speed_10m,wind_direction_10m,wind_gusts_10m,temperature_2m&wind_speed_unit=ms"
               % (",".join(str(p[0]) for p in pts), ",".join(str(p[1]) for p in pts)))
        try:
            d = json.loads(await asyncio.to_thread(_get, url))
        except Exception as e:
            raise WeatherError("The wind forecast could not be fetched: %s" % e)
        rows = d if isinstance(d, list) else [d]
        feats, size = [], step * 0.38
        for (lat, lon), r in zip(pts, rows):
            c = (r or {}).get("current") or {}
            sp, di = c.get("wind_speed_10m"), c.get("wind_direction_10m")
            if sp is None or di is None:
                continue
            to = math.radians((di + 180) % 360)                 # the direction is where the wind comes FROM; the arrow points where it goes
            k = 1 / max(0.2, math.cos(math.radians(lat)))
            tip = (lon + size * math.sin(to) * k, lat + size * math.cos(to))
            tail = (lon - size * math.sin(to) * k, lat - size * math.cos(to))
            barb = lambda turn: (tip[0] + size * 0.5 * math.sin(to + turn) * k, tip[1] + size * 0.5 * math.cos(to + turn))
            color = "#3b82f6" if sp < 4 else "#16a34a" if sp < 8 else "#d97706" if sp < 14 else "#dc2626" if sp < 20 else "#7e22ce"
            feats.append({"type": "Feature", "properties": {"color": color, "ms": sp, "from": di, "gust": c.get("wind_gusts_10m"), "temp_c": c.get("temperature_2m")},
                          "geometry": {"type": "MultiLineString", "coordinates": [[tail, tip], [barb(math.radians(150)), tip, barb(math.radians(-150))]]}})
        out = {"type": "FeatureCollection", "features": feats}
        self._keep(key, out)
        return out

    def _keep(self, key, out):
        """Keep an answer. Answers older than the longest keep time (an hour) are dropped once there are many, so
        places and views asked for once do not pile up for as long as the server runs."""
        now = time.time()
        if len(self._alerts) > 300:
            areas = set(self.conf()["areas"])
            kept = {k: v for k, v in list(self._alerts.items()) if k in areas or now - v[0] < 3600}
            if len(kept) > 300:                              # still too many within the hour: the oldest go
                for k in sorted((k for k in kept if k not in areas), key=lambda k: kept[k][0])[:len(kept) - 200]:
                    del kept[k]
            self._alerts = kept
        self._alerts[key] = (now, out)

    async def point(self, lat, lon):
        """Weather now and for the next two days at a point, rounded to a tenth of a degree (about 10 km) before it is asked for."""
        lat, lon = round(float(lat), 1), round(float(lon), 1)
        key = ("point", lat, lon)
        hit = self._alerts.get(key)
        if hit and time.time() - hit[0] < 900:
            return hit[1]
        if self.conf()["forecast"] == "nws":
            out = await self._point_nws(lat, lon)
            self._keep(key, out)
            return out
        url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&current=temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,"
               "wind_speed_10m,wind_direction_10m,wind_gusts_10m&hourly=temperature_2m,precipitation,precipitation_probability,wind_speed_10m,wind_gusts_10m,weather_code"
               "&daily=temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max,weather_code&forecast_days=3&wind_speed_unit=ms&timezone=auto" % (lat, lon))
        try:
            d = json.loads(await asyncio.to_thread(_get, url))
        except Exception as e:
            raise WeatherError("The forecast could not be fetched: %s" % e)
        out = {"lat": lat, "lon": lon, "current": d.get("current"), "hourly": d.get("hourly"), "daily": d.get("daily"), "zone": d.get("timezone"), "t": time.time(), "source": "Open-Meteo"}
        self._keep(key, out)
        return out

    async def soon(self, lat, lon):
        """Rain or snow in the next three hours at a point, in 15-minute steps (Open-Meteo's minutely_15: measured
        steps in Central Europe and North America, worked out from hourly figures elsewhere). Rounded to 0.05° first."""
        lat, lon = round(float(lat) * 20) / 20, round(float(lon) * 20) / 20
        key = ("soon", lat, lon)
        hit = self._alerts.get(key)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&minutely_15=precipitation&forecast_minutely_15=12&timezone=UTC" % (lat, lon))
        try:
            d = json.loads(await asyncio.to_thread(_get, url))
            m = d["minutely_15"]
        except Exception as e:
            raise WeatherError("The forecast could not be fetched: %s" % (str(e)[:120]))
        import calendar
        now, steps = time.time(), []
        for when, mm in zip(m.get("time") or [], m.get("precipitation") or []):
            t0 = calendar.timegm(time.strptime(when, "%Y-%m-%dT%H:%M"))
            if t0 + 900 > now:
                steps.append({"t": t0, "mm": mm})
        wet = [s for s in steps if (s["mm"] or 0) >= WET_MM]
        out = {"lat": lat, "lon": lon, "t": now, "steps": steps, "wet_now": bool(steps) and (steps[0]["mm"] or 0) >= WET_MM,
               "starts": wet[0]["t"] if wet else None, "most_mm": max([s["mm"] or 0 for s in steps] or [0]), "source": "Open-Meteo"}
        self._keep(key, out)
        return out

    def solar(self, lat, lon):
        """Sunshine reaching the ground each day (shortwave radiation, MJ per square metre), the last three days and the
        next two, from Open-Meteo, for the Telemetry plugin's power forecast. Rounded to 0.1°; kept an hour."""
        if self.ctx.dark():
            raise WeatherError("MeshFu is dark: nothing is fetched from outside.")
        lat, lon = round(float(lat), 1), round(float(lon), 1)
        key = ("solar", lat, lon)
        hit = self._alerts.get(key)
        if hit and time.time() - hit[0] < 3600:
            return hit[1]
        url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&daily=shortwave_radiation_sum,sunrise,sunset&past_days=3&forecast_days=2&timezone=auto" % (lat, lon))
        try:
            d = json.loads(_get(url))
            day = d["daily"]
        except Exception as e:
            raise WeatherError("The forecast could not be fetched: %s" % (str(e)[:120]))
        out = {"lat": lat, "lon": lon, "zone": d.get("timezone"), "source": "Open-Meteo", "t": time.time(),
               "days": [{"date": dt, "mj_m2": mj, "sunrise": rise, "sunset": set_} for dt, mj, rise, set_ in zip(day["time"], day["shortwave_radiation_sum"], day.get("sunrise") or [], day.get("sunset") or [])]}
        self._keep(key, out)
        return out

    SKY = {0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog", 48: "Freezing fog", 51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
           56: "Freezing drizzle", 57: "Freezing drizzle", 61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain", 67: "Heavy freezing rain", 71: "Light snow", 73: "Snow",
           75: "Heavy snow", 77: "Snow grains", 80: "Light showers", 81: "Showers", 82: "Heavy showers", 85: "Snow showers", 86: "Heavy snow showers", 95: "Thunderstorm",
           96: "Thunderstorm with hail", 99: "Thunderstorm with heavy hail"}

    async def hourly(self, lat, lon):
        """The next 24 hours, hour by hour, at one place. The place is given to the forecast service to a hundredth of a
        degree (about 1 km): forecast models are no finer than that, so a closer position would change nothing."""
        lat, lon = round(float(lat), 2), round(float(lon), 2)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise WeatherError("That is not a place on the map.")
        key = ("hourly", self.conf()["forecast"], lat, lon)
        hit = self._alerts.get(key)
        if hit and time.time() - hit[0] < 900:
            return hit[1]
        rows = []
        if self.conf()["forecast"] == "nws":
            try:
                meta = json.loads(await asyncio.to_thread(_get, "https://api.weather.gov/points/%s,%s" % (lat, lon)))
                periods = json.loads(await asyncio.to_thread(_get, meta["properties"]["forecastHourly"]))["properties"]["periods"]
            except Exception as e:
                raise WeatherError("The National Weather Service forecast could not be fetched (it covers the United States only): %s" % (str(e)[:120]))
            compass = {n: i * 22.5 for i, n in enumerate("N NNE NE ENE E ESE SE SSE S SSW SW WSW W WNW NW NNW".split())}
            for p in periods[:24]:
                nums = [float(x) for x in str(p.get("windSpeed") or "").replace("to", " ").split() if x.replace(".", "").isdigit()]
                rows.append({"time": p["startTime"][:16], "temp_c": (p["temperature"] - 32) * 5 / 9 if p.get("temperatureUnit") == "F" else p.get("temperature"), "feels_c": None,
                             "chance": (p.get("probabilityOfPrecipitation") or {}).get("value"), "precip_mm": None, "wind_ms": max(nums) * 0.44704 if nums else None, "gust_ms": None,
                             "from": compass.get(p.get("windDirection")), "sky": p.get("shortForecast") or "", "humidity": (p.get("relativeHumidity") or {}).get("value")})
            zone, source = meta["properties"].get("timeZone"), "US National Weather Service"
        else:
            url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&hourly=temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,precipitation_probability,"
                   "wind_speed_10m,wind_gusts_10m,wind_direction_10m,weather_code&forecast_hours=24&wind_speed_unit=ms&timezone=auto" % (lat, lon))
            try:
                d = json.loads(await asyncio.to_thread(_get, url))
                h = d["hourly"]
            except Exception as e:
                raise WeatherError("The forecast could not be fetched: %s" % (str(e)[:120]))
            col = lambda name, i: (h.get(name) or [None] * (i + 1))[i]
            for i, t in enumerate(h["time"][:24]):
                rows.append({"time": t, "temp_c": col("temperature_2m", i), "feels_c": col("apparent_temperature", i), "chance": col("precipitation_probability", i), "precip_mm": col("precipitation", i),
                             "wind_ms": col("wind_speed_10m", i), "gust_ms": col("wind_gusts_10m", i), "from": col("wind_direction_10m", i), "sky": self.SKY.get(col("weather_code", i), ""),
                             "humidity": col("relative_humidity_2m", i)})
            zone, source = d.get("timezone"), "Open-Meteo"
        out = {"lat": lat, "lon": lon, "zone": zone, "source": source, "t": time.time(), "hours": rows}
        self._keep(key, out)
        return out

    async def _point_nws(self, lat, lon):
        """The same answer shape from the US National Weather Service (hourly forecast for the grid square the point is in)."""
        try:
            meta = json.loads(await asyncio.to_thread(_get, "https://api.weather.gov/points/%s,%s" % (lat, lon)))
            hours = json.loads(await asyncio.to_thread(_get, meta["properties"]["forecastHourly"]))["properties"]["periods"]
        except Exception as e:
            raise WeatherError("The National Weather Service forecast could not be fetched (it covers the United States only): %s" % (str(e)[:120]))
        compass = {n: i * 22.5 for i, n in enumerate("N NNE NE ENE E ESE SE SSE S SSW SW WSW W WNW NW NNW".split())}
        c_of = lambda p: (p["temperature"] - 32) * 5 / 9 if p.get("temperatureUnit") == "F" else p.get("temperature")

        def ms_of(p):
            nums = [float(x) for x in str(p.get("windSpeed") or "").replace("to", " ").split() if x.replace(".", "").isdigit()]
            return max(nums) * 0.44704 if nums else None
        first, days = hours[0], {}
        for p in hours[:72]:
            d = days.setdefault(p["startTime"][:10], {"t": [], "w": []})
            d["t"].append(c_of(p))
            d["w"].append(ms_of(p) or 0)
        names = sorted(days)[:3]
        return {"lat": lat, "lon": lon, "zone": meta["properties"].get("timeZone"), "t": time.time(), "source": "US National Weather Service",
                "current": {"temperature_2m": c_of(first), "apparent_temperature": None, "relative_humidity_2m": (first.get("relativeHumidity") or {}).get("value"), "precipitation": None,
                            "wind_speed_10m": ms_of(first), "wind_direction_10m": compass.get(first.get("windDirection"), 0), "wind_gusts_10m": None, "summary": first.get("shortForecast")},
                "hourly": None,
                "daily": {"time": names, "temperature_2m_min": [min(days[n]["t"]) for n in names], "temperature_2m_max": [max(days[n]["t"]) for n in names],
                          "precipitation_sum": [None for _ in names], "wind_speed_10m_max": [max(days[n]["w"]) for n in names]}}

    async def wildfires(self):
        """Current wildfire perimeters and incident points in the United States (National Interagency Fire Center), as GeoJSON."""
        hit = self._alerts.get("fires")
        if hit and time.time() - hit[0] < 1800:
            return hit[1]
        base = "https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/"
        try:
            per = json.loads(await asyncio.to_thread(_get, base + "WFIGS_Interagency_Perimeters_Current/FeatureServer/0/query?where=1%3D1&outFields=poly_IncidentName,attr_IncidentSize,"
                                                                    "attr_PercentContained,poly_DateCurrent&geometryPrecision=4&maxAllowableOffset=0.002&resultRecordCount=1500&f=geojson", 60))
            pts = json.loads(await asyncio.to_thread(_get, base + "WFIGS_Incident_Locations_Current/FeatureServer/0/query?where=IncidentTypeCategory%3D%27WF%27&outFields=IncidentName,IncidentSize,"
                                                                    "PercentContained&resultRecordCount=2000&f=geojson", 60))
        except Exception as e:
            if hit:
                return hit[1]
            raise WeatherError("Wildfire data could not be fetched: %s" % (str(e)[:120] or e.__class__.__name__))
        feats = []
        for f in per.get("features") or []:
            p = f.get("properties") or {}
            if f.get("geometry"):
                feats.append({"type": "Feature", "geometry": f["geometry"], "properties": {"name": p.get("poly_IncidentName"), "acres": p.get("attr_IncidentSize"), "contained": p.get("attr_PercentContained"), "color": "#dc2626"}})
        for f in pts.get("features") or []:
            p = f.get("properties") or {}
            if f.get("geometry"):
                feats.append({"type": "Feature", "geometry": f["geometry"], "properties": {"name": p.get("IncidentName"), "acres": p.get("IncidentSize"), "contained": p.get("PercentContained"), "color": "#ea580c"}})
        out = {"type": "FeatureCollection", "features": feats}
        self._keep("fires", out)
        return out

    async def alerts(self):
        """The warnings in force for the chosen areas (US National Weather Service), worst first."""
        out, problems, failed, now = [], [], [], time.time()
        for area in self.conf()["areas"]:
            hit = self._alerts.get(area)
            if not hit or now - hit[0] > KEEP_S:
                try:
                    d = json.loads(await asyncio.to_thread(_get, "https://api.weather.gov/alerts/active?area=" + urllib.parse.quote(area)))
                    rows = []
                    for f in d.get("features") or []:
                        p = f.get("properties") or {}
                        rows.append({"id": p.get("id"), "area": area, "event": p.get("event"), "severity": p.get("severity"), "urgency": p.get("urgency"),
                                     "headline": p.get("headline"), "where": p.get("areaDesc"), "ends": p.get("ends") or p.get("expires"),
                                     "text": (p.get("description") or "")[:4000], "what_to_do": (p.get("instruction") or "")[:2000], "shape": f.get("geometry")})
                    hit = self._alerts[area] = (now, rows)
                except Exception as e:
                    problems.append("%s: %s" % (area, e))
                    failed.append({"area": area, "reason": str(e), "since": hit[0] if hit else None})
                    # the last list is shown, without the warnings that have ended since it was fetched
                    hit = (hit[0], [r for r in hit[1] if not _ended(r.get("ends"), now)]) if hit else (0, [])
            out += hit[1]
        order = {"Extreme": 0, "Severe": 1, "Moderate": 2, "Minor": 3}
        out.sort(key=lambda a: order.get(a["severity"], 4))
        return {"alerts": out, "problems": problems, "failed": failed, "t": now}


def _ended(iso, now):
    """Whether a warning's end time (ISO 8601, as the National Weather Service gives it) is past. No time: not ended."""
    if not iso:
        return False
    try:
        import datetime as dt
        d = dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)).timestamp() < now
    except ValueError:
        return False
