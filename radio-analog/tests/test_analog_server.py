"""Two analog radios on stand-in sound cards in a whole MeshFu server, each driver in its own process, joined by a voice
bridge: sound heard by one is sent from the other, only under a license and with station identification on. The
stand-in keyers key nothing."""
import array, base64, math, time

from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}
TONE = array.array("h", (int(9000 * math.sin(2 * math.pi * 440 * i / 8000)) for i in range(2560))).tobytes()


def wait(fn, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.1)
    return fn()


def test_two_analog_radios_through_a_voice_bridge(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        assert c.post("/api/kinds/analog", json={}, headers=H).status_code == 200
        ids = []
        for name, freq in (("North", "146.520 MHz"), ("South", "146.550 MHz")):         # two radios: settings of their own
            r = c.post("/api/radios", json={"protocol": "analog", "conn": "analog:standin", "label": name,
                                            "options": {"licensed": True, "frequency": freq, "tx_delay_ms": 0, "tail_ms": 0}}, headers=H)
            assert r.status_code == 200, r.text
            ids.append(r.json()["id"])
        a, b = ids
        state = lambda rid: next(x for x in c.get("/api/radios", headers=H).json() if x["id"] == rid)["status"]["state"]
        assert wait(lambda: state(a) == "connected" and state(b) == "connected")
        def call(rid, method, **args):
            r = c.post("/api/radios/%s/call" % rid, json={"method": method, "args": args}, headers=H)
            return type("R", (), {"status_code": r.status_code, "json": lambda self: r.json().get("result") if r.status_code == 200 else r.json()})()
        # under a license: nothing goes out until station identification is on, with a call sign
        assert c.post("/api/radios/%s/messages" % a, json={"text": "de W1AW"}, headers=H).status_code in (400, 409)
        assert call(a, "ptt_begin").status_code == 403
        r = c.post("/api/voice-bridges", json={"a": {"radio": a}, "b": {"radio": b}}, headers=H)
        assert r.status_code == 400 and "station identification" in r.json()["detail"]
        for rid in ids:
            assert c.put("/api/radios/%s/station-id" % rid, json={"on": True, "call": "W1AW", "how": "timer"}, headers=H).status_code == 200
        assert c.post("/api/radios/%s/messages" % a, json={"text": "de W1AW"}, headers=H).status_code == 200
        played = call(a, "standin_played").json()
        assert played and len(base64.b64decode(played[-1])) > 8000                     # the identification, in Morse code
        br = c.post("/api/voice-bridges", json={"a": {"radio": a}, "b": {"radio": b}, "max_s": 20}, headers=H).json()
        assert br["enabled"] is False
        assert c.patch("/api/voice-bridges/%d" % br["id"], json={"enabled": True}, headers=H).json()["enabled"] is True
        before = len(call(b, "standin_played").json())
        time.sleep(1.2)                                                  # a radio does not listen for a moment after it sends
        assert call(a, "standin_hear", pcm=base64.b64encode(TONE * 3).decode()).status_code == 200
        got = wait(lambda: len(call(b, "standin_played").json()) > before and [x for x in call(b, "standin_keyed").json() if not x[1]])
        assert got
        sent = base64.b64decode(call(b, "standin_played").json()[-1])
        assert TONE in sent and len(sent) >= len(TONE) * 3
        v = wait(lambda: c.get("/api/voice-bridges", headers=H).json()[0]["carried"] >= 1 and c.get("/api/voice-bridges", headers=H).json()[0])
        assert v and v["seconds"] >= 0.9 and v["talking"] is None
        log = c.get("/api/radios/%s/station-log" % b, headers=H).json()
        assert any(x["kind"] == "voice" for x in log)                                  # what it sent is in its station log
