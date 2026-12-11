"""Stand-in contour files for tests: vector tiles (MVT) made by hand and a small PMTiles v3 file holding them. Used by
this plugin's tests and by Plan and print's (map sheets with contour lines)."""
import gzip, json, math, struct

from conftest import plugin_module

tile_id = plugin_module("contours", "store").tile_id


def varint(n):
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def _field(f, wt, body):
    return varint((f << 3) | wt) + (varint(len(body)) + body if wt == 2 else body)


def _zz(n):
    return (n << 1) ^ (n >> 63)


def _value(v):
    if isinstance(v, bool):
        return _field(7, 0, varint(int(v)))
    if isinstance(v, int):
        return _field(4, 0, varint(v))
    if isinstance(v, float):
        return _field(3, 1, struct.pack("<d", v))
    return _field(1, 2, str(v).encode())


def _geometry(parts, closed=False):
    out, x, y = [], 0, 0
    for part in parts:
        out.append(1 | (1 << 3))
        out += [_zz(part[0][0] - x), _zz(part[0][1] - y)]
        x, y = part[0]
        out.append(2 | ((len(part) - 1) << 3))
        for px, py in part[1:]:
            out += [_zz(px - x), _zz(py - y)]
            x, y = px, py
        if closed:
            out.append(7 | (1 << 3))
    return out


def mvt_layer(name, features, extent=4096):
    """A layer: features [(props, parts, kind)], kind 2 for lines, 3 for polygons (rings closed by ClosePath)."""
    keys, vals, body = [], [], b""                  # values kept with their type: True and 1 are different values
    for props, parts, kind in features:
        tags = []
        for k, v in props.items():
            if k not in keys:
                keys.append(k)
            if (type(v).__name__, v) not in vals:
                vals.append((type(v).__name__, v))
            tags += [keys.index(k), vals.index((type(v).__name__, v))]
        f = _field(2, 2, b"".join(varint(t) for t in tags)) + _field(3, 0, varint(kind)) + _field(4, 2, b"".join(varint(g) for g in _geometry(parts, kind == 3)))
        body += _field(2, 2, f)
    layer = _field(15, 0, varint(2)) + _field(1, 2, name.encode()) + body
    layer += b"".join(_field(3, 2, k.encode()) for k in keys) + b"".join(_field(4, 2, _value(v)) for _t, v in vals) + _field(5, 0, varint(extent))
    return _field(3, 2, layer)


def contour(ele, parts):
    """A contour line's feature: heights in feet and metres, every fifth line (100 ft) an index line."""
    return ({"ele": ele, "ele_m": round(ele * 0.3048, 1), "idx": ele % 100 == 0}, parts, 2)


def pmtiles(path, tiles, layers=("contours",), ttype=1, bounds=(-73.5, 42.7, -71.4, 45.1)):
    """A small PMTiles v3 file: tiles {(z, x, y): bytes}, stored gzip-compressed, one root directory."""
    entries = sorted((tile_id(*k), gzip.compress(v, mtime=0)) for k, v in tiles.items())
    data, offs = b"", []
    for _, blob in entries:
        offs.append(len(data))
        data += blob
    d = varint(len(entries))
    last = 0
    for t, _ in entries:
        d += varint(t - last)
        last = t
    d += b"".join(varint(1) for _ in entries) + b"".join(varint(len(b)) for _, b in entries) + b"".join(varint(o + 1) for o in offs)
    meta = json.dumps({"vector_layers": [{"id": l} for l in layers]}).encode()
    root_off = 127
    meta_off = root_off + len(d)
    data_off = meta_off + len(meta)
    zs = [k[0] for k in tiles]
    h = b"PMTiles" + bytes([3]) + struct.pack("<11Q", root_off, len(d), meta_off, len(meta), data_off, 0, data_off, len(data), len(entries), len(entries), len(entries))
    h += bytes([1, 1, 2, ttype, min(zs), max(zs)]) + struct.pack("<4i", *[int(v * 1e7) for v in bounds]) + bytes([min(zs)]) + struct.pack("<2i", 0, 0)
    assert len(h) == 127
    with open(path, "wb") as fh:
        fh.write(h + d + meta + data)


def tile_of(lat, lon, z):
    """The tile (x, y) holding a position at zoom z."""
    n = 2 ** z
    return int((lon + 180) / 360 * n), int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)


def tile_box(z, x, y):
    """(south, west, north, east) of a tile."""
    n = 2 ** z

    def lat(yy):
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * yy / n))))
    return lat(y + 1), x / n * 360 - 180, lat(y), (x + 1) / n * 360 - 180
