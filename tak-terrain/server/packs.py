"""What is handed to TAK devices: data packages, map source files, and the check of a map file. Standard library only.

A data package is a zip with MANIFEST/manifest.xml naming its contents (the same form MeshFu's own packages have).
What ATAK does with one was read in its public source (TAK-Product-Center/atak-civ, version 5.5):

- MissionPackageExtractor.extract unpacks every <Content> of the manifest and offers it to the app's importers
  (MissionPackageEventHandler2.extract and importFile).
- A file named *.dt0 to *.dt3 is taken by ImportDTEDResolver, which moves it to <the app's folder>/DTED/<e or w>DDD/
  <n or s>DD.dtN; folder and name are read from the file's own header (the UHL's longitude and latitude of origin),
  so the place inside the zip does not matter. Here it is DTED/w073/n44.dt2 all the same: the app's own layout
  (DtedElevationSource.cpp, makeFileName), and the one ImportDTEDZSort expects of a plain zip of DTED imported by
  hand, so one zip serves both ways.
- An .xml file that reads as a map source, a raster MBTiles file and a GeoPackage with a table of tiles are taken by
  ImportLayersResolver (the app's "imagery"). An MBTiles file of vector tiles is not imagery to it (MBTilesInfo: format
  "pbf" is "vector"); ATAK 5.5 takes one as drawn features (ImportMVTResolver for .mbtiles), not as a map, and this
  plugin hands over maps made of pictures only.

A map source is the small XML file of Mobile Atlas Creator ("custom map source"): the format ATAK reads in
MobacMapSourceFactory.parseCustomMapSource, which needs <name>, <url> and <maxZoom>, and puts the tile's numbers in
place of {$z}, {$x} and {$y} (CustomMobacMapSource.getUrl). The app asks for tiles with a plain request: it can send
no password, cookie or token of MeshFu's.
"""
import os, re, sqlite3, zipfile
from xml.sax.saxutils import escape, quoteattr

SAFE_ENTRY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()/-]{0,180}$")
TILE_TYPES = ("png", "jpg")
MBTILES_COLUMNS = {"zoom_level", "tile_column", "tile_row", "tile_data"}


class PackError(Exception):
    pass


def manifest(uid, name, entries):
    """The manifest TAK apps read: the package's id and name, and each file in it."""
    contents = "".join("<Content ignore=\"false\" zipEntry=%s/>" % quoteattr(e) for e in entries)
    return ('<MissionPackageManifest version="2"><Configuration><Parameter name="uid" value=%s/><Parameter name="name" value=%s/></Configuration>'
            "<Contents>%s</Contents></MissionPackageManifest>" % (quoteattr(str(uid)), quoteattr(str(name)), contents))


def package(out, uid, name, files, notes=None, stored=False):
    """Write a data package to the path `out`. files: {name inside the zip: a path or bytes}, each named in the
    manifest; notes: {name: bytes} put in the zip without being named there (a TAK app leaves them alone). stored: do
    not compress (map files are compressed already). Returns the package's size in bytes."""
    for entry in list(files) + list(notes or {}):
        if not SAFE_ENTRY.match(entry) or ".." in entry or entry.upper().startswith("MANIFEST/"):
            raise PackError("A file in a package has a plain name.")
    part = out + ".part"
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED) as z:
            z.writestr("MANIFEST/manifest.xml", manifest(uid, name, list(files)), zipfile.ZIP_DEFLATED)
            for entry, src in files.items():
                if isinstance(src, (bytes, bytearray)):
                    z.writestr(entry, bytes(src))
                else:
                    z.write(src, entry)
            for entry, text in (notes or {}).items():
                z.writestr(entry, text, zipfile.ZIP_DEFLATED)
        os.replace(part, out)
    finally:
        if os.path.exists(part):
            os.remove(part)
    return os.path.getsize(out)


def mobac_url(url):
    """A tile address written MeshFu's way ({z}, {x}, {y}) written the map source's way ({$z}, {$x}, {$y})."""
    return url.replace("{z}", "{$z}").replace("{x}", "{$x}").replace("{y}", "{$y}")


def map_source(name, url, minzoom=0, maxzoom=18, tile_type="png"):
    """The XML of one map source. url: the tiles' address with {z}, {x} and {y} (or already {$z}, {$x}, {$y})."""
    name = " ".join("".join(ch for ch in str(name or "") if ch.isprintable()).split())[:80]
    url = str(url or "").strip()
    if not name:
        raise PackError("A map source has a name.")
    if not re.match(r"^https?://[^\s<>\"']+$", url) or len(url) > 500:
        raise PackError("A map source's address starts with http:// or https://.")
    url = mobac_url(url)
    if not all(k in url for k in ("{$z}", "{$x}", "{$y}")):
        raise PackError("A map source's address contains {z}, {x} and {y}.")
    try:
        lo, hi = int(minzoom), int(maxzoom)
    except (TypeError, ValueError):
        raise PackError("Zoom levels are whole numbers.")
    if not 0 <= lo <= hi <= 22:
        raise PackError("Zoom levels are from 0 to 22, the least first.")
    if tile_type not in TILE_TYPES:
        raise PackError("Tiles are png or jpg.")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<customMapSource>\n    <name>%s</name>\n    <minZoom>%d</minZoom>\n    <maxZoom>%d</maxZoom>\n'
            "    <tileType>%s</tileType>\n    <tileUpdate>None</tileUpdate>\n    <url>%s</url>\n    <backgroundColor>#000000</backgroundColor>\n</customMapSource>\n"
            % (escape(name), lo, hi, tile_type, escape(url)))


def file_stem(name):
    """A name as a file's name: letters, digits, spaces and a few signs."""
    stem = re.sub(r"[^A-Za-z0-9 _()-]", "", str(name or "")).strip()[:60].strip()
    return stem or "file"


def _picture(blob):
    b = bytes(blob[:16] or b"")
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if b[:2] == b"\xff\xd8":
        return "jpg"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "webp"
    return ""


def mbtiles_about(path):
    """Whether a TAK app can open an MBTiles file as a map: {"ok", "why", "format", "zooms"}. It can when the file has
    a table "tiles" with exactly the columns zoom_level, tile_column, tile_row and tile_data, and its tiles are
    pictures (not vector tiles)."""
    out = {"ok": False, "why": "", "format": "", "zooms": ""}
    try:
        db = sqlite3.connect("file:%s?mode=ro" % path.replace("?", "%3f").replace("#", "%23"), uri=True, timeout=2)
    except sqlite3.Error:
        return dict(out, why="unreadable")
    try:
        cols = {r[1] for r in db.execute("PRAGMA table_info(tiles)")}
        if not cols:
            return dict(out, why="not_mbtiles")
        if cols - {"tile_alpha"} != MBTILES_COLUMNS:
            return dict(out, why="columns")
        try:
            meta = {str(k): str(v) for k, v in db.execute("SELECT name, value FROM metadata LIMIT 200")}
        except sqlite3.Error:
            meta = {}
        fmt = (meta.get("format") or "").lower()
        row = db.execute("SELECT tile_data FROM tiles LIMIT 1").fetchone()
        if not row or row[0] is None:
            return dict(out, why="empty")
        seen = _picture(row[0])
        if fmt == "pbf" or "json" in meta or not seen:
            return dict(out, why="vector", format=fmt or "?")
        lo, hi = db.execute("SELECT MIN(zoom_level), MAX(zoom_level) FROM tiles").fetchone()
        return dict(out, ok=True, format=seen, zooms="%s-%s" % (lo, hi))
    except sqlite3.Error:
        return dict(out, why="unreadable")
    finally:
        db.close()


def gpkg_about(path):
    """Whether a TAK app can open a GeoPackage as a map: it can when the file lists at least one table of tiles."""
    out = {"ok": False, "why": "", "format": "", "zooms": ""}
    try:
        db = sqlite3.connect("file:%s?mode=ro" % path.replace("?", "%3f").replace("#", "%23"), uri=True, timeout=2)
    except sqlite3.Error:
        return dict(out, why="unreadable")
    try:
        kinds = [str(r[0] or "").lower() for r in db.execute("SELECT data_type FROM gpkg_contents LIMIT 500")]
        if "tiles" not in kinds:
            return dict(out, why="no_tiles")
        return dict(out, ok=True, format="tiles")
    except sqlite3.Error:
        return dict(out, why="unreadable")
    finally:
        db.close()
