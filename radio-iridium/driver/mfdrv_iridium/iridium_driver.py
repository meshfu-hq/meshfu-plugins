"""Iridium short burst data: short texts by satellite through a RockBLOCK or another modem of the 9602/9603 family.

Written iridium:serial:/dev/ttyUSB0 (19200 baud unless another speed follows: iridium:serial:/dev/ttyUSB0:9600).

A satellite modem talks to one place, the service's gateway, which passes texts on (to an e-mail address or a web
address, as the account is set up) and holds texts waiting for the modem. So this radio has one conversation: the
gateway. A text is at most 120 characters.

EVERY EXCHANGE WITH THE SATELLITE COSTS A CREDIT of the account, whether it sends, receives, or only finds the
mailbox empty. So nothing happens by itself unless set: texts go out when someone sends one, the mailbox is
checked when someone presses the button, when the network rings to say a text is waiting (free), or on a timer if
one is set. The modem needs a view of the sky; a session that finds no satellite costs nothing and says so.
"""
import re, threading, time

from meshfu.drivers.base import Driver, RadioError, fingerprint

MAX_TEXT = 120
GATEWAY = "iridium-gateway"
REOPEN_S = (5, 15, 30, 60)                      # waits before opening the port again after it failed (a cable pulled)


def parse_conn(conn):
    m = re.fullmatch(r"iridium:serial:(/[\w./\-]+|COM\d+)(?::(\d{3,6}))?", (conn or "").strip())
    if not m:
        raise RadioError("Enter the satellite modem as iridium:serial:/dev/ttyUSB0.")
    return m.group(1), int(m.group(2) or 19200)


def parse_sbdix(line):
    """'+SBDIX: 0, 12, 1, 4, 22, 0' -> {mo, momsn, mt, mtmsn, length, queued}, or None."""
    m = re.search(r"\+SBDIX:\s*(\d+),\s*(\d+),\s*(\d+),\s*(-?\d+),\s*(\d+),\s*(\d+)", line or "")
    return dict(zip(("mo", "momsn", "mt", "mtmsn", "length", "queued"), map(int, m.groups()))) if m else None


class IridiumDriver(Driver):
    protocol, title, mark = "iridium", "Iridium satellite (short burst data)", "IR"
    capabilities = ("channels",)
    max_text = MAX_TEXT
    actions = (("signal", "Signal strength"), ("check", "Check the mailbox", "Check the satellite mailbox now? This uses one credit when a satellite answers."))

    def start(self, port=None):
        self.device, self.baud = parse_conn(self.conn)
        self.check_s = max(0, int(float(self.options.get("check_min") or 0))) * 60
        if 0 < self.check_s < 300:
            self.check_s = 300
        self.me = {"id": "iridium-modem", "name": "Satellite modem"}
        self._lock, self.alive, self._ring, self._checked = threading.RLock(), True, False, time.time()
        self._given = port
        self.set_state("connecting")
        self._open()
        self.set_state("connected")
        threading.Thread(target=self._idle, daemon=True).start()

    def _open(self):
        try:
            port = self._given
            if port is None:
                import serial
                port = serial.Serial(self.device, self.baud, timeout=1)
            self.port = port
            self._cmd("AT")
            self._cmd("ATE0")
            self._cmd("AT&K0")                  # no flow control: the three-wire link these modems are used with
            self._cmd("AT+SBDMTA=1")            # ring when a text is waiting
            self._clear_out()                   # nothing left from before goes out with the next session
            imei = re.sub(r"\D", "", " ".join(self._cmd("AT+CGSN")))
            if imei:
                self.me = {"id": "iridium-" + imei[-6:], "name": "Satellite modem %s" % imei[-4:]}
        except RadioError:
            raise
        except Exception as e:
            raise RadioError("The satellite modem on %s did not answer (%s)." % (self.device, str(e)[:80] or type(e).__name__))

    def stop(self):
        self.alive = False
        try:
            self.port.close()
        except Exception:
            pass
        self.set_state("disconnected")

    def _cmd(self, line, timeout=10):
        """Send one command; return the lines of the answer before OK. Raises when the modem says ERROR or stays silent."""
        with self._lock:
            self.port.write((line + "\r").encode("ascii", "replace"))
            out, buf, end = [], b"", time.time() + timeout
            while time.time() < end:
                chunk = self.port.read(256)
                if not chunk:
                    continue
                buf += chunk
                while b"\n" in buf or b"\r" in buf:
                    one, buf = re.split(rb"[\r\n]", buf, maxsplit=1)
                    text = one.decode("ascii", "replace").strip()
                    if not text or text == line:
                        continue
                    if text == "OK":
                        return out
                    if text == "ERROR":
                        raise RadioError("The satellite modem refused %s." % line.split("=")[0])
                    if text == "SBDRING":
                        self._ring = True
                        continue
                    out.append(text)
            raise RadioError("The satellite modem did not answer %s." % line.split("=")[0])

    def _read_text(self, length, timeout=10):
        """The waiting text (AT+SBDRT), read by its length from the session result: its words may hold a line that says
        OK or ERROR, which must not end it early."""
        with self._lock:
            self.port.write(b"AT+SBDRT\r")
            buf, end = b"", time.time() + timeout
            while time.time() < end:
                chunk = self.port.read(256)
                if chunk:
                    buf += chunk
                i = buf.find(b"+SBDRT:")
                if i >= 0:
                    body = buf[i + len(b"+SBDRT:"):]
                    body = body[2:] if body[:2] == b"\r\n" else body.lstrip(b"\r\n")
                    if len(body) >= length:
                        text, rest = body[:length], body[length:]
                        while b"OK" not in rest and time.time() < end:          # the closing OK, so the next command starts clean
                            more = self.port.read(64)
                            if not more:
                                break
                            rest += more
                        return text.decode("utf-8", "replace")
                elif b"ERROR" in buf:
                    raise RadioError("The satellite modem refused AT+SBDRT.")
            raise RadioError("The satellite modem did not hand over the waiting text.")

    def _clear_out(self):
        """Empty the modem's out buffer (AT+SBDD0 answers 0 when it did)."""
        if "1" in self._cmd("AT+SBDD0"):
            raise RadioError("The satellite modem could not clear its outgoing text.")

    def _session(self, sending=False):
        """One exchange with the satellite: sends what is in the modem's out buffer and fetches one waiting text. Unless
        a person has just asked to send, the out buffer is emptied first: a ring, the timer or a mailbox check never
        sends a text left behind."""
        with self._lock:
            if not sending:
                self._clear_out()
            r = parse_sbdix(" ".join(self._cmd("AT+SBDIX", timeout=70)))
            self._checked = time.time()
            if not r:
                raise RadioError("The satellite modem gave no result for the session.")
            if r["mt"] == 1:
                text = self._read_text(r["length"]).strip()
                if text:
                    self.emit("packet", {"t": time.time(), "dir": "rx", "via": "radio", "src": GATEWAY, "dst": self.me["id"], "channel": 0, "kind": "text", "packet_id": str(r["mtmsn"]),
                                         "facts": [{"fact": "node", "node_id": GATEWAY, "long_name": "Iridium gateway", "short_name": "SAT", "hw": "Iridium", "role": "Gateway"},
                                                   {"fact": "message", "direction": "rx", "channel": 0, "from_id": GATEWAY, "from_name": "Iridium gateway", "text": text[:1900]}]})
            self._ring = r["queued"] > 0        # more waiting: fetched on the next round, one credit each
            return r

    def _idle(self):
        last_signal = 0
        while self.alive:
            time.sleep(2)
            try:
                with self._lock:
                    waiting = self.port.read(64) if getattr(self.port, "in_waiting", 0) else b""
                if b"SBDRING" in waiting:
                    self._ring = True
                if self._ring or (self.check_s and time.time() - self._checked >= self.check_s):
                    self._ring = False
                    r = self._session()
                    if r["mo"] > 4 and r["mt"] == 2:
                        self._checked = time.time() - max(0, self.check_s - 120)        # no satellite: look again in two minutes
                if time.time() - last_signal > 300:
                    last_signal = time.time()
                    bars = self._bars()
                    if bars is not None:
                        self.emit("packet", {"t": time.time(), "dir": "rx", "via": "radio", "src": self.me["id"], "dst": "^all", "kind": "telemetry",
                                             "facts": [{"fact": "node", "node_id": self.me["id"], "long_name": self.me["name"], "hw": "Iridium"},
                                                       {"fact": "metric", "node_id": self.me["id"], "values": {"signal_bars": bars}}]})
            except RadioError as e:
                self.emit("log", {"level": "warning", "text": str(e)})
            except Exception as e:              # the port itself failed: open it again until it answers (the driver stays up, so nothing else would)
                if self.alive:
                    self.set_state("error", "The satellite modem stopped answering (%s)." % (str(e)[:80] or type(e).__name__))
                self._reopen()

    def _reopen(self):
        tries = 0
        while self.alive:
            try:
                self.port.close()
            except Exception:
                pass
            wait = REOPEN_S[min(tries, len(REOPEN_S) - 1)]
            end = time.time() + wait
            while self.alive and time.time() < end:
                time.sleep(min(0.5, wait))
            if not self.alive:
                return
            try:
                with self._lock:
                    self._open()
                self._ring = False              # a ring heard before the failure: checked on the next one
                self.set_state("connected")
                return
            except RadioError as e:
                tries += 1
                self.set_state("error", "%s Trying again in %d s." % (e, REOPEN_S[min(tries, len(REOPEN_S) - 1)]))

    def _bars(self):
        m = re.search(r"\+CSQ:\s*(\d)", " ".join(self._cmd("AT+CSQ", timeout=15)))
        return int(m.group(1)) if m else None

    def channels(self):
        return [{"index": 0, "used": True, "name": "Satellite gateway", "primary": True, "private": True, "key_b64": "", "fp": fingerprint(b"iridium-gateway"), "precision": None, "title": ""}]      # private and named, so it can be one end of a bridge

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        if peer:
            raise RadioError("A satellite modem has one conversation, with its gateway. Send on the Satellite gateway channel.")
        if emoji:
            raise RadioError("Reactions cannot be sent by satellite.")
        text = re.sub(r"[\r\n]+", " ", str(text)).strip()
        if not text or len(text.encode("ascii", "replace")) > MAX_TEXT or self.state != "connected":
            raise RadioError("The satellite modem is not connected." if self.state != "connected" else "A satellite text holds up to %d plain characters." % MAX_TEXT)
        with self._lock:
            try:
                self._cmd("AT+SBDWT=" + text.encode("ascii", "replace").decode())
                r = self._session(sending=True)
            finally:
                try:
                    self._cmd("AT+SBDD0")       # on every way out, failed or not: a later session must not send it unasked
                except Exception:
                    pass
            if r["mo"] > 4:
                raise RadioError("No satellite answered (result %d). Give the antenna a clear view of the sky and send again. Nothing was charged." % r["mo"])
        return {"packet_id": str(r["momsn"]), "from_id": self.me["id"], "from_name": self.me["name"], "ack": "delivered"}

    def action(self, name):
        if self.state != "connected":
            raise RadioError("The satellite modem is not connected.")
        if name == "signal":
            bars = self._bars()
            return "Signal %s of 5" % ("?" if bars is None else bars)
        if name == "check":
            r = self._session()
            if r["mo"] > 4 and r["mt"] == 2:
                return "No satellite answered. Nothing was charged."
            return "A text was waiting and has been fetched." if r["mt"] == 1 else "The mailbox is empty."
        raise RadioError("Unknown action.")
