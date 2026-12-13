"""Hazards to TAK: current hazards around this server on the maps of the TAK devices connected to it (SifuTAK), from
public sources anyone may use. Uses only ctx (interface version 2).

  Weather warnings      US National Weather Service: a warning with an outline is a drawing in its severity's color
  Earthquakes           US Geological Survey: markers with magnitude, depth and time
  Wildfire perimeters   National Interagency Fire Center: drawings with the fire's name and size
  River gauges          US Geological Survey Water Data: markers with the latest stage and flow
  Weather radio alerts  what MeshFu's own weather radio receiver decoded (nothing is fetched): a marker at this server

Every source has its own switch and all start off: enabling the plugin fetches and shows nothing. A source is fetched
only while its switch is on, the host it needs is allowed (an optional permission each), MeshFu is not dark, and no
more often than its pace (10 minutes at least; 5 for weather warnings and earthquakes). What is kept is what lies
within a distance of this server's position, or inside a rectangle an administrator entered, the nearest first up to
a limit for each source. Each thing is put on the devices' maps with a stale time a little longer than its source's
pace and put again at every fetch; it is taken away when its source no longer lists it, when it ends, or when its
source is switched off. When a fetch fails, what was last shown is held for two hours at most, and each held thing
says since when it is not confirmed. "Fetch now" asks a source no more often than the source may be fetched.
The feeds are read in sources.py, distances and outlines in geo.py.
"""
import asyncio, json, threading, time, urllib.error

from fastapi import Body, HTTPException

from . import geo as G, sources as S

TICK = 30                    # seconds between two looks at what is due
GRACE = 300                  # a thing's stale time: its source's pace plus this
HOLD = 2 * 3600              # a source that cannot be fetched keeps what it last showed this long, then it is taken away
MINUTES_MOST = 1440
MOST_USUAL, MOST_MOST = 200, 400         # things of one source: the usual limit, and the most an administrator may set
KEEP_USUAL, KEEP_LEAST, KEEP_MOST = 60, 5, 720     # minutes a weather radio alert stays when it carries no end time
RADIO_MOST, RADIO_AGAIN = 50, 600        # weather radio alerts kept; seconds between putting them again (this server may move)
NAMES_FRESH, NAMES_RETRY, NAMES_MOST, PAGES_MOST = 7 * 86400, 3600, 30000, 3
ANSWER_MOST = 16 * 1024 * 1024           # bytes of one answer that are taken; a larger one is a problem said on the page
PERMISSIONS = "Plugin manager, Hazards to TAK, Permissions…"

SOURCES = (
    {"id": "weather", "name": "Weather warnings", "host": S.HOSTS["weather"], "least": 5, "usual": 10, "credit": "US National Weather Service", "more": {"here": False}},
    {"id": "quakes", "name": "Earthquakes", "host": S.HOSTS["quakes"], "least": 5, "usual": 10, "credit": "US Geological Survey", "more": {"feed": "2.5_day"}},
    {"id": "fires", "name": "Wildfire perimeters", "host": S.HOSTS["fires"], "least": 10, "usual": 30, "credit": "National Interagency Fire Center (WFIGS)", "more": {}},
    {"id": "gauges", "name": "River gauges", "host": S.HOSTS["gauges"], "least": 10, "usual": 30, "credit": "US Geological Survey Water Data", "more": {}},
    {"id": "radio", "name": "Weather radio alerts", "host": None, "least": 0, "usual": 0, "credit": "this server's weather radio receiver", "more": {"keep": KEEP_USUAL}},
)
BY_ID = {s["id"]: s for s in SOURCES}
LEGEND = [{"color": S.SEVERITY[k], "words": w} for k, w in (
    ("Extreme", "Extreme warning, earthquake of magnitude 7 and up"), ("Severe", "Severe warning, magnitude 6 to 6.9, urgent weather radio alert"),
    ("Moderate", "Moderate warning, magnitude 4.5 to 5.9, weather radio alert"), ("Minor", "Minor warning, magnitude under 4.5, weather radio statement"),
    ("Unknown", "Severity not given"))] + [{"color": S.FIRE, "words": "Wildfire outline"}, {"color": S.GAUGE, "words": "River gauge"}]


class HazardError(Exception):
    """A setting or a request that cannot be taken, in words for the person."""


class Held(Exception):
    """A source that may not or cannot be asked right now. keep: what it showed stays for the time being."""

    def __init__(self, text, keep=False):
        super().__init__(text)
        self.keep = keep


def granted(ctx, want):
    """Whether one of the plugin's grants covers a scope, without raising and without a refusal in the audit log."""
    area, _, target = want.partition("@")
    try:
        have = ctx.granted()
    except Exception:
        return False
    for g in have:
        g_area, _, g_target = str(g).split("?", 1)[0].partition("@")
        if g_area != area:
            continue
        if g_target in ("", "all") or (target and target in [t.strip() for t in g_target.split(",")]):
            return True
    return False


def whole(v, lo, hi):
    """v as a whole number from lo to hi, or None (true and false are not numbers)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v != int(v) or not lo <= v <= hi:
        return None
    return int(v)


def defaults():
    return {"area": {"mode": "around", "km": G.KM_USUAL, "box": None}, "most": MOST_USUAL,
            "sources": {s["id"]: dict({"on": False}, **({"minutes": s["usual"]} if s["host"] else {}), **s["more"]) for s in SOURCES}}


def read_box(b):
    """A rectangle an administrator entered ({"w", "s", "e", "n"} in degrees) as [w, s, e, n], or HazardError."""
    if not isinstance(b, dict):
        raise HazardError("Enter the rectangle's west, south, east and north edges in degrees.")
    w, s, e, n = (G.number(b.get(k), lo, hi) for k, lo, hi in (("w", -180, 180), ("s", -90, 90), ("e", -180, 180), ("n", -90, 90)))
    if None in (w, s, e, n):
        raise HazardError("Enter the rectangle's west, south, east and north edges in degrees: west and east from -180 to 180, south and north from -90 to 90.")
    if not (w < e and s < n):
        raise HazardError("The rectangle's west edge must be west of its east edge, and its south edge south of its north edge.")
    if e - w > G.BOX_LON_MOST or n - s > G.BOX_LAT_MOST:
        raise HazardError("The rectangle is too large: at most %d degrees from west to east and %d from south to north." % (G.BOX_LON_MOST, G.BOX_LAT_MOST))
    return [round(w, 4), round(s, 4), round(e, 4), round(n, 4)]


def plain(e, host):
    """Why a fetch failed, in plain words. The service is named by its host: a name that needs no translating."""
    if isinstance(e, (Held, S.Unreadable, HazardError)):
        return str(e)
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 429:
            return "%s is limiting requests for now (HTTP 429). It will be tried again at the next fetch." % host
        return "%s answered with an error (HTTP %s)." % (host, e.code)
    if e.__class__.__name__ == "PermissionDenied" or getattr(e, "code", "") == "permission_denied":      # (the second: as it reaches a plugin in its own process)
        return "MeshFu did not allow the request to %s (%s)." % (host, PERMISSIONS)
    if isinstance(e, (TimeoutError, urllib.error.URLError, OSError)):
        why = S.clean(e.reason if isinstance(e, urllib.error.URLError) else e, 100).rstrip(".")      # the reason alone, without a leading colon
        if why:
            return "%s could not be reached: %s." % (host, why)
        return "%s could not be reached." % host
    if isinstance(e, ValueError):                         # an answer that is not JSON
        return "%s sent an answer that could not be read." % host
    text = S.clean(e, 140)
    if "dark" in text:
        return "MeshFu is dark: nothing is fetched."
    if "larger than" in text:
        return "The answer from %s was too large to take." % host
    return "%s: %s" % (host, text.rstrip(".") + "." if text else e.__class__.__name__)


class Hazards:
    def __init__(self, ctx, get=None):
        self.ctx = ctx
        self._get = get or self._http_get          # (url, max_bytes) -> the answer's bytes; tests put a stand-in here
        self._mu = threading.RLock()               # the state below and the database: one statement, or one read-change-save, at a time
        self._busy = threading.Lock()              # one round at a time
        self._task, self.auto, self.alive, self._names_tried = None, True, True, 0.0
        # for each source: what it has now (id -> thing), the ids on the devices' maps, when it was last fetched (ok) and
        # last tried, why its last fetch failed (in words), notes about the last answer (each its own sentence: the page
        # shows and translates them one by one), whether a change of the settings asks for a fetch, and whether what
        # it has is held from before a fetch that failed (not confirmed since `ok`)
        self.state = {s["id"]: {"things": {}, "shown": set(), "ok": 0.0, "tried": 0.0, "error": "", "notes": [], "again": False, "held": False} for s in SOURCES}
        db = ctx.db()
        with self._mu:
            db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")        # settings (carried by an instance file)
            db.execute("CREATE TABLE IF NOT EXISTS kept (key TEXT PRIMARY KEY, value TEXT)")      # what must outlast a restart: weather radio alerts in force
            db.execute("CREATE TABLE IF NOT EXISTS names (id TEXT PRIMARY KEY, name TEXT)")       # gauges' names, asked rarely
        for item in (self._kept("radio") or [])[:RADIO_MOST]:
            if isinstance(item, dict) and item.get("id") and (item.get("until") or 0) > time.time():
                self.state["radio"]["things"][item["id"]] = item
        ctx.on("alert", self._on_alert)            # heard only while an administrator allows it; nothing is fetched for it

    # ---- settings
    def conf(self):
        with self._mu:
            row = self.ctx.db().execute("SELECT value FROM kv WHERE key='conf'").fetchone()
        try:
            saved = json.loads(row[0]) if row else {}
        except ValueError:
            saved = {}
        saved = saved if isinstance(saved, dict) else {}
        out = defaults()
        if isinstance(saved.get("area"), dict):
            out["area"].update({k: saved["area"][k] for k in out["area"] if k in saved["area"]})
        if whole(saved.get("most"), 1, MOST_MOST):
            out["most"] = saved["most"]
        for sid, c in out["sources"].items():
            mine = (saved.get("sources") or {}).get(sid)
            if isinstance(mine, dict):
                c.update({k: mine[k] for k in c if k in mine})
        return out

    def set_conf(self, body):
        """Change the settings: {"area": {"mode", "km", "box"}, "most", "sources": {id: {"on", "minutes", ...}}}. Every
        part is optional; anything not understood is refused and nothing is changed."""
        with self._mu:                               # read, change and save as one step
            before = self.conf()
            c = self._changed(body, self.conf())
            self.ctx.db().execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))
            for sid, st in self.state.items():
                if before["sources"][sid]["on"] and not c["sources"][sid]["on"]:
                    self._clear(sid)                 # switched off: taken off the maps at once
                elif (before["area"], before["most"]) != (c["area"], c["most"]) or before["sources"][sid] != c["sources"][sid]:
                    st["again"] = True               # what is kept was chosen for the old settings
        return c

    def _changed(self, body, c):
        if not isinstance(body, dict):
            raise HazardError("Send the settings as an object.")
        for k in body:
            if k not in ("area", "most", "sources"):
                raise HazardError("Unknown setting: %s." % S.clean(k, 30))
        if "most" in body:
            c["most"] = whole(body["most"], 1, MOST_MOST)
            if c["most"] is None:
                raise HazardError("The limit for each source is a whole number from 1 to %d." % MOST_MOST)
        if "area" in body:
            a, b = c["area"], body["area"]
            if not isinstance(b, dict) or any(k not in a for k in b):
                raise HazardError("The area is a distance around this server, or a rectangle.")
            if "km" in b:
                a["km"] = G.number(b["km"], G.KM_LEAST, G.KM_MOST)
                if a["km"] is None:
                    raise HazardError("The distance limit is from %d to %d km." % (G.KM_LEAST, G.KM_MOST))
                a["km"] = round(a["km"], 1)
            if "box" in b:
                a["box"] = read_box(b["box"]) if b["box"] is not None else None
            if "mode" in b:
                if b["mode"] not in ("around", "box"):
                    raise HazardError("The area is a distance around this server, or a rectangle.")
                a["mode"] = b["mode"]
            if a["mode"] == "box" and not a["box"]:
                raise HazardError("Enter the rectangle's west, south, east and north edges first.")
        if "sources" in body:
            if not isinstance(body["sources"], dict):
                raise HazardError("Send the sources as an object.")
            for sid, b in body["sources"].items():
                src, mine = BY_ID.get(sid), c["sources"].get(sid)
                if src is None or not isinstance(b, dict) or any(k not in mine for k in b):
                    raise HazardError("Unknown source or setting: %s." % S.clean(sid, 30))
                for k in ("on", "here"):
                    if k in b:
                        if not isinstance(b[k], bool):
                            raise HazardError("Enabled must be true or false.")
                        mine[k] = b[k]
                if "minutes" in b:
                    mine["minutes"] = whole(b["minutes"], src["least"], MINUTES_MOST)
                    if mine["minutes"] is None:
                        raise HazardError("%s: the time between fetches is %d to %d minutes." % (src["name"], src["least"], MINUTES_MOST))
                if "feed" in b:
                    if b["feed"] not in dict(S.QUAKE_FEEDS):
                        raise HazardError("That is not one of the earthquake lists.")
                    mine["feed"] = b["feed"]
                if "keep" in b:
                    mine["keep"] = whole(b["keep"], KEEP_LEAST, KEEP_MOST)
                    if mine["keep"] is None:
                        raise HazardError("A weather radio alert that has no end time is kept for %d to %d minutes." % (KEEP_LEAST, KEEP_MOST))
        return c

    # ---- small stores of its own
    def _kept(self, key):
        with self._mu:
            row = self.ctx.db().execute("SELECT value FROM kept WHERE key=?", (key,)).fetchone()
        try:
            return json.loads(row[0]) if row else None
        except ValueError:
            return None

    def _keep(self, key, value):
        with self._mu:
            self.ctx.db().execute("INSERT OR REPLACE INTO kept (key, value) VALUES (?, ?)", (key, json.dumps(value)))

    # ---- where
    def position(self):
        """This server's position as (lat, lon), or None: not allowed, or no position yet."""
        if not granted(self.ctx, "location:read"):
            return None
        try:
            fix = self.ctx.location() or {}
        except Exception:
            return None
        lat, lon = G.number(fix.get("lat"), -90, 90), G.number(fix.get("lon"), -180, 180)
        return None if lat is None or lon is None else (lat, lon)

    def area(self, conf):
        """(the area, "") or (None, why there is none) for the settings as they are."""
        a, here = conf["area"], self.position()
        if a["mode"] == "box":
            if not a["box"]:
                return None, "Enter the rectangle's west, south, east and north edges first."
            return G.Area(box=tuple(a["box"]), origin=here), ""
        if not granted(self.ctx, "location:read"):
            return None, "The distance limit is measured from this server's position: allow Hazards to TAK to read it (%s), or enter a rectangle." % PERMISSIONS
        if not here:
            return None, "This server has no position yet (Settings, Location), so nothing is fetched. A rectangle can be entered instead."
        return G.Area(center=here, km=float(a["km"]), origin=here), ""

    # ---- asking the internet (only from _fetch, below)
    def _http_get(self, url, max_bytes):
        status, _h, body = self.ctx.fetch(url, headers={"Accept": "application/geo+json, application/json", "User-Agent": S.AGENT}, timeout=30, max_bytes=max_bytes)
        if status != 200:
            raise HazardError("%s answered with HTTP %s." % (url.split("/")[2], status))
        return body

    def _json(self, url):
        if not self.alive:                           # stopped while a round was under way: no further request
            raise Held("stopped", keep=True)
        return json.loads(self._get(url, ANSWER_MOST))

    def _gauge_names(self, box, now):
        """Gauges' names for a box, from this plugin's own store; asked from the service when the box is new, and once a
        week. Without them a gauge is shown by its number. Returns (names, notes), each note a sentence of its own."""
        meta, notes = self._kept("names") or {}, []
        if (meta.get("box") != list(box) or now - (meta.get("at") or 0) > NAMES_FRESH) and now - self._names_tried > NAMES_RETRY:
            self._names_tried = now
            try:
                names, url = {}, S.gauge_names_url(box)
                for _ in range(PAGES_MOST):
                    data = self._json(url)
                    names.update(S.parse_gauge_names(data))
                    url = S.next_link(data, S.HOSTS["gauges"])
                    if not url or len(names) >= NAMES_MOST:
                        break
                with self._mu:
                    db = self.ctx.db()
                    db.execute("DELETE FROM names")
                    db.executemany("INSERT OR REPLACE INTO names (id, name) VALUES (?, ?)", list(names.items())[:NAMES_MOST])
                self._keep("names", {"box": list(box), "at": now})
            except Exception as e:                  # the readings still come; the gauges go by their numbers meanwhile
                notes = ["The gauges' names could not be fetched, so gauges without a known name go by their numbers.", plain(e, S.HOSTS["gauges"])]
        with self._mu:
            return {r[0]: r[1] for r in self.ctx.db().execute("SELECT id, name FROM names LIMIT ?", (NAMES_MOST,)).fetchall()}, notes

    def _fetch(self, sid, c, conf, area, now):
        """Ask one source and keep what lies in the area, the nearest first up to the limit: ({id: thing}, notes). Each
        note is one sentence of its own."""
        notes, found = [], []
        if sid == "weather":
            states = G.states_in(area.box(), area.middle)
            if not states:
                return {}, ["No US state is within the area, and the National Weather Service covers only US states: nothing was fetched."]
            got = {t["id"]: t for t in S.parse_weather(self._json(S.weather_url(states=states)), now)}
            here, in_force = self.position() if c["here"] else None, {}
            if here and area.has(here[0], here[1]):          # which warnings are in force at this server: its position, to about 1 km
                in_force = {t["id"]: t for t in S.parse_weather(self._json(S.weather_url(point=(round(here[0], 2), round(here[1], 2)))), now)}
            unplaced = 0
            for t in list(got.values()) + [t for i, t in in_force.items() if i not in got]:
                if t["ring"]:
                    if area.has_ring(t["ring"]):
                        found.append(dict(t, km=area.km_to_ring(t["ring"])))
                elif t["id"] in in_force:
                    found.append(dict(t, lat=here[0], lon=here[1], km=area.km_to(here[0], here[1]),
                                      remarks=S.sentences(["In force at this server's position, and shown there: this warning has no outline.", t["remarks"]])))
                else:
                    unplaced += 1
            if unplaced == 1:
                notes.append("1 warning for %s has no outline and is not on the map." % ", ".join(states))
            elif unplaced:
                notes.append("%d warnings for %s have no outline and are not on the map." % (unplaced, ", ".join(states)))
        elif sid == "quakes":
            found = [dict(t, km=area.km_to(t["lat"], t["lon"])) for t in S.parse_quakes(self._json(S.quake_url(c["feed"]))) if area.has(t["lat"], t["lon"])]
        elif sid == "fires":
            data = self._json(S.fires_url(G.round_out(area.box())))
            found = [dict(t, km=area.km_to_ring(t["ring"])) for t in S.parse_fires(data) if area.has_ring(t["ring"])]
            if S.cut_short(data):
                notes.append("The service has more outlines around the area than one answer holds: the largest were read.")
        elif sid == "gauges":
            box = G.round_out(area.box())
            names, more = self._gauge_names(box, now)
            notes += more
            feats, url = [], S.gauges_url(box)
            for _ in range(PAGES_MOST):
                data = self._json(url)
                feats += S.features(data, S.HOSTS["gauges"])
                url = S.next_link(data, S.HOSTS["gauges"])
                if not url or len(feats) >= S.FEATURES_MOST:
                    break
            found = [dict(t, km=area.km_to(t["lat"], t["lon"])) for t in S.parse_gauges({"features": feats}, names, now) if area.has(t["lat"], t["lon"])]
        found.sort(key=lambda t: (t["km"], t["name"], t["id"]))
        if len(found) > conf["most"] == 1:
            notes.append("The nearest 1 of %d is shown (the limit for each source)." % len(found))
        elif len(found) > conf["most"]:
            notes.append("The nearest %d of %d are shown (the limit for each source)." % (conf["most"], len(found)))
        return {t["id"]: t for t in found[:conf["most"]]}, [n for n in notes if n]

    # ---- the devices' maps
    def _put(self, t, stale, now, fetched, held=False):
        """Put one thing on the devices' maps (or again). True when it is there. A thing held from before a fetch that
        failed says first since when it is not confirmed, so that nobody reads an old warning as current."""
        if t.get("until") and t["until"] <= now:
            return False
        if not t.get("ring") and t.get("lat") is None:
            t["note"] = "Not on the map: this server's position is not known."
            return False
        src = BY_ID[t["source"]]
        lead = "Not confirmed since %s. " % S.utc(fetched) if held and fetched else ""
        tail = " Fetched %s." % S.utc(fetched) if fetched and src["host"] and not lead else ""
        if lead:
            stale = min(stale, fetched + HOLD - now)     # a held thing never outlasts the hold on a device's map either
        spec = {"name": t["name"], "color": t["color"], "stale": max(10, min(stale, t["until"] - now) if t.get("until") else stale),
                "remarks": S.clean("%s%s Source: %s.%s" % (lead, t["remarks"], src["credit"], tail), 1000)}
        if t.get("ring"):
            spec["geometry"] = {"type": "Polygon", "coordinates": [t["ring"]]}
        else:
            spec.update(lat=t["lat"], lon=t["lon"], type=t["type"])
        try:
            self.ctx.tak_put(t["id"], **spec)
        except Exception as e:                      # MeshFu would not make an event of it: said in the list, the others go on
            t["note"] = "Not on the map: %s" % (S.clean(e, 120) or e.__class__.__name__)
            return False
        t["note"] = ""
        return True

    def _drop(self, ids):
        for i in ids:
            try:
                self.ctx.tak_drop(i)
            except Exception:
                pass

    def _show(self, sid, minutes, now):
        """Put a source's things again and take away what it no longer has."""
        with self._mu:
            st = self.state[sid]
            for i in [i for i, t in st["things"].items() if t.get("until") and t["until"] <= now]:
                del st["things"][i]
            on_map = {i for i, t in st["things"].items() if self._put(t, minutes * 60 + GRACE, now, st["ok"], st["held"])}
            self._drop(st["shown"] - on_map)
            st["shown"] = on_map

    def _expire(self, sid, now):
        """Between fetches: take away what has ended by itself. True when something was."""
        with self._mu:
            st = self.state[sid]
            over = [i for i, t in st["things"].items() if t.get("until") and t["until"] <= now]
            for i in over:
                del st["things"][i]
            self._drop(st["shown"] & set(over))
            st["shown"] -= set(over)
            return bool(over)

    def _clear(self, sid):
        """Take everything of a source away and forget its state. True when there was something."""
        with self._mu:
            st = self.state[sid]
            if not (st["things"] or st["shown"] or st["error"] or st["notes"] or st["tried"]):
                return False
            if st["shown"] and granted(self.ctx, "tak:write"):
                self._drop(st["shown"])
            st.update(things={}, shown=set(), ok=0.0, tried=0.0, error="", notes=[], again=False, held=False)
            if sid == "radio":
                self._keep("radio", [])
            return True

    # ---- weather radio alerts (no fetch)
    def _on_alert(self, _radio, data):
        """An alert MeshFu raised. Only a weather radio alert is taken, and only while its switch is on."""
        c = self.conf()["sources"]["radio"]
        t = S.radio_alert(data, keep_s=c["keep"] * 60) if c["on"] and not self.ctx.dark() else None
        if not t:
            return
        with self._mu:
            st = self.state["radio"]
            st["things"][t["id"]] = t
            for i in sorted(st["things"], key=lambda i: st["things"][i]["since"])[:-RADIO_MOST]:
                del st["things"][i]
            st["ok"] = time.time()
        self._radio(time.time(), True)
        self.ctx.emit("changed", None)

    def _radio(self, now, again=False):
        """Weather radio alerts: at this server's position as it is now, until they end. True when something changed."""
        with self._mu:
            st = self.state["radio"]
            before = (set(st["things"]), set(st["shown"]))
            if again or now - st["tried"] >= RADIO_AGAIN:
                st["tried"] = now
                here = self.position()
                for t in st["things"].values():
                    t["lat"], t["lon"], t["km"] = (here[0], here[1], 0.0) if here else (None, None, None)
                self._show("radio", RADIO_AGAIN / 60, now)     # put again before it goes stale; never past the alert's own end
                self._keep("radio", list(st["things"].values()))
            else:
                self._expire("radio", now)
            return before != (set(st["things"]), set(st["shown"]))

    # ---- the round
    def round(self, now=None, force=()):
        """One look at every source: fetch those that are due (or asked for in `force`), put again what they have and
        take away what is gone. Nothing at all while MeshFu is dark. Returns {"fetched", "waiting", "changed", ...}."""
        if not self._busy.acquire(blocking=False):
            return {"busy": True, "fetched": [], "waiting": [], "changed": False}
        try:
            return self._round(now or time.time(), set(force))
        finally:
            self._busy.release()

    def _round(self, now, force):
        out = {"busy": False, "dark": False, "fetched": [], "waiting": [], "changed": False}
        if self.ctx.dark():
            out["dark"] = True
            return out
        conf = self.conf()
        area, why = self.area(conf)
        for src in SOURCES:
            sid, c, st = src["id"], conf["sources"][src["id"]], self.state[src["id"]]
            if not self.alive:
                break
            if not c["on"]:
                out["changed"] |= self._clear(sid)
                continue
            if sid == "radio":
                out["changed"] |= self._radio(now)
                continue
            asked = sid in force or st["again"]             # "Fetch now", or a change of the settings: no more often than the source may be fetched
            if asked and st["tried"] and now - st["tried"] < src["least"] * 60:
                if sid in force:
                    out["waiting"].append(sid)
                asked = False
            if not asked and st["tried"] and now - st["tried"] < c["minutes"] * 60:
                if st["held"] and now - st["ok"] > HOLD:      # between fetches: the hold is over, so what was held goes now
                    with self._mu:
                        st["things"], st["held"] = {}, False
                    self._show(sid, c["minutes"], now)
                    out["changed"] = True
                else:
                    out["changed"] |= self._expire(sid, now)
                continue
            st["tried"], st["again"] = now, False
            try:
                if not granted(self.ctx, "internet:fetch@" + src["host"]):
                    raise Held("Allow Hazards to TAK to reach %s first (%s)." % (src["host"], PERMISSIONS))
                if area is None:
                    raise Held(why, keep=True)
                things, notes = self._fetch(sid, c, conf, area, now)
                if not self.conf()["sources"][sid]["on"]:      # switched off while it was being fetched: nothing of it is shown
                    continue
                with self._mu:
                    st.update(things=things, ok=now, error="", notes=notes, held=False)
                out["fetched"].append(sid)
            except Exception as e:                  # said on the page in plain words; what was shown stays for a while
                with self._mu:
                    # why a fetch failed is kept; what stands in the way of fetching at all (a permission, no area) is
                    # worked out anew each time the page asks, so it is gone the moment it is put right
                    st["error"] = "" if isinstance(e, Held) else plain(e, src["host"])
                    if (isinstance(e, Held) and not e.keep) or not st["ok"] or now - st["ok"] > HOLD:
                        st["things"] = {}
                    st["held"] = bool(st["things"])           # what stays is from the last fetch that worked: said on each thing
                self.ctx.log.info("%s: %s", sid, plain(e, src["host"]))
            if not self.alive:
                break
            self._show(sid, c["minutes"], now)
            out["changed"] = True
        return out

    # ---- life
    async def _loop(self):
        while True:
            await asyncio.sleep(TICK)
            if not self.auto:
                continue
            try:
                out = await asyncio.to_thread(self.round)
                if out["changed"]:
                    self.ctx.emit("changed", None)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.ctx.log.exception("the round failed")

    def start(self):
        self.alive = True
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._loop())

    def stop(self):
        """Stopped, or disabled. What is shown is taken off the maps here while the plugin may still do that; when it is
        disabled it may not, and MeshFu takes its things away itself (or, in a MeshFu that does not, they lapse by their
        stale time: the pace plus five minutes at most)."""
        self.alive = False
        if self._task:
            self._task.cancel()
            self._task = None
        may = granted(self.ctx, "tak:write")
        with self._mu:
            for st in self.state.values():
                if may:
                    self._drop(st["shown"])
                st["shown"], st["tried"] = set(), 0.0     # started again: everything is fetched and put anew

    # ---- for the page
    def view(self, now=None):
        now = now or time.time()
        conf, dark = self.conf(), bool(self.ctx.dark())
        area, why = self.area(conf)
        can_place, here = granted(self.ctx, "location:read"), self.position()
        sources, things = [], []
        with self._mu:
            for src in SOURCES:
                sid, c, st = src["id"], conf["sources"][src["id"]], self.state[src["id"]]
                allowed = granted(self.ctx, "alerts:read") if sid == "radio" else granted(self.ctx, "internet:fetch@" + src["host"])
                problems = []                           # each one sentence (or one entry) of its own: the page shows and translates them one by one
                if sid == "radio":
                    if not allowed:
                        problems.append("Allow Hazards to TAK to read alerts first (%s)." % PERMISSIONS)
                    if not here:
                        problems.append("This server's position is not known, so a weather radio alert cannot be put on the map: allow Hazards to TAK to read it (%s), or give this server a position (Settings, Location)." % PERMISSIONS)
                else:
                    if not allowed:
                        problems.append("Allow Hazards to TAK to reach %s first (%s)." % (src["host"], PERMISSIONS))
                    if area is None:
                        problems.append(why)
                    if st["error"]:
                        problems.append(st["error"])
                state = "off" if not c["on"] else "dark" if dark else "problem" if problems else "ok" if (st["ok"] or sid == "radio") else "waiting"
                # when "Fetch now" may next ask this source: no sooner than its own least pace after the last time it was asked
                again_at = st["tried"] + src["least"] * 60 if c["on"] and src["host"] and st["tried"] else 0
                held = "Not confirmed since %s." % S.utc(st["ok"]) if st["held"] and st["ok"] else ""
                sources.append({"id": sid, "name": src["name"], "host": src["host"], "credit": src["credit"], "least": src["least"], "allowed": allowed, "state": state,
                                "conf": c, "fetched": st["ok"] or None, "tried": st["tried"] or None, "next": again_at if again_at > now else None,
                                "have": len(st["things"]), "shown": len(st["shown"]), "held": bool(held),
                                "problems": problems if c["on"] else [], "notes": list(st["notes"]) if c["on"] else []})
                for t in st["things"].values():
                    # (a warning's severity is the service's own word; the other sources' colors are this plugin's choice, so no word is shown for them)
                    things.append({"id": t["id"], "source": sid, "kind": t["kind"], "name": t["name"], "level": t.get("level") or "" if sid == "weather" else "", "color": t["color"],
                                   "km": None if t.get("km") is None else round(t["km"], 1), "since": t.get("since"), "until": t.get("until"),
                                   "shape": "outline" if t.get("ring") else "marker" if t["id"] in st["shown"] else "", "on_map": t["id"] in st["shown"],
                                   "notes": [x for x in (held, t.get("note") or "") if x]})
        return {"conf": conf, "dark": dark, "now": now, "sources": sources, "things": things, "legend": LEGEND,
                # distances in the list are from this server when its position is known, else from the middle of the rectangle
                "area": {"ok": area is not None, "why": why, "can_place": can_place, "placed": here is not None, "from": "server" if here else "middle"},
                "feeds": [list(f) for f in S.QUAKE_FEEDS],
                "limits": {"km": [G.KM_LEAST, G.KM_MOST], "most": [1, MOST_MOST], "minutes_most": MINUTES_MOST, "keep": [KEEP_LEAST, KEEP_MOST],
                           "box": [G.BOX_LON_MOST, G.BOX_LAT_MOST], "hold_h": HOLD // 3600}}


def setup(ctx):
    viewer, operator, admin = ctx.need("viewer"), ctx.need("operator"), ctx.need("admin")
    hz = Hazards(ctx)
    ctx.hazards = hz                                 # for tests
    ctx.on_start(hz.start)
    ctx.on_stop(hz.stop)

    @ctx.router.get("/api/tak-hazards")
    def view(who=viewer):
        """The settings, each source's state (enabled, last fetched, how many shown, last problem) and everything shown."""
        return hz.view()

    @ctx.router.put("/api/tak-hazards")
    async def change(body: dict = Body(...), who=admin):
        """Change the area, the limit for each source, and each source's switch and pace. A source that is switched off is
        taken off the devices' maps at once; one that is switched on is fetched at the next look, within half a minute."""
        try:
            await asyncio.to_thread(hz.set_conf, body)
        except HazardError as e:
            raise HTTPException(400, str(e))
        on = [s["name"] for s in SOURCES if hz.conf()["sources"][s["id"]]["on"]]
        ctx.audit("hazards to TAK settings changed; enabled: %s" % (", ".join(on) or "none"), who.get("name"))
        ctx.emit("changed", None)
        return hz.view()

    @ctx.router.post("/api/tak-hazards/fetch")
    async def fetch_now(body: dict = Body(default={}), who=operator):
        """Fetch the enabled sources now ({"source": one of them} for one only). A source is asked no more often than it
        may be fetched (its own least pace): one asked too soon is named in "waiting", and the view says when it may be."""
        want = body.get("source") if isinstance(body, dict) else None
        if want is not None and (want not in BY_ID or not BY_ID[want]["host"]):
            raise HTTPException(400, "That is not a source that is fetched.")
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark: nothing is fetched.")
        conf = hz.conf()
        ids = [s["id"] for s in SOURCES if s["host"] and conf["sources"][s["id"]]["on"] and want in (None, s["id"])]
        if not ids:
            raise HTTPException(409, "That source is disabled." if want else "No source is enabled.")
        out = await asyncio.to_thread(hz.round, None, ids)
        if out.get("busy"):
            raise HTTPException(409, "A fetch is running already. Try again in a moment.")
        ctx.emit("changed", None)
        return {"fetched": out["fetched"], "waiting": out["waiting"], "view": hz.view()}
