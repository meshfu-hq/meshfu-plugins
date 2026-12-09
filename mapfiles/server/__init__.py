"""Map files: reading the map file formats that need GDAL, for MeshFu's map layers. Offers services:
  raster_about(path), raster_tile(path, z, x, y, about)   GeoTIFF and other georeferenced pictures (rio-tiler)
  shapes_from(path)                                       GeoPackage, zipped shapefiles, FlatGeobuf, GML... (fiona)
Uses only ctx: the files are those of MeshFu's own map layers folder (files:read@layers)."""
import json, os

MAX_FEATURES, MAX_SHAPES_BYTES = 200_000, 96 * 1024 ** 2


class MapFileError(Exception):
    pass


def _need(module, extra):
    try:
        return __import__(module)
    except ImportError:
        raise MapFileError("This file type needs the %s package (it should have come with this plugin)." % extra)


# ---- georeferenced pictures (GeoTIFF and whatever else GDAL reads as a raster, GeoPackage tiles included)
def raster_about(path):
    _need("rio_tiler", "rio-tiler")
    from rio_tiler.io import Reader
    try:
        with Reader(path) as src:
            if src.dataset.crs is None:
                raise MapFileError("That picture does not say where on the earth it is (it has no georeferencing).")
            info, stretch = src.info(), None
            if src.dataset.dtypes[0] != "uint8":                    # heights, temperatures...: shown as a gray picture stretched over the values present
                stats = src.statistics(max_size=1024)
                stretch = [[s.percentile_2, s.percentile_98 if s.percentile_98 > s.percentile_2 else s.percentile_2 + 1] for s in list(stats.values())[:3]]
            w, s, e, n = src.get_geographic_bounds("epsg:4326") if hasattr(src, "get_geographic_bounds") else src.geographic_bounds
            return {"minzoom": int(src.minzoom), "maxzoom": int(src.maxzoom), "bounds": [w, s, e, n], "bands": len(info.band_metadata), "stretch": stretch}
    except MapFileError:
        raise
    except Exception as e:
        raise MapFileError("That is not a readable georeferenced picture: %s" % (str(e)[:120] or e.__class__.__name__))


def raster_tile(path, z, x, y, about):
    """One 256-pixel PNG tile cut from the picture, or None outside it."""
    from rio_tiler.io import Reader
    from rio_tiler.errors import TileOutsideBounds
    try:
        with Reader(path) as src:
            bands = about.get("bands") or 1
            img = src.tile(x, y, z, tilesize=256, indexes=(1, 2, 3) if bands >= 3 else 1)
            cmap = None
            if about.get("stretch"):
                img.rescale(in_range=[tuple(r) for r in about["stretch"]][:1 if bands < 3 else 3])
            elif bands < 3:
                try:
                    cmap = src.dataset.colormap(1)                  # a picture drawn with a fixed set of colors (a scanned map, land cover)
                except ValueError:
                    cmap = None
            return img.render(img_format="PNG", colormap=cmap) if cmap else img.render(img_format="PNG")
    except TileOutsideBounds:
        return None


def shapes_from(path):
    """Every layer of a vector file as one GeoJSON collection in latitude and longitude."""
    fiona = _need("fiona", "fiona")
    from fiona.transform import transform_geom
    feats, size = [], 0
    try:
        for layer in fiona.listlayers(path):
            with fiona.open(path, layer=layer) as src:
                crs = src.crs
                turn = bool(crs) and crs.to_epsg() != 4326
                for f in src:
                    g = f.geometry
                    if g is None:
                        continue
                    g = transform_geom(crs, "EPSG:4326", g, antimeridian_cutting=True) if turn else g
                    g = json.loads(json.dumps(g.__geo_interface__ if hasattr(g, "__geo_interface__") else dict(g)))
                    props = {k: v for k, v in dict(f.properties).items() if isinstance(v, (str, int, float, bool)) and len(str(v)) <= 300}
                    lower = {k.lower(): v for k, v in props.items()}
                    name = lower.get("name") or lower.get("title") or lower.get("label")
                    if name is not None and "name" not in props:
                        props["name"] = str(name)
                    props["layer"] = layer
                    feats.append({"type": "Feature", "properties": props, "geometry": g})
                    size += len(json.dumps(g))
                    if len(feats) > MAX_FEATURES or size > MAX_SHAPES_BYTES:
                        raise MapFileError("That file holds more shapes than a browser can draw at once (over %d, or over %d MB). Cut it to the area you need, or turn it into vector tiles (PMTiles or MBTiles)."
                                           % (MAX_FEATURES, MAX_SHAPES_BYTES // 1024 ** 2))
    except MapFileError:
        raise
    except Exception as e:
        raise MapFileError("That file could not be read: %s" % (str(e)[:120] or e.__class__.__name__))
    if not feats:
        raise MapFileError("No shapes were found in that file.")
    return {"type": "FeatureCollection", "features": feats}


def setup(ctx):
    def inside(path):
        real = os.path.realpath(str(path).replace("zip://", "", 1))
        folder = os.path.realpath(ctx.folder("layers"))
        if not real.startswith(folder + os.sep):
            raise MapFileError("Only files in the map layers folder can be read.")
        return path

    def b64(data):
        import base64
        return None if data is None else base64.b64encode(data).decode()
    ctx.offer("raster_about", lambda path: raster_about(inside(path)))
    ctx.offer("raster_tile", lambda path, z, x, y, about: b64(raster_tile(inside(path), int(z), int(x), int(y), about)))
    ctx.offer("shapes_from", lambda path: shapes_from(inside(path)))
