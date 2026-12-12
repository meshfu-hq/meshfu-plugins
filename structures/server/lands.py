"""Public lands: the outlines of protected and public lands from USGS's Protected Areas Database (PAD-US), one PMTiles
file per state made by the place builder (tools/places/build_places.py --padus) and brought here from a file or the
MeshFu project's place files. The map layer draws each area whole, coloured by public access (open, restricted,
closed, unknown), with its name, manager and designation in its popup. Offline once here.

The tiles are made without clipping (each tile holds the whole of every area it touches, simplified for its zoom), so
an area is drawn once, without seams along the tiles' edges. The PMTiles reader and the tile decoder follow the
Contour lines plugin's (plain Python; PMTiles version 3, Mapbox Vector Tiles version 2).
"""
import gzip, json, math, os, re, struct, threading

LAYER = "padus"          # the layer in the tiles
MOST_TILES = 40          # tiles read for one view at most (a lower zoom is used past that)
MOST_FEATURES = 3000
MOST_POINTS = 250000
ACCESS = {"o": ("open", "#2e8b57", "Public access: open (rules may apply)."),
          "r": ("restricted", "#e69f00", "Public access: restricted (a permit, a season or the owner's permission may be needed)."),
          "x": ("closed", "#c0392b", "Public access: closed."),
          "u": ("unknown", "#8a8f98", "Public access: unknown.")}
CREDIT = "USGS PAD-US (public domain)"


class LandsError(Exception):
    pass


# ---- PMTiles (version 3)
def _varint(b, i):
    v = s = 0
    while True:
        if i >= len(b):
            raise LandsError("The file ends in the middle of a number.")
        c = b[i]
        i += 1
        v |= (c & 0x7F) << s
        s += 7
        if c < 0x80:
            return v, i


def tile_id(z, x, y):
    acc = ((1 << (2 * z)) - 1) // 3
    s = 1 << (z - 1) if z else 0
    while s > 0:
        rx = 1 if x & s else 0
        ry = 1 if y & s else 0
        acc += s * s * ((3 * rx) ^ ry)
        x &= s - 1
        y &= s - 1
        if ry == 0:
            if rx == 1:
                x, y = s - 1 - x, s - 1 - y
            x, y = y, x
        s >>= 1
    return acc


def _unzip(b, comp):
    if comp == 2:
        return gzip.decompress(b)
    if comp in (0, 1):
        return b
    raise LandsError("The file is compressed in a way Places can't read.")


class Archive:
    """A PMTiles v3 file, read with pread (safe from several threads at once)."""

    def __init__(self, path):
        self.fd = os.open(path, os.O_RDONLY)
        try:
            h = os.pread(self.fd, 127, 0)
            if len(h) < 127 or h[:7] != b"PMTiles" or h[7] != 3:
                raise LandsError("That is not a PMTiles file (version 3).")
            (self.root_off, self.root_len, self.meta_off, self.meta_len, self.leaf_off, _, self.data_off, _, _, _, _) = struct.unpack("<11Q", h[8:96])
            self.icomp, self.tcomp, self.ttype, self.minzoom, self.maxzoom = h[97], h[98], h[99], h[100], h[101]
            self.bounds = [v / 1e7 for v in struct.unpack("<4i", h[102:118])]
            if self.ttype != 1:
                raise LandsError("That PMTiles file doesn't hold vector tiles.")
        except Exception:
            self.close()
            raise
        self.dirs, self.lock = {}, threading.Lock()

    def close(self):
        fd, self.fd = getattr(self, "fd", -1), -1
        if fd >= 0:
            os.close(fd)

    # closed when the last holder lets go: a map request on another thread may still be reading it after a file is
    # added or removed, and closing it under that request would read a closed (or reused) descriptor
    __del__ = close

    def _bytes(self, off, length, comp):
        return _unzip(os.pread(self.fd, length, off), comp)

    def metadata(self):
        try:
            return json.loads(self._bytes(self.meta_off, self.meta_len, self.icomp) or b"{}")
        except (ValueError, OSError, LandsError):
            return {}

    def _dir(self, off, length):
        key = (off, length)
        d = self.dirs.get(key)
        if d is None:
            b = self._bytes(off, length, self.icomp)
            n, i = _varint(b, 0)
            ids, runs, lens, offs = [], [], [], []
            last = 0
            for _ in range(n):
                v, i = _varint(b, i)
                last += v
                ids.append(last)
            for _ in range(n):
                v, i = _varint(b, i)
                runs.append(v)
            for _ in range(n):
                v, i = _varint(b, i)
                lens.append(v)
            for k in range(n):
                v, i = _varint(b, i)
                offs.append(offs[k - 1] + lens[k - 1] if v == 0 and k > 0 else v - 1)
            d = (ids, runs, lens, offs)
            with self.lock:
                if len(self.dirs) > 256:
                    self.dirs.clear()
                self.dirs[key] = d
        return d

    def tile(self, z, x, y):
        """The tile's bytes, unpacked, or None."""
        if z < self.minzoom or z > self.maxzoom:
            return None
        t = tile_id(z, x, y)
        off, length = self.root_off, self.root_len
        for _ in range(4):
            ids, runs, lens, offs = self._dir(off, length)
            lo, hi, k = 0, len(ids) - 1, -1
            while lo <= hi:
                m = (lo + hi) // 2
                if ids[m] <= t:
                    k, lo = m, m + 1
                else:
                    hi = m - 1
            if k < 0:
                return None
            if runs[k] == 0:
                off, length = self.leaf_off + offs[k], lens[k]
                continue
            if t >= ids[k] + runs[k]:
                return None
            return self._bytes(self.data_off + offs[k], lens[k], self.tcomp)
        return None


# ---- Mapbox Vector Tiles (version 2)
def _fields(b):
    i, n = 0, len(b)
    while i < n:
        key, i = _varint(b, i)
        f, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 2:
            ln, i = _varint(b, i)
            if i + ln > n:
                raise LandsError("A field runs past the end of the tile.")
            v, i = b[i:i + ln], i + ln
        elif wt == 1:
            v, i = b[i:i + 8], i + 8
        elif wt == 5:
            v, i = b[i:i + 4], i + 4
        else:
            raise LandsError("The tile has a field of an unknown kind (%d)." % wt)
        yield f, v


def _packed(b):
    out, i = [], 0
    while i < len(b):
        v, i = _varint(b, i)
        out.append(v)
    return out


def _value(b):
    for f, v in _fields(b):
        if f == 1:
            return bytes(v).decode("utf-8", "replace")
        if f == 2:
            return struct.unpack("<f", bytes(v))[0]
        if f == 3:
            return struct.unpack("<d", bytes(v))[0]
        if f in (4, 5):
            return v - (1 << 64) if f == 4 and v >= 1 << 63 else v
        if f == 6:
            return (v >> 1) ^ -(v & 1)
        if f == 7:
            return bool(v)
    return None


def _rings(cmds):
    parts, cur, x, y, i, n = [], None, 0, 0, 0, len(cmds)
    while i < n:
        c = cmds[i]
        i += 1
        op, count = c & 7, c >> 3
        if op == 7:
            if cur:
                cur.append(cur[0])
            continue
        if op not in (1, 2) or i + 2 * count > n:
            raise LandsError("The tile's geometry is damaged.")
        for _ in range(count):
            dx, dy = cmds[i], cmds[i + 1]
            i += 2
            x += (dx >> 1) ^ -(dx & 1)
            y += (dy >> 1) ^ -(dy & 1)
            if op == 1:
                cur = [(x, y)]
                parts.append(cur)
            elif cur is not None:
                cur.append((x, y))
    return parts


def decode(data, layer=LAYER):
    """(extent, [{"id", "props", "type", "parts"}]) for one layer of a tile."""
    for f, v in _fields(memoryview(data)):
        if f != 3:
            continue
        name, extent, keys, values, feats = None, 4096, [], [], []
        for lf, lv in _fields(v):
            if lf == 1:
                name = bytes(lv).decode("utf-8", "replace")
            elif lf == 2:
                feats.append(lv)
            elif lf == 3:
                keys.append(bytes(lv).decode("utf-8", "replace"))
            elif lf == 4:
                values.append(_value(lv))
            elif lf == 5:
                extent = lv or 4096
        if name != layer:
            continue
        out = []
        for fb in feats:
            fid, tags, kind, geom = None, [], 0, []
            for ff, fv in _fields(fb):
                if ff == 1:
                    fid = fv
                elif ff == 2:
                    tags = _packed(fv)
                elif ff == 3:
                    kind = fv
                elif ff == 4:
                    geom = _packed(fv)
            props = {}
            for k in range(0, len(tags) - 1, 2):
                if tags[k] < len(keys) and tags[k + 1] < len(values):
                    props[keys[tags[k]]] = values[tags[k + 1]]
            out.append({"id": fid, "props": props, "type": kind, "parts": _rings(geom)})
        return extent, out
    return 4096, []


def _area(ring):
    return sum(ring[i][0] * ring[i + 1][1] - ring[i + 1][0] * ring[i][1] for i in range(len(ring) - 1)) / 2.0


def polygons(parts):
    """Rings grouped into polygons: an outer ring (positive area in tile coordinates) and the holes after it."""
    out = []
    for r in parts:
        if len(r) < 4:
            continue
        a = _area(r)
        if a > 0:
            out.append([r])
        elif a < 0 and out:
            out[-1].append(r)
    return out


def zoom_for(view, minzoom, maxzoom):
    w, _s, e, _n = view
    width = max(1e-6, e - w)
    return max(minzoom, min(maxzoom, int(math.floor(math.log2(1400.0 / width))) - 1))    # a zoom below the map's: lighter, still close


def tiles_in(view, z, bounds=None):
    w, s, e, n = view
    if bounds:
        w, s, e, n = max(w, bounds[0]), max(s, bounds[1]), min(e, bounds[2]), min(n, bounds[3])
        if w >= e or s >= n:
            return []
    k = 1 << z
    s, n = max(-85.05, s), min(85.05, n)
    tx = lambda lon: min(k - 1, max(0, int((lon + 180.0) / 360.0 * k)))
    ty = lambda lat: min(k - 1, max(0, int((1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * k)))
    return [(x, y) for x in range(tx(w), tx(e) + 1) for y in range(ty(n), ty(s) + 1)]


def lands_lines(p, source):
    """A land's popup lines, as whole sentences."""
    lines = [ACCESS.get(p.get("a"), ACCESS["u"])[2]]
    m, t = str(p.get("m") or "").strip(), str(p.get("t") or "").strip()
    if m:
        lines.append("Managed by %s%s." % (m, " (%s)" % t.lower() if t and t.lower() not in m.lower() else ""))
    elif t:
        lines.append("Manager: %s." % t)
    if str(p.get("d") or "").strip():
        lines.append("Designation: %s." % str(p["d"]).strip().rstrip("."))
    try:
        ac = float(p.get("ac") or 0)
    except (TypeError, ValueError):
        ac = 0
    if ac >= 1:
        lines.append("About {:,.0f} acres.".format(ac))
    lines.append("Outline and access as recorded in PAD-US: check the signs and rules on the ground.")
    lines.append("Source: %s" % source)
    return lines


class Lands:
    def __init__(self, ctx):
        self.ctx = ctx
        self.dir = os.path.join(ctx.data_dir, "lands")
        os.makedirs(self.dir, exist_ok=True)
        self.lock = threading.Lock()
        self.open = {}
        self._reopen()

    def _reopen(self):
        with self.lock:
            self.open = {}                              # the old archives close when no map request holds them (Archive.__del__)
            for f in sorted(os.listdir(self.dir)):
                if not f.endswith(".pmtiles"):
                    continue
                try:
                    arc = Archive(os.path.join(self.dir, f))
                except (LandsError, OSError):
                    continue
                self.open[f[:-8]] = {"archive": arc, "about": self._about(arc, f[:-8])}

    @staticmethod
    def _about(arc, key):
        meta = arc.metadata()
        about = {}
        try:
            about = json.loads(meta.get("description") or "{}")
        except (ValueError, TypeError):
            about = {}
        if not isinstance(about, dict):
            about = {}
        src = about.get("source") if isinstance(about.get("source"), dict) else {}
        clean = lambda v, n=200: " ".join(str(v or "").split())[:n]
        return {"key": key, "area": clean(about.get("area"), 80) or key, "code": clean(about.get("code"), 20), "as_of": clean(about.get("as_of"), 20),
                "built": clean(about.get("built"), 20), "areas": about.get("areas") if isinstance(about.get("areas"), int) else None,
                "name": clean(src.get("name")) or clean(meta.get("name")) or "PAD-US",
                "licence": clean(src.get("licence")), "credit": clean(src.get("credit")) or clean(meta.get("attribution")), "url": clean(src.get("url"), 300),
                "minzoom": arc.minzoom, "maxzoom": arc.maxzoom, "bounds": arc.bounds}

    def files(self):
        with self.lock:
            out = []
            for key, a in self.open.items():
                ab = dict(a["about"])
                ab["bytes"] = os.path.getsize(os.path.join(self.dir, key + ".pmtiles"))
                out.append(ab)
        return sorted(out, key=lambda x: x["area"])

    def credits(self):
        out = []
        for f in self.files():
            text = f["name"] + (" (public domain)" if f["licence"].lower().startswith("public domain") and "public domain" not in f["name"].lower() else "")
            text += (", " + f["as_of"]) if f["as_of"] else ""
            if text not in out:
                out.append(text)
        return out

    def check(self, path):
        """A PMTiles file of public lands (the builder's), or LandsError. Returns its about."""
        try:
            arc = Archive(path)
        except OSError:
            raise LandsError("That file couldn't be read.")
        try:
            meta = arc.metadata()
            names = [str(v.get("id")) for v in (meta.get("vector_layers") or []) if isinstance(v, dict)]
            if LAYER not in names:
                raise LandsError("That PMTiles file isn't a public lands file from the place builder (it has no %s layer)." % LAYER)
            return self._about(arc, "")
        finally:
            arc.close()

    def add(self, path, name=""):
        """A file taken in (moved here); it replaces the one for the same area."""
        about = self.check(path)
        key = re.sub(r"[^A-Za-z0-9-]+", "-", about["code"] or about["area"] or os.path.splitext(os.path.basename(name or ""))[0]).strip("-")[:40] or "lands"
        os.replace(path, os.path.join(self.dir, key + ".pmtiles"))
        self._reopen()
        return next((f for f in self.files() if f["key"] == key), {"key": key})

    def remove(self, key):
        if not re.fullmatch(r"[A-Za-z0-9-]{1,40}", str(key or "")):
            return False
        path = os.path.join(self.dir, key + ".pmtiles")
        if not os.path.exists(path):
            return False
        with self.lock:
            self.open.pop(key, None)                    # closed when no map request holds it (Archive.__del__)
        os.remove(path)
        return True

    def layer(self, view):
        """GeoJSON of the lands in view: each area once, whole, coloured by public access."""
        empty = {"type": "FeatureCollection", "features": []}
        if not view:
            return empty
        with self.lock:
            open_now = list(self.open.values())
        feats, seen, points = [], set(), 0
        for a in open_now:
            arc, about = a["archive"], a["about"]
            source = about["name"] + (", " + about["as_of"] if about["as_of"] else "")
            z = zoom_for(view, arc.minzoom, arc.maxzoom)
            tiles = tiles_in(view, z, arc.bounds)
            while len(tiles) > MOST_TILES and z > arc.minzoom:
                z -= 1
                tiles = tiles_in(view, z, arc.bounds)
            if len(tiles) > MOST_TILES:
                continue
            k = 1 << z
            for x, y in tiles:
                data = arc.tile(z, x, y)
                if not data:
                    continue
                try:
                    extent, got = decode(data)
                except LandsError:
                    continue
                lon = lambda px, x=x, ext=extent: round((x + px / ext) / k * 360.0 - 180.0, 5)
                lat = lambda py, y=y, ext=extent: round(math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + py / ext) / k)))), 5)
                for f in got:
                    if f["type"] != 3:
                        continue
                    key = (about["key"], f["id"]) if f["id"] else (about["key"], json.dumps(f["props"], sort_keys=True), f["parts"][0][0] if f["parts"] else None)
                    if key in seen:
                        continue
                    seen.add(key)
                    polys = [[[[lon(px), lat(py)] for px, py in ring] for ring in poly] for poly in polygons(f["parts"])]
                    if not polys:
                        continue
                    points += sum(len(r) for p in polys for r in p)
                    p = f["props"]
                    name, color = ACCESS.get(p.get("a"), ACCESS["u"])[:2]
                    geom = {"type": "Polygon", "coordinates": polys[0]} if len(polys) == 1 else {"type": "MultiPolygon", "coordinates": polys}
                    feats.append({"type": "Feature", "geometry": geom,
                                  "properties": {"title": str(p.get("n") or "Protected area"), "lines": lands_lines(p, source), "color": color, "kind": "lands", "access": name}})
                    if len(feats) >= MOST_FEATURES or points >= MOST_POINTS:
                        return {"type": "FeatureCollection", "features": feats}
        return {"type": "FeatureCollection", "features": feats}
