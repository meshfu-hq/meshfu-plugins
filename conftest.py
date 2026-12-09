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


def driver_class(protocol):
    """A radio kind's driver class from this repository (what MeshFu's driver runner would load)."""
    import importlib
    spec = _spec(protocol)
    if spec is None:
        from meshfu.drivers.base import load
        return load(protocol)
    for p in spec["paths"]:
        if p not in sys.path:
            sys.path.insert(0, p)
    return getattr(importlib.import_module(spec["module"]), spec["class"])


def plugin_module(pid, name):
    """A plugin's own server module (server/<name>.py) loaded under a name of its own, so plugins' modules never clash."""
    import importlib.util
    full = "mfp_%s_%s" % (pid.replace("-", "_"), name)
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, os.path.join(ROOT, pid, "server", name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod
