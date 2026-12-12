"""Email through an ordinary mailbox, as a radio: each address is a node, each exchange a direct conversation.

Written email:<the mailbox's address>. Mail is sent with SMTP and replies are read with IMAP, both with the mailbox's
own user name and password (kept sealed with the radio's settings). What is read:

- replies to mail sent from here (their In-Reply-To or References name a message this radio sent: its Message-ID
  carries a tag made with the mailbox's own password, so a reply is recognised after a restart too), and
- mail from the addresses listed in "Also read mail from these addresses".

Anything else in the folder is left alone, unread. A reply is cut at the quoted text below it ("On ... wrote:", lines
starting with ">", a "-- " signature), so only the new words reach the conversation. Mail already waiting when the
radio connects is shown without an alert storm.

Email leaves the mesh: it crosses the internet and the mail providers' servers, and is not end-to-end encrypted.
Nothing is sent here except what a person or an automatic feature of MeshFu sends to an address; while MeshFu is
dark the radio is disconnected, so no mail is sent or read.
"""
import email.utils, hashlib, hmac, imaplib, os, re, smtplib, ssl, threading, time
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default as POLICY

from meshfu.drivers.base import Driver, RadioError

ADDRESS = re.compile(r"^[^@\s<>;,]+@[^@\s<>;,]+\.[^@\s<>;,]+$")
OURS = re.compile(r"<([0-9a-f]{16})\.([0-9a-f]{12})\.meshfu@")       # a Message-ID this radio made: <nonce.tag.meshfu@domain>
QUOTE_START = (re.compile(r"^\s*On .{3,200}wrote:\s*$", re.I), re.compile(r"^\s*-{2,}\s*Original Message\s*-{2,}", re.I),
               re.compile(r"^\s*From:\s.+", re.I), re.compile(r"^\s*Le .{3,200}a écrit\s*:\s*$", re.I), re.compile(r"^\s*El .{3,200}escribió:\s*$", re.I))


def clean_address(a):
    a = email.utils.parseaddr(str(a or ""))[1].strip().lower()
    return a if ADDRESS.match(a) and len(a) <= 120 else None


def parse_conn(conn):
    m = re.fullmatch(r"email:(.+)", (conn or "").strip())
    a = clean_address(m.group(1)) if m else None
    if not a:
        raise RadioError("Enter the mailbox as email:you@example.org.")
    return a


def new_words(text):
    """The words of a reply above what it quotes: cut at "On ... wrote:", an original-message line, quoted lines (">")
    and a "-- " signature; blank lines at the ends dropped."""
    out = []
    for line in str(text or "").replace("\r\n", "\n").split("\n"):
        if line.rstrip() == "--" or line.startswith("-- ") or any(r.match(line) for r in QUOTE_START):
            break
        if line.lstrip().startswith(">"):
            continue
        out.append(line.rstrip())
    words = "\n".join(out).strip()
    return re.sub(r"\n{3,}", "\n\n", words)


def body_text(msg):
    """The plain text of a mail (or its HTML part with the tags taken out, when there is no plain text)."""
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except Exception:
        return ""
    if part.get_content_subtype() == "html":
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
        text = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", text)
        text = re.sub(r"<[^>]+>", "", text)
        text = re.sub(r"[ \t]+", " ", text)
    return text


class EmailDriver(Driver):
    protocol, title, mark = "email", "Email (a mailbox)", "EM"
    capabilities = ("direct",)
    max_text = 4000

    def start(self):
        o = self.options
        self.address = parse_conn(self.conn)
        self.smtp = (str(o.get("smtp_host") or "").strip(), int(o.get("smtp_port") or 587), str(o.get("smtp_security") or "starttls"))
        self.imap = (str(o.get("imap_host") or "").strip(), int(o.get("imap_port") or 993), str(o.get("imap_security") or "ssl"))
        self.user, self.password = str(o.get("user") or self.address).strip(), str(o.get("password") or "")
        self.folder = str(o.get("folder") or "INBOX").strip() or "INBOX"
        self.every = max(30, int(o.get("every_s") or 120))
        self.allow = {a for a in (clean_address(x) for x in o.get("allow") or []) if a}
        self.subject = str(o.get("subject") or "Message from the mesh").strip()[:120] or "Message from the mesh"
        if not self.smtp[0]:
            raise RadioError("Enter the outgoing mail server (SMTP).")
        self.key = hashlib.sha256(("meshfu-email|%s|%s" % (self.address, self.password)).encode()).digest()
        self.thread = {}                              # the last Message-ID to and from each address (mail threads under it)
        self.me = {"id": self.address, "name": self.address}
        self.alive, self.first, self.wake = True, True, threading.Event()
        self.set_state("connecting")
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.alive = False
        self.wake.set()
        self.set_state("disconnected")

    # ---- the servers (separate methods, so tests can put stand-ins in their place)
    def _context(self):
        return ssl.create_default_context()

    def _smtp_open(self):
        host, port, sec = self.smtp
        try:
            if sec == "ssl":
                s = smtplib.SMTP_SSL(host, port, timeout=30, context=self._context())
            else:
                s = smtplib.SMTP(host, port, timeout=30)
                if sec == "starttls":
                    s.starttls(context=self._context())
            if self.password:
                s.login(self.user, self.password)
            return s
        except smtplib.SMTPAuthenticationError:
            raise RadioError("The outgoing mail server refused the user name or password.")
        except (OSError, smtplib.SMTPException) as e:
            raise RadioError("Could not reach the outgoing mail server (%s)." % (str(e)[:80] or type(e).__name__))

    def _imap_open(self):
        host, port, sec = self.imap
        try:
            i = imaplib.IMAP4_SSL(host, port, ssl_context=self._context(), timeout=30) if sec == "ssl" else imaplib.IMAP4(host, port, timeout=30)
            if sec == "starttls":
                i.starttls(ssl_context=self._context())
            i.login(self.user, self.password)
            return i
        except imaplib.IMAP4.error as e:
            raise RadioError("The incoming mail server refused (%s)." % (str(e)[:80] or "login"))
        except OSError as e:
            raise RadioError("Could not reach the incoming mail server (%s)." % (str(e)[:80] or type(e).__name__))

    # ---- reading
    def _run(self):
        while self.alive:
            try:
                if self.imap[0]:
                    self._poll()
                if self.state != "connected":
                    self.set_state("connected")
            except RadioError as e:
                if self.alive:
                    self.set_state("error", str(e))
            except Exception as e:                    # an unreadable answer: said, and tried again next time
                if self.alive:
                    self.set_state("error", "Reading mail failed (%s)." % (str(e)[:80] or type(e).__name__))
            self.first = False
            self.wake.wait(self.every)
            self.wake.clear()

    def _wanted(self, msg):
        sender = clean_address(msg.get("From"))
        if not sender or sender == self.address:
            return None
        refs = " ".join(str(msg.get(h) or "") for h in ("In-Reply-To", "References"))
        replying = any(self._ours(n, tag) for n, tag in OURS.findall(refs))
        return sender if replying or sender in self.allow else None

    def _poll(self):
        i = self._imap_open()
        try:
            typ, _ = i.select(self.folder)
            if typ != "OK":
                raise RadioError("The folder %s was not found in the mailbox." % self.folder)
            typ, data = i.uid("search", None, "UNSEEN")
            for uid in (data[0] or b"").split()[-50:]:
                typ, got = i.uid("fetch", uid, "(BODY.PEEK[])")      # read without marking it read: only mail taken in is marked
                raw = next((part[1] for part in got or [] if isinstance(part, tuple)), None)
                if not raw:
                    continue
                msg = BytesParser(policy=POLICY).parsebytes(raw)
                sender = self._wanted(msg)
                if not sender:
                    continue                          # not for MeshFu: left unread in the mailbox
                i.uid("store", uid, "+FLAGS", "(\\Seen)")
                text = new_words(body_text(msg)) or str(msg.get("Subject") or "").strip()
                if not text:
                    continue
                name = email.utils.parseaddr(str(msg.get("From") or ""))[0].strip() or sender
                mid = str(msg.get("Message-ID") or "").strip()
                if mid:
                    self.thread[sender] = mid
                self.emit("packet", {"t": time.time(), "dir": "rx", "via": "radio", "src": sender, "dst": self.address, "kind": "text",
                                     "packet_id": mid[:120] or None, "info": {"stored": self.first},
                                     "facts": [{"fact": "node", "node_id": sender, "long_name": name[:60], "short_name": sender.split("@")[0][:4], "hw": "Email", "role": "Email"},
                                               {"fact": "message", "direction": "rx", "peer": sender, "from_id": sender, "from_name": name[:60], "text": text[:self.max_text]}]})
        finally:
            try:
                i.logout()
            except Exception:
                pass

    # ---- sending
    def _tag(self, nonce):
        return hmac.new(self.key, nonce.encode(), hashlib.sha256).hexdigest()[:12]

    def _ours(self, nonce, tag):
        return hmac.compare_digest(self._tag(nonce), tag)

    def _make_id(self):
        nonce = os.urandom(8).hex()
        return "<%s.%s.meshfu@%s>" % (nonce, self._tag(nonce), self.address.split("@", 1)[1])

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        to = clean_address(peer)
        if not to:
            raise RadioError("Mail goes to an email address: open a direct conversation with the address.")
        text = str(text or "").strip()
        if not text or len(text.encode("utf-8")) > self.max_text:
            raise RadioError("A mail from here holds up to %d characters." % self.max_text)
        msg = EmailMessage()
        msg["From"] = self.address
        msg["To"] = to
        msg["Subject"] = self.subject
        msg["Date"] = email.utils.formatdate(localtime=False)
        mid = self._make_id()
        msg["Message-ID"] = mid
        last = self.thread.get(to)
        if last:
            msg["In-Reply-To"] = last
            msg["References"] = last
        msg.set_content(text + "\n\n--\nSent from a MeshFu radio gateway. Reply to this mail to answer; only the new words of a reply are passed on.\n")
        s = self._smtp_open()
        try:
            s.send_message(msg)
        except smtplib.SMTPRecipientsRefused:
            raise RadioError("The mail server refused the address %s." % to)
        except (OSError, smtplib.SMTPException) as e:
            raise RadioError("The mail was not sent (%s)." % (str(e)[:80] or type(e).__name__))
        finally:
            try:
                s.quit()
            except Exception:
                pass
        self.thread[to] = mid
        if self.imap[0]:
            self.wake.set()                           # look for an answer sooner than the next round
        return {"packet_id": mid, "from_id": self.address, "from_name": self.address, "ack": "sent"}
