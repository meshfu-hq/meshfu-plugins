import base64
import pytest
from meshfu.core.store import Store
from meshfu.drivers.base import RadioError
from mfdrv_meshtastic.meshtastic_driver import read_packet
from mfdrv_meshtastic_mqtt.meshtastic_mqtt import channel_hash, crypt, envelope_to_packet, full_key, parse_conn, text_envelope

ME = 0x70000001
OPEN = {"name": "LongFast", "key": base64.b64decode("AQ==")}
PRIV = {"name": "Hikers", "key": bytes(range(16))}


def test_conn_keys_and_hash():
    assert parse_conn("mqtt:broker.example") == ("broker.example", 1883, False) and parse_conn("mqtts:b:8884") == ("b", 8884, True)
    with pytest.raises(RadioError):
        parse_conn("tcp:host")
    assert len(full_key(b"\x01")) == 16 and full_key(b"") is None and full_key(b"\x02")[-1] == (full_key(b"\x01")[-1] + 1) & 0xFF
    assert channel_hash("LongFast", b"\x01") == 8                    # the well-known hash of the default channel
    assert crypt(PRIV["key"], 5, 6, crypt(PRIV["key"], 5, 6, b"hello")) == b"hello"


def test_a_message_goes_through_the_broker_and_back():
    raw, pid = text_envelope("over the wire", 0xAABBCCDD, PRIV, reply_to=77)
    assert b"over the wire" not in raw                               # it is encrypted on the way
    pkt = envelope_to_packet(raw, [OPEN, PRIV])
    ev = read_packet(pkt, ME)
    msg = [f for f in ev["facts"] if f["fact"] == "message"][0]
    assert (ev["via"], ev["src"], ev["channel"], msg["text"], msg["reply_to"], ev["packet_id"]) == ("mqtt", "!aabbccdd", 1, "over the wire", 77, pid)
    s = Store(":memory:")
    s.record_packet("mq1", ev)
    assert s.messages("mq1", channel=1)[0]["via"] == "mqtt" and s.node("mq1", "!aabbccdd")["via"] == "mqtt"
    locked = envelope_to_packet(raw, [OPEN])                        # without the key it is logged, not read
    assert "decoded" not in locked and read_packet(locked, ME)["kind"] == "encrypted"
    assert envelope_to_packet(b"\xff\xff not an envelope", [OPEN]) is None
