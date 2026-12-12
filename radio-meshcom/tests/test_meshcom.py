"""MeshCom against a stand-in node: a UDP socket that sends what a node's EXTUDP sends and receives what MeshFu hands
it to transmit. Never tried against a real node."""
import json, socket, time

import pytest
from meshfu.drivers.base import RadioError
from conftest import driver_class as load


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def node():
    """The stand-in node: its socket, and say(dict) to send MeshFu a message as EXTUDP does."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    s.settimeout(5)
    yield s
    s.close()


def radio(stand_in, **options):
    events = []
    port = free_port()
    d = load("meshcom")("meshcom:udp:%d" % port, lambda ev, data=None: events.append((ev, data)), dict(options, node_port=stand_in.getsockname()[1]))
    d.start()
    return d, events, port


def wait(cond, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


def test_hears_messages_positions_and_relays(node):
    d, events, port = radio(node)
    try:
        assert d.state == "connected" and "receive_only" in d.capabilities
        node.sendto(json.dumps({"type": "msg", "src": "OE1ABC-1,OE3XYZ-12", "dst": "*", "msg": "hello all{042", "rssi": -101, "snr": 6}).encode(), ("127.0.0.1", port))
        pkt = wait(lambda: [data for ev, data in events if ev == "packet"])[0]
        said = [f for f in pkt["facts"] if f["fact"] == "message"][0]
        assert pkt["src"] == "OE1ABC-1" and pkt["hops"] == 1 and pkt["info"]["relays"] == ["OE3XYZ-12"] and pkt["rssi"] == -101
        assert said["text"] == "hello all" and said["channel"] == 0                  # the message number at the end is not part of the words
        node.sendto(json.dumps({"type": "pos", "src": "OE1ABC-1", "lat": 48.2, "lat_dir": "N", "long": 16.3, "long_dir": "E", "alt": 600}).encode(), ("127.0.0.1", port))
        wait(lambda: len([1 for ev, data in events if ev == "packet"]) == 2)
        where = [f for ev, data in events if ev == "packet" for f in data["facts"] if f["fact"] == "position"][0]
        assert (where["lat"], where["lon"], where["alt"]) == (48.2, 16.3, 600)
        node.sendto(b"not json", ("127.0.0.1", port))                                 # ignored
        with pytest.raises(RadioError, match="receive-only"):                         # no call sign: nothing is ever sent
            d.send_text("hi")
    finally:
        d.stop()


def test_sends_only_with_an_amateur_call_sign(node):
    with pytest.raises(RadioError, match="GMRS"):
        radio(node, call="WRXX123")
    with pytest.raises(RadioError, match="amateur call sign"):
        radio(node, call="not a call")
    d, events, port = radio(node, call="w1aw-7")
    try:
        assert d.me["id"] == "W1AW-7" and "direct" in d.capabilities and d.max_text == 150
        with pytest.raises(RadioError, match="node's address"):                       # no address given: nothing is sent
            d.send_text("hi")
        node.sendto(json.dumps({"type": "msg", "src": "OE1ABC-1", "dst": "W1AW-7", "msg": "for you"}).encode(), ("127.0.0.1", port))
        pkt = wait(lambda: [data for ev, data in events if ev == "packet"])[0]
        got = [f for f in pkt["facts"] if f["fact"] == "message"]
        assert got and got[0]["peer"] == "OE1ABC-1" and got[0]["text"] == "for you"   # a direct message to our call sign
        with pytest.raises(RadioError, match="node's address"):                       # nor to whoever sent the last packet
            d.send_text("hi")
    finally:
        d.stop()
    d, events, port = radio(node, call="w1aw-7", node="127.0.0.1")
    try:
        # to everyone, to a group, and to one station: handed to the node set in the settings
        assert d.send_text("  hello\nall  ")["ack"] == "sent"
        assert json.loads(node.recvfrom(4096)[0]) == {"type": "msg", "dst": "*", "msg": "hello all"}
        d.send_text("to the group", channel=20)
        assert json.loads(node.recvfrom(4096)[0]) == {"type": "msg", "dst": "20", "msg": "to the group"}
        out = d.send_text("just you", peer="oe1abc-1")
        assert json.loads(node.recvfrom(4096)[0]) == {"type": "msg", "dst": "OE1ABC-1", "msg": "just you"} and out["from_id"] == "W1AW-7"
        for bad, why in ((dict(text="x" * 151), "1 to 150"), (dict(text="   "), "1 to 150"), (dict(text="hi", peer="not a call!"), "call sign"), (dict(text="👍", emoji=True), "reactions")):
            with pytest.raises(RadioError, match=why):
                d.send_text(**bad)
    finally:
        d.stop()
