"""Short forms sent over the mesh, and the ICS-205 radio plan made from what MeshFu knows.

Every short form is one plain line that a person can read on any device, and that MeshFu reads back:

  ICS213 #12 TO:Operations|FR:Division A|SU:Water|Need 20 cases at staging
  ICS213 #12 1/2 TO:Operations|FR:Division A|SU:Water|Need 20 cases of water at staging by 1400, and ...
  ICS213 #12 2/2 ... the rest of the message
  ICS213 #12 RE:Sending 20 cases at 1330|BY:Logistics

  TRIAGE A123 RED|@44.26012,-72.57541|AT:North lot by the bus|TO:Central hospital

  STATUS DEPLOYED Division A         (from a node linked to a team member: Available, Deployed, Out of service)
  CHECK IN all well

A triage line carries the tag, the START color, where the patient is and where they were taken: never a name or a
description. Text is split on whole characters to a number of bytes (the radio's limit, less room for a call sign).
"""
import re

COLORS = ("red", "yellow", "green", "black")
STATUSES = ("available", "deployed", "out")
FORM_RE = re.compile(r"^ICS[- ]?213\s+#(\d{1,6})\s*(?:(\d{1,2})/(\d{1,2})\s*)?(.*)$", re.I | re.S)
TRIAGE_RE = re.compile(r"^TRIAGE\s+([A-Za-z0-9-]{1,16})\s+(RED|YELLOW|GREEN|BLACK)\b\s*(.*)$", re.I | re.S)
TAG_RE = re.compile(r"^[A-Za-z0-9-]{1,16}$")


class FormError(Exception):
    pass


def _flat(text, limit):
    return " ".join(str(text or "").replace("|", "/").split())[:limit]


def split_bytes(text, size):
    """Pieces of text of at most size bytes in UTF-8, cut between characters, preferably at a space."""
    out, rest = [], text
    while rest:
        b = rest.encode()
        if len(b) <= size:
            out.append(rest)
            break
        cut = b[:size].decode("utf-8", "ignore")
        sp = cut.rfind(" ")
        if sp > len(cut) // 2:
            cut = cut[:sp + 1]
        out.append(cut.rstrip())
        rest = rest[len(cut):].lstrip()
    return out or [""]


# ---- ICS-213 general message
def form_lines(number, to, frm, subject, message, size=150):
    """The lines that carry one ICS-213 message: a single line when it fits, otherwise numbered parts."""
    head = "TO:%s|FR:%s|SU:%s|" % (_flat(to, 60), _flat(frm, 60), _flat(subject, 80))
    body = " ".join(str(message or "").split())
    if not body:
        raise FormError("Write the message.")
    one = "ICS213 #%d %s%s" % (number, head, body)
    if len(one.encode()) <= size:
        return [one]
    for parts in range(2, 10):
        prefix = "ICS213 #%d %d/%d " % (number, 9, parts)                # the longest prefix of this many parts
        room = size - len(prefix.encode())
        if room < 40:
            raise FormError("The radio's messages are too short for this form.")
        pieces = split_bytes(head + body, room)
        if len(pieces) <= parts:
            return ["ICS213 #%d %d/%d %s" % (number, i + 1, len(pieces), p) for i, p in enumerate(pieces)]
    raise FormError("The message is too long to send over the mesh: shorten it (it would take more than 9 messages).")


def reply_line(number, reply, by, size=150):
    line = "ICS213 #%d RE:%s|BY:%s" % (number, _flat(reply, 400), _flat(by, 60))
    if len(line.encode()) > size:
        raise FormError("The reply is too long to send in one message: shorten it.")
    return line


def parse_form(text):
    """One line of an ICS-213 sent over the mesh -> {number, part, parts, text} or {number, reply, by}, or None."""
    m = FORM_RE.match(str(text or "").strip())
    if not m:
        return None
    number, part, parts, rest = int(m.group(1)), m.group(2), m.group(3), m.group(4).strip()
    if part is None and rest.upper().startswith("RE:"):
        reply, _, by = rest[3:].partition("|BY:")
        return {"number": number, "reply": reply.strip(), "by": by.strip()}
    part, parts = (int(part), int(parts)) if part else (1, 1)
    if not 1 <= part <= parts <= 9:
        return None
    return {"number": number, "part": part, "parts": parts, "text": rest}


def form_fields(whole):
    """The joined parts of an ICS-213 -> {to, from, subject, message}."""
    out = {"to": "", "from": "", "subject": "", "message": whole}
    rest = whole
    for key, name in (("TO:", "to"), ("FR:", "from"), ("SU:", "subject")):
        if rest.upper().startswith(key) and "|" in rest:
            value, _, rest = rest[len(key):].partition("|")
            out[name] = value.strip()
    out["message"] = rest.strip()
    return out


def join_parts(parts):
    """Parts received {n: text} -> the whole text; the parts after the first follow on with a space between."""
    return " ".join(parts[k].strip() for k in sorted(parts))


# ---- triage
def triage_line(tag, color, lat=None, lon=None, where="", to=""):
    tag, color = str(tag or "").strip(), str(color or "").lower()
    if not TAG_RE.match(tag):
        raise FormError("A tag is up to 16 letters, digits and dashes (as printed on the tag).")
    if color not in COLORS:
        raise FormError("The color is red, yellow, green or black.")
    line = "TRIAGE %s %s" % (tag.upper(), color.upper())
    if lat is not None and lon is not None:
        line += "|@%.5f,%.5f" % (float(lat), float(lon))
    if str(where or "").strip():
        line += "|AT:" + _flat(where, 60)
    if str(to or "").strip():
        line += "|TO:" + _flat(to, 60)
    return line


def parse_triage(text):
    """A triage line -> {tag, color, lat, lon, where, to}, or None."""
    m = TRIAGE_RE.match(str(text or "").strip())
    if not m:
        return None
    out = {"tag": m.group(1).upper(), "color": m.group(2).lower(), "lat": None, "lon": None, "where": "", "to": ""}
    for bit in m.group(3).split("|"):
        bit = bit.strip()
        if bit.startswith("@"):
            try:
                lat, lon = (float(x) for x in bit[1:].split(","))
                if -90 <= lat <= 90 and -180 <= lon <= 180:
                    out["lat"], out["lon"] = lat, lon
            except ValueError:
                pass
        elif bit.upper().startswith("AT:"):
            out["where"] = bit[3:].strip()[:60]
        elif bit.upper().startswith("TO:"):
            out["to"] = bit[3:].strip()[:60]
    return out


# ---- status and check-in from a team member's node
def parse_status(text):
    """"STATUS DEPLOYED Division A" -> {"status": "deployed", "note": "Division A"}; "CHECK IN ..." -> {"checkin": True,
    "note": ...}; anything else None."""
    words = str(text or "").strip().split()
    if not words:
        return None
    first = words[0].upper()
    if first in ("CHECKIN", "CHECK-IN") or (first == "CHECK" and len(words) > 1 and words[1].upper() == "IN"):
        rest = words[1:] if first != "CHECK" else words[2:]
        return {"checkin": True, "note": " ".join(rest)[:80]}
    if first not in ("STATUS", "ST") or len(words) < 2:
        return None
    w = words[1].upper()
    rest = words[2:]
    if w.startswith("AV"):
        status = "available"
    elif w.startswith(("DEP", "ASS", "BUSY")):
        status = "deployed"
    elif w in ("OUT", "OOS") or w.startswith("OUT-"):
        status = "out"
        if rest[:2] and [x.upper() for x in rest[:2]] == ["OF", "SERVICE"]:
            rest = rest[2:]
    else:
        return None
    return {"status": status, "note": " ".join(rest)[:80]}


# ---- ICS-205 rows
ROW_KEYS = ("zone", "ch", "function", "name", "assignment", "rx", "rx_tone", "tx", "tx_tone", "mode", "remarks")
PROTOCOL_NAMES = {"meshtastic": "Meshtastic", "meshcore": "MeshCore", "reticulum": "Reticulum", "meshcom": "MeshCom", "aprs": "APRS",
                  "demo": "Demo radio", "lora-sdr": "LoRa (receive only)"}


def clean_row(r):
    r = r if isinstance(r, dict) else {}
    return {k: " ".join(("" if r.get(k) is None else str(r.get(k))).split())[:120 if k == "remarks" else 40] for k in ROW_KEYS}


def rows_from_radios(radios, channels_of):
    """A row for each channel in use on each of MeshFu's radios: no frequencies (fill them in), mode D (digital)."""
    out = []
    for r in radios:
        if r.get("protocol") in ("sms", "iridium", "meshtastic-mqtt"):
            continue
        kind = PROTOCOL_NAMES.get(r.get("protocol"), r.get("protocol") or "")
        for c in channels_of(r["id"]):
            if c.get("used") is False:
                continue
            name = c.get("name") or c.get("title") or ("Primary" if c.get("index") == 0 else "Channel %s" % c.get("index"))
            out.append(clean_row({"zone": r.get("label") or r["id"], "ch": c.get("index"), "name": name, "mode": "D",
                                  "remarks": "%s, %s" % (kind, "private" if c.get("private") else "open")}))
    return out


def _mhz(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def rows_from_handhelds(lst):
    """A handheld radio list (CHIRP's columns) -> ICS-205 rows: receive and transmit frequencies with their tones,
    wide (W) or narrow (N), mode A (analog)."""
    out = []
    for r in lst.get("rows") or []:
        rx = _mhz(r.get("Frequency"))
        if rx is None:
            continue
        duplex, off = r.get("Duplex") or "", _mhz(r.get("Offset")) or 0.0
        tx = {"+": rx + off, "-": rx - off, "split": off, "off": None}.get(duplex, rx)
        tone, rt, ct, dc = r.get("Tone") or "", r.get("rToneFreq") or "", r.get("cToneFreq") or "", r.get("DtcsCode") or ""
        tx_tone = rt if tone == "Tone" else ct if tone == "TSQL" else ("D%sN" % dc) if tone == "DTCS" else ""
        rx_tone = ct if tone == "TSQL" else ("D%sN" % dc) if tone == "DTCS" else ""
        width = "N" if (r.get("Mode") or "") in ("NFM", "NAM") else "W"
        remarks = "Receive only" if tx is None else ""
        if tone not in ("", "Tone", "TSQL", "DTCS"):
            remarks = (remarks + "; " if remarks else "") + "Tones: see the handheld list (%s)" % tone
        out.append(clean_row({"zone": lst.get("name") or "", "ch": r.get("Location"), "name": r.get("Name") or "", "mode": "A",
                              "rx": "%.4f %s" % (rx, width), "rx_tone": rx_tone, "tx": "" if tx is None else "%.4f %s" % (tx, width),
                              "tx_tone": tx_tone, "remarks": "; ".join(x for x in (remarks, r.get("Comment") or "") if x)[:120]}))
    return out


# ---- the forms as sheets, for another plugin to make a file of (offered as the service teams.form)
# A sheet is FEMA's form in plain values: {"kind", "title", "name", "landscape", "footer", "zone", "parts"}. A part is
# a box, {"label", "value", "lines"} (lines: the room an empty box keeps), or a table, {"label", "columns": [[heading,
# relative width], ...], "rows": [[cell, ...], ...]}. Box numbers and headings are FEMA's, in English as FEMA prints
# them (the same as the page prints: page-src/print.ts).
SHEET_LOG_MOST = 1500                                 # the newest lines of a long activity log


def zone_name(tz):
    """Minutes east of UTC -> "UTC", "UTC-05:00", "UTC+05:30"."""
    tz = int(tz or 0)
    return "UTC" if not tz else "UTC%s%02d:%02d" % ("+" if tz > 0 else "-", abs(tz) // 60, abs(tz) % 60)


def _when(t, tz):
    """Seconds since 1970 -> (date, time) on a clock tz minutes east of UTC: ("2026-12-11", "0600"); empty when not known."""
    import time
    if not t:
        return "", ""
    g = time.gmtime(float(t) + int(tz or 0) * 60)
    return time.strftime("%Y-%m-%d", g), time.strftime("%H%M", g)


def _period(text):
    """An operational period as typed in a date and time box ("2026-12-11T06:00") -> (date, time)."""
    m = re.match(r"^(\d{4}-\d{2}-\d{2})(?:T(\d{2}):(\d{2}))?", str(text or ""))
    return (m.group(1), (m.group(2) + m.group(3)) if m.group(2) else "") if m else (str(text or ""), "")


def _period_box(n, incident):
    df, tf = _period(incident.get("period_from"))
    dt, tt = _period(incident.get("period_to"))
    return {"label": "%d. Operational Period:" % n, "value": "Date From: %s   Date To: %s\nTime From: %s   Time To: %s" % (df, dt, tf, tt)}


def sheet_205(incident, now, tz=0):
    """ICS 205, the incident's radio plan."""
    p = incident.get("plan") or {}
    rows = [[str(r.get(k) if r.get(k) is not None else "") for k in ROW_KEYS] for r in (p.get("rows") or [])[:80] if isinstance(r, dict)]
    by = "Name: %s%s      Signature: ____________________" % (p.get("prepared_by") or "", (" (%s)" % p["prepared_position"]) if p.get("prepared_position") else "")
    return {"kind": "ICS 205", "title": "INCIDENT RADIO COMMUNICATIONS PLAN (ICS 205)", "name": "ICS 205 %s" % (incident.get("name") or ""), "landscape": True,
            "footer": "ICS 205", "zone": zone_name(tz), "parts": [
                {"label": "1. Incident Name:", "value": incident.get("name") or ""},
                {"label": "2. Date/Time Prepared:", "value": "Date: %s   Time: %s" % _when(now, tz)},
                _period_box(3, incident),
                {"label": "4. Basic Radio Channel Use:", "columns": [["Zone Grp.", 9], ["Ch #", 5], ["Function", 9], ["Channel Name/Trunked Radio System Talkgroup", 16], ["Assignment", 10],
                                                                    ["RX Freq N or W", 9], ["RX Tone/NAC", 7], ["TX Freq N or W", 9], ["TX Tone/NAC", 7], ["Mode (A, D, or M)", 6], ["Remarks", 13]],
                 "rows": rows},
                {"label": "5. Special Instructions:", "value": str(p.get("special") or ""), "lines": 4},
                {"label": "6. Prepared by (Communications Unit Leader):", "value": by}]}


def sheet_213(form, incident_name, tz=0):
    """ICS 213, one general message (a row of the forms table) with its reply."""
    import json
    try:
        a = json.loads(form.get("approved") or "{}") if isinstance(form.get("approved"), str) else (form.get("approved") or {})
    except ValueError:
        a = {}
    date, clock = _when(form.get("sent") or form.get("t"), tz)
    replied = "%s %s" % _when(form.get("reply_t"), tz) if form.get("reply_t") else ""
    how = ", received over the mesh" if form.get("dir") == "in" else ", sent over the mesh" if form.get("sent") else ""
    number = form.get("number") or 0
    words = " ".join(str(form.get("subject") or "").split())[:40]
    return {"kind": "ICS 213", "title": "GENERAL MESSAGE (ICS 213)", "name": ("ICS 213 #%d %s" % (number, words)).strip(), "landscape": False,
            "footer": "ICS 213 #%d%s" % (number, how), "zone": zone_name(tz), "parts": [
                {"label": "1. Incident Name (Optional):", "value": incident_name or ""},
                {"label": "2. To (Name and Position):", "value": form.get("to_") or ""},
                {"label": "3. From (Name and Position):", "value": form.get("from_") or form.get("node_name") or ""},
                {"label": "4. Subject:", "value": form.get("subject") or ""},
                {"label": "5. Date:", "value": date},
                {"label": "6. Time:", "value": clock},
                {"label": "7. Message:", "value": str(form.get("message") or ""), "lines": 10},
                {"label": "8. Approved by:", "value": "Name: %s      Signature: ____________________      Position/Title: %s" % (a.get("name") or "", a.get("position") or "")},
                {"label": "9. Reply:", "value": str(form.get("reply") or ""), "lines": 5},
                {"label": "10. Replied by:", "value": "Name: %s      Position/Title: ______________      Signature: ______________      Date/Time: %s" % (form.get("reply_by") or "", replied)}]}


def sheet_214(incident, log, tz=0):
    """ICS 214, the incident's activity log (its newest SHEET_LOG_MOST lines)."""
    h = incident.get("header") or {}
    res = [[str(r.get(k) or "") for k in ("name", "position", "agency")] for r in (h.get("resources") or [])[:40] if isinstance(r, dict)]
    lines = [["%s %s" % _when(e.get("t"), tz), "%s%s" % (e.get("text") or "", (" (%s)" % e["who"]) if e.get("who") else "")] for e in list(log)[-SHEET_LOG_MOST:]]
    return {"kind": "ICS 214", "title": "ACTIVITY LOG (ICS 214)", "name": "ICS 214 %s" % (incident.get("name") or ""), "landscape": False,
            "footer": "ICS 214", "zone": zone_name(tz), "parts": [
                {"label": "1. Incident Name:", "value": incident.get("name") or ""},
                _period_box(2, incident),
                {"label": "3. Name:", "value": h.get("name") or ""},
                {"label": "4. ICS Position:", "value": h.get("position") or ""},
                {"label": "5. Home Agency (and Unit):", "value": h.get("agency") or ""},
                {"label": "6. Resources Assigned:", "columns": [["Name", 34], ["ICS Position", 33], ["Home Agency (and Unit)", 33]], "rows": res},
                {"label": "7. Activity Log:", "columns": [["Date/Time", 22], ["Notable Activities", 78]], "rows": lines},
                {"label": "8. Prepared by:", "value": "Name: %s      Position/Title: %s      Signature: ____________________" % (h.get("prepared_by") or "", h.get("prepared_position") or "")}]}
