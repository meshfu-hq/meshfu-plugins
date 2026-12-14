"""TAK over the mesh: the TAK devices connected to this server see, and write to, TAK devices that are reached only
over a private mesh channel, with no internet between them. Uses only ctx (interface version 2).

This server has TAK devices connected to it over its local network (SifuTAK) and a mesh radio. This plugin carries
the devices' positions and chat over ONE private channel of ONE radio, in one of two formats (never both: airtime):

  lines        ordinary text messages in the format MFT1 below. A text message is the one thing every kind of radio
               MeshFu has can carry. The other end is another MeshFu server with this plugin.
  meshtastic   Meshtastic's own TAK packets (port 72), as the official ATAK plugin for Meshtastic sends and reads
               them: a phone running ATAK with its own Meshtastic radio, and no server, is the other end; so is
               another MeshFu server set to this format. Only on a radio whose driver offers "send_tak".

THE LINES (format MFT1)

A message is the marker "MFT1 " and then records, each ending with ";". It is printable ASCII throughout, so any
text radio carries it, and a person who sees it on the channel can tell it is a machine line, and can still read
the names and positions in it:

    MFT1 I5;Pk3f7ab,Alpha,44.50000,-72.50000,a400,tC,c13,s1.2,b87;Pq7m2xy,Bravo Two,44.51234,-72.49876,tB,rL;

    I<minutes>;                    how often this server's positions go (2, 5, 10, 15 or 30). The receiver keeps a
                                   contact for three such rounds and a minute; without it, its own setting counts.
    P<id>,<name>,<lat>,<lon>[,<more>...];
                                   a device's position: latitude and longitude in degrees to 5 decimals, then, each
                                   only when known: a<altitude, m> t<team> r<role> c<course, degrees> s<speed, m/s>
                                   b<battery, %>. A team or role of TAK's own goes as one letter (teams W White,
                                   Y Yellow, O Orange, M Magenta, R Red, N Maroon, P Purple, D Dark Blue, B Blue,
                                   C Cyan, T Teal, G Green, K Dark Green, U Brown; roles M Team Member, L Team Lead,
                                   H HQ, S Sniper, D Medic, F Forward Observer, R RTO, K K9), any other written out.
    C<id>,<name>,<words>;          a line said to everyone by that device
    D<id>,<name>,<to id>,<words>;  a line for one device of the other server
    G<id>;                         that device disconnected from its server

    <id>     six letters and digits made from the device's uid (the first six characters of the base32 of its
             SHA-256, in lower case: a to z and 2 to 7): the same after every restart and on every server, and not
             the uid itself.
    <name>   the device's callsign. In names and words, "%", ";", "|", "~", "{" and everything that is not printable
             ASCII are written as %XX (the bytes of its UTF-8); in a name, a team and a role also ",".

A reader takes what stands before the last ";" and nothing after it (a station under a license adds its call sign
there), leaves out a record it cannot read and keeps the others, and ignores fields and kinds of record it does not
know. A line that starts with "MFT" and another number is from a newer version and is not read.

MESHTASTIC'S TAK PACKETS

Sent with the radio driver's own send_tak (ctx.call), one packet for each position and each chat line, with the
device's real TAK uid, so an ATAK phone on the mesh takes it for what it is. Read from the packets MeshFu records
(ctx.on("packet"), the packet's info["tak"] as the driver read it). This format has no "gone" record and names no
interval: a contact stays for three of THIS server's rounds and a minute after its last packet. A packet whose words
a radio with older firmware compressed cannot be read here: it is counted, and the page says so.

WHAT IS SENT, AND WHEN

Nothing until an administrator has chosen the radio and a private channel, enabled the link, and enabled positions
or chat. Then:
  - on a timer (every 2, 5, 10, 15 or 30 minutes): the local devices that have a position and have moved more than
    about 30 m since they were last sent, or were last sent three rounds ago; at most the set number of devices,
    those that waited longest first. As lines they are packed into as few messages as possible. As TAK packets each
    is a packet of its own, 3.2 seconds apart (the radio takes one every 3), and a new round replaces what was
    still waiting from the last: never more than one round's worth is kept.
  - as it happens: a line a local device says to everyone, and a line it writes to a contact this plugin made (at
    most one chat line every 10 seconds; a few wait their turn, more are dropped), and, as lines only, a short
    "gone" record when a device has been disconnected for 20 seconds.
Before EVERY message and packet the same things are checked again: the link is enabled, MeshFu is not dark, the
channel is still on the radio and still private (it is followed by the fingerprint of its key, as MeshFu's bridges
do), and sending is allowed. What arrived from the mesh is never sent on: only what the local devices themselves
report and write goes out.

WHAT IS DONE WITH WHAT IS HEARD

Only what a radio RECEIVED on the link's radio and channel, in the link's format: never what this server sent, and
never anything that names a device connected to this server. A position becomes a contact on the local devices'
maps (ctx.tak_put), a line for everyone is said to them from that contact, a line for one device goes to that device
alone, and "gone" takes the contact away.
"""
import asyncio, json, math, threading, time
from collections import deque

from fastapi import Body, HTTPException

from . import lines as L

FORMATS = ("lines", "meshtastic")
DEFAULTS = {"on": False, "radio": "", "channel": None, "fp": "", "name": "", "format": "lines", "positions": False, "chat": False, "minutes": 5, "most": 12,
            "groups_out": [],                    # SifuTAK groups whose members' devices are sent over the link (by name; empty: every device)
            "group_in": ""}                      # the group the other site's devices are put in here (by name; empty: Everyone)
GROUPS_OUT_MOST, GROUP_NAME_MOST = 20, 40
MOST_RANGE = (1, 40)                             # devices in one round
MOVED_M = 30                                     # a device that moved less than this is not sent again before its third round
ASSUMED_TEXT, LEAST_TEXT = 180, 48               # a radio's longest text when its driver does not say; below this lines cannot work
CHAT_GAP_S, CHAT_WAITING, CHAT_KEEP_S = 10, 6, 120   # between chat lines; lines that may wait their turn; how long one may wait
GONE_WAIT_S = 20                                 # a device that is back within this time was never gone
FIRST_S, NOW_GAP_S = 15, 30                      # the first round after the link starts; between two "Send positions now"
TAK_GAP_S = 3.2                                  # between two TAK packets: the Meshtastic driver takes one every 3 seconds
FAR_MOST, FAR_KEEP_S, LOCAL_MOST = 200, 6 * 3600, 200
IN_PER_MINUTE = 30                               # messages read from the link in a minute; more are left unread
TYPE = "a-f-G-U-C"
TAK_ROOM = "All Chat Rooms"                      # whom a TAK packet's chat line is for when it is for everyone


class LinkError(Exception):
    pass


def granted(ctx, want):
    """Whether one of the plugin's grants covers a scope, such as "messages:send@r1/channel/2" (without raising, and
    without logging a refusal). A grant for a radio covers its channels."""
    area, _, target = want.partition("@")
    try:
        have = ctx.granted()
    except Exception:
        return False
    for g in have:
        g_area, _, g_target = str(g).split("?", 1)[0].partition("@")
        if g_area != area:
            continue
        for t in (g_target.split(",") if g_target else [""]):
            t = t.strip()
            if t in ("", "all") or (target and (target == t or target.startswith(t + "/"))):
                return True
    return False


def exact_positions(ctx, radio):
    """Whether places on that radio reach this plugin exactly (MeshFu blurs them to the grant, or takes them out)."""
    try:
        rows = [str(g) for g in ctx.granted() if str(g).startswith("positions:read")]
    except Exception:
        return False
    mine = [g for g in rows if g.partition("?")[0] in ("positions:read", "positions:read@all") or radio in g.partition("?")[0].partition("@")[2].split(",")]
    return bool(mine) and all("precision=" not in g or "precision=exact" in g for g in mine)


def meters(a_lat, a_lon, b_lat, b_lon):
    """The distance between two points near each other (a flat-earth rule is exact enough for "moved 30 m")."""
    dy = (b_lat - a_lat) * 111320.0
    dx = (b_lon - a_lon) * 111320.0 * math.cos(math.radians((a_lat + b_lat) / 2))
    return math.hypot(dx, dy)


def words(text, most):
    return " ".join(str(text or "").split())[:most]


class Link:
    def __init__(self, ctx, clock=time.time):
        self.ctx, self.now = ctx, clock
        self.far = {}                            # short id -> a device heard over the link, as last heard
        self.sent = {}                           # short id -> {"t", "lat", "lon"}: a local device as last sent
        self.gone = {}                           # short id -> when its device disconnected (lines: sent on after GONE_WAIT_S)
        self.waiting = deque()                   # chat lines waiting for their turn
        self.queue = deque()                     # TAK packets: (short id, uid) of the local devices whose position waits for its packet
        self.last = {"sent": None, "heard": None}
        self.note, self.note_in = "", ""         # why nothing goes out; what was wrong with something heard
        self.count = {"dropped": 0, "unread": 0, "compressed": 0}
        self.out_times, self.in_times = deque(maxlen=4000), deque(maxlen=4000)
        self.next_round, self.running = None, False
        self._learned = {}                       # radio -> a shorter longest text, after the radio refused one as too long
        self._seen, self._seen_in = deque(maxlen=200), deque(maxlen=200)      # ids of chat lines already taken: from here, from the mesh
        self._chat_at, self._tak_at, self._now_at, self._tidied = 0.0, 0.0, 0.0, clock()
        self._task, self._kicks, self._busy = None, set(), asyncio.Lock()
        self._db_lock = threading.RLock()        # the one database connection is used from MeshFu's loop and the routes
        with self._db_lock:
            ctx.db().execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
        self._conf = self._read()
        ctx.on("tak", lambda _radio, data: self._on_tak(data))
        ctx.on("message", lambda radio, data: self._on_message(radio, data))
        ctx.on("packet", lambda radio, data: self._on_packet(radio, data))

    # ---- settings
    def _read(self):
        with self._db_lock:
            row = self.ctx.db().execute("SELECT value FROM kv WHERE key='conf'").fetchone()
        try:
            saved = json.loads(row[0]) if row else {}
        except ValueError:
            saved = {}
        c = dict(DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS})
        if c["format"] not in FORMATS:
            c["format"] = "lines"
        return c

    def conf(self):
        return dict(self._conf)

    def set_conf(self, body):
        """Change the settings. A link on a channel that is not private is refused, in words; so is enabling a link
        that has no channel yet, and TAK packets on a radio that cannot send them."""
        if not isinstance(body, dict):
            raise LinkError("The settings could not be read.")
        c, was = self.conf(), self.conf()
        for k in ("on", "positions", "chat"):
            if k in body:
                c[k] = bool(body[k])
        if "minutes" in body:
            if body["minutes"] not in L.ROUNDS or isinstance(body["minutes"], bool):
                raise LinkError("Positions can be sent every 2, 5, 10, 15 or 30 minutes.")
            c["minutes"] = int(body["minutes"])
        if "most" in body:
            try:
                c["most"] = int(body["most"])
                assert MOST_RANGE[0] <= c["most"] <= MOST_RANGE[1] and not isinstance(body["most"], bool)
            except (TypeError, ValueError, AssertionError):
                raise LinkError("Devices per round must be a number from %d to %d." % MOST_RANGE)
        if "groups_out" in body:
            g = body["groups_out"]
            if isinstance(g, str):
                g = [x for x in g.split(",")]
            if not isinstance(g, list) or len(g) > GROUPS_OUT_MOST or any(not isinstance(x, str) or len(x.strip()) > GROUP_NAME_MOST for x in g):
                raise LinkError("Give the groups as names separated by commas, at most %d, each up to %d characters." % (GROUPS_OUT_MOST, GROUP_NAME_MOST))
            c["groups_out"] = [x for x in dict.fromkeys(" ".join(x.split()) for x in g) if x]
        if "group_in" in body:
            g = " ".join(str(body["group_in"] or "").split())
            if len(g) > GROUP_NAME_MOST:
                raise LinkError("A group's name is up to %d characters." % GROUP_NAME_MOST)
            c["group_in"] = g
        if "format" in body:
            if body["format"] not in FORMATS:
                raise LinkError("Choose a link format: text lines, or Meshtastic TAK packets.")
            c["format"] = body["format"]
        if "radio" in body or "channel" in body:
            radio, slot = str(body.get("radio", c["radio"]) or "")[:64], body.get("channel", c["channel"])
            if not radio:
                c.update(radio="", channel=None, fp="", name="")
            else:
                try:
                    c.update(self._chosen(radio, slot))
                except LinkError:
                    # the channel already chosen may have been opened or removed on the radio since: a link that is
                    # (being) disabled can still be saved with it; a new choice, or an enabled link, is refused
                    if c["on"] or (radio, slot) != (was["radio"], was["channel"]):
                        raise
        if c["format"] == "meshtastic" and (c["format"], c["radio"]) != (was["format"], was["radio"]) and not self.tak_packets(c["radio"]):
            raise LinkError("Meshtastic TAK packets need a Meshtastic radio that can send them. Choose such a radio, or the text lines format.")
        if c["on"]:
            if not c["radio"] or c["channel"] is None:
                raise LinkError("Choose a radio and one of its private channels before you enable the link.")
            ch, why = self._channel(c)
            if ch is None:
                raise LinkError(why)
        with self._db_lock:
            self.ctx.db().execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))
        self._conf = c
        moved = (c["radio"], c["fp"], c["channel"], c["format"]) != (was["radio"], was["fp"], was["channel"], was["format"])
        if moved or not c["on"]:
            self._forget_far()                   # their source has ended: off the devices' maps
            self.waiting.clear()
            self.gone.clear()
            self.queue.clear()
        if moved:
            self.sent.clear()
        if not (c["on"] and c["positions"]):
            self.next_round = None
            self.queue.clear()
        elif self.next_round is None or moved or c["minutes"] != was["minutes"]:
            self.next_round = self.now() + FIRST_S
        self.note = ""
        self._changed()
        return self.view()

    def _chosen(self, radio, slot):
        """A radio and one of its channels as the link: what is kept of it, or the reason it cannot be the link."""
        if radio not in [r.get("id") for r in self._radios()]:
            raise LinkError("That radio is not known here.")
        if isinstance(slot, bool) or not isinstance(slot, int):
            raise LinkError("Choose one of the radio's private channels.")
        row = next((r for r in self._channels(radio) if r.get("index") == slot), None)
        if row is None:
            raise LinkError("That radio has no channel in that slot.")
        if not row.get("private"):
            raise LinkError("\"%s\" is an open channel. The link needs a private channel: what goes over it is where your people are and what they write."
                            % (row.get("name") or row.get("title") or "Channel %d" % slot))
        return {"radio": radio, "channel": slot, "fp": str(row.get("fp") or ""), "name": str(row.get("name") or "")[:40]}

    # ---- what the radio says about itself
    def _radios(self):
        try:
            return [r for r in self.ctx.radios() or [] if isinstance(r, dict)]
        except Exception:
            return []

    def _channels(self, radio):
        try:
            return [r for r in self.ctx.channels(radio) or [] if isinstance(r, dict)]
        except Exception:
            return []

    def _channel(self, c):
        """The link's channel as the radio has it now: (row, None), or (None, why it cannot carry the link). It is found
        by the fingerprint of its key where the radio gives one, so a channel moved to another slot is followed and one
        whose key was changed is not; else by its slot."""
        if not c["radio"] or c["channel"] is None:
            return None, "Choose a radio and one of its private channels first."
        rows = self._channels(c["radio"])
        ch = next((r for r in rows if r.get("fp") == c["fp"]), None) if c["fp"] else next((r for r in rows if r.get("index") == c["channel"]), None)
        if ch is None:
            return None, "The link's channel is no longer on the radio, or its key was changed. Choose the channel again."
        if not ch.get("private"):
            return None, "The link's channel is open now, not private. Nothing is sent on it and nothing is read from it."
        return ch, None

    def tak_packets(self, radio):
        """Whether that radio can send Meshtastic's TAK packets: its driver lists send_tak among what it offers."""
        row = next((r for r in self._radios() if r.get("id") == radio), None) or {}
        return bool(radio) and "send_tak" in (row.get("extras") or [])

    def room(self, radio):
        """The longest text, in bytes, one message on that radio may be: what MeshFu says of the radio (max_text), 180
        when its driver does not say; less after the radio refused a message as too long (a station that identifies
        each message adds its call sign to the text)."""
        row = next((r for r in self._radios() if r.get("id") == radio), None) or {}
        try:
            told = int(row.get("max_text") or 0)
        except (TypeError, ValueError):
            told = 0
        limit = told if told > 0 else ASSUMED_TEXT
        return min(limit, self._learned.get(radio, limit))

    def _may_send(self, c):
        """Everything that must hold for one message or packet to go: (the channel's row, None) or (None, why not)."""
        if not c["on"]:
            return None, "The link is disabled."
        try:
            dark = bool(self.ctx.dark())
        except Exception:
            dark = True
        if dark:
            return None, "MeshFu is dark: nothing is sent."
        ch, why = self._channel(c)
        if ch is None:
            return None, why
        if c["format"] == "meshtastic":
            if not granted(self.ctx, "radios:control@" + c["radio"]):
                return None, "Sending TAK packets is not allowed yet. An administrator allows it in the Plugin manager (TAK over the mesh, Permissions…)."
            return ch, None
        if not granted(self.ctx, "messages:send@%s/channel/%s" % (c["radio"], ch.get("index"))):
            return None, "Sending is not allowed yet. An administrator allows it in the Plugin manager (TAK over the mesh, Permissions…)."
        if self.room(c["radio"]) < LEAST_TEXT:
            return None, "This radio's messages are too short to carry the link."
        return ch, None

    # ---- out
    def _went(self, what, **more):
        now = self.now()
        self.out_times.append(now)
        self.last["sent"] = dict(what, t=now, **more)
        self.note = ""
        return True

    async def _send(self, text, what, plain=False):
        """One text message onto the link's channel (format lines). No message leaves anywhere else, and everything is
        checked here again, each time. what: {"kind": "positions" | "chat" | "gone", ...}, for the page. plain: an
        ordinary chat line (no marker): it reads on the channel as a person would write it."""
        c = self.conf()
        ch, why = self._may_send(c)
        if ch is None:
            self.note = why
            return False
        marked = text.startswith(L.MARK) or plain
        if c["format"] != "lines" or not marked or not text.isascii() or len(text) > self.room(c["radio"]):
            return False
        try:
            await self.ctx.send(c["radio"], text, channel=ch["index"])
        except Exception as e:                   # refused by MeshFu's limits, the radio not connected, too long for it
            reason = str(e)[:160] or e.__class__.__name__
            if "too long" in reason.lower():     # longer on the air than here (a call sign was added): shorter from now on
                self._learned[c["radio"]] = max(LEAST_TEXT - 1, self.room(c["radio"]) - 24)
            self.note = "A message was not sent: %s" % reason
            return False
        return self._went(what, bytes=len(text))

    async def _send_tak(self, args, what):
        """One TAK packet onto the link's channel (format meshtastic). No packet leaves anywhere else, and everything is
        checked here again, each time. MeshFu refuses it while dark and counts it as an automatic message of that
        radio; the radio's driver refuses it on a channel that is not private, and when one went less than 3 s ago."""
        c = self.conf()
        ch, why = self._may_send(c)
        if ch is None:
            self.note = why
            return False
        if c["format"] != "meshtastic":
            return False
        self._tak_at = self.now()
        try:
            await self.ctx.call(c["radio"], "send_tak", channel=ch["index"], **args)
        except Exception as e:
            self.note = "A TAK packet was not sent: %s" % (str(e)[:160] or e.__class__.__name__)
            return False
        finally:
            self._tak_at = self.now()            # the pace counts from the end of every try, also a refused one
        return self._went(what)

    def _sendable(self, d, c=None):
        """Is that local device one whose positions and chat go over the link: in one of the chosen groups (as a member
        that sends), or any device when no group is chosen."""
        want = (c or self.conf()).get("groups_out") or []
        if not want:
            return True
        have = {str(x).casefold() for x in (d.get("groups_out") or [])}
        return any(w.casefold() in have for w in want)

    def _local(self):
        """The local devices that have said who they are: [(short id, device)]."""
        try:
            devs = self.ctx.tak_devices() or []
        except Exception:
            return []
        return [(L.short_id(d["uid"]), d) for d in devs[:LOCAL_MOST] if isinstance(d, dict) and d.get("uid")]

    def _state_of(self, sid, d, c, now):
        """Why a local device goes in the next round, or why not: none (no position), new, moved, again (three rounds
        ago), same."""
        if L.number(d.get("lat"), -90, 90) is None or L.number(d.get("lon"), -180, 180) is None:
            return "none"
        was = self.sent.get(sid)
        if was is None:
            return "new"
        if meters(was["lat"], was["lon"], float(d["lat"]), float(d["lon"])) > MOVED_M:
            return "moved"
        return "again" if now - was["t"] >= 3 * c["minutes"] * 60 - 5 else "same"

    async def round(self, everyone=False):
        """One round of positions: the devices that are due (everyone: all that have a position), the longest unsent
        first, at most the set number. As lines: sent now, in as few messages as possible; returns {"devices",
        "messages"}. As TAK packets: they become what waits to be sent, one packet at a time (what still waited from
        the round before is replaced: those devices are due again anyway); returns {"devices", "messages": 0, "queued"}."""
        c, now = self.conf(), self.now()
        out = {"devices": 0, "messages": 0}
        if not c["positions"]:
            return out
        ch, why = self._may_send(c)
        if ch is None:
            self.note = why
            return out
        due = []
        for sid, d in self._local():
            if not self._sendable(d, c):
                continue                         # not in a group chosen for the link
            state = self._state_of(sid, d, c, now)
            if state in ("new", "moved", "again") or (everyone and state == "same"):
                due.append(((self.sent.get(sid) or {"t": 0})["t"], sid, d))
        due.sort(key=lambda x: x[0])
        due = [(sid, d) for _, sid, d in due[:c["most"]]]
        if c["format"] == "meshtastic":
            self.queue = deque((sid, str(d["uid"])) for sid, d in due)
            self._changed()
            return {"devices": len(due), "messages": 0, "queued": len(due)}
        head = L.every(c["minutes"])
        for _attempt in range(3):                # again only when the radio turned out to take shorter messages
            if not due:
                break
            room = self.room(c["radio"])
            recs = [(sid, d, L.position(sid, d, room - len(L.MARK) - len(head))) for sid, d in due]
            recs = [r for r in recs if r[2]]
            again = False
            for text, idx in L.pack([r[2] for r in recs], room, head):
                if not await self._send(text, {"kind": "positions", "n": len(idx)}):
                    again = self.room(c["radio"]) < room
                    break                        # refused: the rest waits for the next round
                out["messages"] += 1
                for i in idx:
                    sid, d = recs[i][0], recs[i][1]
                    self.sent[sid] = {"t": now, "lat": float(d["lat"]), "lon": float(d["lon"])}
                    self.gone.pop(sid, None)
                    out["devices"] += 1
            if not again:
                break
            due = [(sid, d) for sid, d in due if (self.sent.get(sid) or {}).get("t") != now]
        self._changed()
        return out

    async def send_now(self):
        """An operator's "Send positions now": the local devices that have a position, moved or not (at most the set
        number, those sent longest ago first), and the timer starts over from here."""
        c, now = self.conf(), self.now()
        if not (c["on"] and c["positions"]):
            raise LinkError("Enable the link and sending positions first.")
        ch, why = self._may_send(c)
        if ch is None:
            raise LinkError(why)
        if now - self._now_at < NOW_GAP_S:
            left = max(1, math.ceil(NOW_GAP_S - (now - self._now_at)))
            raise LinkError("Positions were sent a moment ago. Try again in 1 second." if left == 1 else "Positions were sent a moment ago. Try again in %d seconds." % left)
        async with self._busy:
            self.note = ""
            self.next_round = now + c["minutes"] * 60
            out = await self.round(everyone=True)
            if out.get("queued"):
                await self._tak_turn(c, now)     # the first packet at once, if the radio's pace allows; the others follow
        if out["messages"] or (out.get("queued") and not self.note):
            self._now_at = now
        elif self.note:
            raise LinkError(self.note)
        return out

    def _drop_waiting(self, why):
        while self.waiting:
            self._not_sent(self.waiting.popleft(), why)

    async def _chat_turn(self, c, now):
        """Lines: the next waiting chat line, if its turn has come."""
        while self.waiting and now - self.waiting[0]["t"] > CHAT_KEEP_S:
            self._not_sent(self.waiting.popleft(), "it waited too long for its turn")
        if not self.waiting or now - self._chat_at < CHAT_GAP_S:
            return
        ch, why = self._may_send(c)
        if ch is None or not c["chat"]:          # nothing may go: none of them is kept for later
            self.note = why or self.note
            return self._drop_waiting("the link is not sending now")
        item = self.waiting[0]
        if item["to"] is None:                   # to everyone: plain text, as a person would write it on the channel
            text, _cut = L.plain_chat(item["name"], item["text"], self.room(c["radio"]))
            self._chat_at = now
            if text is None:
                self.waiting.popleft()
                return
            if await self._send(text, {"kind": "chat", "name": item["name"][:60]}, plain=True):
                self.waiting.popleft()
                self._changed()
            return
        rec, _cut = L.chat(item["from"], item["name"], item["text"], self.room(c["radio"]) - len(L.MARK), to=item["to"])
        self._chat_at = now                      # also when the radio refuses: the next try is a gap later, not at once
        if rec is None:
            self.waiting.popleft()
            return
        if await self._send(L.MARK + rec, {"kind": "chat", "name": item["name"][:60]}):
            self.waiting.popleft()
            self._changed()

    async def _gone_turn(self, c, now):
        """Lines: devices that disconnected and stayed away: one short record each, together in one message."""
        due = [sid for sid, t in self.gone.items() if now - t >= GONE_WAIT_S]
        if not due:
            return
        here = {sid for sid, _ in self._local()}
        ids = []
        for sid in due:
            del self.gone[sid]
            if sid not in here and self.sent.pop(sid, None) is not None:
                ids.append(sid)
        if not ids or not c["positions"]:
            return
        for text, idx in L.pack([L.gone(sid) for sid in ids], self.room(c["radio"]))[:2]:
            await self._send(text, {"kind": "gone", "n": len(idx)})
        self._changed()

    async def _tak_turn(self, c, now):
        """TAK packets: the next one, if the radio's pace allows it: a chat line whose turn has come, else the next
        position of the round. One packet for each call of this."""
        while self.waiting and now - self.waiting[0]["t"] > CHAT_KEEP_S:
            self._not_sent(self.waiting.popleft(), "it waited too long for its turn")
        if not (self.waiting or self.queue) or now - self._tak_at < TAK_GAP_S:
            return
        ch, why = self._may_send(c)
        if ch is None:                           # nothing may go: nothing is kept for later
            self.note = why
            self.queue.clear()
            return self._drop_waiting("the link is not sending now")
        if not c["chat"]:
            self._drop_waiting("the link is not sending now")
        if not c["positions"]:
            self.queue.clear()
        here = {str(d["uid"]): d for _, d in self._local()}
        if self.waiting and now - self._chat_at >= CHAT_GAP_S:
            item = self.waiting[0]
            to_uid = (self.far.get(item["to"]) or {}).get("uid") if item["to"] else None
            if item["to"] and not to_uid:
                return self._not_sent(self.waiting.popleft(), "that contact is no longer known here")
            self._chat_at = now                  # also when the radio refuses: the next try is a gap later
            d = here.get(item["uid"]) or {}
            args = {"callsign": item["name"] or item["uid"], "uid": item["uid"], "team": d.get("team") or None, "role": d.get("role") or None,
                    "text": item["text"], "to": to_uid, "message_id": item["mid"] or None}
            if await self._send_tak(args, {"kind": "chat", "name": item["name"][:60]}):
                self.waiting.popleft()
            return self._changed()
        while self.queue:
            sid, uid = self.queue[0]
            d = here.get(uid)
            if d is None or self._state_of(sid, d, c, now) == "none":
                self.queue.popleft()             # disconnected, or without a position, since the round was made
                continue
            args = {"callsign": words(d.get("callsign"), 60) or uid, "uid": uid, "lat": float(d["lat"]), "lon": float(d["lon"]),
                    "alt": L.number(d.get("alt"), -1000, 100000), "speed": L.number(d.get("speed"), 0, 2000), "course": L.number(d.get("course"), 0, 360),
                    "team": d.get("team") or None, "role": d.get("role") or None, "battery": L.number(d.get("battery"), 0, 100)}
            if await self._send_tak(args, {"kind": "position", "name": args["callsign"]}):
                self.queue.popleft()
                self.sent[sid] = {"t": now, "lat": args["lat"], "lon": args["lon"]}
            else:
                self.queue.clear()               # refused: the rest waits for the next round
            return self._changed()

    def due(self):
        """Whether the timer has something to do now (asked every second: nothing here leaves this process)."""
        now = self.now()
        return bool(self.waiting or self.gone or self.queue or (self.next_round is not None and now >= self.next_round) or now - self._tidied >= 60)

    async def tick(self):
        """What the timer does: chat lines whose turn has come, devices that stayed away, the next TAK packet, and a
        round of positions when it is time."""
        async with self._busy:
            c, now = self.conf(), self.now()
            if not c["on"]:
                self.waiting.clear()
                self.gone.clear()
                self.queue.clear()
                self.next_round = None
            else:
                if c["positions"] and self.next_round is not None and now >= self.next_round:
                    self.next_round = now + c["minutes"] * 60
                    await self.round()
                if c["format"] == "meshtastic":
                    self.gone.clear()            # this format has no word for "gone": the contact ends by itself
                    await self._tak_turn(c, now)
                else:
                    self.queue.clear()
                    await self._chat_turn(c, now)
                    await self._gone_turn(c, now)
            if now - self._tidied >= 60:
                self._tidy(now)

    def _tidy(self, now):
        self._tidied = now
        for sid in [k for k, r in self.far.items() if now - r["heard"] > FAR_KEEP_S]:
            del self.far[sid]
        if len(self.sent) > 2 * LOCAL_MOST:      # devices long gone without a word
            for sid, _ in sorted(self.sent.items(), key=lambda kv: kv[1]["t"])[:len(self.sent) - LOCAL_MOST]:
                del self.sent[sid]
        for times in (self.out_times, self.in_times):
            while times and now - times[0] > 3600:
                times.popleft()

    # ---- what the local devices do
    def _on_tak(self, data):
        if not isinstance(data, dict):
            return
        if data.get("what") == "chat":
            self._chat_from_device(data)
        elif data.get("what") == "gone" and data.get("uid") and self._conf["format"] == "lines":
            sid = L.short_id(data["uid"])
            if sid in self.sent and len(self.gone) < LOCAL_MOST:      # only a device the other server was told about
                self.gone[sid] = self.now()

    def _chat_from_device(self, data):
        """A line a local device said to everyone (to: None) or wrote to a contact this plugin made (to: its id). Lines
        between two local devices never come here: MeshFu does not give them to a plugin."""
        c = self.conf()
        who = data.get("from") if isinstance(data.get("from"), dict) else {}
        uid, name = str(who.get("uid") or ""), str(who.get("callsign") or "")
        text, to = words(data.get("text"), L.TEXT_MOST), data.get("to")
        if not uid or not text or (to is not None and not L.ID.match(str(to))):
            return
        mid = str(data.get("id") or "")[:80]
        if mid:
            if (uid, mid) in self._seen:
                return                           # the same line again (a device sends a line it is unsure of twice)
            self._seen.append((uid, mid))
        item = {"t": self.now(), "from": L.short_id(uid), "name": name, "to": str(to) if to is not None else None, "text": text, "uid": uid, "mid": mid}
        sender = next((d for _, d in self._local() if str(d.get("uid")) == uid), None)
        if sender is not None and not self._sendable(sender, c):
            return                               # a device not in a group chosen for the link: its lines stay here
        if not (c["on"] and c["chat"]):
            return self._not_sent(item, "sending chat over the mesh is disabled")
        if self._may_send(c)[0] is None:
            return self._not_sent(item, "the link is not sending now")
        if len(self.waiting) >= CHAT_WAITING:
            return self._not_sent(item, "too many lines are waiting")
        self.waiting.append(item)
        self._kick()

    def _not_sent(self, item, why):
        """A chat line that will not go out. Its writer is told when it was for one person; a line for everyone is
        counted only (every local device has it anyway)."""
        self.count["dropped"] += 1
        if item.get("to"):
            name = (self.far.get(item["to"]) or {}).get("name")
            try:
                self.ctx.tak_say("Not sent to %s over the mesh: %s." % (name, why) if name else "Not sent over the mesh: %s." % why, to=item["uid"])
            except Exception:
                pass

    def _kick(self):
        """Do the timer's work now instead of at the next second (a chat line should not wait for nothing)."""
        try:
            task = asyncio.get_running_loop().create_task(self._kicked())
        except RuntimeError:
            return                               # no loop here: the timer, or whoever called, does it
        self._kicks.add(task)
        task.add_done_callback(self._kicks.discard)

    async def _kicked(self):
        try:
            await self.tick()
        except Exception:
            self.ctx.log.exception("TAK over the mesh: a send round failed")

    # ---- in
    def _too_many(self, now):
        """More arriving than is read: a channel anyone with the key can write to must not keep this server busy."""
        if sum(1 for t in self.in_times if now - t < 60) < IN_PER_MINUTE:
            self.in_times.append(now)
            return False
        self.count["unread"] += 1
        self.note_in = ("More than %d TAK packets a minute arrived on the link: the rest were not read." if self._conf["format"] == "meshtastic"
                        else "More than %d messages a minute arrived on the link: the rest were not read.") % IN_PER_MINUTE
        return True

    def _on_message(self, radio_id, data):
        """A message MeshFu recorded (format lines). Only a channel message that a radio RECEIVED, on the link's radio
        and channel, starting with the marker, is read."""
        c = self.conf()
        if not c["on"] or c["format"] != "lines" or not radio_id or radio_id != c["radio"] or not isinstance(data, dict):
            return
        if data.get("direction") != "rx" or data.get("peer") is not None or data.get("channel") is None:
            return                               # never what this server sent, never a direct message
        text = str(data.get("text") or "")
        if not text.startswith(L.MARK):
            if L.other_version(text) is not None:
                self.note_in = "A message in a newer version of the link format was received and not read. Update this plugin."
            return
        ch, _why = self._channel(c)
        if ch is None or data.get("channel") != ch.get("index"):
            return                               # another channel, or the link's channel is gone or open
        now = self.now()
        if self._too_many(now):
            return
        self.take(L.parse(text) or [], words(data.get("from_name") or data.get("from_id") or "an unnamed node", 40), now)

    def take(self, records, via, now=None):
        """What one received line says, done. Returns how many records were used."""
        now = now or self.now()
        c = self.conf()
        local = self._local()
        mine = {sid for sid, _ in local} | set(self.sent) | set(self.gone)
        minutes = next((r["minutes"] for r in records if r["k"] == "I"), c["minutes"])
        used, first = 0, None
        for r in records:
            if r["k"] == "I" or r.get("id") in mine:      # a record about one of this server's own devices is never acted on
                continue
            try:
                done = None
                if r["k"] == "P" and self._far_position(r, via, minutes, now):
                    done = {"kind": "position", "name": r["name"] or r["id"]}
                elif r["k"] in ("C", "D") and self._far_chat(r, local, now):
                    done = {"kind": "chat", "name": r["name"] or r["id"]}
                elif r["k"] == "G" and r["id"] in self.far:
                    done = {"kind": "gone", "name": self.far.pop(r["id"])["name"]}
                    self.ctx.tak_drop(r["id"])
                if done:
                    used, first = used + 1, first or done
            except Exception as e:               # one record that cannot be shown does not stop the others
                self.note_in = "Something heard could not be shown: %s" % (str(e)[:140] or e.__class__.__name__)
        if used:
            self.last["heard"] = dict(first, more=used - 1, t=now, via=via)
            self._changed()
        return used

    def _on_packet(self, radio_id, data):
        """A packet MeshFu recorded (format meshtastic). Only a TAK packet that a radio RECEIVED on the link's radio and
        channel is read: info["tak"] is what the radio's driver made of it."""
        c = self.conf()
        if not c["on"] or c["format"] != "meshtastic" or not radio_id or radio_id != c["radio"] or not isinstance(data, dict):
            return
        tak = data["info"].get("tak") if isinstance(data.get("info"), dict) else None
        if data.get("dir") != "rx" or not isinstance(tak, dict):
            return                               # never what this server sent; and only TAK packets
        ch, _why = self._channel(c)
        if ch is None or data.get("channel") != ch.get("index"):
            return                               # another channel, or the link's channel is gone or open
        now = self.now()
        if self._too_many(now):
            return
        if tak.get("compressed"):                # its words are packed the way older radios in the TAK role pack them:
            self.in_times.pop()                  # it arrived, and was not read
            self.count["compressed"] += 1
            return self._changed()
        self.take_tak(tak, words(data.get("src") or "an unnamed node", 40), now)

    def take_tak(self, tak, via, now=None):
        """What one received TAK packet says, done: a position, or a chat line. True when it was used."""
        now = now or self.now()
        c = self.conf()
        uid = str(tak.get("uid") or "").strip()[:120]
        local = self._local()
        sid = L.short_id(uid)
        if not uid or any(str(d["uid"]) == uid for _, d in local):
            return False                         # no uid to know it by; or a device connected to this server: never shown as a far one
        name, done = words(tak.get("callsign"), L.NAME_MOST), None
        pos, chat = tak.get("position"), tak.get("chat")
        try:
            if isinstance(pos, dict):
                r = {"id": sid, "uid": uid, "name": name, "lat": L.number(pos.get("lat"), -90, 90), "lon": L.number(pos.get("lon"), -180, 180),
                     "alt": L.number(pos.get("alt"), -1000, 100000), "speed": L.number(pos.get("speed"), 0, 2000), "course": L.number(pos.get("course"), 0, 360),
                     "team": words(tak.get("team"), 30) or None, "role": words(tak.get("role"), 30) or None,
                     "battery": L.number(tak.get("battery"), 1, 100)}      # (0 is what a packet carries when the battery is not known)
                if r["lat"] is not None and r["lon"] is not None and self._far_position(r, via, c["minutes"], now):
                    done = {"kind": "position", "name": name or sid}
            elif isinstance(chat, dict):
                text, to, mid = words(chat.get("text"), L.TEXT_MOST), str(chat.get("to") or TAK_ROOM), str(chat.get("id") or "")
                if not text or (mid and (uid, mid) in self._seen_in):
                    return False                 # nothing said, or the same line a second time
                r = {"k": "C", "id": sid, "name": name, "text": text}
                if to != TAK_ROOM:               # for one device: only when it is connected here; any other is not ours to read
                    r = dict(r, k="D", to=next((s for s, d in local if str(d["uid"]) == to), None))
                if (r["k"] == "C" or r["to"]) and self._far_chat(r, local, now):
                    done = {"kind": "chat", "name": name or sid}
                    if mid:
                        self._seen_in.append((uid, mid))
        except Exception as e:
            self.note_in = "Something heard could not be shown: %s" % (str(e)[:140] or e.__class__.__name__)
        if done:
            self.last["heard"] = dict(done, more=0, t=now, via=via)
            self._changed()
        return bool(done)

    def _far_position(self, r, via, minutes, now):
        sid = r["id"]
        if sid not in self.far and len(self.far) >= FAR_MOST:
            for old in [k for k, row in self.far.items() if row["until"] <= now]:
                del self.far[old]                # no longer on the maps: they make room first
            if len(self.far) >= FAR_MOST:
                self.note_in = "More than %d devices were heard: the newest are not shown." % FAR_MOST
                return False
        stale = 3 * minutes * 60 + 60
        name = r["name"] or sid
        spec = {"name": name, "lat": r["lat"], "lon": r["lon"], "type": TYPE, "contact": True, "stale": stale,
                "remarks": ("By mesh radio, through the node %s." if r.get("uid") else "By mesh radio from another MeshFu server, through the node %s.") % via}
        for k in ("alt", "course", "speed", "battery", "team", "role"):
            if r.get(k) is not None:
                spec[k] = r[k]
        g = self.conf().get("group_in")
        if g:
            spec["groups"] = [g]                 # seen here only by the members of that group (who receive)
        try:
            self.ctx.tak_put(sid, **spec)
        except TypeError:
            spec.pop("groups", None)             # a MeshFu without groups: shown to everyone, as before
            self.ctx.tak_put(sid, **spec)
        self.far[sid] = {"id": sid, "uid": r.get("uid") or "", "name": name, "team": r.get("team") or "", "role": r.get("role") or "", "heard": now, "pos": now,
                         "via": via, "until": now + stale}
        return True

    def _far_chat(self, r, local, now):
        to_uid = None
        if r["k"] == "D":
            to_uid = next((d["uid"] for sid, d in local if sid == r["to"]), None)
            if to_uid is None:
                return False                     # for a device that is not here (another server's, or disconnected)
        row = self.far.get(r["id"])
        said = False
        if row and row["until"] > now:
            try:
                self.ctx.tak_say(r["text"], sender=r["id"], to=to_uid)
                said = True
            except ValueError:
                pass                             # its contact has ended meanwhile
        if not said:                             # not known (yet): from the server, with the name in front
            self.ctx.tak_say("%s: %s" % (r["name"] or r["id"], r["text"]), to=to_uid)
        if row:
            row["heard"] = now
        return True

    def _forget_far(self):
        for sid in list(self.far):
            try:
                self.ctx.tak_drop(sid)
            except Exception:
                pass
        self.far.clear()

    # ---- for the page
    def _changed(self):
        try:
            self.ctx.emit("changed", None)
        except Exception:
            pass

    def missing(self):
        """Abilities the settings need that an administrator has not allowed yet: a sentence for each."""
        c, out = self.conf(), []
        if not c["on"] or not c["radio"]:
            return out
        sending = c["positions"] or c["chat"]
        if c["format"] == "meshtastic":
            if not granted(self.ctx, "packets:read@" + c["radio"]):
                out.append("Reading TAK packets from the link's radio is not allowed yet (packets:read).")
            elif not exact_positions(self.ctx, c["radio"]):
                out.append("Reading the exact positions in TAK packets is not allowed yet (positions:read), so ATAK phones on the mesh are not shown.")
            if sending and not granted(self.ctx, "radios:control@" + c["radio"]):
                out.append("Sending TAK packets through the link's radio is not allowed yet (radios:control).")
            return out
        target = "@%s/channel/%s" % (c["radio"], c["channel"])
        if not granted(self.ctx, "messages:read" + target):
            out.append("Reading messages on the link's channel is not allowed yet (messages:read).")
        if sending and not granted(self.ctx, "messages:send" + target):
            out.append("Sending messages on the link's channel is not allowed yet (messages:send).")
        return out

    def view(self):
        c, now = self.conf(), self.now()
        ch, why = self._channel(c) if c["radio"] else (None, "")
        local = []
        for sid, d in self._local():
            was = self.sent.get(sid)
            local.append({"id": sid, "name": str(d.get("callsign") or "")[:60], "team": str(d.get("team") or "")[:30], "sent": was["t"] if was else None,
                          "state": self._state_of(sid, d, c, now)})
        try:
            dark = bool(self.ctx.dark())
        except Exception:
            dark = False
        return {"conf": c, "missing": self.missing(), "dark": dark,
                "state": {"channel": {"index": ch.get("index"), "name": ch.get("name") or ""} if ch else None, "problem": why or "", "note": self.note, "note_in": self.note_in,
                          "sent": self.last["sent"], "heard": self.last["heard"], "next": self.next_round,
                          "room": self.room(c["radio"]) if c["radio"] and c["format"] == "lines" else None,
                          "hour": {"sent": sum(1 for t in self.out_times if now - t < 3600), "heard": sum(1 for t in self.in_times if now - t < 3600)},
                          "waiting": len(self.waiting), "queued": len(self.queue), "dropped": self.count["dropped"], "unread": self.count["unread"],
                          "compressed": self.count["compressed"], "tak_packets": self.tak_packets(c["radio"])},
                "far": [{k: r[k] for k in ("id", "name", "team", "role", "heard", "pos", "via")} | {"shown": r["until"] > now} for r in list(self.far.values())],
                "local": local, "now": now}

    def choices(self):
        """The radios and their channels, for the settings: only a private channel can be chosen, and TAK packets
        only on a radio that can send them."""
        out = []
        for r in self._radios()[:100]:
            rid = str(r.get("id") or "")
            if rid:
                out.append({"id": rid, "label": str(r.get("label") or rid)[:60], "protocol": str(r.get("protocol") or ""), "tak_packets": "send_tak" in (r.get("extras") or []),
                            "channels": [{"index": ch.get("index"), "name": str(ch.get("name") or ch.get("title") or "")[:40], "private": bool(ch.get("private"))}
                                         for ch in self._channels(rid)[:64] if isinstance(ch.get("index"), int)]})
        return out

    # ---- life
    def start(self):
        c = self.conf()
        self.running = True
        if c["on"] and c["positions"] and self.next_round is None:
            self.next_round = self.now() + FIRST_S
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._timer())

    async def _timer(self):
        while self.running:
            await asyncio.sleep(1)
            if self.due():
                await self._kicked()

    def stop(self):
        """MeshFu stops, or the plugin was disabled (MeshFu then takes what it showed off the devices' maps itself)."""
        self.running = False
        for t in [self._task] + list(self._kicks):
            if t is not None:
                t.cancel()
        self._task = None
        self._kicks.clear()
        self.waiting.clear()
        self.gone.clear()
        self.queue.clear()
        self.far.clear()


def setup(ctx):
    viewer, operator, admin = ctx.need("viewer"), ctx.need("operator"), ctx.need("admin")
    link = Link(ctx)
    ctx.link = link                              # for tests
    ctx.on_start(link.start)
    ctx.on_stop(link.stop)

    @ctx.router.get("/api/tak-mesh")
    async def view(who=viewer):
        """The settings, the state of the link, the devices heard over it and the local devices."""
        return link.view()

    @ctx.router.get("/api/tak-mesh/choices")
    async def choices(who=admin):
        """The radios and their channels, to choose the link from."""
        return {"radios": link.choices()}

    @ctx.router.put("/api/tak-mesh")
    async def change(body: dict = Body(...), who=admin):
        """Change the settings: {on, radio, channel, format, positions, chat, minutes, most}."""
        try:
            out = link.set_conf(body)
        except LinkError as e:
            raise HTTPException(400, str(e))
        c = out["conf"]
        ctx.audit("link settings changed: %s, radio %s channel %s, format %s, positions %s, chat %s, every %d min, at most %d devices"
                  % ("enabled" if c["on"] else "disabled", c["radio"] or "-", c["channel"] if c["channel"] is not None else "-", c["format"],
                     "on" if c["positions"] else "off", "on" if c["chat"] else "off", c["minutes"], c["most"]), who.get("name"))
        return out

    @ctx.router.post("/api/tak-mesh/send")
    async def send_now(who=operator):
        """Send the positions of the local TAK devices now."""
        try:
            out = await link.send_now()
        except LinkError as e:
            raise HTTPException(400, str(e))
        ctx.audit("positions sent now: %d devices" % out["devices"], who.get("name"))
        return dict(out, view=link.view())
