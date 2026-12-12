"""Analog radio on a sound card, with the stand-in sound card and keyer (nothing is ever keyed) and stand-in serial and
HID devices. Never run against a real transmitter."""
import array, base64, math, os, sys, time, types

import pytest
from mfdrv_analog import analog as A
from meshfu.drivers.base import RadioError
from conftest import driver_class as load

TONE = array.array("h", (int(9000 * math.sin(2 * math.pi * 440 * i / 8000)) for i in range(2560))).tobytes()


def radio(**opts):
    events = []
    d = load("analog")("analog:standin", lambda kind, data: events.append((kind, data)), opts)
    d.start()
    return d, events


def test_the_driver_is_found_and_the_connection_checked():
    assert load("analog") is A.AnalogDriver
    assert A.parse_conn("analog:plughw:1,0") == "plughw:1,0" and A.parse_conn("analog:standin") == "standin"
    for bad in ("analog:", "analog:a b", "fm:x", "analog:" + "x" * 61, "analog:$(reboot)"):
        with pytest.raises(RadioError):
            A.parse_conn(bad)


def test_nothing_is_sent_until_the_license_is_ticked():
    d, ev = radio()
    try:
        assert not d.ptt_check()["ok"] and "licensed" in d.ptt_check()["why"]
        for job in (lambda: d.ptt_begin(), lambda: d.send_text("de W1AW")):
            with pytest.raises(RadioError, match="confirmed as yours"):
                job()
        assert d.keyer.log == [] and not d.audio.played
    finally:
        d.stop()


def test_push_to_talk_keys_sends_and_lets_go():
    d, ev = radio(licensed=True, tx_delay_ms=200, tail_ms=100)
    try:
        s = d.ptt_begin()["session"]
        assert d.keyer.on
        d.ptt_audio(base64.b64encode(TONE).decode(), s)
        with pytest.raises(RadioError, match="ended"):
            d.ptt_audio(base64.b64encode(TONE).decode(), "another")
        assert d.ptt_end(s)["seconds"] == 0.3
        assert [on for _, on in d.keyer.log] == [True, False]
        sent = d.audio.played[-1]
        assert len(sent) == 2 * (1600 + 2560 + 800) and sent[3200:3200 + len(TONE)] == TONE      # lead-in, the sound, the tail
        assert [k for k, data in ev if k == "packet" and data["dir"] == "tx" and data["kind"] == "voice"]
    finally:
        d.stop()


def test_the_longest_transmission_and_a_stuck_key():
    d, ev = radio(licensed=True, max_tx_s=5)
    try:
        s = d.ptt_begin()["session"]
        for _ in range(15):                                              # 4.8 s
            d.ptt_audio(base64.b64encode(TONE).decode(), s)
        with pytest.raises(RadioError, match="longest transmission"):
            d.ptt_audio(base64.b64encode(TONE).decode(), s)
        assert not d.keyer.on and d.tx is None
        d.ptt_begin()
        d.tx["last"] = time.time() - 10                                  # the sound stopped coming: let go by the guard
        for _ in range(20):
            if not d.keyer.on:
                break
            time.sleep(0.1)
        assert not d.keyer.on
    finally:
        d.stop()
    assert not d.keyer.on


def test_identification_in_morse_and_speech_needs_espeak(monkeypatch):
    d, ev = radio(licensed=True, tx_delay_ms=0, tail_ms=0)
    try:
        d.send_text("de W1AW")
        assert d.audio.played[-1] == A.morse("DE W1AW") and [on for _, on in d.keyer.log] == [True, False]
        monkeypatch.setattr(A.shutil, "which", lambda name: None)
        with pytest.raises(RadioError, match="espeak-ng"):
            d.send_text("Message from Sam: on our way")
        with pytest.raises(RadioError, match="no direct messages"):
            d.send_text("hi", peer="x")
    finally:
        d.stop()


def test_morse_timing():
    dot = int(8000 * 0.06) * 2                                           # 20 wpm: 60 ms, in bytes
    # E is one dot and three dots of space; T a dash (3) and 3: PARIS timing
    assert len(A.morse("E")) == dot * 4 and len(A.morse("T")) == dot * 6
    assert len(A.morse("E E")) == dot * 4 + dot * 4 + dot * 4             # 7 dots between words in all
    assert A.level(A.tone(100)) > 10000 and A.level(A.silence(100)) == 0


def test_what_the_radio_hears_while_loud_and_never_while_sending():
    d, ev = radio(licensed=True, squelch=5)
    try:
        d.standin_hear(base64.b64encode(b"\x00\x00" * 2560).decode())
        d.standin_hear(base64.b64encode(TONE * 2).decode())
        for _ in range(30):
            if len([1 for k, _ in ev if k == "ptt"]) >= 2:
                break
            time.sleep(0.05)
        heard = [data for k, data in ev if k == "ptt"]
        assert len(heard) == 2 and base64.b64decode(heard[0]["pcm"]) == TONE and heard[0]["channel"] == 0
        s = d.ptt_begin()["session"]
        d.standin_hear(base64.b64encode(TONE).decode())
        time.sleep(0.4)
        d.ptt_end(s)
        assert len([1 for k, _ in ev if k == "ptt"]) == 2                # its own transmission is not heard as voice
    finally:
        d.stop()


def test_keyers_with_stand_in_devices(monkeypatch, tmp_path):
    k = A.Cm108Keyer.__new__(A.Cm108Keyer)
    k.mask, k.invert = 1 << 2, False
    assert k.report(True) == bytes([0, 0, 4, 4, 0]) and k.report(False) == bytes([0, 0, 4, 0, 0])
    k.invert = True
    assert k.report(True) == bytes([0, 0, 4, 0, 0])
    with pytest.raises(RadioError, match="hidraw"):
        A.Cm108Keyer("/dev/ttyUSB0")
    # a serial port: both lines low BEFORE it opens, so opening never keys
    seen = []

    class Port:
        def __init__(self):
            self.port, self._rts, self.dtr, self.is_open = None, None, None, False

        @property
        def rts(self):
            return self._rts

        @rts.setter
        def rts(self, v):
            self._rts = v
            seen.append(("rts", v, self.is_open))

        def open(self):
            self.is_open = True
            seen.append(("open", self.rts, self.dtr))

        def close(self):
            self.is_open = False
    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=Port))
    s = A.SerialKeyer("/dev/ttyUSB0", "rts")
    assert seen[:2] == [("rts", False, False), ("open", False, False)]
    s.key(True)
    s.close()
    assert seen[-2:] == [("rts", True, True), ("rts", False, True)]


def test_stand_in_only_calls():
    d = A.AnalogDriver("analog:standin", lambda *a: None, {})
    d.standin = False
    with pytest.raises(RadioError, match="stand-in"):
        d.standin_hear("")


def test_a_setting_that_is_not_a_number_is_named_by_its_label():
    with pytest.raises(RadioError, match="^Squelch level must be a number"):
        A.num({"squelch": "loud"}, "squelch", 8, 1, 100, "Squelch level")


def test_a_listening_device_that_cannot_be_opened_is_said_and_retried_more_slowly(tmp_path, monkeypatch):
    fake = tmp_path / "arecord"                                       # a stand-in that fails as arecord does on a busy device
    fake.write_text("#!/bin/sh\necho 'arecord: main:831: audio open error: Device or resource busy' >&2\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.setattr(A.shutil, "which", lambda name: str(fake))
    naps = []
    monkeypatch.setattr(A.time, "sleep", lambda s: naps.append(s))
    card = A.AlsaAudio("plughw:9,0", "plughw:9,0")
    assert card.read(100) is None and card.read(100) is None
    with pytest.raises(RadioError, match="plughw:9,0 could not be opened: arecord: main:831: audio open error: Device or resource busy"):
        card.read(100)
    assert naps == [2, 4, 8]                                          # not every second: longer each time
