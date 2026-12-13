"""A writer for DTED elevation files (levels 0, 1 and 2), from the public specification MIL-PRF-89020B (23 May 2000,
"Performance specification: Digital Terrain Elevation Data (DTED)"). Standard library only.

One file is one cell of one degree by one degree, named after its south-west corner. What the specification says, by
its own section numbers:

3.9, Tables I to III   The spacing between posts: in latitude 30, 3 and 1 arc seconds for levels 0, 1 and 2; in
                       longitude the same times 1, 2, 3, 4 or 6 for the latitude zones 0-50, 50-70, 70-75, 75-80 and
                       80-90 degrees (north or south). A cell holds both its edges, so 1 arc second gives 3601 posts.
3.10.7.2               The folder and name on a disc: DTED/<E or W>DDD/<N or S>DD.dtX (E127/N38.dt1).
3.10.7.4               A file is the User Header Label (UHL, 80 bytes), the Data Set Identification record (DSI, 648),
                       the Accuracy record (ACC, 2700) and then one data record for each line of longitude.
3.10.4, 3.10.5         Data records run west to east; inside one, the posts run south to north.
3.12 f                 A data record: one byte 252 octal (0xAA), the block count in three bytes, the longitude count in
                       two and the latitude count in two (all from 0), the elevations in two bytes each, and four
                       bytes of checksum.
3.10.6                 The checksum is the sum of every byte of the record before it, each taken as an unsigned 8-bit
                       value.
3.11.1                 An elevation is a 16-bit integer in meters, high byte first, negatives as sign and magnitude
                       (the high bit set, never complemented).
3.11.2                 In practice no elevation is above 9000 m or below -12000 m.
3.11.3.1               An unknown elevation (a void) is all bits set: 0xFFFF.
3.12 f                 Elevations are heights above mean sea level (the EGM96 geoid), positions on WGS 84.

This writer makes nothing up: the fields a producer may leave blank are blank, the accuracy fields say "NA" (not
available), and the free-text field of the DSI says that the file is not an official product and what it was made from.
"""
import struct, sys, time
from array import array

LAT_STEP = {0: 30, 1: 3, 2: 1}                       # arc seconds between posts in latitude, by level (Tables I-III)
ZONES = ((50, 1), (70, 2), (75, 3), (80, 4), (90, 6))  # below this latitude, longitude spacing is latitude spacing times this
VOID = 0xFFFF                                         # an unknown elevation (3.11.3.1)
LOWEST, HIGHEST = -12000, 9000                        # elevations outside these are not elevations (3.11.2)
UHL_LEN, DSI_LEN, ACC_LEN = 80, 648, 2700
HEADER = UHL_LEN + DSI_LEN + ACC_LEN                  # 3428: the first data record starts here
SENTINEL = 0xAA                                       # 252 octal


def zone_factor(lat):
    """How many times wider the longitude spacing is than the latitude spacing, for the cell whose south edge is lat."""
    lat = int(lat)
    nearest = min(abs(lat), abs(lat + 1))             # the edge of the cell nearer the equator decides its zone
    for top, factor in ZONES:
        if nearest < top:
            return factor
    return ZONES[-1][1]


def shape(level, lat):
    """(latitude spacing, longitude spacing, posts on a line of longitude, lines of longitude) of a cell; the spacings
    in arc seconds."""
    if level not in LAT_STEP:
        raise ValueError("DTED levels are 0, 1 and 2.")
    lat_step = LAT_STEP[level]
    lon_step = lat_step * zone_factor(lat)
    return lat_step, lon_step, 3600 // lat_step + 1, 3600 // lon_step + 1


def check_cell(lat, lon):
    if isinstance(lat, bool) or isinstance(lon, bool) or int(lat) != lat or int(lon) != lon or not -90 <= lat <= 89 or not -180 <= lon <= 179:
        raise ValueError("A cell is named by its south-west corner in whole degrees: latitude -90 to 89, longitude -180 to 179.")
    return int(lat), int(lon)


def folder_name(lon):
    return "%s%03d" % ("e" if lon >= 0 else "w", abs(int(lon)))


def file_name(lat, level):
    return "%s%02d.dt%d" % ("n" if lat >= 0 else "s", abs(int(lat)), level)


def path(lat, lon, level):
    """Where the cell goes: DTED/w073/n44.dt2. Lower case, as TAK apps write it themselves (see the plugin's notes)."""
    return "DTED/%s/%s" % (folder_name(lon), file_name(lat, level))


def title(lat, lon):
    """The cell as people write it: N44 W073."""
    return "%s%02d %s%03d" % ("N" if lat >= 0 else "S", abs(int(lat)), "E" if lon >= 0 else "W", abs(int(lon)))


def _lat(deg, width=2, tenths=False):
    return "%0*d0000%s%s" % (width, abs(deg), ".0" if tenths else "", "N" if deg >= 0 else "S")


def _lon(deg, tenths=False):
    return "%03d0000%s%s" % (abs(deg), ".0" if tenths else "", "E" if deg >= 0 else "W")


def _field(text, width):
    text = "".join(ch if " " <= ch <= "~" else "?" for ch in str(text))[:width]
    return text.ljust(width)


def uhl(lat, lon, level):
    """The User Header Label (3.12 c): 80 ASCII characters."""
    lat_step, lon_step, n_lat, n_lon = shape(level, lat)
    out = ("UHL" + "1" + _lon(lon) + _lat(lat, 3) + "%04d" % (lon_step * 10) + "%04d" % (lat_step * 10) + "NA  " + "U  " + " " * 12
           + "%04d" % n_lon + "%04d" % n_lat + "0" + " " * 24)
    assert len(out) == UHL_LEN
    return out.encode("ascii")


def dsi(lat, lon, level, made=None, system="", comment="", coverage=100):
    """The Data Set Identification record (3.12 d): 648 ASCII characters. made: when the file was made (a time in
    seconds); system: what the heights were collected with or taken from (10 characters of free text); comment: free
    text (156 characters); coverage: how much of the cell has known heights, in percent."""
    lat_step, lon_step, n_lat, n_lon = shape(level, lat)
    yymm = time.strftime("%y%m", time.gmtime(made if made is not None else time.time()))
    partial = "00" if coverage >= 100 else "%02d" % max(1, min(99, int(coverage)))
    parts = [
        "DSI", "U", " " * 2, " " * 27, " " * 26,          # sentinel, unclassified, no release markings, no handling text, reserved
        "DTED%d" % level, "0" * 15, " " * 8,              # series, no reference number, reserved
        "01", "A", "0000", "0000", "0000",                # edition 1, version A; never maintained or merged
        _field("  MESHFU", 8), " " * 16,                  # producer: no country (not a national product), free text
        "PRF89020B", "00", "0005",                        # the specification, no amendment, its date (May 2000)
        "MSL", "WGS84", _field(system, 10), yymm, " " * 22,
        _lat(lat, 2, True), _lon(lon, True),              # origin of the data
        _lat(lat), _lon(lon), _lat(lat + 1), _lon(lon), _lat(lat + 1), _lon(lon + 1), _lat(lat), _lon(lon + 1),   # SW, NW, NE, SE corners
        "0000000.0",                                      # not turned from true north
        "%04d" % (lat_step * 10), "%04d" % (lon_step * 10), "%04d" % n_lat, "%04d" % n_lon, partial,
        " " * 101, " " * 100, _field(comment, 156),
    ]
    out = "".join(parts)
    assert len(out) == DSI_LEN
    return out.encode("ascii")


def acc():
    """The Accuracy record (3.12 e): 2700 ASCII characters. No accuracy is claimed: every figure is "NA"."""
    out = ("ACC" + "NA  " * 4 + " " * 4 + " " + " " * 31 + "00").ljust(ACC_LEN)
    return out.encode("ascii")


def encode(column):
    """One line of longitude as the bytes of its elevations, with what was found in it: (bytes, voids, lowest,
    highest). column: whole meters, south to north (an array('h') or any sequence of integers; None is a void).
    Heights the format cannot hold as elevations (3.11.2) become voids."""
    if isinstance(column, array) and column.typecode == "h" and len(column):
        lo, hi = min(column), max(column)
        if lo >= 0 and hi <= HIGHEST:                 # nothing negative, nothing unknown: sign and magnitude is the number itself
            out = array("h", column)
            if sys.byteorder == "little":
                out.byteswap()
            return out.tobytes(), 0, lo, hi
    words, voids, lo, hi = [], 0, None, None
    for v in column:
        if v is None or v < LOWEST or v > HIGHEST:
            words.append(VOID)
            voids += 1
            continue
        v = int(v)
        words.append(v if v >= 0 else 0x8000 | -v)
        lo = v if lo is None or v < lo else lo
        hi = v if hi is None or v > hi else hi
    out = array("H", words)
    if sys.byteorder == "little":
        out.byteswap()
    return out.tobytes(), voids, lo, hi


def record(index, elevations):
    """One data record (3.12 f): the line of longitude number `index` (from 0, west to east) with its elevations' bytes."""
    body = struct.pack(">BBHHH", SENTINEL, (index >> 16) & 0xFF, index & 0xFFFF, index & 0xFFFF, 0) + elevations
    return body + struct.pack(">I", sum(body) & 0xFFFFFFFF)


def size(level, lat):
    """How many bytes a cell's file has."""
    _, _, n_lat, n_lon = shape(level, lat)
    return HEADER + n_lon * (12 + 2 * n_lat)


def write(fh, lat, lon, level, columns, made=None, system="", comment=""):
    """Write one cell to fh (a file opened "w+b"). columns: for each line of longitude, west to east, its heights in
    whole meters from south to north. Returns {"posts", "voids", "min", "max", "bytes"}. Raises ValueError when the
    lines or their lengths are not the ones the level and the latitude ask for."""
    lat, lon = check_cell(lat, lon)
    lat_step, lon_step, n_lat, n_lon = shape(level, lat)
    fh.write(uhl(lat, lon, level))
    fh.write(dsi(lat, lon, level, made, system, comment))
    fh.write(acc())
    voids, lo, hi, count = 0, None, None, 0
    for j, column in enumerate(columns):
        if j >= n_lon or len(column) != n_lat:
            raise ValueError("A level %d cell at this latitude has %d lines of %d posts." % (level, n_lon, n_lat))
        data, v, a, b = encode(column)
        voids += v
        if a is not None:
            lo = a if lo is None or a < lo else lo
            hi = b if hi is None or b > hi else hi
        fh.write(record(j, data))
        count += 1
    if count != n_lon:
        raise ValueError("A level %d cell at this latitude has %d lines of %d posts." % (level, n_lon, n_lat))
    posts = n_lat * n_lon
    if voids:                                         # a cell with unknown heights says how much of it is known (the DSI's partial cell indicator)
        end = fh.tell()
        fh.seek(UHL_LEN)
        fh.write(dsi(lat, lon, level, made, system, comment, coverage=min(99, (posts - voids) * 100 // posts)))
        fh.seek(end)
    return {"posts": posts, "voids": voids, "min": lo, "max": hi, "bytes": HEADER + n_lon * (12 + 2 * n_lat)}
