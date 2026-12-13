"""Teams and incidents: the people and vehicles of an operation, its forms and its casualties.

One incident is open at a time. Everything below belongs to it, except the team list, which stays from one
incident to the next:

  status board   people, vehicles and teams: Available, Deployed or Out of service, with an assignment, the node or
                 contact that is theirs, its position, and the last check-in (a member is overdue after a set time)
  ICS-205        the radio plan: a row for each channel of MeshFu's radios, and the channels of a handheld list
  ICS-213        general messages: written here, sent over the mesh as short lines (forms.py) and printed; received
                 the same way, with the reply
  ICS-214        the activity log: kept by itself (status changes, check-ins, messages, emergency reports, and that a
                 patient was listed, without the tag, color or places) with lines written by hand
  triage         START tags: tag, color, where found, where taken. Private: only operators see them, nothing but
                 the tag, color and places goes over the mesh, and they are deleted when the incident is closed (the
                 log, which viewers read and which is kept, says only that a patient was listed, changed or sent)

What comes over the mesh is read only on the radios and channels chosen in the settings (none to begin with).
"""
import json, threading, time

from . import forms as F

DEFAULTS = {"listen": {}, "answer": False, "overdue_min": 60, "part_bytes": 150, "map_triage": False}
KINDS = ("person", "vehicle", "team")
UNIT_KEYS = ("name", "kind", "status", "assignment", "contact_id", "nodes", "note")
HEADER_214 = ("name", "position", "agency", "prepared_by", "prepared_position")


class TeamsError(Exception):
    pass


def _text(x, n):
    return " ".join(str(x or "").split())[:n]


def cell(v):
    """A CSV cell a spreadsheet will not run as a formula (text from radios can start with = + - @)."""
    v = "" if v is None else v
    return "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


class Teams:
    def __init__(self, ctx, allowed):
        self.ctx, self.allowed = ctx, allowed
        self.lock = threading.RLock()
        self._last = {}                                   # (radio, node) -> when it last gave a command
        db = self.db = ctx.db()
        with self.lock:
            db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS incidents (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, number TEXT, started REAL, closed REAL, "
                       "period_from TEXT, period_to TEXT, core_id INTEGER, notes TEXT, header TEXT, plan TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS units (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, kind TEXT, status TEXT, assignment TEXT, "
                       "contact_id INTEGER, nodes TEXT, checkin REAL, changed REAL, note TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS forms (id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id INTEGER, dir TEXT, number INTEGER, t REAL, "
                       "to_ TEXT, from_ TEXT, subject TEXT, message TEXT, approved TEXT, reply TEXT, reply_by TEXT, reply_t REAL, radio TEXT, channel INTEGER, "
                       "peer TEXT, node TEXT, node_name TEXT, parts TEXT, nparts INTEGER, sent REAL, state TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id INTEGER, t REAL, text TEXT, who TEXT, auto INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS patients (id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id INTEGER, tag TEXT, color TEXT, lat REAL, lon REAL, "
                       "where_ TEXT, dest TEXT, note TEXT, t REAL, changed REAL, via TEXT, by TEXT, UNIQUE(incident_id, tag))")

    # ---- the database
    def _all(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def _one(self, sql, args=()):
        rows = self._all(sql, args)
        return rows[0] if rows else None

    def _run(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).lastrowid

    def _changed(self, what):
        self.ctx.emit("changed", {"what": what})

    # ---- settings
    def conf(self):
        row = self._one("SELECT value FROM kv WHERE key='conf'")
        return dict(DEFAULTS, **(json.loads(row["value"]) if row else {}))

    def set_conf(self, body):
        c = self.conf()
        if isinstance(body.get("listen"), dict):
            listen = {}
            for rid, v in body["listen"].items():
                v = v if isinstance(v, dict) else {}
                chans = sorted({int(x) for x in v.get("channels") or [] if str(x).lstrip("-").isdigit() and 0 <= int(x) <= 63})
                if v.get("direct") or chans:
                    listen[str(rid)[:40]] = {"direct": bool(v.get("direct")), "channels": chans}
            c["listen"] = listen
        for k in ("answer", "map_triage"):
            if k in body:
                c[k] = bool(body[k])
        for k, lo, hi in (("overdue_min", 5, 1440), ("part_bytes", 60, 230)):
            if k in body:
                try:
                    c[k] = max(lo, min(hi, int(body[k])))
                except (TypeError, ValueError):
                    raise TeamsError("Enter a number.")
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))
        self._changed("conf")
        return c

    # ---- incidents
    def current(self):
        return self._one("SELECT * FROM incidents WHERE closed IS NULL ORDER BY id DESC LIMIT 1")

    def _need_current(self):
        i = self.current()
        if not i:
            raise TeamsError("Start an incident first.")
        return i

    def incidents(self):
        return self._all("SELECT id, name, number, started, closed, period_from, period_to, core_id FROM incidents ORDER BY id DESC LIMIT 200")

    def start(self, body, who):
        if self.current():
            raise TeamsError("An incident is open already. Close it first.")
        name = _text(body.get("name"), 80)
        if not name:
            raise TeamsError("Enter an incident name.")
        core = body.get("core_id")
        iid = self._run("INSERT INTO incidents (name, number, started, period_from, period_to, core_id, notes, header, plan) VALUES (?,?,?,?,?,?,?,?,?)",
                        (name, _text(body.get("number"), 30), time.time(), _text(body.get("period_from"), 40), _text(body.get("period_to"), 40),
                         int(core) if str(core or "").isdigit() else None, "", "{}", "{}"))
        self.note("Incident started: %s" % name, who, iid)
        self._changed("incident")
        return self.incident(iid)

    def incident(self, iid):
        i = self._one("SELECT * FROM incidents WHERE id=?", (int(iid),))
        if not i:
            raise TeamsError("Incident not found.")
        i["header"] = json.loads(i["header"] or "{}")
        i["plan"] = json.loads(i["plan"] or "{}")
        return i

    def update_incident(self, iid, body, who):
        i = self.incident(iid)
        sets, args = [], []
        for k, n in (("name", 80), ("number", 30), ("period_from", 40), ("period_to", 40), ("notes", 2000)):
            if k in body:
                sets.append(k + "=?")
                args.append(_text(body[k], n) if k != "notes" else str(body[k] or "")[:2000])
        if "name" in body and not _text(body["name"], 80):
            raise TeamsError("Enter an incident name.")
        if isinstance(body.get("header"), dict):
            h = {k: _text(body["header"].get(k), 60) for k in HEADER_214}
            h["resources"] = [{k: _text(r.get(k), 60) for k in ("name", "position", "agency")}
                              for r in (body["header"].get("resources") or [])[:40] if isinstance(r, dict) and _text(r.get("name"), 60)]
            sets.append("header=?")
            args.append(json.dumps(h))
        if isinstance(body.get("plan"), dict):
            p = body["plan"]
            plan = {"rows": [F.clean_row(r) for r in (p.get("rows") or [])[:80]], "special": str(p.get("special") or "")[:2000],
                    "prepared_by": _text(p.get("prepared_by"), 60), "prepared_position": _text(p.get("prepared_position"), 60)}
            sets.append("plan=?")
            args.append(json.dumps(plan))
        if sets:
            self._run("UPDATE incidents SET %s WHERE id=?" % ", ".join(sets), tuple(args) + (i["id"],))
            self._changed("incident")
        return self.incident(iid)

    def close(self, iid, who):
        with self.lock:                                   # one step: a patient saved at the same moment is not kept after the close
            i = self.incident(iid)
            if i["closed"]:
                raise TeamsError("That incident is closed already.")
            n = self._one("SELECT COUNT(*) AS n FROM patients WHERE incident_id=?", (i["id"],))["n"]
            self.note("Incident closed" + ("; %d patient records deleted" % n if n else ""), who, i["id"])
            self._run("DELETE FROM patients WHERE incident_id=?", (i["id"],))           # patient records are kept only for the incident
            # lines an earlier version wrote with a patient's tag, color and places go with them
            self._run("DELETE FROM log WHERE incident_id=? AND auto=1 AND text LIKE 'Patient %'", (i["id"],))
            self._run("UPDATE incidents SET closed=? WHERE id=?", (time.time(), i["id"]))
        self._changed("incident")
        return self.incident(iid)

    def remove(self, iid):
        i = self.incident(iid)
        if not i["closed"]:
            raise TeamsError("Close the incident before deleting it.")
        for table in ("forms", "log", "patients"):
            self._run("DELETE FROM %s WHERE incident_id=?" % table, (i["id"],))
        self._run("DELETE FROM incidents WHERE id=?", (i["id"],))
        self._changed("incident")

    # ---- the activity log (ICS-214)
    def note(self, text, who=None, iid=None, auto=True):
        iid = iid or (self.current() or {}).get("id")
        if not iid:
            return None
        text = _text(text, 300)
        if not text:
            raise TeamsError("Write what happened.")
        rid = self._run("INSERT INTO log (incident_id, t, text, who, auto) VALUES (?,?,?,?,?)", (iid, time.time(), text, _text(who, 60) or None, 1 if auto else 0))
        self._changed("log")
        return rid

    def log(self, iid):
        return self._all("SELECT * FROM log WHERE incident_id=? ORDER BY t, id", (int(iid),))

    def unnote(self, entry_id):
        row = self._one("SELECT auto FROM log WHERE id=?", (int(entry_id),))
        if not row:
            raise TeamsError("Entry not found.")
        if row["auto"]:
            raise TeamsError("Lines MeshFu wrote by itself stay in the log.")
        self._run("DELETE FROM log WHERE id=?", (int(entry_id),))
        self._changed("log")

    # ---- the status board
    def units(self):
        out = self._all("SELECT * FROM units ORDER BY name COLLATE NOCASE")
        for u in out:
            u["nodes"] = json.loads(u["nodes"] or "[]")
        return out

    def unit(self, uid):
        u = self._one("SELECT * FROM units WHERE id=?", (int(uid),))
        if not u:
            raise TeamsError("Not on the board.")
        u["nodes"] = json.loads(u["nodes"] or "[]")
        return u

    def _clean_unit(self, body, old=None):
        u = dict(old or {"name": "", "kind": "person", "status": "available", "assignment": "", "contact_id": None, "nodes": [], "note": ""})
        if "name" in body:
            u["name"] = _text(body["name"], 60)
        if not u["name"]:
            raise TeamsError("Enter a name.")
        if "kind" in body:
            if body["kind"] not in KINDS:
                raise TeamsError("A person, a vehicle or a team.")
            u["kind"] = body["kind"]
        if "status" in body:
            if body["status"] not in F.STATUSES:
                raise TeamsError("Available, Deployed or Out of service.")
            u["status"] = body["status"]
        for k, n in (("assignment", 80), ("note", 200)):
            if k in body:
                u[k] = _text(body[k], n)
        if "contact_id" in body:
            u["contact_id"] = int(body["contact_id"]) if str(body.get("contact_id") or "").isdigit() else None
        if "nodes" in body:
            nodes = []
            for n in (body["nodes"] or [])[:8]:
                if isinstance(n, (list, tuple)) and len(n) == 2 and n[0] and n[1]:
                    nodes.append([str(n[0])[:40], str(n[1])[:40]])
            u["nodes"] = nodes
        return u

    def add_unit(self, body, who):
        u = self._clean_unit(body)
        now = time.time()
        uid = self._run("INSERT INTO units (name, kind, status, assignment, contact_id, nodes, checkin, changed, note) VALUES (?,?,?,?,?,?,?,?,?)",
                        (u["name"], u["kind"], u["status"], u["assignment"], u["contact_id"], json.dumps(u["nodes"]), None, now, u["note"]))
        self.note("On the board: %s (%s)" % (u["name"], self.status_word(u["status"])), who)
        self._changed("units")
        return self.unit(uid)

    @staticmethod
    def status_word(s):
        return {"available": "Available", "deployed": "Deployed", "out": "Out of service"}.get(s, s)

    def update_unit(self, uid, body, who, via="page"):
        old = self.unit(uid)
        u = self._clean_unit(body, old)
        now = time.time()
        self._run("UPDATE units SET name=?, kind=?, status=?, assignment=?, contact_id=?, nodes=?, changed=?, note=? WHERE id=?",
                  (u["name"], u["kind"], u["status"], u["assignment"], u["contact_id"], json.dumps(u["nodes"]), now, u["note"], old["id"]))
        if u["status"] != old["status"] or u["assignment"] != old["assignment"]:
            self.note("%s: %s%s%s" % (u["name"], self.status_word(u["status"]), (", " + u["assignment"]) if u["assignment"] else "",
                                      " (over the mesh)" if via == "mesh" else ""), who)
        self._changed("units")
        return self.unit(uid)

    def checkin(self, uid, who, note="", via="page"):
        u = self.unit(uid)
        self._run("UPDATE units SET checkin=? WHERE id=?", (time.time(), u["id"]))
        self.note("%s checked in%s%s" % (u["name"], (": " + _text(note, 80)) if _text(note, 80) else "", " (over the mesh)" if via == "mesh" else ""), who)
        self._changed("units")
        return self.unit(uid)

    def remove_unit(self, uid, who):
        u = self.unit(uid)
        self._run("DELETE FROM units WHERE id=?", (u["id"],))
        self.note("Removed from board: %s" % u["name"], who)
        self._changed("units")

    def unit_of_node(self, radio_id, node_id):
        for u in self.units():
            if [radio_id, node_id] in u["nodes"]:
                return u
        if self.allowed("contacts:read"):
            for p in self.ctx.contacts():
                if any(n.get("radio") == radio_id and n.get("node_id") == node_id for n in p.get("nodes") or []):
                    return next((u for u in self.units() if u["contact_id"] == p["id"]), None)
        return None

    def board(self):
        """The board with each member's position and when their node was last heard (from the node list, blurred to the
        plugin's grant)."""
        units = self.units()
        people = {p["id"]: p for p in (self.ctx.contacts() if self.allowed("contacts:read") else [])}
        nodes = {}
        try:
            for n in self.ctx.nodes():
                nodes[(n.get("radio_id"), n.get("node_id"))] = n
        except Exception:
            pass
        overdue = self.conf()["overdue_min"] * 60
        now = time.time()
        for u in units:
            refs = [tuple(x) for x in u["nodes"]]
            p = people.get(u["contact_id"])
            if p:
                u["contact"] = p["name"]
                refs += [(n.get("radio"), n.get("node_id")) for n in p.get("nodes") or []]
            best = None
            for ref in refs:
                n = nodes.get(ref)
                if n and (best is None or (n.get("last_heard") or 0) > (best.get("last_heard") or 0)):
                    best = n
            u["heard"] = best.get("last_heard") if best else None
            u["lat"], u["lon"] = (best.get("lat"), best.get("lon")) if best else (None, None)
            u["node"] = {"radio": best.get("radio_id"), "id": best.get("node_id"), "name": best.get("long_name") or best.get("short_name")} if best else None
            last = max(u["checkin"] or 0, u["changed"] or 0)
            u["overdue"] = u["status"] == "deployed" and now - last > overdue
        return units

    # ---- ICS-213
    def forms(self, iid):
        out = self._all("SELECT * FROM forms WHERE incident_id=? ORDER BY t DESC, id DESC", (int(iid),))
        for f in out:
            f["approved"] = json.loads(f["approved"] or "{}")
            parts = json.loads(f.pop("parts") or "{}")
            f["missing"] = [n for n in range(1, (f["nparts"] or 1) + 1) if str(n) not in parts] if f["dir"] == "in" else []
            f["sent_parts"] = (parts.get("sent") or []) if f["dir"] == "out" and f["state"] == "draft" else []
        return out

    def form(self, fid):
        f = self._one("SELECT * FROM forms WHERE id=?", (int(fid),))
        if not f:
            raise TeamsError("Message not found.")
        return f

    def save_form(self, body, who, fid=None):
        i = self._need_current()
        vals = {"to_": _text(body.get("to"), 60), "from_": _text(body.get("from"), 60), "subject": _text(body.get("subject"), 80),
                "message": str(body.get("message") or "").strip()[:2000],
                "approved": json.dumps({k: _text((body.get("approved") or {}).get(k), 60) for k in ("name", "position")})}
        if not vals["message"]:
            raise TeamsError("Write the message.")
        if fid is None:
            number = (self._one("SELECT MAX(number) AS n FROM forms WHERE dir='out'")["n"] or 0) + 1
            fid = self._run("INSERT INTO forms (incident_id, dir, number, t, to_, from_, subject, message, approved, state) VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (i["id"], "out", number, time.time(), vals["to_"], vals["from_"], vals["subject"], vals["message"], vals["approved"], "draft"))
        else:
            f = self.form(fid)
            if f["dir"] != "out" or f["state"] != "draft":
                raise TeamsError("Only a message not yet sent can be changed.")
            self._run("UPDATE forms SET to_=?, from_=?, subject=?, message=?, approved=? WHERE id=?",
                      (vals["to_"], vals["from_"], vals["subject"], vals["message"], vals["approved"], int(fid)))
        self._changed("forms")
        return self.form(fid)

    def lines_of(self, fid):
        f = self.form(fid)
        return F.form_lines(f["number"], f["to_"], f["from_"], f["subject"], f["message"], self.conf()["part_bytes"])

    async def send_form(self, fid, radio, channel, peer, who):
        f = self.form(fid)
        if f["dir"] != "out":
            raise TeamsError("That message was received here: reply to it instead.")
        lines = self.lines_of(fid)
        # an outgoing message's parts column keeps which parts went, and where: a send that stopped partway (the rate,
        # the radio) goes on with the missing parts to the same place instead of repeating the ones already on the air
        target = [radio, None if peer else int(channel or 0), peer or None]
        went = json.loads(f["parts"] or "{}")
        done = set(went.get("sent") or []) if f["state"] == "draft" and went.get("to") == target and went.get("n") == len(lines) else set()

        def mark(n):
            done.add(n)
            self._run("UPDATE forms SET parts=? WHERE id=?", (json.dumps({"to": target, "n": len(lines), "sent": sorted(done)}), f["id"]))
        try:
            await self._send_lines(radio, channel, peer, lines, skip=done, sent=mark)
        except Exception:
            if done:
                self.note("ICS-213 #%d: %d of %d parts sent; Send again sends the rest" % (f["number"], len(done), len(lines)), who)
                self._changed("forms")
            raise
        self._run("UPDATE forms SET state='sent', sent=?, radio=?, channel=?, peer=? WHERE id=?", (time.time(), radio, channel if not peer else None, peer, f["id"]))
        self.note("ICS-213 #%d sent: %s%s" % (f["number"], f["subject"] or f["message"][:40], (" (%d parts)" % len(lines)) if len(lines) > 1 else ""), who)
        self._changed("forms")
        return self.form(fid)

    async def reply_form(self, fid, reply, by, who, send=True):
        f = self.form(fid)
        if f["dir"] != "in":
            raise TeamsError("Only a message received here is answered.")
        reply, by = _text(reply, 400), _text(by, 60)
        if not reply:
            raise TeamsError("Write the reply.")
        if send:
            line = F.reply_line(f["number"], reply, by, self.conf()["part_bytes"])
            await self._send_lines(f["radio"], f["channel"], f["peer"], [line])
        self._run("UPDATE forms SET reply=?, reply_by=?, reply_t=?, state='replied' WHERE id=?", (reply, by, time.time(), f["id"]))
        self.note("ICS-213 #%d from %s answered%s" % (f["number"], f["node_name"] or f["from_"] or f["node"] or "", "" if send else " (on paper)"), who)
        self._changed("forms")
        return self.form(fid)

    def remove_form(self, fid):
        self.form(fid)
        self._run("DELETE FROM forms WHERE id=?", (int(fid),))
        self._changed("forms")

    async def _send_lines(self, radio, channel, peer, lines, skip=(), sent=None):
        if not self.allowed("messages:send"):
            raise TeamsError("Allow this plugin to send messages first (its permissions).")
        if not radio:
            raise TeamsError("Choose a radio.")
        first = True
        for n, line in enumerate(lines, 1):
            if n in skip:
                continue
            if not first:
                import asyncio
                await asyncio.sleep(3)
            first = False
            await self.ctx.send(radio, line, channel=int(channel or 0), peer=peer or None)
            if sent:
                sent(n)

    # ---- triage
    def patients(self, iid):
        return self._all("SELECT * FROM patients WHERE incident_id=? ORDER BY CASE color WHEN 'red' THEN 0 WHEN 'yellow' THEN 1 WHEN 'green' THEN 2 ELSE 3 END, tag",
                         (int(iid),))

    def patient(self, pid):
        p = self._one("SELECT * FROM patients WHERE id=?", (int(pid),))
        if not p:
            raise TeamsError("Patient not found.")
        return p

    def save_patient(self, body, who, pid=None, via="page"):
        with self.lock:                                   # not between close's check and its delete
            return self._save_patient(body, who, pid, via)

    def _save_patient(self, body, who, pid, via):
        i = self._need_current()
        old = self.patient(pid) if pid else None
        tag = str(body.get("tag") if "tag" in body else (old or {}).get("tag") or "").strip().upper()
        if not F.TAG_RE.match(tag):
            raise TeamsError("A tag is up to 16 letters, digits and dashes (as printed on the tag).")
        if old is None:
            same = self._one("SELECT id FROM patients WHERE incident_id=? AND tag=?", (i["id"], tag))
            if same and via == "page":
                raise TeamsError("Tag %s is on the list already." % tag)
            old = self.patient(same["id"]) if same else None          # a tag heard again over the mesh: the same patient
        elif tag != old["tag"] and self._one("SELECT id FROM patients WHERE incident_id=? AND tag=?", (i["id"], tag)):
            raise TeamsError("Tag %s is on the list already." % tag)
        color = str(body.get("color") if "color" in body else (old or {}).get("color") or "").lower()
        if color not in F.COLORS:
            raise TeamsError("The color is red, yellow, green or black.")
        lat, lon = (body.get("lat"), body.get("lon")) if "lat" in body else ((old or {}).get("lat"), (old or {}).get("lon"))
        try:
            lat, lon = (float(lat), float(lon)) if lat not in (None, "") and lon not in (None, "") else (None, None)
        except (TypeError, ValueError):
            raise TeamsError("A position is a latitude and a longitude in degrees.")
        if lat is not None and not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise TeamsError("A position is a latitude and a longitude in degrees.")
        vals = {"where_": _text(body.get("where") if "where" in body else (old or {}).get("where_"), 60),
                "dest": _text(body.get("dest") if "dest" in body else (old or {}).get("dest"), 60),
                "note": _text(body.get("note") if "note" in body else (old or {}).get("note"), 200)}
        now = time.time()
        if old is None:
            pid = self._run("INSERT INTO patients (incident_id, tag, color, lat, lon, where_, dest, note, t, changed, via, by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                            (i["id"], tag, color, lat, lon, vals["where_"], vals["dest"], vals["note"], now, now, via, _text(who, 60)))
            self.note("A patient was listed%s" % (" (over the mesh)" if via == "mesh" else ""), who)     # no tag, color or place: viewers read the log
        else:
            pid = old["id"]
            self._run("UPDATE patients SET tag=?, color=?, lat=?, lon=?, where_=?, dest=?, note=?, changed=? WHERE id=?",
                      (tag, color, lat, lon, vals["where_"], vals["dest"], vals["note"] if via == "page" else old["note"], now, pid))
            if color != old["color"]:
                self.note("A patient's triage color was changed%s" % (" (over the mesh)" if via == "mesh" else ""), who)
            if vals["dest"] and vals["dest"] != (old["dest"] or ""):
                self.note("A patient was taken away%s" % (" (over the mesh)" if via == "mesh" else ""), who)
        self._changed("patients")
        return self.patient(pid)

    async def send_patient(self, pid, radio, channel, peer, who):
        p = self.patient(pid)
        if not peer:
            ch = next((c for c in self.ctx.channels(radio) if c.get("index") == int(channel or 0)), None)
            if not ch or not ch.get("private"):
                raise TeamsError("Triage tags go only on a private channel or to one node.")
        line = F.triage_line(p["tag"], p["color"], p["lat"], p["lon"], p["where_"], p["dest"])
        await self._send_lines(radio, channel, peer, [line])
        self.note("A patient record was sent over the mesh", who)
        return p

    def remove_patient(self, pid, who):
        p = self.patient(pid)
        self._run("DELETE FROM patients WHERE id=?", (p["id"],))
        self.note("A patient record was removed from the list", who)
        self._changed("patients")

    # ---- the ICS-205 rows offered
    def plan_rows(self, handheld_list=None):
        rows = F.rows_from_radios(self.ctx.radios(), lambda rid: self.ctx.channels(rid))
        if handheld_list:
            rows += F.rows_from_handhelds(self.ctx.use("handhelds.list", list_id=handheld_list))
        return rows

    def handheld_lists(self):
        try:
            if self.ctx.has("handhelds"):
                return [{"id": x["id"], "name": x["name"]} for x in self.ctx.use("handhelds.lists")]
        except Exception:
            pass
        return []

    # ---- the mesh side
    def _listening(self, radio_id, data):
        lc = self.conf()["listen"].get(radio_id)
        if not lc:
            return False
        if data.get("peer"):
            return bool(lc.get("direct"))
        return data.get("channel") in lc.get("channels", [])

    def heard(self, radio_id, data):
        """A message heard on a radio and channel listened to -> what to answer (a line), or None. Reads ICS-213 lines,
        triage lines, and status and check-ins from team members' nodes."""
        if data.get("direction") != "rx" or not self._listening(radio_id, data):
            return None
        text, node = str(data.get("text") or ""), data.get("from_id") or data.get("peer")
        i = self.current()
        f = F.parse_form(text)
        if f and i:
            return self._heard_form(i, radio_id, data, node, f)
        t = F.parse_triage(text)
        if t and i:
            body = {"tag": t["tag"], "color": t["color"]}            # what a line leaves out stays as it was
            if t["lat"] is not None:
                body.update(lat=t["lat"], lon=t["lon"])
            if t["where"]:
                body["where"] = t["where"]
            if t["to"]:
                body["dest"] = t["to"]
            self.save_patient(body, data.get("from_name") or node, via="mesh")
            return None
        s = F.parse_status(text)
        if s:
            u = self.unit_of_node(radio_id, node)
            if not u:
                return "Your node is not on the status board." if data.get("peer") else None
            if s.get("checkin"):
                self.checkin(u["id"], data.get("from_name") or node, s["note"], via="mesh")
                return "Checked in."
            self.update_unit(u["id"], {"status": s["status"], "assignment": s["note"] if s["status"] == "deployed" else u["assignment"]},
                             data.get("from_name") or node, via="mesh")
            self._run("UPDATE units SET checkin=? WHERE id=?", (time.time(), u["id"]))
            return "Status: %s." % self.status_word(s["status"])
        return None

    def _heard_form(self, i, radio_id, data, node, f):
        if "reply" in f:
            mine = self._one("SELECT * FROM forms WHERE dir='out' AND number=? AND incident_id=?", (f["number"], i["id"]))
            if mine:
                self._run("UPDATE forms SET reply=?, reply_by=?, reply_t=?, state='replied' WHERE id=?", (f["reply"][:400], f["by"][:60], time.time(), mine["id"]))
                self.note("ICS-213 #%d answered by %s" % (f["number"], f["by"] or data.get("from_name") or node), None)
                self._changed("forms")
            return None
        row = self._one("SELECT * FROM forms WHERE dir='in' AND incident_id=? AND node=? AND number=? AND radio=?", (i["id"], node, f["number"], radio_id))
        parts = json.loads(row["parts"]) if row else {}
        if row and str(f["part"]) in parts and f["parts"] == 1:
            return None                                       # the same message again
        parts[str(f["part"])] = f["text"]
        whole = F.form_fields(F.join_parts({int(k): v for k, v in parts.items()}))
        done = len(parts) >= f["parts"]
        vals = (whole["to"], whole["from"], whole["subject"], whole["message"], json.dumps(parts), f["parts"], "received" if done else "partial")
        if row:
            self._run("UPDATE forms SET to_=?, from_=?, subject=?, message=?, parts=?, nparts=?, state=? WHERE id=?", vals + (row["id"],))
        else:
            self._run("INSERT INTO forms (incident_id, dir, number, t, radio, channel, peer, node, node_name, approved, to_, from_, subject, message, parts, nparts, state) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (i["id"], "in", f["number"], time.time(), radio_id, data.get("channel") if not data.get("peer") else None, data.get("peer"), node,
                       data.get("from_name"), "{}") + vals)
        if done and not (row and row["state"] == "received"):
            self.note("ICS-213 #%d received from %s: %s" % (f["number"], data.get("from_name") or node, whole["subject"] or whole["message"][:40]), None)
        self._changed("forms")
        return None

    def heard_incident(self, data):
        """An emergency report heard or sent (MeshFu's incident list) goes into the open incident's log."""
        if not isinstance(data, dict) or not self.current():
            return
        self.note("Emergency report%s: %s" % ((" from " + data["from_name"]) if data.get("from_name") else "", data.get("words") or data.get("text") or ""), None)

    # ---- the map
    def unit_layer(self, view):
        feats = []
        colors = {"available": "#16a34a", "deployed": "#2563eb", "out": "#6b7280"}
        for u in self.board():
            if u["lat"] is None or u["lon"] is None:
                continue
            lines = [self.status_word(u["status"]) + ((": " + u["assignment"]) if u["assignment"] else "")]
            if u["overdue"]:
                lines.append("Overdue for a check-in")
            feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [round(u["lon"], 6), round(u["lat"], 6)]},
                          "properties": {"title": u["name"], "lines": lines, "color": colors.get(u["status"], "#6b7280"), "kind": "team"}})
        return {"type": "FeatureCollection", "features": feats}

    def triage_layer(self, view):
        i = self.current()
        if not i or not self.conf()["map_triage"]:
            return {"type": "FeatureCollection", "features": []}
        colors = {"red": "#dc2626", "yellow": "#eab308", "green": "#16a34a", "black": "#111827"}
        feats = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [round(p["lon"], 6), round(p["lat"], 6)]},
                  "properties": {"title": "Tag " + p["tag"], "lines": [p["color"].upper()],      # tag and color only, as the layer's name says
                                 "color": colors[p["color"]], "kind": "triage"}}
                 for p in self.patients(i["id"]) if p["lat"] is not None]
        return {"type": "FeatureCollection", "features": feats}

    # ---- for other plugins (offered in __init__.py as teams.patients, teams.patient_add, teams.forms and teams.form):
    # reading, and adding one patient. Nothing here changes or removes a row that is on a list already. Patient
    # records are private (operators only, on the page): a plugin that reads them answers for whom it shows them to.
    def offered_patients(self):
        """The open incident's patient list: {"incident": {"id", "name"} or None, "patients": [{"id", "tag", "color",
        "lat", "lon", "where", "dest", "note", "t", "changed", "via", "by"}]}. via: how the patient came to be listed
        ("page": entered here by a person, "mesh": heard over the mesh, else the word the plugin that added it gave)."""
        i = self.current()
        if not i:
            return {"incident": None, "patients": []}
        return {"incident": {"id": i["id"], "name": i["name"]},
                "patients": [{"id": p["id"], "tag": p["tag"], "color": p["color"], "lat": p["lat"], "lon": p["lon"], "where": p["where_"] or "", "dest": p["dest"] or "",
                              "note": p["note"] or "", "t": p["t"], "changed": p["changed"], "via": p["via"] or "", "by": p["by"] or ""} for p in self.patients(i["id"])]}

    def offered_patient_add(self, tag, color, lat=None, lon=None, where="", dest="", note="", by="", via=""):
        """Add one patient to the open incident's list: only ever a new row. A tag that is on the list already is
        refused, whoever listed it, so nothing a person entered is changed through here. via: one word for the plugin
        that adds it (kept with the row; never "page" or "mesh", which are this plugin's own). Returns {"ok": True,
        "incident": id, "patient": {...}} or {"ok": False, "error": words}."""
        import re
        via = str(via or "")
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,23}", via) or via in ("page", "mesh"):
            return {"ok": False, "error": "Say which plugin adds the patient (via: one lower-case word)."}
        try:
            with self.lock:                               # the check and the new row in one step
                i = self._need_current()
                tag = str(tag or "").strip().upper()
                if F.TAG_RE.match(tag) and self._one("SELECT id FROM patients WHERE incident_id=? AND tag=?", (i["id"], tag)):
                    raise TeamsError("Tag %s is on the list already." % tag)
                body = {"tag": tag, "color": color, "lat": lat, "lon": lon, "where": where, "dest": dest, "note": note}
                p = self._save_patient(body, _text(by, 60) or via, None, via)
        except (TeamsError, F.FormError) as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "incident": i["id"],
                "patient": {"id": p["id"], "tag": p["tag"], "color": p["color"], "lat": p["lat"], "lon": p["lon"], "where": p["where_"] or "", "dest": p["dest"] or "",
                            "note": p["note"] or "", "t": p["t"], "changed": p["changed"], "via": p["via"] or "", "by": p["by"] or ""}}

    def _sheet_incident(self):
        """The incident whose forms are offered: the open one, else the newest."""
        i = self.current() or self._one("SELECT * FROM incidents ORDER BY id DESC LIMIT 1")
        return self.incident(i["id"]) if i else None

    def offered_forms(self):
        """The forms of the open incident (of the newest one when none is open) that teams.form gives: {"incident":
        {"id", "name", "closed"} or None, "forms": [{"id", "kind", "title", "t", "count", "state"}]}. The ICS 205 radio
        plan (count: its channels) and the ICS 214 activity log (count: its lines) are one each; every ICS 213 message
        is a form of its own (state: received, sent or draft)."""
        i = self._sheet_incident()
        if not i:
            return {"incident": None, "forms": []}
        log = self._one("SELECT COUNT(*) AS n, MAX(t) AS t FROM log WHERE incident_id=?", (i["id"],))
        rows = len((i["plan"] or {}).get("rows") or [])
        out = [{"id": "205", "kind": "ICS 205", "title": "Incident Radio Communications Plan", "t": None, "count": rows, "state": ""},
               {"id": "214", "kind": "ICS 214", "title": "Activity Log", "t": log["t"], "count": log["n"] or 0, "state": ""}]
        for f in self._all("SELECT id, dir, number, t, sent, subject, message, state FROM forms WHERE incident_id=? ORDER BY t DESC, id DESC LIMIT 500", (i["id"],)):
            out.append({"id": "213-%d" % f["id"], "kind": "ICS 213", "title": ("#%d %s" % (f["number"] or 0, f["subject"] or _text(f["message"], 40))).strip(),
                        "t": f["sent"] or f["t"], "count": None, "state": "received" if f["dir"] == "in" else "sent" if f["sent"] else "draft"})
        return {"incident": {"id": i["id"], "name": i["name"], "closed": bool(i["closed"])}, "forms": out}

    def offered_form(self, id, tz=0):
        """One of those forms as a sheet (forms.py: FEMA's boxes and tables in plain values), for a plugin that makes a
        file of it. tz: minutes east of UTC of the clock its times are written on. None when there is no such form."""
        i = self._sheet_incident()
        try:
            tz = max(-840, min(840, int(tz or 0)))
        except (TypeError, ValueError):
            tz = 0
        fid = str(id or "")
        if not i:
            return None
        if fid == "205":
            return F.sheet_205(i, time.time(), tz)
        if fid == "214":
            return F.sheet_214(i, self.log(i["id"]), tz)
        if fid.startswith("213-") and fid[4:].isdigit():
            f = self._one("SELECT * FROM forms WHERE id=? AND incident_id=?", (int(fid[4:]), i["id"]))
            return F.sheet_213(f, i["name"], tz) if f else None
        return None
