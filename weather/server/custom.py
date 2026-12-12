"""Weather maps an administrator adds: map tiles (XYZ) or a map service (WMS), drawn on the map like the plugin's own
layers, and for some of them a loop of the past hours.

What is kept for each source: its name, its address, the credit and legend it asks for, how often it changes, how
often it may be asked, and (sealed with MeshFu's own key, never shown again) a key the address needs. Presets fill
the form for services whose terms were read; the administrator still adds each one.

What leaves the machine: the map squares being looked at (as for every map layer), the key the service was given
for, and the times of the frames asked for. Nothing is fetched while MeshFu is dark: what was fetched before is
shown, nothing else. Weather is never kept for use offline (it is stale within the hour); frames of a loop are kept
only while they are among the service's past frames.

Every host an address names must be allowed: the plugin's own hosts, the optional hosts of the presets, or the
optional permission for any address. Each source has its own limit of requests a minute, below what its service
allows.
"""
import base64, datetime as dt, hashlib, ipaddress, json, math, os, re, socket, threading, time, urllib.parse
from collections import deque

from .weather import WeatherError

KINDS = ("xyz", "wms")
LOOPS = ("none", "wms", "rainviewer")
NAMES = re.compile(r"[A-Za-z0-9_.:,\- ]{1,200}")
RV_PATH = re.compile(r"/v2/radar/[A-Za-z0-9]{4,40}")
WMS_KEYS = {"service", "version", "request", "layers", "styles", "format", "transparent", "crs", "srs", "width", "height", "bbox", "time"}
MAX_FRAMES = {"xyz": 7, "wms": 12}            # map tiles cost a request each, a map service one picture a frame
MAX_TILES = {"xyz": 12, "wms": 36}             # squares in one loop picture
TERMS_RV = "https://www.rainviewer.com/api.html"

# Presets: each from the service's own terms (read 2026-12-11). Credits as the services ask for them.
PRESETS = [
    {"preset": "rainviewer", "group": "RainViewer", "name": "World radar, past 2 hours (RainViewer)", "kind": "xyz",
     "url": "https://tilecache.rainviewer.com/{time}/256/{z}/{x}/{y}/2/1_1.png", "loop": "rainviewer", "loop_h": 2, "maxzoom": 7, "minzoom": 0,
     "refresh_s": 600, "rate": 80, "opacity": 0.6, "credit": "Weather data by RainViewer (rainviewer.com)", "legend": "",
     "terms": "Free for personal, educational and small community use, with this credit. No more than 100 requests a minute from one address. Zoom level 7 at most.",
     "terms_url": TERMS_RV},
    {"preset": "nowcoast_radar", "group": "NOAA nowCOAST", "name": "United States radar (NOAA nowCOAST)", "kind": "wms",
     "url": "https://nowcoast.noaa.gov/geoserver/observations/weather_radar/ows", "layers": "base_reflectivity_mosaic", "loop": "wms", "loop_h": 2,
     "maxzoom": 12, "minzoom": 0, "refresh_s": 300, "rate": 120, "opacity": 0.6, "credit": "Radar: NOAA nowCOAST",
     "legend": "https://nowcoast.noaa.gov/geoserver/observations/weather_radar/ows?service=WMS&version=1.3.0&request=GetLegendGraphic&format=image/png&width=272&height=21&layer=conus_base_reflectivity_mosaic",
     "terms": "United States government data: public domain, no fees and no access limits, as the service itself states.",
     "terms_url": "https://nowcoast.noaa.gov/"},
    {"preset": "geomet_rain", "group": "Environment Canada", "name": "North America radar, rain (Environment Canada)", "kind": "wms",
     "url": "https://geo.weather.gc.ca/geomet", "layers": "RADAR_1KM_RRAI", "loop": "wms", "loop_h": 2, "maxzoom": 11, "minzoom": 0,
     "refresh_s": 360, "rate": 60, "opacity": 0.6, "credit": "Data Source: Environment and Climate Change Canada",
     "legend": "https://geo.weather.gc.ca/geomet?version=1.3.0&service=WMS&request=GetLegendGraphic&sld_version=1.1.0&layer=RADAR_1KM_RRAI&format=image/png",
     "terms": "Open Government Licence (Canada): free, no key, with this credit. Their usage policy asks to be contacted above about one request a second on average, and forbids downloading map tiles in bulk.",
     "terms_url": "https://eccc-msc.github.io/open-data/usage-policy/readme_en/"},
    {"preset": "geomet_snow", "group": "Environment Canada", "name": "North America radar, snow (Environment Canada)", "kind": "wms",
     "url": "https://geo.weather.gc.ca/geomet", "layers": "RADAR_1KM_RSNO", "loop": "wms", "loop_h": 2, "maxzoom": 11, "minzoom": 0,
     "refresh_s": 360, "rate": 60, "opacity": 0.6, "credit": "Data Source: Environment and Climate Change Canada",
     "legend": "https://geo.weather.gc.ca/geomet?version=1.3.0&service=WMS&request=GetLegendGraphic&sld_version=1.1.0&layer=RADAR_1KM_RSNO&format=image/png",
     "terms": "Open Government Licence (Canada): free, no key, with this credit. Their usage policy asks to be contacted above about one request a second on average, and forbids downloading map tiles in bulk.",
     "terms_url": "https://eccc-msc.github.io/open-data/usage-policy/readme_en/"},
] + [
    {"preset": "owm_" + lid.split("_")[0], "group": "OpenWeatherMap", "name": name + " (OpenWeatherMap)", "kind": "xyz",
     "url": "https://tile.openweathermap.org/map/%s/{z}/{x}/{y}.png?appid={key}" % lid, "loop": "none", "loop_h": 2, "maxzoom": 9, "minzoom": 0,
     "refresh_s": 1800, "rate": 50, "opacity": 0.6, "credit": "Weather data © OpenWeather (CC BY-SA 4.0)", "legend": "", "needs_key": True,
     "terms": "Needs a key from a free OpenWeather account: 60 requests a minute and a million a month. Licensed CC BY-SA 4.0 (data under ODbL), with credit. Current maps only: past frames are a paid service.",
     "terms_url": "https://openweathermap.org/price"}
    for lid, name in (("precipitation_new", "Precipitation"), ("clouds_new", "Clouds"), ("temp_new", "Temperature"), ("wind_new", "Wind speed"), ("pressure_new", "Pressure"))
]
PRESET_HOSTS = ("geo.weather.gc.ca", "tile.openweathermap.org")


def tile_bounds(z, x, y):
    """west, south, east, north of a map square, in web-mercator metres."""
    half, size = 20037508.342789244, 40075016.68557849 / (2 ** z)
    return (-half + x * size, half - (y + 1) * size, -half + (x + 1) * size, half - y * size)


def bbox_text(w, s, e, n):
    return "%.6f,%.6f,%.6f,%.6f" % (w, s, e, n)


def image_type(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def not_a_picture(data):
    # what the service said is not shown: it can be any page, also one from a machine that is not meant to be seen
    looks = "an error page or a text" if data[:1] in (b"<", b"{", b"[") or data[:200].isascii() else "an unknown kind of file"
    return WeatherError("The service answered with something other than a picture (%s, %d bytes). Check the address and the layer names." % (looks, len(data)))


INTERNAL = (ipaddress.ip_network("100.64.0.0/10"),)


def internal_host(host):
    """Whether a host is this machine or a private network: a loopback, private, link-local, shared (CGNAT) or
    otherwise not public address, or a name that resolves to one. A name that cannot be resolved is not refused here:
    the request itself then fails."""
    def bad(a):
        ip = ipaddress.ip_address(a.split("%")[0])
        ip = ip.ipv4_mapped or ip if ip.version == 6 else ip
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_reserved or ip.is_multicast or (ip.version == 4 and any(ip in n for n in INTERNAL))
    host = host.strip("[]")
    try:
        return bad(host)
    except ValueError:
        pass
    try:
        return any(bad(i[4][0]) for i in socket.getaddrinfo(host, None))
    except (OSError, ValueError, UnicodeError):
        return False


def parse_time(text):
    t = text.strip().replace("Z", "+00:00")
    d = dt.datetime.fromisoformat(t)
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.timestamp()


def parse_period(text):
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?", text.strip())
    if not m or not any(m.groups()):
        raise ValueError(text)
    d, h, mi, s = (float(g or 0) for g in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def expand_times(value, hours):
    """A WMS time dimension ("t1,t2,..." or "start/end/period", or a list of both) as (seconds, the text to send),
    the last `hours` before the latest one, oldest first."""
    found = {}
    for item in [i.strip() for i in value.split(",") if i.strip()][-5000:]:
        try:
            if "/" in item:
                a, b, p = (item.split("/") + ["", ""])[:3]
                start, end, step = parse_time(a), parse_time(b), parse_period(p) if p else 0
                if step < 60:
                    continue
                t, n = end, 0
                while t >= start and n < 2000 and t >= end - hours * 3600 - 1:
                    found[t] = dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    t, n = t - step, n + 1
            else:
                found[parse_time(item)] = item
        except (ValueError, OverflowError):
            continue
    if not found:
        return []
    last = max(found)
    return [(t, found[t]) for t in sorted(found) if t >= last - hours * 3600 - 1]


def thin(frames, most):
    """At most `most` frames, spread evenly over the span, the latest always kept."""
    if len(frames) <= most:
        return frames
    step = (len(frames) - 1) / (most - 1)
    keep = sorted({len(frames) - 1 - round(i * step) for i in range(most)})
    return [frames[i] for i in keep]


def time_dimension(xml_bytes, layer):
    """The time dimension of a layer in a WMS GetCapabilities answer: its own, a parent's, or (for a group) the first
    one below it. None if there is none."""
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml_bytes)
    tag = lambda el: el.tag.rsplit("}", 1)[-1]
    parent = {c: p for p in root.iter() for c in p}

    def dim(el):
        for c in el:
            if tag(c) in ("Dimension", "Extent") and (c.get("name") or "").lower() == "time" and (c.text or "").strip():
                return c.text.strip()
        return None
    for el in root.iter():
        if tag(el) != "Layer":
            continue
        name = next((c.text for c in el if tag(c) == "Name"), None)
        if (name or "").strip() != layer:
            continue
        up = el
        while up is not None:
            d = dim(up)
            if d:
                return d
            up = parent.get(up)
            up = up if up is not None and tag(up) == "Layer" else None
        for sub in el.iter():
            if sub is not el and tag(sub) == "Layer" and dim(sub):
                return dim(sub)
        return None
    return None


class Limit:
    """Requests a minute to each host, so a busy map never asks a service more often than it allows."""

    def __init__(self):
        self.seen, self.lock = {}, threading.Lock()

    def take(self, host, per_min, wait=0.0):
        end = time.monotonic() + wait
        while True:
            with self.lock:
                q = self.seen.setdefault(host, deque())
                now = time.monotonic()
                while q and now - q[0] > 60:
                    q.popleft()
                if len(q) < max(1, per_min):
                    q.append(now)
                    return
                free_at = q[0] + 60.05
            if free_at > end:
                raise WeatherError("%s was asked as often as it allows this minute. Try again shortly." % host)
            time.sleep(min(1.0, max(0.05, free_at - time.monotonic())))


class Sources:
    def __init__(self, ctx, db, get, cache_dir):
        self.ctx, self.db, self.get, self.cache = ctx, db, get, cache_dir
        self.limit, self._lock = Limit(), threading.Lock()
        self._frames = {}                       # source id -> (when, [(seconds, value)])

    # ---- kept settings
    def all(self):
        row = self.db.execute("SELECT value FROM kv WHERE key='sources'").fetchone()
        return json.loads(row[0]) if row else []

    def _save(self, rows):
        self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('sources', ?)", (json.dumps(rows),))

    def one(self, sid):
        for s in self.all():
            if s["id"] == sid:
                return s
        raise KeyError(sid)

    def named(self, host):
        """Whether a grant names the host itself (the plugin's own hosts, the presets' hosts), not only "any address"."""
        return any(g.split("?", 1)[0].startswith("internet:fetch@") and host in [h.strip() for h in g.split("?", 1)[0][len("internet:fetch@"):].split(",")]
                   for g in self.ctx.granted())

    def allowed(self, host):
        """Whether this plugin may fetch from the host now (its own hosts, an optional list, or any address)."""
        for g in self.ctx.granted():
            g = g.split("?", 1)[0]
            if g in ("internet:fetch", "internet:fetch@all"):
                return True
            if g.startswith("internet:fetch@") and host in [h.strip() for h in g[len("internet:fetch@"):].split(",")]:
                return True
        return False

    def public(self, s, admin):
        out = {k: s.get(k) for k in ("id", "name", "kind", "loop", "loop_h", "opacity", "minzoom", "maxzoom", "refresh_s", "credit", "preset")}
        out.update(host=s["host"], key_set=bool(s.get("key")), legend=bool(s.get("legend") or s["kind"] == "wms"), allowed=self.allowed(s["host"]))
        if admin:
            out.update({k: s.get(k) for k in ("url", "layers", "style", "rate")}, legend_url=s.get("legend") or "")
        return out

    def clean(self, body, old=None):
        """A source from what the form sent, checked; a key typed in is sealed, an empty one keeps the saved key."""
        b = dict(old or {}, **{k: v for k, v in body.items() if k not in ("id", "host", "key")})
        name = " ".join(str(b.get("name") or "").split())[:80]
        if not name:
            raise WeatherError("Enter a source name.")
        kind = b.get("kind")
        if kind not in KINDS:
            raise WeatherError("Choose map tiles (XYZ) or a map service (WMS).")
        url = str(b.get("url") or "").strip()
        bare = urllib.parse.urlsplit(url)
        if bare.scheme not in ("http", "https") or not bare.hostname or "{" in bare.netloc or len(url) > 1000:
            raise WeatherError("The address must start with https:// or http:// and name its host without any {…} in it.")
        fields = set(re.findall(r"\{(\w+)\}", url))
        allowed = {"z", "x", "y", "time", "key"} if kind == "xyz" else {"key"}
        if fields - allowed:
            said = (", ".join("{%s}" % f for f in sorted(fields - allowed)), ", ".join("{%s}" % f for f in sorted(allowed)))
            raise WeatherError(("These places are not known in a map tiles address: %s. Allowed: %s." if kind == "xyz" else
                                "These places are not known in a map service address: %s. Allowed: %s.") % said)
        layers, style = str(b.get("layers") or "").strip(), str(b.get("style") or "").strip()
        if kind == "xyz":
            if not {"z", "x", "y"} <= fields:
                raise WeatherError("A map tiles address needs {z}, {x} and {y}.")
            layers = style = ""
        else:
            base, _, query = url.partition("?")
            keep = []
            for part in [p for p in query.split("&") if p]:
                k, _, v = part.partition("=")
                if k.lower() in WMS_KEYS:
                    if k.lower() == "layers" and not layers:
                        layers = urllib.parse.unquote_plus(v)
                    continue
                keep.append(part)
            url = base + ("?" + "&".join(keep) if keep else "")
            if not layers or not NAMES.fullmatch(layers) or (style and not NAMES.fullmatch(style)):
                raise WeatherError("A map service needs the names of its layers (letters, digits, and _ . : , -), separated by commas.")
        loop = b.get("loop") or "none"
        if loop not in LOOPS:
            raise WeatherError("Unknown loop type.")
        if loop == "wms" and kind != "wms":
            raise WeatherError("Times from a map service are for a map service (WMS) source.")
        if loop == "rainviewer" and (kind != "xyz" or bare.hostname != "tilecache.rainviewer.com" or "time" not in fields):
            raise WeatherError("RainViewer's past frames are for a RainViewer map tiles address with {time} in it.")
        if "time" in fields and loop != "rainviewer":
            raise WeatherError("An address with {time} needs RainViewer's past frames.")

        def num(k, lo, hi, default, conv=float):
            said = {"opacity": "Opacity is a number between 0.1 and 1.", "minzoom": "Zoom levels are numbers from 0 to 22.", "maxzoom": "Zoom levels are numbers from 0 to 22.",
                    "refresh_s": "Refresh is from 1 minute to 24 hours.", "rate": "Requests a minute are a number from 1 to 600.", "loop_h": "A loop covers 1 to 6 hours."}[k]
            try:
                v = conv(float(b.get(k, default)))
            except (TypeError, ValueError, OverflowError):
                raise WeatherError(said)
            if not lo <= v <= hi:
                raise WeatherError(said)
            return v
        minzoom, maxzoom = num("minzoom", 0, 22, 0, int), num("maxzoom", 0, 22, 10, int)
        if minzoom > maxzoom:
            raise WeatherError("The smallest zoom level is above the largest.")
        credit = " ".join(str(b.get("credit") or "").split())[:160]
        if not credit:
            raise WeatherError("Give the credit the service asks for (at least its name).")
        legend = str(b.get("legend") or "").strip()
        if legend and (urllib.parse.urlsplit(legend).scheme not in ("http", "https") or not urllib.parse.urlsplit(legend).hostname or len(legend) > 1000):
            raise WeatherError("The legend must be a picture's address, starting with https:// or http://.")
        out = {"id": (old or {}).get("id") or "c_" + hashlib.sha256(("%s%s" % (name, time.time())).encode()).hexdigest()[:8],
               "name": name, "kind": kind, "url": url, "layers": layers, "style": style, "loop": loop, "loop_h": num("loop_h", 1, 6, 2, int),
               "opacity": round(num("opacity", 0.1, 1, 0.6), 2), "minzoom": minzoom, "maxzoom": maxzoom, "refresh_s": num("refresh_s", 60, 86400, 600, int),
               "rate": num("rate", 1, 600, 60, int), "credit": credit, "legend": legend, "host": bare.hostname.lower(),
               "preset": b.get("preset") if any(p["preset"] == b.get("preset") for p in PRESETS) else None,
               "key": (old or {}).get("key") if (old or {}).get("host") == bare.hostname.lower() else ""}    # a saved key goes only to the host it was saved for
        out["key"] = out["key"] or ""
        if body.get("key"):
            out["key"] = self.ctx.seal(str(body["key"]).strip()[:300])
        elif body.get("forget_key"):
            out["key"] = ""
        if "key" in fields and not out["key"]:
            raise WeatherError("This address has {key} in it: enter the key the service gave you.")
        return out

    def add(self, body):
        s = self.clean(body)
        with self._lock:                      # read and write back the list as one step: two saves at once keep both
            rows = self.all()
            if len(rows) >= 30:
                raise WeatherError("Thirty sources at most.")
            self._save(rows + [s])
        return s

    def change(self, sid, body):
        with self._lock:
            rows = self.all()
            for i, s in enumerate(rows):
                if s["id"] == sid:
                    rows[i] = self.clean(body, s)
                    self._save(rows)
                    self.forget(sid)
                    return rows[i]
        raise KeyError(sid)

    def remove(self, sid):
        with self._lock:
            rows = self.all()
            if not any(s["id"] == sid for s in rows):
                raise KeyError(sid)
            self._save([s for s in rows if s["id"] != sid])
        self.forget(sid)

    def forget(self, sid):
        """Drop what was fetched for a source (its settings changed, or it was removed)."""
        import shutil
        self._frames.pop(sid, None)
        shutil.rmtree(os.path.join(self.cache, sid), ignore_errors=True)

    # ---- asking the service
    def _key(self, s):
        return self.ctx.unseal(s.get("key")) if s.get("key") else ""

    def _fetch(self, s, url, wait=0.0, timeout=20, max_bytes=16 * 1024 * 1024):
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if self.ctx.dark():
            raise WeatherError("MeshFu is dark: nothing is fetched from outside.")
        if not self.allowed(host):
            raise WeatherError("This plugin is not allowed to fetch from %s. An administrator can allow it under Plugins, Weather." % host)
        if not self.named(host) and internal_host(host):      # "any address" means the internet, not this machine or its network
            raise WeatherError("%s is this machine or an address on a private network. Weather maps are fetched only from the internet." % host)
        self.limit.take(host, s.get("rate") or 60, wait)
        key = self._key(s)

        def hide(text):                       # a key never shows in what is said back
            for k in {key, urllib.parse.quote(key, safe=""), urllib.parse.quote_plus(key)} if key else ():
                text = text.replace(k, "…")
            return text
        try:
            return self.get(url, timeout, max_bytes)
        except WeatherError as e:
            raise WeatherError(hide(str(e)))
        except Exception as e:
            raise WeatherError("%s could not be reached: %s" % (host, hide(str(e) or e.__class__.__name__)))

    def fill(self, s, url, time_value=None):
        key = self._key(s)
        url = url.replace("{key}", urllib.parse.quote(key, safe=""))
        if "{time}" in url:
            url = url.replace("{time}", urllib.parse.quote(time_value if time_value is not None else self.latest(s), safe="/:"))
        return url

    def wms(self, s, bounds, width, height, time_value=None):
        q = urllib.parse.urlencode({"SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap", "LAYERS": s["layers"], "STYLES": s.get("style") or "",
                                    "FORMAT": "image/png", "TRANSPARENT": "TRUE", "CRS": "EPSG:3857", "WIDTH": width, "HEIGHT": height,
                                    "BBOX": bbox_text(*bounds), **({"TIME": time_value} if time_value else {})})
        return self.fill(s, s["url"] + ("&" if "?" in s["url"] else "?") + q)

    def tile_url(self, s, z, x, y, time_value=None):
        if s["kind"] == "wms":
            return self.wms(s, tile_bounds(z, x, y), 256, 256, time_value)
        return self.fill(s, s["url"].replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y)), time_value)

    def frames(self, s, fresh=False):
        """The past frames of a source with a loop, oldest first: [(seconds, value)], kept for a few minutes."""
        if s["loop"] == "none":
            return []
        hit = self._frames.get(s["id"])
        if hit and not fresh and (time.time() - hit[0] < min(300, s["refresh_s"]) or self.ctx.dark()):
            return hit[1]
        if s["loop"] == "rainviewer":
            d = json.loads(self._fetch(s, "https://api.rainviewer.com/public/weather-maps.json", wait=5))
            got = [(float(f["time"]), f["path"][1:]) for f in (d.get("radar") or {}).get("past") or [] if RV_PATH.fullmatch(str(f.get("path", "")))]
            got = [f for f in got if f[0] >= max(g[0] for g in got) - s["loop_h"] * 3600 - 1] if got else []
        else:
            base = s["url"]
            first = s["layers"].split(",")[0].strip()
            url = self.fill(s, base + ("&" if "?" in base else "?") + urllib.parse.urlencode({"service": "WMS", "version": "1.3.0", "request": "GetCapabilities", "layer": first}))
            dim = time_dimension(self._fetch(s, url, wait=5, timeout=40), first)
            if not dim:
                raise WeatherError("The map service lists no times for %s, so it has no past frames to show." % first)
            got = expand_times(dim, s["loop_h"])
        got = thin(sorted(got), MAX_FRAMES[s["kind"]])
        if not got:
            raise WeatherError("The service has no past frames right now.")
        self._frames[s["id"]] = (time.time(), got)
        self._tidy(s["id"], {self.fid(v) for _, v in got})
        return got

    def latest(self, s):
        return self.frames(s)[-1][1]

    @staticmethod
    def fid(value):
        return hashlib.sha256(value.encode()).hexdigest()[:12]

    def _tidy(self, sid, keep):
        """Frames that are no longer among the service's past frames are not kept."""
        folder = os.path.join(self.cache, sid, "loop")
        if os.path.isdir(folder):
            for f in os.listdir(folder):
                if f.split("-", 1)[0] not in keep:
                    try:
                        os.remove(os.path.join(folder, f))
                    except OSError:
                        pass

    # ---- what the map asks for
    @staticmethod
    def _age(path):
        return time.time() - os.path.getmtime(path) if os.path.isfile(path) else None

    @staticmethod
    def _write(path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".new", "wb") as fh:
            fh.write(data)
        os.replace(path + ".new", path)

    @staticmethod
    def _read(path):
        with open(path, "rb") as fh:
            return fh.read()

    def tile(self, sid, z, x, y):
        """One map square of a source as it is now: kept for the source's refresh time, the last one kept is shown
        while MeshFu is dark or the service cannot be reached."""
        s = self.one(sid)
        if not (s["minzoom"] <= z <= s["maxzoom"] and 0 <= x < 2 ** z and 0 <= y < 2 ** z):
            raise KeyError("zoom")
        path = os.path.join(self.cache, sid, "now", "%d-%d-%d" % (z, x, y))
        age = self._age(path)
        if age is not None and (age < s["refresh_s"] or self.ctx.dark()):
            data = self._read(path)
            return data, image_type(data) or "image/png"
        try:
            data = self._fetch(s, self.tile_url(s, z, x, y))
            if not image_type(data):
                raise not_a_picture(data)
        except WeatherError:
            if age is not None:
                data = self._read(path)
                return data, image_type(data) or "image/png"
            raise
        self._write(path, data)
        return data, image_type(data)

    def frame_tile(self, s, value, z, x, y, wait):
        path = os.path.join(self.cache, s["id"], "loop", "%s-t-%d-%d-%d" % (self.fid(value), z, x, y))
        if os.path.isfile(path):
            return self._read(path)
        data = self._fetch(s, self.tile_url(s, z, x, y, value), wait=wait)
        if not image_type(data):
            raise not_a_picture(data)
        self._write(path, data)
        return data

    def picture(self, sid, frame, z, x0, y0, x1, y1):
        """One frame of a loop over a block of map squares, as one PNG: from a map service a single picture, from map
        tiles the squares put together. Frames do not change, so each is kept while it is among the past frames."""
        s = self.one(sid)
        if s["loop"] == "none":
            raise KeyError("loop")
        if not (s["minzoom"] <= z <= s["maxzoom"] and 0 <= x0 <= x1 < 2 ** z and 0 <= y0 <= y1 < 2 ** z):
            raise WeatherError("That stretch of map is outside this source's zoom levels.")
        nx, ny = x1 - x0 + 1, y1 - y0 + 1
        if nx * ny > MAX_TILES[s["kind"]] or nx > 8 or ny > 8:
            raise WeatherError("That stretch of map is too large for a loop: zoom in.")
        if not re.fullmatch(r"[0-9a-f]{12}", str(frame)):
            raise WeatherError("Unknown frame.")
        path = os.path.join(self.cache, sid, "loop", "%s-%d-%d-%d-%d-%d.png" % (frame, z, x0, y0, x1, y1))
        if os.path.isfile(path):
            return self._read(path)
        value = next((v for _, v in self.frames(s) if self.fid(v) == frame), None)
        if value is None:
            value = next((v for _, v in self.frames(s, fresh=True) if self.fid(v) == frame), None)
        if value is None:
            raise WeatherError("That frame is no longer among the service's past frames.")
        if s["kind"] == "wms":
            w, _, _, n = tile_bounds(z, x0, y0)
            _, south, east, _ = tile_bounds(z, x1, y1)
            data = self._fetch(s, self.wms(s, (w, south, east, n), 256 * nx, 256 * ny, value), wait=10, timeout=40)
            if not image_type(data):
                raise not_a_picture(data)
            if image_type(data) != "image/png":
                data = self._png(data)
        else:
            try:
                from PIL import Image
            except ImportError:
                raise WeatherError("Putting map tiles together for a loop needs the picture library (Pillow), which this MeshFu does not have.")
            import io
            canvas = Image.new("RGBA", (256 * nx, 256 * ny), (0, 0, 0, 0))
            for x in range(x0, x1 + 1):
                for y in range(y0, y1 + 1):
                    with Image.open(io.BytesIO(self.frame_tile(s, value, z, x, y, wait=20))) as im:
                        canvas.paste(im.convert("RGBA").resize((256, 256)), (256 * (x - x0), 256 * (y - y0)))
            buf = io.BytesIO()
            canvas.save(buf, "PNG", optimize=False)
            data = buf.getvalue()
        self._write(path, data)
        return data

    @staticmethod
    def _png(data):
        import io
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            buf = io.BytesIO()
            im.save(buf, "PNG")
            return buf.getvalue()

    def legend(self, sid):
        """The source's legend picture (its own address, or a map service's GetLegendGraphic), kept for a day."""
        s = self.one(sid)
        url = s.get("legend") or ""
        if not url and s["kind"] == "wms":
            url = s["url"] + ("&" if "?" in s["url"] else "?") + urllib.parse.urlencode({"service": "WMS", "version": "1.3.0", "request": "GetLegendGraphic",
                                                                                      "format": "image/png", "layer": s["layers"].split(",")[0].strip(), "sld_version": "1.1.0"})
        if not url:
            raise KeyError("legend")
        path = os.path.join(self.cache, sid, "legend")
        age = self._age(path)
        if age is not None and (age < 86400 or self.ctx.dark()):
            data = self._read(path)
            return data, image_type(data) or "image/png"
        data = self._fetch(s, self.fill(s, url), max_bytes=2 * 1024 * 1024)
        if not image_type(data):
            raise not_a_picture(data)
        self._write(path, data)
        return data, image_type(data)

    def test(self, body):
        """Try a source before it is saved: one map square (or picture) at its smallest zoom, and its past frames."""
        old = None
        if body.get("id"):
            try:
                old = self.one(body["id"])
            except KeyError:
                old = None
        s = self.clean(body, old)
        s["id"] = "test"
        self._frames.pop("test", None)
        out = {"host": s["host"], "allowed": self.allowed(s["host"])}
        if not out["allowed"]:
            raise WeatherError("This plugin is not allowed to fetch from %s yet. An administrator can allow it under Plugins, Weather." % s["host"])
        z = s["minzoom"]
        x = y = (2 ** z) // 2
        frames = self.frames(s, fresh=True) if s["loop"] != "none" else []
        data = self._fetch(s, self.tile_url(s, z, x, y, frames[-1][1] if frames else None), wait=5)
        kind = image_type(data)
        if not kind:
            raise not_a_picture(data)
        out.update(bytes=len(data), type=kind, preview="data:%s;base64,%s" % (kind, base64.b64encode(data).decode()) if len(data) < 400_000 else None,
                   frames=len(frames), first=frames[0][0] if frames else None, last=frames[-1][0] if frames else None)
        self._frames.pop("test", None)
        return out
