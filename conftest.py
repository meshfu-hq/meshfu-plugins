"""Tests run with MeshFu's own Python (its development folder's .venv). Every plugin's driver and site folders are
importable, and a MeshFu made in a test finds the plugins in this repository (trusted as official: development only)."""
import glob, os, sys

ROOT = os.path.dirname(os.path.abspath(__file__))
for sub in ("driver", "site"):
    for p in sorted(glob.glob(os.path.join(ROOT, "*", sub))):
        if p not in sys.path:
            sys.path.insert(0, p)
os.environ.setdefault("MESHFU_PLUGINS", ROOT)
os.environ.setdefault("MESHFU_DEV_TRUST", "1")


def _spec(protocol):
    """Drivers started without a MeshFu server (a DriverHost made in a test) find radio kinds in this repository."""
    import json
    from meshfu.plugin_host import manifest as M
    for p in sorted(glob.glob(os.path.join(ROOT, "*", "meshfu-plugin.json"))):
        m = M.load(open(p).read())
        d = m["protocols"].get(protocol)
        if d:
            folder = os.path.dirname(p)
            paths = [os.path.join(ROOT, dep, "driver") for dep in m["depends"]] + [os.path.join(folder, "driver")]
            return {"module": d["module"], "class": d["class"], "paths": paths, "plugin": m["id"]}
    return None


from meshfu.drivers.host import DriverHost   # noqa: E402
DriverHost.resolve = staticmethod(_spec)
