"""Coverage estimate: where each node's signal reaches, from terrain and hardware. Uses only ctx (interface version 2).
Elevation squares are fetched through ctx.fetch (one granted host, never while dark) into the plugin's own folder."""
import hashlib, json, math, os, threading
from collections import OrderedDict

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from .coverage import Coverage, CoverageBusy, CoverageError, MAX_NODES


def _places(*pairs):
    """Refuse a latitude or longitude that is not on the Earth (or not a number), before any sum is done with it."""
    for lat, lon in pairs:
        if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
            raise HTTPException(400, "A place is outside -90 to 90 latitude, -180 to 180 longitude.")


def _height(h):
    if not (math.isfinite(h) and 0 <= h <= 5000):
        raise HTTPException(400, "A height above the ground is 0 to 5000 m.")

HIDDEN = ("adsb", "ais")                    # aircraft and ships are not mesh nodes

# ---- what other plugins may read (ctx.offer): the estimates last worked out, as the routes answered them
KEPT_MOST = 12                              # estimates kept: the newest of each kind (all nodes, one node alone, hops from one origin)
# the colors a signal picture is painted with, weakest first (the same list Coverage.area answers with; one node's
# own estimate is painted with them too but comes without the list)
SIGNAL_LEGEND = [{"label": "edge", "color": "#3b4cc9"}, {"label": "fair", "color": "#22c55e"}, {"label": "good", "color": "#84cc16"},
                 {"label": "strong", "color": "#facc15"}, {"label": "very strong", "color": "#ef4444"}]
# in a picture, a place counts as covered from this opacity (0 to 255) up: a signal picture fades from 150 to nothing
# over the few dB around the edge of reception, and is at 75 where the signal is just enough; a hops picture is 135 or nothing
EDGE_ALPHA = {"signal": 75, "hops": 1}


class Kept:
    """The estimates the routes last answered with, kept in memory for other plugins: nothing is worked out for them,
    nothing is fetched for them and nothing is written to disk. One is kept for each kind of question (all nodes by
    signal, one node alone, hops from one origin), the newest replacing the one before; KEPT_MOST in all."""

    def __init__(self):
        self.rows, self._mu = OrderedDict(), threading.Lock()

    def keep(self, out, kind, nodes, opts, mode="signal", only=""):
        """Remember what a route is about to answer (kind: "node" for one node's own estimate, "area" for a stretch of
        map; nodes: those it was worked out for). The answer itself is returned as it is, whatever happens here."""
        try:
            if not isinstance(out, dict) or not out.get("image") or not nodes or not out.get("nodes", 1):
                return out
            (west, north), (east, _n), (_e, south), _w = out["corners"]
            common = Coverage.assume({}, opts["preset"], opts["region"])
            used = []
            for q in nodes[:MAX_NODES]:
                a = Coverage.assume(q, opts["preset"], opts["region"])
                used.append({"id": str(q["id"]), "lat": float(q["lat"]), "lon": float(q["lon"]), "hw": a["hw"], "known_hw": a["known_hw"],
                             "power_dbm": a["power_dbm"], "gain_dbi": a["gain_dbi"], "height_m": a["height_m"]})
            if kind == "node":
                used[0]["height_m"] = out.get("height_used_m", used[0]["height_m"])      # the height really used (a node reporting its altitude well above the land)
            origin = out.get("origin") or ""
            rid = "node:" + used[0]["id"] if kind == "node" else "hops:" + origin if mode == "hops" else "signal:" + only if only else "signal"
            # what the estimate was worked out from, without the stretch of map asked for: the same nodes in the same
            # places with the same figures give the same value, so a reader can tell a new estimate from the old one again
            inputs = hashlib.sha256(json.dumps([mode, origin, opts["range_km"], common["preset"], common["mhz"],
                                                [[n["id"], round(n["lat"], 5), round(n["lon"], 5), n["power_dbm"], n["gain_dbi"], n["height_m"]] for n in used]]).encode()).hexdigest()[:16]
            row = {"id": rid, "kind": kind, "mode": mode, "only": only or "", "origin": origin, "t": float(out.get("t") or 0), "bounds": [float(west), float(south), float(east), float(north)],
                   "range_km": float(opts["range_km"]), "preset": common["preset"], "region": opts["region"], "nodes": used, "inputs": inputs,
                   "settings": {k: common[k] for k in ("preset", "sensitivity_dbm", "mhz", "fade_db", "receiver_height_m", "receiver_gain_dbi")},
                   "image": out["image"], "legend": list(out.get("legend") or SIGNAL_LEGEND), "unknown_hw": sum(1 for n in used if not n["known_hw"]),
                   "no_terrain": int(out["no_terrain"]) if "no_terrain" in out else 0 if out.get("terrain") else 1}
            with self._mu:
                self.rows.pop(rid, None)
                self.rows[rid] = row
                while len(self.rows) > KEPT_MOST:
                    self.rows.popitem(last=False)
        except Exception:
            pass
        return out

    def results(self):
        """The estimates kept, newest first, without their pictures and without where their nodes are: {id, kind (area
        or node), mode (signal or hops), only, origin, t, bounds [west, south, east, north], range_km, preset, region,
        nodes (their ids, "radio|node"; "home" is this server's own position), inputs}."""
        with self._mu:
            rows = list(self.rows.values())
        return [dict({k: r[k] for k in ("id", "kind", "mode", "only", "origin", "t", "bounds", "range_km", "preset", "region", "inputs")}, nodes=[n["id"] for n in r["nodes"]])
                for r in sorted(rows, key=lambda r: -r["t"])]

    def result(self, id=""):
        """One kept estimate in full, or None: what results() lists for it, with its nodes as {id, lat, lon, hw, known_hw,
        power_dbm, gain_dbi, height_m}, its settings (the receiver assumed), its picture (a PNG, base64; north up, its
        edges on the bounds), the legend ([{label, color}], weakest first), edge_alpha (a place in the picture counts as
        covered from this opacity up), and how many of its nodes have unknown hardware (unknown_hw) or no elevation data
        (no_terrain). The picture shows where its nodes stand."""
        with self._mu:
            r = self.rows.get(str(id))
        if r is None:
            return None
        out = {k: v for k, v in r.items() if k != "image"}
        out.update(nodes=[dict(n) for n in r["nodes"]], settings=dict(r["settings"]), legend=[dict(e) for e in r["legend"]],
                   picture=r["image"].partition("base64,")[2], edge_alpha=EDGE_ALPHA.get(r["mode"], 1))
        return out


def setup(ctx):
    viewer = ctx.need("viewer")
    cov = Coverage(ctx.data_dir, ctx.dark, lambda url: ctx.fetch(url, timeout=120, max_bytes=40 * 1024 * 1024)[2])
    ctx.on_stop(Coverage.close_helper)           # its helper process ends with the plugin
    kept = Kept()
    # for plugins that list this one under "uses" or "depends" (Coverage to TAK). Both give away where nodes stand (a
    # picture shows it, and the middle of one node's estimate is that node), so MeshFu lets only a caller that may read
    # exact positions itself use them
    exact = "positions:read@all?precision=exact"
    ctx.offer("results", kept.results, needs=exact)
    ctx.offer("result", kept.result, needs=exact)

    def square(name=""):
        """One one-degree square of heights this plugin keeps (fetched once from the public Terrain Tiles set), as
        base64 of its .hgt file, or None when it has not got it: for Elevation and maps for TAK, which then fetches
        nothing for it. Public elevation, so no permission is asked of the caller."""
        import base64 as _b64, re as _re
        if not _re.fullmatch(r"[NS]\d{2}[EW]\d{3}", str(name)):
            return None
        path = os.path.join(ctx.data_dir, str(name) + ".hgt")
        try:
            if not os.path.isfile(path) or os.path.getsize(path) > 3601 * 3601 * 2:
                return None
            with open(path, "rb") as fh:
                return _b64.b64encode(fh.read()).decode()
        except OSError:
            return None
    ctx.offer("square", square)

    def opts():
        o = ctx.options()
        return {"range_km": float(o.get("range_km") or 30), "preset": o.get("preset") or "LongFast", "region": o.get("region") or "US"}

    def all_nodes():
        hidden = {r["id"] for r in ctx.radios() if r.get("protocol") in HIDDEN}
        return [n for n in ctx.nodes() if n["radio_id"] not in hidden]

    @ctx.router.get("/api/coverage/{radio_id}/{node_id}")
    async def one(radio_id: str, node_id: str, who=viewer):
        """Where one node's signal reaches."""
        n = next((x for x in ctx.nodes(radio_id) if x["node_id"] == node_id), None)
        if not n:
            raise HTTPException(404, "Node not found.")
        if n.get("lat") is None or n.get("lon") is None:
            raise HTTPException(400, "This node has no position.")
        o = opts()
        try:
            return kept.keep(await cov.run(float(n["lat"]), float(n["lon"]), cov.assume(n, o["preset"], o["region"]), o["range_km"], n.get("alt")),
                             "node", [dict(n, id="%s|%s" % (radio_id, node_id))], o)
        except CoverageBusy:
            return JSONResponse({"busy": True}, status_code=202)

    @ctx.router.get("/api/coverage/area")
    async def area(w: float, s: float, e: float, n: float, mode: str = "signal", origin: str = "", only: str = "", who=viewer):
        """One coverage picture for the stretch of map given: best signal from any node, or hops from an origin (a node
        as "radio|node", or the home base)."""
        _places((s, w), (n, e))
        o = opts()
        reach = o["range_km"]
        pad_lat, pad_lon = reach / 110.54, reach / (111.32 * max(0.2, math.cos(math.radians((s + n) / 2))))
        nodes, start = [], None
        for x in all_nodes():
            lat, lon = x.get("lat"), x.get("lon")
            if lat is None or lon is None:
                continue
            key = "%s|%s" % (x["radio_id"], x["node_id"])
            if only and key != only:
                continue
            q = {"id": key, "lat": float(lat), "lon": float(lon), "alt": x.get("alt"), "hw": x.get("hw"), "role": x.get("role"),
                 "rank": (2 if x.get("team") else 0) + (1 if x.get("owned") else 0), "heard": x.get("last_heard") or 0}
            if mode == "hops" and origin and key == origin:
                start = q                           # the origin is kept wherever it is, never dropped from the nodes used
            elif s - pad_lat <= lat <= n + pad_lat and w - pad_lon <= lon <= e + pad_lon:
                nodes.append(q)
        mid = ((s + n) / 2, (w + e) / 2)
        nodes.sort(key=lambda q: (-q["rank"], (q["lat"] - mid[0]) ** 2 + (q["lon"] - mid[1]) ** 2))     # team and own nodes first, then nearest the middle
        if mode == "hops" and origin:
            if start is None:
                raise HTTPException(400, "Hops cannot be counted from that node: it has no position.")
            nodes.insert(0, start)
        if mode == "hops":
            fix = ctx.location()
            if not origin and fix:               # hops counted from the home base, which transmits like a typical node
                nodes.insert(0, {"id": "home", "lat": fix["lat"], "lon": fix["lon"], "alt": None, "hw": None, "role": None})
                origin = "home"
            elif not origin and nodes:
                origin = nodes[0]["id"]
        try:
            return kept.keep(await cov.run_area(nodes, [w, s, e, n], "hops" if mode == "hops" else "signal", origin or None, reach, o["preset"], o["region"]),
                             "area", nodes, o, "hops" if mode == "hops" else "signal", only)
        except CoverageBusy:
            return JSONResponse({"busy": True}, status_code=202)
        except CoverageError as err:
            raise HTTPException(400, str(err))

    @ctx.router.get("/api/coverage/link")
    async def link(alat: float, alon: float, blat: float, blon: float, ah: float = 0, bh: float = 0, a: str = "", b: str = "", who=viewer):
        """The link planner: whether a radio link between two places should work, from the terrain between them. An end
        may be a node ("radio|node"): its hardware's typical power and gain are then used, and its height if none is given."""
        _places((alat, alon), (blat, blon))
        _height(ah)
        _height(bh)
        o = opts()

        def end(lat, lon, height, key):
            node = None
            if key and "|" in key:
                rid, _, nid = key.partition("|")
                node = next((x for x in ctx.nodes(rid) if x["node_id"] == nid), None)
            s = cov.assume(node or {}, o["preset"], o["region"])
            return {"lat": lat, "lon": lon, "height_m": max(0.5, min(300.0, height)) if height else s["height_m"], "power_dbm": s["power_dbm"], "gain_dbi": s["gain_dbi"],
                    "node": bool(node), "known_hw": s["known_hw"]}
        ea, eb = end(alat, alon, ah, a), end(blat, blon, bh, b)
        s = cov.assume({}, o["preset"], o["region"])
        try:
            out = await cov.run_link(ea, eb, s["mhz"], s["sensitivity_dbm"])
        except CoverageBusy:
            return JSONResponse({"busy": True}, status_code=202)
        except CoverageError as err:
            raise HTTPException(400, str(err))
        out.update(a=ea, b=eb, preset=s["preset"], region=o["region"])
        return out

    @ctx.router.get("/api/coverage")
    def status(who=viewer):
        return dict(cov.stored(), options=ctx.options())
