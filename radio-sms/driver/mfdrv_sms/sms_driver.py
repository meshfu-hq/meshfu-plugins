"""Text messages (SMS) through a cellular modem, as a radio: each phone number is a node, each exchange a direct
conversation.

The modem is driven by ModemManager's own tool, mmcli, which most Linux systems with a cellular modem already have.
Written sms:mm (the first modem found) or sms:mm:N (modem number N as `mmcli -L` lists it).

Messages are read every few seconds; one that has been read is left on the modem unless the radio is set to delete
them. Which ones were read is remembered in a small file in MeshFu's data folder (MESHFU_DATA; without it, only while
the driver runs), so texts left on the modem do not come in again as new each time the radio starts. The file holds
only a hash of each text's number, time and words. Carrier texting and data rates apply: nothing is sent here except what a person or an automatic
feature of MeshFu sends to a number. With a list of allowed numbers set, texts from anyone else are logged and
not shown, and nothing can be sent to anyone else.

The allowed numbers (ten at most) can also be made one group channel: what any of them texts appears on it, and what
is sent on it goes to each of them as its own text. That channel can be one end of a bridge, which is how a mesh
channel reaches phones and back.
"""
import hashlib, json, os, re, shutil, subprocess, threading, time

from meshfu.drivers.base import Driver, RadioError, fingerprint

NUMBER = re.compile(r"^\+?[0-9]{3,15}$")
POLL_S = 8
GROUP_MAX = 10


def parse_conn(conn):
    m = re.fullmatch(r"sms:mm(?::(\d{1,3}))?", (conn or "").strip())
    if not m:
        raise RadioError("Enter the SMS modem as sms:mm (the first modem) or sms:mm:N (modem number N).")
    return m.group(1)


def clean_number(n):
    n = re.sub(r"[\s().-]", "", str(n or ""))
    return n if NUMBER.match(n) else None


class SmsDriver(Driver):
    protocol, title, mark = "sms", "SMS (cellular modem)", "SM"
    capabilities = ("direct",)
    max_text = 300                              # two joined texts; the modem splits and joins them itself
    actions = (("signal", "Signal strength"),)

    def start(self):
        self.index = parse_conn(self.conn)
        self.mmcli = os.environ.get("MESHFU_MMCLI") or shutil.which("mmcli")       # the variable is for tests: a stand-in for the tool
        if not self.mmcli:
            raise RadioError("ModemManager (the mmcli tool) is not installed on this server.")
        self.allow = {clean_number(n) for n in self.options.get("allow") or [] if clean_number(n)}
        self.delete = bool(self.options.get("delete_read"))
        self.group = bool(self.options.get("group")) and 0 < len(self.allow) <= GROUP_MAX
        self.capabilities = ("direct", "channels") if self.group else ("direct",)
        self.modem, self.seen, self.alive, self.first = None, {}, True, True     # seen: modem path -> the text's key
        self.read_file = self._read_file()
        self.read = self._load_read()
        self.me = {"id": "sms-modem", "name": "SMS modem"}
        self.set_state("connecting")
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.alive = False
        self.set_state("disconnected")

    def _mm(self, *args, timeout=25):
        try:
            p = subprocess.run([self.mmcli, *args], capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise RadioError("The modem tool did not answer (%s)." % (str(e)[:60] or "timeout"))
        if p.returncode != 0:
            raise RadioError((p.stderr or p.stdout or "The modem refused.").strip().splitlines()[-1][:160])
        return p.stdout

    def _json(self, *args):
        try:
            d = json.loads(self._mm(*args, "-J"))
        except (ValueError, RecursionError):
            raise RadioError("The modem tool answered with something unreadable.")
        if not isinstance(d, dict):
            raise RadioError("The modem tool answered in a form this driver does not know.")
        return d

    def _find(self):
        listed = self._json("-L").get("modem-list")
        modems = [m for m in listed if isinstance(m, str)] if isinstance(listed, list) else []
        if self.index is not None:
            modems = [m for m in modems if m.rsplit("/", 1)[-1] == self.index]
        if not modems:
            raise RadioError("No cellular modem was found." if self.index is None else "Modem %s was not found." % self.index)
        return modems[0]

    # ---- what was read, kept across restarts
    def _read_file(self):
        data = os.environ.get("MESHFU_DATA") or os.environ.get("MULTIMESH_DATA")
        if not data:
            return None
        return os.path.join(data, "drivers", "sms-read-%s.json" % hashlib.sha256(self.conn.strip().encode()).hexdigest()[:12])

    def _load_read(self):
        try:
            with open(self.read_file) as f:
                return {str(k) for k in json.load(f).get("read") or []}
        except (TypeError, OSError, ValueError, AttributeError):
            return set()

    def _save_read(self):
        if not self.read_file:
            return
        try:
            os.makedirs(os.path.dirname(self.read_file), mode=0o700, exist_ok=True)
            tmp = self.read_file + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"read": sorted(self.read)}, f)
            os.replace(tmp, self.read_file)
        except OSError as e:
            self.emit("log", {"level": "warning", "text": "Could not keep the list of texts read (%s)." % (str(e)[:80] or "error")})

    @staticmethod
    def _key(path, number, text, stamp):
        """The same text keeps the same key across restarts: its number, time stamp and words (the modem's path when it gives no time)."""
        return hashlib.sha256(("%s|%s|%s" % (number, stamp or path, text)).encode()).hexdigest()[:24]

    def _run(self):
        while self.alive:
            try:
                if self.modem is None:
                    self.modem = self._find()
                    own = ((self._json("-m", self.modem).get("modem") or {}).get("generic") or {}).get("own-numbers") or []
                    if own and clean_number(own[0]):
                        self.me = {"id": clean_number(own[0]), "name": "SMS %s" % clean_number(own[0])}
                    self.set_state("connected")
                self._poll()
            except RadioError as e:
                self.modem = None
                if self.alive:
                    self.set_state("error", str(e))
            except Exception as e:              # never stop reading for good: anything unexpected is shown and tried again
                self.modem = None
                if self.alive:
                    self.set_state("error", "Reading the modem failed (%s); trying again." % (str(e)[:120] or type(e).__name__))
            for _ in range(POLL_S * 2):
                if not self.alive:
                    return
                time.sleep(0.5)

    def _poll(self):
        paths = self._json("-m", self.modem, "--messaging-list-sms").get("modem.messaging.sms") or []
        paths = [p for p in paths if isinstance(p, str)] if isinstance(paths, list) else []
        before = set(self.read)
        for path in paths:
            if path in self.seen:
                continue
            sms = self._json("-s", path).get("sms")
            sms = sms if isinstance(sms, dict) else {}
            content, props = sms.get("content"), sms.get("properties")
            content, props = (content if isinstance(content, dict) else {}), (props if isinstance(props, dict) else {})
            state = props.get("state") or ""
            if state == "receiving":
                continue                        # a long text still arriving in parts: read it next time
            number, text = clean_number(content.get("number")), str(content.get("text") or "").strip()
            key = self._key(path, number, text, props.get("timestamp"))
            self.seen[path] = key
            if state != "received" or not number or not text or text == "--" or key in self.read:
                continue                        # (in self.read: read before the radio last started)
            self.read.add(key)
            pkt = {"t": time.time(), "dir": "rx", "via": "radio", "src": number, "dst": self.me["id"], "kind": "text", "packet_id": key, "info": {"stored": self.first}, "facts": []}
            if not self.allow or number in self.allow:
                where = {"channel": 0} if self.group else {"peer": number}
                pkt.update({"channel": 0, "dst": "^all"} if self.group else {})
                pkt["facts"] = [{"fact": "node", "node_id": number, "long_name": number, "short_name": number[-4:], "hw": "Phone", "role": "SMS"},
                                dict({"fact": "message", "direction": "rx", "from_id": number, "from_name": number, "text": text[:1600]}, **where)]
            else:
                pkt["info"]["not_allowed"] = True     # logged only: no node and no message for a number not on the list
            self.emit("packet", pkt)
            if self.delete:
                try:
                    self._mm("-m", self.modem, "--messaging-delete-sms=" + path)
                except RadioError:
                    pass
        self.seen = {p: k for p, k in self.seen.items() if p in paths}
        self.read &= set(self.seen.values())    # only what is still on the modem needs remembering
        if self.read != before:
            self._save_read()
        self.first = False

    def channels(self):
        if not self.group:
            return []
        return [{"index": 0, "used": True, "name": "Text group (%d numbers)" % len(self.allow), "primary": True, "private": True, "key_b64": "",
                 "fp": fingerprint(",".join(sorted(self.allow)).encode()), "precision": None, "title": ""}]

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        if not peer and self.group:
            sent, missed = [], []
            for n in sorted(self.allow):        # each number on its own: one that fails does not stop the rest, nor make them go twice on a resend
                try:
                    sent.append(self._one(text, n))
                except RadioError as e:
                    missed.append((n, str(e)))
            if not sent:
                raise RadioError(missed[0][1])
            if missed:
                return dict(sent[0], ack="failed: not sent to %s (%s); the other %d numbers have it" % (", ".join(n for n, _ in missed), missed[0][1][:80], len(sent)))
            return dict(sent[0], ack="sent")
        return self._one(text, peer)

    def _one(self, text, peer):
        number = clean_number(peer)
        if not number:
            raise RadioError("A text goes to a phone number: open a direct conversation with the number (digits, with the country code after a +).")
        if self.allow and number not in self.allow:
            raise RadioError("That number is not on this modem's list of allowed numbers.")
        if self.modem is None or self.state != "connected":
            raise RadioError("The modem is not connected.")
        text = re.sub(r"[\x00-\x1f]", " ", str(text)).strip()
        if not text or len(text) > self.max_text:
            raise RadioError("A text holds up to %d characters." % self.max_text)
        # mmcli takes the value in either kind of quote and has no escape: use the one the text does not contain, so
        # the person's characters go as written (a curly quote would make the whole text UCS-2: 70 characters a part, not 160)
        if "'" in text:
            q, text = '"', text.replace('"', "\u201d")
        else:
            q = "'"
        made = self._mm("-m", self.modem, "--messaging-create-sms=text=%s%s%s,number='%s'" % (q, text, q, number))
        m = re.search(r"(/\S*/SMS/\d+)", made)
        if not m:
            raise RadioError("The modem did not take the text.")
        self.seen[m.group(1)] = ""
        self._mm("-s", m.group(1), "--send", timeout=60)
        return {"packet_id": m.group(1).rsplit("/", 1)[-1], "from_id": self.me["id"], "from_name": self.me["name"], "ack": "sent"}

    def action(self, name):
        if name != "signal" or self.modem is None:
            raise RadioError("Unknown action." if name != "signal" else "The modem is not connected.")
        g = (self._json("-m", self.modem).get("modem") or {}).get("generic") or {}
        quality = (g.get("signal-quality") or {}).get("value")
        return "Signal %s%%, %s" % (quality if quality not in (None, "--") else "?", g.get("state") or "state unknown")
