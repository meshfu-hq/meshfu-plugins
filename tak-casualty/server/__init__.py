"""Casualty and ICS to TAK: ties MeshFu's patient list and ICS forms (the Teams and incidents plugin) to the casualty
report of TAK apps, for the TAK devices connected to this server. Uses only ctx (interface version 2).

Three parts, each with a setting of its own that starts disabled. Enabling the plugin reads, shows and sends nothing.

In      A casualty report a TAK device sends to everyone (ATAK's 9-line MEDEVAC or CASEVAC request: a CoT event of
        type b-r-f-h-c; medevac.py has the format and where it is documented) becomes an entry in this plugin's own
        list: the place, the title, the nine lines, the ZMIST lines. The device's later version of the same report
        updates that entry. A deletion of the report closes the entry; nothing a device says deletes one.
        With a second setting, each patient the report counts is also added to Teams' patient list, with the START
        color its precedence reads as (urgent: red, priority: yellow, routine: green). That goes through the service
        Teams offers (teams.patient_add), which only ever adds: a device's report never changes or removes a patient
        that is on the list, whoever listed it. A report that changes later changes this plugin's entry only; the
        page then says that the colors on Teams' list differ, and a person decides.
Out     Teams' patients that have a position, as markers on the TAK devices' maps: a spot marker (type b-m-p-s-m, a
        marked place that claims no affiliation) in the triage color, or, if an administrator chooses, a casualty
        report of its own (b-r-f-h-c) with one patient in the matching precedence. By default a marker says only the
        triage color and the patient's number on this page. The tag number, where the patient was found and the
        note go out only when an administrator enables that: every connected TAK device then sees them. Patients who
        were taken away, and patients that came from a TAK device's own report, are not shown. Markers are put again
        every few minutes with a stale time a little longer, and taken away when the patient is, when the setting is
        disabled and while MeshFu is dark.
Forms   An operator shares one ICS form kept by Teams (ICS 205, 213 or 214) with the TAK devices: it is written as a
        PDF (sheet.py), wrapped as a data package and kept among the files TAK apps list on this server. The page
        lists what was shared, and each file can be removed again.

Casualty reports and patients are shown to operators and administrators only, as in Teams. Without the Teams and
incidents plugin (not installed, or disabled) the In part still keeps its own list; the other two have nothing to show.
Nothing is fetched from anywhere and nothing is sent over a radio.
"""
import asyncio, json, os, re, threading, time, uuid

from fastapi import Body, HTTPException

from . import medevac as MV
from . import sheet as SH

VIA = "tak-casualty"                              # how Teams' list names a patient this plugin added
OWN = "meshfu-tak-casualty-"                      # how the uid of everything this plugin shows to TAK devices begins (MeshFu makes it from the plugin's id)
SPOT = "b-m-p-s-m"                                # a spot marker: a marked place, no affiliation
COLORS = {"red": "#dc2626", "yellow": "#eab308", "green": "#16a34a", "black": "#111827"}     # as Teams draws its triage tags
MEANS = {"red": "immediate", "yellow": "delayed", "green": "minor", "black": "deceased or expectant"}
ORDER = ("red", "yellow", "green", "black")
WORDS = {"urgent": "urgent", "urgent_surgical": "urgent surgical", "priority": "priority", "routine": "routine", "convenience": "convenience"}
DEFAULTS = {"in": False,                          # read the casualty reports TAK devices send
            "to_teams": False,                    # also add their patients to Teams' patient list
            "out": False,                         # show Teams' patients on the TAK devices' maps
            "out_as": "marker",                   # marker: a spot marker; report: a casualty report (b-r-f-h-c)
            "names": False,                       # markers also carry the tag number, where found and the note
            "forms": False}                       # operators may share ICS forms with the TAK devices
POLL_S, RESEND_S, STALE_S = 20, 240, 600          # Teams' list is looked at, an unchanged marker is put again, a marker lasts
MOST_REPORTS, MOST_PER_REPORT, MOST_ADDED, MOST_OUT, MOST_FILES = 500, 20, 300, 500, 200
KEEP_FILES_S = 30 * 86400                         # MeshFu keeps a file for TAK devices this long
FORM = re.compile(r"^(205|214|213-[0-9]{1,9})$")
HASH = re.compile(r"^[0-9a-f]{64}$")


class CasualtyError(Exception):
    pass


def argb(color):
    """'#rrggbb' -> the signed whole number TAK writes a color as."""
    v = (255 << 24) | int(color.lstrip("#")[:6], 16)
    return v - (1 << 32) if v >= 1 << 31 else v


def marker_words(p, names):
    """What one patient's marker says on a TAK map: (name, remarks). Without names: the triage color and the patient's
    number here, nothing else. With names: also the tag number, where the patient was found and the note."""
    color = str(p["color"]).upper()
    lines = ["Triage: %s (%s)." % (color, MEANS[p["color"]])]
    if names:
        name = "%s %s" % (MV.one_line(p["tag"], 16), color)
        lines.append("Tag number: %s." % MV.one_line(p["tag"], 16))
        if MV.one_line(p.get("where")):
            lines.append("Where found: %s." % MV.one_line(p["where"], 60))
        if MV.one_line(p.get("note")):
            lines.append("Note: %s" % MV.one_line(p["note"], 200))
    else:
        name = "Patient %d %s" % (p["id"], color)
        lines.append("Patient %d on MeshFu's patient list." % p["id"])
    if p.get("changed"):
        lines.append("Last changed %s UTC." % time.strftime("%Y-%m-%d %H:%M", time.gmtime(p["changed"])))
    lines.append("From MeshFu.")
    return name, "\n".join(lines)


class Casualty:
    def __init__(self, ctx):
        self.ctx = ctx
        self.shown = {}                              # thing id -> {"sig", "at", "name", "remarks"}: what is on the TAK maps now
        self.out_note, self.out_at, self.due, self.in_note = "", 0.0, 0.0, ""
        self.tick, self._task, self.running = 2.0, None, False
        self._mu = threading.RLock()                 # one refresh of the markers, or one change of settings, at a time
        self._db_mu = threading.RLock()              # the one database connection is used from MeshFu's loop, the routes and the refresh
        self._conf = None
        with self._db_mu:
            db = ctx.db()
            db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS reports (id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT UNIQUE, state TEXT, lat REAL, lon REAL, alt REAL, place TEXT, "
                       "fields TEXT, from_uid TEXT, from_name TEXT, first REAL, t REAL, stale REAL, updates INTEGER, closed REAL, closed_by TEXT, closed_how TEXT, teams TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS files (hash TEXT PRIMARY KEY, name TEXT, form TEXT, kind TEXT, title TEXT, incident TEXT, size INTEGER, t REAL, by TEXT)")

    # ---- the database
    def _all(self, sql, args=()):
        with self._db_mu:
            return [dict(r) for r in self.ctx.db().execute(sql, args).fetchall()]

    def _one(self, sql, args=()):
        rows = self._all(sql, args)
        return rows[0] if rows else None

    def _run(self, sql, args=()):
        with self._db_mu:
            return self.ctx.db().execute(sql, args).lastrowid

    def _changed(self):
        try:
            self.ctx.emit("changed", None)
        except Exception:
            pass

    # ---- settings
    def conf(self):
        if self._conf is None:
            row = self._one("SELECT value FROM kv WHERE key='conf'")
            try:
                saved = json.loads(row["value"]) if row else {}
            except ValueError:
                saved = {}
            c = dict(DEFAULTS)
            if isinstance(saved, dict):
                c.update({k: v for k, v in saved.items() if k in DEFAULTS and type(v) is type(DEFAULTS[k])})
            if c["out_as"] not in ("marker", "report"):
                c["out_as"] = "marker"
            self._conf = c
        return dict(self._conf)

    def set_conf(self, body):
        """Change settings: only what the request names; everything it sends is checked first, and nothing is saved
        when any of it is refused. The markers follow at once."""
        with self._mu:
            c = self.conf()
            if not isinstance(body, dict):
                raise CasualtyError("Settings are sent as names and values.")
            unknown = sorted(str(k)[:40] for k in body if k not in DEFAULTS)
            if unknown:
                raise CasualtyError("Unknown setting: %s." % ", ".join(unknown[:5]))
            for k in ("in", "to_teams", "out", "names", "forms"):
                if k in body:
                    if not isinstance(body[k], bool):
                        raise CasualtyError("A setting that is enabled or disabled must be true or false.")
                    c[k] = body[k]
            if "out_as" in body:
                if body["out_as"] not in ("marker", "report"):
                    raise CasualtyError("Patients are shown as markers (marker) or as casualty reports (report).")
                c["out_as"] = body["out_as"]
            self._run("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))
            self._conf = c
            self.refresh()
            return dict(c)

    # ---- the Teams and incidents plugin, through the services it offers and nothing else
    def teams_on(self):
        try:
            return bool(self.ctx.has("teams"))
        except Exception:
            return False

    def _teams(self, name, **args):
        """One of Teams' services; None when Teams is not installed, is disabled, or the call fails."""
        if not self.teams_on():
            return None
        try:
            return self.ctx.use("teams." + name, **args)
        except Exception as e:
            self.ctx.log.warning("teams.%s: %s", name, e)
            return None

    # ---- in: what the TAK devices say to everyone (ctx.on("tak"))
    def heard(self, data):
        """An event a TAK device sent to everyone. A casualty report is kept; a deletion that names one closes it.
        Returns the entry's id when one was made or changed. While reading is disabled nothing is read."""
        if not isinstance(data, dict) or data.get("what") != "event" or data.get("to") is not None:
            return None
        kind, xml, who = str(data.get("type") or ""), data.get("xml") or "", data.get("from") if isinstance(data.get("from"), dict) else {}
        if kind == MV.DELETE and self.shown:
            self._marker_deleted(MV.read_delete(xml))
        if not self.conf()["in"]:
            return None
        if kind == MV.DELETE:
            uid = MV.read_delete(xml)
            return self._closed_by_device(uid, who) if uid else None
        if not MV.is_report(kind):
            return None
        rep = MV.read_report(xml)
        if not rep or rep["uid"].startswith("meshfu-"):
            return None                              # unreadable; or one MeshFu shows itself, sent on by a device: never read back
        return self._take(rep, who)

    def _marker_deleted(self, uid):
        """A device deleted one of the markers this plugin shows, on every device's map: that deletes no patient, so the
        marker is put again at the next look, which is brought forward."""
        tid = uid[len(OWN):] if uid.startswith(OWN) else ""
        if tid and tid in self.shown:
            self.shown[tid]["at"] = 0
            self.due = 0.0

    def _place(self, lat, lon):
        """The name of the place at a position, from this server's own place names (places:read), as kept text."""
        if lat is None or not any(str(g).split("?")[0].partition("@")[0] == "places:read" for g in self._grants()):
            return ""
        try:
            got = self.ctx.place_near(lat, lon)
        except Exception:
            return ""
        if not isinstance(got, dict) or not got.get("name"):
            return ""
        near = got.get("by") != "boundary"
        if near and isinstance(got.get("km"), (int, float)) and got["km"] > 50:
            return ""
        return json.dumps({"name": MV.one_line(", ".join(x for x in (str(got["name"]), str(got.get("admin") or "")) if x), 80), "near": near})

    def _grants(self):
        try:
            return [str(g) for g in self.ctx.granted()]
        except Exception:
            return []

    def _take(self, rep, who):
        now, fields = time.time(), json.dumps(rep["fields"], sort_keys=True)
        name, from_uid = MV.one_line(who.get("callsign"), 60), MV.clean(who.get("uid"), 200)
        stale = min(rep["stale"] if rep["stale"] else now + 86400, now + 30 * 86400)
        with self._db_mu:
            row = self._one("SELECT * FROM reports WHERE uid=?", (rep["uid"],))
            if row is None:
                if not self._room():
                    self.in_note = "The list is full (%d reports): a new casualty report was not kept. Delete closed reports." % MOST_REPORTS
                    return None
                rid = self._run("INSERT INTO reports (uid, state, lat, lon, alt, place, fields, from_uid, from_name, first, t, stale, updates, teams) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (rep["uid"], "open", rep["lat"], rep["lon"], rep["alt"], self._place(rep["lat"], rep["lon"]), fields, from_uid, name, now, now, stale, 0, "{}"))
                state = "open"
            else:
                rid = row["id"]
                moved = (row["lat"], row["lon"]) != (rep["lat"], rep["lon"])
                same = row["fields"] == fields and not moved
                # a report that was closed is open again when its device deleted it and now sends it again, or when
                # what it says changed; one a person closed here stays closed while it only says the same again
                state = "open" if row["state"] == "open" or row["closed_how"] == "device" or not same else "closed"
                place = self._place(rep["lat"], rep["lon"]) if moved else row["place"]
                self._run("UPDATE reports SET state=?, lat=?, lon=?, alt=?, place=?, fields=?, from_uid=?, from_name=?, t=?, stale=?, updates=updates+?, closed=?, closed_by=?, closed_how=? WHERE id=?",
                          (state, rep["lat"], rep["lon"], rep["alt"], place, fields, from_uid, name, now, stale, 0 if same else 1,
                           row["closed"] if state == "closed" else None, row["closed_by"] if state == "closed" else None, row["closed_how"] if state == "closed" else None, rid))
            self.in_note = ""
        if state == "open" and self.conf()["to_teams"]:
            self._to_teams(rid, name)
        self._changed()
        return rid

    def _room(self):
        """Room for one more report: when the list is full the closed one that was closed longest ago goes."""
        with self._db_mu:
            if self._one("SELECT COUNT(*) AS n FROM reports")["n"] < MOST_REPORTS:
                return True
            old = self._one("SELECT id FROM reports WHERE state='closed' ORDER BY closed LIMIT 1")
            if not old:
                return False
            self._run("DELETE FROM reports WHERE id=?", (old["id"],))
            return True

    def _closed_by_device(self, uid, who):
        row = self._one("SELECT id FROM reports WHERE uid=? AND state='open'", (uid,))
        if not row:
            return None
        self._run("UPDATE reports SET state='closed', closed=?, closed_by=?, closed_how='device' WHERE id=?", (time.time(), MV.one_line(who.get("callsign"), 60), row["id"]))
        self._changed()
        return row["id"]

    def _to_teams(self, rid, by):
        """Add the patients a report counts to Teams' patient list: those not added yet for the incident that is open,
        each as a new row through teams.patient_add. Nothing that is on the list is changed. Returns how many were added."""
        row = self._one("SELECT * FROM reports WHERE id=?", (int(rid),))
        if not row:
            return 0
        fields = json.loads(row["fields"])
        kept = json.loads(row["teams"] or "{}")
        got = self._teams("patients")
        note, added = "", 0
        if got is None:
            note = "teams_off"
        elif not got.get("incident"):
            note = "no_incident"
        else:
            if kept.get("incident") != got["incident"]["id"]:
                kept = {"incident": got["incident"]["id"], "added": []}
            want = MV.triage(fields, MOST_PER_REPORT)
            if not want:
                note = "no_precedence"
            mine = sum(1 for p in got.get("patients") or [] if p.get("via") == VIA)
            where = MV.one_line("TAK: %s" % (fields.get("title") or "casualty report"), 60)
            for slot in range(len(kept["added"]), len(want)):
                if mine + added >= MOST_ADDED:
                    note = "most"
                    break
                color, precedence = want[slot]
                tag = "TAK%d-%d" % (row["id"], slot + 1)
                out = self._teams("patient_add", tag=tag, color=color, lat=row["lat"], lon=row["lon"], where=where,
                                  note="From a TAK casualty report: %s." % WORDS[precedence], by=MV.one_line("TAK device %s" % (by or "unknown"), 60), via=VIA)
                if not isinstance(out, dict) or not out.get("ok"):
                    note = "refused"
                    kept["error"] = MV.one_line((out or {}).get("error") if isinstance(out, dict) else "", 200)
                    break
                kept["added"].append({"id": out["patient"]["id"], "tag": out["patient"]["tag"], "color": out["patient"]["color"]})
                kept.pop("error", None)
                added += 1
        kept["note"] = note
        self._run("UPDATE reports SET teams=? WHERE id=?", (json.dumps(kept), row["id"]))
        return added

    # ---- what a person does with a report here
    def _report(self, rid):
        row = self._one("SELECT * FROM reports WHERE id=?", (int(rid),))
        if not row:
            raise CasualtyError("There is no such casualty report.")
        return row

    def close(self, rid, who):
        row = self._report(rid)
        if row["state"] != "closed":
            self._run("UPDATE reports SET state='closed', closed=?, closed_by=?, closed_how='person' WHERE id=?", (time.time(), MV.one_line(who, 60), row["id"]))
            self._changed()

    def reopen(self, rid):
        row = self._report(rid)
        if row["state"] != "open":
            self._run("UPDATE reports SET state='open', closed=NULL, closed_by=NULL, closed_how=NULL WHERE id=?", (row["id"],))
            self._changed()

    def remove(self, rid):
        row = self._report(rid)
        if row["state"] != "closed":
            raise CasualtyError("Close the casualty report before deleting it.")
        self._run("DELETE FROM reports WHERE id=?", (row["id"],))
        self._changed()

    def add_to_teams(self, rid, who):
        row = self._report(rid)
        if not self.conf()["to_teams"]:
            raise CasualtyError("Adding patients to the patient list is disabled.")
        if not self.teams_on():
            raise CasualtyError("The Teams and incidents plugin is not enabled.")
        added = self._to_teams(row["id"], row["from_name"])
        self._changed()
        return added

    def _report_view(self, row, incident, now):
        fields = json.loads(row["fields"])
        kept = json.loads(row["teams"] or "{}")
        here = bool(incident) and kept.get("incident") == incident
        added = (kept.get("added") or []) if here else []
        want = [c for c, _ in MV.triage(fields, MOST_PER_REPORT)]
        try:
            place = json.loads(row["place"]) if row["place"] else None
        except ValueError:
            place = None
        urgency = fields.get("urgency") or {}
        return {"id": row["id"], "state": row["state"], "stale": row["state"] == "open" and bool(row["stale"]) and row["stale"] < now,
                "lat": row["lat"], "lon": row["lon"], "place": place, "title": fields.get("title") or "", "from": row["from_name"] or "",
                "first": row["first"], "t": row["t"], "updates": row["updates"] or 0, "closed": row["closed"], "closed_by": row["closed_by"] or "", "closed_how": row["closed_how"] or "",
                "patients": MV.patients(fields), "top": next((k for k in MV.PRECEDENCES if urgency.get(k)), ""), "fields": fields,
                "teams": {"added": added, "note": (kept.get("note") or "") if here or kept.get("note") in ("teams_off", "no_incident") else "", "error": (kept.get("error") or "") if here else "",
                          "missing": max(0, len(want) - len(added)), "differs": [a["color"] for a in added] != want[:len(added)] or len(added) > len(want)}}

    # ---- out: Teams' patients on the TAK devices' maps
    def survey(self, c):
        """Teams' patients and what becomes of each: (rows, why, incident). A row's state is ready (it gets a marker),
        over (more than the most markers), no_place, taken (taken away) or from_tak (it came from a TAK device's own
        report). why: "", teams_off or no_incident. incident: the open incident, {"id", "name"}, or None."""
        got = self._teams("patients")
        if not isinstance(got, dict):
            return [], "teams_off", None
        if not isinstance(got.get("incident"), dict):
            return [], "no_incident", None
        rows = []
        for p in (got.get("patients") or [])[:5000]:
            if not isinstance(p, dict) or p.get("color") not in COLORS or not isinstance(p.get("id"), int):
                continue
            lat, lon = p.get("lat"), p.get("lon")
            placed = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (lat, lon)) and -90 <= lat <= 90 and -180 <= lon <= 180
            state = "from_tak" if p.get("via") == VIA else "taken" if MV.one_line(p.get("dest")) else "ready" if placed else "no_place"
            name, remarks = marker_words(p, c["names"])
            spec = None
            if state == "ready":
                spec = {"name": name, "lat": float(lat), "lon": float(lon), "how": "h-e", "remarks": remarks, "stale": STALE_S}
                if c["out_as"] == "report":
                    spec.update(type=MV.TYPE, detail=MV.detail(name, p["color"], remarks))
                else:
                    spec.update(type=SPOT, color=COLORS[p["color"]], icon="COT_MAPPING_SPOTMAP/%s/%d" % (SPOT, argb(COLORS[p["color"]])))
            rows.append({"id": p["id"], "tag": MV.one_line(p.get("tag"), 16), "color": p["color"], "where": MV.one_line(p.get("where"), 60), "placed": placed, "changed": p.get("changed"),
                         "state": state, "thing": ("c%d" if c["out_as"] == "report" else "p%d") % p["id"], "name": name, "remarks": remarks, "spec": spec})
        ready = sorted((r for r in rows if r["state"] == "ready"), key=lambda r: (ORDER.index(r["color"]), r["id"]))
        for r in ready[MOST_OUT:]:
            r["state"], r["spec"] = "over", None
        return rows, "", got["incident"]

    def refresh(self, now=None):
        """Put the markers that are new or changed, put the others again when they are due, and take away those whose
        patient is no longer shown. Returns how many are on the TAK maps."""
        with self._mu:
            now, c = now or time.time(), self.conf()
            self.due = time.time() + POLL_S
            rows = self.survey(c)[0] if c["out"] and not self.ctx.dark() else []
            want = {r["thing"]: r for r in rows if r["state"] == "ready"}
            for tid in [t for t in self.shown if t not in want]:
                try:
                    self.ctx.tak_drop(tid)
                except Exception as e:               # it ends by itself at its stale time
                    self.ctx.log.warning("a marker could not be taken away: %s", e)
                self.shown.pop(tid, None)
            failed = ""
            for tid, r in want.items():
                sig, old = json.dumps(r["spec"], sort_keys=True), self.shown.get(tid)
                if old and old["sig"] == sig and now - old["at"] < RESEND_S:
                    continue
                try:
                    self.ctx.tak_put(tid, **r["spec"])
                    self.shown[tid] = {"sig": sig, "at": now, "name": r["name"], "remarks": r["remarks"]}
                except Exception as e:
                    failed = str(e)[:160] or e.__class__.__name__
            self.out_at, self.out_note = now, failed
            return len(self.shown)

    # ---- forms: one ICS form as a file for the TAK devices
    def forms(self):
        got = self._teams("forms")
        if not isinstance(got, dict) or not got.get("incident"):
            return {"incident": None, "list": []}
        inc = got["incident"]
        rows = [{"id": str(f.get("id")), "kind": MV.one_line(f.get("kind"), 20), "title": MV.one_line(f.get("title"), 80), "t": f.get("t") if isinstance(f.get("t"), (int, float)) else None,
                 "count": f.get("count") if isinstance(f.get("count"), int) and not isinstance(f.get("count"), bool) else None,
                 "state": f.get("state") if f.get("state") in ("received", "sent", "draft") else ""} for f in (got.get("forms") or [])[:600] if isinstance(f, dict) and FORM.match(str(f.get("id")))]
        return {"incident": {"name": MV.one_line(inc.get("name"), 80), "closed": bool(inc.get("closed"))}, "list": rows}

    def files(self):
        self._run("DELETE FROM files WHERE t < ?", (time.time() - KEEP_FILES_S,))          # MeshFu itself removes a file after that long
        return self._all("SELECT hash, name, form, kind, title, incident, size, t, by FROM files ORDER BY t DESC LIMIT ?", (MOST_FILES,))

    def share(self, form_id, tz, who):
        """Write one of Teams' forms as a PDF in a data package and hand it to MeshFu for the TAK devices."""
        if not self.conf()["forms"]:
            raise CasualtyError("Sharing forms with TAK devices is disabled.")
        if self.ctx.dark():
            raise CasualtyError("MeshFu is dark: nothing is shared with TAK devices.")
        if not isinstance(form_id, str) or not FORM.match(form_id):
            raise CasualtyError("Choose a form from the list.")
        if isinstance(tz, bool) or not isinstance(tz, int) or not -840 <= tz <= 840:
            raise CasualtyError("The clock's offset from UTC is a whole number of minutes from -840 to 840.")
        if not self.teams_on():
            raise CasualtyError("The Teams and incidents plugin is not enabled.")
        if len(self.files()) >= MOST_FILES:
            raise CasualtyError("%d files are shared already. Remove one first." % MOST_FILES)
        sheet = self._teams("form", id=form_id, tz=tz)
        if not isinstance(sheet, dict):
            raise CasualtyError("That form is not there anymore.")
        try:
            name = SH.file_name(sheet.get("name"), "ICS form")
            data = SH.package(name, {name + ".pdf": SH.pdf(sheet)})
        except ValueError as e:
            raise CasualtyError(str(e))
        path = os.path.join(self.ctx.data_dir, "share-%s.zip" % uuid.uuid4().hex)      # handed over from the plugin's own folder; MeshFu keeps a copy
        try:
            with open(path, "wb") as fh:
                fh.write(data)
            row = self.ctx.tak_file(path, name=name + ".zip", public=True)
        except CasualtyError:
            raise
        except Exception as e:
            raise CasualtyError("The file could not be shared: %s" % (str(e)[:160] or e.__class__.__name__))
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
        incident = (self.forms()["incident"] or {}).get("name") or ""
        self._run("INSERT OR REPLACE INTO files (hash, name, form, kind, title, incident, size, t, by) VALUES (?,?,?,?,?,?,?,?,?)",
                  (row["hash"], row["name"], form_id, MV.one_line(sheet.get("kind"), 20), MV.one_line(sheet.get("name"), 80), incident, int(row["size"]), time.time(), MV.one_line(who, 60)))
        self._changed()
        return row

    def unshare(self, digest):
        """Take a shared file back: MeshFu no longer offers it to the TAK devices. (A device that fetched it keeps its copy.)"""
        if not isinstance(digest, str) or not HASH.match(digest):
            raise CasualtyError("There is no such file.")
        if not self._one("SELECT hash FROM files WHERE hash=?", (digest,)):
            raise CasualtyError("There is no such file.")
        try:
            there = bool(self.ctx.tak_file_drop(digest))
        except Exception as e:
            raise CasualtyError("The file could not be removed: %s" % (str(e)[:160] or e.__class__.__name__))
        self._run("DELETE FROM files WHERE hash=?", (digest,))
        self._changed()
        return there

    # ---- what the page shows
    def view(self, role, now=None):
        """The settings and what there is. Casualty reports and patients are given to operators and administrators
        only; anyone else gets the counts."""
        now, c = now or time.time(), self.conf()
        staff = role in ("admin", "operator")
        teams, dark = self.teams_on(), bool(self.ctx.dark())
        try:
            mine = {str(g).partition("?")[0] for g in self.ctx.granted()}
        except Exception:
            mine = set()
        counts = {r["state"]: r["n"] for r in self._all("SELECT state, COUNT(*) AS n FROM reports GROUP BY state")}
        out = {"conf": c, "staff": staff, "dark": dark, "teams": teams, "patients_read": "patients:read" in mine, "patients_write": "patients:write" in mine, "counts": {"open": counts.get("open", 0), "closed": counts.get("closed", 0)},
               "shown": len(self.shown), "out_at": self.out_at, "out_note": self.out_note, "in_note": self.in_note, "most": MOST_REPORTS,
               "stale_min": STALE_S // 60, "keep_days": KEEP_FILES_S // 86400, "per_report": MOST_PER_REPORT, "most_added": MOST_ADDED,
               "reports": [], "patients": [], "why": "", "incident": None, "forms": {"incident": None, "list": []}, "files": self.files()}
        if not staff:
            return out
        incident = None
        if teams and (c["out"] or c["to_teams"]):    # Teams' patients are read only for a part that is enabled
            rows, why, incident = self.survey(c)
            out["incident"] = {"name": MV.one_line(incident.get("name"), 80)} if incident else None
            if c["out"]:
                for r in rows:
                    sent = self.shown.get(r["thing"])
                    r["on"] = "shown" if sent and r["state"] == "ready" else "dark" if r["state"] == "ready" and dark else "pending" if r["state"] == "ready" else r["state"]
                    if sent and r["state"] == "ready":
                        r["name"], r["remarks"], r["sent"] = sent["name"], sent["remarks"], sent["at"]      # exactly what the devices were given
                    for k in ("spec", "thing", "state"):
                        r.pop(k, None)
                out["patients"], out["why"] = rows[:MOST_OUT + 200], why
        elif not teams and (c["out"] or c["to_teams"]):
            out["why"] = "teams_off"
        if c["in"] or counts:
            out["reports"] = [self._report_view(r, incident.get("id") if incident else None, now) for r in self._all("SELECT * FROM reports ORDER BY t DESC LIMIT ?", (MOST_REPORTS,))]
        if c["forms"] and teams:
            out["forms"] = self.forms()
        return out

    # ---- life (started by MeshFu when the plugin is on and MeshFu is not dark; stopped when it is disabled or MeshFu stops)
    def start(self):
        self.running, self.due = True, 0.0
        if self._task:
            self._task.cancel()
        self._task = asyncio.get_running_loop().create_task(self._run_loop())

    async def _run_loop(self):
        while self.running:
            if time.time() >= self.due or (self.shown and self.ctx.dark()):      # when due; and at once when MeshFu goes dark
                try:
                    if self.shown or self.conf()["out"]:
                        await asyncio.to_thread(self.refresh)
                    else:
                        self.due = time.time() + POLL_S
                except Exception:
                    self.due = time.time() + 60
                    self.ctx.log.exception("the patient markers could not be refreshed")
            await asyncio.sleep(self.tick)

    def stop(self):
        self.running = False
        if self._task:
            self._task.cancel()
            self._task = None
        got = self._mu.acquire(timeout=1.0)          # not in the middle of a refresh, and never waiting long for one
        try:
            if self.shown and any(g.split("?")[0].partition("@")[0] == "tak:write" for g in self._grants()):
                for tid in list(self.shown):         # disabled: MeshFu takes its markers away itself; stopping: the devices are told now
                    try:
                        self.ctx.tak_drop(tid)
                    except Exception:
                        pass
            self.shown.clear()
        finally:
            if got:
                self._mu.release()


def setup(ctx):
    viewer, operator, admin = ctx.need("viewer"), ctx.need("operator"), ctx.need("admin")
    cas = Casualty(ctx)
    ctx.casualty = cas                               # for tests

    def heard(_radio, data):
        try:
            cas.heard(data)
        except Exception:
            ctx.log.exception("a TAK device's event could not be read")
    ctx.on("tak", heard)
    ctx.on_start(cas.start)
    ctx.on_stop(cas.stop)

    def go(fn):
        try:
            return fn()
        except CasualtyError as e:
            raise HTTPException(400, str(e))

    def role(who):
        return (who or {}).get("role")

    def name(who):
        return (who or {}).get("name") or ""

    @ctx.router.get("/api/tak-casualty")
    def view(who=viewer):
        """The settings, and for operators and administrators: the casualty reports from TAK devices, Teams' patients
        with what each one's marker says, the forms that can be shared and the files that were."""
        return cas.view(role(who))

    @ctx.router.put("/api/tak-casualty")
    def change(body: dict = Body(...), who=admin):
        """Change settings: {in, to_teams, out, out_as (marker or report), names, forms}. What is left out stays."""
        go(lambda: cas.set_conf(body))
        ctx.audit("casualty and ICS to TAK: settings changed (%s)" % ", ".join("%s=%s" % (k, body[k]) for k in sorted(body)[:8]), name(who))
        return cas.view(role(who))

    @ctx.router.post("/api/tak-casualty/refresh")
    def refresh(who=operator):
        """Put the patients' markers again now."""
        cas.refresh()
        return cas.view(role(who))

    @ctx.router.post("/api/tak-casualty/reports/{rid}/close")
    def report_close(rid: int, who=operator):
        go(lambda: cas.close(rid, name(who)))
        return cas.view(role(who))

    @ctx.router.post("/api/tak-casualty/reports/{rid}/reopen")
    def report_reopen(rid: int, who=operator):
        go(lambda: cas.reopen(rid))
        return cas.view(role(who))

    @ctx.router.post("/api/tak-casualty/reports/{rid}/patients")
    def report_patients(rid: int, who=operator):
        """Add the patients this report counts to Teams' patient list now (those not added yet)."""
        added = go(lambda: cas.add_to_teams(rid, name(who)))
        return dict(cas.view(role(who)), added=added)

    @ctx.router.delete("/api/tak-casualty/reports/{rid}")
    def report_remove(rid: int, who=operator):
        """Delete a closed casualty report from this list."""
        go(lambda: cas.remove(rid))
        ctx.audit("casualty and ICS to TAK: a closed casualty report was deleted", name(who))
        return cas.view(role(who))

    @ctx.router.post("/api/tak-casualty/files")
    def share(body: dict = Body(...), who=operator):
        """{form, tz}: share one of Teams' forms with the TAK devices as a PDF in a data package. form: 205, 214 or
        213-<number in the list>; tz: minutes east of UTC of the clock its times are written on."""
        row = go(lambda: cas.share(body.get("form"), body.get("tz", 0), name(who)))
        ctx.audit("casualty and ICS to TAK: shared %s with the TAK devices" % row["name"], name(who))
        return dict(cas.view(role(who)), shared=row)

    @ctx.router.delete("/api/tak-casualty/files/{digest}")
    def unshare(digest: str, who=operator):
        """Remove a shared file: the TAK devices are no longer offered it."""
        there = go(lambda: cas.unshare(digest))
        ctx.audit("casualty and ICS to TAK: a shared file was removed", name(who))
        return dict(cas.view(role(who)), removed=there)
