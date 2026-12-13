"""Distances, outlines and areas for Hazards to TAK. Plain Python, no MeshFu in it.

A position is (lat, lon) in degrees; a ring is a list of [lon, lat] pairs, as GeoJSON writes them; a box is
(west, south, east, north)."""
import heapq, math

EARTH_KM = 6371.0088
RING_MOST = 200              # points of an outline handed to a TAK device
RING_READ = 20000            # points of an outline looked at; a longer one is cut evenly to this first
KM_LEAST, KM_MOST, KM_USUAL = 10, 500, 150
BOX_LAT_MOST, BOX_LON_MOST = 12.0, 18.0      # the largest rectangle an administrator may enter, in degrees
STATES_MOST = 20


def km_between(lat1, lon1, lat2, lon2):
    """The distance over the ground between two positions, in km."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(a)))


def box_around(lat, lon, km):
    """The box that holds everything within km of a position (kept inside the map's edges)."""
    dlat = math.degrees(km / EARTH_KM)
    dlon = math.degrees(km / (EARTH_KM * max(0.05, math.cos(math.radians(lat)))))
    return (max(-180.0, lon - dlon), max(-90.0, lat - dlat), min(180.0, lon + dlon), min(90.0, lat + dlat))


def round_out(box, step=0.5):
    """A box widened to the next lines of a grid. A service that is asked for it learns the area to the grid's size,
    not the position at its middle."""
    w, s, e, n = box
    return (max(-180.0, math.floor(w / step) * step), max(-90.0, math.floor(s / step) * step),
            min(180.0, math.ceil(e / step) * step), min(90.0, math.ceil(n / step) * step))


def boxes_meet(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def number(v, lo, hi):
    """v as a number from lo to hi, or None."""
    if isinstance(v, bool):
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if lo <= v <= hi else None          # also refuses nan


def clean_ring(points):
    """A ring's usable points as [lon, lat] pairs, in order. Anything that is not a position is left out."""
    out = []
    for q in points if isinstance(points, (list, tuple)) else []:
        if not isinstance(q, (list, tuple)) or len(q) < 2:
            continue
        lon, lat = number(q[0], -180, 180), number(q[1], -90, 90)
        if lon is None or lat is None:
            continue
        if not out or out[-1] != [lon, lat]:
            out.append([lon, lat])
    return out


def ring_size(ring):
    """A ring's area in square degrees (to tell the largest of several, nothing more)."""
    a = 0.0
    for i in range(len(ring) - 1):
        a += ring[i][0] * ring[i + 1][1] - ring[i + 1][0] * ring[i][1]
    return abs(a) / 2


def outline(geometry):
    """(ring, parts) for a GeoJSON Polygon or MultiPolygon: the outer ring of its largest part, and how many parts it
    has. (None, 0) for anything else, or when no part has three points."""
    if not isinstance(geometry, dict):
        return None, 0
    kind, coords = geometry.get("type"), geometry.get("coordinates")
    if kind == "Polygon":
        polys = [coords]
    elif kind == "MultiPolygon" and isinstance(coords, list):
        polys = coords
    else:
        return None, 0
    rings = []
    for poly in polys[:2000]:
        if isinstance(poly, list) and poly:
            first = poly[0]
            if isinstance(first, list) and len(first) > RING_READ:            # a very long outline: every n-th point
                step = len(first) // RING_READ + 1
                first = first[::step] + [first[-1]]
            ring = clean_ring(first)
            if len(ring) >= 3:
                if ring[0] != ring[-1]:
                    ring.append(list(ring[0]))
                if len(ring) >= 4:
                    rings.append(ring)
    if not rings:
        return None, 0
    return max(rings, key=ring_size), len(rings)


def thin(ring, most=RING_MOST):
    """A ring or line with at most `most` points: the points that change its shape least are taken out first
    (Visvalingam's method), so the corners that matter stay. The ends of a line, and the closing point of a ring, are
    kept. A ring that is short enough comes back as it is."""
    most = max(4, int(most))
    pts = [list(q) for q in ring]
    if len(pts) <= most:
        return pts
    closed = pts[0] == pts[-1]
    work = pts[:-1] if closed else pts
    n = len(work)
    want = most - 1 if closed else most
    prev, nxt, alive = list(range(-1, n - 1)), list(range(1, n + 1)), [True] * n
    if closed:
        prev[0], nxt[n - 1] = n - 1, 0
    else:
        nxt[n - 1] = -1

    def weight(i):
        a, b = prev[i], nxt[i]
        if a < 0 or b < 0:
            return math.inf                      # an end of a line stays
        (x1, y1), (x2, y2), (x3, y3) = work[a], work[i], work[b]
        return abs((x2 - x1) * (y3 - y1) - (x3 - x1) * (y2 - y1)) / 2

    stamp = [0] * n
    heap = [(weight(i), i, 0) for i in range(n)]
    heapq.heapify(heap)
    left = n
    while left > want and heap:
        w, i, s = heapq.heappop(heap)
        if not alive[i] or s != stamp[i] or w == math.inf:
            continue
        alive[i] = False
        left -= 1
        a, b = prev[i], nxt[i]
        if a >= 0:
            nxt[a] = b
        if b >= 0:
            prev[b] = a
        for j in (a, b):
            if j >= 0 and alive[j]:
                stamp[j] += 1
                heapq.heappush(heap, (weight(j), j, stamp[j]))
    out = [work[i] for i in range(n) if alive[i]]
    if closed:
        out.append(list(out[0]))
    return out


def in_ring(lat, lon, ring):
    """Whether a position is inside a ring."""
    inside = False
    for i in range(len(ring) - 1):
        (x1, y1), (x2, y2) = ring[i], ring[i + 1]
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def km_to_ring(lat, lon, ring):
    """How far a position is from a ring: 0 inside it, else the distance to its nearest edge (measured on a flat map
    around the position, which is close enough over the distances this plugin works with)."""
    if not ring:
        return None
    if len(ring) >= 4 and in_ring(lat, lon, ring):
        return 0.0
    kx, ky = math.radians(1) * EARTH_KM * math.cos(math.radians(lat)), math.radians(1) * EARTH_KM
    pts = [((q[0] - lon) * kx, (q[1] - lat) * ky) for q in ring]
    best = math.hypot(*pts[0])
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        dx, dy = x2 - x1, y2 - y1
        span = dx * dx + dy * dy
        t = 0.0 if span == 0 else max(0.0, min(1.0, -(x1 * dx + y1 * dy) / span))
        best = min(best, math.hypot(x1 + t * dx, y1 + t * dy))
    return best


class Area:
    """Where hazards are wanted: everything within a distance of a position, or a rectangle. `origin` is where
    distances in the list are measured from: this server's position when it is known, else the middle of the area."""

    def __init__(self, center=None, km=None, box=None, origin=None):
        self.center, self.km, self.rect = center, km, box
        if box:
            self.middle = ((box[1] + box[3]) / 2, (box[0] + box[2]) / 2)
        else:
            self.middle = center
        self.origin = origin or self.middle

    def box(self):
        return self.rect if self.rect else box_around(self.center[0], self.center[1], self.km)

    def has(self, lat, lon):
        if self.rect:
            w, s, e, n = self.rect
            return w <= lon <= e and s <= lat <= n
        return km_between(self.center[0], self.center[1], lat, lon) <= self.km

    def has_ring(self, ring):
        """Whether an outline reaches into the area."""
        if not ring:
            return False
        if self.rect:
            w, s, e, n = self.rect
            if any(w <= q[0] <= e and s <= q[1] <= n for q in ring):
                return True
            corners = [(s, w), (s, e), (n, w), (n, e), self.middle]      # an outline that holds the rectangle, or a corner of it
            return len(ring) >= 4 and any(in_ring(lat, lon, ring) for lat, lon in corners)
        return km_to_ring(self.center[0], self.center[1], ring) <= self.km

    def km_to(self, lat, lon):
        return km_between(self.origin[0], self.origin[1], lat, lon)

    def km_to_ring(self, ring):
        return km_to_ring(self.origin[0], self.origin[1], ring)


# The states and territories of the United States as boxes (west, south, east, north), each a little wider than the
# state, so that a state near the area is asked about rather than missed. Used only to choose which states' weather
# warnings to ask the National Weather Service for; what is shown is then measured against the area itself.
STATES = (
    ("AL", -88.6, 30.1, -84.8, 35.1), ("AK", -180.0, 51.0, -129.9, 71.6), ("AK", 172.0, 51.0, 180.0, 54.0), ("AZ", -114.9, 31.2, -109.0, 37.1),
    ("AR", -94.7, 32.9, -89.6, 36.6), ("CA", -124.6, 32.4, -114.0, 42.1), ("CO", -109.1, 36.9, -102.0, 41.1), ("CT", -73.8, 40.9, -71.7, 42.1),
    ("DE", -75.8, 38.4, -75.0, 39.9), ("DC", -77.2, 38.7, -76.9, 39.0), ("FL", -87.7, 24.3, -79.9, 31.1), ("GA", -85.7, 30.3, -80.7, 35.1),
    ("HI", -160.3, 18.8, -154.7, 22.3), ("ID", -117.3, 41.9, -111.0, 49.1), ("IL", -91.6, 36.9, -87.0, 42.6), ("IN", -88.1, 37.7, -84.7, 41.8),
    ("IA", -96.7, 40.3, -90.1, 43.6), ("KS", -102.1, 36.9, -94.5, 40.1), ("KY", -89.6, 36.4, -81.9, 39.2), ("LA", -94.1, 28.8, -88.7, 33.1),
    ("ME", -71.1, 42.9, -66.8, 47.5), ("MD", -79.5, 37.8, -75.0, 39.8), ("MA", -73.6, 41.1, -69.8, 42.9), ("MI", -90.5, 41.6, -82.1, 48.4),
    ("MN", -97.3, 43.4, -89.4, 49.4), ("MS", -91.7, 30.1, -88.0, 35.1), ("MO", -95.8, 35.9, -89.0, 40.7), ("MT", -116.1, 44.3, -104.0, 49.1),
    ("NE", -104.1, 39.9, -95.3, 43.1), ("NV", -120.1, 34.9, -114.0, 42.1), ("NH", -72.6, 42.6, -70.5, 45.4), ("NJ", -75.6, 38.8, -73.8, 41.4),
    ("NM", -109.1, 31.2, -102.9, 37.1), ("NY", -79.8, 40.4, -71.7, 45.1), ("NC", -84.4, 33.7, -75.4, 36.6), ("ND", -104.1, 45.9, -96.5, 49.1),
    ("OH", -84.9, 38.3, -80.5, 42.4), ("OK", -103.1, 33.6, -94.4, 37.1), ("OR", -124.7, 41.9, -116.4, 46.4), ("PA", -80.6, 39.7, -74.6, 42.6),
    ("RI", -71.9, 41.1, -71.1, 42.1), ("SC", -83.4, 32.0, -78.5, 35.3), ("SD", -104.1, 42.4, -96.4, 46.0), ("TN", -90.4, 34.9, -81.6, 36.7),
    ("TX", -106.7, 25.8, -93.5, 36.6), ("UT", -114.1, 36.9, -109.0, 42.1), ("VT", -73.5, 42.7, -71.4, 45.1), ("VA", -83.7, 36.5, -75.1, 39.5),
    ("WA", -124.9, 45.5, -116.9, 49.1), ("WV", -82.7, 37.1, -77.7, 40.7), ("WI", -92.9, 42.4, -86.2, 47.4), ("WY", -111.1, 40.9, -104.0, 45.1),
    ("PR", -68.0, 17.8, -65.1, 18.6), ("VI", -65.2, 17.6, -64.5, 18.5), ("GU", 144.5, 13.1, 145.1, 13.8), ("AS", -171.2, -14.7, -168.0, -10.9),
    ("MP", 144.8, 14.0, 146.2, 20.7),
)


def states_in(box, middle=None, most=STATES_MOST):
    """The codes of the states whose box meets a box, the ones nearest its middle first when there are more than
    `most`; then in the order of the alphabet."""
    hit = {}
    mid = middle or ((box[1] + box[3]) / 2, (box[0] + box[2]) / 2)
    for code, w, s, e, n in STATES:
        if boxes_meet(box, (w, s, e, n)):
            near = km_between(mid[0], mid[1], min(max(mid[0], s), n), min(max(mid[1], w), e))
            hit[code] = min(near, hit.get(code, math.inf))
    return sorted(sorted(hit, key=lambda c: (hit[c], c))[:most])
