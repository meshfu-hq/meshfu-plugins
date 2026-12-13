"""Part A of the Drones plugin: drones heard nearby by their Remote ID, shown as markers on the TAK devices' maps.

MeshFu has no receiver of its own. A person connects one (a small board or a program that listens for Remote ID on
Bluetooth or Wi-Fi) and it hands what it hears to this plugin's ingest route, with the key an administrator made.

One report is a JSON object:
  source      text, up to 64 characters: the transmitter as the receiver saw it (its radio address). Messages from one
              source are one drone; a drone's messages arrive one at a time on Bluetooth 4, and only a Basic ID
              message carries the drone's ID, so without a source a lone Location message belongs to nobody.
  transport   how it was heard: "bt4", "bt5", "wifi-nan", "wifi-beacon" or "other" (optional)
  rssi        the signal strength the receiver measured, dBm, -150 to 20 (optional)
  receiver    the receiver's own name, up to 40 characters (optional)
and either
  raw         the message as hexadecimal text: one 25-byte Open Drone ID message or one message pack (see odid.py)
or the same already decoded, as the fields odid.report() lists: id, id_type, ua_type, status (the standard's numbers),
  lat, lon, alt, alt_baro, height, height_ref, course, speed, climb, accuracy, operator_id, operator_lat, operator_lon,
  operator_alt, operator_place, takeoff_lat, takeoff_lon, takeoff_alt, description, auth.
A report needs a source or an id. The route takes one report, a list of up to 50, {"reports": [...]}, or lines of one
JSON object each.

What a TAK user sees for each drone that says where it is:
  the drone      "Drone <last 8 characters of its ID>", an air track of unknown affiliation (or neutral, a setting; never
                 friendly, never hostile) with its course, speed and altitude, and in its remarks its ID, kind, status,
                 height, operator ID, how it was heard and when. What a drone broadcasts about itself is not verified.
  its operator   "Drone <...> operator", a ground marker, when the drone broadcasts the operator's position
  its takeoff    "Drone <...> takeoff", a spot on the map, when the drone broadcasts its takeoff point
A marker goes stale a minute after the drone's last message and is taken away four minutes later. At most 100 drones
are kept: when the list is full a new one replaces the one silent longest if that one is stale, else it is not listed.
"""
import hashlib, math, threading, time

from . import odid

MOST, STALE_S, FORGET_S, PUT_EVERY_S = 100, 60, 300, 2.0
MOST_SOURCES, MOST_BATCH, BODY_MOST = 4, 50, 64 * 1024
TRANSPORTS = {"bt4": "Bluetooth 4", "bt5": "Bluetooth 5 long range", "wifi-nan": "Wi-Fi (NAN)", "wifi-beacon": "Wi-Fi (beacon)", "other": "a receiver"}
ENVELOPE = ("source", "transport", "rssi", "receiver", "raw")
# the CoT type by the kind of aircraft the drone says it is. MIL-STD-2525 has symbols for drones only in its "military"
# branch (M-F-Q fixed wing, M-H-Q rotary wing); the affiliation in front says unknown (or neutral), and the name and
# remarks claim nothing more than "a drone heard by its Remote ID".
AIR = {1: "A-M-F-Q", 2: "A-M-H-Q", 3: "A-M-H-Q", 4: "A-M-F-Q", 6: "A-M-F-Q", 8: "A-C-L", 9: "A-C-L", 10: "A-C-L"}
TAKEOFF_TYPE = "b-m-p-s-m"                        # a spot on the map
AFFILIATIONS = {"unknown": "u", "neutral": "n"}


class RidError(ValueError):
    pass


def feet(m):
    return "%d m (%d ft)" % (round(m), round(m * 3.28084))


def speed_text(v):
    return "%s m/s (%d mph)" % (("%.2f" % v).rstrip("0").rstrip("."), round(v * 2.236936))      # Remote ID gives speed in 0.25 m/s steps


def drone_type(ua_type, affiliation="unknown"):
    return "a-%s-%s" % (AFFILIATIONS.get(affiliation, "u"), AIR.get(ua_type, "A"))


def envelope(obj):
    """One report from a receiver, checked: ({"source", "transport", "rssi", "receiver"}, the decoded fields)."""
    if not isinstance(obj, dict):
        raise RidError("A report is a JSON object.")
    meta = {}
    source = obj.get("source")
    if source is not None:
        if not isinstance(source, str) or not odid.clean(source, 64) or len(source) > 64:
            raise RidError("source is text of up to 64 characters.")
        meta["source"] = odid.clean(source, 64)
    transport = obj.get("transport", "other")
    if transport not in TRANSPORTS:
        raise RidError("transport is one of: %s." % ", ".join(TRANSPORTS))
    meta["transport"] = transport
    rssi = obj.get("rssi")
    if rssi is not None:
        if isinstance(rssi, bool) or not isinstance(rssi, (int, float)) or not math.isfinite(rssi) or not -150 <= rssi <= 20:
            raise RidError("rssi is a number from -150 to 20.")
        meta["rssi"] = int(round(rssi))
    receiver = obj.get("receiver")
    if receiver is not None:
        if not isinstance(receiver, str) or len(receiver) > 40:
            raise RidError("receiver is text of up to 40 characters.")
        meta["receiver"] = odid.clean(receiver, 40)
    rest = {k: v for k, v in obj.items() if k not in ENVELOPE}
    try:
        if "raw" in obj:
            if rest:
                raise RidError("A report is either raw or decoded fields, not both (%s)." % ", ".join(sorted(str(k)[:30] for k in rest)[:5]))
            raw = obj["raw"]
            if not isinstance(raw, str) or len(raw) > 2 * (5 + odid.SIZE * odid.PACK_MOST) + 60:
                raise RidError("raw is the message as hexadecimal text.")
            try:
                data = bytes.fromhex("".join(raw.split()).replace(":", ""))
            except ValueError:
                raise RidError("raw is the message as hexadecimal text.")
            fields = odid.sighting(odid.decode(data))
        else:
            fields = odid.report(rest)
    except odid.OdidError as e:
        raise RidError(str(e))
    if "source" not in meta and "id" not in fields:
        raise RidError("A report needs a source or an id, to know which drone it is about.")
    return meta, fields


class RemoteId:
    def __init__(self, ctx, conf):
        self.ctx, self.conf = ctx, conf
        self.mu = threading.RLock()
        self.drones = {}                             # key -> record
        self.by_source, self.by_id = {}, {}          # a source or an ID -> key
        self.seq = 0
        self.counts = {"reports": 0, "refused": 0, "over": 0}
        self.last_report = 0.0

    # ---- taking reports in
    def take(self, reports, now=None):
        """Reports from a receiver, each checked whole before it counts: {"taken", "refused": [why, ...]}."""
        now = now or time.time()
        taken, refused = 0, []
        if not self.conf()["rid_on"] or self.ctx.dark():
            return {"taken": 0, "refused": ["Remote ID is disabled." if not self.conf()["rid_on"] else "MeshFu is dark."]}
        touched = {}
        for obj in reports[:MOST_BATCH]:
            try:
                meta, fields = envelope(obj)
            except RidError as e:
                refused.append(str(e)[:200])
                continue
            with self.mu:
                rec = self._note(meta, fields, now)
                if rec is not None:
                    taken += 1
                    touched[rec["key"]] = rec
                else:
                    refused.append("The list of drones is full (%d)." % MOST)
        with self.mu:
            for key, rec in touched.items():         # each drone's markers once, as the whole post left it
                if self.drones.get(key) is rec:
                    self._show(rec, now)
            self.counts["reports"] += taken
            self.counts["refused"] += len(refused)
            if taken:
                self.last_report = now
        return {"taken": taken, "refused": refused[:10]}

    def _record(self, meta, fields, now):
        """The record a report belongs to, making one if there is room. A report that carries the drone's ID belongs to
        that ID's record; one without belongs to its source's record. A source's record that had no ID yet is the same
        drone as the ID that source now sends (a Location message heard before the Basic ID). A source that sends a
        second ID is not merged into the first: a relay may pass on several drones."""
        source, ident = meta.get("source"), fields.get("id")
        a = self.drones.get(self.by_source.get(source)) if source else None
        b = self.drones.get(self.by_id.get(ident)) if ident else None
        if ident:
            if b is None:
                rec = a if a is not None and not a.get("id") else None
            else:
                rec = b
                if a is not None and a is not b and not a.get("id"):         # the source's record without an ID was this drone
                    for k, v in a.items():
                        if k not in ("key", "sources", "shown", "put_at", "first") and b.get(k) is None:
                            b[k] = v
                    b["first"] = min(b["first"], a["first"])
                    for s in a["sources"]:
                        self._source(b, s)
                    self._forget(a["key"], keep_sources=True)
        else:
            rec = a
        if rec is None:
            if len(self.drones) >= MOST:
                oldest = min(self.drones.values(), key=lambda r: r["last"])
                if now - oldest["last"] < STALE_S:
                    self.counts["over"] += 1
                    return None
                self._forget(oldest["key"])
            self.seq += 1
            rec = {"key": "d%d" % self.seq, "sources": [], "shown": set(), "put_at": 0.0, "first": now, "last": now, "count": 0}
            self.drones[rec["key"]] = rec
        if source:
            self._source(rec, source)
        if ident:
            self.by_id[ident] = rec["key"]
        return rec

    def _source(self, rec, source):
        if source not in rec["sources"]:
            rec["sources"].append(source)
            for gone in rec["sources"][:-MOST_SOURCES]:
                if self.by_source.get(gone) == rec["key"]:
                    del self.by_source[gone]
            del rec["sources"][:-MOST_SOURCES]
        self.by_source[source] = rec["key"]

    def _note(self, meta, fields, now):
        """The report added to its drone's record: the record, or None when there is no room for a new drone."""
        rec = self._record(meta, fields, now)
        if rec is None:
            return None
        for k, v in fields.items():
            rec[k] = v
        if "lat" in fields:
            rec["fix_at"] = now
        if "height" in fields and "height_ref" not in fields:
            rec.pop("height_ref", None)
        for k in ("transport", "rssi", "receiver"):
            if k in meta:
                rec[k] = meta[k]
            elif k != "transport":
                rec.pop(k, None)
        rec["last"], rec["count"], rec["dirty"] = now, rec["count"] + 1, True
        return rec

    # ---- showing
    @staticmethod
    def tail(rec):
        ident = rec.get("id") or (rec["sources"][-1] if rec["sources"] else rec["key"])
        return "".join(ch for ch in ident if ch.isalnum())[-8:].upper() or rec["key"]

    def name(self, rec):
        return "Drone " + self.tail(rec)

    @staticmethod
    def marker_id(rec, part=""):
        return "rid%s-%s" % (part, hashlib.sha256(rec["key"].encode()).hexdigest()[:16])

    def remarks(self, rec, now):
        lines = ["Drone heard by its Remote ID broadcast. What it says about itself is not verified."]
        if rec.get("id"):
            kind = odid.ID_TYPES.get(rec.get("id_type"), "")
            lines.append("ID: %s%s" % (rec["id"], " (%s)" % kind if kind else ""))
        else:
            lines.append("ID: not heard yet.")
        if rec.get("ua_type") is not None:
            lines.append("Kind: %s" % odid.UA_TYPES[rec["ua_type"]])
        if rec.get("status"):
            lines.append("Status: %s" % odid.STATUS[rec["status"]])
        if rec.get("height") is not None:
            lines.append("Height: %s above %s" % (feet(rec["height"]), "the ground" if rec.get("height_ref") == "ground" else "its takeoff point"))
        if rec.get("alt") is not None:
            lines.append("Altitude: %s above the WGS84 ellipsoid" % feet(rec["alt"]))
        elif rec.get("alt_baro") is not None:
            lines.append("Pressure altitude: %s" % feet(rec["alt_baro"]))
        move = []
        if rec.get("speed") is not None:
            move.append("speed %s" % speed_text(rec["speed"]))
        if rec.get("course") is not None:
            move.append("course %d°" % round(rec["course"]))
        if rec.get("climb"):
            move.append("%s %s m/s" % ("climbing" if rec["climb"] > 0 else "descending", ("%.1f" % abs(rec["climb"])).rstrip("0").rstrip(".")))
        if move:
            lines.append(", ".join(move).capitalize())
        if rec.get("operator_id"):
            lines.append("Operator ID: %s" % rec["operator_id"])
        if rec.get("description"):
            lines.append("It says: %s" % rec["description"])
        if rec.get("auth"):
            lines.append("It sends an authentication message, which MeshFu cannot check.")
        heard = "Heard over %s" % TRANSPORTS.get(rec.get("transport"), "a receiver")
        if rec.get("receiver"):
            heard += " by the receiver %s" % rec["receiver"]
        if rec.get("rssi") is not None:
            heard += ", %d dBm" % rec["rssi"]
        lines.append("%s, at %s UTC." % (heard, time.strftime("%H:%M:%S", time.gmtime(rec["last"]))))
        return "\n".join(lines)[:1000]

    def _show(self, rec, now, force=False):
        """Put the drone's markers (again), at most every two seconds; nothing while Remote ID is disabled or MeshFu is dark."""
        c = self.conf()
        if not c["rid_on"] or self.ctx.dark() or rec.get("lat") is None or now - rec.get("fix_at", 0) >= STALE_S:
            return                                   # a position a minute old is not put again: its marker goes stale
        if not force and now - rec["put_at"] < PUT_EVERY_S:
            return                                   # held back: the worker puts it when the two seconds are over (tick)
        rec["put_at"], rec["dirty"] = now, False
        name, aff = self.name(rec), c["rid_affiliation"]
        spec = {"name": name, "lat": rec["lat"], "lon": rec["lon"], "type": drone_type(rec.get("ua_type"), aff), "how": "m-g", "stale": STALE_S,
                "remarks": self.remarks(rec, now)}
        if rec.get("alt") is not None:
            spec["alt"] = rec["alt"]
        if rec.get("accuracy") is not None:
            spec["ce"] = rec["accuracy"]
        if rec.get("course") is not None or rec.get("speed") is not None:
            spec["course"], spec["speed"] = rec.get("course") or 0, rec.get("speed") or 0
        want = {"": spec}
        letter = AFFILIATIONS.get(aff, "u")
        if rec.get("operator_lat") is not None:
            place = {"live": "its live position", "fixed": "a fixed position"}.get(rec.get("operator_place"), "its position")
            want["o"] = {"name": name + " operator", "lat": rec["operator_lat"], "lon": rec["operator_lon"], "type": "a-%s-G" % letter, "how": "m-g", "stale": STALE_S,
                         "remarks": "The operator of %s, where the drone's Remote ID broadcast says the operator is (%s). Not verified.%s" % (
                             name, place, " Operator ID: %s" % rec["operator_id"] if rec.get("operator_id") else "")}
            if rec.get("operator_alt") is not None:
                want["o"]["alt"] = rec["operator_alt"]
        if rec.get("takeoff_lat") is not None:
            want["t"] = {"name": name + " takeoff", "lat": rec["takeoff_lat"], "lon": rec["takeoff_lon"], "type": TAKEOFF_TYPE, "how": "m-g", "stale": STALE_S,
                         "remarks": "The takeoff point of %s, as the drone's Remote ID broadcast gives it. Not verified." % name}
            if rec.get("takeoff_alt") is not None:
                want["t"]["alt"] = rec["takeoff_alt"]
        for part in [p for p in rec["shown"] if p not in want]:
            self._drop(rec, part)
        for part, s in want.items():
            try:
                self.ctx.tak_put(self.marker_id(rec, part), **s)
                rec["shown"].add(part)
            except Exception as e:
                self.ctx.log.warning("a drone's marker could not be shown: %s", e)

    def _drop(self, rec, part):
        try:
            self.ctx.tak_drop(self.marker_id(rec, part))
        except Exception:
            pass                                     # it ends by itself at its stale time
        rec["shown"].discard(part)

    def _forget(self, key, keep_sources=False):
        rec = self.drones.pop(key, None)
        if rec is None:
            return
        for part in list(rec["shown"]):
            self._drop(rec, part)
        if not keep_sources:
            for s in rec["sources"]:
                if self.by_source.get(s) == key:
                    del self.by_source[s]
        if rec.get("id") and self.by_id.get(rec["id"]) == key:
            del self.by_id[rec["id"]]

    def tick(self, now=None):
        """Forget the drones silent for five minutes; take every marker away when Remote ID is disabled or MeshFu is dark."""
        now = now or time.time()
        with self.mu:
            c = self.conf()
            off = not c["rid_on"] or self.ctx.dark()
            for key, rec in list(self.drones.items()):
                if now - rec["last"] >= FORGET_S or (not c["rid_on"]):
                    self._forget(key)
                elif off:
                    for part in list(rec["shown"]):
                        self._drop(rec, part)
                elif rec.get("dirty"):               # news held back by the two seconds between two puts
                    self._show(rec, now)

    def clear(self):
        with self.mu:
            for key in list(self.drones):
                self._forget(key)
            self.by_source.clear()
            self.by_id.clear()

    def refresh(self):
        """Put every marker again now (the kind of marker was changed in the settings)."""
        now = time.time()
        with self.mu:
            for rec in self.drones.values():
                self._show(rec, now, force=True)

    def view(self, now=None):
        now = now or time.time()
        with self.mu:
            c = self.conf()
            dark = bool(self.ctx.dark())
            rows = []
            for rec in self.drones.values():
                stale = now - rec.get("fix_at", 0) >= STALE_S
                state = "off" if not c["rid_on"] else "dark" if dark else "no_position" if rec.get("lat") is None else "stale" if stale else "shown"
                rows.append({"key": rec["key"], "name": self.name(rec), "id": rec.get("id") or "", "id_type": odid.ID_TYPES.get(rec.get("id_type"), ""),
                             "kind": odid.UA_TYPES[rec["ua_type"]] if rec.get("ua_type") is not None else "", "status": odid.STATUS.get(rec.get("status"), "") if rec.get("status") else "",
                             "height": rec.get("height"), "height_ref": rec.get("height_ref") or "", "alt": rec.get("alt"), "speed": rec.get("speed"), "course": rec.get("course"),
                             "operator_id": rec.get("operator_id") or "", "operator": rec.get("operator_lat") is not None, "takeoff": rec.get("takeoff_lat") is not None,
                             "transport": TRANSPORTS.get(rec.get("transport"), ""), "rssi": rec.get("rssi"), "receiver": rec.get("receiver") or "",
                             "description": rec.get("description") or "", "first": rec["first"], "last": rec["last"], "count": rec["count"], "state": state,
                             "type": drone_type(rec.get("ua_type"), c["rid_affiliation"])})
            rows.sort(key=lambda r: -r["last"])
            return {"rows": rows, "most": MOST, "stale_s": STALE_S, "forget_s": FORGET_S, "counts": dict(self.counts), "last_report": self.last_report,
                    "shown": sum(1 for r in rows if r["state"] == "shown")}

    def stop(self):
        with self.mu:
            for rec in self.drones.values():
                for part in list(rec["shown"]):
                    self._drop(rec, part)
