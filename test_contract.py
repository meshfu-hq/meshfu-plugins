"""Every radio plugin: its manifest is valid and its drivers offer what the server calls."""
import glob, importlib, json, os

import pytest
from meshfu.drivers.contract import check
from meshfu.plugin_host import manifest as M

ROOT = os.path.dirname(os.path.abspath(__file__))
MANIFESTS = sorted(glob.glob(os.path.join(ROOT, "*", "meshfu-plugin.json")))
DRIVERS = [(os.path.basename(os.path.dirname(p)), k, d) for p in MANIFESTS for k, d in M.load(open(p).read())["protocols"].items()]


@pytest.mark.parametrize("path", MANIFESTS, ids=lambda p: os.path.basename(os.path.dirname(p)))
def test_manifest(path):
    m = M.load(open(path).read())
    assert m["id"] == os.path.basename(os.path.dirname(path))


@pytest.mark.parametrize("plugin,kind,d", DRIVERS, ids=lambda x: x if isinstance(x, str) else "")
def test_driver_contract(plugin, kind, d):
    check(getattr(importlib.import_module(d["module"]), d["class"]))
