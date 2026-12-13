"""Coverage to TAK: the Coverage estimate plugin's pictures on the maps of the TAK devices connected to this server.
Uses only ctx (interface version 2).

The Coverage estimate plugin works out where each mesh node's signal should reach, from the terrain, and draws it on
MeshFu's own map. People in the field carry TAK apps; this plugin gives them the same picture, so that someone walking
can see where the mesh should and should not hear them.

Where the estimates come from   The Coverage plugin offers the estimates it last worked out for the map to plugins
             that name it (its services "results" and "result"). This plugin reads them; it never asks for one to be
             worked out, so it causes no computing and no fetching. Only signal estimates are used, not hop counts.
An overlay   On an operator's request one estimate becomes a KMZ file (areas by signal level and a legend in plain
             words: server/overlay.py says why areas and not the picture), packed as a TAK data package and kept for
             the TAK devices with ctx.tak_file: their app lists it among the server's data packages. The same files
             can be downloaded from the page. A file is taken back with ctx.tak_file_drop.
An outline   As an option, the edge of the covered area of chosen nodes is put on the devices' maps as a shape
             (ctx.tak_put with a geometry), from an estimate of that node alone that shows its whole reach. It is made
             again when Coverage has an estimate worked out from other figures (the node moved, its hardware or the
             options changed), put again every few minutes, and removed when the node is gone, has moved since the
             estimate, or is no longer chosen.
Privacy      A coverage picture shows where its nodes stand. Nothing is made from an estimate unless this plugin may
             read the exact position of every node in it (positions:read, exact, for the node's radio).

Both parts start disabled; nothing is shared or shown while MeshFu is dark. Nothing is fetched from anywhere and
nothing is sent over a radio.
"""
import asyncio, base64, binascii, hashlib, json, math, os, re, threading, time

from fastapi import Body, HTTPException, Response

from . import overlay as O

DEFAULTS = {"files": False,                       # operators may make overlay files and share them with the TAK devices
            "outlines": False,                    # the chosen nodes' outlines are shown on the TAK maps
            "nodes": [],                          # the nodes chosen for outlines: "<radio id>|<node id>"
            "refresh_min": 10}                    # how often every outline is put again
REFRESH = (1, 60, "Outlines are refreshed every 1 to 60 minutes.")
MOST_SHARED = 20                                  # overlay files kept for the TAK devices at once
MOST_OUTLINES = 30                                # nodes chosen for outlines
MOST_RESULTS, MOST_IN_ONE = 50, 30                # estimates read from Coverage, and nodes in one of them (Coverage's own limit)
MOST_NODES, MOST_RADIOS, MOST_CHOICES = 5000, 50, 300      # nodes and radios looked at, and nodes offered to choose from
MOVED_M = 30                                      # a node farther than this from where its estimate was worked out has moved
RADIO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
HASH = re.compile(r"^[0-9a-f]{64}$")
# positions made coarser: Meshtastic's grid, the same as MeshFu's own (bits kept -> about how many meters)
GRID = [(32, 0), (19, 45), (18, 91), (17, 182), (16, 364), (15, 729), (14, 1458), (13, 2916), (12, 5832), (11, 11664), (10, 23328)]
NOT_EXACT = "This plugin is not allowed to read the exact position of a node in this estimate, so no overlay is made from it."
GONE = "A node in this estimate is no longer in MeshFu's node list."


class CoverError(Exception):
    def __init__(self, words, status=400):
        super().__init__(words)
        self.status = status


def grants(ctx):
    """The plugin's grants as text, read from ctx.granted() alone (asking never raises, and no refusal is logged)."""
    try:
        return [str(g) for g in ctx.granted()]
    except Exception:
        return []


def granted(have, want):
    return any(g.split("?", 1)[0].partition("@")[0] == want for g in have)


def precision_bits(text):
    """How many bits of a position a permission's precision keeps: exact 32, none 0, a size in m or km the next coarser step."""
    t = str(text or "exact").strip().lower()
    if t == "exact":
        return 32
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(m|km)", t)
    if not m:
        return 0
    meters = float(m.group(1)) * (1000 if m.group(2) == "km" else 1)
    return next((bits for bits, size in GRID[1:] if size >= meters), GRID[-1][0])


EVERY_EXACT = "This plugin is not allowed to read the exact position of every node, so the Coverage estimate plugin does not share its estimates with it."


def exact_everywhere(have):
    """Whether this plugin may read every node's exact position, on every radio: what MeshFu requires before the
    Coverage estimate plugin's services answer it (an estimate shows where its nodes stand)."""
    rows = [g for g in have if str(g).partition("?")[0].partition("@")[0] == "positions:read"]
    return position_bits(have, "") >= 32 and all("precision=" not in str(g) or "precision=exact" in str(g) for g in rows)


def position_bits(have, radio):
    """The bits of a node's position this plugin is given on one radio, from its grants (the narrowest one that covers
    the radio counts, as in MeshFu): 32 exact, 0 none."""
    best, best_len = None, -2
    for g in have:
        head, _, query = str(g).partition("?")
        area, _, target = head.partition("@")
        if area != "positions:read":
            continue
        if target in ("", "all"):
            n = -1
        elif radio in [t.strip() for t in target.split(",")]:
            n = len(target)
        else:
            continue
        if n > best_len:
            best, best_len = query, n
    if best is None:
        return 0
    params = dict(p.partition("=")[::2] for p in best.split("&") if p)
    return precision_bits(params.get("precision", "exact"))


def within_m(bits):
    """About how far off a position kept to that many bits may be, in meters (0 when exact)."""
    return 0 if bits >= 32 or bits <= 0 else int(round(23_600_000 / 2 ** bits))


def node_key(text):
    """A node as the settings name it, "<radio id>|<node id>", or None when it is not one."""
    if not isinstance(text, str) or len(text) > 170 or any(ord(ch) < 32 for ch in text):
        return None
    radio, bar, node = text.partition("|")
    return text if bar and RADIO.match(radio) and 0 < len(node) <= 100 else None


def meters(lat1, lon1, lat2, lon2):
    return math.hypot((lat1 - lat2) * 110540.0, (lon1 - lon2) * 111320.0 * max(0.2, math.cos(math.radians((lat1 + lat2) / 2))))


def reach_box(lat, lon, km):
    """The square a node's estimate reaches to, as the Coverage plugin lays it out: [west, south, east, north]."""
    dy, dx = km / 110.54, km / (111.32 * max(0.2, math.cos(math.radians(lat))))
    return [lon - dx, lat - dy, lon + dx, lat + dy]


def holds(bounds, box):
    """Whether a stretch of map holds a box (to within a hundredth of the box, for rounding)."""
    slack_x, slack_y = (box[2] - box[0]) / 100, (box[3] - box[1]) / 100
    return bounds[0] <= box[0] + slack_x and bounds[1] <= box[1] + slack_y and bounds[2] >= box[2] - slack_x and bounds[3] >= box[3] - slack_y


def stale_after(refresh_min):
    """An outline's stale time in seconds: a little longer than the refresh, so it never lapses between two."""
    every = int(refresh_min) * 60
    return every + max(60, every // 2)


def thing_id(key):
    """An outline's id from its node: always the same, and only letters and digits whatever the node is called."""
    return "o" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def _num(v, lo, hi):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and lo <= v <= hi


def listed_row(r):
    """One estimate as the Coverage plugin's service lists it, checked: only what is used, or None when it is not one."""
    try:
        b = r["bounds"]
        ok = (isinstance(r["id"], str) and 0 < len(r["id"]) <= 200 and r["mode"] in ("signal", "hops") and _num(r["t"], 0, 1e11) and _num(r["range_km"], 0.1, 1000)
              and isinstance(b, list) and len(b) == 4 and _num(b[0], -180, 180) and _num(b[2], -180, 180) and _num(b[1], -90, 90) and _num(b[3], -90, 90) and b[0] < b[2] and b[1] < b[3]
              and isinstance(r["nodes"], list) and 0 < len(r["nodes"]) <= MOST_IN_ONE and isinstance(r.get("inputs", ""), str))
        if not ok:
            return None
        ids = [n if isinstance(n, str) else n["id"] for n in r["nodes"]]
        if any(not isinstance(i, str) or not i or len(i) > 170 for i in ids):
            return None
        return {"id": r["id"], "kind": "node" if r.get("kind") == "node" else "area", "mode": r["mode"], "t": float(r["t"]), "range_km": float(r["range_km"]),
                "bounds": [float(v) for v in b], "nodes": ids, "inputs": r.get("inputs", "")[:64]}
    except (KeyError, TypeError, IndexError):
        return None


def full_row(r):
    """One estimate in full as the service gives it, checked: listed_row's values with the nodes' figures, the settings,
    the legend, the edge's opacity and the picture's bytes. Raises CoverError when it is not one."""
    row = listed_row(r) if isinstance(r, dict) else None
    try:
        if row is None:
            raise ValueError
        nodes = []
        for n in r["nodes"]:
            if not (_num(n["lat"], -90, 90) and _num(n["lon"], -180, 180) and _num(n["power_dbm"], -30, 80) and _num(n["gain_dbi"], -30, 60) and _num(n["height_m"], 0, 10000)):
                raise ValueError
            nodes.append({"id": n["id"], "lat": float(n["lat"]), "lon": float(n["lon"]), "power_dbm": n["power_dbm"], "gain_dbi": n["gain_dbi"], "height_m": n["height_m"], "known_hw": bool(n.get("known_hw"))})
        s = r["settings"]
        if not (_num(s["receiver_height_m"], 0, 1000) and _num(s["receiver_gain_dbi"], -30, 60) and _num(s["mhz"], 1, 100000) and isinstance(s["preset"], str)):
            raise ValueError
        legend = [{"label": str(e["label"])[:40], "color": str(e["color"])[:9]} for e in r["legend"][:12]]
        text = r["picture"]
        if not isinstance(text, str) or len(text) > O.MOST_PICTURE * 4 // 3 + 8:
            raise ValueError
        picture = base64.b64decode(text, validate=True)
        row.update(nodes=nodes, legend=legend, picture=picture, edge_alpha=int(r.get("edge_alpha") or 1), no_terrain=int(r.get("no_terrain") or 0),
                   settings={"receiver_height_m": s["receiver_height_m"], "receiver_gain_dbi": s["receiver_gain_dbi"], "mhz": s["mhz"], "preset": s["preset"][:30]})
        return row
    except (KeyError, TypeError, IndexError, ValueError, binascii.Error):
        raise CoverError("The estimate from the Coverage estimate plugin is not in a form this plugin reads.", 502)


class Cover:
    def __init__(self, ctx):
        self.ctx = ctx
        self.shown = {}                              # outline id -> {"node", "name", "at"}: what is on the TAK maps now
        self.states = {}                             # node -> what the last refresh found for its outline
        self.notes, self.at, self.due = [], 0.0, 0.0  # what the last refresh said (whole sentences), when it was, when the next is due
        self.tick, self.loop, self._task, self.running = 5.0, None, None, False
        self._mu = threading.RLock()                 # one refresh, one share, or one change of settings, at a time
        self._db_mu = threading.RLock()              # the one database connection is used from routes' threads and the refresh
        with self._db_mu:
            db = ctx.db()
            db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS shared (hash TEXT PRIMARY KEY, slot TEXT, name TEXT, title TEXT, size INTEGER, t REAL, result_t REAL, nodes INTEGER, areas INTEGER, who TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS outlines (node TEXT PRIMARY KEY, ring TEXT, inputs TEXT, lat REAL, lon REAL, t REAL, made REAL, color TEXT, remarks TEXT, cut INTEGER)")

    def _all(self, sql, args=()):
        with self._db_mu:
            return [dict(r) for r in self.ctx.db().execute(sql, args).fetchall()]

    def _run(self, sql, args=()):
        with self._db_mu:
            self.ctx.db().execute(sql, args)

    # ---- settings
    def conf(self):
        rows = self._all("SELECT value FROM kv WHERE key='conf'")
        try:
            saved = json.loads(rows[0]["value"]) if rows else {}
        except ValueError:
            saved = {}
        out = json.loads(json.dumps(DEFAULTS))
        if isinstance(saved, dict):
            out.update({k: v for k, v in saved.items() if k in DEFAULTS and type(v) is type(DEFAULTS[k])})
        return out

    def _save(self, c):
        self._run("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))

    def set_conf(self, body):
        """Change settings: only what the request names; everything it sends is checked first, and nothing is saved
        when any of it is refused. The outlines follow at once."""
        with self._mu:
            c = self.conf()
            unknown = sorted(str(k) for k in body if k not in DEFAULTS)
            if unknown:
                raise CoverError("Unknown setting: %s." % ", ".join(k[:40] for k in unknown[:5]))
            for k, why in (("files", "Overlay files must be true or false."), ("outlines", "Outlines must be true or false.")):
                if k in body:
                    if not isinstance(body[k], bool):
                        raise CoverError(why)
                    c[k] = body[k]
            if "nodes" in body:
                nodes = body["nodes"]
                if not isinstance(nodes, list) or len(nodes) > MOST_OUTLINES or any(node_key(n) is None for n in nodes):
                    raise CoverError("Select nodes from the list (%d at most)." % MOST_OUTLINES)
                c["nodes"] = list(dict.fromkeys(nodes))
            if "refresh_min" in body:
                v = body["refresh_min"]
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or int(v) != v or not REFRESH[0] <= v <= REFRESH[1]:
                    raise CoverError(REFRESH[2])
                c["refresh_min"] = int(v)
            self._save(c)
            for row in self._all("SELECT node FROM outlines"):       # an outline kept for a node no longer chosen is forgotten
                if row["node"] not in c["nodes"]:
                    self._run("DELETE FROM outlines WHERE node=?", (row["node"],))
            self.refresh()
            return c

    # ---- reading (changes nothing)
    def coverage_on(self):
        try:
            return bool(self.ctx.has("coverage"))
        except Exception:
            return False

    def nodes(self, have):
        """{"<radio>|<node>": the node as MeshFu gives it to this plugin}. With exact positions granted for some radios
        only, MeshFu gives them radio by radio: those radios' nodes are read again, each radio on its own."""
        rows = self.ctx.nodes()[:MOST_NODES]
        out = {"%s|%s" % (n["radio_id"], n["node_id"]): n for n in rows}
        if position_bits(have, "") < 32:
            for rid in sorted({n["radio_id"] for n in rows if n.get("radio_id")})[:MOST_RADIOS]:
                if position_bits(have, rid) >= 32:
                    out.update({"%s|%s" % (rid, n["node_id"]): n for n in self.ctx.nodes(rid)[:MOST_NODES]})
        return out

    @staticmethod
    def name_of(node, key):
        return O.clean(node.get("nickname") or node.get("long_name") or node.get("short_name") or node.get("node_id") or key, 60) or "Unnamed"

    def who(self, have, nodes, key):
        """One node of an estimate, as this plugin may use it: ("ok", {id, name, radio, lat, lon, approximate}), or
        ("gone", None) when MeshFu no longer lists it, or ("not_allowed", {id, name, radio}) when this plugin is not
        given its exact position."""
        node = nodes.get(key)
        if node is None:
            return "gone", None
        mine = {"id": key, "name": self.name_of(node, key), "radio": node.get("radio_id") or ""}
        lat, lon = node.get("lat"), node.get("lon")
        if position_bits(have, mine["radio"]) < 32 or not _num(lat, -90, 90) or not _num(lon, -180, 180):
            return "not_allowed", mine
        p = node.get("precision")
        mine.update(lat=float(lat), lon=float(lon), approximate=within_m(int(p)) if isinstance(p, (int, float)) and 0 < p < 32 else 0)
        return "ok", mine

    def listed(self):
        """The signal estimates the Coverage plugin has now, newest first (its service "results"), checked."""
        rows = self.ctx.use("coverage.results")
        out = [listed_row(r) for r in (rows if isinstance(rows, list) else [])[:MOST_RESULTS]]
        return sorted((r for r in out if r and r["mode"] == "signal"), key=lambda r: -r["t"])

    @staticmethod
    def slot(row):
        """What an estimate is of, as one name: the same for every estimate of one node alone, so that a newer overlay
        of the same thing replaces the earlier one."""
        first = row["nodes"][0]                      # an id as Coverage lists them, or the node in full
        return "one:" + (first if isinstance(first, str) else first["id"]) if len(row["nodes"]) == 1 else "all:" + row["id"]

    def shared(self):
        return self._all("SELECT * FROM shared ORDER BY t DESC")

    def survey(self, c, have, nodes):
        """The estimates as the page lists them, each with whether an overlay can be made from it."""
        shared = {r["slot"]: r for r in self.shared()}
        out = []
        for r in self.listed():
            found = [self.who(have, nodes, key) for key in r["nodes"]]
            state = "gone" if any(s == "gone" for s, _ in found) else "not_allowed" if any(s != "ok" for s, _ in found) else "ready"
            names = [m["name"] for _, m in found if m]
            one = len(r["nodes"]) == 1
            whole = None
            if one and found[0][0] == "ok":
                whole = holds(r["bounds"], reach_box(found[0][1]["lat"], found[0][1]["lon"], r["range_km"]))
            mid = (r["bounds"][1] + r["bounds"][3]) / 2
            was = shared.get(self.slot(r))
            out.append({"id": r["id"], "title": (names[0] if names else "1 node") if one else "%d nodes" % len(r["nodes"]), "nodes": len(r["nodes"]), "names": names[:MOST_IN_ONE],
                        "t": r["t"], "range_km": r["range_km"], "whole": whole, "state": state,
                        "km": [round(meters(mid, r["bounds"][0], mid, r["bounds"][2]) / 1000, 1), round(meters(r["bounds"][1], 0, r["bounds"][3], 0) / 1000, 1)],
                        "shared": "" if not was else "current" if abs(was["result_t"] - r["t"]) < 0.001 else "earlier"})
        return out

    # ---- making (on an operator's request only)
    def make(self, rid):
        """Everything made from one estimate (overlay.build), after the checks: overlay files enabled, Coverage on, the
        estimate still there and a signal estimate, and the exact position of every node in it granted to this plugin."""
        if not isinstance(rid, str) or not 0 < len(rid) <= 200:
            raise CoverError("Name the estimate to use.")
        if not self.conf()["files"]:
            raise CoverError("Overlay files are disabled.", 409)
        if not self.coverage_on():
            raise CoverError("The Coverage estimate plugin is disabled or not installed.", 409)
        have, named = grants(self.ctx), []
        if not exact_everywhere(have):
            raise CoverError(EVERY_EXACT, 403)
        nodes = self.nodes(have)
        # first from the list, which names the nodes but says nothing of where they stand: an estimate with a node whose
        # exact position this plugin is not given is refused before its positions are even asked for
        row = got = None
        try:
            rows = self.ctx.use("coverage.results")
            row = next((r for r in (listed_row(x) for x in (rows if isinstance(rows, list) else [])[:MOST_RESULTS]) if r and r["id"] == rid), None)
            if row is not None and row["mode"] == "signal" and all(self.who(have, nodes, key)[0] == "ok" for key in row["nodes"]):
                got = self.ctx.use("coverage.result", id=rid)
        except Exception as e:
            raise CoverError("The estimate could not be read from the Coverage estimate plugin: %s" % (str(e)[:160] or e.__class__.__name__), 502)
        if row is None:
            raise CoverError("The Coverage estimate plugin no longer has that estimate. Show it on the map again, then come back.", 404)
        if row["mode"] != "signal":
            raise CoverError("Only signal estimates are made into overlays.")
        for key in row["nodes"]:
            state = self.who(have, nodes, key)[0]
            if state != "ok":
                raise CoverError(GONE if state == "gone" else NOT_EXACT, 403)
        if got is None:
            raise CoverError("The Coverage estimate plugin no longer has that estimate. Show it on the map again, then come back.", 404)
        full = full_row(got)
        if full["mode"] != "signal":
            raise CoverError("Only signal estimates are made into overlays.")
        for n in full["nodes"]:                      # and again from the estimate itself, which may have been replaced meanwhile
            state, mine = self.who(have, nodes, n["id"])
            if state != "ok":
                raise CoverError(GONE if state == "gone" else NOT_EXACT, 403)
            named.append(dict(n, name=mine["name"], approximate=mine["approximate"]))
        whole = len(named) == 1 and holds(full["bounds"], reach_box(named[0]["lat"], named[0]["lon"], full["range_km"]))
        try:
            made = O.build(full, named, full["picture"], "meshfu-tak-coverage-" + hashlib.sha256(self.slot(full).encode("utf-8")).hexdigest()[:16], whole)
        except O.OverlayError as e:
            raise CoverError(str(e), 422)
        made.update(slot=self.slot(full), title=O.title_of(named), result_t=full["t"], count=len(named))
        return made

    def share(self, rid, who=""):
        """Make the overlay of one estimate and keep it for the TAK devices. A newer overlay of the same thing replaces
        the earlier one. Returns its row."""
        with self._mu:
            if self.ctx.dark():
                raise CoverError("MeshFu is dark: nothing is shared with TAK devices.", 409)
            made = self.make(rid)
            rows = self.shared()
            earlier = next((r for r in rows if r["slot"] == made["slot"]), None)
            if earlier is None and len(rows) >= MOST_SHARED:
                raise CoverError("%d overlays are shared already, which is the most. Stop sharing one first." % MOST_SHARED, 409)
            path = os.path.join(self.ctx.data_dir, "share.zip")
            try:
                with open(path, "wb") as fh:
                    fh.write(made["package"])
                kept = self.ctx.tak_file(path, name=made["file"], public=True)
            except CoverError:
                raise
            except Exception as e:
                raise CoverError("The overlay could not be kept for the TAK devices: %s" % (str(e)[:160] or e.__class__.__name__), 500)
            finally:
                try:
                    os.remove(path)                  # MeshFu keeps its own copy
                except OSError:
                    pass
            if earlier is not None and earlier["hash"] != kept["hash"]:
                try:
                    self.ctx.tak_file_drop(earlier["hash"])
                except Exception as e:
                    self.ctx.log.warning("an earlier overlay could not be taken back: %s", e)
                self._run("DELETE FROM shared WHERE hash=?", (earlier["hash"],))
            row = (kept["hash"], made["slot"], kept["name"], made["title"], int(kept["size"]), time.time(), made["result_t"], made["count"], made["polygons"], str(who or "")[:60])
            self._run("INSERT OR REPLACE INTO shared (hash, slot, name, title, size, t, result_t, nodes, areas, who) VALUES (?,?,?,?,?,?,?,?,?,?)", row)
            return {"hash": kept["hash"], "name": kept["name"], "size": int(kept["size"]), "title": made["title"], "areas": made["polygons"]}

    def unshare(self, digest):
        """Take one overlay back: it leaves the server's list. A device that already downloaded it keeps its copy."""
        with self._mu:
            digest = str(digest or "").lower()
            rows = [r for r in self.shared() if r["hash"] == digest] if HASH.match(digest) else []
            if not rows:
                raise CoverError("That overlay is not one this plugin shared.", 404)
            try:
                self.ctx.tak_file_drop(digest)       # False when MeshFu no longer had it: it is off the list either way
            except Exception as e:
                raise CoverError("Sharing the overlay could not be stopped: %s" % (str(e)[:160] or e.__class__.__name__), 500)
            self._run("DELETE FROM shared WHERE hash=?", (digest,))
            return rows[0]

    # ---- outlines
    def _stored(self, key):
        rows = self._all("SELECT * FROM outlines WHERE node=?", (key,))
        return rows[0] if rows else None

    def _trace(self, key, cand, mine):
        """A node's outline from an estimate of that node alone: read, checked, traced and kept. Returns the kept row,
        or a word for why there is none (moved: the estimate is of where the node was; nothing: it shows no coverage)."""
        full = full_row(self.ctx.use("coverage.result", id=cand["id"]))
        if full["mode"] != "signal" or [n["id"] for n in full["nodes"]] != [key]:
            return None                              # another estimate took its place meanwhile: at the next refresh
        n = full["nodes"][0]
        if meters(n["lat"], n["lon"], mine["lat"], mine["lon"]) > MOVED_M:
            return "moved"
        found = O.outline_of(full, full["picture"], n)
        if not found:
            return "nothing"
        cut = bool(found["cut"])
        remarks = O.outline_remarks(full, dict(n, name=mine["name"]), cut)
        self._run("INSERT OR REPLACE INTO outlines (node, ring, inputs, lat, lon, t, made, color, remarks, cut) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (key, json.dumps(found["ring"]), full["inputs"], n["lat"], n["lon"], full["t"], time.time(), full["legend"][0]["color"] if full["legend"] else "#3b4cc9", remarks, int(cut)))
        return self._stored(key)

    def refresh(self, now=None):
        """Put every chosen node's outline again, make those anew whose estimate was worked out from other figures, and
        take away those that no longer hold. Returns how many are on the TAK maps."""
        with self._mu:
            now, c = now or time.time(), self.conf()
            self.due = time.time() + c["refresh_min"] * 60
            dark = bool(self.ctx.dark())
            cover = bool(c["outlines"] and c["nodes"]) and self.coverage_on()
            want, states, notes = {}, {}, []
            if cover and not dark and not exact_everywhere(grants(self.ctx)):
                notes.append(EVERY_EXACT)
                cover = False                        # what was shown goes below, as when Coverage is disabled
            if cover and not dark:
                try:
                    have = grants(self.ctx)
                    nodes, listed = self.nodes(have), self.listed()
                except Exception as e:               # nothing could be read: what is shown stays until its stale time, and the next refresh tries again
                    self.notes, self.at = ["The nodes or the estimates could not be read: %s" % (str(e)[:120] or e.__class__.__name__)], now
                    return len(self.shown)
                gone = []
                for key in c["nodes"]:
                    state, mine = self.who(have, nodes, key)
                    if state == "gone":
                        gone.append(key)             # removed with its node
                        continue
                    if state != "ok":
                        states[key] = {"state": state}
                        continue
                    alone = [r for r in listed if r["nodes"] == [key]]
                    whole = [r for r in alone if holds(r["bounds"], reach_box(mine["lat"], mine["lon"], r["range_km"]))]
                    stored, word = self._stored(key), ""
                    if whole and (stored is None or stored["inputs"] != whole[0]["inputs"]):
                        try:
                            got = self._trace(key, whole[0], mine)
                        except Exception as e:
                            got = None
                            notes.append("The outline of %s could not be made: %s" % (mine["name"], str(e)[:120] or e.__class__.__name__))
                        if isinstance(got, dict):
                            stored = got
                        elif got:
                            word = got
                    if stored is not None and meters(stored["lat"], stored["lon"], mine["lat"], mine["lon"]) > MOVED_M:
                        self._run("DELETE FROM outlines WHERE node=?", (key,))
                        stored, word = None, "moved"
                    if stored is None:
                        states[key] = {"state": word or ("partial" if alone else "no_estimate")}
                        continue
                    want[thing_id(key)] = (key, mine, stored)
                if gone:
                    c["nodes"] = [k for k in c["nodes"] if k not in gone]
                    self._save(c)
                    for key in gone:
                        self._run("DELETE FROM outlines WHERE node=?", (key,))
                    self.ctx.audit("coverage to TAK: %d outline(s) removed with their nodes" % len(gone))
            for tid in [t for t in self.shown if t not in want]:
                try:
                    self.ctx.tak_drop(tid)
                except Exception as e:               # it ends by itself at its stale time
                    self.ctx.log.warning("an outline could not be taken away: %s", e)
                self.shown.pop(tid, None)
            stale, failed = stale_after(c["refresh_min"]), ""
            for tid, (key, mine, stored) in want.items():
                try:
                    ring = [[float(x), float(y)] for x, y in json.loads(stored["ring"])]
                    self.ctx.tak_put(tid, name=("Coverage: " + mine["name"])[:60], geometry={"type": "Polygon", "coordinates": [ring + [ring[0]]]},
                                     color=stored["color"], remarks=stored["remarks"], stale=stale)
                    self.shown[tid] = {"node": key, "name": mine["name"], "at": now}
                    states[key] = {"state": "shown", "t": stored["t"], "points": len(ring), "cut": bool(stored["cut"]), "sent": now}
                except Exception as e:
                    failed = str(e)[:160] or e.__class__.__name__
                    states[key] = {"state": "failed"}
            if failed:
                notes.append("Some outlines could not be shown: %s" % failed)
            self.states, self.at, self.notes = states, now, notes
            return len(self.shown)

    # ---- what the page shows
    def view(self, role="viewer"):
        with self._mu:
            c = self.conf()
            cover, dark, have = self.coverage_on(), bool(self.ctx.dark()), grants(self.ctx)
            try:
                nodes = self.nodes(have)
            except Exception:
                nodes = {}
            radios = {n.get("radio_id") or "" for n in nodes.values()}
            allowed = position_bits(have, "") >= 32 or any(position_bits(have, r) >= 32 for r in radios)
            notes = []
            results = []
            if c["files"] and cover and not exact_everywhere(have):
                notes.append(EVERY_EXACT)            # MeshFu would refuse the list: said once, in words, and nothing is asked
            elif c["files"] and cover:               # with overlay files disabled, the estimates are not even read
                try:
                    results = self.survey(c, have, nodes)
                except Exception as e:
                    notes.append("The estimates could not be read from the Coverage estimate plugin: %s" % (str(e)[:120] or e.__class__.__name__))
            outlines = []
            for key in c["nodes"]:
                node = nodes.get(key)
                st = dict(self.states.get(key) or {})
                state = "off" if not c["outlines"] else "no_coverage" if not cover else "dark" if dark else st.get("state") or "pending"
                outlines.append({"id": key, "name": self.name_of(node, key) if node else key.partition("|")[2], "radio": key.partition("|")[0], "state": state,
                                 "t": st.get("t") if state == "shown" else None, "points": st.get("points") if state == "shown" else None, "cut": bool(st.get("cut")) if state == "shown" else False})
            choices = []
            if role == "admin":                      # the nodes an outline can be asked for: those whose exact position this plugin is given
                for key, n in nodes.items():
                    if key not in c["nodes"] and _num(n.get("lat"), -90, 90) and _num(n.get("lon"), -180, 180) and position_bits(have, n.get("radio_id") or "") >= 32:
                        choices.append({"id": key, "name": self.name_of(n, key), "radio": n.get("radio_id") or ""})
                choices = sorted(choices, key=lambda x: (x["name"].lower(), x["id"]))[:MOST_CHOICES]
            shared = [{k: r[k] for k in ("hash", "name", "title", "size", "t", "result_t", "nodes", "areas", "who")} for r in self.shared()]
            return {"conf": c, "coverage": cover, "dark": dark, "positions": allowed, "results": results, "shared": shared, "outlines": outlines, "choices": choices,
                    "notes": list(dict.fromkeys(notes + self.notes)), "at": self.at, "stale_s": stale_after(c["refresh_min"]),
                    "limits": {"shared": MOST_SHARED, "outlines": MOST_OUTLINES, "areas": O.MOST_POLYGONS}}

    # ---- life (started by MeshFu when the plugin is on and MeshFu is not dark; stopped when it is disabled or MeshFu stops)
    def start(self):
        self.running, self.due = True, 0.0
        if self._task:
            self._task.cancel()
        self._task = asyncio.get_running_loop().create_task(self._run_loop())

    async def _run_loop(self):
        while self.running:
            if time.time() >= self.due or (self.shown and self.ctx.dark()):      # when due; and at once when MeshFu goes dark
                try:
                    await asyncio.to_thread(self.refresh)
                except Exception:
                    self.due = time.time() + 60
                    self.ctx.log.exception("the coverage outlines could not be refreshed")
            await asyncio.sleep(self.tick)

    def stop(self):
        self.running = False
        if self._task:
            self._task.cancel()
            self._task = None
        got = self._mu.acquire(timeout=1.0)          # not in the middle of a refresh, and never waiting long for one
        try:
            if self.shown and granted(grants(self.ctx), "tak:write"):  # disabled: MeshFu takes its shapes away itself; stopping: the devices are told now
                for tid in list(self.shown):
                    try:
                        self.ctx.tak_drop(tid)
                    except Exception:
                        pass
            self.shown.clear()
            self.states = {}
        finally:
            if got:
                self._mu.release()


def setup(ctx):
    viewer, operator, admin = ctx.need("viewer"), ctx.need("operator"), ctx.need("admin")
    cover = Cover(ctx)
    ctx.cover = cover                                # for tests

    def started():
        cover.loop = asyncio.get_running_loop()
        cover.start()
    ctx.on_start(started)
    ctx.on_stop(cover.stop)

    def role(who):
        return (who or {}).get("role") or "viewer"

    def refused(e):
        return HTTPException(e.status, str(e))

    @ctx.router.get("/api/tak-coverage")
    def view(who=viewer):
        """The settings, whether the Coverage estimate plugin is there, its signal estimates with whether an overlay
        can be made from each, the overlays shared with the TAK devices, and the chosen nodes' outlines."""
        return cover.view(role(who))

    @ctx.router.put("/api/tak-coverage")
    def change(body: dict = Body(...), who=admin):
        """Change settings: {files, outlines, nodes (["<radio>|<node>"]), refresh_min}. What is left out stays."""
        try:
            cover.set_conf(body)
        except CoverError as e:
            raise refused(e)
        ctx.audit("coverage to TAK: settings changed (%s)" % ", ".join(sorted(str(k) for k in body)[:12]), (who or {}).get("name"))
        return cover.view("admin")

    @ctx.router.post("/api/tak-coverage/share")
    def share(body: dict = Body(...), who=operator):
        """Make the overlay of one estimate ({id}) and keep it for the TAK devices, in their app's list of the server's
        data packages."""
        try:
            out = cover.share(body.get("id"), (who or {}).get("name"))
        except CoverError as e:
            raise refused(e)
        ctx.audit("coverage to TAK: overlay shared with the TAK devices (%s, %d bytes)" % (out["name"], out["size"]), (who or {}).get("name"))
        return dict(cover.view(role(who)), done=out)

    @ctx.router.delete("/api/tak-coverage/shared/{digest}")
    def unshare(digest: str, who=operator):
        """Take one shared overlay back."""
        try:
            row = cover.unshare(digest)
        except CoverError as e:
            raise refused(e)
        ctx.audit("coverage to TAK: overlay taken back (%s)" % row["name"], (who or {}).get("name"))
        return cover.view(role(who))

    @ctx.router.get("/api/tak-coverage/preview")
    def preview(id: str, who=operator):
        """What the overlay of one estimate would hold: its areas (in the picture's own pixels), its legend, its size."""
        try:
            made = cover.make(id)
        except CoverError as e:
            raise refused(e)
        return dict(O.preview(made), name=made["name"], lines=made["lines"], areas_count=made["polygons"], points=made["points"],
                    package_bytes=len(made["package"]), kmz_bytes=len(made["kmz"]), file=made["file"], kmz_name=made["kmz_name"])

    @ctx.router.get("/api/tak-coverage/download")
    def download(id: str, kind: str = "package", who=operator):
        """The overlay of one estimate as a file for the person asking: the TAK data package (kind=package) or the KMZ
        alone (kind=kmz)."""
        if kind not in ("package", "kmz"):
            raise HTTPException(400, "Choose the data package or the KMZ file to download.")
        try:
            made = cover.make(id)
        except CoverError as e:
            raise refused(e)
        name, data, media = (made["file"], made["package"], "application/zip") if kind == "package" else (made["kmz_name"], made["kmz"], "application/vnd.google-earth.kmz")
        return Response(data, media_type=media, headers={"Content-Disposition": 'attachment; filename="%s"' % name})

    @ctx.router.post("/api/tak-coverage/refresh")
    def refresh(who=operator):
        """Put every outline again now, from the newest estimates."""
        cover.refresh()
        return cover.view(role(who))
