"""Estimated radio coverage of a node: where its signal should still be receivable, from the shape of the land and
what is known about the node's hardware. An estimate for planning, in the manner of the Meshtastic site planner;
real coverage also depends on trees, buildings, antenna placement and interference, which nothing here can see.

How it is worked out, for rays every two degrees around the node:
- land heights along each ray come from SRTM elevation files (one-arc-second, about 30 m), fetched once per
  one-degree square from the public "terrain tiles" set and kept on this machine;
- the signal starts at the node's transmit power plus antenna gain, loses strength with distance (free-space loss),
  and loses more where a ridge blocks the straight line (one knife-edge, the dominant one), on an earth curved by the
  usual 4/3 radius; a fixed allowance is taken off for fading and clutter;
- what is left is compared with what a receiver on the same modem setting can still hear.

Transmit power and antenna gain come from a table by hardware model where the model is known; otherwise typical
values are assumed. The assumptions used are returned with every estimate so the page can show them.
"""
import asyncio, base64, gzip, io, math, os, threading, time

SOURCE = "https://s3.amazonaws.com/elevation-tiles-prod/skadi/%s/%s.hgt.gz"
RE_K = 6371000.0 * 4 / 3
FADE_DB, RX_GAIN, RX_HEIGHT = 8.0, 2.0, 1.5
MAX_NODES = 30                        # nodes in one picture: more would take long and add little
# transmit power in dBm and stock antenna gain in dBi by Meshtastic hardware model (maker's figures); others get DEFAULT
HARDWARE = {
    "STATION_G2": (30, 3.0), "STATION_G1": (30, 3.0), "HELTEC_V3": (21, 2.0), "HELTEC_WSL_V3": (21, 2.0), "HELTEC_WIRELESS_TRACKER": (21, 2.0), "HELTEC_WIRELESS_PAPER": (21, 2.0),
    "HELTEC_V2_1": (20, 2.0), "HELTEC_V2_0": (20, 2.0), "TBEAM": (22, 2.0), "T_BEAM": (22, 2.0), "TBEAM_V0P7": (20, 2.0), "LILYGO_TBEAM_S3_CORE": (22, 2.0), "T_ECHO": (22, 2.0), "T_DECK": (22, 2.0),
    "TLORA_V2_1_1P6": (20, 2.0), "TLORA_T3_S3": (22, 2.0), "RAK4631": (22, 2.0), "RAK11200": (22, 2.0), "RAK11310": (22, 2.0), "TRACKER_T1000_E": (22, 1.0), "SENSECAP_INDICATOR": (22, 2.0),
    "NANO_G1": (22, 2.5), "NANO_G1_EXPLORER": (22, 2.5), "NANO_G2_ULTRA": (22, 2.5), "LORA_TYPE": (20, 2.0), "PORTDUINO": (22, 2.0), "XIAO_NRF52_KIT": (22, 2.0),
}
DEFAULT = (22, 2.0)
# what a receiver can still hear, in dBm, by modem preset (Semtech figures for the spreading factor and bandwidth each uses)
SENSITIVITY = {"ShortTurbo": -117, "ShortFast": -121, "ShortSlow": -124, "MediumFast": -126, "MediumSlow": -129, "LongFast": -131, "LongModerate": -134, "LongSlow": -137, "VeryLongSlow": -137}
MHZ = {"US": 915, "EU_868": 868, "EU_433": 433, "ANZ": 917, "CN": 480, "JP": 921, "KR": 921, "TW": 923, "RU": 868, "IN": 866, "NZ_865": 865, "TH": 922, "UA_868": 868, "UA_433": 433, "MY_433": 433,
       "MY_919": 919, "SG_923": 921, "LORA_24": 2440, "BR_902": 905, "PH_915": 916}
ROUTER_ROLES = ("ROUTER", "REPEATER", "ROUTER_LATE", "ROUTER_CLIENT")


class CoverageError(Exception):
    pass


class CoverageBusy(CoverageError):
    pass


_in_helper = {}


def _helper(folder, dark, method, a, k):
    """Runs in the helper process, which keeps its own store of land heights and of nodes already worked out."""
    try:
        os.nice(10)                                # give way to everything else on the machine
    except OSError:
        pass
    c = _in_helper.get(folder)
    if c is None:
        c = _in_helper[folder] = Coverage(folder)          # no fetch here: the helper only reads squares already stored
    c.is_dark = lambda: dark
    out = getattr(c, method)(*a, **k)
    if isinstance(out, dict):
        out["missing"] = sorted(c.missing)                 # squares to fetch (by the plugin, through ctx.fetch), then ask again
    if c.missing:
        c._done.clear()                                    # nodes worked out without those squares are worked out again once they arrive
    c.missing.clear()
    return out


def tile_name(lat, lon):
    la, lo = math.floor(lat), math.floor(lon)
    return "%s%02d" % ("N" if la >= 0 else "S", abs(la)), "%s%02d%s%03d" % ("N" if la >= 0 else "S", abs(la), "E" if lo >= 0 else "W", abs(lo))


def knife_edge_db(v):
    """Extra loss over one sharp ridge (ITU-R P.526), for the usual measure v of how far the ridge sticks into the path."""
    import numpy as np
    return np.where(v > -0.78, 6.9 + 20 * np.log10(np.sqrt((v - 0.1) ** 2 + 1) + v - 0.1), 0.0)


class Coverage:
    def __init__(self, folder, is_dark=lambda: False, fetch=None):
        """folder: where the height squares are kept (the plugin's own folder). fetch(url) -> bytes, or None for no
        downloading (squares not stored are then listed in self.missing)."""
        self.dir, self.is_dark, self.fetch = folder, is_dark, fetch
        self._tiles, self._done, self._lock = {}, {}, threading.Lock()
        self.missing = set()

    # ---- land heights
    def _tile(self, lat, lon):
        """The heights of one one-degree square, or None when there are none (sea, or not fetched while dark or offline)."""
        import numpy as np
        folder, name = tile_name(lat, lon)
        if name in self._tiles:
            return self._tiles[name]
        path = os.path.join(self.dir, name + ".hgt")
        if not os.path.isfile(path) and not os.path.isfile(path + ".none"):
            if self.fetch is None or self.is_dark():
                self.missing.add((folder, name))
                return None
            self.download(folder, name)
        if not os.path.isfile(path):
            self._tiles[name] = None
            return None
        raw = np.fromfile(path, dtype=">i2")
        side = int(round(math.sqrt(raw.size)))
        grid = raw.reshape(side, side).astype(np.float32)
        grid[grid < -1000] = 0                                   # gaps in the data
        if len(self._tiles) > 8:
            self._tiles.pop(next(iter(self._tiles)))
        self._tiles[name] = grid
        return grid

    def heights(self, lat, lon):
        """Land heights in meters for arrays of positions; (heights, whether any real data was found)."""
        import numpy as np
        out, found = np.zeros(lat.shape, dtype=np.float32), False
        la, lo = np.floor(lat).astype(int), np.floor(lon).astype(int)
        for a, o in set(zip(la.ravel().tolist(), lo.ravel().tolist())):
            grid = self._tile(a + 0.5, o + 0.5)
            if grid is None:
                continue
            found = True
            m = (la == a) & (lo == o)
            n = grid.shape[0] - 1
            row = np.clip(np.rint((a + 1 - lat[m]) * n).astype(int), 0, n)
            col = np.clip(np.rint((lon[m] - o) * n).astype(int), 0, n)
            out[m] = grid[row, col]
        return out, found

    # ---- one node
    @staticmethod
    def assume(node, preset="LongFast", region="US"):
        hw = str(node.get("hw") or "").upper().replace("-", "_").replace(" ", "_")
        power, gain = HARDWARE.get(hw, DEFAULT)
        role = str(node.get("role") or "").upper()
        return {"hw": node.get("hw") or "unknown", "known_hw": hw in HARDWARE, "power_dbm": power, "gain_dbi": gain, "height_m": 10.0 if role in ROUTER_ROLES else 2.0,
                "preset": preset if preset in SENSITIVITY else "LongFast", "sensitivity_dbm": SENSITIVITY.get(preset, SENSITIVITY["LongFast"]), "mhz": MHZ.get(region, 915),
                "fade_db": FADE_DB, "receiver_height_m": RX_HEIGHT, "receiver_gain_dbi": RX_GAIN}

    def field(self, lat, lon, a, range_km=30.0, alt=None):
        """The signal left over ("margin", in dB above what a receiver needs) around one transmitter, on rays every degree.
        Kept after it is worked out, so a node is only computed once until it moves."""
        import numpy as np
        key = (round(lat, 4), round(lon, 4), a["power_dbm"], a["gain_dbi"], a["height_m"], a["preset"], a["mhz"], range_km, None if alt is None else round(alt))
        if key in self._done:
            return self._done[key]
        with self._lock:
            reach = max(2.0, min(float(range_km), 80.0)) * 1000
            rays, step = 360, max(60.0, reach / 320)
            d = np.arange(step, reach + step, step, dtype=np.float32)                       # meters along a ray
            th = np.deg2rad(np.arange(rays, dtype=np.float32) * (360.0 / rays))[:, None]    # compass bearing of each ray
            la = lat + (d[None, :] * np.cos(th)) / 111320.0
            lo = lon + (d[None, :] * np.sin(th)) / (111320.0 * max(0.2, math.cos(math.radians(lat))))
            land, found = self.heights(la, lo)
            here, _ = self.heights(np.array([lat]), np.array([lon]))
            ground = float(here[0])
            above = a["height_m"]
            if alt is not None and found and alt - ground > above:                          # a node that reports its altitude well above the land (a tower, a hilltop mast)
                above = min(float(alt - ground), 120.0)
            z0 = ground + above
            drop = (d ** 2) / (2 * RE_K)                                                    # how far the curved earth falls away from the node's level
            z = land - drop[None, :]
            slope_land = (z - z0) / d[None, :]
            horizon = np.maximum.accumulate(slope_land, axis=1)                              # the steepest thing seen so far along the ray
            before = np.concatenate([np.full((rays, 1), -np.inf, dtype=np.float32), horizon[:, :-1]], axis=1)
            idx = np.arange(d.size)[None, :].repeat(rays, 0)
            edge = np.maximum.accumulate(np.where(slope_land >= horizon, idx, 0), axis=1)    # where that steepest thing is
            edge = np.concatenate([np.zeros((rays, 1), dtype=int), edge[:, :-1]], axis=1)
            slope_rx = (z + RX_HEIGHT - z0) / d[None, :]
            d1 = d[edge]
            d2 = np.maximum(d[None, :] - d1, 1.0)
            wave = 299.792458 / a["mhz"]
            h = (before - slope_rx) * d1                                                     # how far the ridge rises above the straight line
            v = np.where(np.isfinite(h), h * np.sqrt(2 * (d1 + d2) / (wave * d1 * d2)), -5.0)
            fspl = 20 * np.log10(d[None, :] / 1000.0) + 20 * math.log10(a["mhz"]) + 32.44
            margin = (a["power_dbm"] + a["gain_dbi"] + RX_GAIN - fspl - knife_edge_db(v) - FADE_DB - a["sensitivity_dbm"]).astype(np.float32)
            # neighboring rays are averaged a little, so that one ray clipping a rock does not draw a spoke
            margin = (np.roll(margin, 1, 0) + 2 * margin + np.roll(margin, -1, 0)) / 4
            out = {"lat": lat, "lon": lon, "margin": margin, "step": step, "reach": reach, "rays": rays, "terrain": bool(found), "ground_m": round(ground), "height_used_m": round(above, 1), "assume": a}
            if len(self._done) > 80:
                self._done.pop(next(iter(self._done)))
            self._done[key] = out
            return out

    @staticmethod
    def sample(f, lat, lon):
        """The margin of field `f` at arrays of positions (far below zero outside its reach)."""
        import numpy as np
        north = (lat - f["lat"]) * 111320.0
        east = (lon - f["lon"]) * 111320.0 * max(0.2, math.cos(math.radians(f["lat"])))
        r = np.hypot(east, north)
        ray = np.rint(np.rad2deg(np.arctan2(east, north)) / (360.0 / f["rays"])).astype(int) % f["rays"]
        st = np.clip(np.rint(r / f["step"]).astype(int) - 1, 0, f["margin"].shape[1] - 1)
        m = f["margin"][ray, st]
        return np.where(r > f["reach"], -60.0, m)

    @staticmethod
    def _blur(x, passes=3):
        """A soft blur (three passes of a small box), which is what turns hard-edged sectors into a cloud."""
        import numpy as np
        for _ in range(passes):
            x = (np.roll(x, 1, 0) + x + np.roll(x, -1, 0)) / 3
            x = (np.roll(x, 1, 1) + x + np.roll(x, -1, 1)) / 3
        return x

    def area(self, nodes, bounds, mode="signal", origin=None, range_km=30.0, preset="LongFast", region="US", width=420):
        """One picture for a stretch of map: the best signal any of the nodes gives at each place ("signal"), or how many
        hops from `origin` each place is ("hops"). nodes: [{id, lat, lon, alt, hw, role}]; bounds: [west, south, east, north]."""
        import numpy as np
        from PIL import Image
        w, s, e, n = [float(b) for b in bounds]
        if not (w < e and s < n) or e - w > 8 or n - s > 8:
            raise CoverageError("Zoom in to estimate coverage (the area shown is too large).")
        aspect = (n - s) * 110540.0 / max(1.0, (e - w) * 111320.0 * max(0.2, math.cos(math.radians((s + n) / 2))))
        height = int(max(80, min(640, round(width * aspect))))
        lon, lat = np.meshgrid(w + (np.arange(width, dtype=np.float32) + 0.5) / width * (e - w), n - (np.arange(height, dtype=np.float32) + 0.5) / height * (n - s))
        fields, unknown, flat = [], 0, 0
        for nd in nodes[:MAX_NODES]:
            a = self.assume(nd, preset, region)
            f = self.field(float(nd["lat"]), float(nd["lon"]), a, range_km, nd.get("alt"))
            fields.append((nd, f))
            unknown += 0 if a["known_hw"] else 1
            flat += 0 if f["terrain"] else 1
        rgba = np.zeros((height, width, 4), dtype=np.uint8)
        legend, hops_of = [], {}
        if fields and mode == "hops":
            # hop 1 is what the origin reaches; a node standing in hop-k cover (and able to reach back) relays, and what it adds is hop k+1
            start = [i for i, (nd, _f) in enumerate(fields) if origin and nd.get("id") == origin] or ([] if origin else [0])
            if not start:                               # never counted from another node under the origin's name
                raise CoverageError("Hops cannot be counted from that node: it is not among the nodes used.")
            hop_no = {start[0]: 0}
            frontier, level = start, 0
            pts_lat = np.array([nd["lat"] for nd, _ in fields], dtype=np.float32)
            pts_lon = np.array([nd["lon"] for nd, _ in fields], dtype=np.float32)
            while frontier and level < 6:
                nxt = []
                for i in frontier:
                    hear = self.sample(fields[i][1], pts_lat, pts_lon)
                    for j in range(len(fields)):
                        if j not in hop_no and hear[j] >= 0 and float(self.sample(fields[j][1], pts_lat[i:i + 1], pts_lon[i:i + 1])[0]) >= 0:
                            hop_no[j] = level + 1
                            nxt.append(j)
                frontier, level = nxt, level + 1
            hop = np.full((height, width), 99.0, dtype=np.float32)
            for i, k in hop_no.items():
                m = self._blur(self.sample(fields[i][1], lat, lon))
                hop = np.where((m >= 0) & (k + 1 < hop), k + 1, hop)
            colors = [(22, 163, 74), (132, 204, 22), (250, 204, 21), (249, 115, 22), (220, 38, 38), (147, 51, 234), (71, 85, 105)]
            for k in range(1, 8):
                rgba[hop == k] = (*colors[k - 1], 135)
            legend = [{"label": "%d hop%s" % (k, "" if k == 1 else "s"), "color": "#%02x%02x%02x" % colors[k - 1]} for k in range(1, int(min(7, max(hop_no.values()) + 1)) + 1)]
            hops_of = {fields[i][0].get("id"): k for i, k in hop_no.items()}
        elif fields:
            best = np.full((height, width), -60.0, dtype=np.float32)
            for _nd, f in fields:
                best = np.maximum(best, self.sample(f, lat, lon))
            best = self._blur(best)
            # the cloud: weak signal cool and faint, strong signal warm and solid
            stops = np.array([0, 8, 16, 26, 40], dtype=np.float32)
            reds, greens, blues = np.array([59, 34, 132, 250, 239]), np.array([76, 197, 204, 204, 68]), np.array([201, 94, 22, 21, 68])
            t = np.clip(best, 0, 40)
            rgba[..., 0], rgba[..., 1], rgba[..., 2] = np.interp(t, stops, reds), np.interp(t, stops, greens), np.interp(t, stops, blues)
            rgba[..., 3] = (np.clip((best + 3) / 6, 0, 1) * 150).astype(np.uint8)            # fades out over a few dB around the edge of reception
            legend = [{"label": "edge", "color": "#3b4cc9"}, {"label": "fair", "color": "#22c55e"}, {"label": "good", "color": "#84cc16"}, {"label": "strong", "color": "#facc15"}, {"label": "very strong", "color": "#ef4444"}]
        img = Image.fromarray(rgba, "RGBA")
        png = io.BytesIO()
        img.save(png, "PNG", optimize=True)
        return {"image": "data:image/png;base64," + base64.b64encode(png.getvalue()).decode(), "corners": [[w, n], [e, n], [e, s], [w, s]], "nodes": len(fields), "unknown_hw": unknown,
                "no_terrain": flat, "mode": mode, "legend": legend, "hops": hops_of, "t": time.time(),
                "origin": fields[start[0]][0].get("id") if fields and mode == "hops" else None}

    def estimate(self, lat, lon, a, range_km=30.0, alt=None, size=320):
        """One node on its own: its cloud, its corners, and what was assumed."""
        import numpy as np
        f = self.field(lat, lon, a, range_km, alt)
        dy, dx = f["reach"] / 110540.0, f["reach"] / (111320.0 * max(0.2, math.cos(math.radians(lat))))
        self._done[("solo", lat, lon)] = f
        pic = self.area([], [lon - dx, lat - dy, lon + dx, lat + dy])                         # sets up the grid; the field is laid in below
        import numpy as _np
        from PIL import Image
        w, s, e, n = lon - dx, lat - dy, lon + dx, lat + dy
        glon, glat = _np.meshgrid(w + (_np.arange(size, dtype=_np.float32) + 0.5) / size * (e - w), n - (_np.arange(size, dtype=_np.float32) + 0.5) / size * (n - s))
        best = self._blur(self.sample(f, glat, glon))
        rgba = _np.zeros((size, size, 4), dtype=_np.uint8)
        stops = _np.array([0, 8, 16, 26, 40], dtype=_np.float32)
        t = _np.clip(best, 0, 40)
        rgba[..., 0], rgba[..., 1], rgba[..., 2] = _np.interp(t, stops, [59, 34, 132, 250, 239]), _np.interp(t, stops, [76, 197, 204, 204, 68]), _np.interp(t, stops, [201, 94, 22, 21, 68])
        rgba[..., 3] = (_np.clip((best + 3) / 6, 0, 1) * 150).astype(_np.uint8)
        png = io.BytesIO()
        Image.fromarray(rgba, "RGBA").save(png, "PNG", optimize=True)
        margin = f["margin"]
        self._done.pop(("solo", lat, lon), None)
        covered = float((margin >= 0).mean())
        cols = np.where((margin >= 0).any(axis=0))[0]
        far = float((cols.max() + 1) * f["step"]) if cols.size else 0.0
        return {"image": "data:image/png;base64," + base64.b64encode(png.getvalue()).decode(), "corners": pic["corners"], "terrain": f["terrain"], "ground_m": f["ground_m"],
                "height_used_m": f["height_used_m"], "range_km": f["reach"] / 1000, "covered_share": round(covered, 3), "farthest_km": round(far / 1000, 1), "assume": a, "t": time.time()}

    def download(self, folder, name):
        """Fetch one square of heights (through the plugin's checked fetch). Open sea has no file: remembered as such."""
        path = os.path.join(self.dir, name + ".hgt")
        os.makedirs(self.dir, exist_ok=True)
        try:
            data = gzip.decompress(self.fetch(SOURCE % (folder, name)))
            with open(path + ".new", "wb") as fh:
                fh.write(data)
            os.replace(path + ".new", path)
        except Exception as e:
            if " 403" in str(e) or " 404" in str(e) or "Not Found" in str(e) or "Forbidden" in str(e):
                open(path + ".none", "w").close()
            else:
                import logging
                logging.getLogger("meshfu.plugin.coverage").warning("elevation square %s not fetched: %s", name, e)

    # ---- one link between two places (the link planner)
    def link(self, a, b, mhz=915, sensitivity=-131, fade_db=FADE_DB):
        """The radio path from a to b ({lat, lon, height_m, power_dbm, gain_dbi}): the land between them, the earth's
        bulge (radius 4/3 of the earth's, for normal refraction), the straight line between the antennas and the first
        Fresnel zone around it (radius sqrt(wavelength * d1 * d2 / d)), the worst obstruction and its loss as one
        knife-edge (ITU-R P.526), free-space loss, and what is left over for the receiver. A guide for placing
        repeaters: trees, buildings and the antennas themselves are not known."""
        import numpy as np
        lat1, lon1, lat2, lon2 = float(a["lat"]), float(a["lon"]), float(b["lat"]), float(b["lon"])
        p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
        D = 2 * 6371000 * math.asin(math.sqrt(math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2))
        if D < 10:
            raise CoverageError("The two ends are in the same place.")
        if D > 300000:
            raise CoverageError("The two ends are more than 300 km apart.")
        n = int(min(800, max(64, D / 30)))
        f = np.linspace(0.0, 1.0, n + 1, dtype=np.float64)
        lat, lon = lat1 + (lat2 - lat1) * f, lon1 + (lon2 - lon1) * f
        land, found = self.heights(lat.astype(np.float32), lon.astype(np.float32))
        land = land.astype(np.float64)
        d1 = f * D
        d2 = D - d1
        bulge = d1 * d2 / (2 * RE_K)
        za, zb = land[0] + float(a.get("height_m") or 2), land[-1] + float(b.get("height_m") or 2)
        los = za + (zb - za) * f
        wave = 299.792458 / float(mhz)
        fres = np.sqrt(np.maximum(wave * d1 * d2 / D, 0.0))
        ground = land + bulge
        clear = los - ground
        inner = slice(1, n)                                     # the ends stand on their own ground
        ratio = np.where(fres[inner] > 0, clear[inner] / np.maximum(fres[inner], 1e-6), 9.0)
        w = int(np.argmin(ratio)) + 1
        worst = float(ratio[w - 1])
        h = -clear[w]                                           # how far the worst point rises above the line
        v = h * math.sqrt(2 * D / (wave * d1[w] * d2[w])) if d1[w] > 0 and d2[w] > 0 else -5.0
        diffraction = float(knife_edge_db(np.array(v)))
        fspl = 20 * math.log10(D / 1000.0) + 20 * math.log10(float(mhz)) + 32.44
        eirp = float(a.get("power_dbm") or 22) + float(a.get("gain_dbi") or 2)
        margin = eirp + float(b.get("gain_dbi") or 2) - fspl - diffraction - fade_db - sensitivity
        raise_m = float(np.max(0.6 * fres[inner] - clear[inner]))
        if worst >= 0.6 and margin >= 10:
            verdict = "good"
        elif margin >= 0:
            verdict = "maybe"
        else:
            verdict = "unlikely"
        step = max(1, math.ceil(n / 200))                       # at most about 200 points go to the page
        keep = list(range(0, n + 1, step)) + ([n] if n % step else [])
        r1 = lambda x: [round(float(x[i]), 1) for i in keep]
        return {"distance_m": round(D), "terrain": bool(found), "mhz": mhz, "verdict": verdict, "margin_db": round(margin, 1), "fspl_db": round(fspl, 1),
                "diffraction_db": round(diffraction, 1), "fade_db": fade_db, "sensitivity_dbm": sensitivity, "eirp_dbm": round(eirp, 1),
                "worst": {"at_m": round(float(d1[w])), "share": round(worst, 2), "lat": round(float(lat[w]), 5), "lon": round(float(lon[w]), 5),
                          "blocked": bool(clear[w] < 0), "above_line_m": round(float(h), 1)},
                "raise_m": round(max(0.0, raise_m), 1), "ends": {"a_ground_m": round(float(land[0])), "b_ground_m": round(float(land[-1]))},
                "profile": {"d": r1(d1), "ground": r1(ground), "line": r1(los), "fresnel": r1(fres)}}

    # The sums are heavy, so they are done in one helper process of their own: the server stays quick for everything
    # else, only one estimate is worked on at a time, and a request that arrives meanwhile is told to come back.
    # The helper is a program started fresh (server/helper.py), never a copy of this process: a copy would hold
    # MeshFu's network port, its database and the lock on its data folder, and keep them after MeshFu stopped.
    _proc, _busy = None, False

    @staticmethod
    def _put(p, obj):
        import pickle, struct
        data = pickle.dumps(obj)
        p.stdin.write(struct.pack(">I", len(data)) + data)
        p.stdin.flush()

    @staticmethod
    def _get(p):
        import pickle, struct
        head = p.stdout.read(4)
        if len(head) < 4:
            raise EOFError("the helper stopped")
        (n,) = struct.unpack(">I", head)
        body = p.stdout.read(n)
        if len(body) < n:
            raise EOFError("the helper stopped")
        return pickle.loads(body)

    @classmethod
    def close_helper(cls):
        """End the helper process (the plugin stopping, or the helper no longer answering). A new one starts when needed."""
        p, cls._proc = cls._proc, None
        if p is None:
            return
        for f in (p.stdin, p.stdout):
            try:
                f.close()                        # its input closed: it ends by itself
            except OSError:
                pass
        try:
            p.wait(3)
        except Exception:
            p.kill()
            p.wait(3)

    @classmethod
    def _ask(cls, job):
        """One job to the helper, started at first use (on a worker thread: this waits for the answer)."""
        import pickle, subprocess, sys
        for last in (False, True):
            p = cls._proc
            try:
                if p is None or p.poll() is not None:
                    p = cls._proc = subprocess.Popen([sys.executable, "-I", os.path.join(os.path.dirname(os.path.abspath(__file__)), "helper.py")],
                                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, close_fds=True)
                    cls._put(p, [s for s in sys.path if isinstance(s, str)])
                cls._put(p, job)
                res = cls._get(p)
                break
            except (OSError, EOFError):
                cls.close_helper()
                if last:
                    raise CoverageError("The estimate could not be worked out: its helper stopped. Try again.")
        if res[0] == "ok":
            return res[1]
        if res[0] == "error":
            raise {"CoverageBusy": CoverageBusy}.get(res[1], CoverageError)(res[2])
        try:
            err = pickle.loads(res[1]) if isinstance(res[1], bytes) else RuntimeError(res[1])
        except Exception:
            err = RuntimeError("The estimate could not be worked out.")
        raise err if isinstance(err, BaseException) else RuntimeError(str(err))

    HELPER_IDLE = 5 * 60         # the helper keeps the heights it has read, for the next estimate; with none asked for this long it ends
    _used, _timer = 0.0, None

    async def _in_helper(self, method, a, k):
        if Coverage._busy:
            raise CoverageBusy("An estimate is already being worked out.")
        Coverage._busy = True
        try:
            return await asyncio.get_running_loop().run_in_executor(None, Coverage._ask, (self.dir, bool(self.is_dark()), method, a, k))
        finally:
            Coverage._busy = False
            Coverage._rest_later()

    @classmethod
    def _rest_later(cls):
        """The helper held about 100 MB for as long as MeshFu ran after one estimate (measured). It ends when no
        estimate has been asked for in a while; the next one starts a new helper."""
        cls._used = time.monotonic()
        loop = asyncio.get_running_loop()
        if cls._timer is not None:
            cls._timer.cancel()
        cls._timer = loop.call_later(cls.HELPER_IDLE + 1, cls._rest, loop)

    @classmethod
    def _rest(cls, loop):
        cls._timer = None
        if cls._busy or time.monotonic() - cls._used < cls.HELPER_IDLE:
            return
        loop.run_in_executor(None, cls.close_helper)

    async def _fetched(self, method, a, k):
        out = await self._in_helper(method, a, k)
        if out.get("missing") and self.fetch is not None and not self.is_dark():
            for folder, name in out["missing"][:16]:
                await asyncio.to_thread(self.download, folder, name)
            out = await self._in_helper(method, a, k)
        out.pop("missing", None)
        return out

    async def run(self, *a, **k):
        return await self._fetched("estimate", a, k)

    async def run_area(self, *a, **k):
        return await self._fetched("area", a, k)

    async def run_link(self, *a, **k):
        return await self._fetched("link", a, k)

    def stored(self):
        files = [f for f in os.listdir(self.dir)] if os.path.isdir(self.dir) else []
        return {"squares": sum(1 for f in files if f.endswith(".hgt")), "bytes": sum(os.path.getsize(os.path.join(self.dir, f)) for f in files)}
