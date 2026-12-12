"""The route planner fetched with one press: which routing-data squares an area needs, safe unpacking, the install
steps (with stand-in downloads), and the planner folder of an older MeshFu taken over."""
import hashlib, io, os, tarfile, zipfile
import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config
from conftest import plugin_module

E = plugin_module("plan", "engine")
H = {"Authorization": "Bearer tok"}


def test_squares_for_an_area():
    assert E.tile_of(41.28, -70.05) == "W75_N40.rd5"
    assert E.tile_of(-33.9, 18.4) == "E15_S35.rd5"
    assert E.tile_of(0.0, 0.0) == "E0_N0.rd5"
    near = E.tiles_around(44.9, -72.5, 50)              # close to the 45th parallel: two squares
    assert near[0] == "W75_N40.rd5" and set(near) == {"W75_N40.rd5", "W75_N45.rd5"}
    assert E.tiles_around(42.5, -72.5, 10) == ["W75_N40.rd5"]
    assert len(E.tiles_around(45.0, -75.0, 250)) == 4
    assert all(t.endswith(".rd5") for t in E.tiles_around(0.1, 179.9, 100))     # across the date line
    # wider than a square: every square in between is there, not only the ones under nine sample points
    wide = set(E.tiles_around(44.5, -75.1, 500))
    assert {"W75_N40.rd5", "W75_N45.rd5", "W85_N40.rd5", "W70_N45.rd5"} <= wide
    assert {"W75_N45.rd5", "W80_N45.rd5", "W70_N45.rd5", "W65_N45.rd5"} <= set(E.tiles_around(44.5, -72.5, 1000))
    assert {"W180_N0.rd5", "E175_N0.rd5"} <= set(E.tiles_around(0.1, 179.9, 100))


def _zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)


def test_unpacking_stays_in_its_folder(tmp_path):
    bad = str(tmp_path / "bad.zip")
    _zip(bad, {"top/ok.txt": "fine", "top/../../escape.txt": "no"})
    E._safe_extract(bad, str(tmp_path / "out"))
    assert (tmp_path / "out" / "ok.txt").read_text() == "fine"
    assert not (tmp_path / "escape.txt").exists() and not (tmp_path / "out" / "escape.txt").exists()
    only = str(tmp_path / "only.zip")
    _zip(only, {"b-1/profiles2/trekking.brf": "p", "b-1/profiles2/lookups.dat": "l", "b-1/lib/x.jar": "j", "b-1/readme.md": "r"})
    E._safe_extract(only, str(tmp_path / "prof"), strip=2, only=lambda whole: len(whole) == 3 and whole[1] == "profiles2")
    assert sorted(os.listdir(tmp_path / "prof")) == ["lookups.dat", "trekking.brf"]


def test_install_steps_with_stand_in_downloads(tmp_path, monkeypatch):
    """Each program file is checked before it is used; a square of open sea (404) is skipped."""
    src = tmp_path / "src"
    src.mkdir()
    _zip(str(src / "web.zip"), {"index.html": "<html>", "dist/brouter-web.js": "x"})
    _zip(str(src / "engine.zip"), {"brouter-1/brouter-1-all.jar": "JAR", "brouter-1/profiles2/trekking.brf": "p", "brouter-1/lib/other.jar": "x"})
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        info = tarfile.TarInfo("jdk-21-jre/bin/java")
        script = b"#!/bin/sh\nexit 1\n"
        info.size, info.mode = len(script), 0o755
        t.addfile(info, io.BytesIO(script))
    (src / "jre.tar.gz").write_bytes(buf.getvalue())
    sha = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
    parts = {"web": dict(E.PARTS["web"], url="https://x/web.zip", sha256=sha(src / "web.zip")),
             "engine": dict(E.PARTS["engine"], url="https://x/engine.zip", sha256=sha(src / "engine.zip")),
             "java": dict(E.PARTS["java"], **{E.machine(): {"bytes": 1000, "url": "https://x/jre.tar.gz", "sha256": sha(src / "jre.tar.gz")}})}
    monkeypatch.setattr(E, "PARTS", parts)
    data = tmp_path / "data"
    data.mkdir()

    class Ctx:
        data_dir = str(data)

        def download(self, url, name, max_bytes=0, progress=None, timeout=60):
            if url.startswith(E.SEGMENTS):
                if url.endswith("W75_N45.rd5"):
                    raise OSError("HTTP Error 404: Not Found")
                (data / name).write_bytes(b"RD5")
                return 3
            (data / name).write_bytes((src / url.rsplit("/", 1)[1]).read_bytes())
            return 1
    eng = E.Engine(Ctx(), str(data))
    eng.job = {"step": "", "done": 0, "total": 0}
    started = []
    monkeypatch.setattr(eng, "start", lambda: started.append(1))
    eng.install((44.9, -72.5), km=50)
    assert eng.job["step"] == "done" and started
    assert (data / "site" / "index.html").exists() and (data / "engine" / "brouter.jar").read_text() == "JAR"
    assert os.listdir(data / "profiles2") == ["trekking.brf"]
    assert os.access(data / "engine" / "jre" / "bin" / "java", os.X_OK)
    assert eng.segments() == ["W75_N40.rd5"] and eng.installed()
    assert not [f for f in os.listdir(data) if f.startswith("dl-")]          # the downloads are cleared away

    # a file that does not match its checksum is refused, and nothing is installed from it
    parts["web"]["sha256"] = "0" * 64
    eng.job = {"step": "", "done": 0, "total": 0}
    with pytest.raises(E.EngineError):
        eng.install((44.9, -72.5), km=50)
    assert eng.job["step"] == "failed" and "checksum" in eng.job["error"]
    assert (data / "site" / "index.html").exists()                           # the planner already here is kept


def test_older_planner_folder_taken_over(tmp_path):
    old = tmp_path / "planner"
    (old / "site").mkdir(parents=True)
    (old / "site" / "index.html").write_text("<html>")
    (old / "profiles2").mkdir()
    (old / "layers.json").write_text("{}")
    cfg = Config(data_dir=str(tmp_path), demo=True, token="tok", router="http://router")
    with TestClient(create_app(cfg)) as c0:
        assert c0.put("/api/plugins/v2/plan", json={"enabled": True, "optional": ["location:read"]}, headers=H).json()["enabled"]
    with TestClient(create_app(cfg)) as c:
        about = c.get("/api/planner", headers=H).json()
        assert about["installed"] and about["router"]
        eng = c.get("/api/planner/engine", headers=H).json()
        assert not eng["installed"] and eng["router"] == "elsewhere" and not eng["can_route"]
        assert len(eng["missing"]) == 2 and eng["missing"][0].startswith("Reach the internet")   # only location:read allowed
        r = c.post("/api/planner/install", json={}, headers=H)
        assert r.status_code == 409 and "Plugin manager" in r.json()["detail"]
    assert (tmp_path / "plugin-data" / "plan" / "site" / "index.html").exists() and not (old / "site").exists()
    assert (tmp_path / "plugin-data" / "plan" / "layers.json").exists()


def test_page_map_uses_meshfus_base_maps(tmp_path):
    """The page's map shows the picture base maps of MeshFu's own map, and opening it asks for nothing not allowed."""
    cfg = Config(data_dir=str(tmp_path), demo=True, token="tok")
    with TestClient(create_app(cfg)) as c:
        a = c.get("/api/plan/about", headers=H).json()
        assert a["base_maps"] == [] and a["here"] is None
        assert c.get("/api/paper", headers=H).json() == []
        osm = c.post("/api/layers", json={"catalog": "osm"}, headers=H).json()
        c.post("/api/layers", json={"catalog": "lidar-overlay"}, headers=H)             # an overlay is not a base map
        a = c.get("/api/plan/about", headers=H).json()
        assert [(b["id"], b["url"]) for b in a["base_maps"]] == [(osm["id"], "/api/layers/%s/{z}/{x}/{y}" % osm["id"])]
        assert not [x for x in c.get("/api/audit", headers=H).json() if x["what"] == "permission denied" and x["who"] == "plan"]


def test_an_idle_engine_rests_and_the_next_route_starts_it(tmp_path, monkeypatch):
    """The engine's Java runtime held memory for as long as MeshFu ran (46 MB, measured), used or not. With no route
    asked for in a while it is stopped; reading its address for a route starts it again, asking only whether routes can
    be had does not."""
    import socket

    class Proc:
        started = 0

        def __init__(self, *a, **k):
            Proc.started += 1
            self.gone = False

        def poll(self):
            return 0 if self.gone else None

        def terminate(self):
            self.gone = True

        def wait(self, t=None):
            return 0
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    try:
        eng = E.Engine(None, str(tmp_path))
        monkeypatch.setattr(E.subprocess, "Popen", Proc)
        monkeypatch.setattr(eng, "installed", lambda: True)
        monkeypatch.setattr(eng, "_free_port", lambda: listener.getsockname()[1])
        eng.start()
        assert eng.running() and eng.available() and Proc.started == 1 and not eng.status()["resting"]
        assert not eng.rest()                                     # just used
        assert eng.address(use=True).startswith("http://127.0.0.1:")
        assert not eng.rest(eng.used + eng.IDLE - 1)
        eng.job = {"step": "Getting the routing data"}
        assert not eng.rest(eng.used + eng.IDLE + 1)              # not while its data is being fetched
        eng.job = {"step": "done"}
        assert eng.rest(eng.used + eng.IDLE + 1)
        assert not eng.running() and eng.available() and eng.status()["running"] and eng.status()["resting"]
        assert eng.address() == "" and Proc.started == 1          # asking where it is does not wake it
        assert eng.address(use=True).startswith("http://127.0.0.1:") and eng.running() and Proc.started == 2 and not eng.resting
        eng.stop()                                                # stopped on purpose (the plugin stopping): not resting
        assert not eng.available() and eng.address(use=True) == "" and Proc.started == 2
    finally:
        listener.close()
