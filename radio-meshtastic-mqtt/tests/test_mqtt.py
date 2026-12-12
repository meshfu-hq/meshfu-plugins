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
    locked = envelope_to_packet(raw, [OPEN, {"name": "Hikers", "key": bytes(16)}])     # our channel, a key that does not open it: logged, not read
    assert "decoded" not in locked and read_packet(locked, ME)["kind"] == "encrypted" and locked["channel"] == 1
    assert envelope_to_packet(raw, [OPEN]) is None                  # not one of our channels at all: left out
    assert envelope_to_packet(b"\xff\xff not an envelope", [OPEN]) is None


def _plain_envelope(text, channel_id, sender=0xAABBCCDD):
    """What a gateway with MQTT encryption off uplinks: the packet decoded, under its channel's name."""
    from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2
    mp = mesh_pb2.MeshPacket(to=0xFFFFFFFF, id=1234, decoded=mesh_pb2.Data(portnum=portnums_pb2.PortNum.TEXT_MESSAGE_APP, payload=text.encode()))
    setattr(mp, "from", sender)
    return mqtt_pb2.ServiceEnvelope(packet=mp, channel_id=channel_id, gateway_id="!aabbccdd").SerializeToString()


def test_a_packet_on_none_of_our_channels_is_left_out():
    assert envelope_to_packet(_plain_envelope("secret plan", "SecretCh"), [OPEN, PRIV]) is None       # not filed under channel 0
    assert envelope_to_packet(_plain_envelope("hi", "Hikers"), [OPEN, PRIV])["channel"] == 1
    raw, _ = text_envelope("x", 0xAABBCCDD, {"name": "Other", "key": bytes(range(1, 17))})
    assert envelope_to_packet(raw, [OPEN, PRIV]) is None                                               # encrypted, and not ours
    # opened by a key whose slot the gateway calls by another name: filed under that slot
    from meshtastic.protobuf import mqtt_pb2
    raw, _ = text_envelope("renamed", 0xAABBCCDD, PRIV)
    env = mqtt_pb2.ServiceEnvelope(); env.ParseFromString(raw); env.channel_id = "Hikers2"
    pkt = envelope_to_packet(env.SerializeToString(), [OPEN, {"name": "Hikers", "key": PRIV["key"]}])
    assert pkt["channel"] == 1 and pkt["decoded"]["text"] == "renamed"


def test_a_channel_with_no_key_can_be_read():
    keyless = {"name": "Open", "key": b""}
    raw, _ = text_envelope("in the clear", 0xAABBCCDD, keyless)
    pkt = envelope_to_packet(raw, [OPEN, keyless])
    assert pkt["channel"] == 1 and pkt["decoded"]["text"] == "in the clear"


class _Client:
    def __init__(self):
        self.sent = []

    def publish(self, topic, raw):
        self.sent.append((topic, raw))
        return type("Info", (), {"rc": 0})()


def _driver(chans):
    from mfdrv_meshtastic_mqtt.meshtastic_mqtt import MeshtasticMqttDriver
    d = MeshtasticMqttDriver("mqtt:broker.example", lambda *a: None, {})
    d.state, d.chans, d.num, d.root, d.client = "connected", chans, ME, "msh/US", _Client()
    d.me = {"id": "!70000001", "name": "Listener"}
    return d


def test_a_direct_message_is_not_sent_on_a_public_channel_and_is_marked_on_a_private_one():
    d = _driver([OPEN, PRIV])
    with pytest.raises(RadioError, match="public"):
        d.send_text("just for you", channel=0, peer="!aabbccdd")
    assert d.client.sent == []                                       # nothing published
    out = d.send_text("just for you", channel=1, peer="!aabbccdd")
    assert out["ack"].startswith("sent: readable by anyone with the channel") and len(d.client.sent) == 1
    assert d.send_text("to all", channel=0)["ack"] == "sent"


def test_the_listener_keeps_its_node_number():
    from mfdrv_meshtastic_mqtt.meshtastic_mqtt import own_number
    a = own_number("mqtt.example", 1883, "msh/US", None, None)
    assert a == own_number("mqtt.example", 1883, "msh/US", None, None) and a >> 24 == 0x70
    assert a != own_number("mqtt.example", 1883, "msh/EU_868", None, None)
