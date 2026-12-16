"""SMS: texts left on the modem are not taken in again after a restart; a group send that fails part way. A stand-in
for mmcli only (the one the other tests use): no modem, nothing sent."""
import json, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tests"))
from test_gateways import modem, wait, facts                                            # noqa: E402,F401  (the stand-in modem fixture)
from mfdrv_sms.sms_driver import SmsDriver                                              # noqa: E402


def run(opts):
    events = []
    d = SmsDriver("sms:mm", lambda ev, data=None: events.append((ev, data)), opts)
    d.start()
    return d, events


def test_texts_left_on_the_modem_do_not_come_in_again_after_a_restart(modem, monkeypatch):
    monkeypatch.setenv("MESHFU_DATA", str(modem / "data"))
    d, events = run({})
    try:
        assert wait(lambda: len([1 for ev, _ in events if ev == "packet"]) == 2, 10)
        assert wait(lambda: (modem / "data" / "drivers").is_dir() and any((modem / "data" / "drivers").iterdir()))      # written at the end of the round
    finally:
        d.stop()
    pkts = [data for ev, data in events if ev == "packet"]
    assert all(p["packet_id"] for p in pkts)
    kept = json.loads(next((modem / "data" / "drivers").iterdir()).read_text())
    assert len(kept["read"]) == 2 and "are you ok" not in json.dumps(kept)                  # only hashes: no numbers or words in the file
    box = json.loads((modem / "box.json").read_text())                                      # one new text arrives while it is down
    box["/org/freedesktop/ModemManager1/SMS/9"] = {"content": {"number": "+15550123", "text": "new one"}, "properties": {"state": "received", "timestamp": "2026-12-12T10:00:00+00"}}
    (modem / "box.json").write_text(json.dumps(box))
    d, events = run({})
    try:
        assert wait(lambda: any(ev == "packet" for ev, _ in events), 10)
        time.sleep(1)
        texts = [f["text"] for ev, data in events if ev == "packet" for f in facts(data, "message")]
        assert texts == ["new one"]                                                         # the two read before are not taken in again
    finally:
        d.stop()


def test_a_group_send_that_fails_part_way_says_who_was_missed(modem):
    d, events = run({"allow": ["+15550123", "+15550456", "+15550789"], "group": True})
    try:
        assert wait(lambda: d.state == "connected", 10)
        real = d._one
        def one(text, n):
            if n == "+15550456":
                from meshfu.drivers.base import RadioError
                raise RadioError("The modem tool did not answer (timeout).")
            return real(text, n)
        d._one = one
        out = d.send_text("moving to camp 2", channel=0)
        assert out["ack"].startswith("failed: not sent to +15550456") and "other 2 numbers" in out["ack"]
        made = [json.loads(x)[2] for x in (modem / "calls.log").read_text().splitlines() if "--messaging-create-sms=" in x]
        assert [x.split("number=")[1] for x in made] == ["'+15550123'", "'+15550789'"]      # the rest still got it, once each
    finally:
        d.stop()


def test_an_odd_answer_from_the_modem_tool_does_not_stop_reading(modem, monkeypatch):
    """One text whose answer has the wrong shape (content a list, properties a word) is skipped; the texts after it
    still come in, and the reading never stops by itself."""
    monkeypatch.setenv("MESHFU_DATA", str(modem / "data"))
    box = json.loads((modem / "box.json").read_text())
    box["/org/freedesktop/ModemManager1/SMS/7"] = {"content": [1, 2], "properties": "x"}
    (modem / "box.json").write_text(json.dumps(box))
    d, events = run({})
    try:
        assert wait(lambda: len([1 for ev, _ in events if ev == "packet"]) >= 2, 10)
        box = json.loads((modem / "box.json").read_text())
        box["/org/freedesktop/ModemManager1/SMS/8"] = {"content": {"number": "+15550199", "text": "after the odd one"}, "properties": {"state": "received", "timestamp": "2026-12-15T10:00:00+00"}}
        (modem / "box.json").write_text(json.dumps(box))
        assert wait(lambda: any(f["text"] == "after the odd one" for ev, data in events if ev == "packet" for f in facts(data, "message")), 20)
    finally:
        d.stop()
