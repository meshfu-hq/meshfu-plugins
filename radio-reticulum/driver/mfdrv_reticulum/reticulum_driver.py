"""Reticulum through MeshFu Loom: a complete Reticulum node with LXMF messaging, in a program of its own.

MeshFu does not load Reticulum itself. Each Reticulum radio is a Loom, which this driver either starts and looks after
or reaches where it already runs, and speaks to over Loom's HTTP API and its live events.

Written:
  loom:                  MeshFu starts a Loom for this radio. It finds other nodes on the local network; it joins the
                         public Reticulum network only when that is enabled in its settings (off for a new radio).
  rns:HOST:PORT          MeshFu starts a Loom for this radio, linked to the Reticulum node at HOST:PORT (rnsd, a
                         RadioHead) and nothing else. Radios added before Loom are written this way and keep working.
  loom:http://HOST:PORT  A Loom running elsewhere (on its own, or on a RadioHead). Options: {"token": its API token}.
Options: {"name": the name others see, "dir": the radio's own folder (set by the server)}.

A Loom started here keeps its data in <dir>/loom. On first start it takes over what the earlier driver kept in <dir>:
the identity (so the address stays the same), the chosen propagation node and the files received.

Interfaces, RNode set-up, identities and plugins are managed on Loom's own page, which MeshFu shows to administrators
at /loom/<radio id>/."""
import base64, json, os, re, secrets, shutil, signal, socket, subprocess, sys, threading, time, urllib.error, urllib.parse, urllib.request

from meshfu.drivers.base import Driver, RadioError, fingerprint

from . import rooms_and_notes as RN

HASH = re.compile(r"^[0-9a-f]{32}$")
STATE_ACK = {"delivered": "delivered", "stored": "stored on the propagation node", "failed": "failed: not delivered",
             "rejected": "failed: refused by the peer", "cancelled": "failed: cancelled"}


def parse_conn(conn):
    conn = (conn or "").strip()
    if conn in ("loom", "loom:", "loom:local"):
        return "managed", None
    if conn.startswith("loom:http://") or conn.startswith("loom:https://"):
        u = urllib.parse.urlparse(conn[5:])
        if u.hostname and u.port:
            return "remote", conn[5:].rstrip("/")
    if conn.startswith("rns:"):
        host, _, port = conn[4:].rpartition(":")
        if host and port.isdigit():
            return "managed", (host, int(port))
    raise RadioError("Write a Reticulum radio as loom: (a node run by MeshFu), rns:HOST:PORT (a node run by MeshFu, linked to "
                     "the Reticulum node there) or loom:http://HOST:PORT (a MeshFu Loom running elsewhere).")


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _die_with_parent():
    """In the Loom child: be stopped when this driver's process ends, however it ends (Linux)."""
    try:
        import ctypes
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)       # PR_SET_PDEATHSIG
    except Exception:
        pass


class ReticulumDriver(Driver):
    protocol, title, mark = "reticulum", "Reticulum (MeshFu Loom)", "RN"
    capabilities = ("channels", "direct", "acks", "advert", "files", "pages", "propagation", "replies", "reactions", "position")
    node_tools = (("position", "Request position"),)
    max_text = 2000
    actions = (("announce", "Announce this address"),)
    extras = ("files", "file", "forget_file", "send_file", "page_nodes", "page_ask", "propagation", "set_propagation", "sync", "loom_status", "loom_endpoint", "rnx_command", "contact_location", "voice_status", "voice_call", "voice_answer", "voice_hangup", "voice_mute",
              "voicemail_list", "voicemail_delete", "voicemail_audio", "file_audio", "rooms_status", "rooms_servers", "rooms_connect", "rooms_leave", "rooms_move", "rooms_talk", "rooms_mode", "rooms_mute", "rooms_say")
    MAX_FILE = 512 * 1024                        # one file sent or kept through MeshFu (it crosses the pipe to the server in one line)
    INLINE = 600 * 1024                          # most bytes handed back in an answer itself: an answer line over 1 MiB (the driver
                                                 # host's limit) would end this driver; larger ones are handed over as a file (_hand_over)
    HANDOVER_KEEP_S = 600                        # a handed-over file the server did not take away is removed after this long

    # ---- starting ------------------------------------------------------------------------------------------------
    def start(self):
        self.kind, target = parse_conn(self.conn)
        self.proc, self.alias, self.names, self.asked = None, {}, {}, set()
        self.groups = []                    # Loom's groups, oldest first: MeshFu's channels for this radio (each with its "index")
        self.group_map = RN.GroupMap(self.options.get("dir"))
        self.copies, self.copy_lock = {}, threading.Lock()     # a group message's copies (one per member): {first hash: {"states": {hash: state}, "said"}}
        self.chat_rooms, self.room_sent = [], []       # rooms (Relay Chat) joined: channels from RN.ROOM_BASE up
        self.room_lock = threading.Lock()
        self.room_map = RN.RoomMap(self.options.get("dir"))
        self.stopping = False
        if self.kind == "remote":
            self.url, self.token = target, str(self.options.get("token") or "")
            if not self.token:
                raise RadioError("Enter the API token of the Loom at %s. It is in the file api.token in that Loom's data folder, or run: meshfu-loom token" % target)
        else:
            self.dir = self.options.get("dir")
            if not self.dir:
                raise RadioError("No folder was specified for this Reticulum radio.")
            self.link = target
            self._launch()
        self.set_state("connecting")
        # the driver host allows a start 30 s: a Loom of ours still starting (a slow machine, its first run) is left to come
        # up, and the live events below connect to it then; a Loom elsewhere that does not answer is an error
        hello = self._wait_for_api(22)                      # (each try up to 3 s more)
        if hello:
            self._learn_me()
        elif self.kind != "managed" or self.proc is None or self.proc.poll() is not None:
            raise RadioError("MeshFu Loom did not answer%s." % ("" if self.kind == "managed" else " at " + self.url))
        threading.Thread(target=self._events, daemon=True, name="loom-events").start()

    def _launch(self):
        try:
            import meshfu_loom  # noqa: F401  (only to say plainly when it is missing)
        except ImportError:
            raise RadioError("MeshFu Loom is not installed with MeshFu (pip install meshfu-loom, or the reticulum extra).")
        data = os.path.join(self.dir, "loom")
        first = not os.path.isfile(os.path.join(data, "settings.json"))
        os.makedirs(data, mode=0o700, exist_ok=True)
        init = None
        if first:
            init = self._first_settings(data)
        self.token, port = secrets.token_urlsafe(24), _free_port()
        self.url = "http://127.0.0.1:%d" % port
        args = [sys.executable, "-m", "meshfu_loom", "serve", "--data", data, "--host", "127.0.0.1", "--port", str(port)]
        if init is not None:                                     # a private file, not the command line: it may carry the identity key
            path = os.path.join(data, "init.json")
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                json.dump(init, fh)
            args += ["--init-file", path]
        env = dict(os.environ, LOOM_TOKEN=self.token,              # not on the command line, where any user could read it
                   MESHFU_PARENT_PID=str(os.getpid()))            # Loom stops when this process is gone, even mid-restart
        import meshfu_loom as _loom                              # where Loom is: a plugin's own site folder, as a rule
        where = [os.path.dirname(os.path.dirname(os.path.abspath(_loom.__file__)))]
        try:                                                     # and the rest of the plugin's path (parts fetched with Get it, LXST)
            where += [p for p in json.loads(os.environ.get("MESHFU_DRIVER") or "{}").get("paths", []) if p not in where]
        except ValueError:
            pass
        env["PYTHONPATH"] = os.pathsep.join(where + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     env=env, preexec_fn=_die_with_parent)
        self.ready = threading.Event()
        threading.Thread(target=self._read_child, daemon=True, name="loom-out").start()

    def _first_settings(self, data):
        """Starting settings for a new Loom, taking over what the driver before Loom kept for this radio."""
        init = {"name": str(self.options.get("name") or "")[:40]}
        if self.link:
            host, port = self.link
            init.update(public=False, interfaces=[{"name": "Reticulum node", "type": "TCPClientInterface", "target_host": host,
                                                   "target_port": port, "origin": "managed"}])
        else:
            # the public network only when the person enables it (settings, Network): every option that turns something on starts off
            init.update(public=False, interfaces=[{"name": "Local network", "type": "AutoInterface", "origin": "managed"}])
        old_id = os.path.join(self.dir, "identity")
        if os.path.isfile(old_id):                          # Loom takes it over, so the address stays the same
            with open(old_id, "rb") as fh:
                init["identity_key"] = fh.read().hex()
        pn = os.path.join(self.dir, "propagation")
        if os.path.isfile(pn):
            node = open(pn).read().strip()
            if HASH.match(node):
                init["propagation_node"] = node
        old_files = os.path.join(self.dir, "files")
        if os.path.isdir(old_files):
            dest = os.path.join(data, "files")
            os.makedirs(dest, mode=0o700, exist_ok=True)
            for n in os.listdir(old_files):
                if "__" in n:
                    shutil.copy2(os.path.join(old_files, n), os.path.join(dest, n))
        return init

    def _read_child(self):
        for line in self.proc.stdout:
            line = line.rstrip()
            if line.startswith("LOOM READY "):
                try:
                    info = json.loads(line[11:])
                    for n in info.get("notes") or []:
                        self.emit("log", {"level": "info", "text": "Reticulum: " + n})
                except ValueError:
                    pass
                self.ready.set()
            elif line:
                print("loom: " + line[:300], file=sys.stderr)
        if not self.stopping:                                      # Loom ended by itself: the radio is down
            self.set_state("error", "MeshFu Loom stopped (exit code %s)." % self.proc.poll())
            time.sleep(0.2)
            os._exit(3)

    def _wait_for_api(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            try:
                return self._api("GET", "/api/hello", timeout=3)
            except RadioError:
                time.sleep(0.5)
        return None

    def stop(self):
        self.stopping = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.set_state("disconnected")

    # ---- talking to Loom -----------------------------------------------------------------------------------------
    def _api(self, method, path, body=None, timeout=30, raw=False):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                got = r.read()
                return got if raw else json.loads(got or b"null")
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read()).get("detail")
            except Exception:
                detail = None
            raise RadioError(str(detail or "MeshFu Loom answered %s." % e.code)[:300])
        except (urllib.error.URLError, OSError) as e:
            raise RadioError("MeshFu Loom does not answer: %s" % getattr(e, "reason", e))

    def loom_endpoint(self):
        """For MeshFu's server only (not an extra the page can call): where this radio's Loom answers, and its token."""
        return {"url": self.url, "token": self.token}

    def loom_status(self):
        """The node's state in short: address, interfaces up, propagation, changes waiting for a restart."""
        s = self._api("GET", "/api/status")
        me = s.get("me") or {}
        return {"address": me.get("address"), "name": me.get("name"), "version": s.get("version"), "public": s.get("public"),
                "transport": s.get("transport"), "pending_restart": s.get("pending_restart"), "managed": self.kind == "managed",
                "interfaces": [{"name": i.get("name"), "online": i.get("online"), "kind": i.get("kind")} for i in s.get("interfaces") or [] if not i.get("child_of")],
                "propagation_node": (s.get("propagation") or {}).get("node")}

    def _learn_me(self):
        me = self._api("GET", "/api/identity")
        self.me = {"id": me["address"], "name": me.get("name") or self.options.get("name") or ""}

    def _events(self):
        from websockets.sync.client import connect
        ws_url = self.url.replace("http", "ws", 1) + "/api/events"
        while not self.stopping:
            try:
                with connect(ws_url, open_timeout=10, close_timeout=2, max_size=4 * 1024 * 1024) as ws:
                    ws.send(json.dumps({"token": self.token}))
                    self._learn_me()
                    self.set_state("connected")
                    self._rooms_catch_up()
                    for raw in ws:
                        try:
                            m = json.loads(raw)
                            self._event(m.get("ev"), m.get("data"))
                        except Exception as e:
                            self.emit("log", {"level": "warning", "text": "Loom event not read: %s" % e})
            except Exception as e:
                if self.stopping:
                    return
                self.set_state("connecting", "MeshFu Loom: %s" % (str(e)[:120] or "connection lost"))
            time.sleep(2)                                         # Loom restarts in place (interfaces applied): come back

    def _event(self, ev, d):
        if ev == "peer" and d:
            self.names[d["hash"]] = d.get("name") or self.names.get(d["hash"])
            self.emit("packet", {"t": time.time(), "dir": "rx", "src": d["hash"], "dst": "^all", "kind": "advert", "hops": d.get("hops"),
                                 "facts": [{"fact": "node", "node_id": d["hash"], "long_name": d.get("name"), "role": "LXMF peer", "hops": d.get("hops")}]})
        elif ev == "message" and d:
            if d.get("replaces"):
                self.alias[d["hash"]] = self.alias.get(d["replaces"], d["replaces"])
                with self.copy_lock:                 # a copy sent again: the new one stands for the old one
                    copies = self.copies.get(self.alias[d["hash"]])
                    if copies is not None and d["replaces"] in copies["states"]:
                        copies["states"][d["hash"]] = copies["states"].pop(d["replaces"])
            if d.get("dir") == "in":
                self._incoming(d)
            else:
                self._ack(d["hash"], d.get("state"))
        elif ev == "state" and d:
            self._ack(d["hash"], d.get("state"))
        elif ev == "pages.answer" and d:
            out = {"ask": d.get("ask"), "node": d.get("node"), "path": d.get("path"), "ok": d.get("ok")}
            if d.get("text") is not None:
                out["text"] = d["text"]
            if d.get("file"):
                out["file"] = d["file"]
            if d.get("error"):
                out["error"] = d["error"]
            self.emit("page", out)
        elif ev == "pages.node":
            self.emit("page_nodes", None)
        elif ev == "voice.voicemail" and d:
            self.emit("voicemail", d)                       # a new message
        elif ev == "voice.room" and d:
            self.emit("room", d)                            # a voice room: who joined, who talks, text
        elif ev == "voice.state" and d:
            self.emit("voice", d)                           # ringing, calling, in call, idle: the page shows it
        elif ev == "group":
            self._load_groups()
            self.emit("channels", None)
        elif ev == "rooms.line" and d:
            self._room_line(d)
        elif ev == "rooms.hub":
            self._rooms_changed()
        elif ev == "position" and d and d.get("lat") is not None:
            # a Sideband-format location from a peer: on MeshFu's map like any node's position
            fact = {"fact": "position", "node_id": d["address"], "lat": d["lat"], "lon": d["lon"], "alt": d.get("alt"),
                    "precision": 32, "source": "telemetry"}
            node = {"fact": "node", "node_id": d["address"], "long_name": d.get("name") or self.names.get(d["address"])}
            facts = [node, fact]
            if isinstance(d.get("battery"), (int, float)) and not isinstance(d["battery"], bool):
                # as the Meshtastic driver gives telemetry: on the node, and as a reading (the store knows no "telemetry" fact,
                # and an unknown one drops the whole packet, node and position too)
                node["battery"] = d["battery"]
                facts.append({"fact": "metric", "node_id": d["address"], "values": {"battery": d["battery"]}})
            self.emit("packet", {"t": time.time(), "dir": "rx", "src": d["address"], "dst": self.me.get("id"), "kind": "position", "facts": facts})
            if d["address"] in self.asked:
                self.asked.discard(d["address"])
                self.emit("tool", {"tool": "position", "node_id": d["address"], "t": time.time(), "ok": True, "text": "position received"})

    def _incoming(self, d):
        peer = d["peer"]
        channel = self._group_index(d.get("grp")) if d.get("grp") else None
        files = [f for f in d.get("files") or []]
        if d.get("reaction_to") and not d.get("content"):
            text, reply_to, emoji = d.get("reaction") or "", d["reaction_to"], True
        else:
            text = ((d.get("title") + ": ") if d.get("title") else "") + (d.get("content") or "")
            if files:
                text = (text + "\n" if text else "") + "\n".join("\U0001f4ce %s (%s)" % (f["name"], _size(f["size"])) for f in files)
                self.emit("files", {"peer": peer, "files": files})
            reply_to, emoji = d.get("reply_to"), False
        msg = {"fact": "message", "direction": "rx", "peer": peer, "from_id": peer, "from_name": self.names.get(peer), "text": text,
               "reply_to": reply_to, "emoji": emoji}
        if d.get("grp") and channel is None:
            # for a group this node does not have (left, or not kept by Loom): not a direct message, where a reply would go
            # to that person alone; logged with no chat
            self.emit("log", {"level": "info", "text": "Reticulum: a message from %s for a group this node does not have was not shown." % (self.names.get(peer) or peer[:8])})
            self.emit("packet", {"t": time.time(), "dir": "rx", "src": peer, "dst": "^all", "channel": None, "kind": "text", "packet_id": d["hash"],
                                 "facts": [{"fact": "node", "node_id": peer}]})
            return
        if channel is not None:                                  # a group message: on the group's channel, not a direct one
            msg.update(peer=None, channel=channel)
        self.emit("packet", {"t": time.time(), "dir": "rx", "src": peer, "dst": self.me.get("id") if channel is None else "^all",
                             "channel": channel, "kind": "text", "packet_id": d["hash"], "facts": [{"fact": "node", "node_id": peer}, msg]})

    def _ack(self, h, state):
        ack = STATE_ACK.get(state)
        if not ack:
            return
        pid = self.alias.get(h, h)
        with self.copy_lock:
            copies = self.copies.get(pid)
            if copies is not None:                   # a group message: delivered when any member has it, failed only when all copies failed
                copies["states"][h] = state
                states = list(copies["states"].values())
                best = next((s for s in ("delivered", "stored") if s in states), None)
                if best:
                    ack = STATE_ACK[best]
                elif all(s in ("failed", "rejected", "cancelled") for s in states):
                    ack = STATE_ACK[states[0]]
                else:
                    return                           # some copies still on their way: nothing to say yet
                if copies["said"] == ack:
                    return
                copies["said"] = ack
        self.emit("packet", {"t": time.time(), "dir": "rx", "kind": "ack", "facts": [{"fact": "ack", "packet_id": pid, "ack": ack}]})

    # ---- rooms (Relay Chat, through Loom's Rooms plugin), as MeshFu's channels: open to anyone on the hub, so never bridged
    def _load_rooms(self):
        try:
            st = self._api("GET", "/api/plugins/rooms/status")
        except RadioError:                                       # the Rooms plugin is off in this Loom: no rooms
            self.chat_rooms = []
            return self.chat_rooms
        out = []
        for c in st.get("connections") or []:
            for room in c.get("rooms") or []:
                key = "%s/%s" % (c["hub"], room)
                e, new = self.room_map.entry(key)
                out.append({"key": key, "hub": c["hub"], "room": room, "hub_name": c.get("name"), "status": c.get("status"),
                            "index": e["index"], "new": new})
        self.chat_rooms = sorted(out, key=lambda r: r["index"])
        return self.chat_rooms

    def _room_at(self, index):
        r = next((r for r in self.chat_rooms if r["index"] == int(index)), None) or \
            next((r for r in self._load_rooms() if r["index"] == int(index)), None)
        if not r:
            raise RadioError("No room on that channel. Rooms are joined on the node page (Rooms).")
        return r

    def _rooms_changed(self):
        before = [r["key"] for r in self.chat_rooms]
        rooms = self._load_rooms()
        if [r["key"] for r in rooms] != before:
            self.emit("channels", None)
            for r in rooms:
                if r["key"] not in before:
                    self._room_catch_up(r)

    def _rooms_catch_up(self):
        """On (re)connecting: the lines said in each room while MeshFu was not listening, from Loom's history."""
        try:
            for r in self._load_rooms():
                self._room_catch_up(r)
        except Exception as e:
            self.emit("log", {"level": "warning", "text": "rooms not caught up: %s" % e})

    def _room_catch_up(self, r):
        e = self.room_map.get(r["key"]) or {"last": 0}
        q = urllib.parse.urlencode({"hub": r["hub"], "room": r["room"], "after": e["last"], "limit": RN.CATCH_UP if not e["last"] else 500})
        try:
            lines = self._api("GET", "/api/plugins/rooms/lines?" + q).get("lines") or []
        except RadioError:
            return
        for line in lines:
            self._room_line(line)

    def _room_line(self, d):
        key = "%s/%s" % (d.get("hub"), d.get("room"))
        if d.get("kind") not in ("msg", "notice", "action") or not d.get("room"):
            return                                               # joins, leaves and errors are not messages
        if not self.room_map.get(key):
            self._rooms_changed()                                # a line in a room just joined
            if not self.room_map.get(key):
                return
        if not self.room_map.passed_on(key, d.get("id") or 0):
            return
        index, text = self.room_map.get(key)["index"], str(d.get("text") or "")
        if d.get("kind") == "action":
            text = "* %s %s" % (d.get("nick") or "someone", text)
        if d.get("mine"):
            with self.room_lock:
                now = time.time()
                self.room_sent = [s for s in self.room_sent if now - s["t"] < 600]
                sent = next((s for s in self.room_sent if s["index"] == index and s["text"] == d.get("text") and not s["echoed"]), None)
                if sent:                                         # ours, sent from MeshFu: the hub passed it on
                    sent["echoed"] = True
                    returned = sent["returned"]
                    if returned:
                        self.room_sent.remove(sent)
            if sent:
                if returned:                                     # otherwise the send itself comes back marked delivered
                    ack = {"t": time.time(), "dir": "rx", "kind": "ack", "facts": [{"fact": "ack", "packet_id": sent["pid"], "ack": "delivered"}]}
                    # a moment later: the send's answer may still be on its way to MeshFu, which keeps the message then
                    threading.Timer(2.0, lambda: self.emit("packet", ack)).start()
                return
            msg = {"fact": "message", "direction": "tx", "channel": index, "peer": None, "from_id": self.me.get("id"),
                   "from_name": self.me.get("name"), "text": text, "ack": "delivered"}
            src = self.me.get("id")
        else:
            src = RN.lxmf_address(d["src"]) if re.fullmatch(r"[0-9a-f]{32}", str(d.get("src") or "")) else None
            msg = {"fact": "message", "direction": "rx", "channel": index, "peer": None, "from_id": src,
                   "from_name": d.get("nick") or (("Hub " + d["src"][:8]) if d.get("kind") == "notice" and d.get("src") else None), "text": text}
        self.emit("packet", {"t": d.get("t") or time.time(), "dir": msg["direction"], "src": src, "dst": "^all", "channel": index, "kind": "text",
                             "packet_id": "rrc-%s-%d" % (str(d.get("hub"))[:8], int(d.get("id") or 0)), "facts": [msg]})

    def _send_room(self, index, text):
        r = self._room_at(index)
        if len(text.encode()) > RN.ROOM_LINE:
            raise RadioError("A line in a room can be up to %d bytes." % RN.ROOM_LINE)
        pid = "rrc-out-" + secrets.token_hex(6)
        pending = {"index": index, "text": text, "pid": pid, "t": time.time(), "echoed": False, "returned": False}
        with self.room_lock:
            self.room_sent.append(pending)                       # before sending: the hub's copy back can come at once
        try:
            self._api("POST", "/api/plugins/rooms/say", {"hub": r["hub"], "room": r["room"], "text": text})
        except RadioError:
            with self.room_lock:
                if pending in self.room_sent:
                    self.room_sent.remove(pending)
            raise
        out = {"packet_id": pid, "from_id": self.me.get("id"), "from_name": self.me.get("name")}
        with self.room_lock:
            pending["returned"] = True
            if pending["echoed"]:                                # the hub's copy came back before MeshFu kept the message
                self.room_sent.remove(pending)
                out["ack"] = "delivered"
        return out

    # ---- sending -------------------------------------------------------------------------------------------------
    # ---- groups, as MeshFu's channels: private (each copy is encrypted to one member), so they can be bridged
    def _load_groups(self):
        try:
            groups = sorted(self._api("GET", "/api/groups")["groups"], key=lambda g: g.get("created_t") or 0)
        except RadioError:
            return self.groups
        # numbers that stay: deleting a group must not move the later groups (and their history) to other channels
        at = self.group_map.number([g["id"] for g in groups])
        self.groups = [dict(g, index=at[g["id"]]) for g in groups if g["id"] in at]
        return self.groups

    def _group_index(self, gid):
        for g in self.groups if any(g["id"] == gid for g in self.groups) else self._load_groups():
            if g["id"] == gid:
                return g["index"]
        return None

    def _group_at(self, index):
        return next((g for g in self._load_groups() if index is not None and g["index"] == int(index)), None)

    def channels(self):
        groups = [{"index": g["index"], "used": True, "name": g["name"][:31], "title": "Group of %d" % len(g["members"]), "primary": False,
                   "private": True, "key_b64": "", "fp": fingerprint(bytes.fromhex(g["id"])), "precision": g.get("loc_share") or 0}
                  for g in self._load_groups()]
        rooms = [{"index": r["index"], "used": True, "name": ("#" + r["room"])[:31], "title": "Room on %s" % (r["hub_name"] or r["hub"][:8]),
                  "primary": False, "private": False, "key_b64": "", "fp": fingerprint(("rrc:" + r["key"]).encode()), "precision": 0, "room": True}
                 for r in self._load_rooms()]
        return groups + rooms

    def set_channel(self, index, name, key_b64, precision=None):
        """Only a group's location setting can be changed here (as a Meshtastic channel's precision); groups
        themselves are made on the node page, with their members."""
        if int(index) >= RN.ROOM_BASE:
            raise RadioError("Rooms are joined and left on the node page (Rooms). Leave one here by clearing its channel.")
        g = self._group_at(index)
        if precision is None or not g or name != g["name"][:31]:
            raise RadioError("Reticulum groups are created on the node page (Messages, New group), with their members.")
        self._api("PUT", "/api/groups/" + g["id"], {"location": int(precision) if int(precision) in (10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 32) else 0})
        return self.channels()

    def clear_channel(self, index):
        if int(index) >= RN.ROOM_BASE:                       # a room: leave it (its messages stay in MeshFu)
            r = self._room_at(index)
            self._api("POST", "/api/plugins/rooms/part", {"hub": r["hub"], "room": r["room"]})
            self._load_rooms()
            return self.channels()
        g = self._group_at(index)
        if not g:
            raise RadioError("No group in that slot.")
        self._api("DELETE", "/api/groups/" + g["id"])
        return self.channels()

    def _send_group(self, index, text, reply_to=None):
        g = self._group_at(index)
        if not g:
            raise RadioError("No Reticulum group in that slot. Send to a single peer, or create a group on the node page.")
        r = self._api("POST", "/api/groups/%s/messages" % g["id"], {"text": text, "reply_to": reply_to or None})
        hashes = [m["hash"] for m in r["messages"]]
        if not hashes:
            raise RadioError("Nobody in that group can be reached (all blocked).")
        for h in hashes[1:]:
            self.alias[h] = hashes[0]                # every copy's state lands on the one message MeshFu keeps...
        if len(hashes) > 1:
            with self.copy_lock:                     # ...worked out from all copies together (see _ack)
                self.copies[hashes[0]] = {"states": {h: None for h in hashes}, "said": None}
                while len(self.copies) > 300:
                    self.copies.pop(next(iter(self.copies)))
        return {"packet_id": hashes[0], "from_id": self.me.get("id"), "from_name": self.me.get("name")}

    def _send(self, body):
        if not body.get("peer"):
            raise RadioError("Choose a peer, or a group.")
        if not HASH.match(str(body["peer"])):
            raise RadioError("Invalid Reticulum address.")
        m = self._api("POST", "/api/messages", body)
        out = {"packet_id": m["hash"], "from_id": self.me.get("id"), "from_name": self.me.get("name"), "_files": m.get("files") or []}
        if m.get("state") == "waiting":
            out["ack"] = "waiting: sent when the peer is heard"
        return out

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        if not text or len(text.encode()) > self.max_text:
            raise RadioError("A message must be 1 to %d bytes." % self.max_text)
        if not peer:
            if emoji:
                raise RadioError("Reactions go to a single peer.")
            if channel is not None and int(channel) >= RN.ROOM_BASE:
                return self._send_room(int(channel), text)
            return self._send_group(channel, text, reply_to)
        if emoji and reply_to:
            sent = self._send({"peer": peer, "reaction": {"to": reply_to, "emoji": text[:16]}})
        else:
            sent = self._send({"peer": peer, "text": text, "reply_to": reply_to or None})
        sent.pop("_files", None)
        return sent

    def send_file(self, peer, name, data_b64, text=""):
        try:
            data = base64.b64decode(data_b64 or "", validate=True)
        except ValueError:
            raise RadioError("The file was not received completely.")
        if not data:
            raise RadioError("The file is empty.")
        if len(data) > self.MAX_FILE:
            raise RadioError("A file can be up to %s." % _size(self.MAX_FILE))
        sent = self._send({"peer": peer, "text": str(text or "")[:self.max_text], "files": [{"name": name, "data_b64": data_b64}], "force": True})
        kept = (sent.pop("_files") or [{"name": name}])[0]["name"]                # the name as Loom keeps and sends it
        return dict(sent, text=((text + "\n") if text else "") + "\U0001f4ce %s (%s)" % (kept, _size(len(data))))

    # ---- files -----------------------------------------------------------------------------------------------------
    def files(self):
        return [f for f in self._api("GET", "/api/files")["files"] if not f["id"].startswith("o")]     # received, not copies of ones sent

    def _file_bytes(self, file_id):
        raw = self._api("GET", "/api/files/" + urllib.parse.quote(str(file_id)), raw=True)
        name = next((f["name"] for f in self._api("GET", "/api/files")["files"] if f["id"] == file_id), "file")
        if len(raw) > self.MAX_FILE * 4:
            raise RadioError("That file is too large to pass through MeshFu. Open it on the node's own page.")
        return name, raw

    def _hand_over(self, data, **meta):
        """Bytes for the server: in the answer (data_b64) when small, otherwise as a private file in this radio's own folder
        ({"path", "size"}), which the server reads and removes. Never one answer line over the host's limit."""
        if len(data) <= self.INLINE:
            return dict(meta, data_b64=base64.b64encode(data).decode())
        folder = self.options.get("dir")
        if not folder:
            raise RadioError("That is too large to pass through MeshFu. Open it on the node's own page.")
        out = os.path.join(folder, "handover")
        os.makedirs(out, mode=0o700, exist_ok=True)
        now = time.time()
        for n in os.listdir(out):                                # left over from earlier (the server did not take them)
            try:
                if now - os.path.getmtime(os.path.join(out, n)) > self.HANDOVER_KEEP_S:
                    os.remove(os.path.join(out, n))
            except OSError:
                pass
        path = os.path.join(out, secrets.token_hex(12))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        return dict(meta, path=path, size=len(data))

    def file(self, file_id):
        name, raw = self._file_bytes(file_id)
        return self._hand_over(raw, name=name)

    def forget_file(self, file_id):
        self._api("DELETE", "/api/files/" + urllib.parse.quote(str(file_id)))
        return True

    def file_audio(self, file_id=None, packet_id=None, index=0):
        """A voice note received, as sound the browser plays: {"type", "data_b64", "name", "guessed"}. The note is named by
        its file id, or by the message it came with (its packet id) and its place among that message's files."""
        if packet_id:
            if not re.fullmatch(r"[0-9a-f]{16,64}", str(packet_id)):
                raise RadioError("Not a Reticulum message.")
            file_id = "%s-%d" % (str(packet_id)[:16], int(index))
        name, raw = self._file_bytes(str(file_id or ""))
        kind = RN.note_kind(name)
        if not kind:
            raise RadioError("That file is not a voice note.")
        if kind[0] == "ogg":
            return self._hand_over(raw, type="audio/ogg", name=name, guessed=False)
        try:
            wav = RN.codec2_wav(raw, kind[1])
        except ValueError:
            raise RadioError("This voice note uses Codec2 at %s, which cannot be played here. Download it instead." % kind[1])
        except ImportError:
            raise RadioError("Codec2 is not installed with MeshFu, so voice notes can only be downloaded.")
        return self._hand_over(wav, type="audio/wav", name=name.rsplit(".", 1)[0] + ".wav", guessed=kind[2])

    # ---- pages (Loom's pages plugin) -------------------------------------------------------------------------------
    def page_nodes(self):
        try:
            return [{"id": n["hash"], "name": n["name"], "t": n["t"], "hops": n.get("hops")} for n in self._api("GET", "/api/plugins/pages/nodes")]
        except RadioError:
            return []

    def page_ask(self, node, path="/page/index.mu", fields=None):
        """Ask for a page; fields: what a link sends along (field_<name> and var_<name>), as Nomad Network does."""
        f = {str(k)[:40]: str(v)[:500] for k, v in (fields or {}).items() if str(k).startswith(("field_", "var_"))} if isinstance(fields, dict) else {}
        return self._api("POST", "/api/plugins/pages/ask", {"node": node, "path": path or "/page/index.mu", **({"fields": f} if f else {})})

    # ---- propagation -------------------------------------------------------------------------------------------------
    def propagation(self):
        p = self._api("GET", "/api/propagation")
        return {"node": p.get("node"), "heard": [{"id": n["hash"], "name": n.get("name") or n["hash"][:8], "t": n["last_t"], "hops": n.get("hops")}
                                                 for n in p.get("heard") or []],
                "progress": p.get("progress") or 0, "last": p.get("last_result")}

    def set_propagation(self, node=None):
        self._api("PUT", "/api/propagation", {"node": node or ""})
        return self.propagation()

    def sync(self):
        self._api("POST", "/api/propagation/sync")
        return "Sync requested. Waiting messages will arrive from the propagation node."

    # ---- the node's own settings: everything Loom lets its owner set, by section, plus each interface ------------
    PRECISION_WORDS = {32: "Exact", 19: "About 45 m", 18: "About 90 m", 17: "About 180 m", 16: "About 360 m", 15: "About 730 m",
                       14: "About 1.5 km", 13: "About 3 km", 12: "About 6 km", 11: "About 12 km", 10: "About 23 km"}
    START_KEYS = ("transport", "public", "loglevel", "allow_pipe_interface")      # take effect when Loom restarts

    @staticmethod
    def _field(key, section, label, f, value):
        """One of Loom's interface fields in MeshFu's settings form."""
        kind = f.get("kind")
        out = {"key": key, "section": section, "label": label, "value": value, "hint": f.get("help") or ""}
        if kind == "bool":
            out.update(kind="bool", value=bool(value if value is not None else f.get("default")))
        elif kind == "choice":
            ch = f.get("choices") or ()
            ch = list(ch.items()) if isinstance(ch, dict) else ch
            pairs = [[c[0], c[1]["title"] if isinstance(c[1], dict) else str(c[1])] if isinstance(c, (list, tuple)) else [c, str(c).replace("_", " ")] for c in ch]
            out.update(kind="choice", choices=pairs, strings=any(isinstance(c[0], str) for c in pairs))
            if value is None:
                out["value"] = f.get("default")
        elif kind in ("int", "float", "port"):
            lo, hi = (1, 65535) if kind == "port" else (f.get("min", 0), f.get("max", 10 ** 10))
            out.update(kind="number", min=lo if lo is not None else 0, max=hi if hi is not None else 10 ** 10, step=0.1 if kind == "float" else 1)
            if value is None:
                out["value"] = f.get("default")
        elif kind == "secret":
            out.update(kind="text", secret=True, value="", max=200)
        elif kind == "list":
            out.update(kind="text", value=", ".join(map(str, value or [])), max=500, list=True)
            out["hint"] = ((out["hint"] or "") + " Separate with commas.").strip()
        else:
            out.update(kind="text", value="" if value is None else str(value), max=200)
        return out

    def settings(self):
        st = self._api("GET", "/api/settings")
        loc = self._api("GET", "/api/location")
        pr = self._api("GET", "/api/propagation")
        stamps = self._api("GET", "/api/stamps")
        types = self._api("GET", "/api/interfaces/types").get("types") or {}
        restart = " Saving restarts the node."
        out = [
            {"key": "name", "section": "Identity", "label": "Display name", "kind": "text", "value": st.get("name") or "", "max": 40,
             "hint": "Sent with this node's announces."},
            {"key": "announce_every_min", "section": "Network", "label": "Announce every (minutes)", "kind": "number", "value": st.get("announce_every_min"), "min": 0, "max": 1440,
             "hint": "0 means only when you announce by hand. Announces help others find this node but use airtime on LoRa."},
            {"key": "transport", "section": "Network", "label": "Route traffic for other nodes (transport)", "kind": "bool", "value": bool(st.get("transport")), "hint": "Leave off for most nodes." + restart},
            {"key": "public", "section": "Network", "label": "Join the public Reticulum network", "kind": "bool", "value": bool(st.get("public")),
             "hint": "Connects to community hubs on the internet, so anyone on the public network can reach this node." + restart},
            {"key": "propagation_node", "section": "Propagation", "label": "Propagation node (address)", "kind": "text", "value": st.get("propagation_node") or "", "max": 32,
             "hint": "Holds messages for this node while it is offline. Leave blank for none." + (" In use now: %s." % pr["node"] if pr.get("node") else "")},
            {"key": "propagation_auto", "section": "Propagation", "label": "Use the nearest one if none is set", "kind": "bool", "value": bool(pr.get("auto"))},
            {"key": "propagation_fallback", "section": "Propagation", "label": "Send messages through it when the recipient is unreachable", "kind": "bool", "value": bool(pr.get("fallback"))},
            {"key": "sync_every_min", "section": "Propagation", "label": "Check for waiting messages every (minutes)", "kind": "number", "value": pr.get("sync_every_min"), "min": 0, "max": 1440,
             "hint": "0 means only when you check by hand."},
            {"key": "stamp_cost", "section": "Messages", "label": "Proof of work for unknown senders (stamp cost)", "kind": "choice", "value": int(stamps.get("cost") or 0),
             "choices": [[c, "Off" if c == 0 else str(c)] for c in stamps.get("choices") or (0, 8, 12, 16, 20)], "hint": stamps.get("explain") or ""},
            {"key": "share_location", "section": "Location", "label": "Share this node's location", "kind": "bool", "value": bool(loc.get("share")),
             "hint": "Off by default. While off, this node never shares its location."},
            {"key": "location_precision", "section": "Location", "label": "Default precision", "kind": "choice", "value": loc.get("precision"),
             "choices": [[p["bits"], self.PRECISION_WORDS.get(p["bits"], "%s m" % p["meters"])] for p in loc.get("precisions") or []]},
            {"key": "telemetry_answer", "section": "Location", "label": "Answer location requests from", "kind": "choice", "value": loc.get("answer"), "strings": True,
             "choices": [[a, {"nobody": "Nobody", "favorites": "Favorites only", "anyone": "Anyone"}.get(a, a)] for a in loc.get("answer_choices") or ()]},
            {"key": "telemetry_with_messages", "section": "Location", "label": "Attach location to every message", "kind": "bool", "value": bool(loc.get("with_messages"))},
            {"key": "loglevel", "section": "Advanced", "label": "Log detail (0 to 7)", "kind": "number", "value": st.get("loglevel"), "min": 0, "max": 7, "hint": restart.strip()},
            {"key": "allow_pipe_interface", "section": "Advanced", "label": "Allow Pipe interfaces (they run a program)", "kind": "bool", "value": bool(st.get("allow_pipe_interface")),
             "hint": "Leave off unless you need one." + restart},
        ]
        for i in st.get("interfaces") or []:
            t = types.get(i.get("type")) or {}
            sec = "Interface: %s" % i.get("name")
            out.append({"key": "if.%s.type" % i["name"], "section": sec, "label": "Kind", "kind": "text", "value": t.get("title") or i.get("type"),
                        "off": "Add or remove interfaces in Loom; change their settings here."})
            for f in t.get("fields") or []:
                if f.get("loom_only") and f["key"] != "region":
                    continue
                fl = self._field("if.%s.%s" % (i["name"], f["key"]), sec, f["label"], f, i.get(f["key"]))
                if f.get("kind") == "secret":
                    fl["kept"] = bool(i.get(f["key"] + "_set"))
                fl["hint"] = ((fl.get("hint") or "") + restart).strip()
                out.append(fl)
        return out

    # RNode community settings by band (not an official Reticulum list): US as Reticulum users commonly run it on
    # 915 MHz; Europe 868 MHz as in Reticulum's own example configuration
    REGION_DEFAULTS = (
        ("us", "United States, Canada (915 MHz)", {"region": "us", "frequency": 915_000_000, "bandwidth": 125000, "spreadingfactor": 8, "codingrate": 5, "txpower": 14},
         "915.000 MHz, 125 kHz, SF8, CR5, 14 dBm"),
        ("eu868", "Europe 868 MHz", {"region": "eu868", "frequency": 867_200_000, "bandwidth": 125000, "spreadingfactor": 8, "codingrate": 5, "txpower": 7},
         "867.200 MHz, 125 kHz, SF8, CR5, 7 dBm. Europe also limits how long a radio may transmit: set the airtime limits."),
    )

    def regions(self):
        """RNode community settings for each LoRa (RNode) interface of this node's Loom."""
        st = self._api("GET", "/api/settings")
        lora = [i["name"] for i in st.get("interfaces") or [] if i.get("type") == "RNodeInterface"]
        if not lora:
            return []
        return [{"id": rid, "name": name, "note": note, "source": "RNode community settings, not an official Reticulum list.",
                 "values": {"if.%s.%s" % (n, k): v for n in lora for k, v in vals.items()}}
                for rid, name, vals, note in self.REGION_DEFAULTS]

    def set_settings(self, values):
        now = {f["key"]: f for f in self.settings()}
        want = {}
        for k, v in values.items():
            f = now.get(k)
            if f is None:
                raise RadioError("Unknown setting: %s" % k)
            if f.get("off"):
                raise RadioError("%s cannot be changed here." % f["label"])
            if f["kind"] == "bool":
                v = bool(v)
            elif f["kind"] == "number":
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    raise RadioError("%s must be a number." % f["label"])
                if not f["min"] <= v <= f["max"]:
                    raise RadioError("%s must be %s to %s." % (f["label"], f["min"], f["max"]))
                v = int(v) if v == int(v) else v
            elif f["kind"] == "choice":
                ok = [c[0] for c in f["choices"]]
                if v not in ok:
                    try:
                        v = type(ok[0])(v) if ok else v
                    except (TypeError, ValueError):
                        pass
                if v not in ok:
                    raise RadioError("%s: choose one of the choices." % f["label"])
            else:
                v = str(v or "").strip()
                if f.get("secret") and not v:
                    continue
                if f.get("list"):
                    if len(v) > f.get("max", 200):
                        raise RadioError("%s is too long." % f["label"])
                    if v != f["value"]:
                        want[k] = [x.strip() for x in v.split(",") if x.strip()]
                    continue
                if len(v) > f.get("max", 200):
                    raise RadioError("%s is too long." % f["label"])
            if v != f["value"] or f.get("secret"):
                want[k] = v
        if not want:
            return []
        done, restart = [], False
        if "name" in want:
            self._api("PUT", "/api/settings", {"name": want["name"]})
            done.append("name")
        plain = {k: want[k] for k in ("announce_every_min", "transport", "public", "loglevel", "allow_pipe_interface") if k in want}
        if plain:
            self._api("PUT", "/api/settings", plain)
            done.append("network settings")
            restart = restart or any(k in self.START_KEYS for k in plain)
        prop = {"propagation_node": "node", "propagation_auto": "auto", "propagation_fallback": "fallback", "sync_every_min": "sync_every_min"}
        if any(k in want for k in prop):
            if want.get("propagation_node") and not HASH.match(want["propagation_node"]):
                raise RadioError("A propagation node's address is 32 hexadecimal characters.")
            self._api("PUT", "/api/propagation", {b: want[a] for a, b in prop.items() if a in want})
            done.append("propagation")
        if "stamp_cost" in want:
            self._api("PUT", "/api/stamps", {"cost": want["stamp_cost"]})
            done.append("stamp cost")
        locs = {"share_location": "share", "location_precision": "precision", "telemetry_answer": "answer", "telemetry_with_messages": "with_messages"}
        if any(k in want for k in locs):
            self._api("PUT", "/api/location", {b: want[a] for a, b in locs.items() if a in want})
            done.append("location sharing")
        by_if = {}
        for k, v in want.items():
            if k.startswith("if."):
                name, field = k[3:].rsplit(".", 1)
                by_if.setdefault(name, {})[field] = v
        if by_if:
            current = {i["name"]: i for i in self._api("GET", "/api/interfaces").get("interfaces") or []}
            for name, ch in by_if.items():
                body = {k: v for k, v in (current.get(name) or {}).items() if k not in ("live", "passphrase", "passphrase_set")}
                body.update(ch)
                self._api("PUT", "/api/interfaces/" + urllib.parse.quote(name, safe=""), body)
                done.append("interface " + name)
            restart = True
        if restart:
            self._api("POST", "/api/restart")
            done.append("restart of the node")
        return done

    def action(self, name):
        if name != "announce":
            raise RadioError("Unknown action.")
        self._api("POST", "/api/announce")
        return "announced"

    # ---- position, people, contact cards (MeshFu's own buttons, done by Loom)
    def set_position(self, lat, lon, alt=None):
        """MeshFu's location service gives this server's position; Loom shares it in Sideband's format."""
        loc = {"lat": float(lat), "lon": float(lon)}
        if alt is not None:
            loc["alt"] = float(alt)
        self._api("PUT", "/api/location", {"location": loc})
        self.emit("packet", {"nolog": True, "t": time.time(), "facts": [
            {"fact": "position", "node_id": self.me.get("id"), "lat": loc["lat"], "lon": loc["lon"], "alt": alt, "precision": 32, "source": "station"}]})
        return True

    def node_tool(self, name, node_id):
        if name != "position":
            raise RadioError("Reticulum peers can be asked for their position only.")
        if not HASH.match(str(node_id)):
            raise RadioError("Invalid Reticulum address.")
        self._api("POST", "/api/telemetry/request", {"peer": node_id})
        self.asked.add(node_id)
        return {"asked": True, "text": "Position requested. Sideband answers only people it allows to see its location."}

    def import_contact(self, text):
        row = self._api("POST", "/api/peers", {"uri": text})
        return "contact added" + (" (%s)" % row["name"] if row.get("name") else "")

    def export_card(self):
        return self._api("GET", "/api/identity/card")["uri"]

    def forget_node(self, node_id):
        if not HASH.match(str(node_id)):
            return False
        self._api("DELETE", "/api/peers/" + node_id)
        return True

    # ---- voice (Loom's Voice plugin, LXST; the sound itself goes through MeshFu's /api/radios/<id>/voice/audio)
    def _voice(self, method, path, body=None):
        try:
            return self._api(method, "/api/plugins/voice/" + path, body, timeout=30)
        except RadioError as e:
            if "Not Found" in str(e) or "404" in str(e):
                raise RadioError("Calls require Loom's Voice plugin. Enable it in Loom, under Plugins.")
            raise

    def voice_status(self):
        try:
            return self._voice("GET", "status")
        except RadioError:
            return None                                     # no Voice plugin: no calls on this radio

    def voice_call(self, node_id):
        if not HASH.match(str(node_id)):
            raise RadioError("Invalid Reticulum address.")
        return self._voice("POST", "call", {"peer": node_id})

    def voice_answer(self):
        return self._voice("POST", "answer")

    def voice_hangup(self):
        return self._voice("POST", "hangup")

    def voice_mute(self, muted=True):
        return self._voice("POST", "mute", {"muted": bool(muted)})

    def voicemail_list(self):
        try:
            return self._voice("GET", "voicemail")
        except RadioError as e:
            return {"messages": [], "why": str(e)}

    def voicemail_delete(self, mid):
        if not re.match(r"^[0-9]{10,13}-[0-9a-f]{8}$", str(mid)):
            raise RadioError("Message not found.")
        return self._voice("DELETE", "voicemail/" + mid)

    def voicemail_audio(self, mid):
        """For MeshFu's server only: the message's WAV, base64; a long one as {"path", "size"} (see _hand_over)."""
        if not re.match(r"^[0-9]{10,13}-[0-9a-f]{8}$", str(mid)):
            raise RadioError("Message not found.")
        out = self._hand_over(self._api("GET", "/api/plugins/voice/voicemail/%s/audio" % mid, raw=True))
        return out["data_b64"] if "data_b64" in out else out

    # voice rooms (Partyline servers, through the Voice plugin; the sound uses the same relay as calls)
    def rooms_status(self):
        try:
            return self._voice("GET", "rooms/status")
        except RadioError as e:
            return {"available": False, "why": str(e)}

    def rooms_servers(self):
        return self._voice("GET", "rooms/servers")["servers"]

    def rooms_connect(self, server, room=None, password=None, mode=None):
        return self._voice("POST", "rooms/connect", {"server": server, "room": room, "password": password, "mode": mode})

    def rooms_leave(self):
        return self._voice("POST", "rooms/leave")

    def rooms_move(self, room, password=None):
        return self._voice("POST", "rooms/move", {"room": room, "password": password})

    def rooms_talk(self, down):
        return self._voice("POST", "rooms/talk", {"down": bool(down)})

    def rooms_mode(self, mode):
        return self._voice("PUT", "rooms/mode", {"mode": mode})

    def rooms_mute(self, muted=True):
        return self._voice("POST", "rooms/mute", {"muted": bool(muted)})

    def rooms_say(self, text):
        return self._voice("POST", "rooms/say", {"text": text})

    def contact_location(self, node_id, bits="read"):
        """What this node's location looks like to one person: None (the node's default), 0 (never) or Meshtastic's
        precision bits. Without bits: the current setting, and whether sharing is switched on at all."""
        if not HASH.match(str(node_id)):
            raise RadioError("Invalid Reticulum address.")
        if bits != "read":
            self._api("PUT", "/api/peers/" + node_id, {"location": None if bits is None else int(bits)})
        peers = self._api("GET", "/api/peers?q=" + node_id) or {}
        rows = peers.get("peers", peers) if isinstance(peers, dict) else peers
        row = next((p for p in rows if p.get("hash") == node_id), None)
        loc = self._api("GET", "/api/location")
        return {"setting": row.get("loc_share") if row else None, "known": bool(row), "share": loc.get("share"), "default": loc.get("precision")}

    def rnx_command(self, node_id, command, timeout=30):
        """Run a command on another Reticulum node (rnx), through Loom's Remote administration plugin."""
        command = str(command or "").strip()
        if not HASH.match(str(node_id)):
            raise RadioError("Invalid Reticulum address.")
        if not command or len(command) > 1000:
            raise RadioError("A command must be 1 to 1000 characters.")
        timeout = max(1, min(int(timeout or 30), 300))
        try:
            r = self._api("POST", "/api/plugins/remote_admin/run", {"dest": node_id, "command": command, "timeout": timeout}, timeout=timeout + 120)
        except RadioError as e:
            if "Not Found" in str(e) or "404" in str(e):
                raise RadioError("Enable the Remote administration plugin on this radio's Loom page first.")
            raise
        return r


def _size(n):
    return "%d bytes" % n if n < 1024 else "%.0f KB" % (n / 1024) if n < 1024 * 1024 else "%.1f MB" % (n / 1024 / 1024)
