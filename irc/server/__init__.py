"""The IRC gateway plugin: the mesh in any chat app that speaks IRC (Pidgin, HexChat, irssi, phone apps).

IRC is an old, simple chat protocol that these apps already know, so nothing has to be installed in them. A person
adds an IRC account that points at this server, with their MeshFu name as the nickname and their MeshFu password
as the server password. Then:
  - every channel of every radio is a room, named #<radio>-<number>-<name> (for example #mt1-0-longfast);
  - what is heard on a channel appears in its room, said by the node that sent it;
  - a line typed in a room is sent on that channel; a private message to a node's nickname is a direct message;
  - direct messages from nodes arrive as private messages.
Viewers can read but not send. Sending follows every rule of the page: the radio's limits, and nothing while dark.
The connection is not encrypted: use it on a network you trust.

Uses only ctx (interface version 2): MeshFu opens the listening port (network:listen) and checks names and
passwords (signin:check: wrong passwords count towards the same limit as on the page); messages are sent in the
name of the person who typed them (messages:send, per account).
"""
import asyncio, json, re, threading, time

from fastapi import Body, HTTPException

NAME = "meshfu"
MAX_CLIENTS, PER_ADDRESS = 64, 8                   # connections at once, in all and from one address
SIGN_IN_S, IDLE_S, RECHECK_S = 30, 600, 60          # to sign in; silence before a connection is closed; between checks of the account
MAX_BUFFER = 1024 * 1024                            # what may wait to be sent to an app that does not read
SAFE = re.compile(r"[^A-Za-z0-9_\-\[\]]")


def nick_of(name, taken=()):
    n = SAFE.sub("_", str(name or "node").strip())[:28].strip("_") or "node"
    if n[0].isdigit() or n[0] == "-":
        n = "_" + n
    base, i = n, 2
    while n.lower() in taken:
        n, i = "%s_%d" % (base, i), i + 1
    return n


class Irc:
    def __init__(self, ctx):
        self.ctx = ctx
        self.clients, self._server, self._loop = set(), None, None
        self.note, self.running = "", False
        self._nicks, self._nodes = {}, {}            # nick (lower) -> (radio, node id, nick) ; (radio, node id) -> nick
        self._lock = threading.RLock()                # the one connection: the pane's route runs in another thread than the loop
        db = self.db = ctx.db()
        with self._lock:
            db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
            if not db.execute("SELECT 1 FROM kv WHERE key='conf'").fetchone():
                try:
                    old = db.execute("SELECT value FROM adopted WHERE name='irc'").fetchone()
                except Exception:
                    old = None
                if old:
                    db.execute("INSERT INTO kv (key, value) VALUES ('conf', ?)", (old[0],))
        ctx.on("message", lambda radio, data: self._on_event(radio, "message", data))

    # ---- settings and life
    def conf(self):
        with self._lock:
            row = self.db.execute("SELECT value FROM kv WHERE key='conf'").fetchone()
        return dict({"on": False, "port": 6667}, **(json.loads(row[0]) if row else {}))

    def _save(self, c):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))

    def view(self):
        return {"conf": self.conf(), "note": self.note, "people": sorted(c.nick for c in list(self.clients) if c.nick and c.ready), "rooms": [r["room"] for r in self.rooms()]}

    async def configure(self, body):
        with self._lock:                             # read, change and save as one step
            c = self.conf()
            if "on" in body:
                c["on"] = bool(body["on"])
            if "port" in body:
                try:
                    c["port"] = int(body["port"])
                    assert 1024 <= c["port"] <= 65535
                except (TypeError, ValueError, AssertionError):
                    raise ValueError("A port must be a number from 1024 to 65535.")
            self._save(c)
        await self.restart()
        return self.view()

    async def start(self):
        self._loop = asyncio.get_running_loop()
        self.running = True
        await self.restart()

    async def stop(self):
        self.running = False
        await self.close()

    async def restart(self):
        await self.close()
        c = self.conf()
        if not (c["on"] and self.running) or self.ctx.dark():
            self.note = ""
            return
        try:
            sock = await asyncio.get_running_loop().run_in_executor(None, self.ctx.listen, c["port"])
            self._server = await asyncio.start_server(self._client, sock=sock)
            self.note = "Listening on port %d" % c["port"]
        except Exception as e:
            self.note = "Could not listen on port %d: %s" % (c["port"], e)

    async def close(self):
        if self._server:
            self._server.close()
            self._server = None
        for c in list(self.clients):
            c.writer.close()
        self.clients = set()

    # ---- rooms and nicknames
    def rooms(self):
        out = []
        for r in self.ctx.radios():
            try:
                chans = self.ctx.channels(r["id"]) or []
            except Exception:
                chans = []
            for ch in chans:
                i = ch.get("index")
                if i is None or ch.get("role") == "DISABLED":
                    continue
                label = SAFE.sub("", str(ch.get("name") or ("primary" if i == 0 else "")).lower())[:20]
                out.append({"room": "#%s-%d%s" % (r["id"], i, "-" + label if label else ""), "radio": r["id"], "channel": i, "topic": "%s, channel %d%s" % (r["label"] or r["id"], i, " " + ch["name"] if ch.get("name") else "")})
        return out

    def _room(self, name):
        m = re.match(r"^#([A-Za-z0-9]+)-(\d+)", name or "")
        return next((r for r in self.rooms() if m and r["radio"] == m.group(1) and r["channel"] == int(m.group(2))), None)

    def nick(self, radio, node_id, fallback=""):
        key = (radio, node_id)
        if key not in self._nodes:
            n = next((x for x in self.ctx.nodes(radio) if x["node_id"] == node_id), None) if node_id else None
            name = (n or {}).get("nickname") or (n or {}).get("long_name") or (n or {}).get("short_name") or fallback or str(node_id or "node").lstrip("!")
            nk = nick_of(name, self._nicks)
            self._nodes[key], self._nicks[nk.lower()] = nk, (radio, node_id, nk)
            if len(self._nicks) > 5000:
                self._nicks.clear(); self._nodes.clear()
        return self._nodes[key]

    # ---- the mesh side
    def _on_event(self, radio_id, kind, data):
        if kind != "message" or not data or not self.clients or data.get("emoji"):
            return
        text = " ".join(str(data.get("text") or "").split())
        if not text:
            return
        if data.get("direction") == "tx":
            if data.get("_irc"):
                return
            who, sender = "MeshFu", data.get("from_id")
        else:
            who = self.nick(radio_id, data.get("from_id"), data.get("from_name"))
        if data.get("peer") is None:
            room = next((r for r in self.rooms() if r["radio"] == radio_id and r["channel"] == (data.get("channel") or 0)), None)
            if room:
                # a client never hears back what it sent itself (the event can arrive before its send has returned)
                mine = lambda c: data.get("direction") == "tx" and (data.get("id") in c.sent or c.sending.pop(text, None) is not None)
                self._tell([c for c in self.clients if room["room"].lower() in c.joined and not mine(c)], ":%s!node@mesh PRIVMSG %s :%s" % (who, room["room"], text))
        elif data.get("direction") == "rx":
            for c in list(self.clients):
                if c.ready:
                    c.say(":%s!node@mesh PRIVMSG %s :%s" % (who, c.nick, text))

    def _tell(self, clients, line):
        for c in clients:
            c.say(line)

    # ---- one connected app
    async def _client(self, reader, writer):
        peer = writer.get_extra_info("peername")
        addr = peer[0] if isinstance(peer, (tuple, list)) and peer else "?"
        if len(self.clients) >= MAX_CLIENTS or sum(1 for x in list(self.clients) if x.addr == addr) >= PER_ADDRESS:
            try:
                writer.write(b"ERROR :Too many connections\r\n")
                writer.close()
            except Exception:
                pass
            return
        c = _Client(self, reader, writer)
        c.addr = addr
        self.clients.add(c)
        try:
            await c.run()
        except Exception:
            pass
        finally:
            self.clients.discard(c)
            writer.close()


class _Client:
    def __init__(self, irc, reader, writer):
        self.irc, self.reader, self.writer = irc, reader, writer
        self.nick, self.password, self.ready, self.role, self.joined, self.sent = "", "", False, "", set(), set()
        self.account, self.addr, self.checked = "", "", 0.0
        self.sending = {}                               # text -> when, for what this client is sending right now

    def say(self, line):
        try:
            if self.writer.transport.get_write_buffer_size() > MAX_BUFFER:
                self.writer.close()                     # an app that does not read: dropped, before what waits for it fills the memory
                return
            self.writer.write((line[:480] + "\r\n").encode("utf-8", "replace"))
        except Exception:
            pass

    def num(self, code, text):
        self.say(":%s %s %s %s" % (NAME, code, self.nick or "*", text))

    async def still_valid(self):
        """Whether the account still exists, is enabled, has the same password and the same role: checked again every
        minute and before each send, so a removed, disabled or changed account no longer reads or sends."""
        self.checked = time.monotonic()
        acc = await asyncio.get_running_loop().run_in_executor(None, self.irc.ctx.sign_in, self.account, self.password or "", "IRC account check")
        if acc and acc["role"] == self.role:
            return True
        self.say("ERROR :Your MeshFu account was changed, disabled or removed. Sign in again.")
        try:
            await self.writer.drain()
        except Exception:
            pass
        return False

    async def run(self):
        opened = heard = time.monotonic()
        while True:
            now = time.monotonic()
            if not self.ready:
                wait = SIGN_IN_S - (now - opened)           # a connection that does not sign in soon is closed
                if wait <= 0:
                    self.say("ERROR :Sign in within %d seconds." % SIGN_IN_S)
                    return
            else:
                if now - heard >= IDLE_S:
                    return
                if now - self.checked >= RECHECK_S and not await self.still_valid():
                    return
                wait = min(RECHECK_S, IDLE_S - (now - heard))
            try:
                raw = await asyncio.wait_for(self.reader.readline(), max(0.1, wait))
            except asyncio.TimeoutError:
                continue
            heard = time.monotonic()
            if not raw:
                return
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if not line:
                continue
            head, _, tail = line.partition(" :")
            parts = head.split()
            if not parts:
                continue
            cmd, args = parts[0].upper(), parts[1:] + ([tail] if _ else [])
            if cmd == "PASS":                                  # a password may hold spaces, and apps differ on whether they mark it with a colon
                rest = line.partition(" ")[2]
                args = [rest[1:] if rest.startswith(":") else rest]
            if await self.handle(cmd, args) is False:
                return
            await self.writer.drain()

    async def sign_in(self):
        acc = await asyncio.get_running_loop().run_in_executor(None, self.irc.ctx.sign_in, self.nick, self.password or "", "IRC sign-in")
        if not acc:
            self.num("464", ":Sign-in refused. Use your MeshFu name as the nickname and your MeshFu password as the server password.")
            return False
        self.account, self.checked = acc["name"], time.monotonic()
        self.nick, self.role, self.ready = acc["name"].replace(" ", "_"), acc["role"], True
        self.irc.ctx.audit("signed in over IRC", acc["name"])
        self.num("001", ":Welcome to the mesh through MeshFu, %s" % self.nick)
        self.num("002", ":Your host is %s" % NAME)
        self.num("004", "%s meshfu o o" % NAME)
        self.num("005", "CHANTYPES=# NICKLEN=30 NETWORK=MeshFu :are supported by this server")
        self.num("375", ":- %s -" % NAME)
        for words in ("Rooms are the channels of each radio: /list shows them, /join enters one.", "A private message to a node's nickname is a direct message on the mesh.",
                      "You can read but not send." if self.role == "viewer" else "What you type is sent over the radio: keep it short."):
            self.num("372", ":- " + words)
        self.num("376", ":End of message of the day")
        return True

    async def handle(self, cmd, args):
        irc = self.irc
        if cmd == "CAP":
            if args and args[0].upper() == "LS":
                self.say(":%s CAP * LS :" % NAME)
            return
        if cmd == "PASS":
            self.password = args[0] if args else ""
            return
        if cmd == "NICK":
            if not self.ready:
                self.nick = args[0] if args else ""
            return
        if cmd == "USER":
            return (await self.sign_in()) if not self.ready else None
        if cmd == "PING":
            self.say(":%s PONG %s :%s" % (NAME, NAME, args[0] if args else ""))
            return
        if cmd == "QUIT":
            return False
        if not self.ready:
            self.num("451", ":Sign in first")
            return
        if cmd == "LIST":
            self.num("321", "Channel :Users Name")
            for r in irc.rooms():
                self.num("322", "%s %d :%s" % (r["room"], len(self._names(r)), r["topic"]))
            self.num("323", ":End of list")
        elif cmd == "JOIN":
            for name in (args[0].split(",") if args else []):
                r = irc._room(name)
                if not r:
                    self.num("403", "%s :No such room. /list shows the rooms." % name)
                    continue
                self.joined.add(r["room"].lower())
                self.say(":%s!user@meshfu JOIN %s" % (self.nick, r["room"]))
                self.num("332", "%s :%s" % (r["room"], r["topic"]))
                names = self._names(r)
                for i in range(0, len(names), 20):
                    self.num("353", "= %s :%s" % (r["room"], " ".join(names[i:i + 20])))
                self.num("366", "%s :End of names" % r["room"])
        elif cmd == "PART":
            for name in (args[0].split(",") if args else []):
                self.joined.discard(name.lower())
                self.say(":%s!user@meshfu PART %s" % (self.nick, name))
        elif cmd == "NAMES" and args:
            r = irc._room(args[0])
            if r:
                self.num("353", "= %s :%s" % (r["room"], " ".join(self._names(r)[:60])))
            self.num("366", "%s :End of names" % args[0])
        elif cmd in ("WHO", "MODE", "USERHOST", "AWAY", "ISON", "WHOIS"):
            if cmd == "WHO":
                self.num("315", "%s :End of who" % (args[0] if args else "*"))
            elif cmd == "MODE" and args and args[0].startswith("#"):
                self.num("324", "%s +nt" % args[0])
        elif cmd in ("PRIVMSG", "NOTICE") and len(args) >= 2:
            await self._send(args[0], " ".join(args[1].split()))
        return

    def _names(self, room):
        since = time.time() - 86400
        out = [self.nick]
        for n in self.irc.ctx.nodes(room["radio"]):
            if (n.get("last_heard") or 0) > since and len(out) < 200:
                out.append(self.irc.nick(room["radio"], n["node_id"]))
        return out

    async def _send(self, target, text):
        irc = self.irc
        if not text or text.startswith("\x01"):
            return
        if not await self.still_valid():
            self.writer.close()
            return
        if self.role == "viewer":
            self.say(":%s NOTICE %s :This account can read but not send." % (NAME, self.nick))
            return
        self.sending[text] = time.time()
        if len(self.sending) > 50:
            self.sending = {k: v for k, v in self.sending.items() if time.time() - v < 60}
        try:
            if target.startswith("#"):
                r = irc._room(target)
                if not r:
                    self.num("403", "%s :No such room" % target)
                    return
                row = await irc.ctx.send(r["radio"], text, channel=r["channel"], account=self.account)
            else:
                who = irc._nicks.get(target.lower())
                if not who:
                    self.num("401", "%s :No node is known by that nickname yet" % target)
                    return
                row = await irc.ctx.send(who[0], text, peer=who[1], account=self.account)
            if row and row.get("id"):
                self.sent.add(row["id"])
                if len(self.sent) > 500:
                    self.sent.clear()
            irc.ctx.audit("message sent over IRC to " + target, self.account)
        except Exception as e:
            self.say(":%s NOTICE %s :Not sent: %s" % (NAME, self.nick, str(e)[:200] or e.__class__.__name__))


def setup(ctx):
    admin = ctx.need("admin")
    irc = Irc(ctx)
    ctx.irc = irc                                     # for tests
    ctx.on_start(irc.start)
    ctx.on_stop(irc.stop)

    @ctx.router.get("/api/irc")
    def view(who=admin):
        """Whether the gateway listens and on which port, who is connected, and the rooms."""
        return irc.view()

    @ctx.router.put("/api/irc")
    async def change(body: dict = Body(...), who=admin):
        """Switch the gateway on or off ({on}) and choose its port ({port}, 1024 to 65535)."""
        try:
            out = await irc.configure(body)
        except ValueError as e:
            raise HTTPException(400, str(e))
        ctx.audit("IRC gateway settings changed", who.get("name"))
        return out
