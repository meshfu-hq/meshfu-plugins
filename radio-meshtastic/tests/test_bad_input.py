"""Bad input from the air or a broker: what MeshFu must not take as it comes."""
import time

from mfdrv_meshtastic.meshtastic_driver import Seen, read_packet


def pos(lat, lon, **kw):
    return dict({"from": 0x4000BCE3, "to": 0xFFFFFFFF, "id": 7, "decoded": {"portnum": "POSITION_APP", "position": {"latitude": lat, "longitude": lon}}}, **kw)


def test_impossible_positions_are_not_kept():
    assert any(f["fact"] == "position" for f in read_packet(pos(46.8, 8.2), 1)["facts"])
    assert not any(f["fact"] == "position" for f in read_packet(pos(200.0, -210.0), 1)["facts"])


def test_the_broadcast_address_sends_nothing():
    assert read_packet(pos(46.8, 8.2, **{"from": 0xFFFFFFFF}), 1) is None and read_packet(pos(46.8, 8.2, **{"from": 0}), 1) is None


def test_a_wrong_clock_does_not_date_a_message():
    for stamp in (1000, 4000000000):
        assert abs(read_packet(pos(46.8, 8.2, rxTime=stamp), 1)["t"] - time.time()) < 5
    earlier = time.time() - 3600
    assert read_packet(pos(46.8, 8.2, rxTime=earlier), 1)["t"] == earlier       # a plausible stamp is kept


def test_the_same_packet_from_two_gateways_counts_once():
    s = Seen()
    assert not s.again(5, 0x1234567) and s.again(5, 0x1234567) and not s.again(6, 0x1234567) and not s.again(5, 0) and not s.again(5, 0)
