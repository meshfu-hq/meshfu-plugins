import pytest
from meshfu.core.store import Store
from meshfu.drivers.base import RadioError
from mfdrv_meshcore.meshcore_driver import PUBLIC_KEY, channel_packet, contact_facts, direct_packet, hashtag_key, is_private, parse_conn, rf_packet

KEY = "ab" * 32
CONTACTS = {KEY: {"adv_name": "Alice", "type": 1, "out_path_len": 2, "last_advert": 900, "adv_lat": 47.2, "adv_lon": 8.5}}


def test_conn_forms():
    assert parse_conn("tcp:10.0.0.1:5000") == ("tcp", "10.0.0.1", 5000)
    assert parse_conn("ble:AA:BB/123456") == ("ble", "AA:BB", "123456")
    for bad in ("tcp:host", "ble:AA/12x", "x"):
        with pytest.raises(RadioError):
            parse_conn(bad)


def test_which_channels_are_private():
    assert not is_private("Public", PUBLIC_KEY) and not is_private("#hike", hashtag_key("#hike")) and not is_private("x", bytes(16))
    assert is_private("Hikers", bytes(range(16))) and is_private("#hike", bytes(range(16)))


def test_messages_contacts_and_the_receive_log():
    s = Store(":memory:")
    s.record_packet("mc1", {"nolog": True, "facts": contact_facts(KEY, CONTACTS[KEY]) + contact_facts("cd" * 32, {"adv_name": "Silent", "type": 2, "out_path_len": -1})})
    n = s.node("mc1", KEY)
    assert (n["long_name"], n["role"], n["hops"], n["last_heard"], n["lat"]) == ("Alice", "companion", 2, 900, 47.2)
    assert s.node("mc1", "cd" * 32)["last_heard"] is None and s.node("mc1", "cd" * 32)["hops"] is None

    d = direct_packet({"pubkey_prefix": "abababababab", "text": "hi", "SNR": 7.5, "path_len": 255}, CONTACTS, "me")
    s.record_packet("mc1", d)
    m = s.messages("mc1", peer=KEY)[0]
    assert (m["text"], m["from_name"], m["snr"], m["hops"]) == ("hi", "Alice", 7.5, None)
    assert direct_packet({"pubkey_prefix": "ffffffffffff", "text": "?"}, CONTACTS, "me")["src"] == "ffffffffffff"

    c = channel_packet({"channel_idx": 3, "text": "Alice: on my way: now", "path_len": 1}, CONTACTS)
    s.record_packet("mc1", c)
    m = s.messages("mc1", channel=3)[0]
    assert (m["text"], m["from_name"], m["from_id"], m["hops"]) == ("on my way: now", "Alice", KEY, 1)
    assert channel_packet({"text": "no name here"}, CONTACTS)["facts"][0]["from_name"] is None

    r = rf_packet({"payload": "0a0b0c", "snr": -3.5, "rssi": -101, "recv_time": 5, "route_type": 1, "path": "x" * 500})
    s.record_packet("mc1", r)
    p = s.packets("mc1")[0]
    assert (p["kind"], p["size"], p["snr"], p["info"]) == ("rf", 3, -3.5, {"route_type": 1})
