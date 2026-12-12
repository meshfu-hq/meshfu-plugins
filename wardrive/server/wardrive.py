"""Wardriving: while a session is running, every packet heard is written down with where this server was at that
moment and how well the packet was heard. Driving, walking or flying a route this way maps where the mesh reaches.

Only receiving: nothing is transmitted. A packet is logged only when the server's own position is fresh (under a
minute old), so a session without a position source records nothing and says so.
"""
import csv, io, json, math, threading, time

FRESH_S = 60
MAX_POINTS = 50000                 # handed out at once


def _km(a, b):
    r = math.pi / 180
    h = math.sin((b[0] - a[0]) * r / 2) ** 2 + math.cos(a[0] * r) * math.cos(b[0] * r) * math.sin((b[1] - a[1]) * r / 2) ** 2
    return 12742.0176 * math.asin(min(1.0, math.sqrt(h)))


SCHEMA = """CREATE TABLE IF NOT EXISTS wardrive (id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL, t REAL NOT NULL, lat REAL NOT NULL,
  lon REAL NOT NULL, alt REAL, radio_id TEXT, src TEXT, kind TEXT, snr REAL, rssi REAL, hops INTEGER);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)"""


class Db:
    """The plugin's database. One statement at a time: requests come on several threads and share the one connection
    (seen with two pages open at once: a list of sessions failed with an error from inside sqlite)."""

    def __init__(self, conn):
        self.c, self._lock = conn, threading.RLock()
        for stmt in SCHEMA.split(";"):
            self.c.execute(stmt)

    def _all(self, sql, args=()):
        with self._lock:
            return [dict(r) for r in self.c.execute(sql, args).fetchall()]

    def _run(self, sql, args=()):
        with self._lock:
            return self.c.execute(sql, args)

    def pref(self, k):
        with self._lock:
            r = self.c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else None

    def set_pref(self, k, v):
        with self._lock:
            self.c.execute("INSERT INTO kv (k, v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))


class Wardrive:
    """store: Db (the plugin's own database); here(): this server's position (ctx.location)."""

    def __init__(self, store, here):
        self.store, self.here = store, here
        self.skipped = 0

    def state(self):
        return self.store.pref("wardrive") or {"on": False, "session": None, "since": None}

    def view(self):
        st = self.state()
        fix = self.here()
        return dict(st, has_position=bool(fix and time.time() - (fix.get("t") or 0) < FRESH_S), skipped=self.skipped, sessions=self.sessions())

    def set(self, on, name=None):
        st = self.state()
        if on:
            name = (str(name or "").strip() or time.strftime("Session %Y-%m-%d %H:%M"))[:60]
            st = {"on": True, "session": name, "since": time.time()}
            self.skipped = 0
        else:
            st = {"on": False, "session": st.get("session"), "since": None}
        self.store.set_pref("wardrive", st)
        return self.view()

    def _on_event(self, radio_id, kind, p):
        if kind != "packet" or not isinstance(p, dict) or p.get("dir") != "rx" or (p.get("snr") is None and p.get("rssi") is None):
            return
        st = self.state()
        if not st.get("on"):
            return
        fix = self.here()
        if not fix or time.time() - (fix.get("t") or 0) > FRESH_S:
            self.skipped += 1
            return
        self.store._run("INSERT INTO wardrive (session, t, lat, lon, alt, radio_id, src, kind, snr, rssi, hops) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (st["session"], p.get("t") or time.time(), fix["lat"], fix["lon"], fix.get("alt"), radio_id, p.get("src"), p.get("kind"), p.get("snr"), p.get("rssi"), p.get("hops")))

    def sessions(self):
        out = []
        for r in self.store._all("SELECT session, COUNT(*) AS points, MIN(t) AS first, MAX(t) AS last, COUNT(DISTINCT src) AS nodes, AVG(snr) AS snr FROM wardrive GROUP BY session ORDER BY last DESC"):
            pts = self.store._all("SELECT lat, lon FROM wardrive WHERE session=? ORDER BY t", (r["session"],))
            km, prev = 0.0, None
            for q in pts:
                cur = (q["lat"], q["lon"])
                if prev and cur != prev:
                    km += _km(prev, cur)
                prev = cur
            out.append(dict(r, km=round(km, 2), snr=None if r["snr"] is None else round(r["snr"], 1)))
        return out

    def points(self, session=None):
        sql, args = "SELECT t, lat, lon, alt, radio_id, src, kind, snr, rssi, hops, session FROM wardrive", []
        if session:
            sql, args = sql + " WHERE session=?", [session]
        return self.store._all(sql + " ORDER BY t DESC LIMIT %d" % MAX_POINTS, args)

    def geojson(self, session=None):
        def color(snr):
            return "#888888" if snr is None else "#16a34a" if snr >= 5 else "#84cc16" if snr >= 0 else "#d97706" if snr >= -7 else "#dc2626"
        return {"type": "FeatureCollection", "features": [
            {"type": "Feature", "properties": {"color": color(p["snr"]), "snr": p["snr"], "rssi": p["rssi"], "src": p["src"], "t": p["t"], "hops": p["hops"]},
             "geometry": {"type": "Point", "coordinates": [p["lon"], p["lat"]]}} for p in self.points(session)]}

    def csv(self, session=None):
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["time_utc", "latitude", "longitude", "altitude_m", "radio", "node", "packet", "snr_db", "rssi_dbm", "hops", "session"])
        for p in reversed(self.points(session)):
            w.writerow([time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(p["t"])), p["lat"], p["lon"], p["alt"], p["radio_id"], p["src"], p["kind"], p["snr"], p["rssi"], p["hops"], p["session"]])
        return out.getvalue()

    def remove(self, session):
        self.store._run("DELETE FROM wardrive WHERE session=?", (session,))
        return True
