"""tools/release.py: a plugin file made by another machine's run is reused only when it holds exactly what was staged now."""
import importlib.util, json, os, zipfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _release():
    spec = importlib.util.spec_from_file_location("mfp_tools_release", os.path.join(HERE, "tools", "release.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _mfp(path, files):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("SIGNATURES", json.dumps({"files": files, "signatures": []}))
    return str(path)


def test_an_older_file_from_another_machine_is_not_reused(tmp_path):
    R = _release()
    now = {"meshfu-plugin.json": "a" * 64, "server/__init__.py": "b" * 64}
    older = _mfp(tmp_path / "old.mfp", dict(now, **{"server/__init__.py": "c" * 64}))      # same name and version, older code
    same = _mfp(tmp_path / "same.mfp", now)
    (tmp_path / "broken.mfp").write_bytes(b"not a zip")
    assert R.reusable([older], now) is None and R.reusable([str(tmp_path / "broken.mfp")], now) is None
    assert R.reusable([older, same], now) == same
