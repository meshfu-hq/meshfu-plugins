"""Regional defaults: MeshCore's suggested radio settings, kept with the plugin, as the settings form's fields."""
from mfdrv_meshcore.meshcore_driver import MeshCoreDriver


def test_presets_from_meshcore_s_list():
    regs = MeshCoreDriver.regions(object.__new__(MeshCoreDriver))
    assert len(regs) >= 20 and len({r["id"] for r in regs}) == len(regs)
    usa = next(r for r in regs if r["name"] == "USA")
    assert usa["values"] == {"radio_freq": 910.525, "radio_bw": 62.5, "radio_sf": 7, "radio_cr": 5}
    eu = next(r for r in regs if r["name"] == "EU/UK (Narrow)")
    assert eu["values"] == {"radio_freq": 869.618, "radio_bw": 62.5, "radio_sf": 8, "radio_cr": 8}
    for r in regs:
        v = r["values"]
        assert 137 <= v["radio_freq"] <= 1020 and 7.8 <= v["radio_bw"] <= 500 and 5 <= v["radio_sf"] <= 12 and 5 <= v["radio_cr"] <= 8
