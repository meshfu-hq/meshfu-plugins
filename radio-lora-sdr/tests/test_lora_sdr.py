import base64, json, socket, time
import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

pytest.importorskip("meshtastic")
from mfdrv_lora_sdr.lora_sdr import frame_to_packet, parse_conn, read_frame
from mfdrv_meshtastic_mqtt.meshtastic_mqtt import channel_hash, crypt
from meshfu.drivers.base import RadioError

H = {"Authorization": "Bearer tok"}
OPEN = {"name": "LongFast", "key": base64.b64decode("AQ==")}
PRIVATE = {"name": "Hikers", "key": bytes(range(32))}


def frame(text, sender=0x0A0B0C0D, pid=0x11223344, chan=OPEN, to=0xFFFFFFFF, hop_limit=2, hop_start=3):
    """A text message as a LoRa frame on the air: the 16-byte header, then the encrypted protobuf."""
    from meshtastic.protobuf import mesh_pb2, portnums_pb2
    data = mesh_pb2.Data(portnum=portnums_pb2.PortNum.TEXT_MESSAGE_APP, payload=text.encode()).SerializeToString()
    head = to.to_bytes(4, "little") + sender.to_bytes(4, "little") + pid.to_bytes(4, "little") + bytes([hop_limit | (hop_start << 5), channel_hash(chan["name"], chan["key"]), 0, 0])
    return head + crypt(chan["key"], pid, sender, data)


def test_frames_are_read_and_decrypted():
    assert parse_conn("sdr:udp:20000") == ("udp", "", 20000) and parse_conn("sdr:tcp:10.0.0.5:7000") == ("tcp", "10.0.0.5", 7000) and parse_conn("sdr:zmq:tcp://127.0.0.1:20000") == ("zmq", "127.0.0.1", 20000)
    with pytest.raises(RadioError):
        parse_conn("sdr:udp:0")
    f = frame("hello from the air")
    assert read_frame(f)[0] == f and read_frame(f.hex().encode())[0] == f                                  # raw bytes, or the same as hexadecimal text
    assert read_frame(json.dumps({"payload": f.hex(), "rssi": -97, "snr": 6.5}).encode()) == (f, -97, 6.5)
    assert read_frame(b"short") is None and read_frame(b"{not json") is None
    p = frame_to_packet(f, [OPEN], rssi=-97, snr=6.5)
    assert p["decoded"]["text"] == "hello from the air" and p["from"] == 0x0A0B0C0D and p["hopLimit"] == 2 and p["hopStart"] == 3 and p["rxSnr"] == 6.5 and p["viaMqtt"] is False
    secret = frame("for hikers only", chan=PRIVATE, pid=7)
    assert "decoded" not in frame_to_packet(secret, [OPEN])                                                # no key for it: kept as encrypted
    assert frame_to_packet(secret, [OPEN, PRIVATE])["decoded"]["text"] == "for hikers only"
    assert frame_to_packet(secret, [OPEN, PRIVATE])["channel"] == 1


def test_an_sdr_radio_hears_but_never_sends(tmp_path):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        c.post("/api/kinds/lora-sdr", json={}, headers=H)
        r = c.post("/api/radios", json={"protocol": "lora-sdr", "conn": "sdr:udp:%d" % port, "label": "Roof SDR", "options": {"channels": [{"name": "LongFast", "key_b64": "AQ=="}]}}, headers=H).json()
        rid = r["id"]
        assert rid.startswith("sd")
        end = time.time() + 15
        while time.time() < end and next(x for x in c.get("/api/radios", headers=H).json() if x["id"] == rid)["status"]["state"] != "connected":
            time.sleep(0.1)
        out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for i in range(8):
            out.sendto(json.dumps({"payload": frame("heard by the SDR", pid=100 + i).hex(), "rssi": -101, "snr": -3.5}).encode(), ("127.0.0.1", port))
            out.sendto(frame("secret", chan=PRIVATE, pid=200 + i), ("127.0.0.1", port))
            time.sleep(0.2)
            msgs = [m for m in c.get("/api/radios/%s/messages" % rid, headers=H).json() if m.get("text") == "heard by the SDR"]
            if msgs:
                break
        assert msgs and msgs[0]["direction"] == "rx" and msgs[0]["from_id"] == "!0a0b0c0d" and msgs[0]["snr"] == -3.5
        assert not [m for m in c.get("/api/radios/%s/messages" % rid, headers=H).json() if m.get("text") == "secret"]
        assert c.post("/api/radios/%s/messages" % rid, json={"text": "no"}, headers=H).status_code in (400, 409)            # it only listens
        assert [ch["name"] for ch in c.get("/api/radios/%s/channels" % rid, headers=H).json()] == ["LongFast"]


def test_an_unexpected_error_is_said_and_the_listener_tries_again(monkeypatch):
    import mfdrv_lora_sdr.lora_sdr as L
    states, calls = [], []
    d = L.LoraSdrDriver.__new__(L.LoraSdrDriver)
    d.kind, d.port, d.alive = "udp", 0, True
    d.set_state = lambda st, err="": states.append((st, err))
    def boom(*a, **k):
        calls.append(1)
        if len(calls) >= 2:
            d.alive = False
        raise ValueError("a stand-in for a ZeroMQ error")
    monkeypatch.setattr(L.socket, "socket", boom)
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    d._listen()
    assert len(calls) == 2 and states[0][0] == "error" and "stand-in" in states[0][1]


def test_text_that_is_not_a_frame_makes_no_node():
    """a decoder's status line and a JSON payload that is not hex were read as raw frames (made-up
    nodes such as !203a6773), and JSON nested 20,000 deep took the radio down."""
    from mfdrv_lora_sdr.lora_sdr import read_frame
    for line in (b"rx msg: CRC error, dropping frame of 42 bytes", b"z" * 40, b'{"payload": {"nested": [1, 2, 3]}, "rssi": -90}',
                 b"[" * 20000 + b"]" * 20000, b"{" + b'"a":[' * 20000):
        assert read_frame(line) is None
    frame = bytes.fromhex("ffffffff" "dd33b060" "01020304" "6300" "0000") + b"\x99" * 20
    assert read_frame(frame.hex().encode())[0] == frame and read_frame(json.dumps({"payload": frame.hex(), "rssi": -80}).encode())[1] == -80
    assert read_frame(frame)[0] == frame
