"""Coverage to TAK: from one coverage estimate (a picture, its bounds, its list of colors) to what a TAK app opens.

Plain functions, no MeshFu in them and nothing but Python's own library: the picture is read here (a PNG as the
Coverage plugin writes it), turned into areas by signal level, and written as a KML file inside a KMZ inside a TAK data
package.

Why areas and not the picture itself. A KMZ can carry a picture laid on the map (a KML ground overlay) or shapes.
  - ATAK opens both: a KMZ whose KML has a GroundOverlay is taken as an image overlay (atak-civ, ImportGRGSort.java:
    `KmzLayerInfoSpi.containsTag(file, "GroundOverlay")`), one with shapes as a file overlay (ImportKMZSort.java: "Skip
    KMZ files with no vector elements"; in its strict mode it requires "a single doc.kml in the top level zip folder").
  - WinTAK opens both (WinTAK 5.2 user manual: "Imported overlay files, such as KML, KMZ, LPT, DRW, GPX, GML and
    Shapefiles, will be accessible under the File Overlays category"; image overlay KMZ files are listed apart).
  - iTAK: "Import and display of KML, KMZ, GeoPDF overlays" (its App Store page). Nothing public found says that it
    draws the picture of a ground overlay.
So the overlay is shapes, written the plainest way every KML reader takes: one Document, styles first, then one
Placemark for each area with one outer ring. No folders, no nested documents, no multi-part shapes, no rings inside
rings (an area with a gap in it is cut into pieces that have none). It is also much smaller than the picture.

The areas follow a grid laid over the picture (a block of pixels is one cell), so their edges are steps: the estimate
is no finer than that, and neighbors meet exactly, with no gaps and no overlaps between levels."""
import colorsys, io, math, struct, time, zipfile, zlib
from itertools import accumulate
from xml.sax.saxutils import escape, quoteattr

MOST_PICTURE = 4 * 1024 * 1024                    # bytes of one picture read
MOST_PIXELS = 700_000                             # and its size (the Coverage plugin's largest is 420 by 640)
CELLS = (96, 72, 48, 32, 24)                      # cells along the picture's longer side: the finest grid that stays within the limits is used
MOST_POLYGONS, MOST_POINTS = 400, 12_000          # areas in one overlay, and corner points in all of them
MOST_PACKAGE = 1024 * 1024                        # bytes of one data package
OUTLINE_CELLS, OUTLINE_POINTS = 64, 60            # the grid an outline is traced on, and the most corner points it keeps
MOST_LISTED = 30                                  # nodes named one by one in a legend
FILL = 0x80                                       # how solid an area is drawn (0 to 255)
PNG = b"\x89PNG\r\n\x1a\n"

# what the Coverage plugin calls its signal levels, in plain words: (an area's name, the same inside a sentence)
LEVELS = {"edge": ("Edge of coverage", "edge of coverage, the weakest signal that may still get through"), "fair": ("Fair signal", "fair signal"),
          "good": ("Good signal", "good signal"), "strong": ("Strong signal", "strong signal"), "very strong": ("Very strong signal", "very strong signal")}
NOT_MEASURED = "This is an estimate from the terrain, not a measurement."
NOT_KNOWN = "Trees, buildings and antenna placement are not known."


class OverlayError(Exception):
    pass


# ---- the picture
def read_png(data):
    """A PNG as the Coverage plugin writes it (8 bits each of red, green, blue and opacity, not interlaced):
    (width, height, rows), each row width * 4 bytes."""
    if not isinstance(data, (bytes, bytearray)) or len(data) > MOST_PICTURE or bytes(data[:8]) != PNG:
        raise OverlayError("The coverage picture is not a PNG file of a size this plugin reads.")
    pos, parts, head = 8, [], None
    while pos + 12 <= len(data):
        (n,) = struct.unpack(">I", data[pos:pos + 4])
        kind, body = bytes(data[pos + 4:pos + 8]), data[pos + 8:pos + 8 + n]
        if len(body) < n:
            break
        pos += 12 + n
        if kind == b"IHDR" and n == 13:
            head = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            parts.append(bytes(body))
        elif kind == b"IEND":
            break
    if not head or not parts:
        raise OverlayError("The coverage picture is damaged.")
    width, height, depth, color, _, _, lace = head
    if depth != 8 or color != 6 or lace != 0:
        raise OverlayError("The coverage picture is not in the form the Coverage estimate plugin writes.")
    if width < 1 or height < 1 or width * height > MOST_PIXELS:
        raise OverlayError("The coverage picture is too large (%d by %d)." % (width, height))
    stride = width * 4
    z = zlib.decompressobj()
    try:
        raw = z.decompress(b"".join(parts), height * (stride + 1))        # never more than the picture's own size
    except zlib.error:
        raise OverlayError("The coverage picture is damaged.")
    if len(raw) != height * (stride + 1) or z.unconsumed_tail:
        raise OverlayError("The coverage picture is damaged.")
    rows, prev = [], bytes(stride)
    for y in range(height):
        p = y * (stride + 1)
        kind, line = raw[p], bytearray(raw[p + 1:p + 1 + stride])
        if kind == 1:                             # each byte is written as its difference from the pixel before
            for c in range(4):
                line[c::4] = bytes(accumulate(line[c::4], lambda a, b: (a + b) & 255))
        elif kind == 2:                           # ... from the row above
            line = bytearray((a + b) & 255 for a, b in zip(line, prev))
        elif kind == 3:                           # ... from the mean of the two
            for i in range(stride):
                line[i] = (line[i] + (((line[i - 4] if i >= 4 else 0) + prev[i]) >> 1)) & 255
        elif kind == 4:                           # ... from whichever of left, above and upper left is nearest their trend
            for i in range(stride):
                a, b, c = (line[i - 4], prev[i], prev[i - 4]) if i >= 4 else (0, prev[i], 0)
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        elif kind != 0:
            raise OverlayError("The coverage picture is damaged.")
        prev = bytes(line)
        rows.append(prev)
    return width, height, rows


def rgb(color):
    """(red, green, blue) of a color written #rrggbb."""
    text = str(color or "").lstrip("#")
    try:
        if len(text) != 6:
            raise ValueError
        return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    except ValueError:
        raise OverlayError("The estimate's list of colors has a color this plugin cannot read.")


def color_word(color):
    """A color's name in one or two plain words, for the legend."""
    r, g, b = rgb(color)
    hue, sat, val = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    if sat < 0.15:
        return "White" if val > 0.85 else "Black" if val < 0.2 else "Gray"
    for upto, word in ((15, "Red"), (40, "Orange"), (65, "Yellow"), (95, "Yellow-green"), (165, "Green"), (200, "Blue-green"), (260, "Blue"), (290, "Purple"), (335, "Pink")):
        if hue * 360 < upto:
            return word
    return "Red"


def grid_of(width, height, rows, colors, edge_alpha, cells):
    """The picture as a coarse grid of signal levels: (grid, block), grid[y][x] 0 for not covered or 1.. for the
    legend's entries, weakest first; block is how many pixels a cell is wide and high. A pixel is covered from the
    edge's opacity up and has the level of the legend color nearest its own; a cell is covered when more than half of
    it is, and then has the level most of its covered pixels have (the weaker one when two are equal)."""
    block = max(1, math.ceil(max(width, height) / max(1, cells)))
    gw, gh, n = math.ceil(width / block), math.ceil(height / block), len(colors)
    seen = {}

    def level(v):                                 # one pixel, as struct reads its four bytes
        r, g, b, a = v & 255, (v >> 8) & 255, (v >> 16) & 255, v >> 24
        if a < edge_alpha or not n:
            return 0
        return 1 + min(range(n), key=lambda i: (r - colors[i][0]) ** 2 + (g - colors[i][1]) ** 2 + (b - colors[i][2]) ** 2)
    unpack = struct.Struct("<%dI" % width).unpack
    grid = []
    for gy in range(gh):
        counts = [[0] * (n + 1) for _ in range(gw)]
        for y in range(gy * block, min(height, gy * block + block)):
            for x, v in enumerate(unpack(rows[y])):
                c = seen.get(v)
                if c is None:
                    c = seen[v] = level(v)
                counts[x // block][c] += 1
        line = []
        for cnt in counts:
            total = sum(cnt)
            line.append(0 if (total - cnt[0]) * 2 <= total else max(range(1, n + 1), key=lambda c: (cnt[c], -c)))
        grid.append(line)
    return grid, block


# ---- from cells to areas
def components(cells):
    """The connected parts of a set of cells (y, x); cells touching only at a corner are not connected."""
    left, out = set(cells), []
    while left:
        start = left.pop()
        part, todo = {start}, [start]
        while todo:
            y, x = todo.pop()
            for q in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if q in left:
                    left.discard(q)
                    part.add(q)
                    todo.append(q)
        out.append(part)
    return out


def enclosed(part):
    """The cells a connected part closes in on every side (the gaps in it): those not in it that cannot be reached from
    outside it by moving up, down, left or right."""
    y0, y1 = min(c[0] for c in part) - 1, max(c[0] for c in part) + 1
    x0, x1 = min(c[1] for c in part) - 1, max(c[1] for c in part) + 1
    seen, todo = {(y0, x0)}, [(y0, x0)]
    while todo:
        y, x = todo.pop()
        for q in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if y0 <= q[0] <= y1 and x0 <= q[1] <= x1 and q not in part and q not in seen:
                seen.add(q)
                todo.append(q)
    return {(y, x) for y in range(y0 + 1, y1) for x in range(x0 + 1, x1) if (y, x) not in part and (y, x) not in seen}


def pieces(cells):
    """A set of cells as connected pieces none of which closes in a gap: a piece with a gap is cut in two along the
    gap's top row, as often as needed. Each piece then has one simple outer edge and nothing inside it to leave out."""
    out, todo = [], [set(cells)]
    while todo:
        for part in components(todo.pop()):
            gaps = enclosed(part)
            if not gaps:
                out.append(part)
                continue
            top = min(gaps)[0]
            todo.append({c for c in part if c[0] <= top})
            todo.append({c for c in part if c[0] > top})
    return out


def ring_of(piece):
    """The outer edge of one piece from pieces(), as corner points (x, y) on the grid's lines: closed (the first point
    is not repeated), going counterclockwise on a map with north up, with no point in the middle of a straight run."""
    nxt = {}
    edges = 0
    for (y, x) in piece:                          # each side with no neighbor is part of the edge, walked with the piece on the right
        if (y - 1, x) not in piece:
            nxt[(x, y)] = (x + 1, y); edges += 1
        if (y, x + 1) not in piece:
            nxt[(x + 1, y)] = (x + 1, y + 1); edges += 1
        if (y + 1, x) not in piece:
            nxt[(x + 1, y + 1)] = (x, y + 1); edges += 1
        if (y, x - 1) not in piece:
            nxt[(x, y + 1)] = (x, y); edges += 1
    start = min(nxt)
    ring, p = [start], nxt[start]
    while p != start and len(ring) <= edges:
        ring.append(p)
        p = nxt[p]
    if len(ring) != edges or len(nxt) != edges:   # not one simple edge: not a piece as pieces() makes them
        raise OverlayError("The coverage picture could not be turned into areas.")
    kept = [q for i, q in enumerate(ring) if (q[0] - ring[i - 1][0]) * (ring[(i + 1) % edges][1] - q[1]) != (q[1] - ring[i - 1][1]) * (ring[(i + 1) % edges][0] - q[0])]
    return kept[::-1]


def areas(grid):
    """Every level's areas: [(level, ring)], weakest level first."""
    out = []
    for lv in sorted({c for row in grid for c in row if c}):
        for piece in pieces({(y, x) for y, row in enumerate(grid) for x, c in enumerate(row) if c == lv}):
            out.append((lv, ring_of(piece)))
    return out


def trace(width, height, rows, colors, edge_alpha):
    """The picture as areas on the finest grid that stays within the limits: {"grid", "block", "areas"}."""
    for cells in CELLS:
        grid, block = grid_of(width, height, rows, colors, edge_alpha, cells)
        found = areas(grid)
        if len(found) <= MOST_POLYGONS and sum(len(r) for _, r in found) <= MOST_POINTS:
            return {"grid": grid, "block": block, "areas": found}
    raise OverlayError("The coverage picture has too many separate patches to draw as areas on a TAK map.")


def place(ring, bounds, width, height, block):
    """A ring's grid corners as (longitude, latitude). The picture's edges lie on the bounds, north up."""
    west, south, east, north = bounds
    return [(round(west + min(x * block, width) / width * (east - west), 6), round(north - min(y * block, height) / height * (north - south), 6)) for x, y in ring]


def simplify(ring, most, slack=0.75):
    """A closed ring with fewer corners: those nearer than `slack` (in the ring's own units) to the line between their
    neighbors that stay are dropped, with more slack until no more than `most` are left."""
    def far(pts, a, b):                           # the point between a and b farthest from the line through them
        (x1, y1), (x2, y2) = pts[a], pts[b]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy) or 1.0
        best, at = -1.0, a
        for i in range(a + 1, b):
            d = abs(dy * (pts[i][0] - x1) - dx * (pts[i][1] - y1)) / length if (dx or dy) else math.hypot(pts[i][0] - x1, pts[i][1] - y1)
            if d > best:
                best, at = d, i
        return best, at
    if len(ring) <= 4:
        return list(ring)
    # opened at two corners far apart, each half is thinned on its own
    first = max(range(len(ring)), key=lambda i: (ring[i][0] - ring[0][0]) ** 2 + (ring[i][1] - ring[0][1]) ** 2)
    pts = list(ring) + [ring[0]]
    while True:
        keep, todo = {0, first, len(pts) - 1}, [(0, first), (first, len(pts) - 1)]
        while todo:
            a, b = todo.pop()
            if b - a < 2:
                continue
            d, at = far(pts, a, b)
            if d > slack:
                keep.add(at)
                todo.extend(((a, at), (at, b)))
        out = [pts[i] for i in sorted(keep)][:-1]
        if len(out) <= most or slack > 64:
            return out
        slack *= 1.5


def outline(grid, at=None):
    """The edge of the largest connected covered area (the one a given cell (y, x) is in, if it is covered), gaps in it
    filled: (ring of grid corners, whether it touches the picture's edge), or None when nothing is covered."""
    covered = {(y, x) for y, row in enumerate(grid) for x, c in enumerate(row) if c}
    if not covered:
        return None
    parts = components(covered)
    part = next((p for p in parts if at in p), None) or max(parts, key=lambda p: (len(p), -min(p)[0], -min(p)[1]))
    part = part | enclosed(part)
    cut = any(y == 0 or x == 0 or y == len(grid) - 1 or x == len(grid[0]) - 1 for y, x in part)
    return simplify(ring_of(part), OUTLINE_POINTS), cut


# ---- words
def when(t):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(t))


def number(v):
    """A figure as a person writes it: 2, 2.5, 21."""
    return ("%.1f" % float(v)).rstrip("0").rstrip(".")


def clean(text, most=80):
    """A name as it can stand in a file a TAK app reads: one line, without the characters XML does not allow (names
    come from anyone on the mesh)."""
    text = "".join(ch for ch in str(text or "") if ch in "\t\n\r" or (ord(ch) >= 32 and not 0x7F <= ord(ch) <= 0x9F and not 0xD800 <= ord(ch) <= 0xDFFF and ord(ch) not in (0xFFFE, 0xFFFF)))
    return " ".join(text.split())[:most]


def file_part(text, most=40):
    """A name as part of a file's name: letters, digits, dashes and underscores."""
    out = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "-_") else "_" for ch in clean(text, most)).strip("_")
    while "__" in out:
        out = out.replace("__", "_")
    return out


def levels_of(legend):
    """The legend's entries as the overlay names them: [{"name", "words", "color", "color_word"}], weakest first."""
    out = []
    for e in legend:
        label = clean(e.get("label"), 40) or "Level %d" % (len(out) + 1)
        name, words = LEVELS.get(label.lower(), (label[:1].upper() + label[1:], label))
        out.append({"name": name, "words": words, "color": e.get("color"), "color_word": color_word(e.get("color"))})
    return out


def assumed(n):
    return "antenna %s m above the ground, %s dBm transmit power, %s dBi antenna gain" % (number(n["height_m"]), number(n["power_dbm"]), number(n["gain_dbi"]))


def receiver(settings):
    return "Assumed for the receiver: %s m above the ground, %s dBi antenna gain, the %s preset, %s MHz." % (
        number(settings["receiver_height_m"]), number(settings["receiver_gain_dbi"]), clean(settings["preset"], 30), number(settings["mhz"]))


def title_of(nodes):
    """What an estimate is of, in a few words: the node's name, or how many nodes."""
    return nodes[0]["name"] if len(nodes) == 1 else "%d nodes" % len(nodes)


def legend_lines(result, nodes, levels, whole=True):
    """The legend in plain words, one sentence or two to a line: what each color means, the nodes, the height and power
    assumed, the receiver assumed, how far and when it was worked out, and that it is an estimate. nodes: the result's
    own, each with a name (and "approximate": about how many meters off the node says its position may be)."""
    one = len(nodes) == 1
    lines = ["Estimated mesh coverage of %s." % nodes[0]["name"] if one else "Estimated mesh coverage of %d nodes: the best signal from any of them." % len(nodes)]
    lines += ["%s: %s." % (lv["color_word"], lv["words"]) for lv in levels]
    lines.append("No color inside the frame: no coverage expected there. Outside the frame nothing was estimated.")
    # an estimate of a stretch of map does not say which height it used for a node that reports its altitude
    higher = "" if result.get("kind") == "node" else " If the node reports that it stands higher above the land, that height was used instead." if one else \
        " Where a node reports that it stands higher above the land, that height was used instead."
    if one:
        lines.append("Assumed for %s: %s.%s" % (nodes[0]["name"], assumed(nodes[0]), higher))
        if not nodes[0].get("known_hw"):
            lines.append("Its hardware is not known, so typical figures were used.")
    else:
        lines.append("Assumed for each node (antenna height above the ground, transmit power, antenna gain):")
        lines += ["%s: %s m, %s dBm, %s dBi%s." % (n["name"], number(n["height_m"]), number(n["power_dbm"]), number(n["gain_dbi"]), "" if n.get("known_hw") else " (hardware not known: typical figures)")
                  for n in nodes[:MOST_LISTED]]
        if len(nodes) == MOST_LISTED + 1:
            lines.append("And 1 more node.")
        elif len(nodes) > MOST_LISTED:
            lines.append("And %d more nodes." % (len(nodes) - MOST_LISTED))
        if higher:
            lines.append(higher.strip())
    lines.append(receiver(result["settings"]))
    for n in nodes[:MOST_LISTED]:
        if n.get("approximate"):
            lines.append("The position of %s is approximate (within about %d m), as the node reports it." % (n["name"], n["approximate"]))
    flat = int(result.get("no_terrain") or 0)
    if flat:
        lines.append("No elevation data for this node: flat land was assumed." if one else "No elevation data for 1 of the nodes: flat land was assumed around it." if flat == 1
                     else "No elevation data for %d of the nodes: flat land was assumed around them." % flat)
    lines.append("Estimated out to %s km from %s." % (number(result["range_km"]), "the node" if one else "each node"))
    if not whole:
        lines.append("The frame is the stretch of map the estimate was made for: the signal may reach beyond it.")
    lines.append("Computed %s." % when(result["t"]))
    lines.append("%s %s" % (NOT_MEASURED, NOT_KNOWN))
    lines.append("From MeshFu, Coverage estimate.")
    return lines


# ---- the files
def kml_color(color, alpha=255):
    r, g, b = rgb(color)
    return "%02x%02x%02x%02x" % (alpha, b, g, r)  # KML writes opacity, blue, green, red


def coordinates(points, close=True):
    pts = list(points) + ([points[0]] if close else [])
    return " ".join("%.6f,%.6f,0" % (lon, lat) for lon, lat in pts)


def kml(name, lines, levels, shapes, bounds, short):
    """The overlay as KML: one flat Document with the styles, a legend point at the frame's northwest corner, every
    area (level index from 1, ring of (lon, lat)) and the frame. short: the few words each area carries."""
    west, south, east, north = bounds
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
           "<name>%s</name><description>%s</description>" % (escape(name), escape("\n".join(lines)))]
    for i, lv in enumerate(levels, 1):            # the edge line has the fill's own color, for a reader that draws it anyway
        out.append('<Style id="level%d"><LineStyle><color>%s</color><width>1</width></LineStyle><PolyStyle><color>%s</color><fill>1</fill><outline>0</outline></PolyStyle></Style>'
                   % (i, kml_color(lv["color"], FILL), kml_color(lv["color"], FILL)))
    out.append('<Style id="frame"><LineStyle><color>ff808080</color><width>2</width></LineStyle></Style>')
    out.append("<Placemark><name>%s</name><description>%s</description><Point><coordinates>%.6f,%.6f,0</coordinates></Point></Placemark>"
               % (escape("Legend: " + name), escape("\n".join(lines)), west, north))
    for lv, ring in shapes:
        out.append("<Placemark><name>%s</name><description>%s</description><styleUrl>#level%d</styleUrl><Polygon><outerBoundaryIs><LinearRing><coordinates>%s</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark>"
                   % (escape(levels[lv - 1]["name"]), escape("%s (%s). %s" % (levels[lv - 1]["name"], levels[lv - 1]["color_word"].lower(), short)), lv, coordinates(ring)))
    frame = [(west, north), (east, north), (east, south), (west, south)]
    out.append("<Placemark><name>Limit of the estimate</name><description>%s</description><styleUrl>#frame</styleUrl><LineString><coordinates>%s</coordinates></LineString></Placemark>"
               % (escape("Outside this frame nothing was estimated. " + short), coordinates(frame)))
    out.append("</Document></kml>\n")
    return "".join(out).encode("utf-8")


def _zip(entries, t):
    """A zip of (name, bytes) pairs whose bytes depend only on what is in it: the same estimate gives the same file."""
    stamp = time.gmtime(max(float(t or 0), 315619200))[:6]                # zip files cannot say a time before 1980
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
    return buf.getvalue()


def kmz(doc, t):
    """A KMZ: the KML as doc.kml, the one name every reader looks for."""
    return _zip([("doc.kml", doc)], t)


def package(uid, name, remarks, inner_name, inner, t):
    """A TAK data package (a zip with MANIFEST/manifest.xml, as ATAK writes them) holding one file."""
    entry = "coverage/" + inner_name
    manifest = ('<MissionPackageManifest version="2"><Configuration><Parameter name="uid" value=%s/><Parameter name="name" value=%s/><Parameter name="remarks" value=%s/></Configuration>'
                '<Contents><Content ignore="false" zipEntry=%s/></Contents></MissionPackageManifest>' % (quoteattr(uid), quoteattr(name), quoteattr(remarks), quoteattr(entry)))
    return _zip([("MANIFEST/manifest.xml", manifest.encode("utf-8")), (entry, inner)], t)


def build(result, nodes, picture, uid, whole=True):
    """Everything made from one estimate: {"name", "file", "kmz", "kmz_name", "package", "polygons", "points", "block",
    "lines", "levels", "shapes", "rings", "grid", "size"}. result: as the Coverage plugin's service gives it; nodes: its nodes, each with
    a name; picture: the PNG's bytes."""
    levels = levels_of(result.get("legend") or [])
    if not levels:
        raise OverlayError("The estimate comes without its list of colors.")
    bounds = [float(b) for b in result["bounds"]]
    if not (-180 <= bounds[0] < bounds[2] <= 180 and -90 <= bounds[1] < bounds[3] <= 90):
        raise OverlayError("The estimate's bounds are not valid map coordinates.")
    width, height, rows = read_png(picture)
    traced = trace(width, height, rows, [rgb(lv["color"]) for lv in levels], int(result.get("edge_alpha") or 1))
    shapes = [(lv, place(ring, bounds, width, height, traced["block"])) for lv, ring in traced["areas"]]
    what = title_of(nodes)
    name = "Coverage estimate: " + what
    lines = legend_lines(result, nodes, levels, whole)
    short = "Estimated mesh coverage of %s, computed %s. %s" % (what, when(result["t"]), NOT_MEASURED)
    doc = kml(name, lines, levels, shapes, bounds, short)
    stem = "Coverage_" + (file_part(what) or "estimate")
    inner = kmz(doc, result["t"])
    pack = package(uid, name, "Computed %s. %s" % (when(result["t"]), NOT_MEASURED), stem + ".kmz", inner, result["t"])
    if len(pack) > MOST_PACKAGE:
        raise OverlayError("The overlay is larger than this plugin shares (%d KB at most)." % (MOST_PACKAGE // 1024))
    return {"name": name, "file": stem.replace("_", " ") + ".zip", "kmz": inner, "kmz_name": stem + ".kmz", "package": pack, "polygons": len(shapes),
            "points": sum(len(r) for _, r in shapes), "block": traced["block"], "lines": lines, "levels": levels, "shapes": shapes, "rings": traced["areas"],
            "grid": traced["grid"], "size": (width, height)}


def outline_of(result, picture, node):
    """One node's outline from its estimate: {"ring" [(lon, lat)], "cut"} or None when nothing is covered. node: its
    {lat, lon}, to find the covered area it stands in."""
    levels = levels_of(result.get("legend") or [])
    bounds = [float(b) for b in result["bounds"]]
    width, height, rows = read_png(picture)
    grid, block = grid_of(width, height, rows, [rgb(lv["color"]) for lv in levels], int(result.get("edge_alpha") or 1), OUTLINE_CELLS)
    west, south, east, north = bounds
    at = None
    if west < node["lon"] < east and south < node["lat"] < north:
        at = (int((north - node["lat"]) / (north - south) * height) // block, int((node["lon"] - west) / (east - west) * width) // block)
    found = outline(grid, at)
    if not found:
        return None
    return {"ring": place(found[0], bounds, width, height, block), "cut": found[1]}


def outline_remarks(result, node, cut=False):
    """What a TAK user reads on a node's outline. cut: the covered area runs to the edge of the estimate."""
    text = ("Estimated mesh coverage of %s: the outline of its largest covered area. Places inside the line may still have no coverage, and smaller covered patches outside it are not drawn. "
            "Assumed: %s. %s Estimated out to %s km%s Computed %s. %s %s" % (
                node["name"], assumed(node), receiver(result["settings"]), number(result["range_km"]), ": the signal may reach farther where the line runs along that limit." if cut else ".",
                when(result["t"]), NOT_MEASURED, NOT_KNOWN))
    return text[:1000]


def preview(made):
    """What the page draws to show an overlay before it is handed over: the areas as corner points in the picture's own
    pixels (north up), with their levels' names and colors."""
    width, height = made["size"]
    b = made["block"]
    return {"width": width, "height": height, "levels": [{"name": lv["name"], "color": lv["color"], "color_word": lv["color_word"]} for lv in made["levels"]],
            "areas": [[lv, [[min(x * b, width), min(y * b, height)] for x, y in ring]] for lv, ring in made["rings"]]}
