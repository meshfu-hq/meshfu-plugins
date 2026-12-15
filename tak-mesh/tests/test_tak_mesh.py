"""TAK over the mesh: the line format both ways; nothing sent while off, while dark or on an open channel; positions
packed, and only moved devices sent again; what is heard shown to the TAK devices; chat both ways; the rate limits.
And the second format, Meshtastic's own TAK packets: what the radio's driver is asked to send, at what pace, what is
shown when it refuses, and what is made of the packets that arrive.

The TAK devices here are stand-ins: plain connections on this machine sending the events a TAK app sends. The only
radio a message is sent on is MeshFu's demo radio, which transmits nothing (its channel 0 is open, its channel 1,
"Hikers", is private). The rules of sending are also tried against a small stand-in for ctx, where the clock, the
radio's refusals and going dark can be set at will. The demo radio cannot send TAK packets, so that format is tried
against the stand-in only; the packets that "arrive" are made with Meshtastic's own protobufs and read by the
Meshtastic driver's own reader, so they have the shape real ones have."""
import asyncio, importlib.util, logging, os, socket, sqlite3, sys, time

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
H = {"Authorization": "Bearer tok"}
SEND = "messages:send?rate=lora:60/h,hf:12/h,ip:240/h,other:60/h"
ALL = ["messages:read", SEND, "packets:read", "positions:read@all?precision=exact", "radios:control"]


def _load():
    """The plugin's server package under a name of its own (as MeshFu loads it: its modules import each other)."""
    name = "mfp_tak_mesh_under_test"
    if name not in sys.modules:
        init = os.path.join(HERE, "server", "__init__.py")
        spec = importlib.util.spec_from_file_location(name, init, submodule_search_locations=[os.path.dirname(init)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


M = _load()
L = M.L


# ---------------------------------------------------------------------------------------------------- the lines
def dev(uid, name, lat=44.5, lon=-72.5, **more):
    return dict({"uid": uid, "callsign": name, "team": "Cyan", "role": "Team Member", "battery": 87, "lat": lat, "lon": lon, "alt": 400.0, "course": 12.6, "speed": 1.2}, **more)


def test_the_line_format_both_ways():
    sid = L.short_id("ANDROID-0123456789abcdef")
    assert L.ID.match(sid) and sid == L.short_id("ANDROID-0123456789abcdef") != L.short_id("ANDROID-0123456789abcdee") and "0123" not in sid
    rec = L.position(sid, dev("ANDROID-0123456789abcdef", "Ridge One"), 200)
    assert rec == "P%s,Ridge One,44.50000,-72.50000,a400,tC,c13,s1.2,b87;" % sid
    line = L.MARK + L.every(5) + rec
    assert line.startswith("MFT1 I5;P") and line.isascii()
    got = L.parse(line)
    assert got[0] == {"k": "I", "minutes": 5}
    assert got[1] == {"k": "P", "id": sid, "name": "Ridge One", "lat": 44.5, "lon": -72.5, "alt": 400.0, "team": "Cyan", "role": None, "course": 13.0, "speed": 1.2, "battery": 87.0}
    # a line written by hand, as the top of the server file describes it
    hand = L.parse("MFT1 I10;Pabcdef,Far Charlie,44.61234,-72.40000,a310,tB,rL,c90,s2.5,b64;Gq7m2xy;Cabcdef,Far Charlie,all well, moving on;Dabcdef,Far Charlie,k3f7ab,for you;")
    assert [r["k"] for r in hand] == ["I", "P", "G", "C", "D"] and hand[0]["minutes"] == 10
    assert (hand[1]["team"], hand[1]["role"], hand[1]["lat"], hand[1]["lon"], hand[1]["alt"], hand[1]["course"], hand[1]["speed"], hand[1]["battery"]) == ("Blue", "Team Lead", 44.61234, -72.4, 310.0, 90.0, 2.5, 64.0)
    assert hand[2] == {"k": "G", "id": "q7m2xy"} and hand[3]["text"] == "all well, moving on" and hand[4] == {"k": "D", "id": "abcdef", "name": "Far Charlie", "to": "k3f7ab", "text": "for you"}
    # every team and role of TAK's own goes as one letter and comes back; any other is written out
    for name in L.TEAMS.values():
        r = L.position(sid, dev("u", "N", team=name, role="Medic"), 200)
        assert ",t%s," % {v: k for k, v in L.TEAMS.items()}[name] in r and L.parse(L.MARK + r)[0]["team"] == name and L.parse(L.MARK + r)[0]["role"] == "Medic"
    for name in L.ROLES.values():
        assert L.parse(L.MARK + L.position(sid, dev("u", "N", role=name), 200))[0]["role"] == (None if name == "Team Member" else name)
    own = L.parse(L.MARK + L.position(sid, dev("u", "N", team="Search, East", role="Q"), 200))[0]
    assert (own["team"], own["role"]) == ("Search, East", "Q")
    # nothing known but the place: nothing but the place
    bare = L.position(sid, {"callsign": "Bare", "lat": -1.5, "lon": 179.99999, "alt": None, "team": "", "role": None, "course": None, "speed": None, "battery": None}, 200)
    assert bare == "P%s,Bare,-1.50000,179.99999;" % sid and L.parse(L.MARK + bare)[0]["alt"] is None
    assert L.position(sid, {"callsign": "No place", "lat": None, "lon": None}, 200) is None and L.position(sid, dev("u", "N", lat=91), 200) is None


def test_names_and_words_are_escaped_and_cannot_add_records():
    sid, other = L.short_id("a"), L.short_id("b")
    name = "Zoë, Team;2 100%|~{"
    rec = L.position(sid, dev("a", name), 300)
    body = rec[len("P" + sid + ","):rec.index(",44.5")]
    assert rec.isascii() and not set(body) & set(",;|~{") and "%2C" in body and "%3B" in body and "%25" in body and "%C3%AB" in body
    assert L.parse(L.MARK + rec)[0]["name"] == name
    # a callsign that tries to be a record of its own stays a name
    sly = L.parse(L.MARK + L.position(sid, dev("a", "X;G%s;P%s,Y,1,2" % (other, other)), 300))
    assert len(sly) == 1 and sly[0]["k"] == "P" and sly[0]["name"].startswith("X;G")
    line, cut = L.chat(sid, "Zoë", "50% done; back at 5, bring ~10 {more}\nsecond line  here", 300)
    assert not cut and line.isascii() and L.parse(L.MARK + line) == [{"k": "C", "id": sid, "name": "Zoë", "text": "50% done; back at 5, bring ~10 {more} second line here"}]
    assert L.parse("MFT1 C%s,N,one%%0Atwo%%00three%%7F;" % sid)[0]["text"] == "one two three"          # no line breaks or control codes come through
    assert L.parse("MFT1 C%s,N,100%% sure %%ZZ;" % sid)[0]["text"] == "100% sure %ZZ"                 # a stray percent sign is just that


def test_cutting_to_length():
    sid = L.short_id("a")
    d = dev("a", "Ridge One")
    full = L.position(sid, d, 200)
    for room in range(len(full), 20, -1):                                           # ever less room: never longer than allowed, always readable
        rec = L.position(sid, d, room)
        if rec is None:
            assert room < len("P%s,,44.50000,-72.50000;" % sid)
            continue
        assert len(rec) <= room and rec.endswith(";")
        got = L.parse(L.MARK + rec)[0]
        assert (got["lat"], got["lon"]) == (44.5, -72.5) and "Ridge One".startswith(got["name"])
    assert L.position(sid, d, 40) == "P%s,Ridge One,44.50000,-72.50000;" % sid      # the place stays, what else is known goes first
    assert L.position(sid, d, 44) == "P%s,Ridge One,44.50000,-72.50000,a400;" % sid
    words = "Meet at the old barn by the river and bring the spare batteries for the handhelds, " * 4
    for room in (60, 100, 175):
        rec, cut = L.chat(sid, "Ridge One", words, room)
        assert cut and len(rec) <= room and rec.endswith("...;")
        assert words.startswith(L.parse(L.MARK + rec)[0]["text"][:-3])
    rec, cut = L.chat(sid, "Ridge One", "é" * 100, 60, to=L.short_id("b"))          # never half a character, never half an escape
    got = L.parse(L.MARK + rec)[0]
    assert cut and len(rec) <= 60 and got["k"] == "D" and got["to"] == L.short_id("b") and set(got["text"][:-3]) == {"é"}
    assert L.chat(sid, "Ridge One", "short", 200) == ("C%s,Ridge One,short;" % sid, False)
    assert L.chat(sid, "Ridge One", "words", 12) == (None, False) and L.chat(sid, "N", "   ", 200) == (None, False)
    rec, cut = L.chat(sid, "名前がとても長い端末です", "words that still get through", 60)          # a name that takes most of the room gives way to the words
    got = L.parse(L.MARK + rec)[0]
    assert len(rec) <= 60 and rec.isascii() and "名前がとても長い端末です".startswith(got["name"]) and got["text"].startswith("words that")
    long_name = L.position(sid, dev("a", "名前がとても長い端末です"), 80)
    assert len(long_name) <= 80 and L.parse(L.MARK + long_name)[0]["lat"] == 44.5 and "名前がとても長い端末です".startswith(L.parse(L.MARK + long_name)[0]["name"])


def test_reading_takes_only_what_is_whole_and_known():
    sid = L.short_id("a")
    rec = L.position(sid, dev("a", "Ridge One"), 200)
    line = L.MARK + rec + L.gone(L.short_id("b"))
    whole = L.parse(line)
    assert len(whole) == 2
    assert L.parse(line + " de N0CALL") == whole                                      # a call sign added by a station under a license
    assert L.parse(line[:-4]) == whole[:1]                                          # cut on the way: the record that is not whole is not read
    assert L.parse(L.MARK + "Zsomething new;" + rec + "P%s,Bad,north,west;" % sid + "Gnot-an-id;I7;") == whole[:1]
    odd = L.parse(L.MARK + rec[:-1] + ",x9,q,,a99999999,bfull,b200,c-4,tZ;")[0]       # fields it does not know, or whose value cannot be
    assert odd == whole[0]
    assert L.parse("MFT1 P%s,N,44.5,-72.5,b101,s-1,c361,a200000;" % sid)[0] == {"k": "P", "id": sid, "name": "N", "lat": 44.5, "lon": -72.5, "alt": None, "team": None, "role": None, "course": None, "speed": None, "battery": None}
    for not_ours in ("", "hello all", "mft1 " + rec, " MFT1 " + rec, "MFT2 " + rec, "»TAK Alpha: MFT1 " + rec):
        assert L.parse(not_ours) is None
    assert L.other_version("MFT2 " + rec) == 2 and L.other_version(line) is None and L.other_version("MFTX ") is None
    assert L.parse(L.MARK) == [] and L.parse(L.MARK + "é;" + rec) == whole[:1]
    assert len(L.parse(L.MARK + L.gone(sid) * 100)) == L.RECORDS_MOST                # bounded


def test_packing_into_few_messages():
    recs = [L.position(L.short_id("u%d" % i), dev("u%d" % i, "Unit %d" % i), 170) for i in range(7)]
    out = L.pack(recs, 180, L.every(5))
    assert len(out) == 3 and all(len(text) <= 180 and text.startswith("MFT1 I5;P") for text, _ in out)
    assert sorted(i for _, idx in out for i in idx) == list(range(7))
    assert sum(len(L.parse(text)) - 1 for text, _ in out) == 7
    mixed = ["G%s;" % L.short_id("g%d" % i) for i in range(5)] + recs[:2]
    assert len(L.pack(mixed, 100)) == 2                                             # short ones fill the room the long ones leave
    assert L.pack(["P" + "x" * 300 + ";"], 180) == [] and L.pack([], 180) == []


# -------------------------------------------------------------------------- the rules, against a stand-in for ctx
class Refused(Exception):
    pass


class Ctx:
    """What the plugin uses of MeshFu, and no more: one radio "r1" whose slot 0 is open and slot 1 private."""

    def __init__(self, path):
        self.conn = sqlite3.connect(os.path.join(str(path), "p.db"), check_same_thread=False, isolation_level=None)
        self.chans = [{"index": 0, "name": "", "title": "Public", "private": False, "fp": "f-open"}, {"index": 1, "name": "Family", "private": True, "fp": "f-family"}]
        self.grants = ["radios:read", "tak:read", "tak:write", "messages:read", SEND, "packets:read", "positions:read@all?precision=exact", "radios:control"]
        self.devices, self.is_dark, self.max_text, self.extras, self.most_bytes, self.fail = [], False, None, [], None, None
        self.sent, self.calls, self.tries, self.puts, self.drops, self.says, self.handlers = [], [], 0, [], [], [], {}
        self.clock = time.time
        self.log = logging.getLogger("tak-mesh-test")

    def db(self): return self.conn
    def on(self, event, fn): self.handlers[event] = fn
    def on_start(self, fn): pass
    def on_stop(self, fn): pass
    def dark(self): return self.is_dark
    def granted(self): return list(self.grants)
    def radios(self): return [{"id": "r1", "protocol": "demo", "label": "Radio one", "state": "connected", "extras": list(self.extras), "max_text": self.max_text}]
    def channels(self, radio): return [dict(c) for c in self.chans] if radio == "r1" else []
    def tak_devices(self): return [dict(d) for d in self.devices]
    def tak_put(self, id, **spec): self.puts.append((id, spec)); return {"uid": "meshfu-tak-mesh-" + id}
    def tak_drop(self, id): self.drops.append(id); return True
    def tak_say(self, text, sender=None, to=None): self.says.append((text, sender, to)); return 1
    def emit(self, kind, data=None): pass
    def audit(self, text, who=None): pass

    async def send(self, radio, text, channel=0, peer=None):
        if self.is_dark:
            raise AssertionError("asked to send while dark")
        if self.fail:
            raise self.fail
        if self.most_bytes and len(text.encode()) > self.most_bytes:
            raise Refused("That message is too long for one packet (%d bytes maximum)." % self.most_bytes)
        self.sent.append((radio, channel, peer, text))

    async def call(self, radio, method, **args):
        """One of the radio driver's own methods: here only send_tak, kept with the time it was asked for."""
        if self.is_dark:
            raise AssertionError("asked to send while dark")
        self.tries += 1
        if self.fail:
            raise self.fail
        self.calls.append((radio, method, args, self.clock()))
        return {"bytes": 60, "kind": "chat" if args.get("text") else "position"}


class Bare:
    def __init__(self, path, **conf):
        self.ctx, self.t = Ctx(path), [1_800_000_000.0]
        self.ctx.clock = lambda: self.t[0]
        self.link = M.Link(self.ctx, clock=lambda: self.t[0])
        if conf:
            self.link.set_conf(dict({"on": True, "radio": "r1", "channel": 1}, **conf))
            self.link.next_round = None                                             # rounds are asked for by the test

    def run(self, coro):
        return asyncio.run(coro)

    def texts(self):
        return [t for _r, _c, _p, t in self.ctx.sent]

    def records(self, kind=None):
        return [r for t in self.texts() for r in (L.parse(t) or []) if kind is None or r["k"] == kind]

    def tak(self, **data):
        self.ctx.handlers["tak"](None, data)

    def hear(self, text, channel=1, direction="rx", radio="r1", name="Relay Hill", **more):
        self.ctx.handlers["message"](radio, dict({"direction": direction, "channel": channel, "peer": None, "text": text, "from_id": "!00aa11bb", "from_name": name}, **more))

    def packet(self, ev, radio="r1"):
        self.ctx.handlers["packet"](radio, ev)

    def ticks(self, seconds):
        """The timer, once a second for so long."""
        for _ in range(seconds):
            self.t[0] += 1
            self.run(self.link.tick())


def said(uid, name, words, to=None, mid=None):
    return {"what": "chat", "to": to, "from": {"uid": uid, "callsign": name}, "text": words, "id": mid or "m-%s" % abs(hash(words)), "room": "All Chat Rooms"}


def test_everything_is_off_until_set_and_settings_are_checked(tmp_path):
    b = Bare(tmp_path)
    link, ctx = b.link, b.ctx
    assert link.conf() == {"on": False, "radio": "", "channel": None, "fp": "", "name": "", "format": "lines", "positions": False, "chat": False, "minutes": 5, "most": 12,
                           "groups_out": [], "group_in": ""}
    ctx.devices = [dev("ANDROID-a", "Ridge One")]
    b.tak(**said("ANDROID-a", "Ridge One", "hello all"))
    b.hear("MFT1 Pabcdef,Far Charlie,44.6,-72.4;")
    b.run(link.tick()); b.run(link.round()); b.run(link.round(everyone=True))
    assert ctx.sent == [] and ctx.puts == [] and ctx.says == [] and not link.waiting
    with pytest.raises(M.LinkError, match="Enable the link and sending positions first"):
        b.run(link.send_now())
    for body, words in (({"on": True}, "Choose a radio and one of its private channels"),
                        ({"radio": "r1", "channel": 0}, "\"Public\" is an open channel. The link needs a private channel"),
                        ({"radio": "r1", "channel": 7}, "no channel in that slot"),
                        ({"radio": "r1"}, "Choose one of the radio's private channels"),
                        ({"radio": "r9", "channel": 1}, "not known here"),
                        ({"minutes": 3}, "every 2, 5, 10, 15 or 30 minutes"), ({"minutes": "5"}, "every 2, 5"), ({"most": 0}, "Devices per round must be a number from 1 to 40"),
                        ({"most": 41}, "from 1 to 40"), ({"most": "many"}, "from 1 to 40"), ({"format": "morse"}, "Choose a link format")):
        with pytest.raises(M.LinkError, match=words):
            link.set_conf(body)
    assert link.conf()["radio"] == "" and link.conf()["on"] is False                # a refused change changes nothing
    v = link.set_conf({"radio": "r1", "channel": 1, "minutes": 10, "most": 3})
    assert v["conf"] == {"on": False, "radio": "r1", "channel": 1, "fp": "f-family", "name": "Family", "format": "lines", "positions": False, "chat": False, "minutes": 10, "most": 3,
                         "groups_out": [], "group_in": ""}
    b.run(link.tick()); b.run(link.round())
    assert ctx.sent == []                                                           # a channel chosen is not a link enabled
    link.set_conf({"on": True})
    b.tak(**said("ANDROID-a", "Ridge One", "hello again"))
    b.run(link.tick()); b.run(link.round())
    assert ctx.sent == [] and link.next_round is None                               # the link enabled: still neither positions nor chat
    with pytest.raises(M.LinkError, match="before you enable the link"):
        link.set_conf({"radio": ""})                                                # an enabled link cannot lose its channel
    link.set_conf({"on": False, "radio": ""})                                       # disabled, and the channel forgotten
    assert (link.conf()["radio"], link.conf()["channel"], link.conf()["fp"]) == ("", None, "")
    with pytest.raises(M.LinkError):
        link.set_conf({"on": True})
    assert M.Link(ctx).conf() == link.conf() != M.DEFAULTS                          # kept in the plugin's own database


def test_nothing_is_sent_while_off_dark_or_on_an_open_channel(tmp_path):
    b = Bare(tmp_path, positions=True, chat=True)
    link, ctx = b.link, b.ctx
    ctx.devices = [dev("ANDROID-a", "Ridge One"), dev("ANDROID-b", "Ridge Two", lat=44.51)]
    assert b.run(link.round()) == {"devices": 2, "messages": 1} and len(ctx.sent) == 1 and ctx.sent[0][:3] == ("r1", 1, None)

    def try_everything():
        """A round, a forced round, a line for everyone, a line for a far contact, a device leaving: all at once."""
        before = len(ctx.sent)
        for d in ctx.devices:
            d["lat"] += 0.01                                                        # every device has moved
        b.tak(**said("ANDROID-a", "Ridge One", "anyone there %d" % b.t[0]))
        b.tak(**said("ANDROID-a", "Ridge One", "for you %d" % b.t[0], to="abcdef"))
        away = ctx.devices.pop()                                                    # Ridge Two disconnects, and stays away for two minutes
        b.tak(what="gone", uid="ANDROID-b", callsign="Ridge Two")
        b.run(link.round()); b.run(link.round(everyone=True))
        for _ in range(4):
            b.t[0] += 31
            b.run(link.tick())
        ctx.devices.append(away)
        link.next_round = b.t[0] - 1                                                # and the timer says a round is due
        b.run(link.tick())
        link.next_round = None
        try:
            b.run(link.send_now())
        except M.LinkError as e:
            why = str(e)
        else:
            why = ""
        return len(ctx.sent) - before, why

    ctx.is_dark = True                                                              # dark (the stand-in fails the test if it is even asked to send)
    assert try_everything() == (0, "MeshFu is dark: nothing is sent.") and link.view()["dark"] is True
    ctx.is_dark = False
    ctx.chans[1]["private"] = False                                                 # the channel was opened up on the radio
    n, why = try_everything()
    assert n == 0 and "open now, not private" in why and "open now" in link.view()["state"]["problem"]
    ctx.chans[1]["private"] = True
    ctx.chans[1]["fp"] = "f-other-key"                                              # its key was changed: it is not the channel that was chosen
    n, why = try_everything()
    assert n == 0 and "no longer on the radio" in why
    ctx.chans[1]["fp"] = "f-family"
    ctx.chans[1]["index"], ctx.chans[0]["index"] = 0, 1                             # the open channel now sits in the link's old slot, the link's own moved
    n, why = try_everything()
    assert n > 0 and why == "" and {c for _r, c, _p, _t in ctx.sent[-n:]} == {0}     # followed by its key, never the open one in its old slot
    ctx.chans[1]["index"], ctx.chans[0]["index"] = 1, 0
    del ctx.chans[1]                                                                # removed from the radio
    assert try_everything()[0] == 0
    ctx.chans.append({"index": 1, "name": "Family", "private": True, "fp": "f-family"})
    ctx.grants.remove(SEND)                                                         # sending not allowed (yet, or any more)
    n, why = try_everything()
    assert n == 0 and "not allowed yet" in why and any("messages:send" in m for m in link.view()["missing"])
    ctx.grants.append(SEND)
    link.set_conf({"on": False})                                                    # the link disabled
    n, why = try_everything()
    assert n == 0 and "Enable the link" in why
    link.set_conf({"on": True, "positions": False, "chat": False}); link.next_round = None
    assert try_everything()[0] == 0                                                 # enabled, but neither positions nor chat
    link.set_conf({"positions": True}); link.next_round = None
    b.run(link.round())                                                             # (so that the other server knows both devices)
    b.t[0] += 60
    n, why = try_everything()
    assert n > 0 and why == ""
    assert {r["k"] for t in b.texts()[-n:] for r in (L.parse(t) or [])} == {"I", "P", "G"}   # positions and "gone" only: no chat line went
    # an open channel can never be saved as the link, whatever else is sent along
    for body in ({"on": True, "radio": "r1", "channel": 0, "positions": True}, {"on": False, "radio": "r1", "channel": 0}, {"radio": "r1", "channel": True}, {"radio": "r1", "channel": "1"}):
        with pytest.raises(M.LinkError, match="open channel|Choose one of the radio's private channels"):
            link.set_conf(body)
    assert link.conf()["channel"] == 1
    # the link's own channel was opened on the radio: the link cannot stay enabled, but it can be saved disabled
    ctx.chans[1]["private"] = False
    with pytest.raises(M.LinkError, match="\"Family\" is an open channel"):
        link.set_conf({"on": True, "radio": "r1", "channel": 1})
    with pytest.raises(M.LinkError, match="open now, not private"):
        link.set_conf({"minutes": 10})                                              # (any change while it is enabled says so)
    assert link.set_conf({"on": False, "radio": "r1", "channel": 1, "positions": False})["conf"]["on"] is False
    with pytest.raises(M.LinkError, match="is an open channel"):
        link.set_conf({"on": True, "radio": "r1", "channel": 1})
    ctx.chans[1].update(private=True, fp="f-new-key")                               # private again under a new key: chosen again, it is the link
    assert link.set_conf({"on": True, "radio": "r1", "channel": 1})["conf"]["fp"] == "f-new-key"
    assert all(t.isascii() and len(t) <= 180 for t in b.texts())     # positions in MFT1; chat to everyone as plain text


def test_positions_are_packed_and_only_moved_devices_go_again(tmp_path):
    b = Bare(tmp_path, positions=True)
    link, ctx = b.link, b.ctx
    ctx.devices = [dev("ANDROID-%d" % i, "Unit %d" % i, lat=44.5 + i * 0.01) for i in range(7)] + [dev("ANDROID-nofix", "No Fix", lat=None, lon=None)]
    ids = [L.short_id(d["uid"]) for d in ctx.devices]
    assert b.run(link.round()) == {"devices": 7, "messages": 3}                      # seven positions of about 55 bytes: three messages of 180, not seven
    assert all(len(t) <= 180 and t.startswith("MFT1 I5;P") for t in b.texts())
    assert sorted(r["id"] for r in b.records("P")) == sorted(ids[:7]) and ids[7] not in " ".join(b.texts())
    assert {r["name"]: (r["lat"], r["team"], r["battery"]) for r in b.records("P")}["Unit 3"] == (44.53, "Cyan", 87.0)
    assert {r["state"] for r in link.view()["local"]} == {"same", "none"} and link.view()["state"]["hour"]["sent"] == 3
    ctx.sent.clear()
    b.t[0] += 300
    assert b.run(link.round()) == {"devices": 0, "messages": 0} and ctx.sent == []    # nobody moved: nothing goes
    ctx.devices[2]["lat"] += 0.0005                                                 # about 55 m
    ctx.devices[4]["lat"] += 0.0001                                                 # about 11 m: not worth a message
    ctx.devices[7].update(lat=44.9, lon=-72.9)                                      # and the last one has a position now
    assert {r["name"]: r["state"] for r in link.view()["local"]}["Unit 2"] == "moved"
    b.t[0] += 300
    assert b.run(link.round()) == {"devices": 2, "messages": 1}
    assert sorted(r["name"] for r in b.records("P")) == ["No Fix", "Unit 2"]
    ctx.sent.clear()
    b.t[0] += 300                                                                   # three rounds after the first: the six last sent then go again
    assert b.run(link.round()) == {"devices": 6, "messages": 2}
    assert sorted(r["name"] for r in b.records("P")) == ["Unit 0", "Unit 1", "Unit 3", "Unit 4", "Unit 5", "Unit 6"]
    ctx.sent.clear()
    b.t[0] += 300
    assert b.run(link.round()) == {"devices": 0, "messages": 0}                      # the two sent a round ago wait for their third
    b.t[0] += 300
    assert b.run(link.round()) == {"devices": 2, "messages": 1} and sorted(r["name"] for r in b.records("P")) == ["No Fix", "Unit 2"]


def test_at_most_the_set_number_in_a_round_the_longest_unsent_first(tmp_path):
    b = Bare(tmp_path, positions=True, most=3)
    link, ctx = b.link, b.ctx
    ctx.devices = [dev("ANDROID-%d" % i, "Unit %d" % i, lat=44.5 + i * 0.01) for i in range(8)]
    seen = []
    for _ in range(3):
        ctx.sent.clear()
        out = b.run(link.round())
        seen.append(sorted(r["name"] for r in b.records("P")))
        assert out["messages"] == 1 and out["devices"] == len(seen[-1]) <= 3
        b.t[0] += 60
    assert [len(s) for s in seen] == [3, 3, 2] and sorted(sum(seen, [])) == ["Unit %d" % i for i in range(8)]      # everyone once before anyone twice
    ctx.sent.clear()
    assert b.run(link.round(everyone=True))["devices"] == 3 and sorted(r["name"] for r in b.records("P")) == seen[0]  # "now": the ones sent longest ago


def test_the_timer_sends_a_round_when_it_is_due(tmp_path):
    b = Bare(tmp_path, positions=True, minutes=2)
    link, ctx = b.link, b.ctx
    ctx.devices = [dev("ANDROID-a", "Ridge One")]
    link.set_conf({"minutes": 10})                                                  # saving starts the timer: the first round soon, then every ten minutes
    assert link.next_round == b.t[0] + M.FIRST_S and not link.due()
    b.run(link.tick())
    assert ctx.sent == []
    b.t[0] += M.FIRST_S
    assert link.due()
    b.run(link.tick())
    assert len(ctx.sent) == 1 and b.texts()[0].startswith("MFT1 I10;P") and link.next_round == b.t[0] + 600
    ctx.devices[0]["lat"] += 0.01
    b.t[0] += 599
    b.run(link.tick())
    assert len(ctx.sent) == 1
    b.t[0] += 1
    b.run(link.tick())
    assert len(ctx.sent) == 2


def test_how_long_a_message_may_be(tmp_path):
    b = Bare(tmp_path, positions=True, chat=True)
    link, ctx = b.link, b.ctx
    ctx.devices = [dev("ANDROID-%d" % i, "Unit %d" % i, lat=44.5 + i * 0.01) for i in range(6)]
    assert link.room("r1") == 180                                                   # the radio's driver does not say: 180 bytes
    ctx.max_text = 140                                                              # MeshFu says what this radio carries (ctx.radios(), max_text)
    assert link.room("r1") == 140 and link.view()["state"]["room"] == 140
    assert b.run(link.round()) == {"devices": 6, "messages": 3} and all(len(t) <= 140 for t in b.texts())
    assert sorted(r["name"] for r in b.records("P")) == ["Unit %d" % i for i in range(6)]
    # a station that adds its call sign to every message: the radio refuses what would have fitted, and the link writes shorter from then on
    ctx.sent.clear(); ctx.max_text, ctx.most_bytes = 200, 160
    for d in ctx.devices:
        d["lat"] += 0.01
    b.t[0] += 60
    assert b.run(link.round()) == {"devices": 6, "messages": 3} and link.room("r1") == 152 and all(len(t) <= 160 for t in b.texts())
    assert sorted(r["name"] for r in b.records("P")) == ["Unit %d" % i for i in range(6)]
    ctx.sent.clear(); ctx.most_bytes = None
    ctx.max_text = 100
    assert link.room("r1") == 100
    b.tak(**said("ANDROID-0", "Unit 0", "word " * 80))
    b.run(link.tick())
    assert len(ctx.sent) == 1 and len(b.texts()[0]) <= 100 and b.texts()[0].endswith("...") and b.texts()[0].startswith("Unit 0: ")
    ctx.max_text = 30                                                               # too short for anything
    for d in ctx.devices:
        d["lat"] += 0.01
    ctx.sent.clear()
    assert b.run(link.round()) == {"devices": 0, "messages": 0} and ctx.sent == [] and "too short" in link.note
    assert ctx.calls == [] and ctx.tries == 0                                       # lines are text messages: the radio's driver is never asked for a TAK packet


def test_chat_goes_out_one_line_every_ten_seconds(tmp_path):
    b = Bare(tmp_path, chat=True)
    link, ctx = b.link, b.ctx
    a = L.short_id("ANDROID-a")
    ctx.devices = [dev("ANDROID-a", "Ridge One"), dev("ANDROID-b", "Ridge Two")]
    for i in range(3):
        b.tak(**said("ANDROID-a", "Ridge One", "line %d" % i))
    b.tak(**said("ANDROID-a", "Ridge One", "line 0", mid="m-%s" % abs(hash("line 0"))))      # the same line given twice is one line
    b.run(link.tick())
    assert b.texts() == ["Ridge One: line 0"] and len(link.waiting) == 2
    b.t[0] += 9.5
    b.run(link.tick())
    assert len(ctx.sent) == 1                                                       # not yet
    b.t[0] += 0.5
    b.run(link.tick()); b.run(link.tick())
    assert b.texts() == ["Ridge One: line 0", "Ridge One: line 1"]                          # one, not both (plain text)
    b.t[0] += 10
    b.run(link.tick())
    assert b.texts()[-3:] == ["Ridge One: line 0", "Ridge One: line 1", "Ridge One: line 2"] and not link.waiting
    # more than a few may not wait: the rest are dropped, and counted
    b.t[0] += 10
    for i in range(M.CHAT_WAITING + 4):
        b.tak(**said("ANDROID-b", "Ridge Two", "burst %d" % i))
    assert len(link.waiting) == M.CHAT_WAITING and link.count["dropped"] == 4
    sent_before = len(ctx.sent)
    for _ in range(40):                                                             # forty seconds of the timer: four lines, ten seconds apart
        b.t[0] += 1
        b.run(link.tick())
    assert len(ctx.sent) - sent_before == 4
    b.t[0] += M.CHAT_KEEP_S                                                         # the last two waited too long: they are not sent late
    b.run(link.tick())
    assert len(ctx.sent) - sent_before == 4 and not link.waiting and link.count["dropped"] == 6
    # positions are not chat: with chat enabled and positions not, no position goes
    assert b.records("P") == [] and b.run(link.round()) == {"devices": 0, "messages": 0}


def test_a_line_for_a_far_contact_goes_out_and_the_writer_is_told_when_it_cannot(tmp_path):
    b = Bare(tmp_path, chat=True)
    link, ctx = b.link, b.ctx
    a = L.short_id("ANDROID-a")
    ctx.devices = [dev("ANDROID-a", "Ridge One")]
    b.hear("MFT1 I5;Pabcdef,Far Charlie,44.61234,-72.40000,tB;")
    assert [p[0] for p in ctx.puts] == ["abcdef"]
    b.tak(**said("ANDROID-a", "Ridge One", "are you at the bridge?", to="abcdef"))
    b.run(link.tick())
    assert b.texts() == ["MFT1 D%s,Ridge One,abcdef,are you at the bridge?;" % a] and ctx.says == []
    b.tak(**said("ANDROID-a", "Ridge One", "x", to="../../etc"))                    # not an id of a contact this plugin makes
    b.t[0] += 60
    b.run(link.tick())
    assert len(ctx.sent) == 1
    ctx.is_dark = True
    b.tak(**said("ANDROID-a", "Ridge One", "still there?", to="abcdef"))
    b.tak(**said("ANDROID-a", "Ridge One", "anyone?"))
    b.run(link.tick())
    assert len(ctx.sent) == 1 and not link.waiting
    assert ctx.says == [("Not sent to Far Charlie over the mesh: the link is not sending now.", None, "ANDROID-a")]      # the writer alone; the line for everyone is only counted
    ctx.is_dark = False
    link.set_conf({"chat": False}); link.next_round = None
    b.hear("MFT1 Pabcdef,Far Charlie,44.61234,-72.40000,tB;")
    b.tak(**said("ANDROID-a", "Ridge One", "hello?", to="abcdef"))
    b.run(link.tick())
    assert len(ctx.sent) == 1 and ctx.says[-1] == ("Not sent to Far Charlie over the mesh: sending chat over the mesh is disabled.", None, "ANDROID-a")


def test_what_is_heard_is_shown_and_what_is_not_ours_is_left_alone(tmp_path):
    b = Bare(tmp_path, positions=True, chat=True, minutes=5)
    link, ctx = b.link, b.ctx
    ctx.devices = [dev("ANDROID-a", "Ridge One"), dev("ANDROID-b", "Ridge Two")]
    a, bb = L.short_id("ANDROID-a"), L.short_id("ANDROID-b")
    b.hear("MFT1 I10;Pabcdef,Far Charlie,44.61234,-72.40000,a310,tB,rL,c90,s2.5,b64;Pq7m2xy,Far Delta,44.70000,-72.30000;")
    assert [p[0] for p in ctx.puts] == ["abcdef", "q7m2xy"]
    spec = ctx.puts[0][1]
    assert spec == {"name": "Far Charlie", "lat": 44.61234, "lon": -72.4, "type": "a-f-G-U-C", "contact": True, "stale": 3 * 10 * 60 + 60, "alt": 310.0, "course": 90.0, "speed": 2.5,
                    "battery": 64.0, "team": "Blue", "role": "Team Lead", "remarks": "By mesh radio from another MeshFu server, through the node Relay Hill."}
    assert "team" not in ctx.puts[1][1] and "alt" not in ctx.puts[1][1]
    b.hear("MFT1 Pabcdef,Far Charlie,44.61300,-72.40000;")                          # no interval named: three rounds of this server's own, and a minute
    assert ctx.puts[-1][1]["stale"] == 3 * 5 * 60 + 60
    v = link.view()
    assert [(r["id"], r["name"], r["team"], r["via"], r["shown"]) for r in sorted(v["far"], key=lambda r: r["id"])] == [("abcdef", "Far Charlie", "", "Relay Hill", True), ("q7m2xy", "Far Delta", "", "Relay Hill", True)]
    assert v["state"]["heard"] == {"kind": "position", "name": "Far Charlie", "more": 0, "t": b.t[0], "via": "Relay Hill"} and v["state"]["hour"]["heard"] == 2
    # chat: from the contact when it is known, else from the server with the name in front
    b.hear("MFT1 Cabcdef,Far Charlie,all well here;")
    b.hear("MFT1 Czzzzzz,Far Zed,new on the net;")
    b.hear("MFT1 Dabcdef,Far Charlie,%s,for you alone;" % a)
    b.hear("MFT1 Dzzzzzz,Far Zed,%s,and from me;" % bb)
    b.hear("MFT1 Dabcdef,Far Charlie,yyyyyy,for a device that is not here;")
    assert ctx.says == [("all well here", "abcdef", None), ("Far Zed: new on the net", None, None), ("for you alone", "abcdef", "ANDROID-a"), ("Far Zed: and from me", None, "ANDROID-b")]
    # what must never be acted on
    puts, says = len(ctx.puts), len(ctx.says)
    b.hear("MFT1 Pbbbbbb,Sent By Us,44.6,-72.4;", direction="tx")                   # what this server sent
    b.hear("MFT1 Pbbbbbb,Open Channel,44.6,-72.4;", channel=0)                      # another channel (here: the open one)
    b.hear("MFT1 Pbbbbbb,Other Radio,44.6,-72.4;", radio="r2")
    b.hear("MFT1 Pbbbbbb,Direct,44.6,-72.4;", peer="!00aa11bb", channel=None)       # a direct message
    b.hear("Pbbbbbb,No Marker,44.6,-72.4;"); b.hear("hello MFT1 Pbbbbbb,Not At The Start,44.6,-72.4;"); b.hear("»MT Sam: MFT1 Pbbbbbb,Bridged,44.6,-72.4;")
    b.hear("MFT2 Pbbbbbb,Newer,44.6,-72.4;")
    assert link.note_in == "A message in a newer version of the link format was received and not read. Update this plugin."
    b.hear("MFT1 P%s,Ridge One,44.9,-72.9;C%s,Ridge One,my own words come back;G%s;" % (a, a, bb))      # names this server's own devices: an echo
    assert (len(ctx.puts), len(ctx.says), ctx.drops) == (puts, says, [])
    b.run(link.tick())
    assert ctx.sent == []                                                           # and nothing that was heard is ever sent on
    b.run(link.round())
    assert sorted(r["name"] for r in b.records("P")) == ["Ridge One", "Ridge Two"]   # a round carries the local devices, never the far contacts
    # gone takes the contact away; a contact whose time ran out is no longer "shown", and its chat comes from the server
    b.hear("MFT1 Gq7m2xy;Gyyyyyy;")
    assert ctx.drops == ["q7m2xy"] and [r["id"] for r in link.view()["far"]] == ["abcdef"]
    b.t[0] += 3 * 5 * 60 + 61
    assert link.view()["far"][0]["shown"] is False
    b.hear("MFT1 Cabcdef,Far Charlie,still here;")
    assert ctx.says[-1] == ("Far Charlie: still here", None, None)
    # the channel opened up: what arrives on it is no longer read
    ctx.chans[1]["private"] = False
    b.hear("MFT1 Pcccccc,Open Now,44.6,-72.4;")
    assert len(ctx.puts) == puts
    ctx.chans[1]["private"] = True
    # disabling the link takes the far devices off the maps
    b.hear("MFT1 Pcccccc,Far Echo,44.6,-72.4;")
    link.set_conf({"on": False})
    assert sorted(ctx.drops[-2:]) == ["abcdef", "cccccc"] and link.view()["far"] == []
    b.hear("MFT1 Pdddddd,Too Late,44.6,-72.4;")
    assert [p[0] for p in ctx.puts][-1] == "cccccc"


def test_what_is_heard_is_bounded(tmp_path):
    b = Bare(tmp_path, chat=False)
    link, ctx = b.link, b.ctx
    for i in range(M.IN_PER_MINUTE + 10):
        b.hear("MFT1 P%s,Flood %d,44.6,-72.4;" % (L.short_id("f%d" % i), i))
    assert len(ctx.puts) == M.IN_PER_MINUTE and link.count["unread"] == 10 and "a minute" in link.note_in
    b.t[0] += 61
    b.hear("MFT1 " + "".join("P%s,Many %d,44.6,-72.4;" % (L.short_id("m%d" % i), i) for i in range(60)))
    assert len(ctx.puts) == M.IN_PER_MINUTE + L.RECORDS_MOST                         # a line holds so many records and no more
    ctx.puts.clear()
    for n in range(12):                                                             # ever new devices: the list of far devices stops growing
        b.t[0] += 61
        for i in range(M.IN_PER_MINUTE):
            b.hear("MFT1 P%s,Crowd,44.6,-72.4;" % L.short_id("c%d-%d" % (n, i)))
    assert len(link.far) == M.FAR_MOST and "newest are not shown" in link.note_in
    b.t[0] += M.FAR_KEEP_S + 1                                                      # not heard for hours: forgotten
    b.run(link.tick())
    assert link.far == {}


def test_a_device_that_leaves_is_said_gone_unless_it_is_back(tmp_path):
    b = Bare(tmp_path, positions=True)
    link, ctx = b.link, b.ctx
    ctx.devices = [dev("ANDROID-a", "Ridge One"), dev("ANDROID-b", "Ridge Two", lat=44.6), dev("ANDROID-c", "Ridge Three", lat=44.7)]
    a, bb, cc = (L.short_id(d["uid"]) for d in ctx.devices)
    b.tak(what="gone", uid="ANDROID-never-sent", callsign="Nobody")                  # the other server never heard of it: nothing to say
    b.run(link.round())
    ctx.sent.clear()
    gone_b, gone_c = ctx.devices[1], ctx.devices[2]
    ctx.devices = ctx.devices[:1]
    b.tak(what="gone", uid="ANDROID-b", callsign="Ridge Two"); b.tak(what="gone", uid="ANDROID-c", callsign="Ridge Three")
    b.t[0] += M.GONE_WAIT_S - 1
    b.run(link.tick())
    assert ctx.sent == []                                                           # not at once: a phone often drops and reconnects
    ctx.devices.append(gone_c)                                                      # ... as this one did
    b.t[0] += 1
    b.run(link.tick())
    assert b.texts() == ["MFT1 G%s;" % bb] and link.last["sent"]["kind"] == "gone"
    b.t[0] += 60
    b.run(link.tick())
    assert len(ctx.sent) == 1
    ctx.devices.append(gone_b)                                                      # back later: it is new again, and goes in the next round
    assert {r["name"]: r["state"] for r in link.view()["local"]} == {"Ridge One": "same", "Ridge Two": "new", "Ridge Three": "same"}


def test_the_limits_of_meshfu_and_of_the_button(tmp_path):
    b = Bare(tmp_path, positions=True)
    link, ctx = b.link, b.ctx
    ctx.devices = [dev("ANDROID-%d" % i, "Unit %d" % i, lat=44.5 + i * 0.01) for i in range(7)]
    ctx.fail = Refused("Rate limit reached; try again in 40 s.")                    # MeshFu's own limit for this plugin's sending
    assert b.run(link.round()) == {"devices": 0, "messages": 0} and "Rate limit reached" in link.note
    assert {r["state"] for r in link.view()["local"]} == {"new"}                    # nobody counts as sent
    with pytest.raises(M.LinkError, match="Rate limit reached"):
        b.run(link.send_now())
    ctx.fail = None
    b.t[0] += 60
    assert b.run(link.send_now()) == {"devices": 7, "messages": 3} and link.note == ""
    with pytest.raises(M.LinkError, match="Try again in 30 seconds"):               # the button, pressed again at once
        b.run(link.send_now())
    b.t[0] += 29
    with pytest.raises(M.LinkError, match="Try again in 1 second\\."):
        b.run(link.send_now())
    b.t[0] += 1
    assert b.run(link.send_now())["devices"] == 7 and len(ctx.sent) == 6
    assert link.next_round == b.t[0] + 300                                          # and the timer starts over from there


def test_grants_are_read_from_ctx_alone(tmp_path):
    b = Bare(tmp_path)
    assert M.granted(b.ctx, "messages:send") and M.granted(b.ctx, "tak:write") and not M.granted(b.ctx, "nodes:read")
    assert M.granted(b.ctx, "messages:send@r1/channel/1") and M.granted(b.ctx, "radios:control@r1") and M.granted(b.ctx, "packets:read@r1")
    b.ctx.grants = ["messages:send@r2?rate=lora:6/h", "messages:read@r1/channel/1", "radios:control@r3,r4"]
    assert not M.granted(b.ctx, "tak:write") and M.granted(b.ctx, "messages:send@r2") and not M.granted(b.ctx, "messages:send@r1")
    assert M.granted(b.ctx, "messages:send@r2/channel/3") and M.granted(b.ctx, "messages:read@r1/channel/1") and not M.granted(b.ctx, "messages:read@r1/channel/2")
    assert M.granted(b.ctx, "radios:control@r4") and not M.granted(b.ctx, "radios:control@r1") and not M.granted(b.ctx, "radios:control")
    for name in ("__init__.py", "lines.py"):
        src = open(os.path.join(HERE, "server", name)).read()
        assert "meshfu.plugin_host" not in src and "import meshfu" not in src and "from meshfu" not in src


# ------------------------------------------------------- the second format: Meshtastic's own TAK packets (port 72)
FAR, FAR2 = "ANDROID-0000111122223333", "ANDROID-4444555566667777"


def tak_packet(callsign="FAR ONE", uid=FAR, channel=1, sender=0xAABBCCDD, **what):
    """A packet event as MeshFu hands it to a plugin, made the real way: the protobuf the ATAK plugin for Meshtastic
    sends, read by the Meshtastic driver's own reader (read only: nothing of the driver is changed or started)."""
    atak_pb2 = pytest.importorskip("meshtastic.protobuf.atak_pb2")
    from mfdrv_meshtastic.meshtastic_driver import read_packet
    t = atak_pb2.TAKPacket()
    t.contact.callsign, t.contact.device_callsign = callsign, uid + ("|" + what["mid"] if what.get("mid") else "")
    t.group.team, t.group.role, t.status.battery = what.get("team", 9), what.get("role", 5), what.get("battery", 64)       # Blue, Medic
    if "text" in what:
        t.chat.message, t.chat.to = what["text"], what.get("to") or "All Chat Rooms"
    else:
        t.pli.latitude_i, t.pli.longitude_i = int(round(what.get("lat", 44.61234) * 1e7)), int(round(what.get("lon", -72.4) * 1e7))
        t.pli.altitude, t.pli.speed, t.pli.course = what.get("alt", 310), what.get("speed", 2), what.get("course", 90)
    if what.get("compressed"):
        t.is_compressed = True
    ev = read_packet({"from": sender, "to": 0xFFFFFFFF, "id": 77, "channel": channel, "rxTime": 1000, "rxSnr": 5.25, "rxRssi": -90, "hopStart": 3, "hopLimit": 1,
                      "decoded": {"portnum": "ATAK_PLUGIN", "payload": t.SerializeToString()}}, 0x11111111)
    return {k: ev.get(k) for k in ("t", "dir", "via", "src", "dst", "channel", "kind", "packet_id", "hops", "hop_limit", "snr", "rssi", "size", "info")}


def tak_link(path, **conf):
    """The link in the Meshtastic format, on a stand-in radio whose driver offers send_tak."""
    b = Bare(path)
    b.ctx.extras = ["send_waypoint", "send_tak"]
    b.link.set_conf(dict({"on": True, "radio": "r1", "channel": 1, "format": "meshtastic"}, **conf))
    b.link.next_round = None
    return b


def test_tak_packets_can_be_chosen_only_on_a_radio_that_sends_them(tmp_path):
    b = Bare(tmp_path)
    link, ctx = b.link, b.ctx
    with pytest.raises(M.LinkError, match="Meshtastic TAK packets need a Meshtastic radio that can send them"):
        link.set_conf({"format": "meshtastic"})                                     # no radio chosen at all
    link.set_conf({"on": True, "radio": "r1", "channel": 1, "positions": True})
    for body in ({"format": "meshtastic"}, {"format": "meshtastic", "radio": "r1", "channel": 1, "on": False}):
        with pytest.raises(M.LinkError, match="Meshtastic TAK packets need a Meshtastic radio that can send them"):
            link.set_conf(body)                                                     # this radio's driver has no send_tak
    v = link.view()
    assert v["conf"]["format"] == "lines" and v["state"]["tak_packets"] is False and link.choices()[0]["tak_packets"] is False
    ctx.extras = ["send_waypoint", "send_tak"]
    assert link.choices()[0]["tak_packets"] is True
    v = link.set_conf({"format": "meshtastic"})
    assert v["conf"]["format"] == "meshtastic" and v["state"]["tak_packets"] is True and v["state"]["room"] is None
    # everything else of the link is as before: an open channel is refused, the channel is followed by its key
    with pytest.raises(M.LinkError, match="\"Public\" is an open channel"):
        link.set_conf({"radio": "r1", "channel": 0})
    ctx.chans[1]["private"] = False
    with pytest.raises(M.LinkError, match="open now, not private"):
        link.set_conf({"positions": True})
    ctx.chans[1]["private"] = True
    assert M.Link(ctx).conf()["format"] == "meshtastic"                             # kept


def test_tak_packets_out_one_for_each_position_at_the_radios_pace(tmp_path):
    b = tak_link(tmp_path, positions=True, chat=True)
    link, ctx = b.link, b.ctx
    ctx.devices = [dev("ANDROID-a", "Ridge One"), dev("ANDROID-b", "Ridge Two", lat=44.6, team="Blue", role="Medic", alt=None, speed=None, course=None, battery=None),
                   dev("ANDROID-c", "", lat=44.7, team="", role=""), dev("ANDROID-nofix", "No Fix", lat=None, lon=None)]
    assert b.run(link.round()) == {"devices": 3, "messages": 0, "queued": 3}
    assert ctx.tries == 0 and link.view()["state"]["queued"] == 3                   # a round only says who is due: the packets go one at a time
    t0 = b.t[0]
    b.run(link.tick())
    assert ctx.calls == [("r1", "send_tak", {"channel": 1, "callsign": "Ridge One", "uid": "ANDROID-a", "lat": 44.5, "lon": -72.5, "alt": 400.0, "speed": 1.2, "course": 12.6,
                                             "team": "Cyan", "role": "Team Member", "battery": 87.0}, t0)]
    b.ticks(3)
    assert len(ctx.calls) == 1                                                      # three seconds later: not yet (the radio takes one TAK packet every 3 seconds)
    b.ticks(1)
    assert ctx.calls[1][2] == {"channel": 1, "callsign": "Ridge Two", "uid": "ANDROID-b", "lat": 44.6, "lon": -72.5, "alt": None, "speed": None, "course": None,
                               "team": "Blue", "role": "Medic", "battery": None}      # what is not known is not made up
    b.ticks(10)
    assert ctx.calls[2][2] == {"channel": 1, "callsign": "ANDROID-c", "uid": "ANDROID-c", "lat": 44.7, "lon": -72.5, "alt": 400.0, "speed": 1.2, "course": 12.6,
                               "team": None, "role": None, "battery": 87.0}           # a packet needs a name: a device without one goes by its uid
    assert [c[3] - t0 for c in ctx.calls] == [0, 4, 8] and len(ctx.calls) == 3 and not link.queue
    assert ctx.sent == []                                                           # one format at a time: no text message went
    v = link.view()
    assert {r["name"]: r["state"] for r in v["local"]} == {"Ridge One": "same", "Ridge Two": "same", "": "same", "No Fix": "none"}
    assert v["state"]["sent"] == {"kind": "position", "name": "ANDROID-c", "t": t0 + 8} and v["state"]["hour"]["sent"] == 3 and v["state"]["queued"] == 0
    # nobody moved: nothing is due; one moved: one packet; "now": everyone again
    b.t[0] += 300
    assert b.run(link.round()) == {"devices": 0, "messages": 0, "queued": 0}
    ctx.devices[1]["lat"] += 0.001
    assert b.run(link.round())["queued"] == 1
    b.ticks(5)
    assert len(ctx.calls) == 4 and ctx.calls[3][2]["uid"] == "ANDROID-b" and ctx.calls[3][2]["lat"] == pytest.approx(44.601)
    out = b.run(link.send_now())
    assert out == {"devices": 3, "messages": 0, "queued": 3} and len(ctx.calls) == 5       # the first at once, the others follow
    b.ticks(10)
    assert len(ctx.calls) == 7 and link.next_round == b.t[0] - 10 + 300
    # a device that left, or lost its position, before its turn came is passed over
    b.t[0] += 900
    assert b.run(link.round())["queued"] == 3
    ctx.devices[0]["lat"] = None
    del ctx.devices[1]
    b.ticks(12)
    assert [c[2]["uid"] for c in ctx.calls[7:]] == ["ANDROID-c"] and not link.queue


def test_tak_packets_never_more_than_one_rounds_worth_waits(tmp_path):
    b = tak_link(tmp_path, positions=True, most=3)
    link, ctx = b.link, b.ctx
    ctx.devices = [dev("ANDROID-%d" % i, "Unit %d" % i, lat=44.5 + i * 0.01) for i in range(8)]
    assert b.run(link.round())["queued"] == 3
    b.run(link.tick())
    assert [c[2]["callsign"] for c in ctx.calls] == ["Unit 0"] and len(link.queue) == 2
    b.t[0] += 1
    assert b.run(link.round())["queued"] == 3 and len(link.queue) == 3              # the next round replaces what still waited: three wait, not five
    b.ticks(12)
    assert [c[2]["callsign"] for c in ctx.calls] == ["Unit 0", "Unit 1", "Unit 2", "Unit 3"]      # those never sent go before Unit 0 goes again
    # the timer: a round when it is due, and then its packets
    link.next_round = b.t[0]
    b.ticks(1)
    assert len(link.queue) + len(ctx.calls) - 4 == 3 and link.next_round == b.t[0] + 300
    b.ticks(12)
    assert [c[2]["callsign"] for c in ctx.calls[4:]] == ["Unit 4", "Unit 5", "Unit 6"]
    gaps = [b_[3] - a_[3] for a_, b_ in zip(ctx.calls, ctx.calls[1:])]
    assert min(gaps) >= M.TAK_GAP_S                                                 # never two within the radio's three seconds


def test_tak_packets_chat_out(tmp_path):
    b = tak_link(tmp_path, positions=True, chat=True)
    link, ctx = b.link, b.ctx
    ctx.devices = [dev("ANDROID-a", "Ridge One"), dev("ANDROID-b", "Ridge Two", team="Blue", role="Medic")]
    far = L.short_id(FAR)
    b.packet(tak_packet())                                                          # a phone on the mesh is known: a contact here
    assert [p[0] for p in ctx.puts] == [far]
    b.tak(**said("ANDROID-a", "Ridge One", "hello  all\nat the far end", mid="c1"))
    b.run(link.tick())
    assert ctx.calls[-1][:3] == ("r1", "send_tak", {"channel": 1, "callsign": "Ridge One", "uid": "ANDROID-a", "team": "Cyan", "role": "Team Member",
                                                    "text": "hello all at the far end", "to": None, "message_id": "c1"})
    b.tak(**said("ANDROID-b", "Ridge Two", "are you at the bridge?", to=far, mid="c2"))      # written to the contact this plugin made
    b.tak(**said("ANDROID-b", "Ridge Two", "are you at the bridge?", to=far, mid="c2"))      # (given twice: one line)
    b.ticks(9)
    assert len(ctx.calls) == 1 and len(link.waiting) == 1                           # one chat line every ten seconds
    b.ticks(1)
    assert ctx.calls[-1][2] == {"channel": 1, "callsign": "Ridge Two", "uid": "ANDROID-b", "team": "Blue", "role": "Medic", "text": "are you at the bridge?",
                                "to": FAR, "message_id": "c2"}                       # to the far device's real TAK uid
    assert link.view()["state"]["sent"]["kind"] == "chat" and ctx.says == [] and ctx.sent == []
    # a chat line and a position keep the radio's pace between them too
    b.t[0] += 60
    b.run(link.round())
    b.run(link.tick())
    n = len(ctx.calls)
    b.tak(**said("ANDROID-a", "Ridge One", "right after a position", mid="c3"))
    b.ticks(3)
    assert len(ctx.calls) == n
    b.ticks(1)
    assert ctx.calls[-1][2]["text"] == "right after a position" and ctx.calls[-1][3] - ctx.calls[-2][3] >= M.TAK_GAP_S
    b.ticks(8)
    # a contact that is not known (any more) cannot be written to: the writer is told, nothing is sent
    n = len(ctx.calls)
    b.t[0] += 60
    b.tak(**said("ANDROID-a", "Ridge One", "anyone?", to="abcdef", mid="c4"))
    b.ticks(2)
    assert len(ctx.calls) == n and ctx.says == [("Not sent over the mesh: that contact is no longer known here.", None, "ANDROID-a")]
    # this format has no word for "gone": a device that leaves is simply no longer sent
    ctx.devices.pop()
    b.tak(what="gone", uid="ANDROID-b", callsign="Ridge Two")
    b.ticks(40)
    assert len(ctx.calls) == n and not link.gone and ctx.sent == []


def test_tak_packets_refusals_are_shown_and_nothing_goes_while_dark_or_disabled(tmp_path):
    b = tak_link(tmp_path, positions=True, chat=True)
    link, ctx = b.link, b.ctx
    ctx.devices = [dev("ANDROID-%d" % i, "Unit %d" % i, lat=44.5 + i * 0.01) for i in range(3)]
    ctx.fail = Refused("Rate limit reached: more than 20 automatic messages per minute on this radio.")      # MeshFu's own rule for automatic messages
    b.run(link.round())
    b.run(link.tick())
    assert ctx.tries == 1 and ctx.calls == [] and not link.queue                    # refused: the rest of the round waits for the next round
    v = link.view()
    assert v["state"]["note"] == "A TAK packet was not sent: Rate limit reached: more than 20 automatic messages per minute on this radio."
    assert {r["state"] for r in v["local"]} == {"new"} and v["state"]["sent"] is None      # nobody counts as sent
    b.ticks(10)
    assert ctx.tries == 1                                                           # and it is not tried again every second
    ctx.fail = Refused("The radio accepts one TAK packet every 3 seconds. Try again in 2 seconds.")           # the radio's own pace, taken by something else
    with pytest.raises(M.LinkError, match="A TAK packet was not sent: The radio accepts one TAK packet every 3 seconds"):
        b.run(link.send_now())
    ctx.fail = None
    b.t[0] += 10
    assert b.run(link.send_now())["queued"] == 3 and len(ctx.calls) == 1 and link.note == ""
    b.ticks(8)
    assert len(ctx.calls) == 3
    tries = ctx.tries

    def nothing_goes(expect):
        for d in ctx.devices:
            d["lat"] += 0.01
        b.t[0] += 60
        b.tak(**said("ANDROID-0", "Unit 0", "anyone there %d" % b.t[0]))
        b.run(link.round()); b.run(link.round(everyone=True))
        link.next_round = b.t[0]
        b.ticks(15)
        link.next_round = None
        try:
            b.run(link.send_now())
            why = ""
        except M.LinkError as e:
            why = str(e)
        assert ctx.tries == tries and not link.queue and not link.waiting and expect in why, why

    ctx.is_dark = True                                                              # (the stand-in fails the test if it is even asked while dark)
    nothing_goes("MeshFu is dark: nothing is sent.")
    ctx.is_dark = False
    ctx.chans[1]["private"] = False                                                 # the channel was opened up on the radio
    nothing_goes("open now, not private")
    ctx.chans[1]["private"] = True
    ctx.chans[1]["fp"] = "f-other-key"                                              # its key was changed
    nothing_goes("no longer on the radio")
    ctx.chans[1]["fp"] = "f-family"
    ctx.grants.remove("radios:control")                                             # calling the radio's driver is not allowed (yet)
    nothing_goes("Sending TAK packets is not allowed yet")
    assert link.view()["missing"] == ["Sending TAK packets through the link's radio is not allowed yet (radios:control)."]
    ctx.grants.remove("packets:read")
    assert link.view()["missing"][0] == "Reading TAK packets from the link's radio is not allowed yet (packets:read)." and len(link.view()["missing"]) == 2
    ctx.grants += ["radios:control@r1", "packets:read@r1"]                           # allowed for this radio alone: enough
    assert link.view()["missing"] == []
    link.set_conf({"on": False})
    nothing_goes("Enable the link")
    link.set_conf({"on": True, "positions": False, "chat": False}); link.next_round = None
    nothing_goes("Enable the link and sending positions first")                     # the link enabled, but neither positions nor chat
    link.set_conf({"positions": True}); link.next_round = None
    b.t[0] += 60
    assert b.run(link.round())["queued"] == 3
    b.tak(**said("ANDROID-0", "Unit 0", "chat is still disabled"))
    b.ticks(12)
    assert ctx.tries == tries + 3 and all("text" not in c[2] for c in ctx.calls[3:])      # positions go again; chat does not
    assert ctx.sent == []


def test_tak_packets_in(tmp_path):
    b = tak_link(tmp_path)                                                          # neither positions nor chat is sent: hearing needs only the link
    link, ctx = b.link, b.ctx
    ctx.devices = [dev("ANDROID-a", "Ridge One"), dev("ANDROID-b", "Ridge Two")]
    far, far2 = L.short_id(FAR), L.short_id(FAR2)
    pos = tak_packet()
    assert pos["dir"] == "rx" and pos["kind"] == "atak" and pos["info"]["tak"] == {"callsign": "FAR ONE", "uid": FAR, "team": "Blue", "role": "Medic", "battery": 64,
                                                                                    "position": {"lat": 44.61234, "lon": -72.4, "alt": 310, "speed": 2, "course": 90}}
    b.packet(pos)
    assert ctx.puts == [(far, {"name": "FAR ONE", "lat": 44.61234, "lon": -72.4, "type": "a-f-G-U-C", "contact": True, "stale": 3 * 5 * 60 + 60, "alt": 310.0, "course": 90.0,
                               "speed": 2.0, "battery": 64.0, "team": "Blue", "role": "Medic", "remarks": "By mesh radio, through the node !aabbccdd."})]
    v = link.view()
    assert [(r["id"], r["name"], r["team"], r["role"], r["via"], r["shown"]) for r in v["far"]] == [(far, "FAR ONE", "Blue", "Medic", "!aabbccdd", True)]
    assert v["state"]["heard"] == {"kind": "position", "name": "FAR ONE", "more": 0, "t": b.t[0], "via": "!aabbccdd"} and v["state"]["hour"]["heard"] == 1
    b.packet(tak_packet(battery=0, alt=0))                                          # a packet says 0 where nothing is known: not shown as a value
    assert "battery" not in ctx.puts[-1][1] and "alt" not in ctx.puts[-1][1] and len(ctx.puts) == 2
    # chat: for everyone from the contact; from the server with the name in front when the sender is not on the map; for one device, that device alone
    said_all = tak_packet(text="Roger, moving", mid="6d1a5c0e")
    assert said_all["info"]["tak"]["chat"] == {"text": "Roger, moving", "to": "All Chat Rooms", "id": "6d1a5c0e"}
    b.packet(said_all)
    b.packet(said_all)                                                              # the same line heard a second time
    b.packet(tak_packet(callsign="FAR TWO", uid=FAR2, text="new on the net", mid="x1"))
    b.packet(tak_packet(text="for you alone", to="ANDROID-a", mid="x2"))
    b.packet(tak_packet(callsign="FAR TWO", uid=FAR2, text="and from me", to="ANDROID-b", mid="x3"))
    b.packet(tak_packet(text="for a device that is not here", to="ANDROID-elsewhere", mid="x4"))
    assert ctx.says == [("Roger, moving", far, None), ("FAR TWO: new on the net", None, None), ("for you alone", far, "ANDROID-a"), ("FAR TWO: and from me", None, "ANDROID-b")]
    assert link.view()["state"]["heard"]["kind"] == "chat" and far2 not in link.far
    # what is never acted on
    puts, says = len(ctx.puts), len(ctx.says)
    assert "tak" not in tak_packet(text="ACK:D:6d1a5c0e")["info"]                    # a receipt: the driver gives nothing for it
    b.packet(tak_packet(text="ACK:D:6d1a5c0e"))
    b.packet(dict(tak_packet(callsign="SENT BY US", uid="ANDROID-us"), dir="tx"))   # what this server's radio sent
    b.packet(tak_packet(callsign="OPEN CHANNEL", uid="ANDROID-open", channel=0))    # another channel (here: the open one)
    b.packet(tak_packet(callsign="OTHER RADIO", uid="ANDROID-other"), radio="r2")
    b.packet(tak_packet(callsign="Ridge One", uid="ANDROID-a"))                     # the uid of a device connected to this server: never a far contact
    b.packet(tak_packet(callsign="Ridge One", uid="ANDROID-a", text="my own words", mid="x5"))
    b.packet(tak_packet(callsign="NO UID", uid=""))
    b.packet({"dir": "rx", "channel": 1, "src": "!aabbccdd", "kind": "position", "info": {"decoded": {"latitudeI": 1}}})      # any other packet
    b.packet({"dir": "rx", "channel": 1, "src": "!aabbccdd", "kind": "atak", "info": None})
    b.hear("MFT1 Pabcdef,As A Line,44.6,-72.4;")                                    # one format at a time: lines are not read in this one
    assert (len(ctx.puts), len(ctx.says), ctx.drops, ctx.tries) == (puts, says, [], 0)
    # packets a radio with older firmware compressed: counted, with nothing shown
    packed = tak_packet(compressed=True)
    assert packed["info"]["tak"] == {"compressed": True}
    b.packet(packed); b.packet(packed)
    v = link.view()
    assert v["state"]["compressed"] == 2 and len(ctx.puts) == puts and v["state"]["hour"]["heard"] == 11      # (they are not among the packets read)
    # no "gone" in this format, and no interval: the contact stays three of this server's rounds and a minute after its last packet
    assert link.view()["far"][0]["shown"] is True
    b.t[0] += 3 * 5 * 60 + 61
    assert link.view()["far"][0]["shown"] is False
    b.packet(tak_packet(text="still here", mid="x6"))
    assert ctx.says[-1] == ("FAR ONE: still here", None, None)
    link.set_conf({"minutes": 10}); link.next_round = None
    b.packet(tak_packet())
    assert ctx.puts[-1][1]["stale"] == 3 * 10 * 60 + 60 and link.view()["far"][0]["shown"] is True
    # the channel opened up on the radio: nothing more is read from it
    ctx.chans[1]["private"] = False
    b.packet(tak_packet(callsign="OPEN NOW", uid="ANDROID-late"))
    ctx.chans[1]["private"] = True
    assert ctx.puts[-1][0] == far
    # reading is bounded too
    b.t[0] += 61
    for i in range(M.IN_PER_MINUTE + 5):
        b.packet(tak_packet(callsign="CROWD", uid="ANDROID-crowd-%d" % i))
    assert link.count["unread"] == 5 and link.note_in == "More than %d TAK packets a minute arrived on the link: the rest were not read." % M.IN_PER_MINUTE
    # the link disabled: the far devices leave the maps, and nothing more is shown
    link.set_conf({"on": False})
    assert far in ctx.drops and link.view()["far"] == []
    n = len(ctx.puts)
    b.t[0] += 61
    b.packet(tak_packet())
    assert len(ctx.puts) == n


def test_packets_are_not_read_in_the_lines_format(tmp_path):
    b = Bare(tmp_path, positions=True, chat=True)                                   # the link as lines, on a radio that could also send TAK packets
    b.ctx.extras = ["send_tak"]
    link, ctx = b.link, b.ctx
    ctx.devices = [dev("ANDROID-a", "Ridge One")]
    b.packet(tak_packet())
    b.packet(tak_packet(text="hello", mid="x1"))
    b.packet(tak_packet(compressed=True))
    assert ctx.puts == [] and ctx.says == [] and link.view()["state"]["compressed"] == 0
    b.run(link.round())
    b.tak(**said("ANDROID-a", "Ridge One", "as a line"))
    b.ticks(12)
    assert ctx.tries == 0 and len(ctx.sent) == 2                                    # and what goes out goes as lines only
    assert b.run(link._send_tak({"callsign": "Ridge One", "uid": "ANDROID-a", "text": "x"}, {"kind": "chat"})) is False and ctx.tries == 0      # (not even when asked for)
    # changing the format is a new link: what was heard under the old one leaves the maps
    b.hear("MFT1 Pabcdef,Far Charlie,44.6,-72.4;")
    assert [p[0] for p in ctx.puts] == ["abcdef"]
    link.set_conf({"format": "meshtastic"}); link.next_round = None
    assert ctx.drops == ["abcdef"] and link.far == {} and link.sent == {}
    b.hear("MFT1 Pabcdef,Far Charlie,44.6,-72.4;")
    assert len(ctx.puts) == 1
    assert b.run(link._send("MFT1 Gabcdef;", {"kind": "gone", "n": 1})) is False and len(ctx.sent) == 2      # and no line goes out in the other format


# ----------------------------------------------------- with MeshFu itself, its demo radio and stand-in TAK devices
def sa(uid, callsign, team="Cyan", lat=44.5, lon=-72.5):
    """A device's own position report, as ATAK sends it."""
    return ('<?xml version="1.0" encoding="UTF-8"?><event version="2.0" uid="%s" type="a-f-G-U-C" how="m-g" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2099-01-01T00:00:00Z">'
            '<point lat="%s" lon="%s" hae="400" ce="5" le="5"/><detail><takv os="34" version="5.2.0.6 (abc).1719" device="GOOGLE PIXEL 8" platform="ATAK-CIV"/>'
            '<contact endpoint="*:-1:stcp" callsign="%s"/><uid Droid="%s"/><__group role="Team Member" name="%s"/><status battery="87"/><track course="12.5" speed="1.2"/></detail></event>'
            % (uid, lat, lon, callsign, callsign, team)).encode()


def chat(sender_uid, sender, words, to_uid=None, to=None, mid="m1"):
    """A chat line: to everyone ("All Chat Rooms") or, with to, to one contact."""
    room, rid = (to, to_uid) if to else ("All Chat Rooms", "All Chat Rooms")
    dest = '<marti><dest callsign="%s"/></marti>' % to if to else ""
    return ('<?xml version="1.0" encoding="UTF-8"?><event version="2.0" uid="GeoChat.%s.%s.%s" type="b-t-f" how="h-g-i-g-o" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2099-01-01T00:00:00Z">'
            '<point lat="44.5" lon="-72.5" hae="400" ce="5" le="5"/><detail><__chat parent="RootContactGroup" groupOwner="false" messageId="%s" chatroom="%s" id="%s" senderCallsign="%s">'
            '<chatgrp uid0="%s" uid1="%s" id="%s"/></__chat><link uid="%s" type="a-f-G-U-C" relation="p-p"/><remarks source="BAO.F.ATAK.%s" to="%s" time="2026-01-01T00:00:00Z">%s</remarks>%s</detail></event>'
            % (sender_uid, rid, mid, mid, room, rid, sender, sender_uid, rid, rid, sender_uid, sender_uid, rid, words, dest)).encode()


class Device:
    def __init__(self, port):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.buf = b""

    def send(self, xml):
        self.s.sendall(xml)

    def read(self, wait=0.6):
        """Everything that arrives within the wait, as a list of events."""
        end = time.time() + wait
        try:
            while time.time() < end:
                self.s.settimeout(max(0.05, end - time.time()))
                got = self.s.recv(65536)
                if not got:
                    break
                self.buf += got
        except (socket.timeout, OSError):
            pass
        out, self.buf = self.buf.split(b"</event>")[:-1], b""
        return out

    def until(self, word, seconds=8):
        """Read until an event with that word in it has arrived (or the time is up): every event read meanwhile."""
        got, end = [], time.time() + seconds
        while time.time() < end:
            got += self.read(0.3)
            if any(word in e for e in got):
                break
        return got

    def close(self):
        self.s.close()


def wait(test, seconds=8):
    end = time.time() + seconds
    while time.time() < end:
        v = test()
        if v:
            return v
        time.sleep(0.05)
    return test()


def start(path, optional=ALL, own_process=False):
    with TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok"))) as c0:          # enabled, then MeshFu restarted
        if own_process:
            assert c0.put("/api/plugins/v2/mode", json={"mode": "high"}, headers=H).json()["mode"] == "high"
        assert c0.put("/api/plugins/v2/tak-mesh", json={"enabled": True, "optional": list(optional)}, headers=H).json()["enabled"]
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    try:
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()          # a free port, asked of the system
        c.put("/api/plugins/takdevices", json={"enabled": True}, headers=H)
        assert "Listening" in c.put("/api/tak", json={"files": {"on": False}, "serve": {"on": True, "port": port}}, headers=H).json()["note"]["serve"]
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
        assert wait(lambda: (c.app.state.host.get(rid).status or {}).get("state") == "connected" and len(c.get("/api/radios/%s/channels" % rid, headers=H).json() or []) > 1, 15)
        inside = c.app.state.phost.ctxs.get("tak-mesh")                             # (not there when the plugin runs in a process of its own)
        c.port, c.rid, c.link = port, rid, inside.link if inside else None
    except BaseException:
        stop(c)
        raise
    return c


def stop(c):
    try:
        c.put("/api/tak", json={"serve": {"on": False}}, headers=H)
    finally:
        c.__exit__(None, None, None)


@pytest.fixture
def server(tmp_path):
    c = start(tmp_path)
    yield c
    stop(c)


def tx(c):
    return [(m["channel"], m["peer"], m["text"]) for m in c.app.state.store._all("SELECT peer, channel, text FROM messages WHERE direction='tx' ORDER BY id")]


def hear(c, text, channel=1, name="Alpha"):
    """The demo radio acts as if a channel message was heard (from one of its made-up nodes)."""
    assert c.post("/api/radios/%s/call" % c.rid, json={"method": "hear", "args": {"text": text, "channel": channel, "name": name}}, headers=H).status_code == 200


def save(c, **body):
    r = c.put("/api/tak-mesh", json=body, headers=H)
    c.link.next_round = None                                                        # rounds are asked for by the test, not by the timer
    return r


def test_the_demo_radio_has_an_open_and_a_private_channel(server):
    """What the tests below rest on."""
    chans = {ch["index"]: ch for ch in server.link.ctx.channels(server.rid)}
    assert chans[0]["private"] is False and chans[1]["private"] is True and chans[1]["name"] == "Hikers"
    assert [r["protocol"] for r in server.link.ctx.radios()] == ["demo"]
    assert sorted(server.link.ctx.granted()) == sorted(["radios:read", "tak:read", "tak:write"] + ALL)


def test_two_sites_with_stand_in_devices_and_the_demo_radio(server):
    c, link = server, server.link
    a, b = Device(c.port), Device(c.port)
    a.send(sa("ANDROID-a", "Ridge One", lat=44.5, lon=-72.5)); b.send(sa("ANDROID-b", "Ridge Two", team="Blue", lat=44.52, lon=-72.48))
    assert wait(lambda: len(link.ctx.tak_devices()) == 2)
    a.read(); b.read()
    ida, idb = L.short_id("ANDROID-a"), L.short_id("ANDROID-b")
    # enabled, and nothing set: nothing goes anywhere
    v = c.get("/api/tak-mesh", headers=H).json()
    assert v["conf"]["on"] is False and v["conf"]["positions"] is False and v["conf"]["chat"] is False and v["missing"] == [] and v["far"] == []
    assert sorted(r["name"] for r in v["local"]) == ["Ridge One", "Ridge Two"]
    assert c.post("/api/tak-mesh/send", headers=H).status_code == 400
    a.send(chat("ANDROID-a", "Ridge One", "before the link", mid="c0"))
    hear(c, "MFT1 Pabcdef,Far Charlie,44.61234,-72.40000,tB;")
    c.portal.call(link.round); c.portal.call(link.tick)
    time.sleep(0.5)
    assert tx(c) == [] and b"meshfu-tak-mesh" not in b"".join(a.read())
    # the link: refused on the open channel, in plain words; taken on the private one
    r = save(c, on=True, radio=c.rid, channel=0, positions=True, chat=True)
    assert r.status_code == 400 and "is an open channel. The link needs a private channel" in r.json()["detail"] and link.conf()["on"] is False
    assert [(ch["index"], ch["private"]) for ch in c.get("/api/tak-mesh/choices", headers=H).json()["radios"][0]["channels"]] == [(0, False), (1, True)]
    r = save(c, on=True, radio=c.rid, channel=1, positions=True, chat=True)
    assert r.status_code == 200 and r.json()["conf"]["name"] == "Hikers" and r.json()["state"]["channel"] == {"index": 1, "name": "Hikers"} and r.json()["state"]["room"] == 200      # what the demo radio says of itself
    # out: the positions of both devices, in one message, on the private channel only
    out = c.post("/api/tak-mesh/send", headers=H).json()
    assert (out["devices"], out["messages"]) == (2, 1)
    sent = tx(c)
    assert len(sent) == 1 and sent[0][:2] == (1, None) and sent[0][2].startswith("MFT1 I5;P") and len(sent[0][2].encode()) <= 200
    recs = {r["id"]: r for r in L.parse(sent[0][2]) if r["k"] == "P"}
    assert (recs[ida]["name"], recs[ida]["lat"], recs[ida]["lon"], recs[ida]["team"], recs[ida]["battery"]) == ("Ridge One", 44.5, -72.5, "Cyan", 87.0) and recs[idb]["team"] == "Blue"
    assert c.post("/api/tak-mesh/send", headers=H).status_code == 400                # the button again at once: wait
    c.portal.call(link.round)
    assert len(tx(c)) == 1                                                          # a round with nobody moved sends nothing
    a.send(sa("ANDROID-a", "Ridge One", lat=44.501, lon=-72.5))                      # about 110 m
    assert wait(lambda: next(d for d in link.ctx.tak_devices() if d["uid"] == "ANDROID-a")["lat"] == 44.501)
    assert c.portal.call(link.round) == {"devices": 1, "messages": 1} and [r["id"] for r in L.parse(tx(c)[-1][2]) if r["k"] == "P"] == [ida]
    a.read(); b.read()
    # in: a position heard on the link becomes a contact on both devices' maps
    hear(c, "MFT1 I5;Pabcdef,Far Charlie,44.61234,-72.40000,a310,tB,rL,c90,s2.5,b64;")
    got = b"".join(a.until(b"meshfu-tak-mesh-abcdef"))
    assert b'uid="meshfu-tak-mesh-abcdef"' in got and b'type="a-f-G-U-C"' in got and b'callsign="Far Charlie"' in got and b'endpoint="*:-1:stcp"' in got
    assert b'lat="44.6123400"' in got and b'lon="-72.4000000"' in got and b'hae="310.0"' in got and b'<__group name="Blue" role="Team Lead"/>' in got and b'<status battery="64"/>' in got
    assert b"<remarks>By mesh radio from another MeshFu server, through the node Alpha.</remarks>" in got and b'course="90.0"' in got
    assert b'uid="meshfu-tak-mesh-abcdef"' in b"".join(b.until(b"meshfu-tak-mesh-abcdef"))
    far = c.get("/api/tak-mesh", headers=H).json()
    assert [(r["id"], r["name"], r["team"], r["via"], r["shown"]) for r in far["far"]] == [("abcdef", "Far Charlie", "Blue", "Alpha", True)] and far["state"]["heard"]["kind"] == "position"
    # a line the far device says to everyone reaches both, from that contact; one for Ridge One reaches Ridge One alone
    hear(c, "MFT1 Cabcdef,Far Charlie,all well at the far site;")
    got = b"".join(a.until(b"all well at the far site"))
    assert b"all well at the far site" in got and b'senderCallsign="Far Charlie"' in got and b'uid0="meshfu-tak-mesh-abcdef"' in got
    assert b"all well at the far site" in b"".join(b.until(b"all well at the far site"))
    hear(c, "MFT1 Dabcdef,Far Charlie,%s,only for Ridge One;" % ida)
    assert b"only for Ridge One" in b"".join(a.until(b"only for Ridge One")) and b"only for Ridge One" not in b"".join(b.read(1.0))
    hear(c, "MFT1 Cq7m2xy,Far Delta,no position yet;")                              # a sender not known yet: from the server, with the name in front
    got = b"".join(a.until(b"no position yet"))
    assert b"Far Delta: no position yet" in got and b"meshfu-tak-mesh-q7m2xy" not in got
    b.read()
    # the same lines on the open channel, and our own devices named, are left alone
    hear(c, "MFT1 Pcccccc,On The Open Channel,44.6,-72.4;", channel=0)
    hear(c, "MFT1 P%s,Ridge One,44.9,-72.9;" % ida)
    time.sleep(0.6)
    assert [r["id"] for r in c.get("/api/tak-mesh", headers=H).json()["far"]] == ["abcdef"] and b"".join(a.read() + b.read()).count(b"meshfu-tak-mesh") == 0
    # out, as it happens: a line to everyone, a line to the far contact; a line between the two local devices never
    before = len(tx(c))
    a.send(chat("ANDROID-a", "Ridge One", "hello far site", mid="c1"))
    assert wait(lambda: len(tx(c)) == before + 1) and tx(c)[-1] == (1, None, "Ridge One: hello far site")      # chat to everyone: plain text (28cff15)
    a.send(chat("ANDROID-a", "Ridge One", "just between us two", "ANDROID-b", "Ridge Two", mid="c2"))
    assert b"just between us two" in b"".join(b.until(b"just between us two"))
    b.send(chat("ANDROID-b", "Ridge Two", "are you at the bridge", "meshfu-tak-mesh-abcdef", "Far Charlie", mid="c3"))
    assert wait(lambda: len(link.waiting) == 1)                                     # its turn comes ten seconds after the line before
    time.sleep(1.5)
    assert len(tx(c)) == before + 1
    link._chat_at -= 10                                                             # (the ten seconds, skipped)
    assert wait(lambda: len(tx(c)) == before + 2) and tx(c)[-1] == (1, None, "MFT1 D%s,Ridge Two,abcdef,are you at the bridge;" % idb)
    assert not any("just between us two" in t for _c, _p, t in tx(c))
    assert b"are you at the bridge" not in b"".join(a.read(0.5))                    # Ridge One was not sent Ridge Two's line to the far contact
    # gone: the far device disconnected there, and is taken off the maps here
    hear(c, "MFT1 Gabcdef;")
    got = b"".join(a.until(b"__forcedelete"))
    assert b"t-x-d-d" in got and b'<link uid="meshfu-tak-mesh-abcdef" relation="none" type="none"/>' in got
    assert c.get("/api/tak-mesh", headers=H).json()["far"] == []
    # everything this server sent went on the private channel, as machine lines
    assert all(ch == 1 and peer is None and (text.startswith("MFT1 ") or ": " in text) for ch, peer, text in tx(c))     # records, or chat to everyone as plain text
    state = c.get("/api/tak-mesh", headers=H).json()["state"]
    assert state["hour"]["sent"] == len(tx(c)) == 4 and state["sent"]["kind"] == "chat" and state["heard"]["kind"] == "gone"
    # a local device leaves: after a while the far site is told
    b.close()
    assert wait(lambda: idb in link.gone)
    link.gone[idb] -= M.GONE_WAIT_S
    assert wait(lambda: tx(c)[-1][2] == "MFT1 G%s;" % idb)
    a.close()


def test_the_timer_runs_in_meshfu_and_dark_stops_everything(server):
    c, link = server, server.link
    a = Device(c.port)
    a.send(sa("ANDROID-a", "Ridge One"))
    assert wait(lambda: len(link.ctx.tak_devices()) == 1)
    assert save(c, on=True, radio=c.rid, channel=1, positions=True, chat=True).status_code == 200
    assert link.running and link._task is not None
    link.next_round = time.time() - 1                                               # a round is due: the timer sends it within a second or two
    assert wait(lambda: len(tx(c)) == 1) and tx(c)[0][0] == 1 and tx(c)[0][2].startswith("MFT1 I5;P%s,Ridge One," % L.short_id("ANDROID-a"))
    assert link.next_round > time.time() + 290
    link.next_round = None
    assert c.post("/api/dark", json={"on": True}, headers=H).json()["on"] is True
    v = c.get("/api/tak-mesh", headers=H).json()
    assert v["dark"] is True
    r = c.post("/api/tak-mesh/send", headers=H)
    assert r.status_code == 400 and r.json()["detail"] == "MeshFu is dark: nothing is sent."
    link.sent.clear()
    assert c.portal.call(link.round) == {"devices": 0, "messages": 0}
    link.next_round = time.time() - 1
    time.sleep(2.5)
    assert len(tx(c)) == 1 and link.next_round is not None
    link.next_round = None
    assert c.post("/api/dark", json={"on": False}, headers=H).json()["on"] is False
    a.close()


def test_roles_and_permissions(tmp_path):
    c = start(tmp_path, optional=[])
    try:
        link = c.link
        nobody = TestClient(c.app)                                                  # not signed in
        assert nobody.get("/api/tak-mesh").status_code == 401 and nobody.put("/api/tak-mesh", json={"on": False}).status_code == 401
        assert nobody.post("/api/tak-mesh/send").status_code == 401 and nobody.get("/api/tak-mesh/choices").status_code == 401
        c.post("/api/accounts", json={"name": "vic", "role": "viewer", "password": "viewer pass"}, headers=H)
        c.post("/api/accounts", json={"name": "opal", "role": "operator", "password": "a long password"}, headers=H)
        viewer, operator = TestClient(c.app), TestClient(c.app)                     # two more browsers, same running server
        assert viewer.post("/api/login", json={"name": "vic", "password": "viewer pass"}).status_code == 200
        assert operator.post("/api/login", json={"name": "opal", "password": "a long password"}).status_code == 200
        assert viewer.get("/api/tak-mesh").status_code == 200                       # reading for viewers
        assert viewer.post("/api/tak-mesh/send").status_code == 403                 # doing for operators
        assert operator.post("/api/tak-mesh/send").status_code == 400               # (allowed; refused only because the link is off)
        assert operator.put("/api/tak-mesh", json={"on": False}).status_code == 403    # settings for administrators
        assert operator.get("/api/tak-mesh/choices").status_code == 403 and viewer.put("/api/tak-mesh", json={"on": False}).status_code == 403
        # without the two optional permissions the link can be set, says what it still needs, and neither sends nor hears
        a = Device(c.port)
        a.send(sa("ANDROID-a", "Ridge One"))
        assert wait(lambda: len(link.ctx.tak_devices()) == 1)
        v = save(c, on=True, radio=c.rid, channel=1, positions=True, chat=True).json()
        assert len(v["missing"]) == 2 and "messages:read" in v["missing"][0] and "messages:send" in v["missing"][1]
        assert c.portal.call(link.round) == {"devices": 0, "messages": 0} and "not allowed yet" in link.note
        r = c.post("/api/tak-mesh/send", headers=H)
        assert r.status_code == 400 and "not allowed yet" in r.json()["detail"]
        hear(c, "MFT1 Pabcdef,Far Charlie,44.61234,-72.40000;")
        time.sleep(0.8)
        assert tx(c) == [] and link.far == {} and b"meshfu-tak-mesh" not in b"".join(a.read())
        a.close()
    finally:
        stop(c)


def test_tak_packets_as_meshfu_itself_hands_them_over(server):
    """The demo radio cannot send TAK packets, so this format cannot be chosen on it (and is set by hand below, for
    this test only). What can be seen with MeshFu itself: a TAK packet it records reaches the plugin through
    ctx.on("packet") in the shape the plugin reads, becomes a contact on a stand-in device, and what the radio's
    driver answers to send_tak is shown."""
    c, link = server, server.link
    a = Device(c.port)
    a.send(sa("ANDROID-a", "Ridge One"))
    assert wait(lambda: len(link.ctx.tak_devices()) == 1)
    a.read()
    assert c.get("/api/tak-mesh/choices", headers=H).json()["radios"][0]["tak_packets"] is False
    r = save(c, on=True, radio=c.rid, channel=1, format="meshtastic", positions=True)
    assert r.status_code == 400 and r.json()["detail"] == "Meshtastic TAK packets need a Meshtastic radio that can send them. Choose such a radio, or the text lines format."
    assert save(c, on=True, radio=c.rid, channel=1, positions=True, chat=True).json()["conf"]["format"] == "lines"
    link._conf["format"] = "meshtastic"                                             # by hand: see above
    far = L.short_id(FAR)

    def record(ev):
        c.portal.call(c.app.state.radios.record, c.rid, dict(ev, facts=[]))
    record(tak_packet(channel=0, callsign="OPEN CHANNEL", uid="ANDROID-open"))      # on the demo radio's open channel: not read
    record(tak_packet())
    got = b"".join(a.until(b"meshfu-tak-mesh-" + far.encode()))
    assert b'uid="meshfu-tak-mesh-%s"' % far.encode() in got and b'callsign="FAR ONE"' in got and b'endpoint="*:-1:stcp"' in got and b'lat="44.6123400"' in got
    assert b'<__group name="Blue" role="Medic"/>' in got and b"<remarks>By mesh radio, through the node !aabbccdd.</remarks>" in got and b"OPEN CHANNEL" not in got
    record(tak_packet(text="Roger, moving", mid="6d1a5c0e"))
    got = b"".join(a.until(b"Roger, moving"))
    assert b"Roger, moving" in got and b'senderCallsign="FAR ONE"' in got and b'uid0="meshfu-tak-mesh-%s"' % far.encode() in got
    record(tak_packet(compressed=True))
    assert wait(lambda: c.get("/api/tak-mesh", headers=H).json()["state"]["compressed"] == 1)
    v = c.get("/api/tak-mesh", headers=H).json()
    assert [(r["name"], r["via"]) for r in v["far"]] == [("FAR ONE", "!aabbccdd")] and v["state"]["heard"]["kind"] == "chat" and v["missing"] == []
    # out: the demo radio's driver has no send_tak, and says so; the page shows what it said, and nothing went on the air
    r = c.post("/api/tak-mesh/send", headers=H)
    assert r.status_code == 400 and r.json()["detail"].startswith("A TAK packet was not sent: ")
    assert c.get("/api/tak-mesh", headers=H).json()["state"]["note"] == r.json()["detail"] and tx(c) == []
    a.close()


def test_the_plugin_in_a_process_of_its_own(tmp_path):
    """High-security mode: every plugin runs in its own process and reaches MeshFu only through ctx. The same code,
    the same rules."""
    c = start(tmp_path, own_process=True)
    try:
        assert c.link is None and "tak-mesh" in c.app.state.plugin_procs.procs
        a = Device(c.port)
        a.send(sa("ANDROID-a", "Ridge One"))
        assert wait(lambda: [r["name"] for r in c.get("/api/tak-mesh", headers=H).json()["local"]] == ["Ridge One"])
        a.read()
        r = c.put("/api/tak-mesh", json={"on": True, "radio": c.rid, "channel": 0, "positions": True}, headers=H)
        assert r.status_code == 400 and "is an open channel" in r.json()["detail"]
        assert c.put("/api/tak-mesh", json={"on": True, "radio": c.rid, "channel": 1, "positions": True, "chat": True}, headers=H).json()["conf"]["name"] == "Hikers"
        out = c.post("/api/tak-mesh/send", headers=H).json()
        assert (out["devices"], out["messages"]) == (1, 1)
        assert tx(c) == [(1, None, "MFT1 I5;P%s,Ridge One,44.50000,-72.50000,a400,tC,c12,s1.2,b87;" % L.short_id("ANDROID-a"))]
        hear(c, "MFT1 I5;Pabcdef,Far Charlie,44.61234,-72.40000,tB;Cabcdef,Far Charlie,hello from afar;")
        got = b"".join(a.until(b"hello from afar"))
        assert b'uid="meshfu-tak-mesh-abcdef"' in got and b'callsign="Far Charlie"' in got and b"hello from afar" in got and b'senderCallsign="Far Charlie"' in got
        assert [r["name"] for r in c.get("/api/tak-mesh", headers=H).json()["far"]] == ["Far Charlie"]
        a.send(chat("ANDROID-a", "Ridge One", "and hello back", mid="c1"))
        assert wait(lambda: len(tx(c)) == 2) and tx(c)[-1] == (1, None, "Ridge One: and hello back")
        a.close()
    finally:
        stop(c)


def test_only_the_chosen_groups_go_over_the_link_and_far_devices_join_a_group(tmp_path):
    """SifuTAK groups across sites: only devices in the groups chosen for the link are sent (none chosen: every
    device), and the other site's devices are put in the group chosen here (none: Everyone)."""
    link = Bare(tmp_path).link
    link.set_conf({"groups_out": "Search, Medical", "group_in": "Far team"})
    c = link.conf()
    assert c["groups_out"] == ["Search", "Medical"] and c["group_in"] == "Far team"
    assert link._sendable({"groups_out": ["search"]}) and link._sendable({"groups_out": ["Base", "Medical"]})
    assert not link._sendable({"groups_out": ["Base"]}) and not link._sendable({})
    link.set_conf({"groups_out": ""})
    assert link._sendable({"groups_out": []})                                  # none chosen: every device
    with pytest.raises(Exception):
        link.set_conf({"groups_out": ["x" * 41]})


def test_chat_to_everyone_reads_as_plain_text():
    """Chat to everyone goes out as an ordinary line, "Name: words", ASCII only and cut to fit, so it reads on the channel
    as a person would write it. The channel's key is the protection, not the text."""
    import importlib.util, pathlib
    spec = importlib.util.spec_from_file_location("tak_lines", pathlib.Path(__file__).parents[1] / "server" / "lines.py")
    L = importlib.util.module_from_spec(spec); spec.loader.exec_module(L)
    assert L.plain_chat("PROBE", "chat 100, please ignore", 200) == ("PROBE: chat 100, please ignore", False)
    text, cut = L.plain_chat("PROBE", "x" * 300, 60)
    assert cut and text.startswith("PROBE: ") and text.endswith("...") and len(text) <= 60
    assert L.plain_chat("", "hi there", 50) == ("hi there", False)
    assert L.plain_chat("Ann", "caf\u00e9", 50)[0] == "Ann: caf"
    assert L.plain_chat("Ann", "", 50) == (None, False)
