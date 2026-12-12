"""The contour lines kept on this server: one Contournado file (PMTiles of vector tiles, layer "contours") per administrative division (a dataset),
read here without any library, and served as one map layer.

States are cut on the web map's tile grid, so neighbouring states hold the tiles along their shared line, and those
tiles are the same in both (Contournado makes them so). A tile is therefore taken from the first state that has it,
and the lines along a state line are drawn once.
"""
import gzip, hashlib, json, math, os, re, shutil, struct, tempfile, threading, time

try:
    from . import mvt
except ImportError:                                   # loaded on its own (the tests): mvt.py beside this file
    import importlib.util as _iu
    _spec = _iu.spec_from_file_location("contours_mvt", os.path.join(os.path.dirname(os.path.abspath(__file__)), "mvt.py"))
    mvt = _iu.module_from_spec(_spec)
    _spec.loader.exec_module(mvt)

# Contournado publishes a release per country (us-v1, ca-v1, ...), each with its own list (<code>.json), and the
# release "catalog" with countries.json: every country and where its list is. The first list, states.json in the
# latest release, is frozen and read only when the catalog is missing (as it was before Contournado had one).
CATALOG = "https://github.com/Contournado/contournado/releases/download/catalog/countries.json"
LEGACY = "https://github.com/Contournado/contournado/releases/latest/download/states.json"
FILES = "https://github.com/Contournado/contournado/releases/"        # every file comes from Contournado's releases
CREDIT = "Contours: Contournado (CC BY 4.0) from Mapterhorn elevation, USGS 3DEP"
CODE = re.compile(r"^[a-z]{2}-[a-z0-9]{1,3}(-[a-z0-9]{1,16}){0,2}$")   # us-vt, or a piece: us-ca-north, ca-nl-labrador-1
STEPS_FT = (100, 200, 500, 1000)
STEPS_M = (20, 50, 100, 200)


class ContourError(Exception):
    pass


def varint(b, i):
    v = s = 0
    while True:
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


class Archive:
    """A PMTiles v3 file, read with pread (safe from several threads at once)."""

    def __init__(self, path):
        self.fd = os.open(path, os.O_RDONLY)
        h = os.pread(self.fd, 127, 0)
        if len(h) < 127 or h[:7] != b"PMTiles" or h[7] != 3:
            os.close(self.fd)
            raise ContourError("That is not a PMTiles file (version 3).")
        (self.root_off, self.root_len, self.meta_off, self.meta_len, self.leaf_off, self.leaf_len, self.data_off, self.data_len, _, _, _) = struct.unpack("<11Q", h[8:96])
        self.icomp, self.tcomp, self.ttype, self.minzoom, self.maxzoom = h[97], h[98], h[99], h[100], h[101]
        self.bounds = [v / 1e7 for v in struct.unpack("<4i", h[102:118])]
        self.dirs, self.lock = {}, threading.Lock()
        st = os.fstat(self.fd)
        self.key, self.size = (st.st_ino, st.st_size, st.st_mtime_ns), st.st_size     # which file this is: kept open while it is unchanged

    def close(self):
        os.close(self.fd)

    def _bytes(self, off, length, comp):
        b = os.pread(self.fd, length, off)
        return gzip.decompress(b) if comp == 2 else b

    def metadata(self):
        try:
            return json.loads(self._bytes(self.meta_off, self.meta_len, self.icomp) or b"{}")
        except ValueError:
            return {}

    def _dir(self, off, length):
        key = (off, length)
        d = self.dirs.get(key)
        if d is None:
            b = self._bytes(off, length, self.icomp)
            n, i = varint(b, 0)
            ids, runs, lens, offs = [], [], [], []
            last = 0
            for _ in range(n):
                v, i = varint(b, i)
                last += v
                ids.append(last)
            for _ in range(n):
                v, i = varint(b, i)
                runs.append(v)
            for _ in range(n):
                v, i = varint(b, i)
                lens.append(v)
            for k in range(n):
                v, i = varint(b, i)
                offs.append(offs[k - 1] + lens[k - 1] if v == 0 and k > 0 else v - 1)
            d = (ids, runs, lens, offs)
            with self.lock:
                if len(self.dirs) > 256:
                    self.dirs.clear()
                self.dirs[key] = d
        return d

    def tile(self, z, x, y):
        """The tile's bytes as stored (gzip for Contournado's), or None."""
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
            return os.pread(self.fd, lens[k], self.data_off + offs[k]) if t < ids[k] + runs[k] else None
        return None


class Contours:
    def __init__(self, ctx):
        self.ctx = ctx
        self.folder = os.path.join(ctx.data_dir, "states")
        os.makedirs(self.folder, exist_ok=True)
        self.job = None
        self.open = {}
        self.lock = threading.Lock()
        self._reopen()

    # ---- settings
    def settings(self):
        try:
            with open(os.path.join(self.ctx.data_dir, "settings.json")) as fh:
                s = json.load(fh)
        except (OSError, ValueError):
            s = {}
        ft, m = s.get("step_ft"), s.get("step_m")
        return {"step_ft": ft if ft in STEPS_FT else 100, "step_m": m if m in STEPS_M else 50}

    def set_settings(self, body):
        s = self.settings()
        for k, allowed in (("step_ft", STEPS_FT), ("step_m", STEPS_M)):
            if k in body:
                try:
                    v = int(body[k])
                except (TypeError, ValueError):
                    raise ContourError("Choose one of the offered heights.")
                if v not in allowed:
                    raise ContourError("Choose one of the offered heights.")
                s[k] = v
        path = os.path.join(self.ctx.data_dir, "settings.json")
        with open(path + ".part", "w") as fh:
            json.dump(s, fh)
        os.replace(path + ".part", path)
        return s

    # ---- the states kept here
    CLOSE_AFTER = 60               # seconds an archive that was replaced or removed stays open for tile reads already under way

    def _reopen(self):
        """The archives again after a dataset was added or removed. An unchanged file keeps its open archive; one that
        was replaced or removed is closed only a minute later: tile reads on other threads may still hold it, and
        closing its file at once would have them read a closed file, or another file given the same number."""
        with self.lock:
            old, new = dict(self.open), {}
            for f in sorted(os.listdir(self.folder)):
                if f.endswith(".pmtiles"):
                    path, code = os.path.join(self.folder, f), f[:-8]
                    try:
                        st = os.stat(path)
                        a = old.get(code)
                        if a is not None and a.key == (st.st_ino, st.st_size, st.st_mtime_ns):
                            new[code] = old.pop(code)
                        else:
                            new[code] = Archive(path)
                    except (OSError, ContourError):
                        pass
            self.open = new                          # swapped whole: readers see the old dict or the new one
        if old:
            t = threading.Timer(self.CLOSE_AFTER, lambda: [a.close() for a in old.values()])
            t.daemon = True
            t.start()

    def states(self):
        out = []
        for code, a in sorted(self.open.items()):
            try:
                with open(os.path.join(self.folder, code + ".json")) as fh:
                    about = json.load(fh)
            except (OSError, ValueError):
                about = {}
            out.append({"code": code, "name": about.get("name") or code.upper(), "bytes": os.path.getsize(os.path.join(self.folder, code + ".pmtiles")),
                        "made": about.get("made", ""), "bounds": a.bounds})
        return out

    def _tile(self, z, x, y):
        """A tile's vector data from the first state that has it, or None."""
        n = 1 << z
        for code, a in list(self.open.items()):
            w, s, e, nn = a.bounds          # a quick look first: most states are nowhere near
            if (x + 1) / n * 360 - 180 < w or x / n * 360 - 180 > e:
                continue
            try:
                data = a.tile(z, x, y)
                if data is not None:
                    return gzip.decompress(data) if a.tcomp == 2 else data
            except Exception:                     # one damaged file: the states after it are still asked
                continue
        return None

    def tile(self, z, x, y):
        return self._tile(z, x, y) or b"", "application/x-protobuf"          # no lines here: an empty tile

    def lines(self, south, west, north, east, zoom):
        """The contour lines in a box (degrees), from the tiles at `zoom` (9 to 14; Contournado's tiles at 12 hold
        the 100 ft lines only, from 13 every 20 ft). Each line: {"ele" (feet), "ele_m", "idx" (every fifth line,
        100 ft), "coords": [[lon, lat], ...]}. A line is cut where its tile ends, so one contour may come in pieces.
        Also: "interval_ft" (the spacing of the lines found, 0 if none), "covered" (whether a state kept here reaches
        into the box), "step" (the height spacing chosen for the numbers on the lines) and "credit"."""
        south, west, north, east = (float(v) for v in (south, west, north, east))
        z = max(9, min(14, int(zoom)))
        if not (-85 < south < north < 85 and -180 <= west < east <= 180):
            raise ContourError("The box must run south to north and west to east.")
        n = 1 << z

        def tx(lon):
            return min(n - 1, max(0, int((lon + 180) / 360 * n)))

        def ty(lat):
            return min(n - 1, max(0, int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)))
        x0, x1, y0, y1 = tx(west), tx(east), ty(north), ty(south)
        if (x1 - x0 + 1) * (y1 - y0 + 1) > 400:
            raise ContourError("That area needs too many tiles of contour lines; choose a closer zoom.")
        covered = any(not (e < west or w > east or s > north or nn < south) for w, s, e, nn in (a.bounds for a in list(self.open.values())))
        out, heights = [], set()
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                data = self._tile(z, x, y)
                if not data:
                    continue
                try:
                    extent, feats = mvt.decode(data, "contours")
                except mvt.MVTError:
                    continue                          # one damaged tile: the rest are still drawn
                for f in feats:
                    p = f["props"]
                    try:
                        ele = int(round(float(p.get("ele"))))
                    except (TypeError, ValueError):
                        continue
                    ele_m = float(p["ele_m"]) if isinstance(p.get("ele_m"), (int, float)) else round(ele * 0.3048, 1)
                    heights.add(ele)
                    for part in f["parts"]:
                        coords = []
                        for px, py in part:
                            wx, wy = (x + px / extent) / n, (y + py / extent) / n
                            coords.append([round(wx * 360 - 180, 7), round(math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * wy)))), 7)])
                        out.append({"ele": ele, "ele_m": ele_m, "idx": bool(p.get("idx")), "coords": coords})
        hs = sorted(heights)
        gaps = [b - a for a, b in zip(hs, hs[1:])]
        s = self.settings()
        return {"lines": out, "zoom": z, "interval_ft": min(gaps) if gaps else 0, "covered": covered,
                "step": {"ft": s["step_ft"], "m": s["step_m"]}, "credit": CREDIT}

    def check(self, path):
        """A Contournado contour file: PMTiles of vector tiles holding the layer "contours"."""
        a = Archive(path)
        try:
            if a.ttype != 1:
                raise ContourError("That file holds pictures, not contour lines.")
            layers = [v.get("id") for v in a.metadata().get("vector_layers") or [] if isinstance(v, dict)]
            if "contours" not in layers:
                raise ContourError('That file has no "contours" layer: it is not a Contournado contour file.')
            # a copy cut short (or damaged) is refused here, not found out by every tile read later
            if a.size < max(a.root_off + a.root_len, a.meta_off + a.meta_len, a.leaf_off + a.leaf_len, a.data_off + a.data_len):
                raise ContourError("That file is incomplete: it may have been cut short while being copied.")
            try:
                a._dir(a.root_off, a.root_len)
                w, s_, e, n_ = a.bounds
                z, lat, lon = a.maxzoom, (s_ + n_) / 2, (w + e) / 2
                x = min((1 << z) - 1, max(0, int((lon + 180) / 360 * (1 << z))))
                y = min((1 << z) - 1, max(0, int((1 - math.asinh(math.tan(math.radians(max(-85.0, min(85.0, lat))))) / math.pi) / 2 * (1 << z))))
                t = a.tile(z, x, y)
                if t is not None and a.tcomp == 2:
                    gzip.decompress(t)
            except Exception:
                raise ContourError("That file is damaged: its index or tiles can't be read.")
            return a.bounds
        finally:
            a.close()

    def take(self, code, path, about=None):
        code = str(code or "").strip().lower()
        if not CODE.match(code):
            raise ContourError("Name the dataset by its code, for example us-vt.")
        self.check(path)
        dest = os.path.join(self.folder, code + ".pmtiles")
        shutil.move(path, dest + ".part")
        os.replace(dest + ".part", dest)
        with open(os.path.join(self.folder, code + ".json"), "w") as fh:
            json.dump(about or {"code": code}, fh)
        self._reopen()
        return {"code": code, "bytes": os.path.getsize(dest)}

    def remove(self, code):
        code = str(code or "").lower()
        if not CODE.match(code):
            raise ContourError("Dataset not found.")
        for ext in (".pmtiles", ".json"):
            p = os.path.join(self.folder, code + ext)
            if os.path.exists(p):
                os.remove(p)
        self._reopen()

    # ---- Contournado's list and downloads
    OFFERED_FOR = 15 * 60          # the list is kept this long: it changes when a dataset is published, not by the minute

    def offered(self, fresh=False):
        """Every dataset Contournado offers: {code, name, country, bytes, file, url, sha256, made}, in alphabetical order.
        From the catalog and each country's list; from the frozen first list only when there is no catalog. The answer
        is kept for a quarter of an hour (asking takes a second or more each time); `fresh` asks again."""
        kept = getattr(self, "_offered", None)
        if kept and not fresh and time.time() - kept[0] < self.OFFERED_FOR:
            return kept[1]
        rows = self._ask_offered()
        self._offered = (time.time(), rows)
        return rows

    def _ask_offered(self):
        status, _, body = self.ctx.fetch(CATALOG, timeout=30)
        if status == 404:
            return self._legacy()
        if status != 200:
            raise ContourError("Contournado's catalog could not be read (HTTP %d)." % status)
        data = json.loads(body)
        countries = data.get("countries") if isinstance(data, dict) else data
        out = []
        for c in countries or []:
            cc, where = str(c.get("code", "")).lower(), str(c.get("url", ""))
            if not re.fullmatch(r"[a-z]{2}", cc) or not where.startswith(FILES):
                continue
            status, _, body = self.ctx.fetch(where, timeout=30)
            if status != 200:
                raise ContourError("Contournado's list for %s could not be read (HTTP %d)." % (c.get("name") or cc.upper(), status))
            got = json.loads(body)
            out += self._rows(got.get("areas") or got.get("states") or [], cc)
        return sorted(out, key=lambda r: (r["country"], r["name"].lower()))

    def _legacy(self):
        status, _, body = self.ctx.fetch(LEGACY, timeout=30)
        if status != 200:
            raise ContourError("Contournado's list of datasets isn't published yet (HTTP %d)." % status)
        data = json.loads(body)
        base = LEGACY.rsplit("/", 1)[0] + "/"
        return sorted(self._rows(data.get("states") if isinstance(data, dict) else data, None, base), key=lambda r: (r["country"], r["name"].lower()))

    def _rows(self, rows, cc, base=None):
        out = []
        for r in rows or []:
            code = str(r.get("code", ""))
            f = next((f for f in r.get("files", []) if str(f.get("name", "")).endswith("-contours.pmtiles")), None)
            if not f or not CODE.match(code) or (cc and not code.startswith(cc + "-")):
                continue
            where = f.get("url") or (base + f["name"] if base else "")
            if not where.startswith(FILES):
                continue
            out.append({"code": code, "name": r.get("name") or code.upper(), "country": code[:2], "bytes": f.get("bytes", 0),
                        "file": f["name"], "url": where, "sha256": f.get("sha256", ""), "made": r.get("made", "")})
        return out

    def get(self, code):
        try:
            row = next((r for r in self.offered() if r["code"] == code), None)
        except Exception as e:                       # the list couldn't be read (no internet): the job ends as failed, not "downloading" for good
            self.job.update(step="failed", error=str(e)[:160] or e.__class__.__name__)
            raise
        if not row:
            self.job.update(step="failed", error="Dataset not found on Contournado.")
            raise ContourError("no such dataset")
        self.job.update(total=row["bytes"])
        url = row["url"]
        fd, tmp = tempfile.mkstemp(prefix="get-", dir=self.ctx.data_dir)
        os.close(fd)
        try:
            h = hashlib.sha256()

            def progress(done, total=None):
                self.job["done"] = done
            self.ctx.download(url, os.path.basename(tmp), progress=progress)
            with open(tmp, "rb") as fh:
                for c in iter(lambda: fh.read(1 << 20), b""):
                    h.update(c)
            if row["sha256"] and h.hexdigest() != row["sha256"]:
                raise ContourError("The fetched file did not match its checksum.")
            self.job["step"] = "checking"
            self.take(code, tmp, {"code": code, "name": row["name"], "made": row["made"]})
            self.job["step"] = "done"
        except Exception as e:
            self.job.update(step="failed", error=str(e)[:160] or e.__class__.__name__)
            raise
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
