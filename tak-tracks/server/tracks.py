"""Tracks to TAK: which tracks are shown to the TAK devices, within which limits, and when each is put again or taken
away. Uses only ctx (interface version 2).

Four sources, each with its own switch, all off at first:
  aircraft   the nodes of the ADS-B radios (the Aircraft and ships plugin)
  ships      the nodes of the AIS radios (the same plugin)
  aprs       the nodes of the APRS radios (the APRS plugin)
  trackers   feeds an administrator adds by address (KML or GeoJSON), fetched through ctx.fetch
MeshFu's own mesh nodes are shown to TAK devices by MeshFu itself; no other kind of radio is read here.

A pass reads again the sources whose time has come (aircraft every 30 seconds, ships every 60, the rest every two
minutes), keeps what is within the limits (distance from this server, time since it was heard, the most tracks,
nearest first), puts those with ctx.tak_put and a stale time a little longer than the refresh, and takes away with
ctx.tak_drop what its source no longer has or what fell out of the limits. Nothing is read, fetched or shown while
every source is off. Tracker feeds are never fetched while MeshFu is dark, and only from https addresses.
"""
import asyncio, hashlib, json, re, threading, time

from . import feeds as F, kinds as K

SOURCES = ("aircraft", "ships", "aprs", "trackers")
PROTOCOL = {"aircraft": "adsb", "ships": "ais", "aprs": "aprs"}                           # the radio kind each source reads
PLUGIN = {"aircraft": "radio-traffic", "ships": "radio-traffic", "aprs": "radio-aprs"}    # the plugin that brings that radio kind
MAKE = {"aircraft": K.aircraft, "ships": K.ship, "aprs": K.aprs}
REFRESH = {"aircraft": 30, "ships": 60, "aprs": 120, "trackers": 120}                     # seconds between two puts of a track
STALE = {"aircraft": 45, "ships": 80, "aprs": 150, "trackers": 150}                       # a little longer than the refresh
DEFAULTS = {"most": 300,
            "aircraft": {"on": False, "radios": [], "km": 100, "minutes": 5, "most": 300},
            "ships": {"on": False, "radios": [], "km": 100, "minutes": 30, "most": 300},
            "aprs": {"on": False, "radios": [], "km": 100, "minutes": 60, "most": 300},
            "trackers": {"on": False, "km": 100, "minutes": 1440, "most": 300, "feeds": [], "seq": 0}}
MOST_MOST, KM_MOST, MINUTES_MOST = 1000, 20000, 10080          # the most tracks, the widest limit (0: none), the longest time (a week)
FEEDS_MOST, FEED_LEAST, FEED_MOST, FEED_USUAL = 20, 2, 1440, 10   # tracker feeds; minutes between two fetches of one
RADIOS_MOST, LOOKED_MOST = 50, 5000                            # radios of one kind read; tracks of one source weighed
TICK_S, FEED_TICK_S = 5, 10
FETCH_S = 60                                                   # the longest one fetch is waited for, from its start to its end
RADIO_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
LEFT_OUT = (                                                    # what a feed's note says was left out, one count each
    ("no_name", "%d without a name"),
    ("no_time", "%d without a readable time"),
    ("future", "%d with a time in the future"),
    ("bad_position", "%d without a usable position"),
    ("more_names", "%d over the limit of names per feed"),
)


class TracksError(Exception):
    pass


def _whole(v, lo, hi, words):
    """v as a whole number from lo to hi, else TracksError with `words`: the whole sentence for that setting, ending in
    "must be a whole number from %d to %d." (one sentence each, so that each can be translated as it stands)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or (isinstance(v, float) and not v.is_integer()) or not lo <= v <= hi:
        raise TracksError(words % (lo, hi))
    return int(v)


def _switch(v):
    if not isinstance(v, bool):
        raise TracksError("A switch is true or false.")
    return v


class Tracks:
    def __init__(self, ctx, clock=time.time):
        self.ctx, self.clock = ctx, clock
        self._mu = threading.RLock()                 # one pass, or one change of the settings, at a time
        self._db_mu = threading.RLock()              # the one database connection is used from several threads
        self._fetch_mu = threading.Lock()            # one round of fetching at a time
        self.running, self.loop, self._tasks, self._halt = False, None, [], threading.Event()
        self.shown = {}                              # thing id -> what the page lists (what the TAK devices have now)
        self.cand = {s: [] for s in SOURCES}         # the tracks of each source within its limits, as last read
        self.found = {s: 0 for s in SOURCES}         # how many that were before the source's own "most"
        self.due = {}                                # source -> when it is read again
        self.feed_state = {}                         # feed id -> {points, at, ok, note, fails, next}
        self._asked = {}                             # an address's fingerprint -> when it was last asked
        self._slow = {}                              # feed id -> a fetch that is still open after FETCH_S
        self.problem = ""
        self.fetch = self._fetch                     # (tests put a stand-in here: nothing is fetched from the internet in a test)
        with self._db_mu:
            ctx.db().execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")

    # ---- what it may do (read from ctx.granted() alone, without a refusal being logged)
    def can(self, want):
        area, _, target = want.partition("@")
        try:
            have = self.ctx.granted()
        except Exception:
            return False
        for g in have:
            g_area, _, g_target = str(g).split("?", 1)[0].partition("@")
            if g_area == area and (g_target in ("", "all") or (target and target in [t.strip() for t in g_target.split(",")])):
                return True
        return False

    def _has(self, plugin):
        try:
            return bool(self.ctx.has(plugin))
        except Exception:
            return False

    def missing(self, c):
        """Permissions the enabled sources need that an administrator has not given yet, in words."""
        out = []
        radio = any(c[s]["on"] for s in PROTOCOL)
        if radio and not self.can("nodes:read"):
            out.append("read the nodes MeshFu has heard (nodes:read)")
        if radio and not self.can("positions:read"):
            out.append("read where those nodes are (positions:read)")
        if any(c[s]["on"] and c[s]["km"] for s in SOURCES) and not self.can("location:read"):
            out.append("read this server's position, for the distance limit (location:read)")
        if c["trackers"]["on"] and any(f.get("on") for f in c["trackers"]["feeds"]) and not self.can("internet:fetch"):
            out.append("fetch the tracker feeds from the internet (internet:fetch)")
        return out

    # ---- settings
    def conf(self):
        with self._db_mu:
            row = self.ctx.db().execute("SELECT value FROM kv WHERE key='conf'").fetchone()
        saved = json.loads(row[0]) if row else {}
        out = {"most": saved.get("most", DEFAULTS["most"])}
        for s in SOURCES:
            out[s] = dict(DEFAULTS[s], **(saved.get(s) or {}))
        for s in PROTOCOL:
            out[s]["radios"] = list(out[s]["radios"])
        out["trackers"]["feeds"] = [dict(f) for f in out["trackers"]["feeds"]]
        return out

    def _save(self, c):
        with self._db_mu:
            self.ctx.db().execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))

    def set_conf(self, body):
        """Change the switches and limits: {most, aircraft: {on, radios, km, minutes, most}, ships, aprs, trackers}."""
        if not isinstance(body, dict):
            raise TracksError("Send the settings as an object.")
        with self._mu:
            c = self.conf()
            if "most" in body:
                c["most"] = _whole(body["most"], 1, MOST_MOST, "The maximum number of tracks shown in total must be a whole number from %d to %d.")
            for s in SOURCES:
                b = body.get(s)
                if b is None:
                    continue
                if not isinstance(b, dict):
                    raise TracksError("The settings of a source are an object.")
                if "on" in b:
                    c[s]["on"] = _switch(b["on"])
                if "km" in b:
                    c[s]["km"] = _whole(b["km"], 0, KM_MOST, "The distance limit in kilometers must be a whole number from %d to %d.")
                if "minutes" in b:
                    c[s]["minutes"] = _whole(b["minutes"], 1, MINUTES_MOST, "The time limit in minutes must be a whole number from %d to %d.")
                if "most" in b:
                    c[s]["most"] = _whole(b["most"], 1, MOST_MOST, "The maximum number of tracks shown from one source must be a whole number from %d to %d.")
                if "radios" in b and s in PROTOCOL:
                    r = b["radios"]
                    if not isinstance(r, list) or len(r) > RADIOS_MOST or any(not isinstance(x, str) or not RADIO_ID.match(x) for x in r):
                        raise TracksError("Radios are chosen by their ids.")
                    c[s]["radios"] = sorted(set(r))
            self._save(c)
            self.due = {}                            # every source is read again at the next pass
        return c

    def _feed_clean(self, body, feeds, old=None):
        if not isinstance(body, dict):
            raise TracksError("Send the feed as an object.")
        f = dict(old or {"on": False, "ours": False, "minutes": FEED_USUAL})
        if "name" in body or not old:
            name = " ".join(str(body.get("name") or "").split())[:40]
            if not name:
                raise TracksError("Give the feed a name.")
            if any(x["name"].lower() == name.lower() and x is not old for x in feeds):
                raise TracksError("Another feed has that name.")
            f["name"] = name
        if body.get("url"):
            try:
                url = F.check_address(body["url"])
            except F.FeedError as e:
                raise TracksError(str(e))
            if not old or self.ctx.unseal(old.get("url") or "") != url:     # (the same address typed again changes nothing)
                f["url"], f["host"] = self.ctx.seal(url), F.host_of(url)    # the address can carry the feed's secret: kept sealed
        elif not old:
            raise TracksError("Give the feed's address (https://…).")
        if "minutes" in body:
            f["minutes"] = _whole(body["minutes"], FEED_LEAST, FEED_MOST, "The number of minutes between fetches must be a whole number from %d to %d.")
        for k in ("on", "ours"):
            if k in body:
                f[k] = _switch(body[k])
        return f

    def feed_add(self, body):
        """A new tracker feed: {name, url, minutes, ours, on}. It starts disabled unless on is true."""
        with self._mu:
            c = self.conf()
            t = c["trackers"]
            if len(t["feeds"]) >= FEEDS_MOST:
                raise TracksError("At most %d tracker feeds can be added." % FEEDS_MOST)
            f = self._feed_clean(body, t["feeds"])
            t["seq"] = f["id"] = int(t.get("seq") or 0) + 1                # an id is never given to another feed
            t["feeds"].append(f)
            self._save(c)
            self.due = {}
            return f["id"]

    def feed_change(self, fid, body):
        """Change a feed: any of {name, url, minutes, ours, on}. An address left out is kept."""
        with self._mu:
            c = self.conf()
            feeds = c["trackers"]["feeds"]
            old = next((f for f in feeds if f["id"] == fid), None)
            if old is None:
                raise KeyError(fid)
            new = self._feed_clean(body, feeds, old)
            feeds[feeds.index(old)] = new
            self._save(c)
            st = self.feed_state.get(fid)
            if new.get("url") != old.get("url"):
                self.feed_state.pop(fid, None)       # another address: what the old one said is forgotten
            elif st is not None and ((new["on"] and not old.get("on")) or new["minutes"] != old["minutes"]):
                st["next"], st["fails"] = (st["at"] or 0.0) + new["minutes"] * 60, 0       # (never sooner than the least time: fetch_due)
            self.due = {}

    def feed_remove(self, fid):
        with self._mu:
            c = self.conf()
            feeds = c["trackers"]["feeds"]
            if not any(f["id"] == fid for f in feeds):
                raise KeyError(fid)
            c["trackers"]["feeds"] = [f for f in feeds if f["id"] != fid]
            self._save(c)
            self.feed_state.pop(fid, None)
            self.due = {}

    # ---- life (started by MeshFu when the plugin is enabled and MeshFu is not dark; stopped when it is disabled)
    def start(self):
        if self.running:
            return
        self.running, self.due, self._halt = True, {}, threading.Event()
        # feeds are fetched on a thread of their own, which ends with MeshFu whatever a feed's server does
        threading.Thread(target=self._feed_passes, args=(self._halt,), daemon=True, name="tak-tracks-feeds").start()
        try:
            self.loop = asyncio.get_running_loop()
        except RuntimeError:
            self.loop = None
            return
        self._tasks = [self.loop.create_task(self._pass(self.tick, TICK_S))]

    def stop(self):
        self.running = False
        self._halt.set()
        for t in self._tasks:
            t.cancel()
        self._tasks = []
        with self._mu:
            # a disabled plugin has no permissions left: MeshFu then lets its tracks go stale and clears them itself
            if self.shown and self.can("tak:write"):
                for tid in list(self.shown):
                    try:
                        self.ctx.tak_drop(tid)
                    except Exception:
                        break
            self.shown, self.cand, self.found, self.due = {}, {s: [] for s in SOURCES}, {s: 0 for s in SOURCES}, {}

    async def _pass(self, fn, every):
        while self.running:
            try:
                await asyncio.to_thread(fn)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.ctx.log.exception("a pass failed")
            await asyncio.sleep(every)

    def _feed_passes(self, halt):
        while not halt.wait(FEED_TICK_S):
            try:
                self.fetch_due()
            except Exception:
                self.ctx.log.exception("a round of fetching failed")

    def _tell(self):
        """Tell the open pages that the list changed."""
        try:
            if self.loop is not None and self.loop.is_running():
                self.loop.call_soon_threadsafe(self.ctx.emit, "changed", None)
            else:
                self.ctx.emit("changed", None)
        except Exception:
            pass

    # ---- the sources
    def _radios(self):
        """The radios of each kind read here: {source: [{id, label, state, me}]}."""
        by = {s: [] for s in PROTOCOL}
        try:
            rows = self.ctx.radios()
        except Exception:
            return by
        for r in rows:
            for s, protocol in PROTOCOL.items():
                if r.get("protocol") == protocol and r.get("id") and len(by[s]) < RADIOS_MOST:
                    by[s].append({"id": r["id"], "label": str(r.get("label") or r["id"])[:60], "state": r.get("state") or "off", "me": r.get("me")})
        return by

    def _here(self):
        """This server's position as (lat, lon), or None when it has none or the plugin may not read it."""
        if not self.can("location:read"):
            return None
        try:
            fix = self.ctx.location() or {}
        except Exception:
            return None
        lat, lon = K.number(fix.get("lat"), -90, 90), K.number(fix.get("lon"), -180, 180)
        return None if lat is None or lon is None else (lat, lon)

    def _from_radios(self, source, c, now, here, radios):
        """The tracks of one kind of radio within its limits, nearest first: (the ones to show, how many there were)."""
        if not c["on"] or not (self.can("nodes:read") and self.can("positions:read")) or (c["km"] and here is None):
            return [], 0
        oldest, best = now - c["minutes"] * 60, {}
        for r in [r for r in radios if not c["radios"] or r["id"] in c["radios"]]:
            try:
                rows = self.ctx.nodes(r["id"], heard_since=oldest)              # only those heard within the limit: a busy radio has thousands
            except Exception as e:
                self.ctx.log.warning("the nodes of %s could not be read: %s", r["id"], e)
                continue
            for n in rows:
                heard = n.get("last_heard") or 0
                lat, lon = K.number(n.get("lat"), -90, 90), K.number(n.get("lon"), -180, 180)
                if heard < oldest or lat is None or lon is None or not n.get("node_id") or n["node_id"] == r["me"]:
                    continue
                t = min(now, n.get("pos_time") or heard)             # how old the position is, which is what a map shows
                km = K.km_between(here, (lat, lon)) if here else None
                if t < oldest or (c["km"] and km > c["km"]):
                    continue
                track = MAKE[source](n, r["label"])
                track.update(lat=lat, lon=lon, heard=t, km=km)
                if track["id"] not in best or t > best[track["id"]]["heard"]:       # heard by two radios: the newer one
                    best[track["id"]] = track
                if len(best) >= LOOKED_MOST:
                    break
        tracks = sorted(best.values(), key=K.nearest)
        return tracks[:c["most"]], len(tracks)

    def _from_feeds(self, c, now, here):
        """The newest point of each name of each enabled feed, within the trackers' limits, nearest first."""
        if not c["on"] or (c["km"] and here is None):
            return [], 0
        oldest, tracks = now - c["minutes"] * 60, []
        for f in c["feeds"]:
            st = self.feed_state.get(f["id"]) if f.get("on") else None
            for p in (st or {}).get("points") or []:
                km = K.km_between(here, (p["lat"], p["lon"])) if here else None
                if p["t"] < oldest or (c["km"] and km > c["km"]):
                    continue
                track = K.tracker(p, f, st.get("at"))
                track.update(heard=min(now, p["t"]), km=km)
                tracks.append(track)
        tracks.sort(key=K.nearest)
        return tracks[:c["most"]], len(tracks)

    # ---- the TAK devices' maps
    def tick(self, now=None, force=False):
        """One pass: read again the sources whose time has come (all of them with force), then bring the TAK devices'
        maps in line. Returns {"put", "dropped", "shown"}, or None when nothing was due or everything is off."""
        with self._mu:
            if not self.running:
                return None
            now = self.clock() if now is None else now
            fresh = {s for s in SOURCES if force or now >= self.due.get(s, 0)}
            if not fresh:
                return None
            c = self.conf()
            for s in fresh:
                self.due[s] = now + REFRESH[s]
            if not self.shown and not any(c[s]["on"] for s in SOURCES):
                return None                          # every source is off: nothing is read and nothing is shown
            here, radios = self._here(), self._radios()
            for s in fresh:
                self.cand[s], self.found[s] = self._from_feeds(c[s], now, here) if s == "trackers" else self._from_radios(s, c[s], now, here, radios[s])
            out = self._apply(c, now, fresh)
        self._tell()
        return out

    def _apply(self, c, now, fresh):
        chosen = sorted((t for s in SOURCES for t in self.cand[s]), key=K.nearest)[:c["most"]]
        want = {t["id"] for t in chosen}
        self.problem, put, dropped = "", 0, 0
        for tid in [i for i in self.shown if i not in want]:       # its source no longer has it, or it fell out of the limits
            self._drop(tid)
            dropped += 1
        for t in chosen:
            if t["source"] in fresh or t["id"] not in self.shown:  # put again at its source's refresh, to keep it
                put += 1 if self._put(t, now) else 0
        return {"put": put, "dropped": dropped, "shown": len(self.shown)}

    def _put(self, t, now):
        spec = {"name": t["name"], "lat": t["lat"], "lon": t["lon"], "type": t["type"], "stale": STALE[t["source"]], "remarks": K.remarks(t, now)}
        if t["alt"] is not None:
            spec["alt"] = t["alt"]                   # meters
        if t["course"] is not None and t["speed"] is not None:
            spec["course"], spec["speed"] = t["course"] % 360, t["speed"]      # degrees from true north, meters a second
        try:
            self.ctx.tak_put(t["id"], **spec)
        except Exception as e:                       # refused by MeshFu: a value it does not take, or more than a plugin may show
            self.problem = "A track was not shown: %s" % (str(e)[:160] or e.__class__.__name__)
            if t["id"] in self.shown:
                self._drop(t["id"])
            return False
        self.shown[t["id"]] = {"id": t["id"], "name": t["name"], "kind": t["kind"], "type": t["type"], "km": None if t["km"] is None else round(t["km"], 1),
                               "heard": t["heard"], "source": t["source"], "from": t["origin"]}
        return True

    def _drop(self, tid):
        try:
            self.ctx.tak_drop(tid)
        except Exception:
            pass
        self.shown.pop(tid, None)

    # ---- tracker feeds
    def _fetch(self, url):
        return self.ctx.fetch(url, headers={"Accept": "application/vnd.google-earth.kml+xml, application/geo+json, application/json;q=0.9, */*;q=0.5"},
                              timeout=20, max_bytes=F.MOST_BYTES, https_only=True)      # https at every hop: a redirect to http is refused

    def _within(self, fid, fn):
        """One fetch, waited for no longer than FETCH_S: a server that answers a byte at a time does not hold up the
        other feeds (its fetch is left to end by itself, and the feed is not asked again until it has)."""
        box = {}

        def run():
            try:
                box["out"] = fn()
            except BaseException as e:               # noqa: BLE001 (handed to the caller below)
                box["err"] = e
        t = threading.Thread(target=run, daemon=True, name="tak-tracks-fetch")
        t.start()
        t.join(FETCH_S)
        if t.is_alive():
            self._slow[fid] = t
            raise F.FeedError("The feed's server took longer than %d seconds to answer." % FETCH_S)
        if "err" in box:
            raise box["err"]
        return box["out"]

    def fetch_due(self, now=None):
        """Fetch the tracker feeds whose time has come: only while the source and the feed are enabled, fetching is
        allowed and MeshFu is not dark, and never the same address twice within the least time between two fetches,
        whatever was changed meanwhile. Returns how many feeds were asked for."""
        if not self.running or not self._fetch_mu.acquire(blocking=False):
            return 0
        try:
            t = self.conf()["trackers"]
            if not t["on"] or self.ctx.dark():
                return 0
            asked = 0
            for f in t["feeds"]:
                at = self.clock() if now is None else now
                with self._mu:
                    st = self.feed_state.setdefault(f["id"], {"points": [], "at": None, "ok": None, "note": "", "fails": 0, "next": 0.0})
                if not f.get("on") or not self.running or at < st["next"]:
                    continue
                if f["id"] in self._slow and self._slow[f["id"]].is_alive():
                    continue                         # its last fetch is still open: no second one beside it
                self._slow.pop(f["id"], None)
                if not self.can("internet:fetch@" + str(f.get("host") or "")):
                    got = {"ok": False, "note": "Not fetched: this plugin may not fetch from the internet yet."}
                else:
                    url = self.ctx.unseal(f.get("url") or "")
                    key = hashlib.sha256(url.encode("utf-8")).hexdigest()
                    self._asked = {k: v for k, v in self._asked.items() if at - v < FEED_LEAST * 60}
                    if key in self._asked:
                        continue                     # this address was asked less than the least time ago
                    self._asked[key] = at
                    got = self._fetch_one(f, url, st["fails"], at)
                    asked += 1
                with self._mu:
                    if self.feed_state.get(f["id"]) is st:           # not given another address, or removed, while it was fetched
                        st.update(got)
            if asked:
                with self._mu:
                    self.due["trackers"] = 0         # shown at the next pass
            return asked
        finally:
            self._fetch_mu.release()

    def _fetch_one(self, f, url, fails, at):
        """Fetch and read one feed: what to note of it ({ok, at, fails, note, next} and, when read, its points)."""
        wait = f["minutes"] * 60
        try:
            if not url:
                raise F.FeedError("The saved address cannot be read on this server. Enter it again.")
            F.check_address(url)                     # https only: checked again before every fetch
            status, _headers, body = self._within(f["id"], lambda: self.fetch(url))
            if status != 200:
                raise F.FeedError("The feed's server answered %s." % status)
            got = F.parse(body, at)
        except Exception as e:
            if isinstance(e, F.FeedError):
                why = str(e)
            else:
                said = str(e).replace(url, "the address") if url else str(e)
                why = "The feed could not be fetched (%s)." % (said[:140].rstrip(".") or e.__class__.__name__)
            # tried again after the feed's own time, doubled for each failure in a row, up to an hour (or its own time, if longer)
            return {"ok": False, "at": at, "fails": fails + 1, "note": why, "next": at + min(max(3600, wait), wait * 2 ** min(fails, 5))}
        left = ", ".join(words % got["left_out"][k] for k, words in LEFT_OUT if got["left_out"][k])
        note = "Points read: %d. Names: %d.%s" % (got["seen"], len(got["points"]), " Left out: %s." % left if left else "")
        return {"ok": True, "at": at, "fails": 0, "note": note, "points": got["points"], "next": at + wait}

    # ---- for the page
    def view(self, admin=False):
        """The switches and limits, what is being shown, and what stands in the way. Feed addresses are never given."""
        with self._mu:
            c = self.conf()
            radios, here = self._radios(), self._here()
            feeds = []
            for f in c["trackers"]["feeds"]:
                st = self.feed_state.get(f["id"]) or {}
                row = {"id": f["id"], "name": f["name"], "on": bool(f.get("on")), "ours": bool(f.get("ours")), "minutes": f["minutes"],
                       "fetched": st.get("at"), "ok": st.get("ok"), "note": st.get("note", ""), "names": len(st.get("points") or [])}
                if admin:
                    row["host"] = f.get("host", "")
                elif st.get("ok") is False:
                    row["note"] = "The last fetch did not succeed."      # why can name the feed's host, which is the administrators' to see
                feeds.append(row)
            sources = {}
            for s in SOURCES:
                sources[s] = {"found": self.found[s], "shown": sum(1 for r in self.shown.values() if r["source"] == s)}
                if s in PROTOCOL:
                    sources[s].update(plugin=self._has(PLUGIN[s]), radios=[{k: r[k] for k in ("id", "label", "state")} for r in radios[s]])
            conf = {"most": c["most"]}
            for s in SOURCES:
                conf[s] = {k: v for k, v in c[s].items() if k not in ("feeds", "seq")}
            return {"running": self.running, "dark": bool(self.ctx.dark()), "here": here is not None, "missing": self.missing(c), "conf": conf, "feeds": feeds,
                    "sources": sources, "shown": sorted(self.shown.values(), key=K.nearest), "total": len(self.shown), "problem": self.problem,
                    "refresh": dict(REFRESH), "stale": dict(STALE),
                    "limits": {"most": MOST_MOST, "km": KM_MOST, "minutes": MINUTES_MOST, "feeds": FEEDS_MOST, "feed_minutes": [FEED_LEAST, FEED_MOST]}}
