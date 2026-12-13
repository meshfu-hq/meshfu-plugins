"""Contacts beyond the mesh: a contact appears on the TAK devices and goes when removed or disabled; a line written to
it goes to that one person and to no one else, cut to what the radio carries; a line to everyone is never sent; the
20 seconds and the daily count refuse, with a line back to the writer; an answer reaches only the device that wrote;
nothing is shown or sent while a switch is off; a viewer does not see addresses.

The TAK devices here are stand-ins: plain connections on this machine sending the events a TAK app sends. The far side
is MeshFu's demo radio, which transmits nothing: what MeshFu sent on it is read from MeshFu's own record of sent
messages, and a direct message from one of its made-up nodes is handed to MeshFu through the door every radio's packets
come in by (the demo driver can act out channel messages only). The rules are also tried against a small stand-in for
ctx, where the clock, the radios, their refusals and going dark can be set at will: its SMS, email and satellite radios
are rows in a list, and "sending" on them appends to another list. No test sends through radio-sms, radio-email,
radio-iridium or a real radio."""
import asyncio, importlib.util, json, logging, os, socket, sqlite3, sys, time

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
H = {"Authorization": "Bearer tok"}
SEND = "messages:send?rate=lora:60/h,hf:12/h,ip:120/h,other:60/h"
POS = "positions:read@all?precision=exact"
ALL = [SEND, "messages:read", "nodes:read", POS]
PID = "tak-contacts"
UID = "meshfu-tak-contacts-"


def _load():
    """The plugin's server package under a name of its own (as MeshFu loads it)."""
    name = "mfp_tak_contacts_under_test"
    if name not in sys.modules:
        init = os.path.join(HERE, "server", "__init__.py")
        spec = importlib.util.spec_from_file_location(name, init, submodule_search_locations=[os.path.dirname(init)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


M = _load()


# -------------------------------------------------------------------------- the rules, against a stand-in for ctx
class RadioSaysNo(Exception):
    pass


class Ctx:
    """What the plugin uses of MeshFu, and no more. Its radios are rows in a list: a mesh radio "r1", an SMS radio
    "sm", an email radio "em", a satellite modem "sat", an APRS radio "ap", a receiver "rx" and a radio that is off."""

    def __init__(self, path):
        self.conn = sqlite3.connect(os.path.join(str(path), "p.db"), check_same_thread=False, isolation_level=None)
        self.grants = ["radios:read", "tak:read", "tak:write"] + ALL
        self.rows = [
            {"id": "r1", "protocol": "demo", "label": "Mesh one", "state": "connected", "me": "!me", "capabilities": ["channels", "direct", "position"], "max_text": 200},
            {"id": "sm", "protocol": "sms", "label": "Text modem", "state": "connected", "me": "sms-modem", "capabilities": ["direct"], "max_text": 300},
            {"id": "em", "protocol": "email", "label": "Mailbox", "state": "connected", "me": "box@example.org", "capabilities": ["direct"], "max_text": 4000},
            {"id": "sat", "protocol": "iridium", "label": "Satellite", "state": "connected", "me": "iridium-modem", "capabilities": ["channels"], "max_text": 120},
            {"id": "ap", "protocol": "aprs", "label": "APRS", "state": "connected", "me": "N0CALL", "capabilities": ["channels", "direct", "acks"], "max_text": 67},
            {"id": "rx", "protocol": "rtl433", "label": "Sensors", "state": "connected", "me": None, "capabilities": ["receive_only"], "max_text": 0},
            {"id": "off", "protocol": "meshtastic", "label": "Spare", "state": "off", "me": None, "capabilities": []}]
        self.chans = {"sat": [{"index": 0, "used": True, "name": "Satellite gateway", "private": True}],
                      "r1": [{"index": 0, "used": True, "name": "", "private": False}, {"index": 1, "used": True, "name": "Family", "private": True}]}
        self.node_rows = {"r1": [{"node_id": "!me", "long_name": "Base"}, {"node_id": "!aa01", "long_name": "Hut Alpha", "lat": 44.5, "lon": -72.5, "alt": 310, "precision": 32,
                                                                         "pos_time": 1_800_000_000.0 - 600, "last_heard": 1_800_000_000.0 - 60},
                                 {"node_id": "!aa02", "long_name": "Hut Bravo", "last_heard": 1_800_000_000.0 - 3600}],
                          "sm": [{"node_id": "sms-modem", "long_name": "SMS modem"}, {"node_id": "+15550100", "long_name": "+15550100", "last_heard": 1_800_000_000.0 - 86400}]}
        self.devices, self.is_dark, self.fail, self.most_bytes, self.ack = [], False, None, None, "sent"
        self.sent, self.things, self.puts, self.drops, self.says, self.handlers, self.audits = [], {}, [], [], [], {}, []
        self.log = logging.getLogger("tak-contacts-test")

    def db(self): return self.conn
    def on(self, event, fn): self.handlers[event] = fn
    def on_start(self, fn): pass
    def on_stop(self, fn): pass
    def dark(self): return self.is_dark
    def granted(self): return list(self.grants)
    def radios(self): return [dict(r) for r in self.rows]
    def channels(self, radio): return [dict(c) for c in self.chans.get(radio, [])]
    def tak_devices(self): return [dict(d) for d in self.devices]
    def emit(self, kind, data=None): pass
    def audit(self, text, who=None): self.audits.append(text)

    def nodes(self, radio=None):
        if "nodes:read" not in self.grants:
            raise RuntimeError("nodes:read was asked for without the grant")
        rows = [dict(n) for n in self.node_rows.get(radio, [])]
        if not any(g.startswith("positions:read") for g in self.grants):
            for n in rows:
                n["lat"] = n["lon"] = None
                n.pop("alt", None)
        return rows

    def tak_put(self, id, **spec):
        self.things[id] = spec
        self.puts.append((id, spec))
        return {"uid": UID + id}

    def tak_drop(self, id):
        self.drops.append(id)
        return self.things.pop(id, None) is not None

    def tak_say(self, text, sender=None, to=None):
        if sender is not None and sender not in self.things:
            raise ValueError("That sender is not a contact this plugin made.")
        self.says.append((text, sender, to))
        return len(self.devices) if to is None else sum(1 for d in self.devices if d["uid"] == to)

    async def send(self, radio, text, channel=0, peer=None):
        if self.is_dark:
            raise AssertionError("asked to send while dark")
        if self.fail:
            raise self.fail
        if self.most_bytes and len(text.encode()) > self.most_bytes:
            raise RadioSaysNo("That message is too long for one packet.")
        self.sent.append((radio, None if peer else channel, peer, text))
        return {"ack": self.ack}


def device(uid, name):
    return {"uid": uid, "callsign": name, "team": "Cyan", "lat": 44.5, "lon": -72.5}


class Bare:
    def __init__(self, path, on=True):
        self.ctx, self.t = Ctx(path), [1_800_000_000.0]
        self.book = M.Book(self.ctx, clock=lambda: self.t[0])
        self.ctx.devices = [device("ANDROID-a", "Ridge One"), device("ANDROID-b", "Ridge Two")]
        self.book.start()                                                           # (no event loop here: the test calls tick() and pump())
        if on:
            self.book.set_on(True)

    def add(self, name="Hut Alpha", radio="r1", peer="!aa01", **more):
        return self.book.add(dict({"name": name, "radio": radio, "peer": peer, "on": True}, **more))

    def write(self, cid, words, uid="ANDROID-a", name="Ridge One", mid=None, pump=True, room=None):
        """A TAK device writes a line to a contact (as MeshFu hands it to the plugin), and what was taken is sent."""
        if room is None:                                                            # a conversation with one contact is named for it
            room = next((c["name"] for c in self.book.contacts() if c["id"] == cid), "")
        self.ctx.handlers["tak"](None, {"what": "chat", "to": cid, "from": {"uid": uid, "callsign": name}, "text": words, "id": mid or "m%d" % len(self.book._seen), "room": room})
        if pump:
            asyncio.run(self.book.pump())

    def hear(self, radio, text, peer=None, channel=None, direction="rx"):
        self.ctx.handlers["message"](radio, {"direction": direction, "channel": channel, "peer": peer, "from_id": peer or "gw", "from_name": "x", "text": text})

    def told(self, uid="ANDROID-a"):
        """What the server said to one device, and to nobody else."""
        return [text for text, sender, to in self.ctx.says if sender is None and to == uid]

    def row(self, cid, admin=False):
        return next(r for r in self.book.view(admin)["contacts"] if r["id"] == cid)


def test_nothing_at_first_and_everything_a_request_sends_is_checked(tmp_path):
    b = Bare(tmp_path, on=False)
    book, ctx = b.book, b.ctx
    assert book.view()["conf"] == {"on": False} and book.view()["contacts"] == [] and ctx.puts == [] and book.view()["missing"] == []
    for body, words in (({"radio": "r1", "peer": "!aa01"}, "a name of 1 to 40 characters"), ({"name": "x" * 41, "radio": "r1", "peer": "!aa01"}, "1 to 40 characters"),
                        ({"name": "Tab\tbed", "radio": "r1", "peer": "!aa01"}, "1 to 40 characters"), ({"name": "All Chat Rooms", "radio": "r1", "peer": "!aa01"}, "use that name for everyone"),
                        ({"name": "ridge one", "radio": "r1", "peer": "!aa01"}, "A TAK device named ridge one is connected"),
                        ({"name": "A", "radio": "nope", "peer": "!aa01"}, "Choose one of MeshFu's radios"), ({"name": "A", "radio": "rx", "peer": "x"}, "only receives"),
                        ({"name": "A", "radio": "off", "peer": "!aa01"}, "That radio is off"), ({"name": "A", "radio": "r1", "peer": "two words"}, "its ID without spaces"),
                        ({"name": "A", "radio": "r1", "peer": ""}, "Choose a node"), ({"name": "A", "radio": "r1", "peer": "!me"}, "this server's own radio"),
                        ({"name": "A", "radio": "r1", "peer": "a?b"}, "without spaces"), ({"name": "A", "radio": "sm", "peer": "call me"}, "phone number in digits"),
                        ({"name": "A", "radio": "em", "peer": "not an address"}, "Enter an email address"), ({"name": "A", "radio": "r1", "peer": "!aa01", "to": "all"}, "the device that wrote, or to everyone"),
                        ({"name": "A", "radio": "r1", "peer": "!aa01", "daily": 0}, "from 1 to 500"), ({"name": "A", "radio": "r1", "peer": "!aa01", "daily": 501}, "from 1 to 500"),
                        ({"name": "A", "radio": "r1", "peer": "!aa01", "daily": "50"}, "from 1 to 500"), ({"name": "A", "radio": "r1", "peer": "!aa01", "daily": True}, "from 1 to 500"),
                        ({"name": "A", "radio": "r1", "peer": "!aa01", "on": "yes"}, "could not be read"), ("nothing", "could not be read")):
        with pytest.raises(M.ContactError, match=words):
            book.add(body)
    assert book.contacts() == []                                                    # a refused contact changes nothing
    a = book.add({"name": "  Hut   Alpha ", "radio": "r1", "peer": "!aa01"})
    assert M.ID.match(a["id"]) and {k: a[k] for k in ("name", "radio", "peer", "way", "protocol", "on", "to", "daily")} == {
        "name": "Hut Alpha", "radio": "r1", "peer": "!aa01", "way": "direct", "protocol": "demo", "on": False, "to": "writer", "daily": 50}       # disabled unless asked for
    s = book.add({"name": "Mother", "radio": "sm", "peer": "+1 (555) 010-0100", "on": True, "daily": 5})
    e = book.add({"name": "Office", "radio": "em", "peer": " Front.Desk@Example.ORG ", "to": "everyone"})
    g = book.add({"name": "Sat link", "radio": "sat", "peer": "whatever is typed"})
    assert (s["peer"], e["peer"], g["peer"], g["way"]) == ("+15550100100", "front.desk@example.org", "", "gateway")
    for body, words in (({"name": "hut alpha", "radio": "r1", "peer": "!aa02"}, "Another contact has that name"), ({"name": "B", "radio": "r1", "peer": "!aa01"}, "That person is a contact already"),
                        ({"name": "B", "radio": "sm", "peer": "15550100100"}, "That person is a contact already"), ({"name": "B", "radio": "em", "peer": "FRONT.DESK@example.org"}, "a contact already"),
                        ({"name": "B", "radio": "sat"}, "That radio's gateway is a contact already")):
        with pytest.raises(M.ContactError, match=words):
            book.add(body)
    # changing one: only what is sent changes; a name of its own is no clash with itself; another person starts from nothing
    assert book.edit(a["id"], {"name": "Hut Alpha", "daily": 7, "on": True})["daily"] == 7
    with pytest.raises(M.ContactError, match="Another contact has that name"):
        book.edit(a["id"], {"name": "MOTHER"})
    with pytest.raises(KeyError):
        book.edit("c00000000", {"name": "Nobody"})
    book._st(a["id"])["heard"] = 5.0
    assert book.edit(a["id"], {"radio": "r1", "peer": "!aa01", "to": "everyone"})["to"] == "everyone" and book._st(a["id"])["heard"] == 5.0
    assert book.edit(a["id"], {"peer": "!aa02"})["peer"] == "!aa02" and book._st(a["id"])["heard"] is None
    ctx.rows[0]["state"], ctx.rows[0]["capabilities"] = "off", []                    # its radio is off: the rest of it can still be changed
    assert book.edit(a["id"], {"name": "Hut A", "radio": "r1", "peer": "!aa02"})["name"] == "Hut A"
    ctx.rows[0]["state"], ctx.rows[0]["capabilities"] = "connected", ["channels", "direct"]
    # kept in the plugin's own database; what cannot be a contact in a settings file from elsewhere is left out
    again = M.Book(ctx, clock=lambda: b.t[0])
    assert again.contacts() == book.contacts() and len(again.contacts()) == 4 and again.view()["conf"]["on"] is False
    ctx.conn.execute("UPDATE kv SET value=? WHERE key='conf'", (json.dumps({"on": "yes", "contacts": [{"id": "../x", "name": "Bad"}, "text", {"id": "c0000000a", "name": "", "way": "direct"},
                                                                                              {"id": "c0000000b", "name": "Kept", "way": "direct", "radio": "r1", "peer": "!z", "daily": 9999, "on": 1}]}),))
    odd = M.Book(ctx).contacts()
    assert M.Book(ctx).view()["conf"]["on"] is False and [(c["id"], c["name"], c["daily"], c["on"], c["to"]) for c in odd] == [("c0000000b", "Kept", 50, False, "writer")]
    # forty at most
    ctx.conn.execute("DELETE FROM kv")
    full = M.Book(ctx)
    for i in range(M.MOST):
        full.add({"name": "N%d" % i, "radio": "r1", "peer": "!n%d" % i})
    with pytest.raises(M.ContactError, match="40 contacts at most"):
        full.add({"name": "One more", "radio": "r1", "peer": "!more"})
    assert book.remove(s["id"])["name"] == "Mother"
    with pytest.raises(KeyError):
        book.remove(s["id"])
    with pytest.raises(M.ContactError):
        book.set_on("yes")


def test_a_contact_is_shown_only_while_both_switches_are_on(tmp_path):
    b = Bare(tmp_path, on=False)
    book, ctx = b.book, b.ctx
    a = b.add()
    assert ctx.puts == [] and b.row(a["id"])["shown"] is False                      # the plugin's own switch is off: nothing is shown
    b.write(a["id"], "anyone there")
    assert ctx.sent == [] and b.told() == ["Not sent to Hut Alpha. This contact is disabled."]
    book.set_on(True)
    cid, spec = ctx.puts[-1]
    assert cid == a["id"] and spec["name"] == "Hut Alpha" and spec["contact"] is True and spec["type"] == "a-f-G-U-C" and spec["stale"] == M.STALE_S > M.REFRESH_S
    assert b.row(cid)["shown"] is True and b.row(cid)["place"] == "node"
    book.edit(cid, {"on": False})
    assert ctx.drops == [cid] and cid not in ctx.things and b.row(cid)["shown"] is False
    book.edit(cid, {"on": True})
    assert cid in ctx.things
    book.set_on(False)
    assert ctx.things == {} and ctx.drops == [cid, cid]
    book.set_on(True)
    book.remove(cid)
    assert ctx.things == {} and book.view()["contacts"] == []
    # shown again every five minutes, and not in between
    c = b.add()
    n = len(ctx.puts)
    b.t[0] += M.REFRESH_S - 40
    book.tick()
    assert len(ctx.puts) == n
    b.t[0] += 40
    book.tick()
    assert len(ctx.puts) == n + 1 and ctx.puts[-1][0] == c["id"]
    drops, n = list(ctx.drops), len(ctx.puts)
    book.stop()                                                                     # MeshFu stops, or the plugin is disabled: MeshFu takes its things away itself
    assert ctx.drops == drops and book.view()["contacts"][0]["shown"] is False
    book.tick()
    assert len(ctx.puts) == n                                                       # and nothing is shown while it is not running
    book.start()                                                                    # started again: shown anew at once
    assert len(ctx.puts) == n + 1 and ctx.puts[-1][0] == c["id"] and book.view()["contacts"][0]["shown"] is True


def test_where_a_contact_is(tmp_path):
    b = Bare(tmp_path)
    book, ctx = b.book, b.ctx
    a, s = b.add(), b.add("Mother", "sm", "+15550100")
    node, phone = ctx.things[a["id"]], ctx.things[s["id"]]
    assert (node["lat"], node["lon"], node["alt"], node["how"]) == (44.5, -72.5, 310.0, "m-g") and "ce" not in node
    assert "Position heard on the mesh at 2027-01-15 07:50 UTC." in node["remarks"] and node["remarks"].startswith("A mesh node, reached through MeshFu by direct message.")
    # no position: what TAK itself uses for one, never a made-up place
    assert (phone["lat"], phone["lon"], phone["how"]) == (0.0, 0.0, "h-g-i-g-o") and "ce" not in phone and "alt" not in phone and phone["remarks"].endswith("No position.")
    assert "Messages leave the mesh and are not end-to-end encrypted." in phone["remarks"] and "+15550100" not in json.dumps(phone)      # the number is never shown to TAK devices
    assert "one every 20 seconds and at most 50 a day" in phone["remarks"] and "A line longer than 300 bytes is cut." in phone["remarks"]
    assert b.row(a["id"])["place"] == "node" and b.row(s["id"])["place"] == "none"
    # it moved: shown anew at once; a few meters: not before its five minutes
    n = len(ctx.puts)
    ctx.node_rows["r1"][1]["lat"] = 44.5001
    book.tick()
    assert len(ctx.puts) == n
    ctx.node_rows["r1"][1]["lat"] = 44.51
    book.tick()
    assert len(ctx.puts) == n + 1 and ctx.things[a["id"]]["lat"] == 44.51
    # a position given only roughly says how roughly; one a day old, none, 0/0 or out of range is no position
    ctx.grants = [g for g in ctx.grants if not g.startswith("positions:read")] + ["positions:read@r1?precision=3km"]
    book.sync(again=(a["id"],))
    assert ctx.things[a["id"]]["ce"] == M.within_m(12) == 5762 and "within about 5762 m" in ctx.things[a["id"]]["remarks"]
    ctx.grants = [g for g in ctx.grants if not g.startswith("positions:read")] + ["positions:read@other"]
    book.sync(again=(a["id"],))
    assert (ctx.things[a["id"]]["lat"], ctx.things[a["id"]]["how"]) == (0.0, "h-g-i-g-o")
    ctx.grants = [g for g in ctx.grants if not g.startswith("positions:read")] + [POS]
    for change in ({"pos_time": b.t[0] - M.POS_KEEP_S - 1}, {"lat": None}, {"lat": 0, "lon": 0}, {"lat": 95}, {"lat": "44.5"}):
        was = dict(ctx.node_rows["r1"][1])
        ctx.node_rows["r1"][1].update(change)
        book.sync(again=(a["id"],))
        assert (ctx.things[a["id"]]["lat"], ctx.things[a["id"]]["lon"], ctx.things[a["id"]]["how"]) == (0.0, 0.0, "h-g-i-g-o"), change
        ctx.node_rows["r1"][1] = was
    # without the permissions nothing is asked of MeshFu, and every contact is without a position
    for grants in (["nodes:read"], [POS], []):
        ctx.grants = ["radios:read", "tak:read", "tak:write", SEND, "messages:read"] + grants
        if "nodes:read" not in grants:
            ctx.node_rows = None                                                    # (asking would fail the test)
        book.sync(again=(a["id"],))
        assert ctx.things[a["id"]]["lat"] == 0.0 and ctx.things[a["id"]]["remarks"].endswith("No position.")


def test_a_line_goes_to_that_person_alone_cut_to_what_the_radio_carries(tmp_path):
    b = Bare(tmp_path)
    book, ctx = b.book, b.ctx
    a, s, e = b.add(), b.add("Mother", "sm", "+15550100"), b.add("Office", "em", "desk@example.org")
    b.write(a["id"], "are you   at the\nhut")
    assert ctx.sent == [("r1", None, "!aa01", "Ridge One: are you at the hut")] and b.told() == []
    assert b.row(a["id"])["written"] == b.t[0] and b.row(a["id"])["sent_today"] == 1 and b.row(s["id"])["sent_today"] == 0
    # what is said to everyone, and what is no chat line, never goes out
    ctx.handlers["tak"](None, {"what": "chat", "to": None, "from": {"uid": "ANDROID-a", "callsign": "Ridge One"}, "text": "hello all", "id": "e1", "room": "All Chat Rooms"})
    ctx.handlers["tak"](None, {"what": "event", "from": {"uid": "ANDROID-a", "callsign": "Ridge One"}, "type": "a-h-G", "uid": "mk1", "xml": "<event/>"})
    ctx.handlers["tak"](None, {"what": "alert", "from": {"uid": "ANDROID-a", "callsign": "Ridge One"}, "kind": "911 Alert", "cancel": False, "uid": "x"})
    ctx.handlers["tak"](None, {"what": "chat", "to": "c12345678", "from": {"uid": "ANDROID-a", "callsign": "Ridge One"}, "text": "to a contact that is not ours", "id": "e2"})
    ctx.handlers["tak"](None, "not a dict")
    asyncio.run(book.pump())
    assert len(ctx.sent) == 1 and b.told() == []
    ctx.handlers["tak"](None, {"what": "event", "to": a["id"], "from": {"uid": "ANDROID-a", "callsign": "Ridge One"}, "type": "a-h-G", "uid": "mk1", "xml": "<event/>"})
    assert len(ctx.sent) == 1 and b.told() == ["Only chat lines reach Hut Alpha. Markers, files and other items are not sent."]
    ctx.says.clear()
    # each contact on its own radio, each cut to that radio's length; the writer is told when words were lost
    long = "Meet at the old barn by the river and bring the spare batteries for the handhelds. " * 8
    b.write(s["id"], long, uid="ANDROID-b", name="Ridge Two")
    b.write(e["id"], long, uid="ANDROID-b", name="Ridge Two")
    b.t[0] += M.GAP_S
    b.write(a["id"], "é" * 300)
    sms, mail, mesh = ctx.sent[1], ctx.sent[2], ctx.sent[3]
    assert sms[:3] == ("sm", None, "+15550100") and 290 < len(sms[3].encode()) <= 300 and sms[3].startswith("Ridge Two: Meet at the old barn") and sms[3].endswith("...")
    assert mail[:3] == ("em", None, "desk@example.org") and mail[3] == "Ridge Two: " + long.strip()        # an email carries it whole
    assert mesh[:3] == ("r1", None, "!aa01") and len(mesh[3].encode()) <= 200 and mesh[3].endswith("é...") and set(mesh[3][len("Ridge One: "):-3]) == {"é"}      # never half a character
    assert b.told("ANDROID-b") == ["Sent to Mother, but cut short: its radio carries 300 bytes in one message."]
    assert b.told() == ["Sent to Hut Alpha, but cut short: its radio carries 200 bytes in one message."]
    assert len(ctx.sent) == 4 and all(peer and channel is None for _r, channel, peer, _t in ctx.sent)       # never on a channel, never to anyone else
    # a callsign that takes much of the room gives way; the same line again (a device unsure of it) goes once
    b.t[0] += M.GAP_S
    b.write(a["id"], "short words", name="A callsign that is far too long to repeat in every message", mid="same")
    b.write(a["id"], "short words", name="A callsign that is far too long to repeat in every message", mid="same")
    assert len(ctx.sent) == 5 and ctx.sent[-1][3] == "A callsign that is far t: short words"
    # the radio takes less than it says (a call sign is added to each message): learned from its refusal, sent shorter
    ctx.says.clear()
    b.t[0] += M.GAP_S
    ctx.most_bytes = 180
    b.write(a["id"], "x" * 300)
    assert len(ctx.sent) == 6 and len(ctx.sent[-1][3]) == 176 and book.room("r1") == 176 and b.told() == ["Sent to Hut Alpha, but cut short: its radio carries 176 bytes in one message."]
    ctx.says.clear()
    b.t[0] += M.GAP_S
    ctx.most_bytes = 100                                                            # still too long after one try: said, and it does not count
    b.write(a["id"], "y" * 300)
    assert len(ctx.sent) == 6 and b.told() == ["Not sent to Hut Alpha. That message is too long for one packet."] and b.row(a["id"])["sent_today"] == 4
    # a node whose key MeshFu waits for: the writer is told the line waits
    ctx.says.clear()
    ctx.most_bytes, ctx.ack = None, "waiting: its key"
    b.write(a["id"], "one more")
    assert len(ctx.sent) == 7 and b.told() == ["The line for Hut Alpha waits for that node's key. MeshFu sends it when the key arrives."]


def test_the_twenty_seconds_and_the_daily_count_refuse_and_say_why(tmp_path):
    b = Bare(tmp_path)
    book, ctx = b.book, b.ctx
    a, s = b.add(daily=3), b.add("Mother", "sm", "+15550100", daily=1)
    b.write(a["id"], "one")
    b.write(a["id"], "two")
    assert len(ctx.sent) == 1 and b.told() == ["Not sent to Hut Alpha. Wait 20 seconds: one message every 20 seconds goes to a contact."]
    b.t[0] += 19
    b.write(a["id"], "two")
    assert len(ctx.sent) == 1 and b.told()[-1] == "Not sent to Hut Alpha. Wait 1 second: one message every 20 seconds goes to a contact."
    b.write(s["id"], "another contact has its own twenty seconds")
    assert len(ctx.sent) == 2 and ctx.sent[-1][:3] == ("sm", None, "+15550100")
    b.t[0] += 1
    b.write(a["id"], "two")
    b.t[0] += M.GAP_S
    b.write(a["id"], "three", uid="ANDROID-b", name="Ridge Two")                     # the count is the contact's, whoever writes
    assert [t for _r, _c, p, t in ctx.sent if p == "!aa01"] == ["Ridge One: one", "Ridge One: two", "Ridge Two: three"] and b.row(a["id"])["sent_today"] == 3
    b.t[0] += M.GAP_S
    b.write(a["id"], "four")
    b.write(s["id"], "second text today")
    assert len(ctx.sent) == 4 and b.told()[-2:] == ["Not sent to Hut Alpha. Today's limit of 3 messages to this contact is reached.", "Not sent to Mother. Today's limit of 1 message to this contact is reached."]
    assert b.told("ANDROID-b") == [] and book.view()["refused"] == 4                # only the writer is told
    # the count is kept across a restart, and starts over the next day
    mine = dict(ctx.handlers)
    again = M.Book(ctx, clock=lambda: b.t[0])
    ctx.handlers = mine                                                             # (the second one only reads what was kept)
    assert again.view()["contacts"][0]["sent_today"] == 3 and again.view()["contacts"][0]["written"] == book.view()["contacts"][0]["written"]
    b.t[0] += 86400
    assert b.row(a["id"])["sent_today"] == 0
    b.write(a["id"], "a new day")
    assert ctx.sent[-1][3] == "Ridge One: a new day" and b.row(a["id"])["sent_today"] == 1
    # a message the radio refused does not count, and the next may be tried at once
    ctx.fail = RadioSaysNo("The modem is not connected")
    b.t[0] += M.GAP_S
    b.write(a["id"], "will fail")
    assert b.told()[-1] == "Not sent to Hut Alpha. The modem is not connected." and b.row(a["id"])["sent_today"] == 1
    ctx.fail = None
    b.write(a["id"], "now it goes")
    assert ctx.sent[-1][3] == "Ridge One: now it goes" and b.row(a["id"])["sent_today"] == 2
    # a device that draws refusal after refusal is told a few times a minute, not each time
    ctx.says.clear()
    b.t[0] += 61
    for i in range(40):
        b.write(a["id"], "again %d" % i)                                             # the first goes, the other 39 are refused
    assert len(b.told()) == M.TELL_PER_MINUTE and [t for _r, _c, p, t in ctx.sent if p == "!aa01"][-2:] == ["Ridge One: now it goes", "Ridge One: again 0"]
    assert book.view()["refused"] == 4 + 1 + 39


def test_nothing_is_sent_while_dark_not_allowed_or_without_its_radio(tmp_path):
    b = Bare(tmp_path)
    book, ctx = b.book, b.ctx
    a = b.add()
    cid, n = a["id"], [0]

    def refused(words):
        n[0] += 1
        ctx.says.clear()
        b.t[0] += M.GAP_S
        b.write(cid, "try %d" % n[0])
        assert ctx.sent == [] and b.told() == ["Not sent to Hut Alpha. " + words], words
        assert b.row(cid)["sent_today"] == 0 and b.row(cid)["written"] is None

    ctx.is_dark = True
    refused("MeshFu is dark: nothing is sent.")
    assert book.view()["dark"] is True
    ctx.is_dark = False
    ctx.grants.remove(SEND)
    refused("Sending is not allowed yet. An administrator allows it in the Plugin manager (Contacts beyond the mesh, Permissions…).")
    assert book.view()["missing"] == ["Sending what TAK users write to the contacts is not allowed yet (messages:send)."]
    ctx.grants.append(SEND)
    ctx.fail = type("PermissionDenied", (Exception,), {})("This plugin has not been granted messages:send@r1/direct/!aa01.")      # allowed, but not for this radio
    refused("Sending is not allowed yet. An administrator allows it in the Plugin manager (Contacts beyond the mesh, Permissions…).")
    ctx.fail = type("RateLimited", (Exception,), {})("Rate limit reached; try again in 40 s.")
    refused("MeshFu's limit on what this plugin sends is reached. Try again in a minute.")
    ctx.fail = None
    ctx.rows[0]["state"] = "connecting"
    refused("Its radio is not connected.")
    assert b.row(cid)["problem"] == "Its radio is not connected."
    ctx.rows[0].update(state="connected", capabilities=["channels", "receive_only"])
    refused("Its radio cannot send direct messages now.")
    ctx.rows[0].update(capabilities=["channels", "direct"], max_text=0)
    refused("Its radio cannot send text.")
    ctx.rows[0]["max_text"] = 200
    row = ctx.rows.pop(0)
    refused("Its radio is no longer in MeshFu.")
    ctx.rows.insert(0, row)
    ctx.devices.append(device("ANDROID-c", "hut alpha"))                             # a device of the same name: the line may have been for it
    refused("A TAK device with the same name is connected, and the line may have been meant for it.")
    ctx.devices.pop()
    ctx.says.clear()                                                                # a line to a group the contact was put in is not one to that contact alone
    b.t[0] += M.GAP_S
    b.write(cid, "to the whole search group", room="Search group")
    assert ctx.sent == [] and b.told() == ["Not sent to Hut Alpha. Only lines written to this contact alone are sent, not lines to a group."]
    b.write(cid, "a conversation named by the contact's uid", room=UID + cid, pump=False)       # (as an app that names it so)
    assert len(book._later) == 1
    book._later.popleft().close()
    book._state.pop(cid)
    book.edit(cid, {"on": False})
    refused("This contact is disabled.")
    book.edit(cid, {"on": True})
    # going dark between a line being taken and its going out: not sent, and it does not count
    ctx.says.clear()
    b.t[0] += M.GAP_S
    b.write(cid, "taken, then dark", pump=False)
    ctx.is_dark = True
    asyncio.run(book.pump())
    assert ctx.sent == [] and b.told() == ["Not sent to Hut Alpha. MeshFu is dark: nothing is sent."] and b.row(cid)["sent_today"] == 0
    ctx.is_dark = False
    b.write(cid, "and now it goes")
    assert ctx.sent == [("r1", None, "!aa01", "Ridge One: and now it goes")] and b.row(cid)["problem"] == ""


def test_an_answer_goes_to_the_device_that_wrote_and_to_no_other(tmp_path):
    b = Bare(tmp_path)
    book, ctx = b.book, b.ctx
    a, s = b.add(), b.add("Mother", "sm", "+15550100")
    cid, sid = a["id"], s["id"]
    from_contacts = lambda: [(text, sender, to) for text, sender, to in ctx.says if sender is not None]
    # nobody wrote yet: to no TAK device, counted on the page
    b.hear("r1", "is anyone there", peer="!aa01")
    assert from_contacts() == [] and b.row(cid)["missed"] == 1 and b.row(cid)["heard"] == b.t[0] and b.row(cid)["writer"] == ""
    b.write(cid, "yes, here")
    assert b.row(cid)["missed"] == 0 and b.row(cid)["writer"] == "Ridge One"
    b.hear("r1", "good,  come\nup", peer="!aa01")
    assert from_contacts() == [("good,  come\nup", cid, "ANDROID-a")]
    # what is not from that person on that radio is not an answer
    b.hear("r1", "from another node", peer="!aa02")
    b.hear("r1", "on a channel", channel=1)
    b.hear("sm", "from another radio", peer="!aa01")
    b.hear("r1", "what this server sent itself", peer="!aa01", direction="tx")
    b.hear("r1", "   ", peer="!aa01")
    assert len(from_contacts()) == 1
    # a phone answers as the modem writes its number
    b.write(sid, "call when you can", uid="ANDROID-b", name="Ridge Two")
    b.hear("sm", "will do", peer="15550100")
    assert from_contacts()[-1] == ("will do", sid, "ANDROID-b")
    # whoever wrote last gets the answers
    b.t[0] += M.GAP_S
    b.write(cid, "and from me", uid="ANDROID-b", name="Ridge Two")
    b.hear("r1", "hello both", peer="!aa01")
    assert from_contacts()[-1] == ("hello both", cid, "ANDROID-b") and b.row(cid)["writer"] == "Ridge Two"
    # a day after the last line: to nobody again
    b.t[0] += M.WRITER_KEEP_S + 1
    b.hear("r1", "a day later", peer="!aa01")
    assert len(from_contacts()) == 3 and b.row(cid)["missed"] == 1 and b.row(cid)["writer"] == ""
    # set to everyone connected by an administrator: to all, whoever wrote
    book.edit(cid, {"to": "everyone"})
    b.hear("r1", "for all of you", peer="!aa01")
    assert from_contacts()[-1] == ("for all of you", cid, None)
    # a long email is cut; a flood from one person is passed on only so fast
    e = b.add("Office", "em", "desk@example.org", to="everyone")
    b.hear("em", "w" * 3000, peer="desk@example.org")
    assert from_contacts()[-1][0] == "w" * M.SAY_MOST + " ... (cut)"
    for i in range(M.IN_PER_MINUTE + 9):
        b.hear("em", "flood %d" % i, peer="Desk@Example.org")
    assert len([1 for _t, sender, _to in from_contacts() if sender == e["id"]]) == M.IN_PER_MINUTE and b.row(e["id"])["missed"] == 10
    # disabled: nothing is passed on
    n = len(from_contacts())
    book.edit(cid, {"on": False})
    b.hear("r1", "to a disabled contact", peer="!aa01")
    book.edit(cid, {"on": True})
    book.set_on(False)
    b.hear("r1", "while the plugin's switch is off", peer="!aa01")
    assert len(from_contacts()) == n


def test_an_answer_waits_for_its_device_to_connect(tmp_path):
    b = Bare(tmp_path)
    book, ctx = b.book, b.ctx
    cid = b.add()["id"]
    b.write(cid, "back in a while")
    ctx.devices = [device("ANDROID-b", "Ridge Two")]                                 # Ridge One has disconnected
    for i in range(M.HELD_MOST + 2):
        b.hear("r1", "answer %d" % i, peer="!aa01")
    assert b.row(cid)["waiting"] == M.HELD_MOST and b.row(cid)["missed"] == 2        # a few wait; the oldest give way
    ctx.says.clear()
    ctx.handlers["tak"](None, {"what": "report", "device": device("ANDROID-b", "Ridge Two")})
    assert ctx.says == [] and b.row(cid)["waiting"] == M.HELD_MOST                    # another device reports: not for it
    ctx.devices.append(device("ANDROID-a", "Ridge One"))
    ctx.handlers["tak"](None, {"what": "report", "device": device("ANDROID-a", "Ridge One")})
    assert ctx.says == [("answer %d" % i, cid, "ANDROID-a") for i in range(2, M.HELD_MOST + 2)] and b.row(cid)["waiting"] == 0
    # one that waited a day is forgotten, and counted
    ctx.devices = []
    b.t[0] += 60
    b.hear("r1", "nobody home", peer="!aa01")
    assert b.row(cid)["waiting"] == 1
    b.t[0] += M.WRITER_KEEP_S + 1
    book.tick()
    assert b.row(cid)["waiting"] == 0 and b.row(cid)["missed"] == 3
    # the contact is shown anew before it speaks when it is no longer on the devices
    ctx.devices = [device("ANDROID-a", "Ridge One")]
    b.write(cid, "again")
    ctx.things.clear()                                                              # (its time ran out, say)
    b.hear("r1", "still here", peer="!aa01")
    assert cid in ctx.things and ctx.says[-1] == ("still here", cid, "ANDROID-a")


def test_a_satellite_modem_is_one_contact_on_its_private_gateway_channel(tmp_path):
    b = Bare(tmp_path)
    book, ctx = b.book, b.ctx
    g = b.add("Sat link", "sat", "")
    gid = g["id"]
    assert g["way"] == "gateway" and b.row(gid)["kind"] == "satellite" and ctx.things[gid]["lat"] == 0.0 and "by satellite" in ctx.things[gid]["remarks"]
    b.write(gid, "all well at camp, " * 20)
    assert len(ctx.sent) == 1 and ctx.sent[0][:3] == ("sat", 0, None) and len(ctx.sent[0][3]) == 120 and ctx.sent[0][3].endswith("...")
    b.hear("sat", "copy that", channel=0)
    assert ctx.says[-1] == ("copy that", gid, "ANDROID-a")
    b.hear("sat", "on another slot", channel=3)
    assert ctx.says[-1][0] == "copy that"
    ctx.chans["sat"][0]["private"] = False                                          # never on a channel that is open
    ctx.says.clear()
    b.t[0] += M.GAP_S
    b.write(gid, "must not go")
    b.hear("sat", "and is not read", channel=0)
    assert len(ctx.sent) == 1 and ctx.says == [("Not sent to Sat link. The radio's gateway channel is missing or not private: nothing is sent on it.", None, "ANDROID-a")]
    # a mesh radio is never reached this way, private channel or not
    ctx.rows[0]["capabilities"] = ["channels"]
    with pytest.raises(M.ContactError, match="has no direct messages"):
        book.add({"name": "No way", "radio": "r1", "peer": "!aa02"})


def test_the_page_gets_addresses_only_for_administrators(tmp_path):
    b = Bare(tmp_path)
    book, ctx = b.book, b.ctx
    s, e, p = b.add("Mother", "sm", "+15550100"), b.add("Office", "em", "desk@example.org"), b.add("Digi", "ap", "n0call-7")
    b.write(s["id"], "hello")
    b.hear("sm", "hi", peer="+15550100")
    seen = json.dumps(book.view(admin=False))
    assert "15550100" not in seen and "example.org" not in seen and "N0CALL" not in seen and all("peer" not in r for r in book.view()["contacts"])
    assert [r["peer"] for r in book.view(admin=True)["contacts"]] == ["+15550100", "desk@example.org", "N0CALL-7"]
    assert [(r["kind"], r["privacy"], r["radio_label"]) for r in book.view()["contacts"]] == [("sms", "sms", "Text modem"), ("email", "email", "Mailbox"), ("mesh", "clear", "APRS")]
    shown = json.dumps([ctx.puts, ctx.says, ctx.audits])
    assert "15550100" not in shown and "example.org" not in shown and "N0CALL" not in shown      # nor do the TAK devices
    assert "sent in the clear" in ctx.things[p["id"]]["remarks"] and "by email" in ctx.things[e["id"]]["remarks"]
    # the chooser: the radios that can reach one person, with what MeshFu has heard on each
    ch = book.choices()
    rows = {r["id"]: r for r in ch["radios"]}
    assert ch["nodes"] is True and [(r["id"], r["way"]) for r in ch["radios"]] == [("r1", "direct"), ("sm", "direct"), ("em", "direct"), ("sat", "gateway"), ("ap", "direct"), ("rx", ""), ("off", "")]
    assert [(n["id"], n["name"], n["taken"]) for n in rows["r1"]["peers"]] == [("!aa01", "Hut Alpha", False), ("!aa02", "Hut Bravo", False)]      # not this server's own radio
    assert [(n["id"], n["taken"]) for n in rows["sm"]["peers"]] == [("+15550100", True)] and rows["sat"]["peers"] == [] and rows["sat"]["taken"] is False
    assert rows["rx"]["why"] == "That radio only receives." and rows["off"]["why"].startswith("That radio is off.") and (rows["sm"]["room"], rows["sat"]["room"]) == (300, 120)
    ctx.grants.remove("nodes:read")
    ctx.node_rows = None                                                            # (asking would fail the test)
    ch = book.choices()
    assert ch["nodes"] is False and all(r["peers"] == [] for r in ch["radios"])


def test_grants_are_read_from_ctx_alone(tmp_path):
    b = Bare(tmp_path)
    assert M.granted(b.ctx, "messages:send") and M.granted(b.ctx, "positions:read") and not M.granted(b.ctx, "contacts:read")
    b.ctx.grants = ["messages:send@r2?rate=lora:6/h"]
    assert M.granted(b.ctx, "messages:send") and not M.granted(b.ctx, "messages:read")
    assert M.position_bits(["positions:read@all?precision=exact"], "r1") == 32 and M.position_bits(["positions:read@r2"], "r1") == 0
    assert M.position_bits(["positions:read", "positions:read@r1?precision=1500m"], "r1") == 13 and M.within_m(32) == 0
    assert M.fit("abc", 3) == ("abc", False) and M.fit("abcdefgh", 6) == ("abc...", True) and M.fit("ééé", 5) == ("é...", True)
    src = open(os.path.join(HERE, "server", "__init__.py")).read()
    assert "meshfu.plugin_host" not in src and "import meshfu" not in src and "from meshfu" not in src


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
        assert c0.put("/api/plugins/v2/" + PID, json={"enabled": True, "optional": list(optional)}, headers=H).json()["enabled"]
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    try:
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()          # a free port, asked of the system
        c.put("/api/plugins/takdevices", json={"enabled": True}, headers=H)
        assert "Listening" in c.put("/api/tak", json={"files": {"on": False}, "serve": {"on": True, "port": port}}, headers=H).json()["note"]["serve"]
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
        assert wait(lambda: (c.app.state.host.get(rid).status or {}).get("state") == "connected" and len(c.app.state.store.nodes(rid)) >= 5, 15)
        inside = c.app.state.phost.ctxs.get(PID)                                    # (not there when the plugin runs in a process of its own)
        c.port, c.rid, c.book = port, rid, inside.book if inside else None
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
    """What MeshFu sent on its radios, from its own record: (channel, peer, text)."""
    return [(m["channel"], m["peer"], m["text"]) for m in c.app.state.store._all("SELECT peer, channel, text FROM messages WHERE direction='tx' ORDER BY id")]


def answer(c, text, node="!demo0001", name="Alpha"):
    """The demo radio's side of a direct conversation: a message from one of its made-up nodes to this server, taken in
    as every radio's packets are."""
    c.app.state.radios.record(c.rid, {"t": time.time(), "dir": "rx", "via": "radio", "src": node, "dst": "!demo0000", "kind": "text",
                                      "facts": [{"fact": "message", "direction": "rx", "channel": None, "peer": node, "from_id": node, "from_name": name, "text": text}]})


def add(c, name="Hut Alpha", peer="!demo0001", **more):
    r = c.post("/api/tak-contacts/contacts", json=dict({"name": name, "radio": c.rid, "peer": peer, "on": True}, **more), headers=H)
    assert r.status_code == 200, r.text
    return next(x["id"] for x in r.json()["contacts"] if x["name"] == name)


def view(c, who=None):
    return (who or c).get("/api/tak-contacts", **({} if who else {"headers": H})).json()


def row(c, cid):
    return next(r for r in view(c)["contacts"] if r["id"] == cid)


def two(c):
    a, b = Device(c.port), Device(c.port)
    a.send(sa("ANDROID-a", "Ridge One")); b.send(sa("ANDROID-b", "Ridge Two", team="Blue", lat=44.52, lon=-72.48))
    assert wait(lambda: view(c)["devices"] == 2)
    a.read(); b.read()
    return a, b


def test_a_contact_appears_on_the_devices_and_goes_when_disabled_or_removed(server):
    c = server
    a, b = two(c)
    v = view(c)
    assert v["conf"] == {"on": False} and v["contacts"] == [] and v["missing"] == [] and v["dark"] is False and v["running"] is True
    assert sorted(c.book.ctx.granted()) == sorted(["radios:read", "tak:read", "tak:write"] + ALL)
    # the plugin enabled, a contact added and enabled, the plugin's own switch still off: nothing is shown, nothing can be written to
    cid = add(c)
    uid = (UID + cid).encode()
    a.send(chat("ANDROID-a", "Ridge One", "before the switch", UID + cid, "Hut Alpha", mid="c0"))
    got = b"".join(a.read(1.0))
    assert b'uid="%s"' % uid not in got and b"b-t-f-s" in got and UID.encode() not in b"".join(b.read())      # no such contact: the line comes back as TAK's own "not delivered"
    assert tx(c) == [] and row(c, cid)["shown"] is False
    # the switch: the contact is on both devices, where the node reported to be, and can be written to
    assert c.put("/api/tak-contacts", json={"on": True}, headers=H).json()["conf"] == {"on": True}
    got = b"".join(a.until(uid))
    assert b'uid="%s"' % uid in got and b'type="a-f-G-U-C"' in got and b'callsign="Hut Alpha"' in got and b'endpoint="*:-1:stcp"' in got and b'<uid Droid="Hut Alpha"/>' in got
    assert b'lat="47.0000000" lon="8.0000000" hae="300.0" ce="9999999"' in got and b'how="m-g"' in got and b"A mesh node, reached through MeshFu by direct message." in got
    assert b"!demo0001" not in got and uid in b"".join(b.until(uid))
    assert row(c, cid)["shown"] is True and row(c, cid)["place"] == "node" and row(c, cid)["problem"] == ""
    late = Device(c.port)                                                           # a device that connects later gets it too
    assert uid in b"".join(late.until(uid, 3))
    late.close()
    # a contact that is no mesh node MeshFu has a position for: TAK's own "no position", never a made-up place
    far = add(c, "Far Cabin", "!demo0042")
    got = b"".join(a.until((UID + far).encode()))
    assert b'lat="0.0000000" lon="0.0000000" hae="9999999" ce="9999999" le="9999999"' in got and b'how="h-g-i-g-o"' in got and b"No position." in got and row(c, far)["place"] == "none"
    a.read(); b.read()
    # disabled: taken off the devices at once; enabled: back; removed: gone
    assert c.put("/api/tak-contacts/contacts/" + cid, json={"on": False}, headers=H).status_code == 200
    got = b"".join(a.until(b"__forcedelete"))
    assert b"t-x-d-d" in got and b'<link uid="%s" relation="none" type="none"/>' % uid in got and (UID + far).encode() not in got and row(c, cid)["shown"] is False
    assert b'<link uid="%s"' % uid in b"".join(b.until(b"__forcedelete"))
    assert c.put("/api/tak-contacts/contacts/" + cid, json={"on": True, "name": "Hut A"}, headers=H).status_code == 200
    assert b'callsign="Hut A"' in b"".join(a.until(uid))
    assert c.delete("/api/tak-contacts/contacts/" + cid, headers=H).status_code == 200
    assert b'<link uid="%s"' % uid in b"".join(a.until(b"__forcedelete")) and [r["name"] for r in view(c)["contacts"]] == ["Far Cabin"]
    assert c.delete("/api/tak-contacts/contacts/" + cid, headers=H).status_code == 404 and c.put("/api/tak-contacts/contacts/" + cid, json={"on": True}, headers=H).status_code == 404
    # the plugin's switch off: everything it showed goes
    a.read(); b.read()
    assert c.put("/api/tak-contacts", json={"on": False}, headers=H).json()["contacts"][0]["shown"] is False
    assert b'<link uid="%s"' % (UID + far).encode() in b"".join(a.until(b"__forcedelete"))
    assert c.get("/api/tak", headers=H).json()["things"] == [] and tx(c) == []
    # what a request sends is checked, in words
    for body, words in (({"name": "Ridge One", "radio": c.rid, "peer": "!demo0003"}, "A TAK device named Ridge One is connected"), ({"name": "X", "radio": "nope", "peer": "!demo0003"}, "Choose one of MeshFu's radios"),
                        ({"name": "X", "radio": c.rid, "peer": "!demo0000"}, "this server's own radio"), ({"name": "X", "radio": c.rid, "peer": "!demo0042"}, "a contact already")):
        r = c.post("/api/tak-contacts/contacts", json=body, headers=H)
        assert r.status_code == 400 and words in r.json()["detail"]
    assert c.put("/api/tak-contacts", json={"on": "yes"}, headers=H).status_code == 400
    a.close(); b.close()


def test_a_line_reaches_that_person_alone_and_the_answer_only_its_writer(server):
    c = server
    a, b = two(c)
    cid = add(c)
    uid = (UID + cid).encode()
    c.put("/api/tak-contacts", json={"on": True}, headers=H)
    a.until(uid); b.until(uid)
    # Ridge One writes to the contact: one direct message to that node, and nothing to Ridge Two
    a.send(chat("ANDROID-a", "Ridge One", "are you at the hut", UID + cid, "Hut Alpha", mid="c1"))
    assert wait(lambda: tx(c) == [(None, "!demo0001", "Ridge One: are you at the hut")])
    assert b"are you at the hut" not in b"".join(b.read(0.8)) and b"b-t-f-s" not in b"".join(a.read())       # and Ridge One is not told it failed
    assert row(c, cid)["sent_today"] == 1 and row(c, cid)["written"] and row(c, cid)["writer"] == "Ridge One"
    # a line to everyone reaches the other device and is never sent out; nor is what two devices write to each other
    a.send(chat("ANDROID-a", "Ridge One", "hello all", mid="c2"))
    assert b"hello all" in b"".join(b.until(b"hello all"))
    a.send(chat("ANDROID-a", "Ridge One", "just between us two", "ANDROID-b", "Ridge Two", mid="c3"))
    assert b"just between us two" in b"".join(b.until(b"just between us two"))
    time.sleep(0.5)
    assert len(tx(c)) == 1
    # the answer: from the contact, to Ridge One alone
    answer(c, "yes, come up")
    got = b"".join(a.until(b"yes, come up"))
    assert b"yes, come up" in got and b'senderCallsign="Hut Alpha"' in got and b'uid0="%s"' % uid in got and b'chatroom="Ridge One"' in got
    assert b"yes, come up" not in b"".join(b.read(1.0))
    assert row(c, cid)["heard"] and row(c, cid)["missed"] == 0
    # what another node writes, and what that node says on a channel, is nobody's answer
    answer(c, "from a node that is no contact", node="!demo0002", name="Bravo")
    assert c.post("/api/radios/%s/call" % c.rid, json={"method": "hear", "args": {"text": "said on the open channel", "channel": 0, "name": "Alpha"}}, headers=H).status_code == 200
    got = b"".join(a.read(1.0) + b.read(0.3))
    assert b"from a node that is no contact" not in got and b'senderCallsign="Hut Alpha"' not in got
    # twenty seconds later a long line: cut to what the demo radio carries (200 bytes), and its writer told
    c.book._state[cid]["at"] -= 20
    long = "Bring the spare batteries and the long rope up to the hut before dark. " * 6
    a.send(chat("ANDROID-a", "Ridge One", long, UID + cid, "Hut Alpha", mid="c4"))
    assert wait(lambda: len(tx(c)) == 2)
    sent = tx(c)[-1]
    assert sent[:2] == (None, "!demo0001") and 190 < len(sent[2].encode()) <= 200 and sent[2].startswith("Ridge One: Bring the spare batteries") and sent[2].endswith("...")
    got = b"".join(a.until(b"cut short"))
    assert b"Sent to Hut Alpha, but cut short: its radio carries 200 bytes in one message." in got and b'uid0="meshfu-server-' in got and b"cut short" not in b"".join(b.read(0.5))
    # Ridge Two writes: the next answer is Ridge Two's alone
    c.book._state[cid]["at"] -= 20
    b.send(chat("ANDROID-b", "Ridge Two", "and me", UID + cid, "Hut Alpha", mid="c5"))
    assert wait(lambda: len(tx(c)) == 3) and tx(c)[-1] == (None, "!demo0001", "Ridge Two: and me")
    answer(c, "hello Ridge Two")
    assert b"hello Ridge Two" in b"".join(b.until(b"hello Ridge Two")) and b"hello Ridge Two" not in b"".join(a.read(1.0))
    # everything this server sent went to that one node, as a direct message
    assert all(channel is None and peer == "!demo0001" for channel, peer, _text in tx(c)) and row(c, cid)["sent_today"] == 3
    # an answer for a device that has disconnected waits, and is said when it is back
    b.close()
    assert wait(lambda: view(c)["devices"] == 1)
    answer(c, "are you still there")
    assert wait(lambda: row(c, cid)["waiting"] == 1) and b"are you still there" not in b"".join(a.read(0.8))
    b2 = Device(c.port)
    b2.send(sa("ANDROID-b", "Ridge Two", team="Blue"))
    assert b"are you still there" in b"".join(b2.until(b"are you still there")) and row(c, cid)["waiting"] == 0
    # nobody wrote within a day: to no TAK device, counted on the page; set to everyone connected: to both
    c.book._state[cid]["writer"]["t"] -= 24 * 3600 + 5
    answer(c, "a day later")
    assert wait(lambda: row(c, cid)["missed"] == 1) and b"a day later" not in b"".join(a.read(0.6) + b2.read(0.3)) and row(c, cid)["writer"] == ""
    assert c.put("/api/tak-contacts/contacts/" + cid, json={"to": "everyone"}, headers=H).status_code == 200
    answer(c, "for everyone connected")
    assert b"for everyone connected" in b"".join(a.until(b"for everyone connected")) and b"for everyone connected" in b"".join(b2.until(b"for everyone connected"))
    a.close(); b2.close()


def test_the_rate_and_the_daily_count_refuse_with_a_line_back_to_the_writer(server):
    c = server
    a, b = two(c)
    cid = add(c, daily=2)
    c.put("/api/tak-contacts", json={"on": True}, headers=H)
    a.until((UID + cid).encode()); b.read()
    a.send(chat("ANDROID-a", "Ridge One", "first", UID + cid, "Hut Alpha", mid="r1"))
    assert wait(lambda: len(tx(c)) == 1)
    a.send(chat("ANDROID-a", "Ridge One", "second, at once", UID + cid, "Hut Alpha", mid="r2"))
    got = b"".join(a.until(b"Not sent to Hut Alpha"))
    assert b"Not sent to Hut Alpha. Wait " in got and b"one message every 20 seconds goes to a contact." in got and b'uid0="meshfu-server-' in got and b'chatroom="Ridge One"' in got
    assert len(tx(c)) == 1 and b"Not sent" not in b"".join(b.read(0.6))              # the writer is told, nobody else
    c.book._state[cid]["at"] -= 20
    a.send(chat("ANDROID-a", "Ridge One", "second", UID + cid, "Hut Alpha", mid="r3"))
    assert wait(lambda: len(tx(c)) == 2)
    c.book._state[cid]["at"] -= 20
    a.send(chat("ANDROID-a", "Ridge One", "third", UID + cid, "Hut Alpha", mid="r4"))
    assert b"Not sent to Hut Alpha. Today's limit of 2 messages to this contact is reached." in b"".join(a.until(b"limit of 2"))
    assert [t for _c, _p, t in tx(c)] == ["Ridge One: first", "Ridge One: second"] and row(c, cid)["sent_today"] == 2 and view(c)["refused"] == 2
    assert c.put("/api/tak-contacts/contacts/" + cid, json={"daily": 3}, headers=H).status_code == 200     # the administrator allows one more
    a.send(chat("ANDROID-a", "Ridge One", "third", UID + cid, "Hut Alpha", mid="r5"))
    assert wait(lambda: len(tx(c)) == 3)
    a.close(); b.close()


def test_with_a_switch_off_nothing_is_shown_or_sent_and_dark_stops_everything(server):
    c = server
    a, b = two(c)
    cid = add(c)
    uid = UID + cid
    said = lambda words, mid: {"what": "chat", "to": cid, "from": {"uid": "ANDROID-a", "callsign": "Ridge One"}, "text": words, "id": mid, "room": "Hut Alpha"}
    # the plugin's switch is off
    a.send(chat("ANDROID-a", "Ridge One", "switch off", uid, "Hut Alpha", mid="s1"))
    answer(c, "an answer while it is off")
    time.sleep(0.8)
    assert tx(c) == [] and uid.encode() not in b"".join(b.read()) and c.get("/api/tak", headers=H).json()["things"] == []
    c.portal.call(c.book._on_tak, said("handed to the plugin all the same", "s2"))  # (no device can address a contact that is not shown)
    time.sleep(0.4)
    assert tx(c) == [] and b"Not sent to Hut Alpha. This contact is disabled." in b"".join(a.until(b"Not sent"))
    # the contact's own switch is off
    c.put("/api/tak-contacts", json={"on": True}, headers=H)
    a.until(uid.encode()); b.read()
    c.put("/api/tak-contacts/contacts/" + cid, json={"on": False}, headers=H)
    a.until(b"__forcedelete"); b.read()
    a.send(chat("ANDROID-a", "Ridge One", "contact off", uid, "Hut Alpha", mid="s3"))
    answer(c, "an answer while the contact is off")
    time.sleep(0.8)
    assert tx(c) == [] and b"an answer while" not in b"".join(a.read() + b.read()) and row(c, cid)["heard"] is None
    c.put("/api/tak-contacts/contacts/" + cid, json={"on": True}, headers=H)
    a.until(uid.encode())
    # dark: MeshFu closes its TAK server, so no device is connected to write; a line handed to the plugin is not sent
    assert c.post("/api/dark", json={"on": True}, headers=H).json()["on"] is True
    assert view(c)["dark"] is True and view(c)["devices"] == 0
    c.portal.call(c.book._on_tak, said("while dark", "s4"))
    time.sleep(0.5)
    assert tx(c) == [] and view(c)["refused"] == 2 and row(c, cid)["sent_today"] == 0
    assert c.post("/api/dark", json={"on": False}, headers=H).json()["on"] is False
    a.close(); b.close()


def test_disabling_the_plugin_takes_its_contacts_off_at_once_and_enabling_it_brings_them_back(server):
    """In the Plugin manager: MeshFu takes what the plugin showed off the devices itself, tells it nothing while it is
    disabled, and keeps its listener, so that a line written after it is enabled again reaches it."""
    c = server
    a, b = two(c)
    cid = add(c)
    uid = (UID + cid).encode()
    c.put("/api/tak-contacts", json={"on": True}, headers=H)
    a.until(uid); b.until(uid)
    r = c.put("/api/plugins/v2/" + PID, json={"enabled": False}, headers=H)
    assert r.status_code == 200 and r.json()["enabled"] is False
    assert b'<link uid="%s"' % uid in b"".join(a.until(b"__forcedelete")) and b'<link uid="%s"' % uid in b"".join(b.until(b"__forcedelete"))
    assert c.get("/api/tak", headers=H).json()["things"] == [] and c.get("/api/tak-contacts", headers=H).status_code == 404
    a.send(chat("ANDROID-a", "Ridge One", "while it is disabled", UID + cid, "Hut Alpha", mid="d1"))
    answer(c, "an answer while it is disabled")
    time.sleep(0.8)
    assert tx(c) == [] and b"an answer while it is disabled" not in b"".join(a.read() + b.read())
    assert c.put("/api/plugins/v2/" + PID, json={"enabled": True, "optional": ALL}, headers=H).json()["enabled"] is True
    assert uid in b"".join(a.until(uid)) and uid in b"".join(b.until(uid))
    assert row(c, cid)["shown"] is True and row(c, cid)["sent_today"] == 0 and row(c, cid)["heard"] is None
    a.send(chat("ANDROID-a", "Ridge One", "back again", UID + cid, "Hut Alpha", mid="d2"))
    assert wait(lambda: tx(c) == [(None, "!demo0001", "Ridge One: back again")])
    answer(c, "welcome back")
    assert b"welcome back" in b"".join(a.until(b"welcome back")) and b"welcome back" not in b"".join(b.read(0.8))
    a.close(); b.close()


def test_a_viewer_does_not_see_addresses_and_only_administrators_change_anything(server):
    c = server
    cid = add(c, "Hut Bravo", "!demo0002")
    c.put("/api/tak-contacts", json={"on": True}, headers=H)
    nobody = TestClient(c.app)                                                      # not signed in
    for call in (lambda: nobody.get("/api/tak-contacts"), lambda: nobody.get("/api/tak-contacts/choices"), lambda: nobody.put("/api/tak-contacts", json={"on": False}),
                 lambda: nobody.post("/api/tak-contacts/contacts", json={}), lambda: nobody.put("/api/tak-contacts/contacts/" + cid, json={}), lambda: nobody.delete("/api/tak-contacts/contacts/" + cid)):
        assert call().status_code == 401
    c.post("/api/accounts", json={"name": "vic", "role": "viewer", "password": "viewer pass"}, headers=H)
    c.post("/api/accounts", json={"name": "opal", "role": "operator", "password": "a long password"}, headers=H)
    viewer, operator = TestClient(c.app), TestClient(c.app)                         # two more browsers, same running server
    assert viewer.post("/api/login", json={"name": "vic", "password": "viewer pass"}).status_code == 200
    assert operator.post("/api/login", json={"name": "opal", "password": "a long password"}).status_code == 200
    for who in (viewer, operator):
        r = who.get("/api/tak-contacts")
        assert r.status_code == 200 and [x["name"] for x in r.json()["contacts"]] == ["Hut Bravo"] and "peer" not in r.json()["contacts"][0] and "!demo0002" not in r.text
        assert r.json()["contacts"][0]["kind"] == "mesh" and r.json()["contacts"][0]["radio"] == c.rid
        assert who.get("/api/tak-contacts/choices").status_code == 403 and who.put("/api/tak-contacts", json={"on": False}).status_code == 403
        assert who.post("/api/tak-contacts/contacts", json={"name": "X", "radio": c.rid, "peer": "!demo0003"}).status_code == 403
        assert who.put("/api/tak-contacts/contacts/" + cid, json={"on": False}).status_code == 403 and who.delete("/api/tak-contacts/contacts/" + cid).status_code == 403
    assert view(c)["contacts"][0]["peer"] == "!demo0002" and view(c)["conf"]["on"] is True
    ch = c.get("/api/tak-contacts/choices", headers=H).json()
    demo = next(r for r in ch["radios"] if r["id"] == c.rid)
    assert ch["nodes"] is True and (demo["way"], demo["kind"], demo["privacy"], demo["room"], demo["connected"]) == ("direct", "mesh", "mesh", 200, True)
    assert sorted((n["id"], n["name"], n["taken"]) for n in demo["peers"]) == [("!demo0001", "Alpha", False), ("!demo0002", "Bravo", True), ("!demo0003", "Charlie", False),
                                                                                 ("!demo0004", "Delta", False), ("!demo0005", "Echo", False)]
    # nor is the address in what the TAK devices get, or in the audit log
    a = Device(c.port)
    got = b"".join(a.until((UID + cid).encode(), 3))
    assert (UID + cid).encode() in got and b"!demo0002" not in got
    assert "!demo0002" not in json.dumps(c.app.state.store._all("SELECT who, what, detail FROM audit")) and "contact added: Hut Bravo (mesh on the radio" in json.dumps(c.app.state.store._all("SELECT detail FROM audit"))
    a.close()


def test_without_the_optional_permissions(tmp_path):
    c = start(tmp_path, optional=[])
    try:
        a = Device(c.port)
        a.send(sa("ANDROID-a", "Ridge One"))
        assert wait(lambda: view(c)["devices"] == 1)
        cid = add(c)                                                                # typed by hand: the chooser has no nodes to offer
        assert c.get("/api/tak-contacts/choices", headers=H).json()["nodes"] is False
        v = c.put("/api/tak-contacts", json={"on": True}, headers=H).json()
        assert len(v["missing"]) == 2 and "messages:send" in v["missing"][0] and "messages:read" in v["missing"][1]
        got = b"".join(a.until((UID + cid).encode()))                               # shown, without a position: it may not read any
        assert b'lat="0.0000000" lon="0.0000000"' in got and b'how="h-g-i-g-o"' in got and row(c, cid)["place"] == "none"
        a.send(chat("ANDROID-a", "Ridge One", "can you hear me", UID + cid, "Hut Alpha", mid="p1"))
        assert b"Not sent to Hut Alpha. Sending is not allowed yet" in b"".join(a.until(b"Not sent"))
        answer(c, "an answer it may not read")
        time.sleep(0.8)
        assert tx(c) == [] and b"an answer it may not read" not in b"".join(a.read()) and row(c, cid)["heard"] is None
        assert "permission denied" not in json.dumps(c.app.state.store._all("SELECT what FROM audit"))      # and it never asked for what it was not given
        a.close()
    finally:
        stop(c)


def test_the_plugin_in_a_process_of_its_own(tmp_path):
    """High-security mode: every plugin runs in its own process and reaches MeshFu only through ctx. The same code,
    the same rules."""
    c = start(tmp_path, own_process=True)
    try:
        assert c.book is None and PID in c.app.state.plugin_procs.procs
        a, b = two(c)
        cid = add(c)
        uid = (UID + cid).encode()
        assert c.put("/api/tak-contacts", json={"on": True}, headers=H).json()["conf"] == {"on": True}
        got = b"".join(a.until(uid))
        assert b'callsign="Hut Alpha"' in got and b'endpoint="*:-1:stcp"' in got and b'lat="47.0000000" lon="8.0000000"' in got
        a.send(chat("ANDROID-a", "Ridge One", "from a process of its own", UID + cid, "Hut Alpha", mid="o1"))
        assert wait(lambda: tx(c) == [(None, "!demo0001", "Ridge One: from a process of its own")])
        a.send(chat("ANDROID-a", "Ridge One", "too soon", UID + cid, "Hut Alpha", mid="o2"))
        assert b"Not sent to Hut Alpha. Wait " in b"".join(a.until(b"Not sent"))
        answer(c, "heard you")
        got = b"".join(a.until(b"heard you"))
        assert b"heard you" in got and b'senderCallsign="Hut Alpha"' in got and b"heard you" not in b"".join(b.read(1.0))
        assert len(tx(c)) == 1 and row(c, cid)["sent_today"] == 1 and row(c, cid)["heard"]
        assert c.delete("/api/tak-contacts/contacts/" + cid, headers=H).status_code == 200
        assert b'<link uid="%s"' % uid in b"".join(a.until(b"__forcedelete"))
        a.close(); b.close()
    finally:
        stop(c)
