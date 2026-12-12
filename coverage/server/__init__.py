"""Coverage estimate: where each node's signal reaches, from terrain and hardware. Uses only ctx (interface version 2).
Elevation squares are fetched through ctx.fetch (one granted host, never while dark) into the plugin's own folder."""
import math

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from .coverage import Coverage, CoverageBusy, CoverageError

HIDDEN = ("adsb", "ais")                    # aircraft and ships are not mesh nodes


def setup(ctx):
    viewer = ctx.need("viewer")
    cov = Coverage(ctx.data_dir, ctx.dark, lambda url: ctx.fetch(url, timeout=120, max_bytes=40 * 1024 * 1024)[2])
    ctx.on_stop(Coverage.close_helper)           # its helper process ends with the plugin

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
            return await cov.run(float(n["lat"]), float(n["lon"]), cov.assume(n, o["preset"], o["region"]), o["range_km"], n.get("alt"))
        except CoverageBusy:
            return JSONResponse({"busy": True}, status_code=202)

    @ctx.router.get("/api/coverage/area")
    async def area(w: float, s: float, e: float, n: float, mode: str = "signal", origin: str = "", only: str = "", who=viewer):
        """One coverage picture for the stretch of map given: best signal from any node, or hops from an origin (a node
        as "radio|node", or the home base)."""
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
            return await cov.run_area(nodes, [w, s, e, n], "hops" if mode == "hops" else "signal", origin or None, reach, o["preset"], o["region"])
        except CoverageBusy:
            return JSONResponse({"busy": True}, status_code=202)
        except CoverageError as err:
            raise HTTPException(400, str(err))

    @ctx.router.get("/api/coverage/link")
    async def link(alat: float, alon: float, blat: float, blon: float, ah: float = 0, bh: float = 0, a: str = "", b: str = "", who=viewer):
        """The link planner: whether a radio link between two places should work, from the terrain between them. An end
        may be a node ("radio|node"): its hardware's typical power and gain are then used, and its height if none is given."""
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
