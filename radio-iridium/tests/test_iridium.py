"""Iridium: what is left in the modem's out buffer after a failed session, and a port that fails. A stand-in modem
only: nothing is sent to a real one."""
import sys, os, time
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tests"))
from test_gateways import FakeModem                                                     # noqa: E402  (the stand-in modem the other tests use)
from meshfu.drivers.base import RadioError                                              # noqa: E402
import mfdrv_iridium.iridium_driver as I                                                # noqa: E402


class SilentSession(FakeModem):
    """A modem that does not answer AT+SBDIX (the session times out) once."""
    def __init__(self):
        super().__init__()
        self.silent = True

    def write(self, data):
        if data.decode().strip() == "AT+SBDIX" and self.silent:
            self.silent = False
            self.sent.append("AT+SBDIX")
            return
        super().write(data)


def test_a_session_that_fails_leaves_nothing_to_go_out_later(monkeypatch):
    port = SilentSession()
    d = I.IridiumDriver("iridium:serial:/dev/ttyUSB7", lambda *a: None, {})
    d.start(port)
    try:
        real = d._cmd
        monkeypatch.setattr(d, "_cmd", lambda line, timeout=10: real(line, timeout=min(timeout, 0.3)))
        with pytest.raises(RadioError):
            d.send_text("first try")
        assert port.mo == "" and port.sent[-1] == "AT+SBDD0"                             # cleared although the session raised
        port.mo = "left over"                                                            # whatever might still be there
        port.sessions = 0
        d.action("check")                                                                # a mailbox check sends nothing it was not asked to
        assert port.sessions == 1 and port.sent[port.sent.index("AT+SBDIX", len(port.sent) - 4) - 1] == "AT+SBDD0"
    finally:
        d.stop()


class Unplugged(FakeModem):
    def __init__(self):
        super().__init__()
        self.broken = False

    @property
    def in_waiting(self):
        if self.broken:
            self.broken = False
            raise OSError("device disconnected")
        return len(self.out)


def test_a_port_that_fails_is_opened_again(monkeypatch):
    monkeypatch.setattr(I, "REOPEN_S", (0.1,))
    states = []
    port = Unplugged()
    d = I.IridiumDriver("iridium:serial:/dev/ttyUSB7", lambda ev, data=None: states.append(data["state"]) if ev == "status" else None, {})
    d.start(port)
    try:
        port.broken = True
        end = time.time() + 10
        while time.time() < end and not ("error" in states and states[-1] == "connected"):
            time.sleep(0.05)
        assert "error" in states and states[-1] == "connected" and port.sessions == 0       # back, and nothing that costs a credit happened
    finally:
        d.stop()


def test_a_text_with_a_line_that_says_ok_is_read_whole():
    """The waiting text is read by its length: a line of its own that says OK or ERROR does not end it."""
    events, port = [], FakeModem()
    port.waiting = ["first line\r\nOK\r\nafter it\r\nERROR\r\nand the end"]
    d = I.IridiumDriver("iridium:serial:/dev/ttyUSB7", lambda ev, data=None: events.append((ev, data)), {})
    d.start(port)
    try:
        d.action("check")
        texts = [f["text"] for ev, data in events if ev == "packet" for f in data["facts"] if f["fact"] == "message"]
        assert texts == ["first line\r\nOK\r\nafter it\r\nERROR\r\nand the end"]
        assert d._cmd("AT+CSQ") == ["+CSQ:4"]                                         # the next command starts clean
    finally:
        d.stop()
