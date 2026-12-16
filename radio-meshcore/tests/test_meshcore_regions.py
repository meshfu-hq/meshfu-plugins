"""Regional defaults: MeshCore's suggested radio settings, kept with the plugin, as the settings form's fields."""
from mfdrv_meshcore.meshcore_driver import MeshCoreDriver


def test_presets_from_meshcore_s_list():
    regs = MeshCoreDriver.regions(object.__new__(MeshCoreDriver))
    assert len(regs) >= 20 and len({r["id"] for r in regs}) == len(regs)
    usa = next(r for r in regs if r["name"] == "USA")
    assert usa["values"] == {"radio_freq": 910.525, "radio_bw": 62.5, "radio_sf": 7, "radio_cr": 5, "repeat": False}
    eu = next(r for r in regs if r["name"] == "EU/UK (Narrow)")
    assert eu["values"] == {"radio_freq": 869.618, "radio_bw": 62.5, "radio_sf": 8, "radio_cr": 8, "repeat": False}
    for r in regs:
        v = r["values"]
        assert 137 <= v["radio_freq"] <= 1020 and 7.8 <= v["radio_bw"] <= 500 and 5 <= v["radio_sf"] <= 12 and 5 <= v["radio_cr"] <= 8



def test_a_refusal_with_client_repeat_on_says_why():
    import asyncio, pytest
    from meshcore import EventType
    from meshfu.drivers.base import RadioError
    d = object.__new__(MeshCoreDriver)
    now = {"radio_freq": {"value": 918.0}, "radio_bw": {"value": 62.5}, "radio_sf": {"value": 7}, "radio_cr": {"value": 5}, "repeat": {"value": True}}
    class Ev:
        type, payload = EventType.ERROR, {"error_code": 6}
    class MC:
        class commands:
            @staticmethod
            async def set_radio(*a):
                return Ev()
    with pytest.raises(RadioError, match="client repeat is on"):
        asyncio.run(d._set_settings(MC, {"radio_freq": 910.525}, now))
    with pytest.raises(RadioError, match="did not accept"):          # with repeat off, the plain refusal
        asyncio.run(d._set_settings(MC, {"radio_freq": 910.525, "repeat": False}, now))
