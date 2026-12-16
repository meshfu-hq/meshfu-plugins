"""Regional defaults: RNode community settings for each LoRa interface of the Loom."""
from mfdrv_reticulum.reticulum_driver import ReticulumDriver


def test_rnode_defaults_for_each_lora_interface():
    d = object.__new__(ReticulumDriver)
    d._api = lambda method, path, *a, **k: {"interfaces": [{"name": "LoRa", "type": "RNodeInterface"}, {"name": "Net", "type": "TCPClientInterface"}]}
    regs = d.regions()
    us = next(r for r in regs if r["id"] == "us")
    assert us["values"] == {"if.LoRa.region": "us", "if.LoRa.frequency": 915_000_000, "if.LoRa.bandwidth": 125000, "if.LoRa.spreadingfactor": 8,
                            "if.LoRa.codingrate": 5, "if.LoRa.txpower": 14}
    assert not any(k.startswith("if.Net.") for r in regs for k in r["values"])
    d._api = lambda method, path, *a, **k: {"interfaces": [{"name": "Net", "type": "TCPClientInterface"}]}
    assert d.regions() == []
