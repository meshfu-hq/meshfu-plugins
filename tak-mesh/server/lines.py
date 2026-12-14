"""The lines of "TAK over the mesh" (format MFT1): writing them, reading them back, and packing records into as few
messages as possible. The format is described at the top of __init__.py. Nothing here knows MeshFu or the clock.
"""
import base64, hashlib, math, re

MARK = "MFT1 "                                   # MeshFu, TAK, format version 1
OTHER = re.compile(r"^MFT(\d{1,3}) ")
ID = re.compile(r"^[a-z2-7]{6}$")
ROUNDS = (2, 5, 10, 15, 30)                      # minutes between rounds of positions that a line may name
RECORDS_MOST, RECORD_MOST = 24, 600              # in one message; characters of one record
NAME_MOST, TEXT_MOST = 40, 1000

# TAK's own team colors and roles go as one letter; anything else is written out
TEAMS = {"W": "White", "Y": "Yellow", "O": "Orange", "M": "Magenta", "R": "Red", "N": "Maroon", "P": "Purple", "D": "Dark Blue", "B": "Blue", "C": "Cyan",
         "T": "Teal", "G": "Green", "K": "Dark Green", "U": "Brown"}
ROLES = {"M": "Team Member", "L": "Team Lead", "H": "HQ", "S": "Sniper", "D": "Medic", "F": "Forward Observer", "R": "RTO", "K": "K9"}
_TEAM_CODE = {v.lower(): k for k, v in TEAMS.items()}
_ROLE_CODE = {v.lower(): k for k, v in ROLES.items()}
_ESCAPED = re.compile(r"%([0-9A-Fa-f]{2})")
_NUMBER = re.compile(r"^-?\d{1,6}(\.\d{1,7})?$")


def short_id(uid):
    """Six letters and digits that stand for one device, made from its uid: the same on every server and after every
    restart, and never the uid itself."""
    return base64.b32encode(hashlib.sha256(str(uid).encode("utf-8")).digest()[:5]).decode("ascii").lower()[:6]


def esc(text, also=""):
    """Printable ASCII only: "%", ";", the characters in `also`, the three that APRS-style networks do not carry
    ("|", "~", "{") and every byte outside printable ASCII are written as %XX (of the text's UTF-8)."""
    out = []
    for ch in str(text):
        if " " <= ch <= "}" and ch not in "%;|{" and ch not in also:
            out.append(ch)
        else:
            out.append("".join("%%%02X" % b for b in ch.encode("utf-8")))
    return "".join(out)


def unesc(text):
    """The text back, with anything that is not a character to show (a line break, a control code) made a space."""
    raw = bytearray()
    pos = 0
    for m in _ESCAPED.finditer(text):
        raw += text[pos:m.start()].encode("utf-8")
        raw.append(int(m.group(1), 16))
        pos = m.end()
    raw += text[pos:].encode("utf-8")
    out = raw.decode("utf-8", "replace")
    return "".join(c if c >= " " and c != "\x7f" else " " for c in out)


def _words(text, most):
    return " ".join(str(text or "").split())[:most]


def number(v, lo, hi):
    """A number within its bounds, or None (also for what is no number at all)."""
    try:
        v = float(v) if not isinstance(v, bool) else None
    except (TypeError, ValueError):
        return None
    return v if v is not None and math.isfinite(v) and lo <= v <= hi else None


_number = number


def _coded(value, codes):
    """A team or a role as it goes on the line: its letter, or the name written out (never one character long, so
    that it cannot be taken for a letter of the table)."""
    value = _words(value, 30)
    if not value:
        return ""
    if value.lower() in codes:
        return codes[value.lower()]
    out = esc(value, ",")
    return out if len(out) > 1 else "%%%02X" % ord(out)


def _decoded(value, table):
    if len(value) == 1:
        return table.get(value)
    return _words(unesc(value), 30) or None


# ---- writing
def position(sid, d, room):
    """One device's position record, at most `room` characters: "P<id>,<name>,<lat>,<lon>[,a<alt>][,t<team>][,r<role>]
    [,c<course>][,s<speed>][,b<battery>];". When it does not fit, what is known least urgently is left out first
    (battery, speed, course, role, team, altitude), then the name is shortened; None when even that does not fit."""
    lat, lon = _number(d.get("lat"), -90, 90), _number(d.get("lon"), -180, 180)
    if lat is None or lon is None or not ID.match(str(sid)):
        return None
    name = _words(d.get("callsign") or d.get("name"), NAME_MOST)
    extra = []
    alt = _number(d.get("alt"), -1000, 100000)
    if alt is not None:
        extra.append("a%d" % round(alt))
    team, role = _coded(d.get("team"), _TEAM_CODE), _coded(d.get("role"), _ROLE_CODE)
    if team:
        extra.append("t" + team)
    if role and role != "M":                     # a team member is what a device is when nothing else is said
        extra.append("r" + role)
    course = _number(d.get("course"), 0, 360)
    if course is not None:
        extra.append("c%d" % (round(course) % 360))
    speed = _number(d.get("speed"), 0, 2000)
    if speed is not None:
        extra.append("s" + ("%.1f" % speed).rstrip("0").rstrip("."))
    battery = _number(d.get("battery"), 0, 100)
    if battery is not None:
        extra.append("b%d" % round(battery))
    while True:
        rec = "P%s,%s,%.5f,%.5f%s;" % (sid, esc(name, ","), lat, lon, "".join("," + e for e in extra))
        if len(rec) <= room:
            return rec
        if extra:
            extra.pop()
        elif name:
            name = name[:-1].rstrip()
        else:
            return None


def chat(sid, name, text, room, to=None):
    """A chat record, at most `room` characters: "C<id>,<name>,<words>;" for everyone, "D<id>,<name>,<to id>,<words>;"
    for one device of the other server. Words that do not fit are cut, with "..." at the end. Returns (record, whether
    it was cut), or (None, False) when there is no room even for a few words."""
    if not ID.match(str(sid)) or (to is not None and not ID.match(str(to))):
        return None, False
    name, words = _words(name, NAME_MOST), _words(text, TEXT_MOST)
    if not words:
        return None, False
    cut = False
    while True:
        head = "%s%s,%s,%s" % ("D" if to else "C", sid, esc(name, ","), (to + ",") if to else "")
        left = room - len(head) - 1
        if left >= 12 or left >= len(esc(words)):
            break
        if not name:
            return None, False
        name = name[:max(0, len(name) - 4)].rstrip()     # a very long name gives way to the words
    body = esc(words)
    if len(body) > left:
        cut = True
        while words and len(esc(words.rstrip() + "...")) > left:
            words = words[:-1]
        if not words:
            return None, False
        body = esc(words.rstrip() + "...")
    return head + body + ";", cut


def gone(sid):
    return "G%s;" % sid


def every(minutes):
    """How often the sender's positions go: the receiver keeps a contact for three such rounds and a minute."""
    return "I%d;" % minutes if minutes in ROUNDS else ""


def pack(records, limit, head=""):
    """Records into as few messages of at most `limit` characters as a simple rule finds (the longest first, each into
    the first message that has room): [(text, [index of each record in it])]. Every message starts with the marker
    and `head`. A record too long for a message of its own is left out."""
    room = limit - len(MARK) - len(head)
    bins = []                                    # [characters used, [indexes]]
    for i in sorted(range(len(records)), key=lambda i: (-len(records[i]), i)):
        size = len(records[i])
        if size > room or not records[i].isascii():
            continue
        for b in bins:
            if b[0] + size <= room:
                b[0] += size
                b[1].append(i)
                break
        else:
            bins.append([size, [i]])
    return [(MARK + head + "".join(records[i] for i in sorted(b[1])), sorted(b[1])) for b in bins]


# ---- reading
def other_version(text):
    """The format number of a line written by another version of this plugin, or None."""
    m = OTHER.match(str(text or ""))
    return int(m.group(1)) if m and not str(text).startswith(MARK) else None


def parse(text):
    """The records of one received line: a list of {"k": "P" | "C" | "D" | "G" | "I", ...}, or None when the line is
    not one of ours. Every record ends with ";": what follows the last one (a call sign a station adds, the rest of a
    line that was cut on the way) is not read. A record that cannot be read is left out; the others still count."""
    text = str(text or "")
    if not text.startswith(MARK):
        return None
    out = []
    for raw in text[len(MARK):].split(";")[:-1][:RECORDS_MOST]:
        rec = _record(raw) if 0 < len(raw) <= RECORD_MOST and raw.isascii() else None
        if rec:
            out.append(rec)
    return out


def _record(raw):
    kind, rest = raw[0], raw[1:]
    if kind == "I":
        return {"k": "I", "minutes": int(rest)} if rest.isdigit() and len(rest) <= 2 and int(rest) in ROUNDS else None
    if kind == "G":
        return {"k": "G", "id": rest} if ID.match(rest) else None
    if kind == "C":
        p = rest.split(",", 2)
        if len(p) != 3 or not ID.match(p[0]):
            return None
        words = _words(unesc(p[2]), TEXT_MOST)
        return {"k": "C", "id": p[0], "name": _words(unesc(p[1]), NAME_MOST), "text": words} if words else None
    if kind == "D":
        p = rest.split(",", 3)
        if len(p) != 4 or not ID.match(p[0]) or not ID.match(p[2]):
            return None
        words = _words(unesc(p[3]), TEXT_MOST)
        return {"k": "D", "id": p[0], "name": _words(unesc(p[1]), NAME_MOST), "to": p[2], "text": words} if words else None
    if kind == "P":
        p = rest.split(",")
        if len(p) < 4 or not ID.match(p[0]) or not _NUMBER.match(p[2]) or not _NUMBER.match(p[3]):
            return None
        lat, lon = _number(p[2], -90, 90), _number(p[3], -180, 180)
        if lat is None or lon is None:
            return None
        rec = {"k": "P", "id": p[0], "name": _words(unesc(p[1]), NAME_MOST), "lat": lat, "lon": lon,
               "alt": None, "team": None, "role": None, "course": None, "speed": None, "battery": None}
        for f in p[4:16]:
            tag, value = f[:1], f[1:]
            if not value:
                continue
            if tag in "tr":
                key, table = ("team", TEAMS) if tag == "t" else ("role", ROLES)
                rec[key] = _decoded(value, table) or rec[key]      # a letter that is not in the table says nothing
            elif tag in "acsb" and _NUMBER.match(value):
                key, lo, hi = {"a": ("alt", -1000, 100000), "c": ("course", 0, 360), "s": ("speed", 0, 2000), "b": ("battery", 0, 100)}[tag]
                number = _number(value, lo, hi)
                if number is not None:           # a value that cannot be is as good as none
                    rec[key] = number
        return rec
    return None                                  # a kind of record this version does not know


def plain_chat(name, text, room):
    """A chat line to everyone, as ordinary text: "Name: words", ASCII only, at most `room` characters, so that it reads on
    the channel as a person would write it. Words that do not fit are cut, with "..." at the end. Returns (text, cut), or
    (None, False) when nothing is left to say."""
    name = "".join(c for c in str(name or "") if 32 <= ord(c) < 127).strip()[:NAME_MOST].strip()
    words = "".join(c for c in str(text or "") if 32 <= ord(c) < 127).strip()
    if not words:
        return None, False
    head = (name + ": ") if name else ""
    if len(head) + len(words) <= room:
        return head + words, False
    if room - len(head) < 12:
        if not name:
            return None, False
        return plain_chat("", text, room)
    keep = words[: room - len(head) - 3].rstrip()
    return head + keep + "...", True
