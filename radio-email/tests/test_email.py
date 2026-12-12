"""Email as a radio, against stand-ins: a small SMTP server on this machine (plain, local) and an IMAP mailbox in memory.
No real mail is sent anywhere."""
import socketserver, threading, time
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default as POLICY

import pytest
from meshfu.drivers.base import RadioError
from conftest import driver_class

Email = driver_class("email")
from mfdrv_email import email_driver as E                                  # noqa: E402  (on the path once the class is loaded)


class _Smtp(socketserver.StreamRequestHandler):
    def handle(self):
        w = lambda s: self.wfile.write((s + "\r\n").encode())
        w("220 stand-in")
        data, mail = None, []
        while True:
            line = self.rfile.readline()
            if not line:
                return
            if data is not None:
                if line in (b".\r\n", b".\n"):
                    self.server.got.append(b"".join(data))
                    data = None
                    w("250 queued")
                else:
                    data.append(line[1:] if line.startswith(b"..") else line)
                continue
            cmd = line.decode().strip().upper()
            if cmd.startswith(("EHLO", "HELO")):
                w("250-stand-in")
                w("250 AUTH PLAIN")
            elif cmd.startswith("AUTH PLAIN"):
                import base64
                self.server.logins.append(base64.b64decode(line.split()[-1]).split(b"\0")[1:])
                w("235 ok")
            elif cmd.startswith("RCPT") and "REFUSED@" in cmd:
                w("550 no such user")
            elif cmd.startswith(("MAIL", "RCPT", "RSET", "NOOP")):
                w("250 ok")
            elif cmd == "DATA":
                data = []
                w("354 go on")
            elif cmd == "QUIT":
                w("221 bye")
                return
            else:
                w("502 not here")


@pytest.fixture
def smtp():
    class S(socketserver.ThreadingTCPServer):
        allow_reuse_address, daemon_threads = True, True
    srv = S(("127.0.0.1", 0), _Smtp)
    srv.got, srv.logins = [], []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


class Mailbox:
    """IMAP in memory: uid -> (raw bytes, seen). Header fetches are answered as a server does (UID and size before the
    headers); what was fetched is written down."""
    def __init__(self, folders=("INBOX",)):
        self.mail, self.selected, self.logins, self.folders, self.fetched, self.sizes = {}, None, 0, folders, [], {}
        self.untagged_responses = {"UIDVALIDITY": [b"7"]}

    def put(self, raw, size=None):
        uid = str(len(self.mail) + 1).encode()
        self.mail[uid] = [raw, False]
        if size:
            self.sizes[uid] = size
        return uid

    def select(self, folder):
        self.selected = folder
        return ("OK", [b"1"]) if folder in ['"%s"' % f for f in self.folders] else ("NO", [b"no such folder"])

    def uid(self, cmd, *args):
        if cmd == "search":
            return "OK", [b" ".join(u for u, (_, seen) in self.mail.items() if not seen)]
        if cmd == "fetch" and "HEADER.FIELDS" in args[1]:
            out = []
            for u in args[0].split(b","):
                raw = self.mail[u][0].replace(b"\r\n", b"\n")
                head = raw.split(b"\n\n", 1)[0] + b"\n\n"
                self.fetched.append((u, "headers"))
                out += [(b"1 (UID %s RFC822.SIZE %d BODY[HEADER.FIELDS (FROM)] {n}" % (u, self.sizes.get(u, len(raw))), head), b")"]
            return "OK", out
        if cmd == "fetch":
            self.fetched.append((args[0], "whole"))
            return "OK", [(b"1 (UID %s BODY[] {n}" % args[0], self.mail[args[0]][0]), b")"]
        if cmd == "store":
            self.mail[args[0]][1] = True
            return "OK", [b""]
        raise AssertionError(cmd)

    def logout(self):
        pass


def mail(frm, text, subject="Re: Message from the mesh", reply_to=None, html=False, **headers):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = frm, "base@example.org", subject
    for k, v in headers.items():
        m[k.replace("_", "-")] = v
    m["Message-ID"] = "<%s@mail.example.net>" % time.time_ns()
    if reply_to:
        m["In-Reply-To"] = reply_to
        m["References"] = "<older@x> " + reply_to
    if html:
        m.set_content("<p>%s</p>" % text.replace("\n", "<br>"), subtype="html")
    else:
        m.set_content(text)
    return m.as_bytes()


def start(smtp_srv, box=None, **options):
    events = []
    opts = {"smtp_host": "127.0.0.1", "smtp_port": smtp_srv.server_address[1], "smtp_security": "none", "password": "pw", "every_s": 30}
    opts.update(options)
    d = Email("email:base@example.org", lambda ev, data=None: events.append((ev, data)), opts)
    if box is not None:
        d.options["imap_host"] = "imap.stand-in"
        d._imap_open = lambda: box
    d.start()
    return d, events


def wait(cond, s=5):
    end = time.time() + s
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def messages(events):
    return [f for ev, data in events if ev == "packet" for f in data["facts"] if f["fact"] == "message"]


def test_addresses_and_settings():
    assert E.parse_conn("email:Base@Example.org") == "base@example.org"
    for bad in ("email:", "email:nobody", "mail:a@b.c"):
        with pytest.raises(RadioError):
            E.parse_conn(bad)
    assert E.clean_address("Sam Lee <Sam@Example.net>") == "sam@example.net" and E.clean_address("not an address") is None
    with pytest.raises(RadioError, match="outgoing mail server"):
        Email("email:base@example.org", lambda *a: None, {}).start()


def test_only_the_new_words_of_a_reply():
    assert E.new_words("Yes, on my way.\n\nOn Fri, Dec 11, 2026 at 5:00 PM Base <base@example.org> wrote:\n> Where are you?\n") == "Yes, on my way."
    assert E.new_words("ok\n-- \nSam\nsent from my phone") == "ok"
    assert E.new_words("> quoted first\nnew words\n-----Original Message-----\nold") == "new words"
    assert E.new_words("Oui.\nLe ven. 11 déc. 2026, Base a écrit :\n> Où ?") == "Oui."


def test_sending_marks_and_threads(smtp):
    d, events = start(smtp)
    assert wait(lambda: d.state == "connected")
    out = d.send_text("Running late, home by six.", peer="Sam <sam@example.net>")
    assert out["ack"] == "sent" and out["from_id"] == "base@example.org" and E.OURS.search(out["packet_id"])
    assert smtp.logins[0] == [b"base@example.org", b"pw"]                # the mailbox's own name and password
    assert wait(lambda: smtp.got)
    m = BytesParser(policy=POLICY).parsebytes(smtp.got[0])
    assert m["To"] == "sam@example.net" and m["From"] == "base@example.org" and m["Subject"] == "Message from the mesh"
    body = m.get_body(preferencelist=("plain",)).get_content()
    assert body.startswith("Running late, home by six.") and "MeshFu radio gateway" in body
    d.send_text("Second.", peer="sam@example.net")                      # the next mail to the same address threads under the first
    assert wait(lambda: len(smtp.got) == 2)
    assert BytesParser(policy=POLICY).parsebytes(smtp.got[1])["In-Reply-To"] == out["packet_id"]
    with pytest.raises(RadioError, match="email address"):
        d.send_text("x", peer="!a1b2c3d4")
    with pytest.raises(RadioError, match="refused the address"):
        d.send_text("x", peer="refused@example.net")
    d.stop()


def test_replies_and_listed_senders_are_read_the_rest_left_unread(smtp):
    box = Mailbox()
    old = box.put(mail("someone@example.com", "Waiting before MeshFu connected", reply_to=None))
    d, events = start(smtp, box, allow=["Pat@Example.com"])
    assert wait(lambda: d.state == "connected")
    sent = d.send_text("Where are you?", peer="sam@example.net")["packet_id"]
    reply = box.put(mail("Sam Lee <sam@example.net>", "At the trailhead.\n\nOn Fri, Base wrote:\n> Where are you?", reply_to=sent))
    listed = box.put(mail("pat@example.com", "Hello from Pat", html=True))
    stranger = box.put(mail("spam@example.biz", "Buy now", reply_to="<123.456.meshfu@example.org>"))       # a made-up tag
    d.wake.set()
    assert wait(lambda: len(messages(events)) == 2)
    got = {m["from_id"]: m for m in messages(events)}
    assert got["sam@example.net"]["text"] == "At the trailhead." and got["sam@example.net"]["peer"] == "sam@example.net"
    assert got["sam@example.net"]["from_name"] == "Sam Lee" and got["pat@example.com"]["text"] == "Hello from Pat"
    assert box.mail[reply][1] and box.mail[listed][1] and not box.mail[stranger][1] and not box.mail[old][1]
    # a restarted radio with the same mailbox password still knows its own mail
    d.stop()
    d2, events2 = start(smtp, box)
    again = box.put(mail("sam@example.net", "Still here.", reply_to=sent))
    d2.wake.set()
    assert wait(lambda: messages(events2))
    assert messages(events2)[0]["text"] == "Still here." and box.mail[again][1]
    d2.stop()


def test_a_mailbox_that_refuses_is_said_plainly(smtp):
    d, events = start(smtp)
    d.imap = ("imap.stand-in", 993, "ssl")

    def refuse():
        raise RadioError("The incoming mail server refused (login).")
    d._imap_open = refuse
    d.wake.set()
    assert wait(lambda: d.state == "error" and "refused" in d.error)
    d.stop()


def test_automatic_mail_is_never_a_message(smtp):
    box = Mailbox()
    d, events = start(smtp, box)
    assert wait(lambda: d.state == "connected")
    sent = d.send_text("Where are you?", peer="sam@example.net")["packet_id"]
    away = box.put(mail("sam@example.net", "I am out of the office.", reply_to=sent, Auto_Submitted="auto-replied"))
    bulk = box.put(mail("sam@example.net", "Digest", reply_to=sent, Precedence="bulk"))
    bounce = box.put(mail("MAILER-DAEMON@example.net", "Delivery failed", reply_to=sent))
    ms = box.put(mail("sam@example.net", "Automatic reply", reply_to=sent, X_Auto_Response_Suppress="All"))
    person = box.put(mail("sam@example.net", "Here, at the trailhead.", reply_to=sent, Auto_Submitted="no"))
    d.wake.set()
    assert wait(lambda: messages(events))
    time.sleep(0.3)
    assert [m["text"] for m in messages(events)] == ["Here, at the trailhead."]
    assert box.mail[person][1] and not any(box.mail[u][1] for u in (away, bulk, bounce, ms))      # left unread
    d.stop()


def test_only_headers_of_other_mail_are_fetched_once_and_none_is_missed(smtp):
    box = Mailbox()
    news = [box.put(mail("news@example.com", "Weekly news " * 50, subject="News")) for _ in range(120)]
    d, events = start(smtp, box, allow=["pat@example.com"])
    assert wait(lambda: d.state == "connected")
    pat = box.put(mail("pat@example.com", "Hello from Pat"))                        # 160 unrelated unread mails around it, most of them newer
    for _ in range(40):
        box.put(mail("news@example.com", "More news", subject="News"))
    d.wake.set()
    assert wait(lambda: messages(events))
    assert messages(events)[0]["text"] == "Hello from Pat" and box.mail[pat][1]
    assert not [u for u, how in box.fetched if how == "whole" and u != pat]       # the whole mail only of what is for MeshFu
    heads = len(box.fetched)
    d.wake.set()
    time.sleep(0.5)
    assert len(box.fetched) == heads and not box.mail[news[0]][1]                 # judged once: not fetched again each round
    d.stop()


def test_a_folder_name_with_a_space_and_a_mail_too_large_to_fetch(smtp):
    box = Mailbox(folders=("Mesh replies",))
    big = box.put(mail("pat@example.com", "photos", subject="Photos from camp"), size=50 * 1024 * 1024)
    d, events = start(smtp, box, allow=["pat@example.com"], folder="Mesh replies")
    assert wait(lambda: messages(events))
    assert box.selected == '"Mesh replies"' and d.state == "connected"
    assert messages(events)[0]["text"].startswith("Photos from camp\n") and "larger than 2 MB" in messages(events)[0]["text"]
    assert (big, "whole") not in box.fetched and box.mail[big][1]
    d.stop()
