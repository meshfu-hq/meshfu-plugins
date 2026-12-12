"""Map sheets made here, with no print service: MeshFu's own base map (and picture overlays) at a true scale, on Letter
or A4, as a PDF. Each sheet has a title, the date, a latitude and longitude grid with labels, a north arrow, a scale
bar, the scale, the centre's position in latitude and longitude and in UTM and MGRS, and the map's attribution. A route
is drawn with its stops numbered and is split over as many sheets as it crosses.

The map is Web Mercator, as tile maps are: north is up and the grid's lines are straight. The scale is true at each
sheet's centre (Mercator stretches slightly towards a sheet's top and bottom, about 0.5% over a sheet at 1:24,000).
No magnetic declination is printed: there is no model of the earth's field here, so north is true north.

`tile(layer_id, z, x, y)` gives a tile's bytes or None: the plugin passes MeshFu's own (ctx.layer_tile).

Contour lines, when chosen, come from the Contour lines plugin (its "lines" service, as lines in latitude and
longitude) and are drawn here: thin brown lines, every fifth thicker, heights written along some of them, and the
contour interval beside the scale.
"""
import bisect, io, math, time

from PIL import Image, ImageDraw, ImageFont

DPI = 150
PAPERS = {"letter": (8.5, 11.0), "a4": (8.2677, 11.6929)}
MARGIN, HEAD, FOOT = 0.4, 0.55, 0.95                # inches: around the page, the title above the map, the notes below
EARTH = 6378137.0
TILE = 256
MAX_SHEETS = 40
MAX_ZOOM = 18


class SheetError(Exception):
    pass


# ---- Web Mercator
def to_px(lat, lon, z):
    """A position -> world pixel at zoom z."""
    n = TILE * 2 ** z
    lat = max(-85.0511, min(85.0511, lat))
    s = math.sin(math.radians(lat))
    return (lon + 180) / 360 * n, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n


def from_px(x, y, z):
    n = TILE * 2 ** z
    lon = x / n * 360 - 180
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lat, lon


def ground_per_px(lat, z):
    """Metres on the ground per world pixel at zoom z, at a latitude."""
    return 2 * math.pi * EARTH * math.cos(math.radians(lat)) / (TILE * 2 ** z)


# ---- UTM and MGRS (WGS 84), for the notes under the map
def utm(lat, lon):
    """(zone, band, easting, northing) of a position."""
    a, f, k0 = EARTH, 1 / 298.257223563, 0.9996
    e2 = f * (2 - f)
    ep2 = e2 / (1 - e2)
    zone = int((lon + 180) / 6) + 1
    if 56 <= lat < 64 and 3 <= lon < 12:
        zone = 32
    if 72 <= lat < 84 and lon >= 0:
        zone = 31 if lon < 9 else 33 if lon < 21 else 35 if lon < 33 else 37 if lon < 42 else zone
    lon0 = math.radians((zone - 1) * 6 - 180 + 3)
    phi, lam = math.radians(lat), math.radians(lon)
    n = a / math.sqrt(1 - e2 * math.sin(phi) ** 2)
    t, c = math.tan(phi) ** 2, ep2 * math.cos(phi) ** 2
    A = math.cos(phi) * (lam - lon0)
    m = a * ((1 - e2 / 4 - 3 * e2 ** 2 / 64 - 5 * e2 ** 3 / 256) * phi - (3 * e2 / 8 + 3 * e2 ** 2 / 32 + 45 * e2 ** 3 / 1024) * math.sin(2 * phi)
             + (15 * e2 ** 2 / 256 + 45 * e2 ** 3 / 1024) * math.sin(4 * phi) - (35 * e2 ** 3 / 3072) * math.sin(6 * phi))
    x = k0 * n * (A + (1 - t + c) * A ** 3 / 6 + (5 - 18 * t + t * t + 72 * c - 58 * ep2) * A ** 5 / 120) + 500000
    y = k0 * (m + n * math.tan(phi) * (A * A / 2 + (5 - t + 9 * c + 4 * c * c) * A ** 4 / 24 + (61 - 58 * t + t * t + 600 * c - 330 * ep2) * A ** 6 / 720))
    if lat < 0:
        y += 10000000
    band = "CDEFGHJKLMNPQRSTUVWXX"[max(0, min(20, int((lat + 80) // 8)))]
    return zone, band, x, y


def mgrs(lat, lon):
    zone, band, x, y = utm(lat, lon)
    cols = ("ABCDEFGH", "JKLMNPQR", "STUVWXYZ")[(zone - 1) % 3]
    rows = "ABCDEFGHJKLMNPQRSTUV"
    col = cols[int(x // 100000) - 1]
    row = rows[(int((y % 2000000) // 100000) + (5 if zone % 2 == 0 else 0)) % 20]
    return "%d%s %s%s %05d %05d" % (zone, band, col, row, int(x % 100000), int(y % 100000))


# ---- the page
def _font(size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                                   # an older Pillow: its small fixed font
        return ImageFont.load_default()


def layout(paper, orient):
    """Page and map frame in pixels: (page w, page h, frame box (x0, y0, x1, y1))."""
    w, h = PAPERS.get(paper, PAPERS["letter"])
    if orient == "landscape":
        w, h = h, w
    pw, ph = round(w * DPI), round(h * DPI)
    m, head, foot = round(MARGIN * DPI), round(HEAD * DPI), round(FOOT * DPI)
    return pw, ph, (m, m + head, pw - m, ph - m - foot)


def frame_ground(paper, orient, scale):
    """The ground width and height (metres) a sheet's map frame covers."""
    _w, _h, (x0, y0, x1, y1) = layout(paper, orient)
    per = scale * 0.0254 / DPI                           # metres on the ground for one dot on the page
    return (x1 - x0) * per, (y1 - y0) * per


def _nice(step_deg):
    """A tidy grid spacing in degrees near step_deg: minutes for close-up sheets, degrees for wide ones."""
    for s in (1 / 120, 1 / 60, 2 / 60, 5 / 60, 10 / 60, 15 / 60, 30 / 60, 1, 2, 5):
        if s >= step_deg:
            return s
    return 10


def _dm(v, pos, neg):
    h = pos if v >= 0 else neg
    d, tenths = divmod(round(abs(v) * 600), 600)        # rounded whole, then split: 77.99999999999999 is 78°00', not 77°00'
    return "%d°%02d'%s" % (d, tenths // 10, h) if tenths % 10 == 0 else "%d°%04.1f'%s" % (d, tenths / 10, h)


# ---- contour lines (from the Contour lines plugin), drawn as on a topographic map
LINE_BROWN = (176, 120, 76)
LABEL_BROWN = (122, 78, 42)
SS = 3                                      # contour lines are drawn three times larger and shrunk: smooth and thin


def contour_zoom(z):
    """The contour tiles to use for a sheet drawn from picture tiles at zoom z. Vector tiles are made to be shown
    512 dots wide, so they match picture tiles one zoom higher. Contournado's tiles at 12 hold the 100 ft lines only,
    from 13 every 20 ft: so 1:24,000 and 1:50,000 sheets get the 20 ft lines and 1:100,000 sheets the 100 ft ones."""
    return max(9, min(14, z - 1))


def _fit(d, text, width, size):
    """A font size at which text fits a width (smaller, then cut short)."""
    for s in range(size, 10, -1):
        f = _font(s)
        if d.textlength(text, font=f) <= width:
            return text, f
    while text and d.textlength(text + "…", font=f) > width:
        text = text[:-1]
    return text + "…", f


def _label_spots(pts, length, every, fw, fh):
    """Where a label `length` dots long fits on a line (frame dots): nearly straight stretches inside the frame, about
    `every` dots apart. Yields (x, y, angle in degrees, kept upright)."""
    cum = [0.0]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        cum.append(cum[-1] + math.hypot(x1 - x0, y1 - y0))
    total = cum[-1]

    def at(s):
        i = max(1, min(len(cum) - 1, bisect.bisect_left(cum, s)))
        seg = cum[i] - cum[i - 1] or 1
        t = (s - cum[i - 1]) / seg
        (x0, y0), (x1, y1) = pts[i - 1], pts[i]
        return x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, i
    s = length / 2 + 10
    while s + length / 2 + 10 < total:
        ax, ay, ia = at(s - length / 2)
        bx, by, ib = at(s + length / 2)
        chord = math.hypot(bx - ax, by - ay)
        ok = chord > 0.92 * length
        if ok:
            for x, y in pts[ia:ib]:                                # the points between: close to the straight line
                if abs((bx - ax) * (ay - y) - (ax - x) * (by - ay)) / chord > 2.5:
                    ok = False
                    break
        cx, cy = (ax + bx) / 2, (ay + by) / 2
        if ok and length / 2 + 12 < cx < fw - length / 2 - 12 and length / 2 + 12 < cy < fh - length / 2 - 12:
            ang = math.degrees(math.atan2(by - ay, bx - ax))
            ang = ang - 180 if ang > 90 else ang + 180 if ang < -90 else ang
            yield cx, cy, ang
            s += every
        else:
            s += 30


def draw_contours(img, got, project, metric, scale=24000):
    """Draws the contour lines of the Contour lines plugin's answer `got` on the map picture `img` (the frame), with
    the heights on some of them as the plugin's settings choose (in feet, or in metres rounded). project(lat, lon)
    gives a frame position. The smaller the scale, the wider the interval, as on printed topographic maps: 20 ft at
    1:24,000, every other line (40 ft) at 1:50,000, so steep ground doesn't turn solid brown. Returns the note for
    under the map."""
    fw, fh = img.size
    lines = got.get("lines") or []
    if not lines:
        return "Contour lines: none in this area." if got.get("covered") else "Contour lines: none are kept on this server for this area."
    interval = int(got.get("interval_ft") or 0)
    every = interval * max(1, round(20 * scale / 24000 / interval)) if interval else 0
    if every > interval:                                               # every fifth line drawn is still the thicker one
        lines = [dict(l, idx=l["ele"] % (every * 5) == 0) for l in lines if l["ele"] % every == 0]
        interval = every
    step = got.get("step") or {}
    step_ft, step_m = int(step.get("ft") or 100), int(step.get("m") or 50)
    mask = Image.new("L", (fw * SS, fh * SS), 0)
    dm = ImageDraw.Draw(mask)
    drawn = []
    for l in lines:
        pts = [project(lat, lon) for lon, lat in l["coords"]]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        if max(xs) < -5 or min(xs) > fw + 5 or max(ys) < -5 or min(ys) > fh + 5 or len(pts) < 2:
            continue
        big = [(x * SS, y * SS) for x, y in pts]
        if l.get("idx"):                                                 # about 0.28 mm on paper; the others 0.17 mm
            dm.line(big, fill=255, width=5, joint="curve")
        else:
            dm.line(big, fill=255, width=3)
        drawn.append((l, pts))
    # heights: in feet on the lines at a multiple of the chosen spacing; in metres on the first line past each
    # multiple, its height rounded (the lines are in feet), as the main map does
    im = (interval or 20) * 0.3048
    font = _font(14)
    d = ImageDraw.Draw(img)
    tall = font.getbbox("0123456789")[3] - font.getbbox("0123456789")[1]
    placed, labels = [], []
    for l, pts in sorted(drawn, key=lambda lp: (not lp[0].get("idx"), -len(lp[1]))):
        if metric:
            if math.floor(l["ele_m"] / step_m) == math.floor((l["ele_m"] - im) / step_m):
                continue
            text = str(round(l["ele_m"]))
        else:
            if l["ele"] % step_ft:
                continue
            text = str(l["ele"])
        length = d.textlength(text, font=font) + 8
        for cx, cy, ang in _label_spots(pts, length, 420, fw, fh):
            r = (length / 2) + 6
            box = (cx - r, cy - r, cx + r, cy + r)
            if any(not (box[2] < b[0] or box[0] > b[2] or box[3] < b[1] or box[1] > b[3]) for b, _t, _c in placed):
                continue
            if any(t == text and math.hypot(cx - c[0], cy - c[1]) < 260 for _b, t, c in placed):
                continue
            placed.append((box, text, (cx, cy)))
            labels.append((text, cx, cy, ang, length))
    for text, cx, cy, ang, length in labels:                          # the line is broken where its height is written
        a, hw, hh = math.radians(ang), length / 2, tall / 2 + 2
        corners = [(cx + dx * math.cos(a) - dy * math.sin(a), cy + dx * math.sin(a) + dy * math.cos(a)) for dx, dy in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh))]
        dm.polygon([(x * SS, y * SS) for x, y in corners], fill=0)
    img.paste(LINE_BROWN + (255,), (0, 0, fw, fh), mask.reduce(SS))
    for text, cx, cy, ang, length in labels:
        t = Image.new("RGBA", (int(length) + 6, tall + 10), (0, 0, 0, 0))
        ImageDraw.Draw(t).text((t.width / 2, t.height / 2), text, font=font, fill=LABEL_BROWN + (255,), anchor="mm", stroke_width=1, stroke_fill=(255, 255, 255, 150))
        t = t.rotate(-ang, resample=Image.BICUBIC, expand=True)
        x, y = int(cx - t.width / 2), int(cy - t.height / 2)
        if x >= 0 and y >= 0 and x + t.width <= fw and y + t.height <= fh:
            img.alpha_composite(t, (x, y))
    if metric:
        return ("Contour interval %d feet (%.1f m); heights in meters." % (interval, interval * 0.3048)) if interval else "Contour heights in meters."
    return ("Contour interval %d feet." % interval) if interval else "Contour heights in feet."


def render(center, scale, tile, base, overlays=(), paper="letter", orient="portrait", title="", units="mi", attribution="",
           line=None, stops=None, sheet_no=1, sheets=1, now=None, contours=None):
    """One sheet as a picture: the map frame centred on `center` (lat, lon) at 1:scale. `contours(south=, west=,
    north=, east=, zoom=)`, if given, is the Contour lines plugin's service for the lines in a box."""
    lat0, lon0 = center
    pw, ph, (fx0, fy0, fx1, fy1) = layout(paper, orient)
    fw, fh = fx1 - fx0, fy1 - fy0
    per = scale * 0.0254 / DPI                                        # ground metres per page dot
    z = max(0, min(MAX_ZOOM, math.ceil(math.log2(ground_per_px(lat0, 0) / per))))      # tiles at least as sharp as the page
    k = per / ground_per_px(lat0, z)                                   # world pixels (zoom z) per page dot
    cx, cy = to_px(lat0, lon0, z)
    wx0, wy0 = cx - fw * k / 2, cy - fh * k / 2
    wx1, wy1 = cx + fw * k / 2, cy + fh * k / 2
    # the tiles under the frame, put together at zoom z and brought to the page's size
    tx0, ty0, tx1, ty1 = int(wx0 // TILE), int(wy0 // TILE), int(wx1 // TILE), int(wy1 // TILE)
    if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) > 900:
        raise SheetError("That sheet needs too many map tiles; choose a larger scale.")
    got = 0

    def mosaic(layer):
        nonlocal got
        img = Image.new("RGBA", ((tx1 - tx0 + 1) * TILE, (ty1 - ty0 + 1) * TILE), (0, 0, 0, 0))
        for ty in range(ty0, ty1 + 1):
            if not 0 <= ty < 2 ** z:
                continue
            for tx in range(tx0, tx1 + 1):
                data = tile(layer, z, tx % 2 ** z, ty)
                if not data:
                    continue
                try:
                    t = Image.open(io.BytesIO(data)).convert("RGBA")
                except Exception:
                    continue
                if t.size != (TILE, TILE):
                    t = t.resize((TILE, TILE))
                img.paste(t, ((tx - tx0) * TILE, (ty - ty0) * TILE))
                got += 1
        box = (round(wx0 - tx0 * TILE), round(wy0 - ty0 * TILE), round(wx1 - tx0 * TILE), round(wy1 - ty0 * TILE))
        return img.crop(box).resize((fw, fh), Image.LANCZOS)

    page = Image.new("RGB", (pw, ph), "white")
    mapimg = Image.new("RGBA", (fw, fh), (236, 236, 230, 255))
    mapimg.alpha_composite(mosaic(base))
    for layer, opacity in overlays:
        o = mosaic(layer)
        if opacity < 1:
            o.putalpha(o.getchannel("A").point(lambda a: int(a * opacity)))
        mapimg.alpha_composite(o)
    if not got:
        raise SheetError("No map tiles are available for this area. View it on the map once while online, or use Fetch area under Map layers.")
    cnote = ""
    if contours:
        nw_, se_ = from_px(wx0, wy0, z), from_px(wx1, wy1, z)
        try:
            cres = contours(south=se_[0], west=nw_[1], north=nw_[0], east=se_[1], zoom=contour_zoom(z))
            cnote = draw_contours(mapimg, cres, lambda lat, lon: ((to_px(lat, lon, z)[0] - wx0) / k, (to_px(lat, lon, z)[1] - wy0) / k), units == "km", scale)
        except Exception as e:                                        # the plugin switched off, a damaged file: said on the sheet
            cnote = "Contour lines could not be drawn (%s)." % (str(e)[:80] or e.__class__.__name__)
    page.paste(mapimg.convert("RGB"), (fx0, fy0))
    d = ImageDraw.Draw(page)

    def at(lat, lon):
        x, y = to_px(lat, lon, z)
        return fx0 + (x - wx0) / k, fy0 + (y - wy0) / k

    # latitude and longitude grid, labelled at the frame's edges
    nw, se = from_px(wx0, wy0, z), from_px(wx1, wy1, z)
    small, mid, big = _font(15), _font(19), _font(30)
    step = _nice(max(se[1] - nw[1], nw[0] - se[0]) / 5)
    grid = (40, 40, 40)
    lon = math.ceil(nw[1] / step) * step
    while lon < se[1]:
        x, _ = at(lat0, lon)
        if fx0 + 14 < x < fx1 - 70:                                    # not crowding the frame's edge
            d.line([(x, fy0), (x, fy1)], fill=grid, width=1)
            d.text((x + 3, fy0 + 2), _dm(lon, "E", "W"), fill=grid, font=small)
        lon += step
    lat = math.ceil(se[0] / step) * step
    while lat < nw[0]:
        _, y = at(lat, lon0)
        if fy0 + 24 < y < fy1 - 14:
            d.line([(fx0, y), (fx1, y)], fill=grid, width=1)
            d.text((fx0 + 3, y - 17), _dm(lat, "N", "S"), fill=grid, font=small)
        lat += step
    # the route and its numbered stops
    if line and len(line) > 1:
        pts = [at(p[1], p[0]) for p in line]
        d.line(pts, fill=(255, 255, 255), width=9, joint="curve")
        d.line(pts, fill=(208, 40, 31), width=5, joint="curve")
    for i, s in enumerate(stops or []):
        x, y = at(s[1], s[0])
        if fx0 - 20 <= x <= fx1 + 20 and fy0 - 20 <= y <= fy1 + 20:
            d.ellipse([x - 13, y - 13, x + 13, y + 13], fill=(208, 40, 31), outline="white", width=3)
            d.text((x, y), str(i + 1), fill="white", font=mid, anchor="mm")
    page.paste((255, 255, 255), (0, 0, pw, fy0))                         # anything drawn past the frame is cut off
    page.paste((255, 255, 255), (0, fy1, pw, ph))
    page.paste((255, 255, 255), (0, fy0, fx0, fy1))
    page.paste((255, 255, 255), (fx1, fy0, pw, fy1))
    d.rectangle([fx0, fy0, fx1, fy1], outline="black", width=3)
    # north arrow (true north)
    ax, ay = fx1 - 45, fy0 + 30
    d.polygon([(ax, ay), (ax - 15, ay + 42), (ax, ay + 32), (ax + 15, ay + 42)], fill="black")
    d.text((ax, ay + 60), "N", fill="black", font=mid, anchor="mm")
    # title, date, sheet number
    now = now or time.time()
    d.text((fx0, fy0 - 14), title or "Map", fill="black", font=big, anchor="ls")
    right = time.strftime("%Y-%m-%d", time.localtime(now)) + (" · sheet %d of %d" % (sheet_no, sheets) if sheets > 1 else "")
    d.text((fx1, fy0 - 14), right, fill="black", font=mid, anchor="rs")
    # scale bar, in miles or kilometres
    unit_m, unit = (1609.344, "mi") if units == "mi" else (1000.0, "km")
    want = fw * per / 4 / unit_m                                       # about a quarter of the frame
    length = next(v for v in (0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5, 10, 20, 25, 50, 100, 200) if v >= want * 0.6) if want > 0.1 else 0.1
    bar = length * unit_m / per
    bx, by = fx0, fy1 + 30
    for i in range(4):
        d.rectangle([bx + bar * i / 4, by, bx + bar * (i + 1) / 4, by + 12], fill="black" if i % 2 == 0 else "white", outline="black", width=2)
    d.text((bx, by + 18), "0", fill="black", font=small)
    d.text((bx + bar, by + 18), ("%g %s" % (length, unit)), fill="black", font=small, anchor="ma")
    sc = "1:{:,}".format(int(scale))
    d.text((bx + bar + 60, by + 6), sc, fill="black", font=mid, anchor="lm")
    if cnote:                                                          # the contour interval, beside the scale
        cx_ = bx + bar + 60 + d.textlength(sc, font=mid) + 30
        t, f = _fit(d, cnote, fx1 - cx_, 15)
        d.text((cx_, by + 6), t, fill=(40, 40, 40), font=f, anchor="lm")
    # notes: the centre's position, the grid, the map's source
    z_, band, e, n = utm(lat0, lon0)
    notes = ["Center %s, %s · UTM %d%s %d E %d N · MGRS %s" % (_dm(lat0, "N", "S"), _dm(lon0, "E", "W"), z_, band, e, n, mgrs(lat0, lon0)),
             "Grid: latitude and longitude, WGS 84. North is true north (no magnetic declination is given).",
             "Map data: %s. Made with MeshFu." % (attribution or "the map layer chosen in MeshFu")]
    for i, t in enumerate(notes):
        t, f = _fit(d, t, fw, 15)                                      # a long credit gets a smaller type, not cut off by the page
        d.text((fx0, by + 50 + i * 22), t, fill=(40, 40, 40), font=f)
    return page


def route_sheets(line, paper, orient, scale, overlap=0.06):
    """Centres of the sheets a route needs: the route's extent cut into sheet-sized cells (a little overlap), keeping
    only cells the route passes through, in the order the route reaches them."""
    if not line or len(line) < 2:
        raise SheetError("The route has no line to print.")
    gw, gh = frame_ground(paper, orient, scale)
    lat_mid = sum(p[1] for p in line) / len(line)
    z = 20
    m = ground_per_px(lat_mid, z)
    cw, ch = gw * (1 - overlap) / m, gh * (1 - overlap) / m             # a cell, in world pixels at zoom 20
    pts = [to_px(p[1], p[0], z) for p in line]
    x0, y0 = min(p[0] for p in pts), min(p[1] for p in pts)
    seen, order = {}, []
    for i in range(len(pts)):                                          # each stretch of the route, in small steps
        a, b = pts[i], pts[min(i + 1, len(pts) - 1)]
        steps = max(1, int(math.hypot(b[0] - a[0], b[1] - a[1]) / (min(cw, ch) / 4)))
        for s in range(steps + 1):
            x, y = a[0] + (b[0] - a[0]) * s / steps, a[1] + (b[1] - a[1]) * s / steps
            cell = (int((x - x0) // cw), int((y - y0) // ch))
            if cell not in seen:
                seen[cell] = len(order)
                order.append(cell)
    if len(order) > MAX_SHEETS:
        raise SheetError("At this scale the route needs %d sheets (at most %d). Choose a smaller scale, such as 1:100,000." % (len(order), MAX_SHEETS))
    out = []
    for cx, cy in order:
        lat, lon = from_px(x0 + (cx + 0.5) * cw, y0 + (cy + 0.5) * ch, z)
        out.append((lat, lon))
    return out


def pdf(pages, path):
    """The pages as one PDF at the page's resolution (so it prints at true scale). `pages` may be a generator: each page
    is added to the file as it comes, so a 40-sheet route does not hold 40 full-page pictures in memory."""
    n = 0
    for page in pages:
        page.save(path, "PDF", resolution=DPI, append=n > 0)
        n += 1
    if not n:
        raise SheetError("Nothing to print.")
    return path
