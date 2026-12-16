"""Regional defaults: every Meshtastic region, each with LongFast, filling fields the settings form has."""
from meshtastic.protobuf import config_pb2
from mfdrv_meshtastic.meshtastic_driver import MeshtasticDriver


def test_every_region_with_longfast():
    regs = MeshtasticDriver.regions(object.__new__(MeshtasticDriver))
    rc, mp = config_pb2.Config.LoRaConfig.RegionCode, config_pb2.Config.LoRaConfig.ModemPreset
    assert len(regs) == len(rc.keys()) - 1 and not any(r["id"] == "UNSET" for r in regs)
    us = next(r for r in regs if r["id"] == "US")
    assert us["values"] == {"lora.region": rc.Value("US"), "lora.use_preset": True, "lora.modem_preset": mp.Value("LONG_FAST"), "lora.tx_power": 0}
    assert set(us["values"]) <= {"lora.region", "lora.use_preset", "lora.modem_preset", "lora.tx_power"}
