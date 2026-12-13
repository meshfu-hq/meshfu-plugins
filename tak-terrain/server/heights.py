"""Land heights for one-degree squares, and how a square becomes the posts of a DTED cell. Standard library only.

A square is kept as an "HGT" file, the plain public format of the Shuttle Radar Topography Mission (NASA's SRTM
guide; the same format the public Terrain Tiles set calls "skadi"): 16-bit integers in meters above mean sea level
(EGM96), high byte first, rows from north to south, each row from west to east, both edges of the square included, and
-32768 where a height is unknown. A file of 3601 by 3601 heights has one every arc second, one of 1201 by 1201 one
every 3 arc seconds; nothing else is taken.

Resampling is kept honest:
- when the spacing asked for is a whole multiple of the square's own, the posts are heights of the square as they
  are (every one, or every 3rd, 30th and so on): nothing is averaged and nothing is invented;
- when it is not (a finer level than the square supports), the posts are worked out between the square's heights in
  a straight line each way (bilinear), which adds no detail; the caller must have been asked for that and must say
  so. A square with unknown heights is then not smoothed over: each post takes the nearest height, unknown included.
"""
import gzip, io, math, os, re, sys, zipfile
from array import array

SIDES = {3601: 1, 1201: 3}                           # heights along one edge -> arc seconds between them
NAME = re.compile(r"^([NS])(\d{2})([EW])(\d{3})$")
UNKNOWN = -32768
MOST_RAW = 3601 * 3601 * 2


class HeightsError(Exception):
    pass


def square_name(lat, lon):
    """N44W073 for the square whose south-west corner is 44, -73."""
    return "%s%02d%s%03d" % ("N" if lat >= 0 else "S", abs(int(lat)), "E" if lon >= 0 else "W", abs(int(lon)))


def parse_name(name):
    """(lat, lon) of a square's south-west corner from its name, or None."""
    m = NAME.match(str(name or ""))
    if not m:
        return None
    lat = int(m.group(2)) * (1 if m.group(1) == "N" else -1)
    lon = int(m.group(4)) * (1 if m.group(3) == "E" else -1)
    if not -90 <= lat <= 89 or not -180 <= lon <= 179 or (m.group(1) == "S" and lat == 0) or (m.group(3) == "W" and lon == 0):
        return None
    return lat, lon


def side_of(nbytes):
    """How many heights along an edge a file of that many bytes has, or None when it is not a square this plugin takes."""
    side = int(round(math.sqrt(nbytes / 2)))
    return side if side in SIDES and side * side * 2 == nbytes else None


def unpack(data, most=MOST_RAW):
    """The raw heights from what was uploaded or fetched: the file as it is, gzipped (.hgt.gz), or zipped with one
    .hgt inside (.hgt.zip). Never more than `most` bytes are unpacked."""
    if data[:2] == b"\x1f\x8b":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as fh:
                raw = fh.read(most + 1)
        except (OSError, EOFError, ValueError):
            raise HeightsError("That file is not a readable gzip file.")
    elif data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                inside = [i for i in z.infolist() if i.filename.lower().endswith(".hgt")]
                if len(inside) != 1 or inside[0].file_size > most:
                    raise HeightsError("That zip file does not hold exactly one .hgt file.")
                with z.open(inside[0]) as fh:
                    raw = fh.read(most + 1)
        except (zipfile.BadZipFile, OSError, RuntimeError, ValueError):
            raise HeightsError("That file is not a readable zip file.")
    else:
        raw = data
    if side_of(len(raw)) is None:
        raise HeightsError("This plugin does not take that elevation file. It takes an .hgt file of 3601 by 3601 heights (1 arc second) or 1201 by 1201 (3 arc seconds).")
    return raw


def grid_from(raw):
    """(heights as an array of signed 16-bit numbers in this machine's order, heights along an edge)."""
    side = side_of(len(raw))
    if side is None:
        raise HeightsError("That is not an elevation file.")
    grid = array("h")
    grid.frombytes(raw)
    if sys.byteorder == "little":
        grid.byteswap()
    return grid, side


def load(path):
    with open(path, "rb") as fh:
        return grid_from(fh.read(MOST_RAW + 1))


def plan(side, lat_step, lon_step):
    """How a square with `side` heights along an edge becomes posts every lat_step by lon_step arc seconds:
    {"source_arcsec", "every_lat", "every_lon", "method", "finer"}. method "copy": every height is a post; "thin":
    every n-th is; "interpolate": posts lie between heights (finer is then true: the level asks for more than the
    square has)."""
    own = 3600 / (side - 1)
    k_lat, k_lon = lat_step / own, lon_step / own
    whole = k_lat == int(k_lat) and k_lon == int(k_lon)
    return {"source_arcsec": own, "every_lat": k_lat, "every_lon": k_lon,
            "method": ("copy" if k_lat == 1 and k_lon == 1 else "thin") if whole else "interpolate", "finer": lat_step < own}


def columns(grid, side, lat_step, lon_step, nearest=False):
    """The lines of longitude of a cell, west to east, each an array('h') of heights from south to north, for posts
    every lat_step by lon_step arc seconds. nearest: where posts lie between heights, take the nearest height instead
    of working one out (used for squares with unknown heights)."""
    p = plan(side, lat_step, lon_step)
    n_lat, n_lon = 3600 // lat_step + 1, 3600 // lon_step + 1
    last = (side - 1) * side                          # where the southernmost row starts
    if p["method"] != "interpolate":
        k_lat, k_lon = int(p["every_lat"]), int(p["every_lon"])
        for j in range(n_lon):
            yield grid[last + j * k_lon::-(k_lat * side)]
        return
    ys = [min(side - 1.0, i * p["every_lat"]) for i in range(n_lat)]       # rows counted from the south, as fractions
    xs = [min(side - 1.0, j * p["every_lon"]) for j in range(n_lon)]
    if nearest:
        rows = [int(y + 0.5) for y in ys]
        for x in xs:
            col = grid[last + int(x + 0.5)::-side]
            yield array("h", [col[r] for r in rows])
        return
    rows = []
    for y in ys:
        r = min(side - 2, int(y))
        rows.append((r, y - r))
    kept = {}

    def up(c):                                        # one of the square's own lines of longitude, with a height for every post's latitude
        if c not in kept:
            if len(kept) > 2:
                kept.pop(next(iter(kept)))
            col = grid[last + c::-side]
            kept[c] = [col[r] + (col[r + 1] - col[r]) * f for r, f in rows]
        return kept[c]
    for x in xs:
        c = min(side - 2, int(x))
        f = x - c
        a = up(c)
        if f == 0:
            yield array("h", [int(round(v)) for v in a])
        else:
            b = up(c + 1)
            yield array("h", [int(round(v + (w - v) * f)) for v, w in zip(a, b)])


def has_unknown(grid):
    return min(grid) <= UNKNOWN + 1


def store_path(folder, name):
    return os.path.join(folder, name + ".hgt")
