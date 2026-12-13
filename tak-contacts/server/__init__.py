"""Contacts beyond the mesh: people who are not on TAK, as contacts in the TAK apps connected to this server
(SifuTAK). Uses only ctx (interface version 2).

The TAK devices connected to MeshFu see each other and nobody else. An administrator picks people who are reached
another way, each one a conversation with one person on one of MeshFu's radios: a mesh node, a phone number on the SMS
radio, an address on the email radio, the gateway of a satellite modem. Each becomes a contact in the TAK apps'
contact lists (ctx.tak_put with contact=True), at most 40 of them, none at first.

FROM A TAK DEVICE TO THE PERSON

A line a TAK device writes to such a contact reaches this plugin alone (ctx.on("tak"), with `to` set to the contact).
It is sent to that one person as "<callsign>: <words>", cut to what the radio carries. Lines said to everyone ("All
Chat Rooms") are never sent out, and neither are lines to a group the contact was put in, markers, files or anything
else that is not a chat line written to that contact alone. Before
every message the same things are checked again: the plugin and the contact are enabled, MeshFu is not dark, sending
is allowed, the radio is there and connected, and the contact's own limits hold: one message every 20 seconds and a
number a day the administrator sets (50 unless changed). SMS, email and satellite messages cost money, so the limits
are per contact and are kept across a restart. A line that is not sent is answered with a chat line from the server
to its writer, saying why.

FROM THE PERSON TO TAK

A message received from that person is said from the contact (ctx.tak_say): to the TAK device that last wrote to
that contact, if that was within the last 24 hours, and to no other. When that device is not connected, a few
messages wait in memory for it and are said when it reports again. When nobody wrote within 24 hours the message
goes to no TAK device: it stays in MeshFu's own Inbox and is counted on the page. Only a contact an administrator
set to "everyone connected" says what it receives to every device.

WHERE A CONTACT IS

A TAK contact is a position report, and a report must carry a point: there is no contact without one. A contact that
is a mesh node is shown where that node last reported to be (only when this plugin may read nodes and positions, and
only a position heard within the last 24 hours). Every other contact gets what TAK itself uses for "no position":
latitude 0, longitude 0, the accuracy left unknown (9999999) and "how" set to h-g-i-g-o. No place is made up.

A phone number or an address is never put into what the TAK devices get, and the page gives it to administrators
only.
"""
import asyncio, json, math, re, secrets, threading, time
from collections import deque

from fastapi import Body, HTTPException

MOST = 40                                        # contacts
NAME_MOST, PEER_MOST, SIGN_MOST = 40, 120, 24    # a contact's name; a node id, number or address; a writer's callsign in a message
GAP_S = 20                                       # between two messages to one contact
DAILY_DEFAULT, DAILY_RANGE = 50, (1, 500)        # messages a day to one contact
WRITER_KEEP_S = 24 * 3600                        # answers go to the device that wrote within this time
REFRESH_S, STALE_S, TICK_S = 300, 390, 60        # a contact is shown again every five minutes and lasts a little longer
POS_KEEP_S, MOVED_M = 24 * 3600, 25              # a node's position older than this is not used; shown anew when it moved this far
ASSUMED_TEXT, LEAST_TEXT = 180, 24               # a radio's longest text when it does not say; below this nothing sensible goes
SAY_MOST = 900                                   # characters of a received message said to TAK devices
HELD_MOST = 10                                   # answers that wait for their device to connect, for one contact
IN_PER_MINUTE = 30                               # messages from one person passed on in a minute
FLYING_MOST = 20                                 # messages being sent at one moment
TELL_PER_MINUTE = 12                             # notices to one TAK device in a minute
PEERS_MOST = 300                                 # nodes of one radio offered when a contact is added
TYPE = "a-f-G-U-C"                               # the administrator's own people, on the ground
ID = re.compile(r"^c[0-9a-f]{8}$")
NUMBER = re.compile(r"^\+?[0-9]{3,15}$")
ADDRESS = re.compile(r"^[^@\s<>;,?]+@[^@\s<>;,?]+\.[^@\s<>;,?]+$")
PEER = re.compile(r"^[^\s?\x00-\x1f\x7f]{1,%d}$" % PEER_MOST)
TOO_LONG = re.compile(r"too long|holds up to|can be up to|must be 1 to", re.I)
RESERVED = ("all chat rooms", "all streaming")   # names TAK apps use for everyone
OFF_MESH = {"sms": "sms", "email": "email", "iridium": "satellite"}      # radio kinds whose messages leave the mesh
MESH = ("meshtastic", "meshcore", "reticulum", "demo")
CLEAR = ("aprs", "meshcom")                      # sent in the clear by radio
KEYED = ("meshtastic-mqtt",)                     # sealed with a channel's key alone
GATEWAY = ("iridium",)                           # radios with one conversation, with their gateway, on their one private channel
GRID = [(32, 0), (19, 45), (18, 91), (17, 182), (16, 364), (15, 729), (14, 1458), (13, 2916), (12, 5832), (11, 11664), (10, 23328)]

HOW = {
    "mesh": "A mesh node, reached through MeshFu by direct message.",
    "unknown": "Reached through MeshFu by direct message on a radio.",
    "key": "A mesh node, reached through MeshFu over an MQTT server. Anyone with the channel's key can read the messages.",
    "clear": "Reached through MeshFu by radio. Messages are sent in the clear: anyone listening can read them.",
    "sms": "A phone, reached through MeshFu by SMS. Messages leave the mesh and are not end-to-end encrypted.",
    "email": "Reached through MeshFu by email. Messages leave the mesh and are not end-to-end encrypted.",
    "satellite": "Reached through MeshFu by satellite. Messages leave the mesh and are not end-to-end encrypted.",
}
NOT_SENT = "Not sent to %s. %s"
WHY_OFF = "This contact is disabled."
WHY_DARK = "MeshFu is dark: nothing is sent."
WHY_CLASH = "A TAK device with the same name is connected, and the line may have been meant for it."
WHY_GROUP = "Only lines written to this contact alone are sent, not lines to a group."
WHY_NOT_ALLOWED = "Sending is not allowed yet: an administrator allows it under Plugins, Contacts beyond the mesh, Permissions."
WHY_NO_RADIO = "Its radio is no longer in MeshFu."
WHY_NOT_CONNECTED = "Its radio is not connected."
WHY_NO_WAY = "Its radio cannot send direct messages now."
WHY_NO_TEXT = "Its radio cannot send text."
WHY_BUSY = "Too many messages are being sent at the moment. Try again shortly."
WHY_OWN_LIMIT = "MeshFu's limit on what this plugin sends is reached. Try again in a minute."
WHY_NO_GATEWAY = "The radio's gateway channel is not there or is open, not private: nothing is sent on it."
CUT_SHORT = "Sent to %s, but cut short: its radio carries %d bytes in one message."
WAITS_FOR_KEY = "The line for %s waits for that node's key. MeshFu sends it when the key arrives."
ONLY_LINES = "Only chat lines reach %s. Markers, files and other items are not sent."


class ContactError(Exception):
    pass


class Refused(Exception):
    """A line that will not go out, with the sentence its writer is told."""


def granted(ctx, want):
    """Whether one of the plugin's grants is for a scope, whatever radio it names (asking never raises, and no
    refusal is logged)."""
    try:
        have = ctx.granted()
    except Exception:
        return False
    return any(str(g).split("?", 1)[0].partition("@")[0] == want for g in have)


def precision_bits(text):
    t = str(text or "exact").strip().lower()
    if t == "exact":
        return 32
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(m|km)", t)
    if not m:
        return 0
    meters = float(m.group(1)) * (1000 if m.group(2) == "km" else 1)
    return next((bits for bits, size in GRID[1:] if size >= meters), GRID[-1][0])


def position_bits(have, radio):
    """The bits of a node's position this plugin is given on one radio (the narrowest grant that covers the radio
    counts, as in MeshFu): 32 exact, 0 none."""
    best, best_len = None, -2
    for g in have:
        head, _, query = str(g).partition("?")
        area, _, target = head.partition("@")
        if area != "positions:read":
            continue
        if target in ("", "all"):
            n = -1
        elif radio in [t.strip() for t in target.split(",")]:
            n = len(target)
        else:
            continue
        if n > best_len:
            best, best_len = query, n
    if best is None:
        return 0
    params = dict(p.partition("=")[::2] for p in best.split("&") if p)
    return precision_bits(params.get("precision", "exact"))


def within_m(bits):
    """About how far off a position kept to that many bits may be, in meters (0 when exact)."""
    return 0 if bits >= 32 or bits <= 0 else int(round(23_600_000 / 2 ** bits))


def meters(a_lat, a_lon, b_lat, b_lon):
    dy = (b_lat - a_lat) * 111320.0
    dx = (b_lon - a_lon) * 111320.0 * math.cos(math.radians((a_lat + b_lat) / 2))
    return math.hypot(dx, dy)


def clean(text, most):
    return " ".join(str(text or "").split())[:most]


def kind_of(protocol):
    """What a contact on a radio of that kind is, for the page: mesh, sms, email or satellite."""
    return OFF_MESH.get(protocol, "mesh")


def privacy_of(protocol):
    """Who else can read a message to a contact on a radio of that kind."""
    if protocol in OFF_MESH:
        return OFF_MESH[protocol]
    return "clear" if protocol in CLEAR else "key" if protocol in KEYED else "mesh" if protocol in MESH else "unknown"


def way_of(row):
    """How a radio reaches one person: ("direct", "") by direct message, ("gateway", "") on its one private channel, or
    ("", why it cannot)."""
    caps = row.get("capabilities") or []
    if not caps:
        return "", "That radio is off. Start it first, so that MeshFu knows what it can send."
    if "receive_only" in caps:
        return "", "That radio only receives."
    if "direct" in caps:
        return "direct", ""
    if row.get("protocol") in GATEWAY and "channels" in caps:
        return "gateway", ""
    return "", "That radio has no direct messages."


def clean_peer(protocol, text):
    """A node id, phone number or address as it is kept, or ContactError with what is wrong."""
    text = str(text or "").strip()
    if protocol == "sms":
        text = re.sub(r"[\s().-]", "", text)
        if not NUMBER.match(text):
            raise ContactError("Enter the phone number in digits, with the country code after a +.")
    elif protocol == "email":
        text = text.lower()
        if not ADDRESS.match(text) or len(text) > PEER_MOST:
            raise ContactError("Enter an email address, such as name@example.org.")
    else:
        if protocol == "aprs":
            text = text.upper()
        if not PEER.match(text):
            raise ContactError("Choose a node, or enter its ID without spaces.")
    return text


def peer_key(protocol, peer):
    """Two ways of writing the same person compare equal."""
    peer = str(peer or "")
    return peer.lstrip("+") if protocol == "sms" else peer.lower() if protocol == "email" else peer.upper() if protocol == "aprs" else peer


def fit(text, room):
    """A text no longer than room bytes: (text, was it cut). Never half a character."""
    raw = text.encode("utf-8")
    if len(raw) <= room:
        return text, False
    return raw[:max(0, room - 3)].decode("utf-8", "ignore").rstrip() + "...", True


class Book:
    def __init__(self, ctx, clock=time.time):
        self.ctx, self.now = ctx, clock
        self.shown = {}                          # contact id -> {"at", "name", "place"}: what is on the devices now
        self.held = {}                           # contact id -> deque of {"uid", "t", "text"}: answers waiting for their device
        self.note = ""                           # what went wrong with showing or saying something
        self.count = {"refused": 0}
        self.running, self.flying = False, 0
        self._learned = {}                       # radio -> a shorter longest text, learned from the radio's refusal
        self._seen = deque(maxlen=400)           # (device, message id) of lines already taken
        self._in, self._told = {}, {}            # contact id -> times of messages passed on; device -> times of notices
        self._task, self._jobs, self._later = None, set(), deque()
        self._mu = threading.RLock()             # the one database connection is used from MeshFu's loop and the routes
        with self._mu:
            ctx.db().execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")        # the settings
            ctx.db().execute("CREATE TABLE IF NOT EXISTS counts (key TEXT PRIMARY KEY, value TEXT)")    # what happened: not settings
        self._conf = self._read_conf()
        state = self._load("counts", "state")
        self._state = {k: v for k, v in state.items() if isinstance(v, dict)} if isinstance(state, dict) else {}
        ctx.on("tak", lambda _radio, data: self._on_tak(data))
        ctx.on("message", lambda radio, data: self._on_message(radio, data))

    # ---- kept in the plugin's own database
    def _load(self, table, key):
        with self._mu:
            row = self.ctx.db().execute("SELECT value FROM %s WHERE key=?" % table, (key,)).fetchone()
        try:
            return json.loads(row[0]) if row else None
        except (ValueError, TypeError):
            return None

    def _keep(self, table, key, value):
        with self._mu:
            self.ctx.db().execute("INSERT OR REPLACE INTO %s (key, value) VALUES (?, ?)" % table, (key, json.dumps(value)))

    def _read_conf(self):
        """The settings as kept, with anything that cannot be a contact left out (a settings file from elsewhere)."""
        saved = self._load("kv", "conf")
        saved = saved if isinstance(saved, dict) else {}
        out = {"on": saved.get("on") is True, "contacts": []}
        for c in saved.get("contacts") if isinstance(saved.get("contacts"), list) else []:
            if not isinstance(c, dict) or not ID.match(str(c.get("id") or "")) or len(out["contacts"]) >= MOST:
                continue
            name, way = clean(c.get("name"), NAME_MOST), c.get("way")
            if not name or way not in ("direct", "gateway") or any(x["id"] == c["id"] or x["name"].casefold() == name.casefold() for x in out["contacts"]):
                continue
            daily = c.get("daily")
            out["contacts"].append({"id": c["id"], "name": name, "radio": str(c.get("radio") or "")[:64], "peer": str(c.get("peer") or "")[:PEER_MOST], "way": way,
                                    "protocol": str(c.get("protocol") or "")[:40], "on": c.get("on") is True, "to": "everyone" if c.get("to") == "everyone" else "writer",
                                    "daily": daily if isinstance(daily, int) and not isinstance(daily, bool) and DAILY_RANGE[0] <= daily <= DAILY_RANGE[1] else DAILY_DEFAULT})
        return out

    def _save_conf(self):
        self._keep("kv", "conf", self._conf)

    def _save_state(self):
        ids = {c["id"] for c in self._conf["contacts"]}
        self._state = {k: v for k, v in self._state.items() if k in ids}
        self._keep("counts", "state", self._state)

    def _today(self):
        return time.strftime("%Y-%m-%d", time.localtime(self.now()))

    def _st(self, cid):
        """What happened with one contact: the day and how many messages went to it that day, when the last one was
        taken, when one was last sent and heard, who wrote last, how many answers went to no TAK device."""
        st = self._state.setdefault(cid, {})
        for k, v in (("day", ""), ("n", 0), ("at", 0.0), ("sent", None), ("heard", None), ("writer", None), ("missed", 0)):
            if k not in st or (k in ("n", "missed") and not isinstance(st[k], int)) or (k == "at" and not isinstance(st[k], (int, float))):
                st[k] = v
        if st["day"] != self._today():           # a new day (the server's own): the count starts over
            st["day"], st["n"] = self._today(), 0
        if not (isinstance(st["writer"], dict) and st["writer"].get("uid") and isinstance(st["writer"].get("t"), (int, float))):
            st["writer"] = None
        return st

    def contacts(self):
        return [dict(c) for c in self._conf["contacts"]]

    def _by_id(self, cid):
        return next((c for c in self._conf["contacts"] if c["id"] == cid), None)

    # ---- what MeshFu says about its radios and the TAK devices
    def _radios(self):
        try:
            return [r for r in self.ctx.radios() or [] if isinstance(r, dict) and r.get("id")]
        except Exception:
            return []

    def _radio(self, rid):
        return next((r for r in self._radios() if r.get("id") == rid), None)

    def _channels(self, radio):
        try:
            return [r for r in self.ctx.channels(radio) or [] if isinstance(r, dict)]
        except Exception:
            return []

    def _gateway(self, radio):
        """The one channel of a radio that talks to a gateway alone, if it is there and private: its slot, or None."""
        rows = [r for r in self._channels(radio) if r.get("used", True)]
        if len(rows) != 1 or not rows[0].get("private") or not isinstance(rows[0].get("index"), int):
            return None
        return rows[0]["index"]

    def _dark(self):
        try:
            return bool(self.ctx.dark())
        except Exception:
            return True

    def _devices(self):
        try:
            return [d for d in self.ctx.tak_devices() or [] if isinstance(d, dict)]
        except Exception:
            return []

    def _clash(self, name):
        """Whether a connected TAK device has that name. TAK apps address by name, so a line for that device would
        reach the contact too: such a name is refused, and a line that arrives while one is connected is not sent."""
        name = name.casefold()
        return any(str(d.get("callsign") or "").casefold() == name for d in self._devices())

    def room(self, radio, row=None):
        """The longest text, in bytes, one message on that radio may be: what the radio says about itself, else an
        assumed 180; less when the radio refused a message of that length before. 0: it sends no text."""
        row = row if row is not None else self._radio(radio) or {}
        try:
            told = int(row.get("max_text")) if row.get("max_text") is not None else ASSUMED_TEXT
        except (TypeError, ValueError):
            told = ASSUMED_TEXT
        return max(0, min(told, self._learned.get(radio, told)))

    # ---- the settings
    def set_on(self, on):
        if not isinstance(on, bool):
            raise ContactError("The setting could not be read.")
        self._conf["on"] = on
        self._save_conf()
        if not on:
            self.held.clear()
        self.sync()
        return self._conf["on"]

    def _checked(self, body, was=None):
        """A contact from what a request sent, or ContactError in words. was: the contact being changed."""
        if not isinstance(body, dict):
            raise ContactError("The contact could not be read.")
        c = dict(was) if was else {"id": "c" + secrets.token_hex(4), "on": False, "to": "writer", "daily": DAILY_DEFAULT}
        others = [x for x in self._conf["contacts"] if x["id"] != c["id"]]
        if not was and len(others) >= MOST:
            raise ContactError("There can be %d contacts at most. Remove one first." % MOST)
        if not was or ("name" in body and clean(body["name"], 200) != was["name"]):
            name = clean(body.get("name"), 200)
            if not name or len(name) > NAME_MOST or re.search(r"[\x00-\x1f\x7f]", str(body.get("name") or "").strip()):
                raise ContactError("Give the contact a name of 1 to %d characters." % NAME_MOST)
            if name.casefold() in RESERVED:
                raise ContactError("TAK apps use that name for everyone. Choose another.")
            if any(x["name"].casefold() == name.casefold() for x in others):
                raise ContactError("Another contact has that name. TAK apps tell contacts apart by their names.")
            if self._clash(name):
                raise ContactError("A TAK device named %s is connected. Choose a name no device has." % name)
            c["name"] = name
        radio = str(body.get("radio", c.get("radio")) or "")[:64]
        peer = body.get("peer", c.get("peer"))
        if not was or radio != was["radio"] or str(peer or "").strip() != was["peer"]:
            row = self._radio(radio)
            if row is None:
                raise ContactError("Choose one of MeshFu's radios.")
            way, why = way_of(row)
            if not way:
                raise ContactError(why)
            protocol = str(row.get("protocol") or "")[:40]
            peer = "" if way == "gateway" else clean_peer(protocol, peer)
            if way == "direct" and peer == str(row.get("me") or ""):
                raise ContactError("That is this server's own radio.")
            if any(x["radio"] == radio and peer_key(x["protocol"], x["peer"]) == peer_key(protocol, peer) for x in others):
                raise ContactError("That radio's gateway is a contact already." if way == "gateway" else "That person is a contact already.")
            c.update(radio=radio, peer=peer, way=way, protocol=protocol)
        if "to" in body:
            if body["to"] not in ("writer", "everyone"):
                raise ContactError("Answers go to the device that wrote, or to everyone connected.")
            c["to"] = body["to"]
        if "daily" in body:
            n = body["daily"]
            if isinstance(n, bool) or not isinstance(n, int) or not DAILY_RANGE[0] <= n <= DAILY_RANGE[1]:
                raise ContactError("Messages a day is a whole number from %d to %d." % DAILY_RANGE)
            c["daily"] = n
        if "on" in body:
            if not isinstance(body["on"], bool):
                raise ContactError("The contact could not be read.")
            c["on"] = body["on"]
        return c

    def add(self, body):
        c = self._checked(body)
        self._conf["contacts"].append(c)
        self._save_conf()
        self.sync()
        return c

    def edit(self, cid, body):
        was = self._by_id(cid)
        if was is None:
            raise KeyError(cid)
        c = self._checked(body, was)
        if (c["radio"], c["peer"]) != (was["radio"], was["peer"]):       # another person: nothing of the one before is theirs
            self._state.pop(cid, None)
            self.held.pop(cid, None)
            self._in.pop(cid, None)
        elif not c["on"]:
            self.held.pop(cid, None)
        self._conf["contacts"][self._conf["contacts"].index(was)] = c
        self._save_conf()
        self._save_state()
        self.sync(again=(cid,))
        return c

    def remove(self, cid):
        was = self._by_id(cid)
        if was is None:
            raise KeyError(cid)
        self._conf["contacts"].remove(was)
        self.held.pop(cid, None)
        self._in.pop(cid, None)
        self._save_conf()
        self._save_state()
        self.sync()
        return was

    # ---- showing the contacts to the TAK devices
    def _nodes(self, radio, cache):
        if radio not in cache:
            try:
                cache[radio] = {n.get("node_id"): n for n in self.ctx.nodes(radio) or [] if isinstance(n, dict)}
            except Exception:
                cache[radio] = {}
        return cache[radio]

    def _place(self, c, now, cache, have):
        """Where a contact is, if it is a mesh node whose position this plugin is given and that was heard within a
        day: {"lat", "lon", "alt", "t", "off"}; else None."""
        if c["way"] != "direct" or kind_of(c["protocol"]) != "mesh" or not have["nodes"]:
            return None
        bits = position_bits(have["list"], c["radio"])
        if bits <= 0:
            return None
        n = self._nodes(c["radio"], cache).get(c["peer"]) or {}
        lat, lon, t = n.get("lat"), n.get("lon"), n.get("pos_time") or n.get("last_heard")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (lat, lon, t)):
            return None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0) or now - t > POS_KEEP_S:
            return None
        p, alt = n.get("precision"), n.get("alt")
        return {"lat": float(lat), "lon": float(lon), "t": float(t), "off": within_m(min(bits, int(p) if isinstance(p, (int, float)) and 0 < p < 32 else 32)),
                "alt": float(alt) if isinstance(alt, (int, float)) and not isinstance(alt, bool) and -1000 <= alt <= 100000 else None}

    def _remarks(self, c, place):
        """What a TAK user reads in the contact's details: how it is reached, who else can read it, the limits."""
        room = self.room(c["radio"])
        parts = [HOW[privacy_of(c["protocol"])],
                 "Not a TAK device: only chat lines are passed on, one every %d seconds and at most %d a day." % (GAP_S, c["daily"])]
        if room >= LEAST_TEXT:
            parts.append("A line longer than %d bytes is cut." % room)
        if place:
            at = time.strftime("%Y-%m-%d %H:%M", time.gmtime(place["t"]))
            parts.append("Position heard on the mesh at %s UTC, within about %d m." % (at, place["off"]) if place["off"] else "Position heard on the mesh at %s UTC." % at)
        else:
            parts.append("No position.")
        return " ".join(parts)

    def _put(self, c, place, now):
        spec = {"name": c["name"], "type": TYPE, "contact": True, "stale": STALE_S, "remarks": self._remarks(c, place)}
        if place:
            spec.update(lat=place["lat"], lon=place["lon"], how="m-g")
            if place["alt"] is not None:
                spec["alt"] = place["alt"]
            if place["off"]:
                spec["ce"] = place["off"]
        else:                                    # TAK's own "no position": 0, 0 with the accuracy left unknown
            spec.update(lat=0.0, lon=0.0, how="h-g-i-g-o")
        try:
            self.ctx.tak_put(c["id"], **spec)
        except Exception as e:
            self.shown.pop(c["id"], None)
            self.note = "The contact %s could not be shown: %s" % (c["name"], clean(e, 160) or e.__class__.__name__)
            return False
        self.shown[c["id"]] = {"at": now, "name": c["name"], "place": {"lat": place["lat"], "lon": place["lon"]} if place else None}
        return True

    def _drop(self, cid):
        self.shown.pop(cid, None)
        try:
            self.ctx.tak_drop(cid)
        except Exception:
            pass

    def _have(self):
        try:
            have = [str(g) for g in self.ctx.granted()]
        except Exception:
            have = []
        return {"list": have, "nodes": any(g.split("?", 1)[0].partition("@")[0] == "nodes:read" for g in have)}

    def sync(self, again=(), quiet=False):
        """Show what should be shown (anew when it is due, was changed or has moved) and take away what should not.
        quiet: the page is told only when a contact appeared on the devices or went."""
        now, before = self.now(), set(self.shown)
        want = {c["id"]: c for c in self._conf["contacts"] if self.running and self._conf["on"] and c["on"]}
        for cid in [k for k in self.shown if k not in want]:
            self._drop(cid)
        cache, have = {}, self._have() if want else None
        for cid, c in want.items():
            place, was = self._place(c, now, cache, have), self.shown.get(cid)
            moved = was is not None and ((was["place"] is None) != (place is None) or
                                         (place is not None and meters(was["place"]["lat"], was["place"]["lon"], place["lat"], place["lon"]) > MOVED_M))
            if was is None or cid in again or moved or was["name"] != c["name"] or now - was["at"] >= REFRESH_S - 5:
                self._put(c, place, now)
        if not quiet or set(self.shown) != before:
            self._changed()

    def tick(self):
        """What the timer does: the contacts shown again when due, and answers that waited a day forgotten."""
        now = self.now()
        for cid, q in list(self.held.items()):
            while q and now - q[0]["t"] > WRITER_KEEP_S:
                q.popleft()
                self._st(cid)["missed"] += 1
            if not q:
                del self.held[cid]
        for times in list(self._told.values()) + list(self._in.values()):
            while times and now - times[0] > 60:
                times.popleft()
        self._told = {k: v for k, v in self._told.items() if v}
        self.sync(quiet=True)

    # ---- what the TAK devices do
    def _on_tak(self, data):
        if not isinstance(data, dict):
            return
        what = data.get("what")
        if what == "report":
            dev = data.get("device") if isinstance(data.get("device"), dict) else {}
            if self.held and dev.get("uid"):
                self._deliver(str(dev["uid"]))
        elif isinstance(data.get("to"), str):    # for one of this plugin's contacts; what is said to everyone never goes out
            if what == "chat":
                self._line(data)
            elif what == "event":
                c, who = self._by_id(data["to"]), data.get("from") if isinstance(data.get("from"), dict) else {}
                if c is not None and who.get("uid"):
                    self._tell(str(who["uid"]), ONLY_LINES % c["name"])

    def _tell(self, uid, text):
        """A chat line from the server to one TAK device (why its line was not sent). A device that draws many is told
        a few times a minute, not each time."""
        now = self.now()
        times = self._told.setdefault(uid, deque())
        while times and now - times[0] > 60:
            times.popleft()
        if len(times) >= TELL_PER_MINUTE or len(self._told) > 500:
            return False
        times.append(now)
        try:
            self.ctx.tak_say(text, to=uid)
        except Exception:
            return False
        return True

    def _line(self, data):
        """A line a TAK device wrote to one of the contacts. Everything is checked here and the message taken off the
        contact's limits; it then goes out by itself, and its writer is told when it does not."""
        c = self._by_id(data["to"])
        who = data.get("from") if isinstance(data.get("from"), dict) else {}
        uid, sign, words = str(who.get("uid") or "")[:200], clean(who.get("callsign"), 60), clean(data.get("text"), 2000)
        if c is None or not uid or not words:
            return
        mid = str(data.get("id") or "")
        if mid:
            if (uid, mid) in self._seen:
                return                           # the same line again (a device sends a line it is unsure of twice)
            self._seen.append((uid, mid))
        now, cid = self.now(), c["id"]
        try:
            if not (self._conf["on"] and c["on"]):
                raise Refused(WHY_OFF)
            if self._clash(c["name"]):
                raise Refused(WHY_CLASH)
            if clean(data.get("room"), 200) not in ("", c["name"], "meshfu-%s-%s" % (getattr(self.ctx, "id", "tak-contacts"), cid)):
                raise Refused(WHY_GROUP)         # a conversation with one contact is named for it; any other name is a group's
            st = self._st(cid)
            st["writer"], st["missed"] = {"uid": uid, "name": sign or uid, "t": now}, 0       # answers go to whoever wrote last
            self._save_state()
            if self._dark():
                raise Refused(WHY_DARK)
            if not granted(self.ctx, "messages:send"):
                raise Refused(WHY_NOT_ALLOWED)
            row = self._radio(c["radio"])
            if row is None:
                raise Refused(WHY_NO_RADIO)
            if row.get("state") != "connected":
                raise Refused(WHY_NOT_CONNECTED)
            if way_of(row)[0] != c["way"]:
                raise Refused(WHY_NO_WAY)
            if self.room(c["radio"], row) < LEAST_TEXT:
                raise Refused(WHY_NO_TEXT)
            left = min(GAP_S, math.ceil(GAP_S - (now - st["at"])))
            if left > 0:
                raise Refused("Wait 1 second: one message every %d seconds goes to a contact." % GAP_S if left == 1
                              else "Wait %d seconds: one message every %d seconds goes to a contact." % (left, GAP_S))
            if st["n"] >= c["daily"]:
                raise Refused("Today's limit of 1 message to this contact is reached." if c["daily"] == 1
                              else "Today's limit of %d messages to this contact is reached." % c["daily"])
            if self.flying + len(self._later) >= FLYING_MOST:
                raise Refused(WHY_BUSY)
        except Refused as r:
            return self._refused(c, uid, str(r))
        before = st["at"]
        st["at"], st["n"] = now, st["n"] + 1     # taken off the limits now: a second line cannot slip in while this one goes
        self._save_state()
        self._spawn(self._send(cid, uid, sign, words, before))

    def _refused(self, c, uid, why):
        self.count["refused"] += 1
        self._tell(uid, NOT_SENT % (c["name"], why))
        self._changed()

    def _spawn(self, coro):
        try:
            task = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:                     # no loop here (a test): whoever called runs pump()
            self._later.append(coro)
            return
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)

    async def pump(self):
        """Send what waits (only where no event loop was running when it was taken)."""
        while self._later:
            await self._later.popleft()

    async def _send(self, cid, uid, sign, words, before):
        """One message to one person. This is the only place a message leaves, and what may have changed since the line
        was taken is checked again."""
        self.flying += 1
        c, cut, row, room = self._by_id(cid), False, None, 0
        try:
            if c is None or not (self._conf["on"] and c["on"]):
                raise Refused(WHY_OFF)
            if self._dark():
                raise Refused(WHY_DARK)
            for attempt in (0, 1):               # again only when the radio turned out to take shorter messages
                room = self.room(c["radio"])
                if room < LEAST_TEXT:
                    raise Refused(WHY_NO_TEXT)
                text, cut = fit("%s: %s" % (sign[:SIGN_MOST] or "TAK", words), room)
                try:
                    if c["way"] == "gateway":
                        slot = self._gateway(c["radio"])
                        if slot is None:
                            raise Refused(WHY_NO_GATEWAY)
                        row = await self.ctx.send(c["radio"], text, channel=slot)
                    else:
                        row = await self.ctx.send(c["radio"], text, peer=c["peer"])
                    break
                except Refused:
                    raise
                except Exception as e:           # not allowed for this radio, MeshFu's limits, the radio's own refusal
                    said = clean(e, 200) or e.__class__.__name__
                    if attempt == 0 and TOO_LONG.search(said) and room - 24 >= LEAST_TEXT:
                        self._learned[c["radio"]] = room - 24      # a call sign is added, or the radio takes less than it says
                        continue
                    kind = e.__class__.__name__
                    raise Refused(WHY_NOT_ALLOWED if kind == "PermissionDenied" or "has not been granted" in said
                                  else WHY_OWN_LIMIT if kind == "RateLimited" or said.startswith("Rate limit reached;")
                                  else said if said.endswith((".", "!", "?")) else said + ".")
        except Refused as r:
            st = self._st(cid)
            st["n"], st["at"] = max(0, st["n"] - 1), before      # it did not go: it does not count
            self._save_state()
            if c is not None:
                self._refused(c, uid, str(r))
            return False
        finally:
            self.flying -= 1
        st = self._st(cid)
        st["sent"] = self.now()
        self._save_state()
        if isinstance(row, dict) and str(row.get("ack") or "").startswith("waiting"):
            self._tell(uid, WAITS_FOR_KEY % c["name"])
        elif cut:
            self._tell(uid, CUT_SHORT % (c["name"], room))
        self._changed()
        return True

    # ---- what the people answer
    def _for_message(self, radio_id, data):
        """The contact a received message is from, or None."""
        peer = data.get("peer")
        if peer:
            return next((c for c in self._conf["contacts"] if c["radio"] == radio_id and c["way"] == "direct"
                         and peer_key(c["protocol"], c["peer"]) == peer_key(c["protocol"], peer)), None)
        if data.get("channel") is None:
            return None
        c = next((c for c in self._conf["contacts"] if c["radio"] == radio_id and c["way"] == "gateway"), None)
        return c if c is not None and data["channel"] == self._gateway(radio_id) else None

    def _on_message(self, radio_id, data):
        """A message MeshFu recorded. Only one a radio RECEIVED from the person behind an enabled contact is passed on:
        to the device that wrote to that contact within a day, or to everyone when the contact is set so."""
        if not self._conf["on"] or not self.running or not radio_id or not isinstance(data, dict) or data.get("direction") != "rx":
            return
        c = self._for_message(radio_id, data)
        text = str(data.get("text") or "").strip()
        if c is None or not c["on"] or not text:
            return
        now, cid = self.now(), c["id"]
        st = self._st(cid)
        st["heard"] = now
        times = self._in.setdefault(cid, deque())
        while times and now - times[0] > 60:
            times.popleft()
        writer = st["writer"] if st["writer"] and now - st["writer"]["t"] <= WRITER_KEEP_S else None
        if len(times) >= IN_PER_MINUTE or (c["to"] != "everyone" and writer is None):
            st["missed"] += 1                    # to no TAK device: it is in MeshFu's own Inbox
        else:
            times.append(now)
            if len(text) > SAY_MOST:
                text = text[:SAY_MOST].rstrip() + " ... (cut)"
            if c["to"] == "everyone":
                if not self._say(c, text, None):
                    st["missed"] += 1
            elif not self._say(c, text, writer["uid"]):          # its device is not connected now: it waits for it
                q = self.held.setdefault(cid, deque())
                if len(q) >= HELD_MOST:
                    q.popleft()
                    st["missed"] += 1
                q.append({"uid": writer["uid"], "t": now, "text": text})
        self._save_state()
        self._changed()

    def _say(self, c, text, to):
        """A line from a contact, to one device or to all: how many devices it went to. The contact is shown first when
        it is not on the devices any more."""
        for attempt in (0, 1):
            was = self.shown.get(c["id"])
            if was is None or self.now() - was["at"] >= STALE_S - 30:
                self._put(c, self._place(c, self.now(), {}, self._have()), self.now())
            try:
                return int(self.ctx.tak_say(text, sender=c["id"], to=to) or 0)
            except Exception as e:
                self.shown.pop(c["id"], None)    # its thing may have ended meanwhile: shown anew, once
                if attempt:
                    self.note = "An answer from %s could not be passed on: %s" % (c["name"], clean(e, 160) or e.__class__.__name__)
        return 0

    def _deliver(self, uid):
        """A device has reported: the answers that waited for it are said to it now."""
        now, done = self.now(), False
        for cid, q in list(self.held.items()):
            c = self._by_id(cid)
            if c is None or not (self._conf["on"] and c["on"]):
                del self.held[cid]
                continue
            if not any(item["uid"] == uid for item in q):
                continue
            keep = deque()
            for item in q:
                if item["uid"] != uid or (now - item["t"] <= WRITER_KEEP_S and not self._say(c, item["text"], uid)):
                    keep.append(item)
                else:
                    done = True
            if keep:
                self.held[cid] = keep
            else:
                del self.held[cid]
        if done:
            self._changed()

    # ---- for the page
    def _changed(self):
        try:
            self.ctx.emit("changed", None)
        except Exception:
            pass

    def missing(self):
        """Abilities the contacts need that an administrator has not allowed yet, in words."""
        out = []
        if not self._conf["contacts"]:
            return out
        if not granted(self.ctx, "messages:send"):
            out.append("Sending what TAK users write to the contacts is not allowed yet (messages:send).")
        if not granted(self.ctx, "messages:read"):
            out.append("Passing the contacts' answers back to TAK users is not allowed yet (messages:read).")
        return out

    def view(self, admin=False):
        now = self.now()
        radios = {r["id"]: r for r in self._radios()}
        rows = []
        for c in self._conf["contacts"]:
            st, r, was = self._st(c["id"]), radios.get(c["radio"]), self.shown.get(c["id"])
            w = st["writer"] if st["writer"] and now - st["writer"]["t"] <= WRITER_KEEP_S else None
            problem = "" if not c["on"] else WHY_NO_RADIO if r is None else WHY_NOT_CONNECTED if r.get("state") != "connected" else WHY_NO_WAY if way_of(r)[0] != c["way"] else ""
            row = {"id": c["id"], "name": c["name"], "radio": c["radio"], "radio_label": str((r or {}).get("label") or c["radio"])[:60], "kind": kind_of(c["protocol"]),
                   "privacy": privacy_of(c["protocol"]), "way": c["way"], "on": c["on"], "to": c["to"], "daily": c["daily"], "heard": st["heard"], "written": st["sent"],
                   "sent_today": st["n"], "shown": was is not None, "place": None if was is None else "node" if was["place"] else "none",
                   "writer": str(w["name"])[:60] if w else "", "writer_t": w["t"] if w else None, "waiting": len(self.held.get(c["id"], ())), "missed": st["missed"], "problem": problem}
            if admin:                            # a phone number or an address is for administrators only
                row["peer"] = c["peer"]
            rows.append(row)
        return {"conf": {"on": self._conf["on"]}, "contacts": rows, "missing": self.missing(), "dark": self._dark(), "running": self.running, "note": self.note,
                "devices": len(self._devices()), "refused": self.count["refused"], "now": now,
                "limits": {"most": MOST, "gap_s": GAP_S, "daily": list(DAILY_RANGE), "daily_default": DAILY_DEFAULT, "writer_hours": WRITER_KEEP_S // 3600, "name": NAME_MOST}}

    def choices(self):
        """The radios a contact can be on, each with the nodes, numbers and addresses MeshFu has heard from on it (when
        this plugin may read them), for an administrator to choose from."""
        may = granted(self.ctx, "nodes:read")
        taken = {(c["radio"], peer_key(c["protocol"], c["peer"])) for c in self._conf["contacts"]}
        out = []
        for r in self._radios()[:100]:
            rid, protocol = str(r["id"]), str(r.get("protocol") or "")
            way, why = way_of(r)
            peers = []
            if way == "direct" and may:
                try:
                    nodes = [n for n in self.ctx.nodes(rid) or [] if isinstance(n, dict) and n.get("node_id") and n["node_id"] != r.get("me")]
                except Exception:
                    nodes = []
                for n in nodes[:PEERS_MOST]:
                    nid = str(n["node_id"])[:PEER_MOST]
                    peers.append({"id": nid, "name": clean(n.get("nickname") or n.get("long_name") or n.get("short_name") or "", 60), "heard": n.get("last_heard"),
                                  "taken": (rid, peer_key(protocol, nid)) in taken})
            out.append({"id": rid, "label": str(r.get("label") or rid)[:60], "protocol": protocol, "kind": kind_of(protocol), "privacy": privacy_of(protocol), "way": way, "why": why,
                        "room": self.room(rid, r), "connected": r.get("state") == "connected", "taken": way == "gateway" and (rid, "") in taken, "peers": peers})
        return {"radios": out, "nodes": may}

    # ---- life
    def start(self):
        self.running = True
        if self._task is None:
            try:
                self._task = asyncio.get_running_loop().create_task(self._timer())
            except RuntimeError:
                pass                             # no loop here (a test): whoever started it calls tick()
        self.sync()

    async def _timer(self):
        while self.running:
            await asyncio.sleep(TICK_S)
            try:
                self.tick()
            except Exception:
                self.ctx.log.exception("Contacts beyond the mesh: a turn failed")

    def stop(self):
        """MeshFu stops or goes dark, or the plugin was disabled (MeshFu then takes what it showed off the devices' maps
        itself). When it starts again, every contact is shown anew."""
        self.running = False
        for t in [self._task] + list(self._jobs):
            if t is not None:
                t.cancel()
        self._task = None
        self._jobs.clear()
        for coro in self._later:
            coro.close()
        self._later.clear()
        self.held.clear()
        self.shown.clear()


def setup(ctx):
    viewer, admin = ctx.need("viewer"), ctx.need("admin")
    book = Book(ctx)
    ctx.book = book                              # for tests
    ctx.on_start(book.start)
    ctx.on_stop(book.stop)

    def words(c):
        """A contact for the audit log: never its number or address."""
        return "%s (%s on the radio %s)" % (c["name"], kind_of(c["protocol"]), c["radio"])

    @ctx.router.get("/api/tak-contacts")
    async def view(who=viewer):
        """The contacts and what happened with each. A phone number or an address is given to administrators only."""
        return book.view(admin=who.get("role") == "admin")

    @ctx.router.get("/api/tak-contacts/choices")
    async def choices(who=admin):
        """The radios, and the nodes, numbers and addresses heard on each, to choose a contact from."""
        return book.choices()

    @ctx.router.put("/api/tak-contacts")
    async def switch(body: dict = Body(...), who=admin):
        """The plugin's main switch: {on}."""
        try:
            on = book.set_on(body.get("on") if isinstance(body, dict) else None)
        except ContactError as e:
            raise HTTPException(400, str(e))
        ctx.audit("contacts beyond the mesh %s" % ("enabled" if on else "disabled"), who.get("name"))
        return book.view(admin=True)

    @ctx.router.post("/api/tak-contacts/contacts")
    async def add(body: dict = Body(...), who=admin):
        """Add a contact: {name, radio, peer, to, daily, on}."""
        try:
            c = book.add(body)
        except ContactError as e:
            raise HTTPException(400, str(e))
        ctx.audit("contact added: %s, %s" % (words(c), "enabled" if c["on"] else "disabled"), who.get("name"))
        return book.view(admin=True)

    @ctx.router.put("/api/tak-contacts/contacts/{cid}")
    async def edit(cid: str, body: dict = Body(...), who=admin):
        """Change a contact: any of {name, radio, peer, to, daily, on}."""
        try:
            c = book.edit(cid, body)
        except KeyError:
            raise HTTPException(404, "That contact is no longer there.")
        except ContactError as e:
            raise HTTPException(400, str(e))
        ctx.audit("contact changed: %s, %s, answers to %s, %d a day" % (words(c), "enabled" if c["on"] else "disabled", "everyone" if c["to"] == "everyone" else "the writer", c["daily"]),
                  who.get("name"))
        return book.view(admin=True)

    @ctx.router.delete("/api/tak-contacts/contacts/{cid}")
    async def remove(cid: str, who=admin):
        """Remove a contact."""
        try:
            c = book.remove(cid)
        except KeyError:
            raise HTTPException(404, "That contact is no longer there.")
        ctx.audit("contact removed: %s" % words(c), who.get("name"))
        return book.view(admin=True)
