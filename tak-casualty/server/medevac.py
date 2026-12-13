"""The casualty report of TAK apps (ATAK's "MedEvac" tool: the 9-line MEDEVAC or CASEVAC request, with ZMIST lines for
each patient): reading one that a device sent, and writing the detail of one that MeshFu shows.

It is an ordinary CoT event of the type b-r-f-h-c whose detail holds one <_medevac_> element. Line 1 of the nine is
the event's own point and line 2's call sign is its <contact>; everything else is an attribute of <_medevac_>:

  <event version="2.0" uid="..." type="b-r-f-h-c" how="h-g-i-g-o" time="..." start="..." stale="...">
    <point lat="44.5" lon="-72.5" hae="250" ce="10" le="10"/>            line 1  where to pick up
    <detail>
      <contact callsign="..."/>                                         line 2  the call sign to answer (with freq)
      <remarks>free text</remarks>
      <_medevac_ title="MED.13.0915" casevac="false" freq="0.0"
          urgent="1" urgent_surgical="0" priority="2" routine="0" convenience="0"        line 3  patients by precedence
          equipment_none="true" hoist="true" extraction_equipment="true"                  line 4  special equipment
          ventilator="true" equipment_other="true" equipment_detail="..."
          litter="1" ambulatory="2"                                                       line 5  patients by type
          security="0"                                                                    line 6  0..3 (SECURITY below)
          hlz_marking="2" hlz_other="..."                                                 line 7  0..4 (MARKING below)
          us_military="0" us_civilian="3" nonus_military="0" nonus_civilian="0"          line 8  patients by nationality
          epw="0" child="1"
          terrain_none="true" terrain_slope="true" terrain_slope_dir="N"                  line 9  terrain and obstacles
          terrain_rough="true" terrain_loose="true" terrain_other="true" terrain_other_detail="..."
          medline_remarks="..." obstacles="..." winds_are_from="..." friendlies="..." enemy="..." hlz_remarks="..."
          zone_prot_selection="..." zone_protected_coord="..." zone_prot_marker="..." marked_by="...">
        <zMistsMap>
          <zMist title="ZMIST1" z="zap number" m="mechanism of injury" i="injury sustained" s="symptoms and signs" t="treatment given"/>
        </zMistsMap>
      </_medevac_>
    </detail>
  </event>

Counts are whole numbers written as text; the yes-or-no attributes are written only when true; security and
hlz_marking are the position of the choice in the app's list. A flag or a count that is left out means no or none.

Where these facts come from (public source, read 2026-12-13; nothing here was tried with a real TAK app):
  ATAK-CIV 4.6.0.5, github.com/deptofdefense/AndroidTacticalAssaultKit-CIV, under
  atak/ATAK/app/src/main/java/com/atakmap/android/medline/
    MedicalDetailHandler.java:28      the type: marker.getType().startsWith("b-r-f-h-c")
    MedicalDetailHandler.java:109-268 every attribute of _medevac_ as it is written, and zMistsMap/zMist (213-234)
    MedicalDetailHandler.java:50-85   how a received one is read ("true"/"false" as flags, the rest as text)
    MedLineView.java:1427-1552        saveData(): line 3 A urgent, B priority, C routine; line 4 A none, B hoist,
                                      C extraction equipment, D ventilator, O other; line 5 litter and ambulatory;
                                      line 6 "security" and line 7 "hlz_marking" as the selected position; line 8
                                      A us_military, B us_civilian, C nonus_military, D nonus_civilian, E epw, F child;
                                      line 9 N none, S slope (with its direction), R rough, L loose, O other; the
                                      free text as the marker's remarks; line 2's call sign as the marker's callsign
  atak/ATAK/app/src/main/res/values/arrays.xml:280-293   the choices of "security" and "hlz_marking", in order
  atak/ATAK/app/src/main/res/values/strings.xml:1117-1169  their words, line 8's words, and the five ZMIST lines
  ATAK-CIV 5.5.1.10, github.com/TAK-Product-Center/atak-civ, the same folder:
    MedicalDetailHandler.java:37-38, 134-145 and MedLineView.java:1476-1481   two more precedences in line 3:
                                      A urgent, B urgent_surgical, C priority, D routine, E convenience
A deletion is the stream's usual t-x-d-d event naming the report's uid in <link uid="..."> (MeshFu's notes on the
TAK stream, section 6; ATAK 4.6 itself was not seen to announce a local delete, so a report may also just go stale).
"""
import xml.etree.ElementTree as ET
from xml.sax.saxutils import quoteattr

TYPE, DELETE = "b-r-f-h-c", "t-x-d-d"
MAX_EVENT = 65536                                  # a TAK app's own limit for one event
PRECEDENCES = ("urgent", "urgent_surgical", "priority", "routine", "convenience")          # line 3, most pressing first
NATIONALITIES = ("us_military", "us_civilian", "nonus_military", "nonus_civilian", "epw", "child")     # line 8
EQUIPMENT = ("equipment_none", "hoist", "extraction_equipment", "ventilator", "equipment_other")       # line 4
TERRAIN = ("terrain_none", "terrain_slope", "terrain_rough", "terrain_loose", "terrain_other")         # line 9
SECURITY = 4                                       # line 6: 0 no enemy troops in area, 1 possible enemy troops in area,
#                                                    2 enemy troops, approach with caution, 3 enemy troops, armed escort required
MARKING = 5                                        # line 7: 0 panels, 1 pyrotechnic signal, 2 smoke, 3 none, 4 other
LANDING = ("obstacles", "winds_are_from", "friendlies", "enemy", "hlz_remarks", "zone_prot_selection", "zone_protected_coord", "zone_prot_marker", "marked_by")
ZMIST = ("z", "m", "i", "s", "t")                  # zap number, mechanism of injury, injury sustained, symptoms and signs, treatment given
MOST_COUNT, MOST_ZMIST, TEXT, LONG = 999, 20, 200, 1000

# A START triage color for each MEDEVAC precedence, used when a casualty goes onto MeshFu's patient list and the other
# way round. The two scales are not the same thing (one says how soon to evacuate, the other how soon to treat), so
# this is the usual reading, not an equivalence: the page says so, and a person can change the color there.
#   urgent, urgent surgical -> red (immediate); priority -> yellow (delayed); routine, convenience -> green (minor)
# Black (deceased or expectant) has no precedence: a device's report never makes a black tag, and a black tag goes
# out with no patient counted in line 3.
TRIAGE = {"urgent": "red", "urgent_surgical": "red", "priority": "yellow", "routine": "green", "convenience": "green"}
FROM_TRIAGE = {"red": "urgent", "yellow": "priority", "green": "routine"}


def clean(text, most=TEXT):
    """Text as it is kept and as it can stand in a TAK event: without the characters XML does not allow, cut to a length."""
    text = "".join(ch for ch in str(text or "") if ch in "\t\n\r" or (ord(ch) >= 32 and not 0x7F <= ord(ch) <= 0x9F and not 0xD800 <= ord(ch) <= 0xDFFF and ord(ch) not in (0xFFFE, 0xFFFF)))
    return text.strip()[:most]


def one_line(text, most=TEXT):
    return " ".join(clean(text, most * 4).split())[:most]


def _count(value):
    """A count written as text -> a whole number from 0 to MOST_COUNT (anything else is none)."""
    try:
        n = int(str(value or "").strip())
    except ValueError:
        return 0
    return max(0, min(MOST_COUNT, n))


def _choice(value, size):
    """The position of a choice in a list of that size, or None when it is not one."""
    try:
        n = int(str(value if value is not None else "").strip())
    except ValueError:
        return None
    return n if 0 <= n < size else None


def _parse(xml):
    """One event as an element, or None: too long, not XML, or with a document type (never read)."""
    if isinstance(xml, str):
        xml = xml.encode("utf-8", "replace")
    if not xml or len(xml) > MAX_EVENT or b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
        return None
    try:
        ev = ET.fromstring(xml)
    except ET.ParseError:
        return None
    return ev if ev.tag == "event" else None


def _stamp(text):
    """A CoT time ("2026-12-13T09:15:00.000Z") -> seconds since 1970, or None."""
    import calendar, time
    try:
        return calendar.timegm(time.strptime(str(text).split(".")[0].rstrip("Z"), "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, AttributeError):
        return None


def is_report(kind):
    """Whether a CoT type is a casualty report (ATAK reads every type that starts with b-r-f-h-c as one)."""
    kind = str(kind or "")
    return kind == TYPE or kind.startswith(TYPE + "-")


def read_report(xml):
    """A casualty report from a TAK device, in plain values, or None when the event is not one or cannot be read:
    {"uid", "lat", "lon", "alt", "stale", "fields"}. lat and lon are None when the event names no real place. fields:
    title, callsign, casevac, freq, urgency {precedence: count}, equipment [..], equipment_detail, litter, ambulatory,
    security, marking, marking_other, nationality {kind: count}, terrain [..], slope_dir, terrain_detail, remarks,
    medline_remarks, landing {..}, zmist [{title, z, m, i, s, t}]. Everything is bounded: counts to 999, texts to 200
    characters (remarks 1000), 20 ZMIST entries."""
    ev = _parse(xml)
    if ev is None or not is_report(ev.get("type")):
        return None
    uid = clean(ev.get("uid"), 200)
    if not uid:
        return None
    lat = lon = alt = None
    pt = ev.find("point")
    try:
        la, lo = float(pt.get("lat")), float(pt.get("lon"))
        if -90 <= la <= 90 and -180 <= lo <= 180 and not (la == 0 and lo == 0):
            lat, lon = la, lo
            hae = float(pt.get("hae"))
            alt = hae if abs(hae) < 100000 else None
    except (TypeError, ValueError, AttributeError):
        pass
    med, contact, remarks = ev.find("detail/_medevac_"), ev.find("detail/contact"), ev.find("detail/remarks")
    a = (lambda k: med.get(k)) if med is not None else (lambda k: None)
    flag = lambda k: str(a(k) or "").strip().lower() == "true"
    fields = {
        "title": one_line(a("title"), 80), "callsign": one_line(contact.get("callsign") if contact is not None else "", 60),
        "casevac": flag("casevac"), "freq": one_line(a("freq"), 40),
        "urgency": {k: _count(a(k)) for k in PRECEDENCES},
        "equipment": [k for k in EQUIPMENT if flag(k)], "equipment_detail": one_line(a("equipment_detail")),
        "litter": _count(a("litter")), "ambulatory": _count(a("ambulatory")),
        "security": _choice(a("security"), SECURITY), "marking": _choice(a("hlz_marking"), MARKING), "marking_other": one_line(a("hlz_other")),
        "nationality": {k: _count(a(k)) for k in NATIONALITIES},
        "terrain": [k for k in TERRAIN if flag(k)], "slope_dir": one_line(a("terrain_slope_dir"), 4), "terrain_detail": one_line(a("terrain_other_detail")),
        "remarks": clean(remarks.text if remarks is not None else "", LONG), "medline_remarks": clean(a("medline_remarks"), LONG),
        "landing": {k: one_line(a(k)) for k in LANDING if one_line(a(k))},
        "zmist": []}
    if med is not None:
        for z in med.findall("zMistsMap/zMist")[:MOST_ZMIST]:
            row = {"title": one_line(z.get("title"), 40)}
            row.update({k: one_line(z.get(k)) for k in ZMIST})
            if any(row[k] for k in ZMIST):
                fields["zmist"].append(row)
        fields["zmist"].sort(key=lambda r: (len(r["title"]), r["title"]))        # ZMIST2 before ZMIST10
    return {"uid": uid, "lat": lat, "lon": lon, "alt": alt, "stale": _stamp(ev.get("stale")), "fields": fields}


def read_delete(xml):
    """The uid a deletion (t-x-d-d) names, or ""."""
    ev = _parse(xml)
    if ev is None or ev.get("type") != DELETE:
        return ""
    link = ev.find("detail/link")
    return clean(link.get("uid") if link is not None else "", 200)


def patients(fields):
    """How many patients a report counts: line 3's sum (0 when no precedence was given)."""
    return sum((fields.get("urgency") or {}).get(k, 0) for k in PRECEDENCES)


def triage(fields, most=None):
    """A report's patients, one for each counted in line 3, most pressing first: [(START color, precedence)]."""
    out = []
    for k in PRECEDENCES:
        out += [(TRIAGE[k], k)] * (fields.get("urgency") or {}).get(k, 0)
    return out if most is None else out[:most]


def detail(title, color, remarks=""):
    """The <_medevac_> element for one patient of MeshFu's list shown as a casualty report: its title, one patient in
    the precedence its triage color reads as (none for black), and the words. Only what MeshFu knows is written: no
    equipment, no patient type, no nationality, no terrain. Line 6 is written as "no enemy troops in area" and line 7
    as "none", since the app would otherwise show its first choice ("panels") as if someone had said so."""
    attrs = [("title", one_line(title, 80)), ("casevac", "false")]
    if FROM_TRIAGE.get(color):
        attrs.append((FROM_TRIAGE[color], "1"))
    attrs += [("security", "0"), ("hlz_marking", "3")]
    if clean(remarks, LONG):
        attrs.append(("medline_remarks", clean(remarks, LONG)))
    return "<_medevac_ %s/>" % " ".join("%s=%s" % (k, quoteattr(v)) for k, v in attrs)
