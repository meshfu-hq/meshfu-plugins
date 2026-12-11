"""Mapbox Vector Tiles (version 2) read in plain Python: one layer's line features, with their attributes and their
lines in the tile's own coordinates (0 to the layer's extent, y down). Enough for contour lines; points and polygons
come out as lists of points too, and closed rings are closed.

The format is a protocol buffer: a tile holds layers (field 3); a layer its name (1), features (2), attribute keys
(3) and values (4) and its extent (5); a feature its attributes (2, pairs of key and value numbers), its kind (3)
and its geometry (4): commands MoveTo (1), LineTo (2) and ClosePath (7), each with a count, and moves zigzag-coded
relative to the last point.
"""


class MVTError(Exception):
    pass


def _varint(b, i):
    v = s = 0
    while True:
        if i >= len(b):
            raise MVTError("The tile ends in the middle of a number.")
        c = b[i]
        i += 1
        v |= (c & 0x7F) << s
        s += 7
        if c < 0x80:
            return v, i


def _fields(b):
    """(field number, value) for each field of a message: numbers for varints, bytes for the rest."""
    i, n = 0, len(b)
    while i < n:
        key, i = _varint(b, i)
        f, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 2:
            ln, i = _varint(b, i)
            if i + ln > n:
                raise MVTError("A field runs past the end of the tile.")
            v, i = b[i:i + ln], i + ln
        elif wt == 1:
            v, i = b[i:i + 8], i + 8
        elif wt == 5:
            v, i = b[i:i + 4], i + 4
        else:
            raise MVTError("The tile has a field of an unknown kind (%d)." % wt)
        yield f, v


def _packed(b):
    out, i = [], 0
    while i < len(b):
        v, i = _varint(b, i)
        out.append(v)
    return out


def _value(b):
    import struct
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


def _geometry(cmds):
    """The geometry's parts: lists of (x, y)."""
    parts, cur, x, y, i, n = [], None, 0, 0, 0, len(cmds)
    while i < n:
        c = cmds[i]
        i += 1
        op, count = c & 7, c >> 3
        if op == 7:                                     # ClosePath: back to the part's first point
            if cur:
                cur.append(cur[0])
            continue
        if op not in (1, 2) or i + 2 * count > n:
            raise MVTError("The tile's geometry is damaged.")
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


def decode(data, layer):
    """The features of one layer: (extent, [{"props": {...}, "type": 1|2|3, "parts": [[(x, y), ...], ...]}, ...]).
    A tile without that layer gives (4096, [])."""
    mv = memoryview(data)
    for f, v in _fields(mv):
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
            tags, kind, geom = [], 0, []
            for ff, fv in _fields(fb):
                if ff == 2:
                    tags = _packed(fv)
                elif ff == 3:
                    kind = fv
                elif ff == 4:
                    geom = _packed(fv)
            props = {}
            for k in range(0, len(tags) - 1, 2):
                if tags[k] < len(keys) and tags[k + 1] < len(values):
                    props[keys[tags[k]]] = values[tags[k + 1]]
            parts = [p for p in _geometry(geom) if len(p) > 1 or kind == 1]
            if parts:
                out.append({"props": props, "type": kind, "parts": parts})
        return extent, out
    return 4096, []
