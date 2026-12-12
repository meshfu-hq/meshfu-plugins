"""Map files: shapes read from a vector file, and the shape limit kept by the read itself (a statewide file of
millions of shapes is never read whole into memory before it is refused)."""
import json

import pytest
from conftest import plugin_module

F = plugin_module("mapfiles", "__init__")


def points(path, n, layer="spots"):
    path.write_text(json.dumps({"type": "FeatureCollection", "name": layer, "features": [
        {"type": "Feature", "properties": {"name": "Spot %d" % i}, "geometry": {"type": "Point", "coordinates": [-72.5 + i * 0.001, 44.2]}} for i in range(n)]}))
    return path


def test_shapes_are_read(tmp_path):
    got = F.shapes_from(points(tmp_path / "spots.geojson", 5))
    assert len(got["features"]) == 5 and got["features"][0]["properties"]["name"] == "Spot 0" and got["features"][0]["geometry"]["type"] == "Point"


def test_the_limit_is_kept_while_reading(tmp_path, monkeypatch):
    pyogrio = pytest.importorskip("pyogrio")
    asked, read = [], pyogrio.raw.read

    def counting(src, **kw):
        asked.append(kw.get("max_features"))
        return read(src, **kw)
    monkeypatch.setattr(pyogrio.raw, "read", counting)
    monkeypatch.setattr(F, "MAX_FEATURES", 10)
    with pytest.raises(F.MapFileError, match="too many shapes"):
        F.shapes_from(points(tmp_path / "many.geojson", 50))
    assert asked == [11]                                    # never more than one past the limit is read
    assert len(F.shapes_from(points(tmp_path / "few.geojson", 10))["features"]) == 10
