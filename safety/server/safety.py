"""The Safety plugin: people looking after each other. Off by default, and every part of it does nothing until set up.

  circles      named groups of contacts ("Household", "Our street"), made by an administrator, who also says which
               MeshFu account is which contact. A circle is told by a direct message to each person's most recently
               heard node, or by one message on a private channel of theirs; also by SMS (an SMS radio and the
               person's mobile number) or a notification outside (one of the Automation plugin's addresses), if chosen.
  I'm OK       one press: OK, need help, or pick me up, with the position, to a circle. It also answers an open sweep
               and (OK) checks in an open check-in.
  check-ins    "I will check in by 4 pm", with a trip plan (what, where, with whom). Missed by more than the grace time:
               the chosen circle is told once, with the last known position; a late check-in is told too.
  duress code  each account's own phrase or PIN, kept only as a keyed hash. Used in a message from the person's node or
               sent from the page, or given in place of their check-in code: their screen shows what it always shows,
               while the circle they chose is told quietly, with the position. Never a page alert, never in the audit
               log, never shown to the account it belongs to. Never treated as a drill.
  sweep        "Are you OK?" to a circle; answers (OK, HELP, PICK UP by message, the page's buttons, or marked by hand)
               become a list with who has not answered yet. CSV export.
  net control  a roll call as on a voice net: who checked in and when, with remarks, traffic and how; CSV export.
  geofences    tell a circle when one of a circle's people enters or leaves an area (the Automation plugin's areas).
  nudges       a person's radio falling to a battery level: shown on the page, and if chosen told to the person's
               own radio and to a circle.
  practice     a monthly drill sweep. Everything a drill sends starts with DRILL, and drills are marked on the page.
  watch        ready-made Automation rules for a cabin and a vehicle (moved, freezer warming, door, someone new).

Who sees what: everyone signed in sees their own check-ins and the circles' names; the people of a circle (the accounts
linked to its contacts) see what concerns it; operators run sweeps and nets; administrators see everything except a
duress alert of their own.

Uses only ctx (interface version 2); messages go through MeshFu's airtime gate as automatic traffic, paced.
"""
import asyncio, csv, hashlib, hmac, io, json, math, re, secrets, threading, time, unicodedata
from datetime import datetime, timedelta

STATES = ("ok", "help", "pickup")
WORDS = (("pickup", ("pick me up", "pick up", "pickup", "come get me")),
         ("help", ("help", "sos", "mayday", "aide", "ayuda", "socorro")),
         ("ok", ("ok", "okay", "safe", "fine")))
RESERVED = {w for _, ws in WORDS for w in ws} | {"drill"}
URGENT = ("help", "pickup", "missed", "duress", "fence")
DRILL = "DRILL: "
ROLES = ("viewer", "operator", "admin")
DEFAULTS = {"circles": [], "links": {}, "fences": [], "help_words": False, "grace_min": 15, "zone": "",
            "nudge": {"on": False, "below": 20, "self": False, "circle": ""},
            "practice": {"on": False, "day": 1, "time": "19:00", "circle": ""}}
PROFILE = {"circle": "", "duress_circle": "", "duress": None, "code": None, "ask_code": False, "zone": ""}
MAX_CIRCLES, MAX_MEMBERS, MAX_FENCES, MAX_LOG = 20, 200, 30, 500
DURESS_REST_S, FENCE_REST_S = 600, 120


class SafetyError(Exception):
    pass


def words_of(text):
    """Lower-case words of plain letters and digits ("Ça va?" -> "ca va")."""
    t = unicodedata.normalize("NFKD", str(text or "").lower()).encode("ascii", "ignore").decode()
    return re.findall(r"[a-z0-9]+", t)


def keyword(text):
    """What a short answer says: ("ok" | "help" | "pickup" | None, number of words in the message)."""
    w = words_of(text)
    t = " ".join(w)
    for state, ws in WORDS:
        for k in ws:
            if t == k or t.startswith(k + " "):
                return state, len(w)
    return None, len(w)


def meters(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    h = math.sin((lat2 - lat1) * p / 2) ** 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    return 12742017.6 * math.asin(min(1, math.sqrt(h)))


def _int(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(float(v))))
    except (TypeError, ValueError):
        return default


def _id(v, prefix):
    return re.sub(r"[^A-Za-z0-9_-]", "", str(v or ""))[:24] or prefix + secrets.token_hex(5)


def _zone(zone):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(zone) if zone else None
    except Exception:
        return None


def clock(t, zone=""):
    """A time as HH:MM in a time zone (the browser's, kept with what it concerns), else the server's."""
    z = _zone(zone)
    return (datetime.fromtimestamp(t, z) if z else datetime.fromtimestamp(t)).strftime("%H:%M")


def fit(text, size=200):
    """At most `size` bytes of UTF-8 (one LoRa packet), cut between characters."""
    b = str(text).encode()[:size]
    return b.decode("utf-8", "ignore")


def rank(role):
    return ROLES.index(role) if role in ROLES else -1


class Safety:
    def __init__(self, ctx):
        self.ctx = ctx
        self._lock = threading.RLock()
        self._loop, self._ticker, self.running = None, None, False
        self.pace = 1.5                                   # seconds between direct messages of one round
        self._people, self._node_person, self._people_t = {}, {}, 0.0
        self._nodes, self._areas = {}, (0.0, [])
        self._sent, self._seen_msgs = {}, []              # texts this plugin sent lately (never read back as a code)
        self._inside, self._fence_t, self._duress_t = {}, {}, {}
        db = self.db = ctx.db()
        with self._lock:
            for t in ("kv", "secrets", "profiles"):
                db.execute("CREATE TABLE IF NOT EXISTS %s (key TEXT PRIMARY KEY, value TEXT)" % t)
            db.execute("CREATE TABLE IF NOT EXISTS timers (id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT, state TEXT, due REAL, value TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS sweeps (id INTEGER PRIMARY KEY AUTOINCREMENT, state TEXT, t REAL, value TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS nets (id INTEGER PRIMARY KEY AUTOINCREMENT, state TEXT, t REAL, value TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS notices (id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, kind TEXT, value TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS status (key TEXT PRIMARY KEY, value TEXT)")
        ctx.on("message", lambda radio, m: self._safe(self._on_message, radio, m))
        ctx.on("node", lambda radio, n: self._safe(self._on_node, radio, n))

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
                self.tick()
            except Exception as e:
                self.ctx.log.warning("safety tick: %s", e)
            await asyncio.sleep(20)

    def _safe(self, fn, *a):
        if not self.running:
            return
        try:
            fn(*a)
        except Exception as e:
            self.ctx.log.warning("safety: %s", e)

    def _spawn(self, coro):
        """Run a coroutine on MeshFu's loop, from any thread."""
        if self._loop is None:
            coro.close()
            return
        try:
            if asyncio.get_running_loop() is self._loop:
                return self._loop.create_task(coro)
        except RuntimeError:
            pass
        self._loop.call_soon_threadsafe(lambda: self._loop.create_task(coro))

    def _changed(self, what):
        self.ctx.emit("changed", {"what": what})          # nothing in it: each page asks for what it may see

    # ---- storage
    def _kv(self, table, key, default=None):
        with self._lock:
            row = self.db.execute("SELECT value FROM %s WHERE key=?" % table, (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def _put(self, table, key, value):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO %s (key, value) VALUES (?, ?)" % table, (key, json.dumps(value)))

    def conf(self):
        c = json.loads(json.dumps(DEFAULTS))
        for k, v in (self._kv("kv", "conf") or {}).items():
            c[k] = dict(c[k], **v) if isinstance(c.get(k), dict) and isinstance(v, dict) and k != "links" else v
        return c

    def profile(self, account):
        return dict(PROFILE, **(self._kv("profiles", str(account)) or {}))

    def _rows(self, table, where="1", args=()):
        with self._lock:
            rows = self.db.execute("SELECT * FROM %s WHERE %s ORDER BY id" % (table, where), args).fetchall()
        return [dict(json.loads(r["value"]), **{k: r[k] for k in r.keys() if k != "value"}) for r in rows]

    def _save_row(self, table, row):
        """Write a row's details; its state changes only through _set_state, so a late write never reopens it."""
        v = {k: x for k, x in row.items() if k not in ("id", "state", "tally", "t", "due")}
        with self._lock:
            if table == "timers":
                self.db.execute("UPDATE timers SET due=?, value=? WHERE id=?", (row["due"], json.dumps(v), row["id"]))
            else:
                self.db.execute("UPDATE %s SET value=? WHERE id=?" % table, (json.dumps(v), row["id"]))

    def _set_state(self, table, rid, new, was):
        """Move a row from one state to another; False when it was no longer in that state (someone else moved it)."""
        with self._lock:
            return bool(self.db.execute("UPDATE %s SET state=? WHERE id=? AND state=?" % table, (new, rid, was)).rowcount)

    # ---- the duress and check-in codes: kept as HMAC-SHA256 under a key of this plugin's, itself sealed with MeshFu's key
    def _key(self):
        stored = self._kv("secrets", "key")
        if stored:
            raw = self.ctx.unseal(stored[2:]) if stored.startswith("s:") else stored[2:]
            if raw:
                return bytes.fromhex(raw)
        raw = secrets.token_hex(32)
        try:
            stored = "s:" + self.ctx.seal(raw)
        except Exception:
            stored = "p:" + raw                           # no sealing on this MeshFu: kept in the plugin's own database
        self._put("secrets", "key", stored)
        return bytes.fromhex(raw)

    def _hash(self, words):
        return hmac.new(self._key(), " ".join(words).encode(), hashlib.sha256).hexdigest()

    def _code_of(self, text, what):
        w = words_of(text)
        if len("".join(w)) < 4 or len(w) > 8:
            raise SafetyError("A %s is at least 4 letters or digits, and at most 8 words." % what)
        if " ".join(w) in RESERVED:
            raise SafetyError("That word answers sweeps and check-ins. Choose another %s." % what)
        return {"h": self._hash(w), "n": len(w)}

    def _matches(self, code, text):
        """Whether text holds the code as whole words, anywhere in it."""
        if not code:
            return False
        w, n = words_of(text), code.get("n") or 1
        return any(hmac.compare_digest(self._hash(w[i:i + n]), code["h"]) for i in range(0, max(0, len(w) - n + 1)))

    def check_code(self, account, code):
        """For an account that checks in with a code: True when its duress code was given (everything goes on as usual),
        False for its check-in code; anything else is refused. Accounts that don't use a code pass with False."""
        p = self.profile(account)
        if not p["ask_code"]:
            if code and p["duress"] and self._matches_exact(p["duress"], code):
                return True
            return False
        if p["duress"] and self._matches_exact(p["duress"], code or ""):
            return True
        if p["code"] and self._matches_exact(p["code"], code or ""):
            return False
        raise SafetyError("That code is not right.")

    def _matches_exact(self, c, text):
        w = words_of(text)
        return bool(w) and len(w) == c.get("n") and hmac.compare_digest(self._hash(w), c["h"])

    # ---- people, nodes, positions
    def people(self, fresh=False):
        if fresh or time.time() - self._people_t > 20:
            try:
                rows = self.ctx.contacts()
            except Exception:
                rows = []
            self._people = {p["id"]: p for p in rows}
            self._node_person = {(n["radio"], n["node_id"]): p["id"] for p in rows for n in p.get("nodes") or []}
            self._people_t = time.time()
        return self._people

    def person_of(self, radio, node_id):
        self.people()
        pid = self._node_person.get((radio, node_id))
        if pid is None and time.time() - self._people_t > 5:
            self.people(fresh=True)
            pid = self._node_person.get((radio, node_id))
        return pid

    def name_of(self, pid=None, account=None):
        p = self.people().get(pid) if pid is not None else None
        return (p and p["name"]) or account or "?"

    def _radio_nodes(self, radio):
        t, rows = self._nodes.get(radio, (0, {}))
        if time.time() - t > 10:
            try:
                rows = {n["node_id"]: n for n in self.ctx.nodes(radio)}
            except Exception:
                rows = {}
            self._nodes[radio] = (time.time(), rows)
        return rows

    def best_node(self, pid):
        """The contact's node heard most recently: (radio, node_id) or None."""
        best, when = None, -1
        for n in (self.people().get(pid) or {}).get("nodes") or []:
            row = self._radio_nodes(n["radio"]).get(n["node_id"]) or {}
            if (row.get("last_heard") or 0) > when:
                best, when = (n["radio"], n["node_id"]), row.get("last_heard") or 0
        return best

    def position(self, pid=None, given=None):
        """The best position known: what the browser gave, else the contact's latest node position. {lat, lon, t} or None."""
        if given and given.get("lat") is not None and given.get("lon") is not None:
            try:
                lat, lon = float(given["lat"]), float(given["lon"])
                if abs(lat) <= 90 and abs(lon) <= 180:
                    return {"lat": lat, "lon": lon, "t": time.time()}
            except (TypeError, ValueError):
                pass
        best = None
        for n in (self.people().get(pid) or {}).get("nodes") or [] if pid is not None else []:
            row = self._radio_nodes(n["radio"]).get(n["node_id"]) or {}
            if row.get("lat") is not None and row.get("lon") is not None:
                t = row.get("pos_time") or row.get("last_heard") or 0
                if not best or t > best["t"]:
                    best = {"lat": row["lat"], "lon": row["lon"], "t": t}
        return best

    @staticmethod
    def where_text(pos, now=None):
        if not pos:
            return " Position unknown."
        age = max(0, (now or time.time()) - (pos.get("t") or 0))
        ago = "" if age < 120 else " %d min ago" % (age // 60) if age < 7200 else " %d h ago" % (age // 3600)
        return " At %.5f,%.5f%s." % (pos["lat"], pos["lon"], ago)

    # ---- circles and who may see what
    def circle(self, cid):
        return next((c for c in self.conf()["circles"] if c["id"] == cid), None)

    def contact_of(self, account):
        v = self.conf()["links"].get(str(account))
        return int(v) if v not in (None, "") else None

    def accounts_of(self, pids):
        pids = {int(p) for p in pids if p is not None}
        return sorted(a for a, p in self.conf()["links"].items() if p is not None and int(p) in pids)

    def circles_of(self, pid):
        return [c for c in self.conf()["circles"] if pid is not None and pid in c["members"]]

    def circles_for(self, account):
        """The circles an account's contact is in, with their members and channel (for MeshFu's simplified levels)."""
        out = []
        for c in self.circles_of(self.contact_of(account)):
            ch = c.get("channel")
            out.append({"id": c["id"], "name": c["name"], "members": [int(m) for m in c["members"]],
                        "channel": {"radio": ch["radio"], "index": int(ch["index"])} if isinstance(ch, dict) and ch.get("radio") else None})
        return out

    def default_circle(self, account, pid=None):
        p = self.profile(account)
        if p["circle"] and self.circle(p["circle"]):
            return p["circle"]
        mine = self.circles_of(pid if pid is not None else self.contact_of(account))
        return mine[0]["id"] if mine else ""

    def _may_see(self, who, row):
        """A notice, check-in or sweep: administrators (never their own duress alert), the account it is about, and the
        accounts of the circle told."""
        if row.get("hide_from") and row["hide_from"] == who["name"]:
            return False
        if who["role"] == "admin":
            return True
        return who["name"] == row.get("account") or who["name"] in (row.get("accounts") or [])

    # ---- telling people
    def _granted(self, scope):
        return any(g.split("?")[0].split("@")[0] == scope for g in self.ctx.granted())

    async def _send(self, radio, text, channel=0, peer=None):
        self._sent[text] = time.time()
        for k in [k for k, t in self._sent.items() if time.time() - t > 3600]:
            del self._sent[k]
        await self.ctx.send(radio, text, channel=channel, peer=peer)

    async def tell(self, cid, text, exclude=None, drill=False, title="Safety"):
        """Tell a circle: [{to, ok, why}]. The person a message is about is never sent it."""
        c = self.circle(cid)
        if not c:
            return [{"to": "", "ok": False, "why": "no circle chosen"}]
        text = fit((DRILL if drill else "") + " ".join(str(text).split()))
        if self.ctx.dark():
            return [{"to": c["name"], "ok": False, "why": "MeshFu is dark"}]
        if not self._granted("messages:send"):
            return [{"to": c["name"], "ok": False, "why": "not allowed to send messages"}]
        out, people = [], self.people()
        ch = c.get("channel") or None
        if ch:
            try:
                info = next((x for x in self.ctx.channels(ch["radio"]) if x.get("index") == ch["index"]), None)
                if not info or not info.get("private"):
                    raise SafetyError("the circle's channel is not a private channel now")
                await self._send(ch["radio"], text, channel=ch["index"])
                out.append({"to": c["name"], "ok": True, "why": ""})
            except Exception as e:
                out.append({"to": c["name"], "ok": False, "why": str(e)[:120] or e.__class__.__name__})
        else:
            first = True
            for pid in c["members"]:
                if pid == exclude:
                    continue
                name, node = self.name_of(pid), self.best_node(pid)
                if not node:
                    out.append({"to": name, "ok": False, "why": "no radio known for them"})
                    continue
                if not first and self.pace:
                    await asyncio.sleep(self.pace)
                first = False
                try:
                    await self._send(node[0], text, peer=node[1])
                    out.append({"to": name, "ok": True, "why": ""})
                except Exception as e:
                    out.append({"to": name, "ok": False, "why": str(e)[:120] or e.__class__.__name__})
        if c.get("sms"):
            sms = next((r for r in self.ctx.radios() if r.get("protocol") == "sms" and r.get("enabled", True)), None)
            for pid in c["members"]:
                phones = (people.get(pid) or {}).get("phones") or []
                phone = next((p["number"] for p in phones if p.get("label") == "mobile"), None) or (phones[0]["number"] if phones else None)
                if pid == exclude or not phone:
                    continue
                if not sms:
                    out.append({"to": self.name_of(pid), "ok": False, "why": "no SMS radio"})
                    break
                try:
                    await self._send(sms["id"], text, peer=phone)
                    out.append({"to": self.name_of(pid) + " (SMS)", "ok": True, "why": ""})
                except Exception as e:
                    out.append({"to": self.name_of(pid) + " (SMS)", "ok": False, "why": str(e)[:120]})
        if c.get("notify"):
            try:
                ok = await self.ctx.use("automation.notify", to=c["notify"], title=title, text=text)
                out.append({"to": c["name"] + " (notification)", "ok": bool(ok), "why": "" if ok else "not accepted"})
            except Exception as e:
                out.append({"to": c["name"] + " (notification)", "ok": False, "why": str(e)[:120]})
        return out

    def _tell_later(self, nid, cid, text, exclude=None, drill=False, title="Safety"):
        """Tell a circle in the background and write what was sent into the notice."""
        async def run():
            sent = await self.tell(cid, text, exclude=exclude, drill=drill, title=title)
            if nid:
                with self._lock:
                    row = self.db.execute("SELECT value FROM notices WHERE id=?", (nid,)).fetchone()
                    if row:
                        v = json.loads(row[0])
                        v["sent"] = (v.get("sent") or []) + sent
                        self.db.execute("UPDATE notices SET value=? WHERE id=?", (json.dumps(v), nid))
                self._changed("notices")
        self._spawn(run())

    def notice(self, kind, text, pid=None, account=None, circle="", pos=None, drill=False, hide_from=None, **more):
        accounts = self.accounts_of((self.circle(circle) or {}).get("members") or [])
        if account and not hide_from:
            accounts = sorted(set(accounts) | {account})
        if hide_from:
            accounts = [a for a in accounts if a != hide_from]
        v = dict({"kind": kind, "text": text, "person": pid, "name": self.name_of(pid, account), "account": None if hide_from else account, "circle": circle,
                  "accounts": accounts, "pos": pos, "drill": bool(drill), "hide_from": hide_from, "sent": [], "seen": []}, **more)
        with self._lock:
            nid = self.db.execute("INSERT INTO notices (t, kind, value) VALUES (?,?,?)", (time.time(), kind, json.dumps(v))).lastrowid
            self.db.execute("DELETE FROM notices WHERE id <= ?", (nid - 2000,))
        self._changed("notices")
        return nid

    # ---- I'm OK, need help, pick me up
    def status(self, who, state, circle=None, lat=None, lon=None, note="", code=None, drill=False, how="page"):
        """One press: tell a circle the account's state with its position. Answers an open sweep; OK checks in its open
        check-ins. Looks the same whether the duress code was given or not."""
        if state not in STATES:
            raise SafetyError("Choose OK, need help or pick me up.")
        account = who["name"]
        duress = self.check_code(account, code)
        last = self._kv("status", "a:%s:last" % account) or {}
        if last.get("state") == state and time.time() - last.get("t", 0) < 20:          # pressed twice: sent once
            if duress:
                self.duress(account, pos=self.position(self.contact_of(account), {"lat": lat, "lon": lon}), how="code")
            return {"ok": True, "circle": last.get("circle", "")}
        pid = self.contact_of(account)
        cid = circle if circle and self.circle(circle) else self.default_circle(account, pid)
        if not cid:
            raise SafetyError("Choose who to tell first: an administrator makes circles of people.")
        pos = self.position(pid, {"lat": lat, "lon": lon})
        name = self.name_of(pid, account)
        drill = bool(drill) and not duress
        note = " ".join(str(note or "").split())[:80]
        self._set_status(pid, account, state, pos, how, drill)
        if pid is not None:
            self._answer_sweeps(pid, state, how, note, by=account)
        if state == "ok":
            for t in self._rows("timers", "account=? AND state IN ('open', 'missed')", (account,)):
                self._close_timer(t, by=account, pos=pos)
        text = {"ok": "%s: I'm OK.", "help": "%s NEEDS HELP.", "pickup": "%s: please pick me up."}[state] % name
        text += (" " + note if note else "") + self.where_text(pos)
        nid = self.notice(state, text, pid=pid, account=account, circle=cid, pos=pos, drill=drill)
        self._tell_later(nid, cid, text, exclude=pid, drill=drill)
        if duress:
            self.duress(account, pos=pos, how="code")
        out = {"ok": True, "circle": (self.circle(cid) or {}).get("name", "")}
        self._put("status", "a:%s:last" % account, {"state": state, "t": time.time(), "circle": out["circle"]})
        return out

    def _set_status(self, pid, account, state, pos, how, drill):
        key = "c:%s" % pid if pid is not None else "a:%s" % account
        self._put("status", key, {"state": state, "t": time.time(), "pos": pos, "how": how, "drill": drill, "person": pid, "account": account})

    def duress(self, account, pos=None, how="message"):
        """Tell the account's chosen circle quietly. Nothing changes on that account's screen."""
        now = time.time()
        pid = self.contact_of(account)
        pos = pos or self.position(pid)
        p = self.profile(account)
        cid = p["duress_circle"] if self.circle(p["duress_circle"]) else self.default_circle(account, pid)
        name = self.name_of(pid, account)
        text = "URGENT: %s may be in danger (duress code, %s).%s Do not reply to them." % (name, clock(now, p["zone"]), self.where_text(pos))
        nid = self.notice("duress", text, pid=pid, account=account, circle=cid, pos=pos, hide_from=account, how=how)
        if now - self._duress_t.get(account, 0) >= DURESS_REST_S:
            self._duress_t[account] = now
            if cid:
                self._tell_later(nid, cid, text, exclude=pid, title="URGENT")
        return nid

    # ---- check-ins (timers and trip plans)
    def timer_add(self, who, body):
        account = who["name"]
        try:
            due = float(body.get("due"))
        except (TypeError, ValueError):
            raise SafetyError("Choose when you will check in.")
        now = time.time()
        if due < now + 60 or due > now + 14 * 86400:
            raise SafetyError("A check-in is due at least a minute from now and at most two weeks ahead.")
        pid = self.contact_of(account)
        cid = body.get("circle") if self.circle(body.get("circle")) else self.default_circle(account, pid)
        if not cid:
            raise SafetyError("Choose who to tell first: an administrator makes circles of people.")
        conf = self.conf()
        v = {"account": account, "person": pid, "name": self.name_of(pid, account), "what": " ".join(str(body.get("what") or "").split())[:120],
             "where": " ".join(str(body.get("where") or "").split())[:200], "with": " ".join(str(body.get("with") or "").split())[:120],
             "grace_s": _int(body.get("grace_min"), 0, 720, conf["grace_min"]) * 60, "circle": cid, "remind_s": _int(body.get("remind_min"), 0, 240, 0) * 60,
             "drill": bool(body.get("drill")), "zone": str(body.get("zone") or self.profile(account)["zone"] or "")[:60], "created": now,
             "accounts": self.accounts_of((self.circle(cid) or {}).get("members") or [])}
        with self._lock:
            tid = self.db.execute("INSERT INTO timers (account, state, due, value) VALUES (?, 'open', ?, ?)", (account, due, json.dumps(v))).lastrowid
        self._changed("timers")
        return self._timer(tid)

    def _timer(self, tid):
        rows = self._rows("timers", "id=?", (int(tid),))
        if not rows:
            raise SafetyError("That check-in no longer exists.")
        return rows[0]

    def _own_timer(self, who, tid):
        t = self._timer(tid)
        if t["account"] != who["name"] and who["role"] != "admin":
            raise SafetyError("Only the person it belongs to or an administrator can change a check-in.")
        return t

    def checkin(self, who, tid, code=None, lat=None, lon=None):
        t = self._own_timer(who, tid)
        duress = self.check_code(t["account"], code) if who["name"] == t["account"] else False
        if t["state"] not in ("open", "missed"):
            raise SafetyError("That check-in is already closed.")
        pos = self.position(t["person"], {"lat": lat, "lon": lon})
        self._close_timer(t, by=who["name"], pos=pos)
        if duress:
            self.duress(t["account"], pos=pos, how="code")
        return {"ok": True}

    def _close_timer(self, t, by, pos=None):
        was = t["state"]
        if not self._set_state("timers", t["id"], "done", was):
            return
        t = self._timer(t["id"])
        t.update(closed=time.time(), closed_by=by)
        self._save_row("timers", t)
        if was == "missed":                               # the circle was told it was missed: now tell them it is all right
            text = "%s has checked in now (was due %s)." % (t["name"], clock(t["due"], t["zone"]))
            nid = self.notice("late", text, pid=t["person"], account=t["account"], circle=t["circle"], pos=pos, drill=t["drill"], timer=t["id"])
            self._tell_later(nid, t["circle"], text, exclude=t["person"], drill=t["drill"])
        self._changed("timers")

    def extend(self, who, tid, due):
        t = self._own_timer(who, tid)
        if t["state"] != "open":
            raise SafetyError("Only an open check-in can be moved.")
        try:
            due = float(due)
        except (TypeError, ValueError):
            raise SafetyError("Choose the new time.")
        if due < time.time() + 60 or due > t["created"] + 14 * 86400:
            raise SafetyError("The new time is at least a minute from now and within two weeks.")
        t.update(due=due, reminded=False)
        self._save_row("timers", t)
        self._changed("timers")
        return t

    def cancel(self, who, tid):
        t = self._own_timer(who, tid)
        if t["state"] not in ("open", "missed") or not self._set_state("timers", t["id"], "cancelled", t["state"]):
            raise SafetyError("That check-in is already closed.")
        t.update(closed=time.time(), closed_by=who["name"])
        self._save_row("timers", t)
        self._changed("timers")
        return {"ok": True}

    def tick(self, now=None):
        """Reminders, missed check-ins (each told once) and the monthly drill."""
        now = now or time.time()
        for t in self._rows("timers", "state='open'"):
            if t.get("remind_s") and not t.get("reminded") and now >= t["due"] - t["remind_s"]:
                t["reminded"] = now
                self._save_row("timers", t)
                node = self.best_node(t["person"]) if t["person"] is not None else None
                if node and not self.ctx.dark() and self._granted("messages:send"):
                    text = (DRILL if t["drill"] else "") + "Reminder: check in by %s. Answer OK when you are back." % clock(t["due"], t["zone"])
                    self._spawn(self._quiet_send(node, text))
            if now >= t["due"] + t["grace_s"]:
                if not self._set_state("timers", t["id"], "missed", "open"):
                    continue
                t = self._timer(t["id"])
                t["fired"] = now
                self._save_row("timers", t)
                pos = self.position(t["person"])
                plan = "; ".join(x for x in (t["what"], ("to " + t["where"]) if t["where"] else "", ("with " + t["with"]) if t["with"] else "") if x)
                text = "%s has not checked in (due %s).%s%s" % (t["name"], clock(t["due"], t["zone"]), (" " + plan + ".") if plan else "", self.where_text(pos, now))
                nid = self.notice("missed", text, pid=t["person"], account=t["account"], circle=t["circle"], pos=pos, drill=t["drill"], timer=t["id"])
                self._tell_later(nid, t["circle"], text, exclude=t["person"], drill=t["drill"])
                self._changed("timers")
        self._practice(now)

    async def _quiet_send(self, node, text):
        try:
            await self._send(node[0], text, peer=node[1])
        except Exception:
            pass

    # ---- the "Are you OK?" sweep
    def sweep_start(self, who, cid, question="", drill=False, by_practice=False):
        c = self.circle(cid)
        if not c:
            raise SafetyError("Choose the circle to ask.")
        if any(s["circle"] == cid for s in self._rows("sweeps", "state='open'")):
            raise SafetyError("A sweep of this circle is still open. Close it first.")
        q = " ".join(str(question or "").split())[:140] or "Are you OK? Answer OK, HELP or PICK UP."
        v = {"circle": cid, "circle_name": c["name"], "question": q, "drill": bool(drill), "by": who["name"], "started": time.time(), "practice": by_practice,
             "members": [{"id": pid, "name": self.name_of(pid)} for pid in c["members"]], "answers": {}, "accounts": self.accounts_of(c["members"])}
        with self._lock:
            sid = self.db.execute("INSERT INTO sweeps (state, t, value) VALUES ('open', ?, ?)", (time.time(), json.dumps(v))).lastrowid
        self._tell_later(None, cid, q, drill=drill)
        self._changed("sweeps")
        return self._sweep(sid)

    def _sweep(self, sid):
        rows = self._rows("sweeps", "id=?", (int(sid),))
        if not rows:
            raise SafetyError("That sweep no longer exists.")
        s = rows[0]
        s["tally"] = self.tally(s)
        return s

    @staticmethod
    def tally(s):
        out = {"ok": 0, "help": 0, "pickup": 0, "none": 0}
        for m in s["members"]:
            a = s["answers"].get(str(m["id"]))
            out[a["state"] if a else "none"] += 1
        return out

    def _answer_sweeps(self, pid, state, how, text="", by=""):
        with self._lock:
            for s in self._rows("sweeps", "state='open'"):
                if any(m["id"] == pid for m in s["members"]):
                    s["answers"][str(pid)] = {"state": state, "t": time.time(), "how": how, "text": str(text or "")[:200], "by": by}
                    self._save_row("sweeps", s)
                    self._changed("sweeps")

    def sweep_mark(self, who, sid, pid, state):
        with self._lock:
            return self._sweep_mark(who, sid, pid, state)

    def _sweep_mark(self, who, sid, pid, state):
        s = self._sweep(sid)
        if s["state"] != "open":
            raise SafetyError("That sweep is closed.")
        if not any(m["id"] == int(pid) for m in s["members"]):
            raise SafetyError("That person is not in this sweep.")
        if state in STATES:
            s["answers"][str(int(pid))] = {"state": state, "t": time.time(), "how": "marked", "text": "", "by": who["name"]}
        else:
            s["answers"].pop(str(int(pid)), None)
        s.pop("tally", None)
        self._save_row("sweeps", s)
        self._changed("sweeps")
        return self._sweep(sid)

    def sweep_again(self, who, sid):
        """Ask again, by direct message, those who have not answered."""
        s = self._sweep(sid)
        if s["state"] != "open":
            raise SafetyError("That sweep is closed.")
        left = [m["id"] for m in s["members"] if str(m["id"]) not in s["answers"]]
        if not left:
            raise SafetyError("Everyone has answered.")

        async def run():
            if self.ctx.dark() or not self._granted("messages:send"):
                return
            for i, pid in enumerate(left):
                node = self.best_node(pid)
                if node:
                    if i and self.pace:
                        await asyncio.sleep(self.pace)
                    await self._quiet_send(node, fit((DRILL if s["drill"] else "") + s["question"]))
        self._spawn(run())
        return {"asked": len(left)}

    def sweep_close(self, who, sid):
        s = self._sweep(sid)
        if not self._set_state("sweeps", s["id"], "closed", "open"):
            raise SafetyError("That sweep is closed.")
        s.pop("tally", None)
        s.update(closed=time.time(), closed_by=who["name"])
        self._save_row("sweeps", s)
        self._changed("sweeps")
        return self._sweep(sid)

    def sweep_csv(self, sid):
        s = self._sweep(sid)
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["Sweep", s["circle_name"], "Drill" if s["drill"] else "", datetime.fromtimestamp(s["started"]).isoformat(timespec="minutes")])
        w.writerow(["Name", "Answer", "Time", "How", "Message"])
        label = {"ok": "OK", "help": "Need help", "pickup": "Pick me up"}
        for m in s["members"]:
            a = s["answers"].get(str(m["id"]))
            w.writerow([m["name"], label[a["state"]] if a else "No answer yet", datetime.fromtimestamp(a["t"]).isoformat(timespec="seconds") if a else "", a["how"] if a else "", a.get("text", "") if a else ""])
        return out.getvalue()

    # ---- net control
    def net_open(self, who, body):
        name = " ".join(str(body.get("name") or "").split())[:60]
        if not name:
            raise SafetyError("Give the net a name.")
        radio, channel = str(body.get("radio") or ""), body.get("channel")
        if radio and not any(r["id"] == radio for r in self.ctx.radios()):
            raise SafetyError("That radio no longer exists.")
        cid = body.get("circle") if self.circle(body.get("circle")) else ""
        v = {"name": name, "radio": radio, "channel": _int(channel, 0, 255, 0) if radio and channel not in (None, "") else None, "auto": bool(body.get("auto")) and bool(radio),
             "circle": cid, "expected": [{"id": pid, "name": self.name_of(pid)} for pid in (self.circle(cid) or {}).get("members", [])],
             "by": who["name"], "started": time.time(), "log": []}
        with self._lock:
            nid = self.db.execute("INSERT INTO nets (state, t, value) VALUES ('open', ?, ?)", (time.time(), json.dumps(v))).lastrowid
        self._changed("nets")
        return self._net(nid)

    def _net(self, nid):
        rows = self._rows("nets", "id=?", (int(nid),))
        if not rows:
            raise SafetyError("That net no longer exists.")
        return rows[0]

    def net_log(self, who, nid, body, how="by hand"):
        with self._lock:
            return self._net_log(who, nid, body, how)

    def _net_log(self, who, nid, body, how):
        n = self._net(nid)
        if n["state"] != "open":
            raise SafetyError("That net is closed.")
        station = " ".join(str(body.get("station") or "").split())[:40]
        if not station:
            raise SafetyError("Enter the station: a call sign or a name.")
        if len(n["log"]) >= MAX_LOG:
            raise SafetyError("The log is full.")
        n["log"].append({"n": (max([e["n"] for e in n["log"]] or [0]) + 1), "t": time.time(), "station": station, "name": " ".join(str(body.get("name") or "").split())[:60],
                         "remarks": " ".join(str(body.get("remarks") or "").split())[:200], "traffic": bool(body.get("traffic")), "how": how,
                         "person": body.get("person") if isinstance(body.get("person"), int) else None, "by": who["name"]})
        self._save_row("nets", n)
        self._changed("nets")
        return n

    def net_unlog(self, who, nid, n_):
        with self._lock:
            n = self._net(nid)
            n["log"] = [e for e in n["log"] if e["n"] != int(n_)]
            self._save_row("nets", n)
        self._changed("nets")
        return n

    def net_close(self, who, nid):
        n = self._net(nid)
        if not self._set_state("nets", n["id"], "closed", "open"):
            raise SafetyError("That net is closed.")
        n.update(closed=time.time(), closed_by=who["name"])
        self._save_row("nets", n)
        self._changed("nets")
        return n

    def net_csv(self, nid):
        n = self._net(nid)
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["Net", n["name"], "Opened by " + n["by"], datetime.fromtimestamp(n["started"]).isoformat(timespec="minutes")])
        w.writerow(["#", "Date", "Time", "Station", "Name", "Remarks", "Traffic", "How"])
        for e in n["log"]:
            d = datetime.fromtimestamp(e["t"])
            w.writerow([e["n"], d.date().isoformat(), d.strftime("%H:%M:%S"), e["station"], e["name"], e["remarks"], "yes" if e["traffic"] else "", e["how"]])
        return out.getvalue()

    # ---- what comes over the radios
    def _on_message(self, radio, m):
        if not isinstance(m, dict) or m.get("relay") or m.get("emoji") or not (m.get("text") or "").strip():
            return
        if m.get("id") is not None:
            key = (radio, m["id"], m.get("direction"))
            if key in self._seen_msgs:
                return
            self._seen_msgs.append(key)
            del self._seen_msgs[:-500]
        text = m["text"].strip()
        if m.get("direction") == "tx":                    # sent from the page: a duress code there is its owner's
            if text in self._sent:
                return
            for row in self._rows_profiles():
                if row["duress"] and self._matches(row["duress"], text):
                    self.duress(row["account"], how="message")
            return
        if m.get("direction") != "rx" or not m.get("from_id"):
            return
        self._net_heard(radio, m)
        pid = self.person_of(radio, m["from_id"])
        if pid is None:
            return
        duress = False
        for account in self.accounts_of([pid]):
            p = self.profile(account)
            if p["duress"] and self._matches(p["duress"], text):
                duress = True
                self.duress(account, how="message")
        state, n_words = keyword(text)
        if duress:
            state = "ok"                                  # as the message means to look: all is well
        if not state:
            return
        direct = bool(m.get("peer"))
        answered, drills = False, []
        with self._lock:
            for s in self._rows("sweeps", "state='open'"):
                c = self.circle(s["circle"]) or {}
                on_channel = not direct and c.get("channel") and c["channel"]["radio"] == radio and c["channel"]["index"] == m.get("channel")
                if (direct or on_channel) and any(x["id"] == pid for x in s["members"]):
                    s["answers"][str(pid)] = {"state": state, "t": time.time(), "how": "message", "text": text[:200], "by": ""}
                    self._save_row("sweeps", s)
                    answered = True
                    drills.append(s["drill"])
        if answered:
            self._changed("sweeps")
        accounts = self.accounts_of([pid])
        timers = [t for t in self._rows("timers", "state IN ('open', 'missed')") if t["person"] == pid or t["account"] in accounts]
        pos = self.position(pid)
        if state == "ok" and direct:
            for t in timers:
                self._close_timer(t, by=self.name_of(pid), pos=pos)
        drill = bool(drills) and all(drills) and not timers      # an answer to a drill is marked as one
        if answered or (state == "ok" and timers and direct):
            self._set_status(pid, accounts[0] if accounts else None, state, pos, "message", drill)
            self._changed("status")
        if state in ("help", "pickup") and (direct or answered) and (answered or timers or (self.conf()["help_words"] and n_words <= 4)):
            account = accounts[0] if accounts else None
            cid = self.default_circle(account, pid) if account else (self.circles_of(pid)[0]["id"] if self.circles_of(pid) else "")
            if not cid:
                return
            name = self.name_of(pid)
            out = ("%s NEEDS HELP." if state == "help" else "%s: please pick me up.") % name + self.where_text(pos)
            self._set_status(pid, account, state, pos, "message", drill)
            nid = self.notice(state, out, pid=pid, account=account, circle=cid, pos=pos, drill=drill)
            self._tell_later(nid, cid, out, exclude=pid, drill=drill)

    def _rows_profiles(self):
        with self._lock:
            rows = self.db.execute("SELECT key, value FROM profiles").fetchall()
        return [dict(PROFILE, **json.loads(r[1]), account=r[0]) for r in rows]

    def _net_heard(self, radio, m):
        with self._lock:
            self._net_heard_locked(radio, m)

    def _net_heard_locked(self, radio, m):
        for n in self._rows("nets", "state='open'"):
            if not n["auto"] or n["radio"] != radio or m.get("peer") or (n["channel"] is not None and m.get("channel") != n["channel"]):
                continue
            if any(e.get("node") == m["from_id"] for e in n["log"]):
                continue                                  # each station once; what it says later is in the messages
            pid = self.person_of(radio, m["from_id"])
            p = self.people().get(pid) or {}
            node = self._radio_nodes(radio).get(m["from_id"]) or {}
            station = ((p.get("calls") or [None])[0] or node.get("short_name") or node.get("long_name") or m.get("from_name") or m["from_id"])
            n["log"].append({"n": (max([e["n"] for e in n["log"]] or [0]) + 1), "t": time.time(), "station": str(station)[:40], "name": p.get("name") or m.get("from_name") or "",
                             "remarks": m["text"].strip()[:200], "traffic": False, "how": "message", "node": m["from_id"], "person": pid, "by": ""})
            self._save_row("nets", n)
            self._changed("nets")

    def _on_node(self, radio, n):
        if not isinstance(n, dict) or not n.get("node_id"):
            return
        pid = self.person_of(radio, n["node_id"])
        if pid is None:
            return
        conf = self.conf()
        if n.get("battery") is not None and conf["nudge"]["on"]:
            self._nudge(radio, n, pid, conf)
        if n.get("lat") is not None and n.get("lon") is not None and conf["fences"]:
            self._fences(pid, n["lat"], n["lon"], conf)

    def _nudge(self, radio, n, pid, conf):
        b, below = float(n["battery"]), conf["nudge"]["below"]
        armed = self._kv("kv", "armed") or {}
        key = str(pid)
        if b > 100 or b >= below + 10:
            if armed.get(key) is False:
                armed[key] = True
                self._put("kv", "armed", armed)
            return
        if b > below or armed.get(key) is False:
            return
        armed[key] = False
        self._put("kv", "armed", armed)
        name = self.name_of(pid)
        cid = conf["nudge"]["circle"] if self.circle(conf["nudge"]["circle"]) and pid in self.circle(conf["nudge"]["circle"])["members"] else ""
        accounts = self.accounts_of([pid])
        text = "%s's radio is at %d%%." % (name, round(b))
        nid = self.notice("battery", text, pid=pid, account=accounts[0] if accounts else None, circle=cid, node=n["node_id"])
        if conf["nudge"]["self"] and not self.ctx.dark() and self._granted("messages:send"):
            self._spawn(self._quiet_send((radio, n["node_id"]), "Your radio is at %d%%. Charge it soon." % round(b)))
        if cid:
            self._tell_later(nid, cid, text, exclude=pid)

    def areas(self):
        t, rows = self._areas
        if time.time() - t > 30:
            try:
                rows = self.ctx.use("automation.areas") if self.ctx.has("automation") else []
            except Exception:
                rows = []
            self._areas = (time.time(), rows)
        return rows

    def _fences(self, pid, lat, lon, conf):
        areas = {a["id"]: a for a in self.areas()}
        for f in conf["fences"]:
            a, people = areas.get(f["area"]), self.circle(f["people"])
            if not f.get("on", True) or not a or not people or pid not in people["members"]:
                continue
            d, margin = meters(lat, lon, a["lat"], a["lon"]), max(20, a["radius_m"] * 0.05)
            key = (f["id"], pid)
            was = self._inside.get(key)
            inside = True if d <= a["radius_m"] else False if d > a["radius_m"] + margin else was
            if inside is None or inside == was:
                continue
            now = time.time()
            if was is not None and now - self._fence_t.get(key, 0) < FENCE_REST_S:
                continue                                  # a crossing right after the last one waits for the next position
            self._inside[key] = inside
            if was is None or f["when"] not in ("both", "enter" if inside else "leave"):
                continue                                  # the first position only says where they are
            self._fence_t[key] = now
            name = self.name_of(pid)
            pos = {"lat": lat, "lon": lon, "t": now}
            text = ("%s entered %s." if inside else "%s left %s.") % (name, a["name"]) + ("" if inside else self.where_text(pos))
            accounts = self.accounts_of([pid])
            nid = self.notice("fence", text, pid=pid, account=accounts[0] if accounts else None, circle=f["tell"], pos=pos, area=a["name"], entered=inside)
            self._tell_later(nid, f["tell"], text, exclude=pid)

    # ---- practice: a monthly drill sweep
    def _practice(self, now):
        p = self.conf()["practice"]
        if not p["on"] or not self.circle(p["circle"]):
            return
        z = _zone(self.conf()["zone"])
        here = datetime.fromtimestamp(now, z) if z else datetime.fromtimestamp(now)
        try:
            hh, mm = (int(x) for x in p["time"].split(":"))
            at = here.replace(day=_int(p["day"], 1, 28, 1), hour=hh, minute=mm, second=0, microsecond=0).timestamp()
        except (ValueError, TypeError):
            return
        last = self._kv("kv", "practice_last") or 0
        if at <= now < at + 6 * 3600 and last < at:
            self._put("kv", "practice_last", now)
            try:
                self.sweep_start({"name": "practice", "role": "admin"}, p["circle"], "Monthly practice: are you OK? Answer OK.", drill=True, by_practice=True)
            except SafetyError:
                pass

    def next_practice(self):
        p = self.conf()["practice"]
        if not p["on"]:
            return None
        z = _zone(self.conf()["zone"])
        here = datetime.now(z) if z else datetime.now()
        try:
            hh, mm = (int(x) for x in p["time"].split(":"))
        except ValueError:
            return None
        at = here.replace(day=_int(p["day"], 1, 28, 1), hour=hh, minute=mm, second=0, microsecond=0)
        if at.timestamp() + 6 * 3600 < time.time() or (self._kv("kv", "practice_last") or 0) >= at.timestamp():
            at = (at.replace(day=1) + timedelta(days=32)).replace(day=_int(p["day"], 1, 28, 1))
        return at.timestamp()

    # ---- settings
    def setup(self, body, who):
        """Administrators: circles, which account is which contact, geofences, and the settings."""
        c = self.conf()
        people = self.people(fresh=True)
        if "circles" in body:
            out = []
            for x in (body["circles"] or [])[:MAX_CIRCLES]:
                name = " ".join(str(x.get("name") or "").split())[:40]
                if not name:
                    raise SafetyError("Give each circle a name.")
                members = []
                for pid in (x.get("members") or [])[:MAX_MEMBERS]:
                    try:
                        pid = int(pid)
                    except (TypeError, ValueError):
                        continue
                    if pid in people and pid not in members:
                        members.append(pid)
                ch = x.get("channel") or None
                if ch:
                    radio, index = str(ch.get("radio") or ""), _int(ch.get("index"), 0, 255, -1)
                    info = next((i for i in self.ctx.channels(radio) if i.get("index") == index), None) if radio else None
                    if not info:
                        raise SafetyError("The channel of %s is not on that radio." % name)
                    if not info.get("private"):
                        raise SafetyError("A circle may use a private channel only, never an open one.")
                    ch = {"radio": radio, "index": index}
                notify = str(x.get("notify") or "")
                if notify and notify not in {a["id"] for a in self._addresses()}:
                    raise SafetyError("That notification address no longer exists.")
                out.append({"id": _id(x.get("id"), "c"), "name": name, "members": members, "channel": ch, "sms": bool(x.get("sms")), "notify": notify})
            c["circles"] = out
        if "links" in body:
            links = {}
            for account, pid in (body["links"] or {}).items():
                account = str(account).strip()[:60]
                try:
                    pid = int(pid)
                except (TypeError, ValueError):
                    continue
                if account and pid in people:
                    links[account] = pid
            c["links"] = links
        ids = {x["id"] for x in c["circles"]}
        if "fences" in body:
            areas = {a["id"] for a in self.areas()} if body["fences"] else set()
            out = []
            for f in (body["fences"] or [])[:MAX_FENCES]:
                if f.get("area") not in areas:
                    raise SafetyError("Choose an area for each geofence.")
                if f.get("people") not in ids or f.get("tell") not in ids:
                    raise SafetyError("Choose whose comings and goings to watch, and who to tell.")
                out.append({"id": _id(f.get("id"), "f"), "area": f["area"], "people": f["people"], "tell": f["tell"],
                            "when": f.get("when") if f.get("when") in ("enter", "leave", "both") else "both", "on": bool(f.get("on", True))})
            c["fences"] = out
            self._inside = {}
        if "help_words" in body:
            c["help_words"] = bool(body["help_words"])
        if "grace_min" in body:
            c["grace_min"] = _int(body["grace_min"], 0, 720, 15)
        if "zone" in body:
            c["zone"] = str(body["zone"] or "")[:60]
        if "nudge" in body:
            n = body["nudge"] or {}
            c["nudge"] = {"on": bool(n.get("on")), "below": _int(n.get("below"), 5, 50, 20), "self": bool(n.get("self")), "circle": n.get("circle") if n.get("circle") in ids else ""}
        if "practice" in body:
            p = body["practice"] or {}
            t = str(p.get("time") or "19:00")
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
                raise SafetyError("Enter the drill's time as HH:MM.")
            c["practice"] = {"on": bool(p.get("on")), "day": _int(p.get("day"), 1, 28, 1), "time": t, "circle": p.get("circle") if p.get("circle") in ids else ""}
            if c["practice"]["on"] and not c["practice"]["circle"]:
                raise SafetyError("Choose the circle the monthly drill asks.")
        for f in c["fences"]:                             # a circle that went away switches its geofences off
            if f["people"] not in ids or f["tell"] not in ids:
                f["on"] = False
        self._put("kv", "conf", c)
        self.ctx.audit("safety settings changed: " + ", ".join(k for k in ("circles", "links", "fences", "help_words", "grace_min", "nudge", "practice") if k in body), who["name"])
        self._changed("setup")
        return c

    def set_profile(self, who, body):
        p = self.profile(who["name"])
        ids = {c["id"] for c in self.conf()["circles"]}
        for k in ("circle", "duress_circle"):
            if k in body:
                p[k] = body[k] if body[k] in ids else ""
        if "zone" in body:
            p["zone"] = str(body["zone"] or "")[:60]
        if "duress" in body:
            p["duress"] = self._code_of(body["duress"], "duress code") if body["duress"] else None
        if "code" in body:
            p["code"] = self._code_of(body["code"], "check-in code") if body["code"] else None
        if "ask_code" in body:
            p["ask_code"] = bool(body["ask_code"])
        if p["ask_code"] and not p["code"]:
            raise SafetyError("Set your check-in code first.")
        if p["duress"] and p["code"] and p["duress"]["h"] == p["code"]["h"]:
            raise SafetyError("The duress code must differ from the check-in code.")
        self._put("profiles", who["name"], p)
        return self.me(who)

    def _addresses(self):
        try:
            return self.ctx.use("automation.addresses") if self.ctx.has("automation") else []
        except Exception:
            return []

    # ---- what each account sees
    def me(self, who):
        p = self.profile(who["name"])
        pid = self.contact_of(who["name"])
        return {"name": who["name"], "role": who["role"], "person": pid, "person_name": self.name_of(pid) if pid is not None else "",
                "circle": p["circle"], "duress_circle": p["duress_circle"], "has_duress": bool(p["duress"]), "has_code": bool(p["code"]),
                "ask_code": p["ask_code"], "zone": p["zone"], "default_circle": self.default_circle(who["name"], pid)}

    def view(self, who):
        conf, people = self.conf(), self.people()
        staff = rank(who["role"]) >= rank("operator")
        pid = self.contact_of(who["name"])
        mine = {c["id"] for c in self.circles_of(pid)}
        circles = []
        for c in conf["circles"]:
            open_ = staff or c["id"] in mine
            circles.append({"id": c["id"], "name": c["name"], "mine": c["id"] in mine,
                            "members": [{"id": m, "name": self.name_of(m)} for m in c["members"]] if open_ else [],
                            **({"channel": c["channel"], "sms": c["sms"], "notify": c["notify"]} if who["role"] == "admin" else {})})
        timers = [t for t in self._rows("timers", "state IN ('open', 'missed') OR due > ?", (time.time() - 7 * 86400,)) if self._may_see(who, t)]
        sweeps = [dict(s, tally=self.tally(s)) for s in self._rows("sweeps", "state='open' OR t > ?", (time.time() - 30 * 86400,))
                  if staff or who["name"] in s.get("accounts", [])]
        board = {}
        visible = {m for c in conf["circles"] if staff or c["id"] in mine for m in c["members"]}
        with self._lock:
            rows = self.db.execute("SELECT key, value FROM status").fetchall()
        for key, value in rows:
            v = json.loads(value)
            if (v.get("person") in visible) or v.get("account") == who["name"]:
                board[key] = v
        out = {"me": self.me(who), "circles": circles, "timers": timers[-200:], "sweeps": sweeps[-30:], "board": board, "notices": self.notices(who, limit=100),
               "grace_min": conf["grace_min"], "granted": self.ctx.granted(), "automation": self.ctx.has("automation")}
        if staff:
            out["nets"] = self._rows("nets", "state='open' OR t > ?", (time.time() - 30 * 86400,))[-30:]
            out["radios"] = []
            for r in self.ctx.radios():
                try:
                    chans = [{"index": c["index"], "name": c.get("name") or "", "private": bool(c.get("private"))} for c in self.ctx.channels(r["id"]) if c.get("index") is not None]
                except Exception:
                    chans = []
                out["radios"].append({"id": r["id"], "label": r.get("label") or r["id"], "protocol": r.get("protocol"), "channels": chans})
        if who["role"] == "admin":
            out["setup"] = {k: conf[k] for k in ("links", "fences", "help_words", "nudge", "practice", "zone")}
            out["contacts"] = sorted(({"id": p["id"], "name": p["name"], "nodes": len(p.get("nodes") or []), "phone": bool(p.get("phones"))} for p in people.values()),
                                     key=lambda x: x["name"].lower())
            out["areas"] = self.areas()
            out["addresses"] = self._addresses()
            out["next_practice"] = self.next_practice()
            nodes = []
            for r in self.ctx.radios():
                for n in self._radio_nodes(r["id"]).values():
                    nodes.append({"radio": r["id"], "id": n["node_id"], "name": n.get("nickname") or n.get("long_name") or n.get("short_name") or n["node_id"],
                                  "positioned": n.get("lat") is not None})
            out["nodes"] = sorted(nodes, key=lambda x: x["name"].lower())[:1000]
        return out

    def notices(self, who, since=0, limit=100):
        with self._lock:
            rows = self.db.execute("SELECT id, t, kind, value FROM notices WHERE id > ? ORDER BY id DESC LIMIT 1000", (int(since),)).fetchall()
        out = []
        for r in rows:
            v = json.loads(r["value"])
            if not self._may_see(who, v):
                continue
            seen = who["name"] in (v.get("seen") or [])
            out.append({"id": r["id"], "t": r["t"], "kind": r["kind"], "text": v["text"], "name": v.get("name"), "person": v.get("person"), "pos": v.get("pos"), "drill": v.get("drill"), "area": v.get("area"), "entered": v.get("entered"), "mine": v.get("account") == who["name"], "urgent": r["kind"] in URGENT, "seen": seen, "sent": v.get("sent") if rank(who["role"]) >= rank("operator") else []})
            if len(out) >= limit:
                break
        return out

    def seen(self, who, ids):
        ids = {int(i) for i in (ids or [])[:500] if str(i).isdigit()}
        with self._lock:
            for i in ids:
                row = self.db.execute("SELECT value FROM notices WHERE id=?", (i,)).fetchone()
                if row:
                    v = json.loads(row[0])
                    if self._may_see(who, v) and who["name"] not in v.get("seen", []):
                        v["seen"] = (v.get("seen") or []) + [who["name"]]
                        self.db.execute("UPDATE notices SET value=? WHERE id=?", (json.dumps(v), i))
        return {"ok": True}

    def bar(self, who):
        """What a page shows in its strip above the views: urgent notices not seen yet, the account's open check-in, and
        an open sweep asking it."""
        pid = self.contact_of(who["name"])
        timers = [t for t in self._rows("timers", "account=? AND state IN ('open', 'missed')", (who["name"],))]
        asks = [{"id": s["id"], "question": s["question"], "drill": s["drill"]} for s in self._rows("sweeps", "state='open'")
                if pid is not None and any(m["id"] == pid for m in s["members"]) and str(pid) not in s["answers"]]
        return {"notices": [n for n in self.notices(who, limit=20) if n["urgent"] and not n["seen"] and not n["mine"]][:5],
                "timer": ({"id": timers[0]["id"], "due": timers[0]["due"], "state": timers[0]["state"], "what": timers[0]["what"]} if timers else None), "asks": asks,
                "ask_code": self.profile(who["name"])["ask_code"]}

    # ---- cabin and vehicle watch: ready-made rules in the Automation plugin
    def watch(self, who, body):
        if not self.ctx.has("automation"):
            raise SafetyError("Cabin and vehicle watch makes rules in the Automation plugin: switch it on first.")
        kind = body.get("kind")
        if kind not in ("vehicle", "freezer", "door", "visitor"):
            raise SafetyError("Choose what to watch.")
        radio, node = str(body.get("radio") or ""), str(body.get("node") or "")
        n = self._radio_nodes(radio).get(node) if node else None
        if kind != "visitor" and not n:
            raise SafetyError("Choose the node to watch.")
        label = (n and (n.get("nickname") or n.get("long_name") or n.get("short_name"))) or node or radio
        name = " ".join(str(body.get("name") or "").split())[:40] or label
        rest, when = 300, {"radio": radio, "who": "all"}
        if kind == "vehicle":
            if n.get("lat") is None:
                raise SafetyError("That node has no position yet: it needs one to know where it is parked.")
            area = self.ctx.use("automation.add_area", name=(name + " parked")[:40], lat=n["lat"], lon=n["lon"], radius_m=_int(body.get("radius_m"), 50, 2000, 150))
            when.update(type="leave", area=area["id"], node=node)
            text, title = "%s has moved away from where it was parked ({time})." % name, "Vehicle moved"
        elif kind == "freezer":
            try:
                value = float(body.get("value", -10))
            except (TypeError, ValueError):
                raise SafetyError("Enter the temperature that is too warm.")
            when.update(type="reading", key="temperature", op="above", value=value, node=node)
            text, title, rest = "%s: the freezer is at {value} °C ({time})." % name, "Freezer warming", 3600
        elif kind == "door":
            when.update(type="message", where="any", sender=node, contains=" ".join(str(body.get("contains") or "").split())[:80])
            text, title = "%s: {text} ({time})" % name, "Door"
        else:
            if not any(r["id"] == radio for r in self.ctx.radios()):
                raise SafetyError("Choose the radio at the cabin.")
            when.update(type="new_node")
            text, title = "Someone new heard at %s: {node} ({time})." % name, "Someone new"
        thens = [{"type": "alert", "text": text}]
        if body.get("notify"):
            thens.append({"type": "notify", "to": body["notify"], "text": text})
        ch = body.get("channel") or None
        if ch and ch.get("radio"):
            thens.append({"type": "send", "radio": ch["radio"], "channel": _int(ch.get("index"), 0, 255, 0), "text": text})
        rules = [{"name": ("%s: %s" % (title, name))[:60], "on": True, "when": when, "then": t, "rest_s": rest} for t in thens]
        try:
            ids = self.ctx.use("automation.add_rules", rules=rules, by=who["name"])
        except Exception as e:
            raise SafetyError(str(e) or "The Automation plugin did not take the rules.")
        return {"rules": len(ids)}
