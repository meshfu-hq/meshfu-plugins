import asyncio, base64, io, json, math, os, socket, struct, time, urllib.request, wave
import pytest

from meshfu.drivers.base import RadioError
from mfdrv_reticulum import rooms_and_notes as RN


def test_a_room_lines_sender_is_named_by_their_lxmf_address():
    RNS = pytest.importorskip("RNS")
    ident = RNS.Identity()
    assert RN.lxmf_address(ident.hash.hex()) == RNS.Destination.hash(ident, "lxmf", "delivery").hex()


def test_rooms_keep_their_channel_numbers(tmp_path):
    m = RN.RoomMap(str(tmp_path))
    a, new = m.entry("aa" * 16 + "/general")
    assert new and a["index"] == RN.ROOM_BASE
    b, _ = m.entry("bb" * 16 + "/ops")
    assert b["index"] == RN.ROOM_BASE + 1 and m.entry("aa" * 16 + "/general") == (a, False)
    assert m.passed_on("aa" * 16 + "/general", 5) and not m.passed_on("aa" * 16 + "/general", 5) and not m.passed_on("aa" * 16 + "/general", 4)
    again = RN.RoomMap(str(tmp_path))                            # kept across restarts, with the last line passed on
    assert again.get("aa" * 16 + "/general") == {"index": RN.ROOM_BASE, "last": 5} and again.at(RN.ROOM_BASE + 1) == "bb" * 16 + "/ops"
    assert oct(os.stat(tmp_path / "rooms.json").st_mode)[-3:] == "600"


def test_voice_note_names():
    assert RN.note_kind("voice-note-2400.c2") == ("c2", "2400", False)
    assert RN.note_kind("voice-note-700c.c2") == ("c2", "700c", False)
    assert RN.note_kind("voice-note.c2") == ("c2", "2400", True)          # kept before Loom 0.99.3: Sideband's mode
    assert RN.note_kind("voice-note.ogg") == ("ogg", None, False)
    assert RN.note_kind("notes.txt") is None and RN.note_kind("voice-note.c2.exe") is None


def _tone_codec2(rate, seconds=1.0):
    pycodec2 = pytest.importorskip("pycodec2")
    import numpy as np
    c2 = pycodec2.Codec2(rate)
    spf = c2.samples_per_frame()
    n = int(8000 * seconds) // spf * spf
    pcm = (np.sin(np.arange(n) * 2 * math.pi * 440 / 8000) * 8000).astype(np.int16)
    return b"".join(c2.encode(pcm[i:i + spf]) for i in range(0, n, spf)), n


def test_codec2_becomes_a_wav_the_page_plays():
    data, n = _tone_codec2(1200)
    w = wave.open(io.BytesIO(RN.codec2_wav(data, "1200")))
    assert (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) == (1, 2, 8000, n)
    samples = struct.unpack("<%dh" % n, w.readframes(n))
    assert max(abs(s) for s in samples) > 1000                    # sound, not silence
    with pytest.raises(ValueError):
        RN.codec2_wav(data, "450")                                 # no binding for Codec2 450


def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    return port


def test_rooms_are_channels_and_voice_notes_play(tmp_path):
    """A Loom run by the driver, linked to nothing, hosts a room hub of its own and joins a room on it: the room is a
    channel (read, sent to, caught up after a restart), and a voice note it keeps plays as a WAV."""
    pytest.importorskip("meshfu_loom")
    pytest.importorskip("cbor2")
    from meshfu.drivers.host import DriverHost
    nowhere = "rns:127.0.0.1:%d" % _free_port()                   # a Reticulum node that is not there: no other network

    async def go():
        packets = []
        host = DriverHost(lambda rid, p: packets.append(p), lambda *a: None, limits={"threads": 200})
        r = host.add("rn1", "reticulum", nowhere, {"dir": str(tmp_path / "me"), "name": "Tester"})
        r.start()
        for _ in range(400):
            if r.status["state"] == "connected":
                break
            await asyncio.sleep(0.1)
        assert r.status["state"] == "connected", r.status
        ep = await r.call("loom_endpoint")

        def loom(method, path, body=None):
            req = urllib.request.Request(ep["url"] + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                         headers={"Authorization": "Bearer " + ep["token"], "Content-Type": "application/json"})
            return json.loads(urllib.request.urlopen(req, timeout=20).read() or b"null")

        assert [c for c in await r.call("channels") if c["index"] >= RN.ROOM_BASE] == []      # Rooms off in Loom: no rooms
        loom("PUT", "/api/plugins/rooms", {"enabled": True})
        loom("POST", "/api/restart")
        for _ in range(300):                                       # Loom restarts in place; the driver comes back
            await asyncio.sleep(0.2)
            try:
                if r.status["state"] == "connected" and loom("GET", "/api/plugins/rooms/status"):
                    break
            except Exception:
                pass
        st = loom("PUT", "/api/plugins/rooms/settings", {"host": True, "nick": "Tester"})
        hub = st["hub"]["address"]
        loom("POST", "/api/plugins/rooms/join", {"hub": hub, "room": "#General"})
        chans = []
        for _ in range(200):
            chans = [c for c in await r.call("channels") if c["index"] >= RN.ROOM_BASE]
            if chans:
                break
            await asyncio.sleep(0.1)
        assert chans and chans[0]["index"] == RN.ROOM_BASE and chans[0]["name"] == "#general" and not chans[0]["private"]
        assert chans[0]["title"].startswith("Room on ") and len(chans[0]["fp"]) == 16
        for _ in range(200):                                       # joined on the hub (in the same process)
            if any("general" in c["joined"] for c in loom("GET", "/api/plugins/rooms/status")["connections"]):
                break
            await asyncio.sleep(0.1)
        # sent from MeshFu: the hub passes it back, and that is its delivery
        sent = await r.call("send_text", text="hello room", channel=RN.ROOM_BASE)
        assert sent["packet_id"].startswith("rrc-out-")
        facts = lambda kind: [f for p in packets for f in p.get("facts", []) if f.get("fact") == kind]
        for _ in range(200):
            if sent.get("ack") or any(f["packet_id"] == sent["packet_id"] for f in facts("ack")):
                break
            await asyncio.sleep(0.1)
        marks = [f["ack"] for f in facts("ack") if f["packet_id"] == sent["packet_id"]] + ([sent["ack"]] if sent.get("ack") else [])
        assert marks == ["delivered"]                              # once: in the send itself when the hub was quicker, or after
        assert not [f for f in facts("message") if f["text"] == "hello room"]          # not a second copy
        # said on Loom's own page: a message of ours on the room's channel
        loom("POST", "/api/plugins/rooms/say", {"hub": hub, "room": "general", "text": "from the node page"})
        loom("POST", "/api/plugins/rooms/say", {"hub": hub, "room": "general", "text": "waves", "action": True})
        for _ in range(200):
            if len([f for f in facts("message") if f.get("channel") == RN.ROOM_BASE]) >= 2:
                break
            await asyncio.sleep(0.1)
        mine = [f for f in facts("message") if f.get("channel") == RN.ROOM_BASE]
        assert [(f["direction"], f["text"]) for f in mine] == [("tx", "from the node page"), ("tx", "* Tester waves")]
        with pytest.raises(RadioError):
            await r.call("send_text", text="x" * 400, channel=RN.ROOM_BASE)
        with pytest.raises(RadioError):
            await r.call("send_text", text="👍", channel=RN.ROOM_BASE, reply_to="ab" * 16, emoji=True)
        with pytest.raises(RadioError):
            await r.call("set_channel", index=RN.ROOM_BASE, name="#general", key_b64="", precision=16)
        with pytest.raises(RadioError):
            await r.call("send_text", text="x", channel=RN.ROOM_BASE + 5)
        # a voice note Loom keeps (as a Sideband user's would arrive): played as a WAV
        data, n = _tone_codec2(2400, 0.5)
        os.makedirs(tmp_path / "me" / "loom" / "files", exist_ok=True)
        with open(tmp_path / "me" / "loom" / "files" / ("ab" * 8 + "-0__voice-note-2400.c2"), "wb") as fh:
            fh.write(data)
        out = await r.call("file_audio", packet_id="ab" * 16, index=0)
        assert out["type"] == "audio/wav" and not out["guessed"]
        assert wave.open(io.BytesIO(base64.b64decode(out["data_b64"]))).getnframes() == n
        with pytest.raises(RadioError):
            await r.call("file_audio", packet_id="../../x")
        await host.close()
        n_before = len(facts("message"))
        # MeshFu was away while the room went on: caught up once, on the same channel
        packets.clear()
        host2 = DriverHost(lambda rid, p: packets.append(p), lambda *a: None, limits={"threads": 200})
        r2 = host2.add("rn1", "reticulum", nowhere, {"dir": str(tmp_path / "me"), "name": "Tester"})
        r2.start()
        for _ in range(400):
            if r2.status["state"] == "connected":
                break
            await asyncio.sleep(0.1)
        ep2 = await r2.call("loom_endpoint")
        ep.update(ep2)
        for _ in range(300):
            try:
                if any("general" in c["joined"] for c in loom("GET", "/api/plugins/rooms/status")["connections"]):
                    break
            except Exception:
                pass
            await asyncio.sleep(0.1)
        loom("POST", "/api/plugins/rooms/say", {"hub": hub, "room": "general", "text": "after the restart"})
        for _ in range(200):
            if any(f["text"] == "after the restart" for f in facts("message")):
                break
            await asyncio.sleep(0.1)
        texts = [f["text"] for f in facts("message") if f.get("channel") == RN.ROOM_BASE]
        assert texts == ["after the restart"] and n_before >= 2                  # the earlier lines are not passed on twice
        assert [c["index"] for c in await r2.call("channels") if c["index"] >= RN.ROOM_BASE] == [RN.ROOM_BASE]
        await r2.call("clear_channel", index=RN.ROOM_BASE)                       # leaving the room
        assert [c for c in await r2.call("channels") if c["index"] >= RN.ROOM_BASE] == []
        await host2.close()

    asyncio.run(go())
