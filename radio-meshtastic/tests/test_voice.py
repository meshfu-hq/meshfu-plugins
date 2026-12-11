"""Push-to-talk voice as stock Meshtastic's Audio module does it: the packets are the firmware's own (header c0 de c2
and the Codec2 mode, then whole frames, 228 bytes at 1300 bit/s), what is heard is played, what cannot be is said, and
voice is not sent where the firmware would not play it."""
import base64
import numpy as np
import pytest
from meshfu.drivers.base import RadioError
from mfdrv_meshtastic import voice as V
from mfdrv_meshtastic.meshtastic_driver import MeshtasticDriver


def tone(seconds, hz=300):
    t = np.arange(int(seconds * V.RATE)) / V.RATE
    return (np.sin(2 * np.pi * hz * t) * 8000).astype("<i2").tobytes()


def test_packets_are_the_firmwares_own():
    s = V.Sender()
    out = []
    pcm = tone(3.3)
    for i in range(0, len(pcm), 5120):
        out += s.add(pcm[i:i + 5120])
    out += s.end()
    assert [len(p) for p in out[:2]] == [228, 228] and 4 < len(out[-1]) < 228      # 4 + 32 frames of 7 bytes, then the rest
    assert all(p[:4] == b"\xc0\xde\xc2\x04" for p in out)                          # Codec2 1300: the firmware's setting 5, minus one
    heard = [V.read_payload(p) for p in out]
    assert {b for b, _ in heard} == {1300}
    assert abs(sum(len(pcm) for _, pcm in heard) / 2 / V.RATE - 3.3) < 0.05


def test_every_mode_the_firmware_sends_is_played_but_the_old_ones():
    import pycodec2
    for mode, bitrate in V.MODES.items():
        c = pycodec2.Codec2(bitrate)
        frames = b"".join(bytes(c.encode(np.frombuffer(tone(c.samples_per_frame() / V.RATE), dtype="<i2").astype(np.int16))) for _ in range(3))
        got, pcm = V.read_payload(V.MAGIC + bytes([mode]) + frames)
        assert got == bitrate and len(pcm) == 3 * c.samples_per_frame() * 2
    with pytest.raises(V.VoiceError, match="1300 or 1200"):
        V.read_payload(V.MAGIC + b"\x06" + b"\0" * 8)                              # the firmware's default "700"
    with pytest.raises(V.VoiceError):
        V.read_payload(b"text, not voice")


def test_where_voice_may_be_sent():
    assert V.may_send({"region": "US", "use_preset": True, "modem_preset": "SHORT_FAST"}) is None
    assert V.may_send({"region": "US", "use_preset": True, "modem_preset": "MEDIUM_FAST"}) is None
    assert "too slow" in V.may_send({"region": "US", "use_preset": True, "modem_preset": "LONG_FAST"})
    assert "EU_868" in V.may_send({"region": "EU_868", "use_preset": True, "modem_preset": "SHORT_FAST"})
    assert V.may_send({"region": "US", "use_preset": False, "bandwidth": 250, "spread_factor": 7, "coding_rate": 5}) is None
    long_ = V.Sender()
    with pytest.raises(V.VoiceError, match="60 seconds"):
        long_.add(tone(V.MAX_SECONDS + 1))


class Iface:
    """A stand-in radio: its LoRa settings, and what would go on the air."""
    def __init__(self, preset="SHORT_FAST", region="US"):
        from meshtastic.protobuf import config_pb2
        L = config_pb2.Config.LoRaConfig
        self.localNode = type("N", (), {})()
        from meshtastic.protobuf import localonly_pb2
        self.localNode.localConfig = localonly_pb2.LocalConfig()
        self.localNode.localConfig.lora.region = L.RegionCode.Value(region)
        self.localNode.localConfig.lora.use_preset = True
        self.localNode.localConfig.lora.modem_preset = L.ModemPreset.Value(preset)
        self.sent = []

    def sendData(self, data, **kw):
        self.sent.append((data.SerializeToString() if hasattr(data, "SerializeToString") else bytes(data), kw))   # as the library does
        return type("P", (), {"id": len(self.sent)})()


def driver(iface):
    events = []
    d = MeshtasticDriver("tcp:127.0.0.1:4403", lambda ev, data=None: events.append((ev, data)))
    d.iface, d.state, d.my_num, d.me = iface, "connected", 0x1234, {"id": "!00001234"}
    return d, events


def test_the_driver_sends_and_hears_voice():
    iface = Iface()
    d, events = driver(iface)
    assert d.ptt_check()["ok"]
    d.ptt_begin(channel=1)
    pcm = tone(2.0)
    for i in range(0, len(pcm), 5120):
        d.ptt_audio(base64.b64encode(pcm[i:i + 5120]).decode())
    done = d.ptt_end()
    assert done["sent"] == len(iface.sent) == 2 and done["seconds"] == 2.0
    data, kw = iface.sent[0]
    assert len(data) == 228 and kw["portNum"] == 9 and kw["channelIndex"] == 1 and kw["wantAck"] is False and kw["priority"] == 127
    assert kw["destinationId"] == 0xFFFFFFFF
    with pytest.raises(RadioError, match="Press the button"):
        d.ptt_audio("AAAA")
    # heard: the same packets from another node become sound for the page
    for data, _ in iface.sent:
        d._on_receive({"from": 0xBEEF, "to": 0xFFFFFFFF, "channel": 1, "id": 7, "decoded": {"portnum": "AUDIO_APP", "payload": data}})
    heard = [e for k, e in events if k == "ptt"]
    assert len(heard) == 2 and heard[0]["from"] == "!0000beef" and heard[0]["bitrate"] == 1300 and heard[0]["ms"] == 1280
    assert sum(len(base64.b64decode(e["pcm"])) for e in heard) // 2 >= 2 * V.RATE
    d._on_receive({"from": 0xBEEF, "to": 0xFFFFFFFF, "decoded": {"portnum": "AUDIO_APP", "payload": V.MAGIC + b"\x06" + b"\0" * 4}})
    assert "1300 or 1200" in [e for k, e in events if k == "ptt"][-1]["error"]


def test_the_driver_refuses_where_the_firmware_would_not_play():
    for iface, why in ((Iface("LONG_FAST"), "too slow"), (Iface("SHORT_FAST", "EU_868"), "EU_868")):
        d, _ = driver(iface)
        assert not d.ptt_check()["ok"]
        with pytest.raises(RadioError, match=why):
            d.ptt_begin()
        assert not iface.sent


def test_one_person_talks_at_a_time():
    iface = Iface()
    d, _ = driver(iface)
    a = d.ptt_begin(channel=0)["session"]
    with pytest.raises(RadioError, match="Someone else is talking"):
        d.ptt_begin(channel=2)                                         # not cut into while A is talking
    d._ptt["last"] -= 6                                                # A's page went quiet: the radio is free again
    b = d.ptt_begin(channel=2)["session"]
    with pytest.raises(RadioError, match="turn to talk has ended"):
        d.ptt_audio(base64.b64encode(tone(0.5)).decode(), session=a)   # A's late pieces do not go into B's
    assert d.ptt_end(session=a) == {"sent": 0} and d._ptt["session"] == b
    d.ptt_audio(base64.b64encode(tone(0.5)).decode(), session=b)
    assert d.ptt_end(session=b)["sent"] == 1 and iface.sent[0][1]["channelIndex"] == 2


def test_a_damaged_voice_packet_is_logged():
    d, events = driver(Iface())
    import mfdrv_meshtastic.voice as VV
    real = VV.read_payload
    VV.read_payload = lambda payload: (_ for _ in ()).throw(ValueError("bad frame"))
    try:
        d._on_receive({"from": 0xBEEF, "to": 0xFFFFFFFF, "decoded": {"portnum": "AUDIO_APP", "payload": VV.MAGIC + b"\x04" + b"\0" * 7}})
    finally:
        VV.read_payload = real
    assert any(k == "log" and "voice packet not played" in e["text"] for k, e in events)


def test_asking_a_node_for_its_key():
    # newer firmware refuses a direct message without the other node's public key (PKI_SEND_FAIL_PUBLIC_KEY): "Ask for
    # its key" sends this radio's details and asks for the node's, which carry its key
    import threading
    from meshtastic.protobuf import mesh_pb2
    iface = Iface()
    iface.nodes = {"!0000beef": {"channel": 2, "user": {"id": "!0000beef"}}}
    iface.getMyNodeInfo = lambda: {"user": {"id": "!00001234", "longName": "Base", "shortName": "BS", "hwModel": "HELTEC_V3", "publicKey": base64.b64encode(b"k" * 32).decode()}}
    d, events = driver(iface)
    d.lock = threading.RLock()
    assert "its key" in d.node_tool("nodeinfo", "!0000beef")
    data, kw = iface.sent[-1]
    u = mesh_pb2.User(); u.ParseFromString(data)
    assert (u.long_name, u.public_key, kw["portNum"], kw["wantResponse"], kw["channelIndex"], kw["destinationId"]) == ("Base", b"k" * 32, 4, True, 2, "!0000beef")
    # the answer: its details with a key
    kw["onResponse"]({"decoded": {"portnum": "NODEINFO_APP", "user": {"id": "!0000beef", "publicKey": "a2V5"}}})
    said = [e for k, e in events if k == "tool"][-1]
    assert said["ok"] and "key has arrived" in said["text"]
    assert ("nodeinfo", "Ask for its key") in d.node_tools


def test_keys_for_direct_messages():
    # has_key: the radio holds the node's public key, or does not use keys for direct messages at all
    import threading
    from meshtastic.protobuf import admin_pb2
    iface = Iface()
    me = {"user": {"id": "!00001234"}}
    iface.getMyNodeInfo = lambda: me
    iface.nodes = {"!0000beef": {"user": {"id": "!0000beef"}}, "!0000cafe": {"user": {"id": "!0000cafe", "publicKey": base64.b64encode(b"c" * 32).decode()}}}
    iface.nodesByNum = {}
    sent = []
    iface.localNode._sendAdmin = lambda m: sent.append(m)
    d, _ = driver(iface)
    d.lock = threading.RLock()
    assert d.has_key("!0000beef") is True                   # no key of its own: the old way, channel keys
    iface.localNode.localConfig.security.private_key = b"p" * 32
    assert (d.has_key("!0000beef"), d.has_key("!0000cafe"), d.has_key("!00000001")) == (False, True, False)
    me["user"]["isLicensed"] = True
    assert d.has_key("!0000beef") is True                   # licensed amateur mode sends without keys
    me["user"]["isLicensed"] = False
    # add_contact: the node and its key go into the radio's own list, and the radio is then taken to hold it
    key = base64.b64encode(b"k" * 32).decode()
    assert d.add_contact("!0000beef", {"long_name": "Ridge camp", "short_name": "RIDG", "hw": "HELTEC_V3", "role": "CLIENT", "public_key": key})
    m = sent[-1]
    assert isinstance(m, admin_pb2.AdminMessage) and m.WhichOneof("payload_variant") == "add_contact"
    c = m.add_contact
    assert (c.node_num, c.user.id, c.user.long_name, c.user.short_name, c.user.public_key) == (0xBEEF, "!0000beef", "Ridge camp", "RIDG", b"k" * 32)
    assert d.has_key("!0000beef") is True and iface.nodesByNum[0xBEEF]["user"]["publicKey"] == key
    with pytest.raises(RadioError, match="not a Meshtastic key"):
        d.add_contact("!0000beef", {"public_key": "c2hvcnQ="})
