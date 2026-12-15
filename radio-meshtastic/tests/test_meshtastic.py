import asyncio
import pytest
from meshfu.core.store import Store
from meshfu.drivers.base import RadioError
from meshfu.drivers.host import DriverHost
from meshfu.drivers.base import fingerprint
from mfdrv_meshtastic.meshtastic_driver import is_private, nodedb_facts, parse_conn, read_packet

ME = 0x11111111


def pkt(port, body=None, **more):
    d = {"portnum": port}
    d.update(body or {})
    return dict({"from": 0xAABBCCDD, "to": 0xFFFFFFFF, "id": 77, "channel": 1, "rxTime": 1000, "rxSnr": 5.25, "rxRssi": -90, "hopStart": 3, "hopLimit": 1, "decoded": d}, **more)


def facts(ev, kind):
    return [f for f in ev["facts"] if f["fact"] == kind]


def test_conn_forms():
    assert parse_conn("tcp:10.0.0.1") == ("tcp", "10.0.0.1", 4403)
    assert parse_conn("tcp:host:4404") == ("tcp", "host", 4404)
    assert parse_conn("serial:/dev/ttyUSB0") == ("serial", "/dev/ttyUSB0")
    assert parse_conn("ble:AA:BB") == ("ble", "AA:BB")
    for bad in ("", "tcp:", "tcp:h:x", "usb:1"):
        with pytest.raises(RadioError):
            parse_conn(bad)


def test_private_channels_and_fingerprints():
    default = bytes.fromhex("d4f1bb3a20290759f0bcffabcf4e6901")
    assert not is_private(b"") and not is_private(b"\x01") and not is_private(default) and not is_private(default[:15] + b"\x05")
    assert is_private(bytes(range(16))) and is_private(bytes(32))
    assert fingerprint(bytes(range(16))) != fingerprint(bytes(32)) and bytes(range(16)).hex() not in fingerprint(bytes(range(16)))


def test_channel_text_becomes_a_message():
    ev = read_packet(pkt("TEXT_MESSAGE_APP", {"text": "hello", "replyId": 5, "emoji": 1}), ME)
    assert (ev["src"], ev["dst"], ev["kind"], ev["hops"], ev["snr"], ev["rssi"], ev["via"]) == ("!aabbccdd", "^all", "text", 2, 5.25, -90, "radio")
    m = facts(ev, "message")[0]
    assert (m["channel"], m["peer"], m["text"], m["reply_to"], m["emoji"]) == (1, None, "hello", 5, True)
    assert facts(ev, "node")[0]["hops"] == 2


def test_range_test_packets_become_messages():
    # the Range Test module sends "seq N" on its own port; the text comes as "text" or as raw payload bytes
    ev = read_packet(pkt("RANGE_TEST_APP", {"payload": b"seq 12"}), ME)
    assert ev["kind"] == "range_test"
    m = facts(ev, "message")[0]
    assert (m["channel"], m["peer"], m["text"], m["from_id"]) == (1, None, "seq 12", "!aabbccdd")
    assert facts(read_packet(pkt("RANGE_TEST_APP", {"text": "seq 3"}), ME), "message")[0]["text"] == "seq 3"
    assert facts(read_packet(pkt("RANGE_TEST_APP", {"payload": b""}), ME), "message") == []
    assert facts(read_packet(pkt("RANGE_TEST_APP", {"payload": b"seq 1"}, to=0x22222222), ME), "message") == []


def test_direct_text_is_ours_only_when_addressed_to_us():
    ours = read_packet(pkt("TEXT_MESSAGE_APP", {"text": "psst"}, to=ME), ME)
    assert facts(ours, "message")[0]["peer"] == "!aabbccdd" and facts(ours, "message")[0]["channel"] is None
    theirs = read_packet(pkt("TEXT_MESSAGE_APP", {"text": "psst"}, to=0x22222222), ME)
    assert facts(theirs, "message") == [] and theirs["dst"] == "!22222222"


def test_position_telemetry_nodeinfo_and_mqtt():
    ev = read_packet(pkt("POSITION_APP", {"position": {"latitude": 47.1, "longitude": 8.5, "altitude": 300, "precisionBits": 13}}, viaMqtt=True), ME)
    p = facts(ev, "position")[0]
    assert (p["lat"], p["precision"], p["channel"], ev["via"]) == (47.1, 13, 1, "mqtt")
    ev = read_packet(pkt("TELEMETRY_APP", {"telemetry": {"deviceMetrics": {"batteryLevel": 71, "voltage": 3.9, "airUtilTx": 1.5}, "environmentMetrics": {"temperature": 4.0, "flag": True}}}), ME)
    assert facts(ev, "metric")[0]["values"] == {"battery": 71, "voltage": 3.9, "air_util_tx": 1.5, "temperature": 4.0}
    assert [f for f in facts(ev, "node") if f.get("battery") == 71]
    ev = read_packet(pkt("NODEINFO_APP", {"user": {"longName": "Alpha", "shortName": "ALFA", "hwModel": "HELTEC_V3", "raw": object()}}), ME)
    assert facts(ev, "node")[1]["long_name"] == "Alpha" and "raw" not in ev["info"]["decoded"]


def test_acks_encrypted_and_missing_sender():
    assert facts(read_packet(pkt("ROUTING_APP", {"requestId": 9, "routing": {"errorReason": "NONE"}}), ME), "ack")[0]["ack"] == "delivered"
    assert facts(read_packet(pkt("ROUTING_APP", {"requestId": 9, "routing": {"errorReason": "NONE"}}, **{"from": ME}), ME), "ack")[0]["ack"] == "sent"
    assert facts(read_packet(pkt("ROUTING_APP", {"requestId": 9, "routing": {"errorReason": "MAX_RETRANSMIT"}}), ME), "ack")[0]["ack"] == "failed: MAX_RETRANSMIT"
    enc = dict(pkt(None), decoded=None, encrypted=b"\x00\x01")
    assert read_packet(enc, ME)["kind"] == "encrypted"
    assert read_packet({"to": 1}, ME) is None


def test_what_the_radio_already_knew_goes_in_without_a_packet_or_a_false_heard():
    s = Store(":memory:")
    f = nodedb_facts({"num": 0xAABBCCDD, "user": {"longName": "Alpha"}, "lastHeard": 500, "position": {"latitude": 1.0, "longitude": 2.0, "time": 400}})
    f += nodedb_facts({"num": 0xAABBCCDE, "user": {"longName": "Never heard"}})
    for _ in range(2):                           # connecting twice must not double the trail
        s.record_packet("mt1", {"nolog": True, "facts": f})
    assert s.packets("mt1") == [] and len(s.tracks("mt1", hours=1e9)) == 1
    assert s.node("mt1", "!aabbccdd")["last_heard"] == 500 and s.node("mt1", "!aabbccde")["last_heard"] is None
    s.record_packet("mt1", read_packet(pkt("TEXT_MESSAGE_APP", {"text": "hi"}), ME))
    assert s.messages("mt1", channel=1)[0]["from_name"] == "Alpha"


def test_a_radio_that_cannot_be_reached_says_why_and_is_tried_again():
    async def go():
        host = DriverHost(lambda *a: None, lambda *a: None, backoff_scale=0.01)
        r = host.add("mt1", "meshtastic", "tcp:127.0.0.1:1")
        r.start()
        for _ in range(400):
            if r.restarts >= 2:
                break
            await asyncio.sleep(0.05)
        assert r.restarts >= 2 and ("refused" in r.status["error"].lower() or r.status["state"] == "connecting"), r.status
        await host.close()
    asyncio.run(go())


def test_a_meshtastic_waypoint_packet_is_read():
    from mfdrv_meshtastic.meshtastic_driver import read_packet
    pkt = {"from": 0xAABBCCDD, "to": 0xFFFFFFFF, "id": 5, "channel": 1, "decoded": {"portnum": "WAYPOINT_APP", "waypoint": {"id": 99, "latitudeI": 470000000, "longitudeI": 80000000, "expire": 2000000000, "name": "Hut", "icon": 127968}}}
    f = [x for x in read_packet(pkt, 1)["facts"] if x["fact"] == "waypoint"][0]
    assert (f["wp_id"], f["name"], round(f["lat"], 3), f["icon"], f["deleted"]) == (99, "Hut", 47.0, "🏠", False)
    gone = dict(pkt, decoded={"portnum": "WAYPOINT_APP", "waypoint": {"id": 99}})
    assert [x for x in read_packet(gone, 1)["facts"] if x["fact"] == "waypoint"][0]["deleted"] is True


def test_the_meshfu_channel_is_offered_never_in_slot_0_and_shares_no_position(monkeypatch):
    # docs/MESHFU-CHANNEL.md: on Meshtastic the primary channel's name sets the radio's frequency slot
    import base64, hashlib, pytest
    from meshtastic.protobuf import channel_pb2, config_pb2, localonly_pb2
    from mfdrv_meshtastic import meshtastic_driver as MD
    from meshfu.drivers.base import RadioError
    key = hashlib.sha256(b"#meshfu").digest()[:16]
    assert MD.MeshtasticDriver.known_channels[0][:2] == ("MeshFu", base64.b64encode(key).decode())

    class Node:
        def __init__(self):
            self.channels = [channel_pb2.Channel(index=i, role=1 if i == 0 else 0) for i in range(MD.MAX_CHANNELS)]
            self.localConfig = localonly_pb2.LocalConfig()
            self.localConfig.lora.use_preset = True
            self.localConfig.lora.modem_preset = config_pb2.Config.LoRaConfig.ModemPreset.Value("LONG_FAST")
            self.written = []

        def writeChannel(self, i):
            self.written.append(i)
    node = Node()
    d = MD.MeshtasticDriver("tcp:127.0.0.1:4403", lambda *a: None)
    d.iface = type("I", (), {"localNode": node})()
    d.state = "connected"
    import threading
    d.lock = threading.RLock()                      # made by start(), which a stand-in skips
    monkeypatch.setattr(MD.time, "sleep", lambda s: None)
    b64 = base64.b64encode(key).decode()
    with pytest.raises(RadioError, match="slot 0"):
        d.set_channel(0, "MeshFu", b64)
    assert node.written == [] and node.channels[0].settings.name == ""
    out = d.set_channel(1, "MeshFu", b64)
    one = next(c for c in out if c["index"] == 1)
    assert one["used"] and one["name"] == "MeshFu" and one["key_b64"] == b64 and one["precision"] == 0 and not one["private"]
    # any other new channel shares no position either until the person chooses a precision (options that turn something on start off)
    out = d.set_channel(2, "Team", base64.b64encode(b"\x07" * 16).decode())
    assert next(c for c in out if c["index"] == 2)["precision"] == 0
    # a channel already in use keeps what it is set to when edited without a precision
    node.channels[2].settings.module_settings.position_precision = 13
    out = d.set_channel(2, "Team", base64.b64encode(b"\x07" * 16).decode())
    assert next(c for c in out if c["index"] == 2)["precision"] == 13


def test_the_time_zone_hint_says_what_it_is_for_and_its_format():
    from mfdrv_meshtastic import meshtastic_settings as S
    h = S.HINTS["device.tzdef"]
    assert "clock on the radio's screen" in h and "EST5EDT,M3.2.0,M11.1.0" in h


# ---- contact links: the QR code the phone apps show for "Share contact" (https://meshtastic.org/v/#...)
def _app_link(num=0xA1B2C3D4, key=bytes(range(32)), long_name="Sam Lee", short_name="SAM", **more):
    """A link made the way the Meshtastic library makes one (Node.getContactURL)."""
    import base64
    from meshtastic.protobuf import admin_pb2, mesh_pb2
    c = admin_pb2.SharedContact(node_num=num, **more)
    c.user.id, c.user.long_name, c.user.short_name = "!%08x" % num, long_name, short_name
    c.user.hw_model = mesh_pb2.HardwareModel.Value("HELTEC_V3")
    if key:
        c.user.public_key = key
    s = base64.urlsafe_b64encode(c.SerializeToString()).decode("ascii")
    return "https://meshtastic.org/v/#" + s.replace("=", "")


def test_a_contact_link_from_the_apps_is_read():
    import base64
    from mfdrv_meshtastic.meshtastic_driver import read_contact_link
    c = read_contact_link(_app_link())
    assert c == {"node_id": "!a1b2c3d4", "long_name": "Sam Lee", "short_name": "SAM", "hw": "HELTEC_V3", "role": "CLIENT", "public_key": base64.b64encode(bytes(range(32))).decode()}
    # inside a message, with padding, or with a query before the #: the same contact
    assert read_contact_link("Add me: %s thanks" % _app_link())["node_id"] == "!a1b2c3d4"
    assert read_contact_link(_app_link() + "==")["public_key"] == c["public_key"]
    assert read_contact_link(_app_link().replace("/v/#", "/v/?add=true#"))["node_id"] == "!a1b2c3d4"


def test_what_is_not_a_usable_contact_link_is_refused_in_plain_words():
    from mfdrv_meshtastic.meshtastic_driver import read_contact_link
    for text, word in (("", "not a Meshtastic contact link"), ("https://meshtastic.org/e/#CgMSAQE", "not a Meshtastic contact link"),
                       ("https://meshtastic.org/v/#!!!", "not a Meshtastic contact link"), ("https://meshtastic.org/v/#AAAA", "could not be read"),
                       (_app_link(key=b""), "carries no key"), (_app_link(num=0).replace("!00000000", "x"), "names no node")):
        with pytest.raises(RadioError) as e:
            read_contact_link(text)
        assert word in str(e.value), (text, str(e.value))


def test_a_contact_link_made_here_is_one_the_apps_read():
    import base64
    from meshtastic.protobuf import admin_pb2
    from mfdrv_meshtastic.meshtastic_driver import contact_link, read_contact_link
    key = base64.b64encode(bytes(range(1, 33))).decode()
    link = contact_link(0x0A0B0C0D, {"longName": "Base camp", "shortName": "BASE", "hwModel": "T_DECK", "role": "ROUTER", "publicKey": key, "isUnmessagable": False})
    assert link.startswith("https://meshtastic.org/v/#") and "=" not in link
    b64 = link.split("#")[1]
    c = admin_pb2.SharedContact()
    c.ParseFromString(base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4)))          # as Node.setURL-style readers do
    assert (c.node_num, c.user.id, c.user.long_name, c.user.short_name, bytes(c.user.public_key)) == (0x0A0B0C0D, "!0a0b0c0d", "Base camp", "BASE", bytes(range(1, 33)))
    assert not c.manually_verified and not c.should_ignore
    assert read_contact_link(link) == {"node_id": "!0a0b0c0d", "long_name": "Base camp", "short_name": "BASE", "hw": "T_DECK", "role": "ROUTER", "public_key": key}


def test_a_refusal_for_want_of_a_key_corrects_the_copy_of_the_radios_list():
    """Seen on a real radio: the radio had dropped a node from its list, the library's copy still showed the node's key,
    and the radio refused the message (PKI_SEND_FAIL_PUBLIC_KEY). The copy is corrected, so has_key answers as the
    radio would and MeshFu can put the key back."""
    from types import SimpleNamespace
    from mfdrv_meshtastic.meshtastic_driver import MeshtasticDriver
    heard = []
    d = MeshtasticDriver("tcp:127.0.0.1", lambda kind, data: heard.append((kind, data)))
    node = lambda: {"num": 0x0A0B0C0D, "user": {"id": "!0a0b0c0d", "longName": "Sam", "publicKey": "AAAA"}}
    d.iface, d.my_num = SimpleNamespace(nodes={"!0a0b0c0d": node()}, nodesByNum={0x0A0B0C0D: node()}), ME
    d._dm_peers = {77: "!0a0b0c0d"}
    refusal = {"from": ME, "to": ME, "id": 5, "decoded": {"portnum": "ROUTING_APP", "requestId": 77, "routing": {"errorReason": "PKI_SEND_FAIL_PUBLIC_KEY"}}}
    d._on_receive(refusal)
    assert "publicKey" not in d.iface.nodes["!0a0b0c0d"]["user"] and "publicKey" not in d.iface.nodesByNum[0x0A0B0C0D]["user"]
    assert d.iface.nodes["!0a0b0c0d"]["user"]["longName"] == "Sam"                     # only the key is dropped
    assert [f["ack"] for k, ev in heard for f in ev.get("facts", []) if f["fact"] == "ack"] == ["failed: PKI_SEND_FAIL_PUBLIC_KEY"]
    # another refusal (some other reason, or a packet this program did not send to one node) changes nothing
    d.iface.nodes["!0a0b0c0d"]["user"]["publicKey"] = "AAAA"
    d._on_receive(dict(refusal, decoded={"portnum": "ROUTING_APP", "requestId": 77, "routing": {"errorReason": "MAX_RETRANSMIT"}}))
    d._on_receive(dict(refusal, decoded={"portnum": "ROUTING_APP", "requestId": 78, "routing": {"errorReason": "PKI_SEND_FAIL_PUBLIC_KEY"}}))
    assert d.iface.nodes["!0a0b0c0d"]["user"]["publicKey"] == "AAAA"
    # a node forgotten on the radio is gone from the copy as well
    d._drop_key("!0a0b0c0d", whole=True)
    assert d.iface.nodes == {} and d.iface.nodesByNum == {}


def test_sends_keep_to_the_radios_own_pace(monkeypatch):
    """Seen on a real radio: a second text within 2 seconds of the first was dropped by the radio and stayed "pending"
    for good. The firmware takes a text every 2 seconds, a position, waypoint or request for readings every 10, a route
    trace every 30. Texts wait their turn; the others are refused at once with the time left."""
    import time as real_time
    from types import SimpleNamespace
    import mfdrv_meshtastic.meshtastic_driver as M
    clock, slept, sent = [1000.0], [], []
    monkeypatch.setattr(M.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(M.time, "sleep", lambda s: (slept.append(round(s, 1)), clock.__setitem__(0, clock[0] + s)))
    d = M.MeshtasticDriver("tcp:127.0.0.1", lambda kind, data: None)
    d.state, d.me, d.my_num, d.lock = "connected", {"id": "!11111111", "name": "Me"}, ME, __import__("threading").RLock()
    d.iface = SimpleNamespace(nodes={}, nodesByNum={}, sendText=lambda text, **kw: (sent.append(text), SimpleNamespace(id=len(sent)))[1])
    for text in ("one", "two", "three"):
        d.send_text(text, peer="!0a0b0c0d")
    assert sent == ["one", "two", "three"] and slept == [2.2, 2.2]                      # each waited its turn; none was dropped
    assert d._dm_peers == {1: "!0a0b0c0d", 2: "!0a0b0c0d", 3: "!0a0b0c0d"}
    clock[0] += 5
    d.send_text("later")
    assert slept == [2.2, 2.2]                                                          # nothing to wait for by then
    d._pace("waypoint")
    with pytest.raises(RadioError) as e:
        d._pace("waypoint")
    assert str(e.value) == "The radio accepts one waypoint every 10 seconds. Try again in 11 seconds."
    clock[0] += 10.6
    d._pace("waypoint")                                                                 # and again once the time has passed
    d._pace("trace")
    with pytest.raises(RadioError) as e:
        d._pace("trace")
    assert "one route trace every 30 seconds" in str(e.value)
    d.state = "disconnected"
    with pytest.raises(RadioError) as e:
        d.send_text("no radio")
    assert "not connected" in str(e.value) and slept == [2.2, 2.2]                      # said at once, with no wait first


def test_a_node_is_marked_as_a_favorite_once_and_never_on_a_client_base():
    """The radio never drops a favorite from its own list when the list is full (firmware source, NodeDB). The mark is
    set once, with nothing sent for a node already marked or not in the radio's list, and not at all on a Client Base
    radio, where a favorite is a node whose messages it always passes on."""
    import threading
    from types import SimpleNamespace
    from meshtastic.protobuf import config_pb2
    from mfdrv_meshtastic.meshtastic_driver import MeshtasticDriver
    from meshfu.drivers.base import RadioError
    sent = []
    role = [config_pb2.Config.DeviceConfig.Role.Value("CLIENT")]
    local = SimpleNamespace(setFavorite=lambda n: sent.append(("set", n)), removeFavorite=lambda n: sent.append(("remove", n)),
                            localConfig=SimpleNamespace(device=SimpleNamespace(role=role[0])))
    d = MeshtasticDriver("tcp:127.0.0.1", lambda kind, data: None)
    d.lock, d.me = threading.Lock(), {"id": "!0000aaaa"}
    d.iface = SimpleNamespace(localNode=local, nodes={"!0a0b0c0d": {"num": 1, "user": {}}, "!0000aaaa": {"num": 2, "user": {}}, "!0e0e0e0e": {"num": 3, "isFavorite": True}})
    d._iface = lambda: d.iface
    assert d.favorite("!0a0b0c0d") == "set" and sent == [("set", "!0a0b0c0d")]
    assert d.favorite("!0a0b0c0d") == "already" and d.favorite("!0e0e0e0e") == "already" and len(sent) == 1
    assert d.favorite("!99999999") == "absent" and d.favorite("!0000aaaa") == "absent" and len(sent) == 1     # not in its list; itself
    assert d.favorite("!0e0e0e0e", on=False) == "set" and sent[-1] == ("remove", "!0e0e0e0e")
    local.localConfig.device.role = config_pb2.Config.DeviceConfig.Role.Value("CLIENT_BASE")
    with pytest.raises(RadioError):
        d.favorite("!0e0e0e0e")
    assert len(sent) == 2
    assert "favorite" in MeshtasticDriver.extras and "acks_always" in MeshtasticDriver.capabilities


def test_a_sender_that_allows_no_hops_is_heard_directly():
    """A node whose "number of hops" is 0 starts its packets with 0 hops, and the library leaves zeros out: such a
    packet had no hop count here, so "{hops}" in a quick response could not be filled. Heard from its own sender
    (the relay byte) with nothing left, it is 0 hops; without that it stays unknown, as for old firmware."""
    from mfdrv_meshtastic.meshtastic_driver import hops_taken, read_packet
    text = {"portnum": "TEXT_MESSAGE_APP", "text": "hi"}
    base = {"from": 0xAABBCCDD, "to": 0xFFFFFFFF, "id": 5, "channel": 0, "rxTime": 1000, "rxSnr": 6.0, "rxRssi": -60, "decoded": text}
    assert hops_taken(dict(base, hopStart=3, hopLimit=3)) == 0 and hops_taken(dict(base, hopStart=3, hopLimit=1)) == 2
    assert hops_taken(dict(base, hopStart=3)) == 3                                     # none left: the zero is left out
    assert hops_taken(dict(base, relayNode=0xDD)) == 0                                 # number of hops 0, heard from the sender itself
    assert hops_taken(dict(base, relayNode=0x11)) is None                              # passed on by another node: old firmware, unknown
    assert hops_taken(dict(base, hopLimit=2, relayNode=0xDD)) is None                  # hops left but no start: old firmware
    assert hops_taken(base) is None
    out = read_packet(dict(base, relayNode=0xDD), ME)
    assert out["hops"] == 0 and out["facts"][0]["hops"] == 0 and next(f for f in out["facts"] if f["fact"] == "message")["text"] == "hi"


def _tak(callsign="ALPHA", uid="ANDROID-0123456789abcdef", **more):
    from meshtastic.protobuf import atak_pb2
    t = atak_pb2.TAKPacket()
    t.contact.callsign, t.contact.device_callsign = callsign, uid
    t.group.team, t.group.role, t.status.battery = 9, 5, 64
    return t


def test_a_tak_packet_from_an_atak_phone_is_read_in_plain_values():
    """Port 72, as the official ATAK plugin sends it: who and where, or what was said. Receipts and packets whose words
    are still packed for the air are not words for anyone."""
    from mfdrv_meshtastic.meshtastic_driver import read_tak
    t = _tak()
    t.pli.latitude_i, t.pli.longitude_i, t.pli.altitude, t.pli.speed, t.pli.course = 445000000, -725000000, 187, 3, 271
    ev = read_packet(pkt("ATAK_PLUGIN", {"payload": t.SerializeToString()}), ME)
    assert ev["kind"] == "atak" and ev["info"]["tak"] == {"callsign": "ALPHA", "uid": "ANDROID-0123456789abcdef", "team": "Blue", "role": "Medic", "battery": 64,
                                                         "position": {"lat": 44.5, "lon": -72.5, "alt": 187, "speed": 3, "course": 271}}
    assert facts(ev, "node")                                                     # and the radio that carried it was heard, as for any packet
    c = _tak(uid="ANDROID-0123456789abcdef|6d1a5c0e")
    c.chat.message, c.chat.to = "Roger", "All Chat Rooms"
    said = read_tak(c.SerializeToString())
    assert said["uid"] == "ANDROID-0123456789abcdef" and said["chat"] == {"text": "Roger", "to": "All Chat Rooms", "id": "6d1a5c0e"}
    c.chat.to = "ANDROID-fedcba9876543210"
    assert read_tak(c.SerializeToString())["chat"]["to"] == "ANDROID-fedcba9876543210"
    c.chat.message = "ACK:D:6d1a5c0e"
    assert read_tak(c.SerializeToString()) is None                               # a receipt
    z = _tak()
    z.pli.latitude_i = z.pli.longitude_i = 0
    assert read_tak(z.SerializeToString()) is None                               # no place at all
    packed = _tak()
    packed.is_compressed = True
    packed.pli.latitude_i = 1
    assert read_tak(packed.SerializeToString()) == {"compressed": True}
    assert read_tak(b"\x08\x01\x12\x05\n\x03\xff\xfe\xfd") == {"compressed": True} and read_tak(b"\xff\xff\xff") is None and read_tak(b"") is None
    assert "tak" not in read_packet(pkt("ATAK_PLUGIN", {"payload": b"\xff\xff"}), ME)["info"]


def test_a_tak_packet_goes_out_on_a_private_channel_only(monkeypatch):
    import base64, threading
    from meshtastic.protobuf import atak_pb2, channel_pb2, localonly_pb2
    from mfdrv_meshtastic import meshtastic_driver as MD
    sent, emitted = [], []

    class Node:
        def __init__(self):
            self.channels = [channel_pb2.Channel(index=i, role=1 if i == 0 else 0) for i in range(MD.MAX_CHANNELS)]
            self.channels[0].settings.psk = b"\x01"                              # the stock public key
            self.channels[1].role = 2
            self.channels[1].settings.name, self.channels[1].settings.psk = "Team", b"\x07" * 32
            self.localConfig = localonly_pb2.LocalConfig()

    class Iface:
        localNode = Node()
        def sendData(self, payload, **kw):
            sent.append((payload, kw))
            return type("P", (), {"id": 4242})()
    d = MD.MeshtasticDriver("tcp:127.0.0.1:4403", lambda kind, data: emitted.append((kind, data)))
    d.iface, d.state, d.lock, d.me = Iface(), "connected", threading.RLock(), {"id": "!11111111"}
    for bad in (0, 3):                                                           # the public channel, and a slot that is not in use
        with pytest.raises(RadioError, match="private channel"):
            d.send_tak(bad, "ALPHA", "ANDROID-a", lat=44.5, lon=-72.5)
    with pytest.raises(RadioError):
        d.send_tak(1, "", "ANDROID-a", lat=44.5, lon=-72.5)
    with pytest.raises(RadioError, match="out of range"):
        d.send_tak(1, "ALPHA", "ANDROID-a", lat=95, lon=0)
    assert sent == []
    out = d.send_tak(1, "ALPHA", "ANDROID-a", lat=44.5, lon=-72.5, alt=187.9, speed=3.7, course=271.2, team="Dark Blue", role="Medic", battery=64)
    payload, kw = sent[0]
    t = atak_pb2.TAKPacket(); t.ParseFromString(payload)
    assert out["kind"] == "position" and kw["portNum"] == 72 and kw["channelIndex"] == 1 and kw["wantAck"] is False and kw["hopLimit"] == 3 and kw["destinationId"] == MD.BROADCAST
    assert not t.is_compressed and t.contact.callsign == "ALPHA" and t.contact.device_callsign == "ANDROID-a" and t.group.team == 9 and t.group.role == 5 and t.status.battery == 64
    assert (t.pli.latitude_i, t.pli.longitude_i, t.pli.altitude, t.pli.speed, t.pli.course) == (445000000, -725000000, 187, 3, 271)
    assert emitted[-1][0] == "packet" and emitted[-1][1]["kind"] == "atak" and emitted[-1][1]["info"]["tak"]["position"]["lat"] == 44.5
    with pytest.raises(RadioError, match="every 3 seconds"):                     # the radio's own pace is kept
        d.send_tak(1, "ALPHA", "ANDROID-a", lat=44.5, lon=-72.5)
    d._paced.clear()
    d.send_tak(1, "ALPHA", "ANDROID-a", text="x" * 400, message_id="m-1")
    t = atak_pb2.TAKPacket(); t.ParseFromString(sent[-1][0])
    assert t.chat.to == "All Chat Rooms" and 150 < len(t.chat.message) < 199 and set(t.chat.message) == {"x"} and len(sent[-1][0]) <= 228      # cut to what one packet holds beside the names
    assert t.contact.device_callsign == "ANDROID-a|m-1" and "send_tak" in MD.MeshtasticDriver.extras
    d._paced.clear()
    d.send_tak(1, "ALPHA", "ANDROID-a", text="for you", to="ANDROID-b")
    t = atak_pb2.TAKPacket(); t.ParseFromString(sent[-1][0])
    assert t.chat.to == "ANDROID-b" and t.chat.message == "for you"


# ---- remote settings of another node: each wait is bounded, a refusal and silence are told apart, the session key is
# renewed before a restart when it is old (a lost answer held the radio for 300 s, so a restart was
# never sent and the page said "did not respond within 90 s")
def _remote_driver(answer="ack", delay=0.05):
    import threading as th
    from meshtastic.util import Acknowledgment
    from meshtastic.protobuf import localonly_pb2, module_config_pb2
    import mfdrv_meshtastic.meshtastic_driver as MD
    sent = []

    class Node:
        def __init__(self, iface, nid):
            self.iface, self.nodeNum = iface, nid
            self.localConfig, self.moduleConfig = localonly_pb2.LocalConfig(), localonly_pb2.LocalModuleConfig()
        def _reply(self):
            def go():
                time.sleep(delay)
                a = self.iface._acknowledgment
                if answer == "ack":
                    a.receivedAck = True
                elif answer == "nak":
                    a.receivedNak = True
                elif answer == "implicit":
                    a.receivedImplAck = True
            if answer != "silent":
                th.Thread(target=go, daemon=True).start()
        def _sendAdmin(self, p, wantResponse=True, onResponse=None):
            sent.append(("admin", p))
            self._reply()
        def onResponseRequestSettings(self, p):
            pass
        def writeConfig(self, section):
            sent.append(("write", section)); self._reply()
        def reboot(self, secs):
            sent.append(("reboot", secs)); self._reply()
        def shutdown(self, secs):
            sent.append(("shutdown", secs)); self._reply()

    class Iface:
        def __init__(self):
            self._acknowledgment = Acknowledgment()
            self.nodes_ = {}
        def getNode(self, nid, req=True):
            return self.nodes_.setdefault(nid, Node(self, nid))

    d = MD.MeshtasticDriver("tcp:127.0.0.1:4403", lambda kind, data: None)
    d.iface, d.state, d.lock, d.me = Iface(), "connected", th.RLock(), {"id": "!11111111"}
    d._iface = lambda: d.iface
    d.REMOTE_WAIT_S = 1
    return d, sent


import time


def test_remote_read_answered():
    d, sent = _remote_driver("ack")
    fields = d.remote_settings("!a1b2c3d4", "position")
    assert fields and sent[0][0] == "admin" and sent[0][1].HasField("get_config_request")


def test_remote_refused_and_silent_are_told_apart():
    d, _ = _remote_driver("nak")
    with pytest.raises(RadioError, match="refused"):
        d.remote_settings("!a1b2c3d4", "position")
    d, _ = _remote_driver("silent")
    t0 = time.monotonic()
    with pytest.raises(RadioError, match="did not answer the request for its settings within 1 s"):
        d.remote_settings("!a1b2c3d4", "position")
    assert time.monotonic() - t0 < 3                                   # bounded, not the library's 300 s
    assert d.lock.acquire(blocking=False)                              # and the radio is free again for the next request
    d.lock.release()


def test_restart_renews_an_old_session_key_and_reports_the_answer():
    d, sent = _remote_driver("ack")
    out = d.remote_action("!a1b2c3d4", "reboot")
    kinds = [k for k, _ in sent]
    assert kinds == ["admin", "reboot"] and sent[0][1].get_config_request == 8      # SESSIONKEY_CONFIG first, then the restart
    assert "confirmed" in out
    sent.clear()
    d.remote_action("!a1b2c3d4", "reboot")                             # key fresh: no second request for it
    assert [k for k, _ in sent] == ["reboot"]
    d._key_t["!a1b2c3d4"] -= 1000                                      # now old
    sent.clear()
    d.remote_action("!a1b2c3d4", "reboot")
    assert [k for k, _ in sent] == ["admin", "reboot"]


def test_restart_heard_only_through_a_relay_says_so():
    d, _ = _remote_driver("implicit")
    d._key_t = {"!a1b2c3d4": time.monotonic()}
    out = d.remote_action("!a1b2c3d4", "reboot")
    assert "has not confirmed" in out


def test_restart_not_answered_raises_quickly():
    d, sent = _remote_driver("silent")
    d._key_t = {"!a1b2c3d4": time.monotonic()}
    with pytest.raises(RadioError, match="did not answer the restart"):
        d.remote_action("!a1b2c3d4", "reboot")
    assert [k for k, _ in sent] == ["reboot"]


def test_remote_change_waits_for_the_node():
    d, sent = _remote_driver("ack")
    out = d.remote_set("!a1b2c3d4", "position", {"position.position_broadcast_secs": 1800})
    assert out and ("write", "position") in sent


def test_position_asked_where_the_node_shares_it_and_an_empty_answer_is_explained():
    # A handheld that shares its position only on channel 1: asked on channel 0 it acknowledged and sent
    # nothing, and the page said nothing at all
    import threading as th
    import mfdrv_meshtastic.meshtastic_driver as MD
    sent, emitted = [], []

    class Iface:
        nodes = {"!a1b2c3d4": {"channel": 0}}
        def sendData(self, payload, **kw):
            sent.append(kw)
            return type("P", (), {"id": 7})()
    d = MD.MeshtasticDriver("tcp:127.0.0.1:4403", lambda kind, data: emitted.append((kind, data)))
    d.iface, d.state, d.lock, d.me, d.my_num = Iface(), "connected", th.RLock(), {"id": "!11111111"}, 0x11111111
    d._iface = lambda: d.iface
    d.node_tool("position", "!a1b2c3d4")
    assert sent[-1]["channelIndex"] == 0                                # nothing heard yet: the channel it was last heard on
    d._on_receive({"from": 0xA1B2C3D4, "fromId": "!a1b2c3d4", "to": 0xFFFFFFFF, "channel": 1, "id": 5, "rxTime": 1, "decoded":
                   {"portnum": "POSITION_APP", "position": {"latitude": 44.2, "longitude": -72.4, "precisionBits": 32}}})
    d._paced.clear()
    d.node_tool("position", "!a1b2c3d4")
    assert sent[-1]["channelIndex"] == 1                                # asked where it shares its position
    d._on_receive({"from": 0xA1B2C3D4, "fromId": "!a1b2c3d4", "to": 0xFFFFFFFF, "channel": 0, "id": 6, "rxTime": 2, "decoded":
                   {"portnum": "POSITION_APP", "position": {"latitude": 44.2, "longitude": -72.4, "precisionBits": 13}}})
    d._paced.clear()
    d.node_tool("position", "!a1b2c3d4")
    assert sent[-1]["channelIndex"] == 1                                # a newer but coarser position elsewhere: still the precise one
    d._paced.clear()
    d.node_tool("position", "!a1b2c3d4", channel=3)
    assert sent[-1]["channelIndex"] == 3                                # the server's choice (from its packet log) comes first
    assert "node_tool_channel" in MD.MeshtasticDriver.capabilities
    emitted.clear()
    d._tool_answer("position", "!a1b2c3d4", {"from": 0xA1B2C3D4, "decoded": {"portnum": "ROUTING_APP", "routing": {"errorReason": "NONE"}}})
    tool = [x for k, x in emitted if k == "tool"]
    assert tool and tool[0]["ok"] is False and "sent nothing back" in tool[0]["text"]
    emitted.clear()                                                     # this radio's own relay acknowledgment says nothing
    d._tool_answer("position", "!a1b2c3d4", {"from": 0x11111111, "decoded": {"portnum": "ROUTING_APP", "routing": {"errorReason": "NONE"}}})
    assert not [x for k, x in emitted if k == "tool"]
