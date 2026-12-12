"""The Household plugin: a family plan, our street and weekend groups, and the cards that set up a phone or a radio.

  household   who lives there (people and pets), where to meet (near home, in the neighborhood, out of the area), whom
              to call, what each person takes, and private notes (medicines, allergies), kept sealed with MeshFu's own
              key. Seen and changed only by the household's accounts and administrators. Its private channel (a
              random key) is made when asked for.
  card        one per person: the household channel for the Meshtastic and MeshCore apps, and a join code signed by
              this server that links the account that opens it to the household and brings the household's app
              settings. A card is used once and lasts 30 days; making a new one ends the old one.
  street      a block or a neighborhood: the households that joined with its code, each sharing only what it chose
              (what it can offer, what it might need, where it is: exactly, roughly or not at all, a phone number) and
              how it is after an event (OK, needs help). Seen only by the accounts of its households and by
              administrators; it never leaves this server (no messages, no feeds, no service for other plugins).
  group       a trip or an event: a name, when it ends, a meeting point and time, its own private channel, joined with
              its code; at its end its code stops working, its channel is retired (and taken off this server's radios
              where the plugin put it), and after the days chosen it is deleted.
"""
import asyncio, contextlib, functools, json, re, secrets, threading, time, unicodedata

from . import cards

KINDS = ("adult", "child", "older", "pet")
MEET = ("near", "neighborhood", "away")
OFFERS = ("medical", "generator", "water", "food", "shelter", "tools", "chainsaw", "vehicle", "childcare", "radio", "petcare")
NEEDS = ("oxygen", "power", "medicine_cold", "mobility", "moving", "transport", "childcare", "petcare", "check_on")
WHERE = ("exact", "near", "none")
STREET_STATES = ("unknown", "ok", "help")
CARD_DAYS, GROUP_DAYS_MAX, KEEP_DAYS = 30, 30, (0, 1, 7, 30)
ROUGH = 0.005                                         # "roughly": a position rounded to 0.005 degrees (about 500 m)
MESH = ("meshtastic", "meshcore", "demo")              # demo: the stand-in radio of a demo server


class HouseholdError(Exception):
    pass


def text(v, size=200):
    return " ".join(str(v or "").split())[:size]


def para(v, size=2000):
    return "\n".join(" ".join(line.split()) for line in str(v or "").splitlines()).strip()[:size]


def coord(v, lim):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, 6) if -lim <= f <= lim else None


def place(v):
    v = v if isinstance(v, dict) else {}
    lat, lon = coord(v.get("lat"), 90), coord(v.get("lon"), 180)
    if lat is None or lon is None:
        lat = lon = None
    return {"name": text(v.get("name"), 80), "where": text(v.get("where"), 200), "lat": lat, "lon": lon}


def phone(v):
    v = text(v, 30)
    if v and not re.fullmatch(r"[+0-9 ().\-]{3,30}", v):
        raise HouseholdError("A phone number has digits, spaces, dashes, brackets and a + only.")
    return v


def channel_name(name):
    """A household's or group's name as a channel name: no leading "The", letters and digits only, at most 11."""
    words = str(name or "").split()
    if len(words) > 1 and words[0].lower() in ("the", "la", "le", "les", "los", "las", "el"):
        words = words[1:]
    plain = unicodedata.normalize("NFKD", "".join(words)).encode("ascii", "ignore").decode()      # Café -> Cafe
    return re.sub(r"[^A-Za-z0-9]", "", plain)[:11] or "Home"


def is_admin(who):
    return who.get("role") == "admin"


def locked(fn):
    """A change made whole: its read, change and write under the lock and in one transaction, so two requests at once
    (routes run on a thread pool) cannot both use a card meant for one, or write back a copy read before the other's change."""
    @functools.wraps(fn)
    def run(self, *a, **k):
        with self._tx():
            return fn(self, *a, **k)
    return run


class Household:
    def __init__(self, ctx):
        self.ctx = ctx
        self._lock, self._depth = threading.RLock(), 0
        self._loop, self._ticker, self.running = None, None, False
        db = self.db = ctx.db()
        with self._lock:
            for t in ("kv", "households", "streets", "groups"):
                db.execute("CREATE TABLE IF NOT EXISTS %s (key TEXT PRIMARY KEY, value TEXT)" % t)

    # ---- life
    def start(self):
        self._loop = asyncio.get_running_loop()
        self.running = True
        if self._ticker is None:
            self._ticker = self._loop.create_task(self._tick_loop())

    def stop(self):
        self.running = False
        if self._ticker is not None:
            self._ticker.cancel()
            self._ticker = None

    async def _tick_loop(self):
        while self.running:
            try:
                await self.tick()
            except Exception as e:
                self.ctx.log.warning("household tick: %s", e)
            await asyncio.sleep(60)

    def _changed(self):
        self.ctx.emit("changed", {})                       # nothing in it: each page asks for what it may see

    # ---- storage
    @contextlib.contextmanager
    def _tx(self):
        with self._lock:
            self._depth += 1
            try:
                if self._depth == 1:
                    self.db.execute("BEGIN IMMEDIATE")
                try:
                    yield
                except BaseException:
                    if self._depth == 1:
                        self.db.execute("ROLLBACK")
                    raise
                if self._depth == 1:
                    self.db.execute("COMMIT")
            finally:
                self._depth -= 1

    def _get(self, table, key):
        with self._lock:
            row = self.db.execute("SELECT value FROM %s WHERE key=?" % table, (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def _all(self, table):
        with self._lock:
            rows = self.db.execute("SELECT value FROM %s ORDER BY key" % table).fetchall()
        return [json.loads(r[0]) for r in rows]

    def _put(self, table, key, value):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO %s (key, value) VALUES (?, ?)" % table, (key, json.dumps(value)))

    def _drop(self, table, key):
        with self._lock:
            self.db.execute("DELETE FROM %s WHERE key=?" % table, (key,))

    def _secret(self):
        """The key join codes are signed with: made once, kept sealed with MeshFu's own key."""
        sealed = self._get("kv", "secret")
        if sealed:
            value = self.ctx.unseal(sealed)
            if value:
                return bytes.fromhex(value)
        key = secrets.token_bytes(32)
        self._put("kv", "secret", self.ctx.seal(key.hex()))
        return key

    def _key_of(self, channel):
        return bytes.fromhex(self.ctx.unseal(channel["key"])) if channel and channel.get("key") else b""

    def _new_channel(self, name):
        return {"name": text(name, 11) or "Home", "key": self.ctx.seal(cards.new_key().hex()), "made": time.time(), "slots": []}

    # ---- households
    def _house(self, hid):
        h = self._get("households", str(hid))
        if not h:
            raise HouseholdError("That household no longer exists.")
        return h

    def may_see(self, who, h):
        return is_admin(who) or who["name"] in h.get("accounts", [])

    def _mine(self, who, hid):
        h = self._house(hid)
        if not self.may_see(who, h):
            raise HouseholdError("That household is not yours.")
        return h

    def households_of(self, account):
        return [h for h in self._all("households") if account in h.get("accounts", [])]

    @locked
    def house_add(self, who, body):
        name = text(body.get("name"), 60)
        if not name:
            raise HouseholdError("Enter a household name.")
        accounts = [who["name"]] if not is_admin(who) or body.get("join") else []
        h = {"id": "h" + secrets.token_hex(5), "name": name, "accounts": accounts, "members": [], "meet": {k: place({}) for k in MEET},
             "home": place({}), "phone": "", "call": [], "notes": "", "channel": None, "settings": {"lang": "", "units": ""}, "updated": time.time()}
        self._put("households", h["id"], h)
        self.ctx.audit("household made: %s" % name, who["name"])
        self._changed()
        return self.house_view(who, h)

    @locked
    def house_save(self, who, hid, body):
        """The family plan: {name, home, phone, meet: {near, neighborhood, away}, call: [{name, phone, note}], notes,
        members: [{id?, name, kind, phone, takes, notes, contact}], settings: {lang, units}}. What is left out stays."""
        h = self._mine(who, hid)
        if "name" in body:
            h["name"] = text(body["name"], 60) or h["name"]
        if "home" in body:
            h["home"] = place(body["home"])
        if "phone" in body:
            h["phone"] = phone(body["phone"])
        if isinstance(body.get("meet"), dict):
            h["meet"] = {k: place(body["meet"].get(k)) for k in MEET}
        if isinstance(body.get("call"), list):
            h["call"] = [{"name": text(c.get("name"), 60), "phone": phone(c.get("phone")), "note": text(c.get("note"), 100)}
                         for c in body["call"][:8] if isinstance(c, dict) and (c.get("name") or c.get("phone"))]
        if "notes" in body:
            h["notes"] = self.ctx.seal(para(body["notes"])) if para(body["notes"]) else ""
        if isinstance(body.get("members"), list):
            old = {m["id"]: m for m in h["members"]}
            members = []
            for m in body["members"][:20]:
                if not isinstance(m, dict) or not text(m.get("name"), 60):
                    continue
                was = old.get(m.get("id")) or {}
                notes = para(m.get("notes")) if "notes" in m else None
                contact = m.get("contact")
                members.append({"id": was.get("id") or "m" + secrets.token_hex(4), "name": text(m["name"], 60), "kind": m.get("kind") if m.get("kind") in KINDS else "adult",
                                "phone": phone(m.get("phone")), "takes": text(m.get("takes"), 300),
                                "notes": (self.ctx.seal(notes) if notes else "") if notes is not None else was.get("notes", ""),
                                "contact": int(contact) if str(contact or "").isdigit() else None, "account": was.get("account", ""), "card": was.get("card")})
            h["members"] = members
        if isinstance(body.get("settings"), dict):
            s = body["settings"]
            h["settings"] = {"lang": text(s.get("lang"), 10), "units": s.get("units") if s.get("units") in ("metric", "imperial") else ""}
        if "share_positions" in body and h.get("channel"):
            h["channel"]["precision"] = 32 if body["share_positions"] else 0
        h["updated"] = time.time()
        self._put("households", h["id"], h)
        self._changed()
        return self.house_view(who, h)

    @locked
    def house_remove(self, who, hid):
        h = self._mine(who, hid)
        for s in self._all("streets"):
            if h["id"] in s["households"]:
                s["households"].pop(h["id"])
                self._put("streets", s["id"], s)
        self._drop("households", h["id"])
        self.ctx.audit("household removed: %s" % h["name"], who["name"])
        self._changed()
        return {"removed": h["id"]}

    @locked
    def accounts_set(self, who, hid, accounts):
        """Administrators: which MeshFu accounts belong to the household (they see and change its plan)."""
        if not is_admin(who):
            raise HouseholdError("Only an administrator chooses a household's accounts.")
        h = self._house(hid)
        h["accounts"] = sorted({text(a, 60) for a in accounts or [] if text(a, 60)})
        for m in h["members"]:                              # an account taken out loses what its card gave it
            if m.get("account") and m["account"] not in h["accounts"]:
                m["account"], m["card"] = "", None
        self._put("households", h["id"], h)
        self._changed()
        return self.house_view(who, h)

    @locked
    def channel_make(self, who, hid, name=None):
        """The household's private channel: made, or made again with a new key (the old key stops being shown; radios
        and phones that have it keep it until it is changed on them)."""
        h = self._mine(who, hid)
        old = h.get("channel") or {}
        h["channel"] = dict(self._new_channel(name or old.get("name") or channel_name(h["name"])), precision=old.get("precision", 0))
        for m in h["members"]:
            m["card"] = None                                 # cards with the old key are over
        self._put("households", h["id"], h)
        self.ctx.audit("household channel %s: %s" % ("changed" if old else "made", h["name"]), who["name"])
        self._changed()
        return self.house_view(who, h)

    def house_view(self, who, h):
        """A household as its own accounts see it: private notes opened."""
        out = json.loads(json.dumps(h))
        out["notes"] = self.ctx.unseal(h["notes"]) if h.get("notes") else ""
        for m in out["members"]:
            m["notes"] = self.ctx.unseal(m["notes"]) if m.get("notes") else ""
            c = m.pop("card", None)
            m["card"] = {"until": c["until"], "used": bool(c.get("used"))} if c else None
        ch = h.get("channel")
        out["channel"] = self._channel_view(ch) if ch else None
        out["streets"] = [{"id": s["id"], "name": s["name"]} for s in self._all("streets") if h["id"] in s["households"]]
        return out

    def _channel_view(self, ch):
        key = self._key_of(ch)
        mt = cards.meshtastic_add_url(ch["name"], key, ch.get("precision", 0))
        mc = cards.meshcore_add_url(ch["name"], key)
        return {"name": ch["name"], "made": ch.get("made"), "precision": ch.get("precision", 0), "meshtastic": mt, "meshtastic_qr": cards.qr_svg(mt),
                "meshcore": mc, "meshcore_qr": cards.qr_svg(mc) if mc else "", "slots": ch.get("slots", [])}

    # ---- cards
    @locked
    def card(self, who, hid, mid, base_url):
        """A join card for one person: the household channel and a join code used once, for 30 days."""
        h = self._mine(who, hid)
        m = next((x for x in h["members"] if x["id"] == mid), None)
        if not m:
            raise HouseholdError("That person is no longer in the household.")
        base_url = str(base_url or "").rstrip("/")
        if not re.fullmatch(r"https?://[A-Za-z0-9.\-\[\]:]+(/[A-Za-z0-9._~\-/]*)?", base_url):
            raise HouseholdError("The address of this MeshFu, as phones reach it, is needed for the card.")
        if not h.get("channel"):
            h["channel"] = dict(self._new_channel(channel_name(h["name"])), precision=0)
        nonce, until = secrets.token_hex(6), time.time() + CARD_DAYS * 86400
        m["card"] = {"nonce": nonce, "until": until, "used": ""}
        self._put("households", h["id"], h)
        code = cards.sign(self._secret(), {"k": "h", "h": h["id"], "m": mid, "n": nonce, "until": int(until)})
        url = "%s/?join=%s#plugin:household" % (base_url, code)
        self.ctx.audit("household card made: %s, %s" % (h["name"], m["name"]), who["name"])
        self._changed()
        return {"household": h["name"], "person": m["name"], "until": until, "code": code, "url": url, "qr": cards.qr_svg(url),
                "channel": self._channel_view(h["channel"]), "settings": h["settings"], "meet": h["meet"], "call": h["call"]}

    @locked
    def join(self, who, code):
        """Open a card or a group's code with the signed-in account: it joins, and gets the settings to apply."""
        p = cards.read(self._secret(), code)
        if not p:
            raise HouseholdError("This card is not one of this server's, or it is over.")
        if p.get("k") == "h":
            h = self._get("households", p.get("h"))
            m = next((x for x in (h or {}).get("members", []) if x["id"] == p.get("m")), None)
            c = (m or {}).get("card") or {}
            if not m or c.get("nonce") != p.get("n"):
                raise HouseholdError("This card has been replaced by a newer one, or its person is no longer in the household.")
            if c.get("used"):                                # used once means once, also for the account that used it
                raise HouseholdError("This card has been used already. Ask for a new one.")
            c["used"], m["account"] = who["name"], who["name"]
            if who["name"] not in h["accounts"]:
                h["accounts"].append(who["name"])
            self._put("households", h["id"], h)
            self.ctx.audit("household joined by card: %s, %s" % (h["name"], m["name"]), who["name"])
            self._changed()
            return {"kind": "household", "name": h["name"], "person": m["name"], "settings": h["settings"], "channel": self._channel_view(h["channel"]) if h.get("channel") else None}
        if p.get("k") == "g":
            g = self._get("groups", p.get("g"))
            if not g or g.get("nonce") != p.get("n") or g["state"] != "open":
                raise HouseholdError("This group has ended, or its code has been changed.")
            if who["name"] not in g["members"]:
                g["members"].append(who["name"])
                self._put("groups", g["id"], g)
                self._changed()
            return {"kind": "group", "name": g["name"], "id": g["id"], "channel": self._channel_view(g["channel"]) if g.get("channel") else None}
        if p.get("k") == "s":
            s = self._get("streets", p.get("s"))
            if not s or s.get("nonce") != p.get("n"):
                raise HouseholdError("This street's code has been changed.")
            return {"kind": "street", "name": s["name"], "id": s["id"], "households": [{"id": h["id"], "name": h["name"]} for h in self.households_of(who["name"])]}
        raise HouseholdError("This card is not one of this server's, or it is over.")

    # ---- our street
    def _street(self, sid):
        s = self._get("streets", str(sid))
        if not s:
            raise HouseholdError("That street no longer exists.")
        return s

    def may_see_street(self, who, s):
        if is_admin(who) or who["name"] == s.get("by"):
            return True
        return any(who["name"] in ((self._get("households", hid) or {}).get("accounts") or []) for hid in s["households"])

    @locked
    def street_add(self, who, body):
        name = text(body.get("name"), 60)
        if not name:
            raise HouseholdError("Give the street or neighborhood a name.")
        if not is_admin(who) and not self.households_of(who["name"]):
            raise HouseholdError("Only someone in a household (or an administrator) starts a street.")
        s = {"id": "s" + secrets.token_hex(5), "name": name, "by": who["name"], "nonce": secrets.token_hex(6), "households": {}, "t": time.time()}
        self._put("streets", s["id"], s)
        self.ctx.audit("street made: %s" % name, who["name"])
        self._changed()
        return self.street_view(who, s)

    @locked
    def street_code(self, who, sid, base_url, new=False):
        s = self._street(sid)
        if not self.may_see_street(who, s):
            raise HouseholdError("That street is not yours.")
        if new:
            if not (is_admin(who) or who["name"] == s.get("by")):
                raise HouseholdError("Only whoever started the street, or an administrator, changes its code.")
            s["nonce"] = secrets.token_hex(6)
            self._put("streets", s["id"], s)
        code = cards.sign(self._secret(), {"k": "s", "s": s["id"], "n": s["nonce"]})
        url = "%s/?join=%s#plugin:household" % (str(base_url or "").rstrip("/"), code)
        return {"code": code, "url": url, "qr": cards.qr_svg(url)}

    @locked
    def street_join(self, who, code, hid):
        p = cards.read(self._secret(), code)
        if not p or p.get("k") != "s":
            raise HouseholdError("That is not a street's code from this server.")
        s = self._street(p.get("s"))
        if s.get("nonce") != p.get("n"):
            raise HouseholdError("This street's code has been changed.")
        h = self._mine(who, hid)
        s["households"].setdefault(h["id"], {"offers": [], "offers_text": "", "needs": [], "needs_text": "",
                                             "share": {"offers": False, "needs": False, "where": "none", "phone": False}, "status": {"state": "unknown", "t": None, "by": ""}})
        self._put("streets", s["id"], s)
        self.ctx.audit("household joined a street: %s, %s" % (h["name"], s["name"]), who["name"])
        self._changed()
        return self.street_view(who, s)

    @locked
    def street_entry(self, who, sid, hid, body):
        """What a household shares with its street: {offers, offers_text, needs, needs_text, share: {offers, needs,
        where, phone}}; or its state after an event: {status: ok|help|unknown}."""
        s, h = self._street(sid), self._mine(who, hid)
        e = s["households"].get(h["id"])
        if e is None:
            raise HouseholdError("This household is not in that street.")
        if "offers" in body:
            e["offers"] = [o for o in body["offers"] if o in OFFERS]
        if "offers_text" in body:
            e["offers_text"] = text(body["offers_text"], 200)
        if "needs" in body:
            e["needs"] = [n for n in body["needs"] if n in NEEDS]
        if "needs_text" in body:
            e["needs_text"] = text(body["needs_text"], 200)
        if isinstance(body.get("share"), dict):
            sh = body["share"]
            e["share"] = {"offers": bool(sh.get("offers")), "needs": bool(sh.get("needs")), "where": sh.get("where") if sh.get("where") in WHERE else "none", "phone": bool(sh.get("phone"))}
        if body.get("status") in STREET_STATES:
            e["status"] = {"state": body["status"], "t": time.time(), "by": who["name"]}
        self._put("streets", s["id"], s)
        self._changed()
        return self.street_view(who, s)

    @locked
    def street_leave(self, who, sid, hid):
        s = self._street(sid)
        if hid is None:                                         # the whole street: whoever started it, or an administrator
            if not (is_admin(who) or who["name"] == s.get("by")):
                raise HouseholdError("Only whoever started the street, or an administrator, removes it.")
            self._drop("streets", s["id"])
            self.ctx.audit("street removed: %s" % s["name"], who["name"])
            self._changed()
            return {"removed": s["id"]}
        h = self._mine(who, hid)
        s["households"].pop(h["id"], None)
        self._put("streets", s["id"], s)
        self._changed()
        return {"left": s["id"]}

    def street_view(self, who, s):
        """What a member of the street sees: of each household only what it chose to share. Its own households in full."""
        mine = {h["id"] for h in self.households_of(who["name"])}
        rows = []
        for hid, e in s["households"].items():
            h = self._get("households", hid)
            if not h:
                continue
            own, sh = hid in mine, e["share"]
            row = {"id": hid, "name": h["name"], "mine": own, "status": e["status"], "people": len([m for m in h["members"] if m["kind"] != "pet"]),
                   "offers": e["offers"] if sh["offers"] or own else [], "offers_text": e["offers_text"] if sh["offers"] or own else "",
                   "needs": e["needs"] if sh["needs"] or own else [], "needs_text": e["needs_text"] if sh["needs"] or own else "",
                   "phone": h.get("phone", "") if sh["phone"] or own else "", "lat": None, "lon": None, "rough": False}
            home = h.get("home") or {}
            if home.get("lat") is not None and (own or sh["where"] != "none"):
                exact = own or sh["where"] == "exact"
                row["lat"] = home["lat"] if exact else round(round(home["lat"] / ROUGH) * ROUGH, 4)
                row["lon"] = home["lon"] if exact else round(round(home["lon"] / ROUGH) * ROUGH, 4)
                row["rough"] = not exact
            if own:
                row["share"] = sh
            rows.append(row)
        return {"id": s["id"], "name": s["name"], "by": s.get("by", ""), "mine": who["name"] == s.get("by"), "households": rows,
                "help": sum(1 for r in rows if r["status"]["state"] == "help"), "ok": sum(1 for r in rows if r["status"]["state"] == "ok")}

    # ---- weekend groups
    def _group(self, gid):
        g = self._get("groups", str(gid))
        if not g:
            raise HouseholdError("That group no longer exists.")
        return g

    def may_see_group(self, who, g):
        return is_admin(who) or who["name"] == g["owner"] or who["name"] in g["members"]

    def _own_group(self, who, gid):
        g = self._group(gid)
        if not (is_admin(who) or who["name"] == g["owner"]):
            raise HouseholdError("Only whoever made the group, or an administrator, changes it.")
        return g

    @locked
    def group_add(self, who, body):
        name = text(body.get("name"), 60)
        if not name:
            raise HouseholdError("Enter a group name.")
        now = time.time()
        ends = self._ends(body.get("ends"), now)
        keep = int(body.get("keep_days", 7)) if str(body.get("keep_days", 7)).isdigit() and int(body.get("keep_days", 7)) in KEEP_DAYS else 7
        g = {"id": "g" + secrets.token_hex(5), "name": name, "owner": who["name"], "members": [who["name"]], "t": now, "ends": ends, "keep_days": keep,
             "meet": dict(place(body.get("meet")), t=self._time(body.get("meet", {}).get("t") if isinstance(body.get("meet"), dict) else None)),
             "note": text(body.get("note"), 300), "nonce": secrets.token_hex(6), "state": "open", "ended": None,
             "channel": self._new_channel(text(body.get("channel_name"), 11) or channel_name(name))}
        self._put("groups", g["id"], g)
        self.ctx.audit("group made: %s" % name, who["name"])
        self._changed()
        return self.group_view(who, g)

    @staticmethod
    def _time(v):
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return f if f > 0 else None

    def _ends(self, v, now):
        t = self._time(v)
        if not t or t <= now:
            raise HouseholdError("Choose when the group ends, after now.")
        if t > now + GROUP_DAYS_MAX * 86400:
            raise HouseholdError("A group lasts at most %d days." % GROUP_DAYS_MAX)
        return t

    @locked
    def group_save(self, who, gid, body):
        g = self._own_group(who, gid)
        if g["state"] != "open":
            raise HouseholdError("This group has ended.")
        if "name" in body:
            g["name"] = text(body["name"], 60) or g["name"]
        if "ends" in body:
            g["ends"] = self._ends(body["ends"], time.time())
        if isinstance(body.get("meet"), dict):
            g["meet"] = dict(place(body["meet"]), t=self._time(body["meet"].get("t")))
        if "note" in body:
            g["note"] = text(body["note"], 300)
        if "keep_days" in body and str(body["keep_days"]).isdigit() and int(body["keep_days"]) in KEEP_DAYS:
            g["keep_days"] = int(body["keep_days"])
        self._put("groups", g["id"], g)
        self._changed()
        return self.group_view(who, g)

    @locked
    def group_code(self, who, gid, base_url, new=False):
        g = self._group(gid)
        if not self.may_see_group(who, g) or g["state"] != "open":
            raise HouseholdError("This group has ended." if g["state"] != "open" else "That group is not yours.")
        if new:
            g = self._own_group(who, gid)
            g["nonce"] = secrets.token_hex(6)
            self._put("groups", g["id"], g)
        code = cards.sign(self._secret(), {"k": "g", "g": g["id"], "n": g["nonce"]})      # no end in it: join() checks the group's own (it can be moved)
        url = "%s/?join=%s#plugin:household" % (str(base_url or "").rstrip("/"), code)
        return {"code": code, "url": url, "qr": cards.qr_svg(url), "channel": self._channel_view(g["channel"]) if g.get("channel") else None}

    @locked
    def group_leave(self, who, gid, account=None):
        g = self._group(gid)
        account = account or who["name"]
        if account != who["name"]:
            g = self._own_group(who, gid)
        if account == g["owner"]:
            raise HouseholdError("Whoever made the group stays in it; end the group instead.")
        g["members"] = [a for a in g["members"] if a != account]
        self._put("groups", g["id"], g)
        self._changed()
        return {"left": g["id"]}

    async def group_end(self, who, gid):
        g = self._own_group(who, gid)
        await self._end(g)
        self.ctx.audit("group ended: %s" % g["name"], who["name"])
        return self.group_view(who, self._group(gid))

    def group_view(self, who, g):
        out = {k: g[k] for k in ("id", "name", "owner", "members", "t", "ends", "keep_days", "meet", "note", "state", "ended")}
        out["mine"] = who["name"] == g["owner"] or is_admin(who)
        out["removed_at"] = (g["ended"] + g["keep_days"] * 86400) if g.get("ended") else (g["ends"] + g["keep_days"] * 86400)
        out["channel"] = self._channel_view(g["channel"]) if g.get("channel") and g["state"] == "open" else None
        return out

    async def _end(self, g):
        """A group's end: its code stops working, its channel is retired and taken off the radios here that the plugin
        put it on, and its data is deleted after the days chosen."""
        for slot in (g.get("channel") or {}).get("slots", []):
            try:
                await self.ctx.call(slot["radio"], "clear_channel", index=slot["index"])
            except Exception as e:
                self.ctx.log.warning("group %s: channel left on %s: %s", g["id"], slot.get("radio"), e)
        with self._tx():                                    # on the copy as it is now, not as read before the radios were called
            g = self._get("groups", g["id"]) or g
            g["state"], g["ended"], g["nonce"], g["channel"] = "ended", time.time(), "", None
            self._put("groups", g["id"], g)
        self._changed()

    async def tick(self, now=None):
        now = now or time.time()
        for g in self._all("groups"):
            if g["state"] == "open" and g["ends"] <= now:
                await self._end(g)
            elif g["state"] == "ended" and (g.get("ended") or now) + g["keep_days"] * 86400 <= now:
                self._drop("groups", g["id"])
                self._changed()

    # ---- radios on this server: the household's or a group's channel written into a free slot
    def radios(self):
        try:
            rows = self.ctx.radios()
        except Exception:
            return []
        return [{"id": r["id"], "label": r.get("label") or r["id"], "protocol": r["protocol"], "state": r.get("state")} for r in rows if r.get("protocol") in MESH]

    async def radio_setup(self, who, radio, hid=None, gid=None, name=None):
        if hid:
            owner = self._mine(who, hid)
            table = "households"
        else:
            owner = self._own_group(who, gid)
            table = "groups"
        ch = owner.get("channel")
        if not ch:
            raise HouseholdError("Create the household's channel first.")
        r = next((x for x in self.radios() if x["id"] == radio), None)
        if not r:
            raise HouseholdError("That radio is not a Meshtastic or MeshCore radio on this server.")
        if r.get("state") != "connected":
            raise HouseholdError("That radio is not connected. Plug it in and wait until it shows as connected.")
        have = self.ctx.channels(radio)
        if any((c.get("name") or "") == ch["name"] for c in have):
            raise HouseholdError("That radio already has a channel named %s." % ch["name"])
        used = {int(c["index"]) for c in have}
        free = next((i for i in range(1, 8) if i not in used), None)
        if free is None:
            raise HouseholdError("That radio has no free channel slot (1 to 7). Remove a channel on it first.")
        import base64
        await self.ctx.call(radio, "set_channel", index=free, name=ch["name"], key_b64=base64.b64encode(self._key_of(ch)).decode())
        done, named = ["channel %s in slot %d" % (ch["name"], free)], ""
        if name:
            values = {}
            try:
                keys = {f["key"] for f in await self.ctx.call(radio, "settings")}
                values = {k: text(name, 39) for k in ("long_name", "name") if k in keys}
                if values:
                    await self.ctx.call(radio, "set_settings", values=values)
                    done.append("name %s" % text(name, 39))
                    named = text(name, 39)
            except Exception as e:
                self.ctx.log.warning("radio %s: name not set: %s", radio, e)
        with self._tx():
            owner = self._get(table, owner["id"])
            if not owner or not owner.get("channel"):
                raise HouseholdError("The group ended while the radio was set up. Its channel is in slot %d of that radio: remove it there." % free)
            owner["channel"].setdefault("slots", []).append({"radio": radio, "index": free})
            self._put(table, owner["id"], owner)
        self.ctx.audit("radio set up for %s: %s (%s)" % (owner["name"], r["label"], ", ".join(done)), who["name"])
        self._changed()
        return {"radio": r["label"], "channel": ch["name"], "slot": free, "named": named}

    # ---- what a page sees
    def view(self, who):
        houses = [self.house_view(who, h) for h in sorted(self._all("households"), key=lambda h: h["name"].lower()) if self.may_see(who, h)]
        streets = [self.street_view(who, s) for s in self._all("streets") if self.may_see_street(who, s)]
        groups = [self.group_view(who, g) for g in self._all("groups") if self.may_see_group(who, g)]
        out = {"me": {"name": who["name"], "role": who["role"]}, "households": houses, "streets": streets, "groups": groups,
               "offers": list(OFFERS), "needs": list(NEEDS), "kinds": list(KINDS), "keep_days": list(KEEP_DAYS),
               "radios": self.radios() if self._granted("radios:control") and self._granted("radios:read") else [],
               "radios_missing": [x for x in ("radios:read", "radios:control") if not self._granted(x)], "safety": self._safety_on()}
        if is_admin(who):
            out["all"] = [{"id": h["id"], "name": h["name"], "accounts": h["accounts"], "members": len(h["members"])} for h in self._all("households")]
        return out

    def _granted(self, scope):
        return any(g.split("?")[0].split("@")[0] == scope for g in self.ctx.granted())

    def _safety_on(self):
        try:
            return bool(self.ctx.has("safety"))
        except Exception:
            return False

    def tell_circle(self, who, state, lat=None, lon=None):
        """The street's OK / needs help, passed to Safety as the person's own one press (their circle is told)."""
        if not self._safety_on():
            return False
        try:
            self.ctx.use("safety.status", account=who["name"], state="ok" if state == "ok" else "help", lat=lat, lon=lon)
            return True
        except Exception as e:
            self.ctx.log.warning("household: safety not told: %s", e)
            return False
