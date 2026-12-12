"""Parts of the Reticulum driver checked without a Loom: its answers to Loom's events and calls, with Loom's API faked."""
import base64, os, threading
import pytest

from meshfu.core.store import Store
from meshfu.drivers.base import RadioError
from mfdrv_reticulum import rooms_and_notes as RN
from mfdrv_reticulum.reticulum_driver import ReticulumDriver

PEER, ME = "ab" * 16, "cd" * 16


def driver(tmp_path, groups=(), api=None):
    """A driver as start() leaves it, with no Loom: Loom's API answers from `api` (method, path, body) -> value."""
    out = []
    d = ReticulumDriver("loom:", lambda kind, data: out.append((kind, data)), {"dir": str(tmp_path)})
    d.names, d.asked, d.alias, d.me = {}, set(), {}, {"id": ME, "name": "Base"}
    d.groups, d.group_map, d.copies, d.copy_lock = [], RN.GroupMap(str(tmp_path)), {}, threading.Lock()
    d.state_groups = list(groups)
    calls = []

    def fake(method, path, body=None, timeout=30, raw=False):
        calls.append((method, path, body))
        if path == "/api/groups" and method == "GET":
            return {"groups": list(d.state_groups)}
        if path.startswith("/api/groups/") and method == "DELETE":
            d.state_groups = [g for g in d.state_groups if g["id"] != path.rsplit("/", 1)[1]]
            return {}
        return api(method, path, body) if api else {}
    d._api = fake
    return d, out, calls


def packets(out):
    return [data for kind, data in out if kind == "packet"]


def test_a_sideband_position_with_battery_keeps_the_node_and_the_position(tmp_path):
    d, out, _ = driver(tmp_path)
    d._event("position", {"address": PEER, "name": "Phone", "lat": 44.26, "lon": -72.58, "alt": 250, "battery": 87})
    s = Store(":memory:")
    for p in packets(out):
        s.record_packet("rn1", p)                        # an unknown fact kind would raise here and keep nothing
    n = s.node("rn1", PEER)
    assert n and n["long_name"] == "Phone" and n["battery"] == 87 and abs(n["lat"] - 44.26) < 1e-9


def test_a_deleted_group_does_not_renumber_the_later_ones(tmp_path):
    a, b, c = ({"id": x * 16, "name": n, "members": [PEER], "created_t": t} for x, n, t in (("11", "A", 1), ("22", "B", 2), ("33", "C", 3)))
    d, out, calls = driver(tmp_path, [a, b])
    assert [(ch["index"], ch["name"]) for ch in d.channels()] == [(0, "A"), (1, "B")]
    d.clear_channel(0)
    assert [(ch["index"], ch["name"]) for ch in d.channels()] == [(1, "B")]       # B keeps channel 1, and its history with it
    d.state_groups.append(c)
    assert [(ch["index"], ch["name"]) for ch in d.channels()] == [(1, "B"), (2, "C")]   # a new group never takes A's old number
    with pytest.raises(RadioError):
        d.clear_channel(0)
    again, _, _ = driver(tmp_path, [b, c])               # kept across restarts
    assert [(ch["index"], ch["name"]) for ch in again.channels()] == [(1, "B"), (2, "C")]
    assert oct(os.stat(tmp_path / "groups.json").st_mode)[-3:] == "600"


def test_a_message_for_an_unknown_group_is_not_a_direct_message(tmp_path):
    d, out, _ = driver(tmp_path)
    d._incoming({"peer": PEER, "grp": "99" * 16, "hash": "ee" * 16, "content": "for the old group"})
    assert not [f for p in packets(out) for f in p["facts"] if f["fact"] == "message"]
    g = {"id": "11" * 16, "name": "A", "members": [PEER], "created_t": 1}
    d.state_groups = [g]
    d._incoming({"peer": PEER, "grp": g["id"], "hash": "ff" * 16, "content": "for A"})
    m = [f for p in packets(out) for f in p["facts"] if f["fact"] == "message"]
    assert [(f["text"], f["channel"], f["peer"]) for f in m] == [("for A", 0, None)]


def test_a_group_message_is_delivered_when_any_member_has_it(tmp_path):
    g = {"id": "11" * 16, "name": "A", "members": [PEER, "ef" * 16, "aa" * 16], "created_t": 1}
    d, out, _ = driver(tmp_path, [g], api=lambda m, p, b: {"messages": [{"hash": h} for h in ("01" * 16, "02" * 16, "03" * 16)]} if p.endswith("/messages") else {})
    sent = d.send_text("hello all", channel=0)
    acks = lambda: [f["ack"] for p in packets(out) for f in p["facts"] if f["fact"] == "ack" and f["packet_id"] == sent["packet_id"]]
    d._ack("01" * 16, "failed")                          # the first member is away
    assert acks() == []
    d._ack("02" * 16, "delivered")
    assert acks() == ["delivered"]
    d._ack("03" * 16, "failed")
    assert acks() == ["delivered"]                       # still delivered, said once
    d2, out2, _ = driver(tmp_path, [g], api=lambda m, p, b: {"messages": [{"hash": h} for h in ("04" * 16, "05" * 16)]} if p.endswith("/messages") else {})
    s2 = d2.send_text("nobody home", channel=0)
    d2._ack("04" * 16, "failed")
    d2._ack("05" * 16, "rejected")
    assert [f["ack"] for p in packets(out2) for f in p["facts"] if f["fact"] == "ack" and f["packet_id"] == s2["packet_id"]] == ["failed: not delivered"]


def test_large_answers_are_handed_over_as_a_file_not_in_one_line(tmp_path):
    big, small = os.urandom(ReticulumDriver.INLINE + 1), b"hello"
    files = {"f1": big, "f2": small}
    d, out, _ = driver(tmp_path, api=lambda m, p, b: {"files": [{"id": k, "name": k + ".bin"} for k in files]} if p == "/api/files" else
                       files[p.rsplit("/", 1)[1]] if p.startswith("/api/files/") else big if p.endswith("/audio") else {})
    assert base64.b64decode(d.file("f2")["data_b64"]) == small
    f = d.file("f1")
    assert "data_b64" not in f and f["name"] == "f1.bin" and f["size"] == len(big)
    assert os.path.dirname(f["path"]) == str(tmp_path / "handover") and open(f["path"], "rb").read() == big
    assert oct(os.stat(f["path"]).st_mode)[-3:] == "600"
    v = d.voicemail_audio("1700000000-0123abcd")
    assert isinstance(v, dict) and open(v["path"], "rb").read() == big
    os.utime(f["path"], (1, 1))                          # one the server never took: removed at the next hand-over
    d.file("f1")
    assert not os.path.exists(f["path"])
