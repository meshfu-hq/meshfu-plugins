"""The record of the TAK record and replay plugin: what the TAK devices connected to this server report, kept for a
set time in the plugin's own database.

A Recorder is told what the devices report (ctx.on("tak")). While an administrator has recording enabled it keeps the
kinds chosen: each device's reports (thinned: a report is kept when the device moved about 10 m, or 60 seconds after
the last one kept), lines said to everyone, alerts and their cancellations, devices leaving, and other events meant for
everyone with their type, uid and XML. What is older than the days kept goes, and the oldest goes first when the
record is larger than it may be. It gives the record back as the list of devices, the list of events, the shapes of
one moment for a map (each device's trail up to the moment and its place at it), and the points of a time span for a
GPX or KML file (export.py).

What devices send each other privately is never given to a plugin, so it is never here. Uses only ctx."""
import asyncio, bisect, hashlib, json, math, re, threading, time
from array import array
from collections import OrderedDict
from xml.etree import ElementTree as ET

MB = 1024 * 1024
KINDS = ("positions", "chat", "alerts", "events")
# recording itself is off until an administrator enables it; positions and alerts are then kept, chat and other events not
DEFAULTS = {"on": False, "days": 7, "max_mb": 200, "share": False, "kinds": {"positions": True, "chat": False, "alerts": True, "events": False}}
DAYS, MAX_MB = (1, 90), (1, 10000)
MOVE_M, EVERY_S = 10.0, 60.0          # a report is kept when the device moved this far, or this long after the last one kept
GAP_S = 600.0                         # a trail is broken where a device was not heard for this long; its place is then drawn faded
NEAR_S = 300.0                        # "near a moment": this long before and after it
MAX_XML, MAX_WORDS = 65536, 2000      # an event's XML (MeshFu's own limit for one event) and a chat line
MAX_PENDING, FLUSH_AT = 5000, 500     # rows waiting to be written; written at once at this many when no timer runs
MAX_KNOWN = 5000                      # devices, alerts and events remembered for thinning
MAX_CHOSEN = 200                      # devices in one replay or one file
TRAIL_TOTAL, TRAIL_EACH = 20000, 500  # points drawn for one moment: in all, and for one device
EXPORT_POINTS, EXPORT_EVENTS = 200000, 20000
LIST_EVENTS, LIST_DEVICES, NEAR_EVENTS = 500, 2000, 100
SHARED_S = 600.0                      # a replay shown to everyone ends this long after the operator last moved it
TICK_S, PRUNE_EVERY = 2.0, 30         # rows are written every two seconds, the limits applied every minute
EVENT_KINDS = ("chat", "alert", "cancel", "gone", "event")
SAID = ("chat", "alert", "cancel")    # what was said and alerted
GREY = "#8a8f98"
# TAK's team names are colors
TEAMS = {"white": "#cbd5e1", "yellow": "#eab308", "orange": "#f97316", "magenta": "#d946ef", "red": "#dc2626", "maroon": "#7f1d1d", "purple": "#7c3aed",
         "dark blue": "#1e3a8a", "blue": "#2563eb", "cyan": "#06b6d4", "teal": "#0d9488", "green": "#16a34a", "dark green": "#14532d", "brown": "#92400e"}
OTHERS = ("#2563eb", "#dc2626", "#16a34a", "#d97706", "#7c3aed", "#0d9488", "#db2777", "#65a30d", "#0891b2", "#ea580c")

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)",
    # who a device is, as it last said; kept only while something of it is in the record
    "CREATE TABLE IF NOT EXISTS devices (uid TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', team TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT '')",
    "CREATE TABLE IF NOT EXISTS points (id INTEGER PRIMARY KEY, t REAL NOT NULL, uid TEXT NOT NULL, lat REAL NOT NULL, lon REAL NOT NULL, alt REAL, course REAL, speed REAL, battery INTEGER)",
    "CREATE INDEX IF NOT EXISTS points_t ON points (t, uid)",
    "CREATE INDEX IF NOT EXISTS points_uid ON points (uid, t)",
    # kind: chat (words: the line, type: its room, ref: its id), alert (words: which alert, ref: its uid), cancel, gone
    # (the device left), event (anything else for everyone: its type, ref: its uid, its xml, words: its name, lat and
    # lon: where it says it is). uid: the device it came from; name: that device's name then
    "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, t REAL NOT NULL, uid TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL, words TEXT NOT NULL DEFAULT '',"
    " type TEXT NOT NULL DEFAULT '', ref TEXT NOT NULL DEFAULT '', lat REAL, lon REAL, xml TEXT NOT NULL DEFAULT '')",
    "CREATE INDEX IF NOT EXISTS events_t ON events (t)",
    "CREATE INDEX IF NOT EXISTS events_uid ON events (uid, t)",
)
_NOT_TEXT = re.compile("[^\x09\x0a\x0d\x20-퟿-�\U00010000-\U0010ffff]")
_STAMPS = re.compile(r"""\s(?:time|start|stale)=(?:"[^"]*"|'[^']*')""")


class RecordError(Exception):
    pass


def text(v, most):
    """Text as it is kept: without characters a file could not hold, and no longer than most."""
    return _NOT_TEXT.sub("", "" if v is None else str(v))[:most]


def num(v, lo=None, hi=None):
    """A finite number within its bounds, or None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    if not math.isfinite(v) or (lo is not None and v < lo) or (hi is not None and v > hi):
        return None
    return v


def whole(v, lo, hi):
    """A whole number within its bounds (7.0 from a page counts as 7), or None."""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        return None
    return v


def metres(lat1, lon1, lat2, lon2):
    """How far apart two places are, near enough for places close to each other."""
    x = math.radians(lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    return 6371000.0 * math.hypot(x, math.radians(lat2 - lat1))


def color_of(team, uid):
    """A device's color on the map: its team's (TAK teams are named after colors), else one of its own."""
    c = TEAMS.get((team or "").strip().lower())
    return c or OTHERS[int(hashlib.blake2b(uid.encode("utf-8", "replace"), digest_size=2).hexdigest(), 16) % len(OTHERS)]


def clean_conf(saved):
    """The settings as they are used: what was saved where it is valid, the defaults elsewhere."""
    saved = saved if isinstance(saved, dict) else {}
    kinds = saved.get("kinds") if isinstance(saved.get("kinds"), dict) else {}
    return {"on": saved.get("on") is True, "share": saved.get("share") is True,
            "days": whole(saved.get("days"), *DAYS) or DEFAULTS["days"], "max_mb": whole(saved.get("max_mb"), *MAX_MB) or DEFAULTS["max_mb"],
            "kinds": {k: kinds[k] if isinstance(kinds.get(k), bool) else DEFAULTS["kinds"][k] for k in KINDS}}


def read_event(xml):
    """What an event says of itself: (its name, lat, lon), each empty when it does not say or cannot be read."""
    if not xml or "<!DOCTYPE" in xml or "<!ENTITY" in xml:
        return "", None, None
    try:
        ev = ET.fromstring(xml.encode("utf-8"))
    except Exception:                                 # not XML after all: kept as it came, without a name or a place
        return "", None, None
    contact, pt = ev.find("detail/contact"), ev.find("point")
    name = (contact.get("callsign") or "") if contact is not None else ""
    try:
        lat, lon = float(pt.get("lat")), float(pt.get("lon"))
    except (TypeError, ValueError, AttributeError):
        return name, None, None
    if num(lat, -90, 90) is None or num(lon, -180, 180) is None or (lat == 0 and lon == 0):
        return name, None, None
    return name, lat, lon


def granted(ctx, want):
    """Whether one of the plugin's grants covers a scope (without raising, and without logging a refusal)."""
    try:
        have = ctx.granted()
    except Exception:
        return False
    return any(str(g).split("?", 1)[0].partition("@")[0] == want for g in have)


class Recorder:
    def __init__(self, ctx, now=time.time):
        self.ctx, self.now = ctx, now
        # the one database connection is used by the timer's thread and the routes' threads: one statement, or one
        # read-change-save, at a time. What devices report is only put in a list (never waiting for the database)
        self._mu = threading.RLock()
        self._pmu = threading.Lock()                  # the rows waiting, and what is remembered for thinning
        self._pending = []
        self._last = OrderedDict()                    # uid -> (t, lat, lon) of its last report kept
        self._alerts = OrderedDict()                  # an alert's uid -> True while it is on, False once canceled
        self._events = OrderedDict()                  # an event's uid -> (t, what it said) as last kept
        self._names = OrderedDict()                   # uid -> (name, team, role) as last written
        self._spans = OrderedDict()                   # the trails of the time spans last replayed
        self._conf = None
        self._task = None
        self._told = None                             # the thing last told, to know it when it is told again
        self.version = 0                              # goes up when rows are taken out
        self.shared = None                            # the replay an operator shows to everyone
        self.offered = False
        self.count = {"heard": 0, "kept": 0, "thinned": 0, "dropped": 0}
        self.limits_every = TICK_S * PRUNE_EVERY      # the limits are applied this often, by the timer or else before a read
        self._limits_at = 0.0
        with self._mu:
            db = ctx.db()
            db.execute("PRAGMA secure_delete = ON")   # what is erased is overwritten, not only unlinked
            for sql in SCHEMA:
                db.execute(sql)

    # ---- settings
    def conf(self, fresh=False):
        c = self._conf
        if c is None or fresh:
            with self._mu:
                row = self.ctx.db().execute("SELECT value FROM kv WHERE key='conf'").fetchone()
            try:
                saved = json.loads(row[0]) if row else {}
            except ValueError:
                saved = {}
            c = self._conf = clean_conf(saved)
        return c

    def set_conf(self, body):
        if not isinstance(body, dict):
            raise RecordError("Send the settings as an object.")
        with self._mu:                                # read, change and save as one step
            c = clean_conf(self.conf(True))
            for key, words in (("on", "Recording is enabled with true and disabled with false."), ("share", "The shared replay layer is enabled with true and disabled with false.")):
                if key in body:
                    if not isinstance(body[key], bool):
                        raise RecordError(words)
                    c[key] = body[key]
            for key, bounds, words in (("days", DAYS, "Days kept is a whole number from %d to %d." % DAYS),
                                       ("max_mb", MAX_MB, "The maximum record size is a whole number of megabytes from %d to %d." % MAX_MB)):
                if key in body:
                    v = whole(body[key], *bounds)
                    if v is None:
                        raise RecordError(words)
                    c[key] = v
            if "kinds" in body:
                k = body["kinds"]
                if not isinstance(k, dict) or any(name not in KINDS or not isinstance(v, bool) for name, v in k.items()):
                    raise RecordError("What is recorded is chosen with positions, chat, alerts and events, each true or false.")
                c["kinds"].update(k)
            self.ctx.db().execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))
            self._conf = c
        if not c["share"]:
            self.shared = None
        self.offer()
        self.prune()                                  # a lower limit takes the oldest out at once
        return c

    # ---- in: what the devices report (it arrives on MeshFu's own loop, so nothing here waits for the database)
    def take(self, data):
        """One thing the TAK devices reported. Nothing is kept while recording is off, and of each kind only while
        its own switch is on."""
        if data is self._told:                        # the same thing told twice (two listeners after a new start): taken once
            return
        self._told = data
        self.count["heard"] += 1
        if not isinstance(data, dict) or data.get("to") is not None:      # for a contact some plugin made: not for everyone
            return
        c = self.conf()
        if not c["on"]:
            return
        what, kinds, now = data.get("what"), c["kinds"], self.now()
        with self._pmu:
            if what == "report" and kinds["positions"]:
                self._report(data.get("device"), now)
            elif what == "gone" and kinds["positions"]:
                uid = text(data.get("uid"), 200)
                if uid:
                    self._last.pop(uid, None)         # its next report is kept wherever it is
                    self._event(now, uid, data.get("callsign"), "gone")
            elif what == "chat" and kinds["chat"]:
                who = data.get("from") if isinstance(data.get("from"), dict) else {}
                self._event(now, text(who.get("uid"), 200), who.get("callsign"), "chat", text(data.get("text"), MAX_WORDS), text(data.get("room"), 60), text(data.get("id"), 100))
            elif what == "alert" and kinds["alerts"]:
                self._alert(data, now)
            elif what == "event" and kinds["events"]:
                self._other(data, now)
            full = len(self._pending) >= FLUSH_AT and self._task is None
        if full:                                      # no timer is running (MeshFu started dark): written here
            try:
                self.flush()
            except Exception:
                self.ctx.log.exception("the TAK record could not be written")

    def _remember(self, known, key, value):
        known[key] = value
        known.move_to_end(key)
        while len(known) > MAX_KNOWN:
            known.popitem(last=False)

    def _queue(self, row):
        if len(self._pending) >= MAX_PENDING:         # the database does not keep up: counted, never piling up without end
            self.count["dropped"] += 1
            return
        self._pending.append(row)
        if row[0] != "d":
            self.count["kept"] += 1

    def _name(self, uid, name, team=None, role=None):
        """Who a device is, written when it changes. A chat line or an alert names the device but not its team."""
        had = self._names.get(uid)
        new = (text(name, 60) or (had[0] if had else ""), text(team, 30) if team is not None else (had[1] if had else ""), text(role, 30) if role is not None else (had[2] if had else ""))
        if new != had:
            self._remember(self._names, uid, new)
            self._queue(("d", uid) + new)
        return new[0]

    def _report(self, d, now):
        if not isinstance(d, dict):
            return
        uid, lat, lon = text(d.get("uid"), 200), num(d.get("lat"), -90, 90), num(d.get("lon"), -180, 180)
        if not uid or lat is None or lon is None:     # a device that does not know where it is has no point to keep
            return
        last = self._last.get(uid)
        if last is not None and abs(now - last[0]) < EVERY_S and metres(last[1], last[2], lat, lon) < MOVE_M:
            self.count["thinned"] += 1
            return
        self._remember(self._last, uid, (now, lat, lon))
        self._name(uid, d.get("callsign"), d.get("team") or "", d.get("role") or "")
        battery = num(d.get("battery"), 0, 100)
        self._queue(("p", now, uid, lat, lon, num(d.get("alt"), -100000, 100000), num(d.get("course"), 0, 360), num(d.get("speed"), 0, 100000), None if battery is None else int(battery)))

    def _event(self, now, uid, name, kind, words="", type_="", ref="", lat=None, lon=None, xml=""):
        name = self._name(uid, name) if uid else text(name, 60)
        self._queue(("e", now, uid, name, kind, words, type_, ref, lat, lon, xml))

    def _alert(self, data, now):
        """An alert when it starts and when it is canceled: a device repeats its alert every few seconds while it is on."""
        who = data.get("from") if isinstance(data.get("from"), dict) else {}
        ref, cancel = text(data.get("uid"), 200), bool(data.get("cancel"))
        if self._alerts.get(ref) is (not cancel):
            self.count["thinned"] += 1
            return
        self._remember(self._alerts, ref, not cancel)
        self._event(now, text(who.get("uid"), 200), who.get("callsign"), "cancel" if cancel else "alert", "" if cancel else text(data.get("kind"), 60) or "Alert", "", ref)

    def _other(self, data, now):
        """Anything else meant for everyone (a marker, a drawing, a deletion), with its type, uid and XML. The same
        event sent again within a minute, saying the same, is not kept twice."""
        who = data.get("from") if isinstance(data.get("from"), dict) else {}
        xml, ref = data.get("xml") if isinstance(data.get("xml"), str) else "", text(data.get("uid"), 200)
        said = hashlib.blake2b(_STAMPS.sub("", xml).encode("utf-8", "replace"), digest_size=16).digest()
        last = self._events.get(ref)
        if last is not None and last[1] == said and abs(now - last[0]) < EVERY_S:
            self.count["thinned"] += 1
            return
        self._remember(self._events, ref, (now, said))
        name, lat, lon = read_event(xml) if len(xml) <= MAX_XML else ("", None, None)
        self._event(now, text(who.get("uid"), 200), who.get("callsign"), "event", text(name, 200), text(data.get("type"), 60), ref, lat, lon, text(xml, MAX_XML) if len(xml) <= MAX_XML else "")

    def flush(self):
        """Write the rows that wait. Returns how many."""
        with self._pmu:
            rows, self._pending = self._pending, []
        if not rows:
            return 0
        with self._mu:
            db = self.ctx.db()
            db.execute("BEGIN")
            try:
                for r in rows:
                    if r[0] == "p":
                        db.execute("INSERT INTO points (t, uid, lat, lon, alt, course, speed, battery) VALUES (?,?,?,?,?,?,?,?)", r[1:])
                    elif r[0] == "e":
                        db.execute("INSERT INTO events (t, uid, name, kind, words, type, ref, lat, lon, xml) VALUES (?,?,?,?,?,?,?,?,?,?)", r[1:])
                    else:                             # a name always; a team and a role only when the device said them
                        db.execute("INSERT INTO devices (uid, name, team, role) VALUES (?,?,?,?) ON CONFLICT(uid) DO UPDATE SET name = CASE WHEN excluded.name != '' THEN excluded.name ELSE name END,"
                                   " team = CASE WHEN excluded.team != '' THEN excluded.team ELSE team END, role = CASE WHEN excluded.role != '' THEN excluded.role ELSE role END", r[1:])
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                self.count["dropped"] += len(rows)
                raise
        return len(rows)

    # ---- the limits
    def size(self):
        """How much the record holds, in bytes: the pages of the database in use."""
        with self._mu:
            db = self.ctx.db()
            pages, free, page = (db.execute("PRAGMA " + p).fetchone()[0] for p in ("page_count", "freelist_count", "page_size"))
        return (pages - free) * page

    def _ready(self):
        """Before anything is read: the rows that wait are written, and the limits applied if the timer did not do so
        lately (it does not run while MeshFu is dark), so that nothing older than the days kept is ever given out."""
        if time.monotonic() - self._limits_at >= self.limits_every:
            self.prune()
        else:
            self.flush()

    def prune(self):
        """What is older than the days kept goes; then the oldest goes, a part at a time, until the record is no
        larger than it may be. Returns how many rows went."""
        self.flush()
        self._limits_at = time.monotonic()
        c, gone = self.conf(), 0
        with self._mu:
            db = self.ctx.db()
            for table in ("points", "events"):
                gone += db.execute("DELETE FROM %s WHERE t < ?" % table, (self.now() - c["days"] * 86400,)).rowcount
        for _ in range(400):
            with self._mu:                            # one part at a time, so that a reader never waits long
                if self.size() <= c["max_mb"] * MB:
                    break
                db, cuts = self.ctx.db(), []
                for table in ("points", "events"):
                    n = db.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
                    if n:                             # the time by which the oldest twentieth of this table was written
                        cuts.append(db.execute("SELECT t FROM %s ORDER BY t LIMIT 1 OFFSET ?" % table, (max(1, n // 20) - 1,)).fetchone()[0])
                if not cuts:
                    break
                for table in ("points", "events"):
                    gone += db.execute("DELETE FROM %s WHERE t <= ?" % table, (min(cuts),)).rowcount
        if gone:
            self._after_removal()
        return gone

    def _after_removal(self):
        with self._mu:
            self.ctx.db().execute("DELETE FROM devices WHERE NOT EXISTS (SELECT 1 FROM points WHERE points.uid = devices.uid) AND NOT EXISTS (SELECT 1 FROM events WHERE events.uid = devices.uid)")
            self.version += 1
            self._spans.clear()
        with self._pmu:
            self._names.clear()                       # a device whose rows all went is written again when it is next heard

    def erase(self, t0=None, t1=None):
        """Erase a time span, or everything. What was erased is overwritten in the database file, and the file made
        small again when everything went. Returns how many points and events went."""
        self.flush()
        with self._mu:
            db = self.ctx.db()
            if t0 is None:
                out = {"points": db.execute("DELETE FROM points").rowcount, "events": db.execute("DELETE FROM events").rowcount}
            else:
                out = {"points": db.execute("DELETE FROM points WHERE t >= ? AND t <= ?", (t0, t1)).rowcount, "events": db.execute("DELETE FROM events WHERE t >= ? AND t <= ?", (t0, t1)).rowcount}
            self._after_removal()
            try:                                      # no copy of what was erased stays beside the database either
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                if t0 is None:
                    db.execute("VACUUM")
                    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:                         # the rows are gone either way; the files are tidied at the next erasure
                pass
        if t0 is None:
            with self._pmu:                           # nothing of the erased record stays in memory either
                self._last.clear(); self._alerts.clear(); self._events.clear()
        self.shared = self._told = None
        return out

    # ---- out
    def _in(self, column, values, args):
        args.extend(values)
        return " AND %s IN (%s)" % (column, ",".join("?" * len(values)))

    def view(self):
        """What everyone signed in may know: whether recording is on, what is kept and for how long, the time the
        record spans and how much it holds."""
        self.offer()
        self._ready()
        c = self.conf()
        with self._mu:
            db = self.ctx.db()
            one = lambda sql: db.execute(sql).fetchone()[0]
            ends = [one("SELECT %s(t) FROM %s" % (f, t)) for f in ("MIN", "MAX") for t in ("points", "events")]
            count = {"devices": one("SELECT COUNT(*) FROM devices"), "points": one("SELECT COUNT(*) FROM points"), "events": one("SELECT COUNT(*) FROM events")}
        first, last = [x for x in ends[:2] if x is not None], [x for x in ends[2:] if x is not None]
        sh = self._shared_now()
        return {"conf": c, "limits": {"days": list(DAYS), "max_mb": list(MAX_MB), "devices": MAX_CHOSEN}, "span": {"from": min(first), "to": max(last)} if first else None, "count": count,
                "size": {"bytes": self.size(), "max": c["max_mb"] * MB}, "draw": granted(self.ctx, "map:draw"), "shared": {"by": sh["by"], "at": sh["at"]} if sh else None,
                "rules": {"move_m": MOVE_M, "every_s": EVERY_S, "near_s": NEAR_S}}

    def devices(self):
        """The devices something is kept of: name, team, first and last time, points kept."""
        self._ready()
        with self._mu:
            db, out = self.ctx.db(), {}
            for uid, a, b, n in db.execute("SELECT uid, MIN(t), MAX(t), COUNT(*) FROM points GROUP BY uid LIMIT 20000").fetchall():
                out[uid] = {"uid": uid, "first": a, "last": b, "points": n}
            for uid, a, b in db.execute("SELECT uid, MIN(t), MAX(t) FROM events WHERE uid != '' GROUP BY uid LIMIT 20000").fetchall():
                d = out.setdefault(uid, {"uid": uid, "first": a, "last": b, "points": 0})
                d["first"], d["last"] = min(d["first"], a), max(d["last"], b)
            rows = sorted(out.values(), key=lambda d: -d["last"])[:LIST_DEVICES]
            names = self._who(db, [d["uid"] for d in rows])
        for d in rows:
            name, team, role = names.get(d["uid"], ("", "", ""))
            d.update(name=name or d["uid"], team=team, role=role)
        return rows

    def _who(self, db, uids):
        out = {}
        for i in range(0, len(uids), 500):
            part = uids[i:i + 500]
            for uid, name, team, role in db.execute("SELECT uid, name, team, role FROM devices WHERE uid IN (%s)" % ",".join("?" * len(part)), part).fetchall():
                out[uid] = (name, team, role)
        return out

    def events(self, t0, t1, uids=None, kinds=None, limit=LIST_EVENTS, newest=True):
        """The events of a time span: (rows, whether there are more than the limit). Without their XML (event())."""
        self._ready()
        args = [t0, t1]
        sql = "SELECT id, t, uid, name, kind, words, type, ref, lat, lon, xml != '' FROM events WHERE t >= ? AND t <= ?"
        if uids:
            sql += self._in("uid", uids, args)
        if kinds:
            sql += self._in("kind", kinds, args)
        way = "DESC" if newest else "ASC"
        with self._mu:
            got = self.ctx.db().execute(sql + " ORDER BY t %s, id %s LIMIT ?" % (way, way), args + [limit + 1]).fetchall()
        rows = [{"id": r[0], "t": r[1], "uid": r[2], "name": r[3] or r[2], "kind": r[4], "words": r[5], "type": r[6], "ref": r[7], "lat": r[8], "lon": r[9], "xml": bool(r[10])} for r in got[:limit]]
        return rows, len(got) > limit

    def event(self, event_id):
        """One event, with its XML."""
        self._ready()
        with self._mu:
            r = self.ctx.db().execute("SELECT id, t, uid, name, kind, words, type, ref, lat, lon, xml FROM events WHERE id = ?", (event_id,)).fetchone()
        return {"id": r[0], "t": r[1], "uid": r[2], "name": r[3] or r[2], "kind": r[4], "words": r[5], "type": r[6], "ref": r[7], "lat": r[8], "lon": r[9], "xml": r[10]} if r else None

    # ---- one moment, for a map
    def _span(self, t0, t1, uids):
        """The trails of a time span, read once and kept a while: for each device its points (thinned to what a map
        needs), where its trail breaks and when it left. A span that is over stays as read until rows are taken out;
        one that still grows is read again after a few seconds."""
        key = (t0, t1, tuple(uids) if uids else None)
        with self._mu:
            hit = self._spans.get(key)
            if hit and hit["version"] == self.version and (hit["closed"] or time.monotonic() - hit["built"] < 15):
                return hit
            db, version, closed = self.ctx.db(), self.version, t1 < self.now() - 1
            if uids:
                counts = [(u, db.execute("SELECT COUNT(*) FROM points WHERE uid = ? AND t >= ? AND t <= ?", (u, t0, t1)).fetchone()[0]) for u in uids]
                counts, more = [(u, n) for u, n in counts if n], False
            else:                                     # everyone: the devices with the most points, when there are too many
                got = db.execute("SELECT uid, COUNT(*) FROM points WHERE t >= ? AND t <= ? GROUP BY uid ORDER BY COUNT(*) DESC LIMIT ?", (t0, t1, MAX_CHOSEN + 1)).fetchall()
                counts, more = [(r[0], r[1]) for r in got[:MAX_CHOSEN]], len(got) > MAX_CHOSEN
            each = max(50, min(TRAIL_EACH, TRAIL_TOTAL // max(1, len(counts))))
            trails, thinned = OrderedDict(), False
            for uid, n in counts:
                step = -(-n // each)
                sql, args = "SELECT t, lon, lat FROM points WHERE uid = ? AND t >= ? AND t <= ?", [uid, t0, t1]
                if step > 1:                          # a long trail is drawn with every few points of it
                    thinned = True
                    sql, args = sql + " AND id % ? = 0", args + [step]
                ts, lons, lats = array("d"), array("d"), array("d")
                for t, lon, lat in db.execute(sql + " ORDER BY t", args):
                    ts.append(t); lons.append(lon); lats.append(lat)
                breaks = [r[0] for r in db.execute("SELECT t FROM (SELECT t, t - LAG(t) OVER (ORDER BY t) AS gap FROM points WHERE uid = ? AND t >= ? AND t <= ?) WHERE gap > ? ORDER BY t", (uid, t0, t1, GAP_S))]
                left = [r[0] for r in db.execute("SELECT t FROM events WHERE uid = ? AND kind = 'gone' AND t >= ? AND t <= ? ORDER BY t", (uid, t0, t1))]
                trails[uid] = (ts, lons, lats, breaks, left)
            names = self._who(db, list(trails))
            hit = {"version": version, "closed": closed, "built": time.monotonic(), "trails": trails, "names": names, "thinned": thinned, "more": more}
            self._spans[key] = hit
            while len(self._spans) > 3:
                self._spans.popitem(last=False)
        return hit

    def moment(self, t0, t1, at, uids=None):
        """One moment of a time span, as shapes for a map (GeoJSON): each device's trail from the start of the span up
        to the moment, and its place at it (its last report by then) with its name. A device not heard yet at that
        moment is not there. A place is "faded" when the device had left by then or had not reported for ten minutes.
        With them, what was said and alerted near the moment."""
        at = min(max(at, t0), t1)
        self._ready()
        span, feats, places = self._span(t0, t1, uids), [], 0
        with self._mu:
            db = self.ctx.db()
            for uid, (ts, lons, lats, breaks, left) in span["trails"].items():
                p = db.execute("SELECT t, lat, lon, alt, course, speed, battery FROM points WHERE uid = ? AND t >= ? AND t <= ? ORDER BY t DESC LIMIT 1", (uid, t0, at)).fetchone()
                if p is None:
                    continue
                name, team, _role = span["names"].get(uid, ("", "", ""))
                name, color = name or uid, color_of(team, uid)
                upto = bisect.bisect_right(ts, at)
                line = [[round(lons[i], 6), round(lats[i], 6)] for i in range(upto)]
                if not upto or ts[upto - 1] < p[0]:   # the trail ends exactly where the device is
                    line.append([round(p[2], 6), round(p[1], 6)])
                cuts, parts, a = sorted({bisect.bisect_left(ts, b, 0, upto) for b in breaks if b <= at}), [], 0
                for cut in cuts + [len(line)]:
                    if cut - a >= 2:
                        parts.append(line[a:cut])
                    a = cut
                if parts:
                    feats.append({"type": "Feature", "properties": {"kind": "trail", "uid": uid, "name": name, "color": color},
                                  "geometry": {"type": "LineString", "coordinates": parts[0]} if len(parts) == 1 else {"type": "MultiLineString", "coordinates": parts}})
                i = bisect.bisect_left(left, p[0])
                gone, age = i < len(left) and left[i] <= at, at - p[0]
                faded = gone or age > GAP_S
                lines = [x for x in ("Team %s" % team if team else "", "Left the server before this moment." if gone else "No report for more than ten minutes at this moment." if faded else "") if x]
                feats.append({"type": "Feature", "properties": {"kind": "place", "uid": uid, "name": name, "team": team, "color": GREY if faded else color, "faded": faded, "left": gone, "t": p[0], "age": round(age, 1),
                                                                "alt": p[3], "course": p[4], "speed": p[5], "battery": p[6], "lines": lines},
                              "geometry": {"type": "Point", "coordinates": [round(p[2], 6), round(p[1], 6)]}})
                places += 1
        near, _more = self.events(max(t0, at - NEAR_S), min(t1, at + NEAR_S), uids, SAID, NEAR_EVENTS)
        return {"at": at, "shapes": {"type": "FeatureCollection", "features": feats}, "near": near, "devices": places, "thinned": span["thinned"], "more": span["more"]}

    # ---- the replay an operator shows to everyone: a map layer of MeshFu's own list (ctx.overlay)
    def offer(self):
        """The layer "Shared replay" is in MeshFu's Layers only while an administrator has enabled it. MeshFu gives a
        layer of that list to everyone signed in, viewers too, so it is never offered by default."""
        want = self.conf()["share"] and granted(self.ctx, "map:draw")
        try:
            if want and not self.offered:
                self.ctx.overlay("shared", "Shared replay", "live", shapes=self.shared_shapes, color="#2563eb")
                self.offered = True
            elif not want and self.offered:
                self.offered = False
                self.ctx.overlay_remove("shared")
        except Exception as e:                        # not allowed to draw (any more): shared_shapes gives nothing then
            self.ctx.log.info("the shared replay layer: %s", e)

    def share(self, t0, t1, at, uids, by):
        if not self.conf()["share"]:
            raise RecordError("An administrator has not enabled the shared replay layer.")
        if not granted(self.ctx, "map:draw"):
            raise RecordError("This plugin is not allowed to draw on the map.")
        self.shared = {"from": t0, "to": t1, "at": min(max(at, t0), t1), "uids": uids, "by": text(by, 60), "until": time.monotonic() + SHARED_S}
        return {"by": self.shared["by"], "at": self.shared["at"]}

    def unshare(self):
        was, self.shared = self.shared, None
        return was is not None

    def _shared_now(self):
        sh = self.shared
        if sh and (time.monotonic() > sh["until"] or not self.conf()["share"] or not granted(self.ctx, "map:draw")):
            sh = self.shared = None
        return sh

    def shared_shapes(self, view=None):
        """What the layer "Shared replay" draws: the moment an operator is showing, or nothing."""
        sh = self._shared_now()
        if not sh:
            return {"type": "FeatureCollection", "features": []}
        return self.moment(sh["from"], sh["to"], sh["at"], sh["uids"])["shapes"]

    # ---- a time span for a file (export.py)
    def fits(self, t0, t1, uids=None, events=False):
        """How many points (and, for a file that holds them, events) a file of this time span would hold. Refused when
        that is more than one file may hold: nothing is ever left out of a file silently."""
        self._ready()
        args = [t0, t1]
        where = "t >= ? AND t <= ?" + (self._in("uid", uids, args) if uids else "")
        with self._mu:
            db = self.ctx.db()
            out = {"points": db.execute("SELECT COUNT(*) FROM points WHERE " + where, args).fetchone()[0],
                   "events": db.execute("SELECT COUNT(*) FROM events WHERE " + where, args).fetchone()[0] if events else 0}
        # a whole sentence for each, so that each can be translated as it stands
        for what, most, words in (("points", EXPORT_POINTS, "This time span holds %d points, more than one file may hold (%d). Choose a shorter span or fewer devices."),
                                  ("events", EXPORT_EVENTS, "This time span holds %d events, more than one file may hold (%d). Choose a shorter span or fewer devices.")):
            if out[what] > most:
                raise RecordError(words % (out[what], most))
        return out

    def tracks(self, t0, t1, uids=None):
        """Every point kept of a time span, one track for each device, broken where the device was not heard for ten
        minutes (fits() says first whether one file may hold them)."""
        self.fits(t0, t1, uids)
        args = [t0, t1]
        where = "t >= ? AND t <= ?" + (self._in("uid", uids, args) if uids else "")
        with self._mu:
            db = self.ctx.db()
            rows = db.execute("SELECT uid, t, lat, lon, alt FROM points WHERE " + where + " ORDER BY uid, t", args).fetchall()
            names = self._who(db, sorted({r[0] for r in rows}))
        out, track, last = [], None, None
        for uid, t, lat, lon, alt in rows:
            if track is None or track["uid"] != uid:
                name, team, _role = names.get(uid, ("", "", ""))
                track, last = {"uid": uid, "name": name or uid, "team": team, "color": color_of(team, uid), "segments": []}, None
                out.append(track)
            if last is None or t - last > GAP_S:
                track["segments"].append([])
            track["segments"][-1].append((t, lat, lon, alt))
            last = t
        return sorted(out, key=lambda tr: (tr["name"].lower(), tr["uid"]))

    def placed_events(self, t0, t1, uids=None):
        """The events of a time span, oldest first, each with the place it has: its own (a marker), else where its
        device was then, if a report of it within ten minutes before is kept."""
        self.fits(t0, t1, uids, events=True)
        rows, _more = self.events(t0, t1, uids, None, EXPORT_EVENTS, newest=False)
        with self._mu:
            db = self.ctx.db()
            for e in rows:
                if e["lat"] is None and e["uid"]:
                    p = db.execute("SELECT lat, lon FROM points WHERE uid = ? AND t <= ? AND t >= ? ORDER BY t DESC LIMIT 1", (e["uid"], e["t"], e["t"] - GAP_S)).fetchone()
                    if p:
                        e["lat"], e["lon"] = p[0], p[1]
        return rows

    # ---- life: rows are written every two seconds, the limits applied every minute
    def tick(self, limits=False):
        self._told = None                             # nothing a device said is held longer than this, unless it is recorded
        self.conf(True)                               # settings brought by an instance file count from here on
        self.flush()
        if limits:
            self.prune()

    async def _run(self):
        n = 0
        while True:
            await asyncio.sleep(TICK_S)
            n += 1
            try:
                await asyncio.to_thread(self.tick, n % PRUNE_EVERY == 0)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.ctx.log.exception("the TAK record could not be written")

    def start(self):
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._run())

    def stop(self):
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self.shared = self._told = None
        try:
            self.flush()
        except Exception:
            pass
