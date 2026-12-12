"""Email through an ordinary mailbox, as a radio: each address is a node, each exchange a direct conversation.

Written email:<the mailbox's address>. Mail is sent with SMTP and replies are read with IMAP, both with the mailbox's
own user name and password (kept sealed with the radio's settings). What is read:

- replies to mail sent from here (their In-Reply-To or References name a message this radio sent: its Message-ID
  carries a tag made with the mailbox's own password, so a reply is recognised after a restart too), and
- mail from the addresses listed in "Also read mail from these addresses".

Anything else in the folder is left alone, unread: only its headers are fetched, once while the radio runs; the whole
mail is fetched only when it is for MeshFu, and not above MAX_MAIL bytes. Automatic mail is never taken in as a message
(out-of-office replies, bounces, list mail: Auto-Submitted other than "no", Precedence bulk/junk/list/auto_reply,
List-Id, X-Autoreply/X-Autorespond, X-Auto-Response-Suppress, an empty Return-Path, a MAILER-DAEMON or postmaster
sender), so an automatic answer cannot start a mail loop. A reply is cut at the quoted text below it ("On ... wrote:",
lines starting with ">", a "-- " signature), so only the new words reach the conversation.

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
MAX_MAIL = 2 * 1024 * 1024                    # a mail larger than this is not fetched whole: its subject is taken in, with a note
HEADERS = "FROM IN-REPLY-TO REFERENCES MESSAGE-ID SUBJECT AUTO-SUBMITTED PRECEDENCE LIST-ID X-AUTOREPLY X-AUTORESPOND X-AUTO-RESPONSE-SUPPRESS RETURN-PATH"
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


def automatic(msg):
    """Whether a mail was sent by a machine (RFC 3834 and the common conventions), not written by a person."""
    auto = str(msg.get("Auto-Submitted") or "").split(";")[0].strip().lower()
    if auto and auto != "no":
        return True
    if str(msg.get("Precedence") or "").strip().lower() in ("bulk", "junk", "list", "auto_reply"):
        return True
    if any(msg.get(h) is not None for h in ("List-Id", "X-Autoreply", "X-Autorespond", "X-Auto-Response-Suppress")):
        return True
    if str(msg.get("Return-Path") or "x").strip() in ("<>", ""):
        return True                               # a bounce: sent with no return address
    local = (clean_address(msg.get("From")) or "").split("@")[0]
    return local in ("mailer-daemon", "postmaster")


def quote_folder(name):
    """A folder name as IMAP wants it: in quotes, so a name with a space works."""
    return '"%s"' % name.replace("\\", "\\\\").replace('"', '\\"')


def fetched(got):
    """(uid, size, header bytes) from an IMAP FETCH answer. The UID and size may come before the headers or after them."""
    out, items = [], list(got or [])
    for n, part in enumerate(items):
        if not isinstance(part, tuple):
            continue
        meta = part[0] + (items[n + 1] if n + 1 < len(items) and isinstance(items[n + 1], bytes) else b"")
        uid, size = re.search(rb"UID (\d+)", meta), re.search(rb"RFC822\.SIZE (\d+)", meta)
        if uid:
            out.append((uid.group(1), int(size.group(1)) if size else None, part[1]))
    return out


class EmailDriver(Driver):
    protocol, title, mark = "email", "Email (IMAP/SMTP mailbox)", "EM"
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
        self.judged, self.box = set(), None           # UIDs whose headers were already read, in this folder (and UIDVALIDITY)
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
        if not sender or sender == self.address or automatic(msg):
            return None
        refs = " ".join(str(msg.get(h) or "") for h in ("In-Reply-To", "References"))
        replying = any(self._ours(n, tag) for n, tag in OURS.findall(refs))
        return sender if replying or sender in self.allow else None

    def _poll(self):
        i = self._imap_open()
        try:
            typ, _ = i.select(quote_folder(self.folder))
            if typ != "OK":
                raise RadioError("The folder %s was not found in the mailbox." % self.folder)
            validity = (getattr(i, "untagged_responses", None) or {}).get("UIDVALIDITY", [None])[-1]
            if self.box != (self.folder, validity):     # another folder, or the server renumbered it: judge everything again
                self.box, self.judged = (self.folder, validity), set()
            typ, data = i.uid("search", None, "UNSEEN")
            unseen = (data[0] or b"").split() if data else []
            self.judged &= set(unseen)                  # read elsewhere, or deleted: no longer remembered
            new = [u for u in unseen if u not in self.judged]
            for at in range(0, len(new), 200):          # headers only, in batches: the whole mail only of what is for MeshFu
                batch = new[at:at + 200]
                typ, got = i.uid("fetch", b",".join(batch), "(UID RFC822.SIZE BODY.PEEK[HEADER.FIELDS (%s)])" % HEADERS)
                for uid, size, head in fetched(got):
                    if uid not in batch:
                        continue
                    self.judged.add(uid)
                    msg = BytesParser(policy=POLICY).parsebytes(head, headersonly=True)
                    if self._wanted(msg):
                        self._take(i, uid, size, msg)
        finally:
            try:
                i.logout()
            except Exception:
                pass

    def _take(self, i, uid, size, head):
        text = None
        if size is not None and size > MAX_MAIL:
            msg = head
            text = "%s\n[This email is larger than %d MB, so only its subject was fetched.]" % (str(head.get("Subject") or "").strip(), MAX_MAIL // (1024 * 1024))
        else:
            typ, got = i.uid("fetch", uid, "(BODY.PEEK[])")      # read without marking it read: only mail taken in is marked
            raw = next((part[1] for part in got or [] if isinstance(part, tuple)), None)
            if not raw:
                return
            msg = BytesParser(policy=POLICY).parsebytes(raw)
        sender = self._wanted(msg)                      # judged again on the whole mail
        if not sender:
            return
        i.uid("store", uid, "+FLAGS", "(\\Seen)")
        text = text or new_words(body_text(msg)) or str(msg.get("Subject") or "").strip()
        if not text:
            return
        name = email.utils.parseaddr(str(msg.get("From") or ""))[0].strip() or sender
        mid = str(msg.get("Message-ID") or "").strip()
        if mid:
            self.thread[sender] = mid
        self.emit("packet", {"t": time.time(), "dir": "rx", "via": "radio", "src": sender, "dst": self.address, "kind": "text",
                             "packet_id": mid[:120] or None, "info": {"stored": self.first},
                             "facts": [{"fact": "node", "node_id": sender, "long_name": name[:60], "short_name": sender.split("@")[0][:4], "hw": "Email", "role": "Email"},
                                       {"fact": "message", "direction": "rx", "peer": sender, "from_id": sender, "from_name": name[:60], "text": text[:self.max_text]}]})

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
            raise RadioError("Email is sent to an email address: open a direct conversation with the address.")
        text = str(text or "").strip()
        if not text or len(text.encode("utf-8")) > self.max_text:
            raise RadioError("An email can be up to %d bytes long." % self.max_text)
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
        msg.set_content(text + "\n\n--\nSent from a MeshFu radio gateway. Reply to this email to answer; only the new text of your reply is passed on.\n")
        s = self._smtp_open()
        try:
            s.send_message(msg)
        except smtplib.SMTPRecipientsRefused:
            raise RadioError("The mail server refused the address %s." % to)
        except (OSError, smtplib.SMTPException) as e:
            raise RadioError("The email was not sent (%s)." % (str(e)[:80] or type(e).__name__))
        finally:
            try:
                s.quit()
            except Exception:
                pass
        self.thread[to] = mid
        if self.imap[0]:
            self.wake.set()                           # look for an answer sooner than the next round
        return {"packet_id": mid, "from_id": self.address, "from_name": self.address, "ack": "sent"}
