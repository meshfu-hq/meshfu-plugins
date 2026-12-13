"""Casualty and ICS to TAK: a casualty report from a TAK device becomes an entry here (its update, its removal), and a
patient on Teams' list only through the service Teams offers and only when enabled; nothing a device says changes a
patient a person entered; Teams' patients go out as markers without names unless an administrator enables them; an
ICS form is shared as a file and taken back; and while a part is disabled nothing is read, shown or sent.

The TAK devices here are stand-ins: plain connections on this machine that send and read the events a TAK app does,
and ask the server's file door what a TAK app asks. The casualty report they send is built from the format written
down in server/medevac.py (from ATAK's public source). No real TAK app, no radio and no internet."""
import importlib.util, io, json, os, re, socket, sys, time, urllib.request, zipfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import quoteattr

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
H = {"Authorization": "Bearer tok"}
PID = "tak-casualty"
MINE = "meshfu-%s-" % PID


def _load():
    """The plugin's server package under a name of its own (as MeshFu loads it: its modules import each other)."""
    name = "mfp_tak_casualty_under_test"
    if name not in sys.modules:
        init = os.path.join(HERE, "server", "__init__.py")
        spec = importlib.util.spec_from_file_location(name, init, submodule_search_locations=[os.path.dirname(init)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


M = _load()
MV, SH = M.MV, M.SH


# ---- stand-in TAK devices (as in MeshFu's own tests of its TAK server)
def sa(uid, callsign, lat=44.4, lon=-72.4):
    """A device's own position report, as ATAK sends it."""
    return ('<?xml version="1.0" encoding="UTF-8"?><event version="2.0" uid="%s" type="a-f-G-U-C" how="m-g" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2099-01-01T00:00:00Z">'
            '<point lat="%s" lon="%s" hae="400" ce="5" le="5"/><detail><takv os="34" version="5.2.0.6 (abc).1719" device="GOOGLE PIXEL 8" platform="ATAK-CIV"/>'
            '<contact endpoint="*:-1:stcp" callsign="%s"/><uid Droid="%s"/><__group role="Team Member" name="Cyan"/><status battery="87"/><track course="12.5" speed="1.2"/></detail></event>'
            % (uid, lat, lon, callsign, callsign)).encode()


def report(uid, title="MED.13.0915", lat=44.5, lon=-72.5, callsign="Dustoff 1", remarks="", zmist=(), kind="b-r-f-h-c", stale="2099-01-01T00:00:00Z", extra="", **attrs):
    """A casualty report as ATAK writes it (MedicalDetailHandler: the marker's own contact, remarks and link, the time
    stamp ATAK adds as _flow-tags_, and _medevac_ with the attributes given and one zMist for each of zmist)."""
    med = " ".join("%s=%s" % (k, quoteattr(str(v))) for k, v in dict({"title": title, "casevac": "false"}, **attrs).items())
    zm = "".join("<zMist title=%s z=%s m=%s i=%s s=%s t=%s/>" % tuple(quoteattr(x) for x in z) for z in zmist)
    return ('<?xml version="1.0" encoding="UTF-8"?><event version="2.0" uid="%s" type="%s" how="h-g-i-g-o" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="%s">'
            '<point lat="%s" lon="%s" hae="250" ce="10" le="10"/><detail><contact callsign=%s/><link uid="ANDROID-a" type="a-f-G-U-C" parent_callsign="Alpha" relation="p-p"/><archive/>'
            '<remarks>%s</remarks><_flow-tags_ AndroidMedicalLine="2026-01-01T00:00:00Z"/><_medevac_ %s><zMistsMap>%s</zMistsMap></_medevac_>%s</detail></event>'
            % (uid, kind, stale, lat, lon, quoteattr(callsign), remarks, med, zm, extra)).encode()


def delete(uid):
    """A deletion, as the TAK stream writes one."""
    return ('<event version="2.0" uid="del-%s" type="t-x-d-d" how="m-g" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2099-01-01T00:00:00Z">'
            '<point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/><detail><link uid="%s" relation="none" type="none"/><__forcedelete/></detail></event>' % (uid, uid)).encode()


class Device:
    def __init__(self, port, uid=None, callsign=None):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.buf = b""
        if uid:
            self.send(sa(uid, callsign))
            time.sleep(0.4)
            self.read(0.2)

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
        out, self.buf = [x + b"</event>" for x in self.buf.split(b"</event>")[:-1]], b""
        return out

    def close(self):
        self.s.close()


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()       # asked of the system
    return port


# ---- MeshFu with the plugin enabled
PATIENTS = ("patients:read", "patients:write")


def start(path, teams=True, tak_port=None, files_port=None, optional=PATIENTS):
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    try:
        if tak_port:
            c.put("/api/plugins/takdevices", json={"enabled": True}, headers=H)
            files = {"on": True, "plain_port": files_port} if files_port else {"on": False}
            assert "Listening" in c.put("/api/tak", json={"files": files, "serve": {"on": True, "port": tak_port}}, headers=H).json()["note"]["serve"]
        if teams:
            assert c.put("/api/plugins/v2/teams", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
            c.tm = c.app.state.phost.ctxs["teams"].teams
        assert c.put("/api/plugins/v2/" + PID, json={"enabled": True, "optional": list(optional)}, headers=H).json()["enabled"]
        c.cas = c.app.state.phost.ctxs[PID].casualty
        c.used = []                                  # every service of another plugin this one calls
        real = c.cas.ctx.use
        c.cas.ctx.use = lambda service, **a: (c.used.append(service), real(service, **a))[1]
        c.loop = c.app.state.phost.providers["loop"]
        assert c.cas._task is not None                # MeshFu started the plugin's timer when it was enabled
        c.loop.call_soon_threadsafe(halt, c.cas)      # the tests look themselves (cas.refresh), or start the timer again with a short tick
        time.sleep(0.1)
    except Exception:
        c.__exit__(None, None, None)
        raise
    return c


def halt(cas):
    cas.running = False
    if cas._task:
        cas._task.cancel()
        cas._task = None


@pytest.fixture
def server(tmp_path):
    port, files = free_port(), free_port()
    c = start(tmp_path, tak_port=port, files_port=files)
    c.port, c.files_port = port, files
    yield c
    c.put("/api/tak", json={"serve": {"on": False}}, headers=H)
    c.__exit__(None, None, None)


def wait(cond, seconds=8):
    end = time.time() + seconds
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


def put(c, **body):
    r = c.put("/api/tak-casualty", json=body, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def view(c):
    return c.get("/api/tak-casualty", headers=H).json()


def reports(c):
    return {r["title"]: r for r in view(c)["reports"]}


def things(c):
    """What the plugin shows to TAK devices now, as MeshFu keeps it: {its id: the event, parsed}."""
    out = {}
    for xml in c.app.state.tak.things.current():
        ev = ET.fromstring(xml)
        if ev.get("uid").startswith(MINE):
            out[ev.get("uid")[len(MINE):]] = ev
    return out


def name_of(ev):
    return ev.find("detail/contact").get("callsign")


def words_of(ev):
    return ev.find("detail/remarks").text or ""


def incident(c, name="River flood"):
    return c.post("/api/teams/incidents", json={"name": name}, headers=H).json()


def patient(c, **body):
    r = c.post("/api/teams/patients", json=body, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------------------- the report, read and written
def test_reading_a_casualty_report():
    xml = report("med-1", "MED.13.0915", 44.51234, -72.54321, "Dustoff 1", "two by the bridge &amp; one in the car", freq="155.340",
                 urgent=1, priority=2, routine=0, hoist="true", ventilator="true", equipment_other="true", equipment_detail="long board", litter=1, ambulatory=2, security=1,
                 hlz_marking=4, hlz_other="headlights", us_civilian=2, child=1, terrain_slope="true", terrain_slope_dir="N", terrain_other="true", terrain_other_detail="power lines",
                 medline_remarks="approach from the north", winds_are_from="NW", obstacles="wires", zone_prot_selection="1",
                 zmist=[("ZMIST2", "B7", "Blunt Trauma", "Leg fracture", "Alert", "Splint"), ("ZMIST1", "A3", "Fall", "Head injury", "Unconscious", "Airway"), ("ZMIST3", "", "", "", "", "")])
    r = MV.read_report(xml)
    f = r["fields"]
    assert (r["uid"], r["lat"], r["lon"], r["alt"]) == ("med-1", 44.51234, -72.54321, 250.0) and r["stale"] == 4070908800
    assert (f["title"], f["callsign"], f["casevac"], f["freq"]) == ("MED.13.0915", "Dustoff 1", False, "155.340")
    assert f["urgency"] == {"urgent": 1, "urgent_surgical": 0, "priority": 2, "routine": 0, "convenience": 0} and MV.patients(f) == 3
    assert f["equipment"] == ["hoist", "ventilator", "equipment_other"] and f["equipment_detail"] == "long board" and (f["litter"], f["ambulatory"]) == (1, 2)
    assert (f["security"], f["marking"], f["marking_other"]) == (1, 4, "headlights")
    assert f["nationality"] == {"us_military": 0, "us_civilian": 2, "nonus_military": 0, "nonus_civilian": 0, "epw": 0, "child": 1}
    assert f["terrain"] == ["terrain_slope", "terrain_other"] and (f["slope_dir"], f["terrain_detail"]) == ("N", "power lines")
    assert f["remarks"] == "two by the bridge & one in the car" and f["medline_remarks"] == "approach from the north"
    assert f["landing"] == {"obstacles": "wires", "winds_are_from": "NW", "zone_prot_selection": "1"}
    assert f["zmist"] == [{"title": "ZMIST1", "z": "A3", "m": "Fall", "i": "Head injury", "s": "Unconscious", "t": "Airway"},
                          {"title": "ZMIST2", "z": "B7", "m": "Blunt Trauma", "i": "Leg fracture", "s": "Alert", "t": "Splint"}]             # in order; an empty one is left out
    # the patients it counts, most pressing first, with the START color each precedence reads as
    assert MV.triage(f) == [("red", "urgent"), ("yellow", "priority"), ("yellow", "priority")] and MV.triage(f, 2) == [("red", "urgent"), ("yellow", "priority")]
    five = MV.read_report(report("med-5", urgent=1, urgent_surgical=1, priority=1, routine=1, convenience=1))["fields"]      # ATAK 5.5 counts five precedences
    assert [c for c, _ in MV.triage(five)] == ["red", "red", "yellow", "green", "green"] and [p for _, p in MV.triage(five)] == list(MV.PRECEDENCES)
    assert MV.triage(MV.read_report(report("med-0"))["fields"]) == [] and "black" not in MV.TRIAGE.values()
    # everything is bounded, and what is not a count, a choice or a flag counts as none
    odd = MV.read_report(report("med-2", "T" * 300, 0, 0, "C" * 300, "r" * 5000, urgent=100000, priority="-3", routine="many", litter="2.5", security=9, hlz_marking="x", hoist="TRUE", ventilator="yes",
                                equipment_detail="d" * 900, zmist=[("ZMIST%d" % i, "z" * 900, "m", "i", "s", "t") for i in range(40)]))
    f = odd["fields"]
    assert (odd["lat"], odd["lon"], odd["alt"]) == (None, None, None)                                     # 0, 0 is no place
    assert len(f["title"]) == 80 and len(f["callsign"]) == 60 and len(f["remarks"]) == 1000 and len(f["equipment_detail"]) == 200
    assert f["urgency"] == {"urgent": 999, "urgent_surgical": 0, "priority": 0, "routine": 0, "convenience": 0} and f["litter"] == 0
    assert (f["security"], f["marking"], f["equipment"]) == (None, None, ["hoist"]) and len(f["zmist"]) == 20 and len(f["zmist"][0]["z"]) == 200
    bare = MV.read_report(b'<event version="2.0" uid="med-3" type="b-r-f-h-c" how="h-e" time="x" start="x" stale="x"><point lat="91" lon="0" hae="0" ce="1" le="1"/><detail/></event>')
    assert bare["fields"]["title"] == "" and bare["lat"] is None and bare["stale"] is None and MV.patients(bare["fields"]) == 0     # a report by its type alone
    assert MV.read_report(report("med-4", kind="b-r-f-h-c-x")) and MV.is_report("b-r-f-h-c") and not MV.is_report("b-r-f-h") and not MV.is_report("b-r-f-h-cx")
    # what is not read at all
    for bad in (b"", b"<event", b"<notevent/>", report("med-6", kind="a-h-G"), report("", urgent=1), b'<!DOCTYPE x [<!ENTITY a "b">]>' + report("med-7"),
                report("med-8", remarks="x" * 70000), report("med-9").replace(b"<_medevac_", b"<_medevac_ <")):
        assert MV.read_report(bad) is None
    assert MV.read_report(report("med-10").decode()) is not None                                          # as text, the way a plugin is given it
    assert MV.read_delete(delete("med-1")) == "med-1" and MV.read_delete(report("med-1")) == "" and MV.read_delete(b"<event") == "" and MV.read_delete(delete("")) == ""


def test_the_detail_of_a_casualty_report_meshfu_writes():
    for color, counted in (("red", "urgent"), ("yellow", "priority"), ("green", "routine"), ("black", None)):
        d = MV.detail('Patient 7 "%s" <x>' % color.upper(), color, "Triage: %s.\nFrom MeshFu." % color.upper())
        el = ET.fromstring(d)
        assert el.tag == "_medevac_" and el.get("title") == 'Patient 7 "%s" <x>' % color.upper() and el.get("casevac") == "false" and el.get("medline_remarks") == "Triage: %s.\nFrom MeshFu." % color.upper()
        assert [k for k in MV.PRECEDENCES if el.get(k)] == ([counted] if counted else []) and (el.get("security"), el.get("hlz_marking")) == ("0", "3")
        assert not [k for k in MV.EQUIPMENT + MV.TERRAIN + MV.NATIONALITIES + ("litter", "ambulatory") if el.get(k) is not None]       # only what MeshFu knows
        # read back as a device's report would be: one patient in that precedence, or none
        back = MV.read_report(report("x").replace(b"<_medevac_ ", b"<x ").replace(b"</_medevac_>", b"</x>").replace(b"</detail>", d.encode() + b"</detail>"))["fields"]
        assert MV.triage(back) == ([(color, counted)] if counted else []) and back["marking"] == 3
    assert MV.clean("a\x00b\x0bc\ud800d￾\n e ") == "abcd\n e" and MV.one_line("two\nlines\there", 9) == "two lines"
    # what a marker says: the color and a number; the tag number, the place and the note only when names are enabled
    p = {"id": 7, "tag": "A1", "color": "red", "where": "Bridge", "note": "adult,\nleg", "changed": 1_800_000_000}
    assert M.marker_words(p, False) == ("Patient 7 RED", "Triage: RED (immediate).\nPatient 7 on MeshFu's patient list.\nLast changed 2027-01-15 08:00 UTC.\nFrom MeshFu.")
    assert M.marker_words(p, True) == ("A1 RED", "Triage: RED (immediate).\nTag number: A1.\nWhere found: Bridge.\nNote: adult, leg\nLast changed 2027-01-15 08:00 UTC.\nFrom MeshFu.")
    assert M.marker_words({"id": 8, "tag": "B2", "color": "black"}, True) == ("B2 BLACK", "Triage: BLACK (deceased or expectant).\nTag number: B2.\nFrom MeshFu.")
    assert M.argb("#dc2626") == -2349530 and M.argb("#111827") == -15656921
    src = "".join(open(os.path.join(HERE, "server", f)).read() for f in ("__init__.py", "medevac.py", "sheet.py"))
    assert "import meshfu" not in src and "meshfu.plugin_host" not in src and "sqlite3" not in src and "plugin-data" not in src      # nothing of MeshFu but ctx; Teams only through its services


# ---------------------------------------------------------------------------------------- a form as a file
SHEET = {"kind": "ICS 213", "title": "GENERAL MESSAGE (ICS 213)", "name": "ICS 213 #1 Water", "landscape": False, "footer": "ICS 213 #1", "zone": "UTC-05:00", "parts": [
    {"label": "1. Incident Name (Optional):", "value": "River flood"},
    {"label": "7. Message:", "value": "Need 20 cases (of water) at staging \\ now.\nZoë says “hi” 你好", "lines": 10},
    {"label": "6. Resources Assigned:", "columns": [["Name", 34], ["ICS Position", 33], ["Home Agency (and Unit)", 33]], "rows": [["Lee", "Runner", ""]]},
    "not a part", {"label": "9. Reply:", "value": None}]}


def pdf_objects(data):
    """A PDF as its cross-reference table says it is laid out: {object number: its text}. Fails when the table is wrong."""
    assert data.startswith(b"%PDF-1.4\n") and data.rstrip().endswith(b"%%EOF")
    at = int(re.search(rb"startxref\n(\d+)\n%%EOF", data).group(1))
    assert data[at:at + 5] == b"xref\n"
    n = int(re.match(rb"xref\n0 (\d+)\n", data[at:]).group(1))
    rows = data[at:].split(b"\n")[2:2 + n]
    assert rows[0] == b"0000000000 65535 f " and all(re.fullmatch(rb"\d{10} 00000 n ", r) for r in rows[1:])
    out = {}
    for i, r in enumerate(rows[1:], 1):
        off = int(r[:10])
        assert data[off:].startswith(b"%d 0 obj\n" % i)                                    # every object is where the table says
        out[i] = data[off:data.index(b"endobj", off)].decode("latin-1")
    assert ("/Size %d /Root 1 0 R" % n) in data[at:].decode()
    for body in out.values():                                                              # every stream is as long as it says
        m = re.search(r"<< /Length (\d+) >>\nstream\n", body)
        if m:
            assert body[m.end() + int(m.group(1)):].startswith("endstream")
    return out


def test_a_form_becomes_a_pdf_in_a_data_package():
    data = SH.pdf(SHEET)
    objs = pdf_objects(data)
    text = "\n".join(objs.values())
    assert "/Count 1" in objs[2] and "/BaseFont /Helvetica " in objs[3] and "/BaseFont /Helvetica-Bold" in objs[4] and "/Title (ICS 213 #1 Water)" in objs[5] and "/MediaBox [0 0 612 792]" in objs[6]
    for words in ("(GENERAL MESSAGE \\(ICS 213\\))", "(1. Incident Name \\(Optional\\):)", "(River flood)", "(Need 20 cases \\(of water\\) at staging \\\\ now.)", "(Zo\\353 says \\223hi\\224 ??)",
                  "(Lee)", "(Home Agency \\(and Unit\\))", "(9. Reply:)", "(ICS 213 #1)", "(Times are UTC-05:00. From MeshFu.)", "(Page 1 of 1)"):
        assert words in text, words
    assert data == SH.pdf(SHEET) and data.isascii() is False and b"\n%\xe2\xe3\xcf\xd3\n" in data[:20]           # the same sheet, the same bytes
    # a long message and a long table go on over the next pages; the table's headings again on each
    long = dict(SHEET, landscape=True, parts=[{"label": "7. Message:", "value": "word " * 3000}, {"label": "7. Activity Log:", "columns": [["Date/Time", 22], ["Notable Activities", 78]],
                                                                                              "rows": [["2026-12-13 09%02d" % (i % 60), "Line %d of the log" % i] for i in range(300)]},
                                         {"label": "4. Empty:", "columns": [], "rows": [["x"]]}])
    objs = pdf_objects(SH.pdf(long))
    pages = int(re.search(r"/Count (\d+)", objs[2]).group(1))
    text = "\n".join(objs.values())
    assert pages > 6 and "/MediaBox [0 0 792 612]" in objs[6] and text.count("(7. Message: \\(continued\\))") >= 2 and text.count("(Notable Activities)") >= 3
    assert "(Line 0 of the log)" in text and "(Line 299 of the log)" in text and "(Page %d of %d)" % (pages, pages) in text
    # text is wrapped to the width it has, also a word with no space in it
    assert SH.wrap("one two three", 10, 40) == ["one two", "three"] and SH.wrap("a\n\nb", 10, 100) == ["a", "", "b"] and SH.wrap("", 10, 100) == [""]
    assert all(SH.width(x, 10) <= 60 for x in SH.wrap("W" * 80 + " é" * 30, 10, 60)) and "".join(SH.wrap("W" * 80, 10, 60)) == "W" * 80
    assert SH.width("Hello", 10) == pytest.approx(22.78) and SH.width("é", 10) > SH.width("e", 10) and SH.width("Hello", 10, True) > SH.width("Hello", 10)
    # what is not a form, and one that would never end
    for bad in (None, [], "x"):
        with pytest.raises(ValueError):
            SH.pdf(bad)
    with pytest.raises(ValueError):
        SH.pdf({"title": "x", "parts": [{"label": "L", "columns": [["A", 1]], "rows": [["x\n" * 600]] * 2000}]})
    assert pdf_objects(SH.pdf({}))[2].count("/Count 1") == 1
    # the data package: a zip with the manifest TAK apps expect, the same bytes for the same form
    assert [SH.file_name(n) for n in ("ICS 213 #1 Water", "ICS 205 a/b:c*?", "  ../../etc  ", "", "Zoë 你好")] == ["ICS 213 #1 Water", "ICS 205 a_b_c", "etc", "form", "Zo"]
    pack = SH.package("ICS 213 #1 Water", {"ICS 213 #1 Water.pdf": data})
    z = zipfile.ZipFile(io.BytesIO(pack))
    assert z.namelist() == ["MANIFEST/manifest.xml", "ICS 213 #1 Water.pdf"] and z.read("ICS 213 #1 Water.pdf") == data and z.testzip() is None
    man = ET.fromstring(z.read("MANIFEST/manifest.xml"))
    assert man.tag == "MissionPackageManifest" and man.get("version") == "2" and man.find("Contents/Content").get("zipEntry") == "ICS 213 #1 Water.pdf"
    assert {p.get("name"): p.get("value") for p in man.findall("Configuration/Parameter")}["name"] == "ICS 213 #1 Water" and len(man.find("Configuration/Parameter").get("value")) == 36
    assert pack == SH.package("ICS 213 #1 Water", {"ICS 213 #1 Water.pdf": data}) != SH.package("ICS 213 #1 Water", {"ICS 213 #1 Water.pdf": data + b" "})


# ---------------------------------------------------------------------------------------- nothing until enabled
def test_nothing_is_read_shown_or_sent_until_enabled(server):
    i = incident(server)
    mine = patient(server, tag="A1", color="red", lat=44.5, lon=-72.5, where="Bridge", note="adult, leg")
    server.post("/api/teams/forms", json={"to": "Ops", "subject": "Water", "message": "Need 20 cases"}, headers=H)
    v = view(server)
    assert v["conf"] == {"in": False, "to_teams": False, "out": False, "out_as": "marker", "names": False, "forms": False}
    assert (v["reports"], v["patients"], v["files"], v["forms"], v["shown"], v["staff"], v["teams"]) == ([], [], [], {"incident": None, "list": []}, 0, True, True)
    read = []
    live = sys.modules[type(server.cas).__module__].MV                                      # the reader of the plugin as MeshFu loaded it
    real = live.read_report
    live.read_report = lambda xml: (read.append(xml), real(xml))[1]
    try:
        a, b = Device(server.port, "ANDROID-a", "Alpha"), Device(server.port, "ANDROID-b", "Bravo")
        a.send(report("med-1", urgent=1, remarks="by the bridge"))
        got = b"".join(b.read())
        assert b'uid="med-1"' in got                                                        # the devices see each other's report, as through any TAK server
        a.send(delete("med-1"))
        time.sleep(0.5)
        server.cas.tick = 0.05
        server.loop.call_soon_threadsafe(server.cas.start)                                  # the timer, looking often
        time.sleep(0.6)
        assert server.cas.refresh() == 0 and things(server) == {} and MINE.encode() not in b"".join(a.read() + b.read())
        v = view(server)
        assert v["reports"] == [] and v["counts"] == {"open": 0, "closed": 0} and v["patients"] == [] and read == [] and server.used == []      # nothing read: no event, nothing of Teams
        r = server.post("/api/tak-casualty/files", json={"form": "214", "tz": 0}, headers=H)
        assert r.status_code == 400 and r.json()["detail"] == "Sharing forms with TAK devices is disabled." and server.get("/api/tak/files", headers=H).json()["files"] == []
        assert server.used == [] and server.tm.patient(mine["id"]) == mine and len(server.tm.patients(i["id"])) == 1
        # each part by its own setting, one at a time
        put(server, to_teams=True)                                                          # adding to Teams' list alone reads no report
        a.send(report("med-2", urgent=1))
        time.sleep(0.5)
        assert view(server)["reports"] == [] and read == [] and len(server.tm.patients(i["id"])) == 1
        put(server, to_teams=False, **{"in": True})
        a.send(report("med-3", "MED.3", urgent=1))
        wait(lambda: reports(server).get("MED.3"))
        assert len(read) == 1 and len(server.tm.patients(i["id"])) == 1 and things(server) == {} and "teams.patient_add" not in server.used
        a.close(); b.close()
    finally:
        live.read_report = real


# ---------------------------------------------------------------------------------------- in
def test_a_casualty_report_from_a_device_its_update_and_its_removal(server):
    put(server, **{"in": True})
    a, b = Device(server.port, "ANDROID-a", "Alpha"), Device(server.port, "ANDROID-b", "Bravo")
    a.send(report("med-1", "MED.13.0915", 44.51234, -72.54321, "Dustoff 1", "two by the bridge", urgent=1, priority=1, litter=1, ambulatory=1, security=0, hlz_marking=2,
                  us_civilian=2, terrain_rough="true", zmist=[("ZMIST1", "A3", "Fall", "Head injury", "Unconscious", "Airway")]))
    r = wait(lambda: reports(server).get("MED.13.0915"))
    assert (r["state"], r["stale"], r["lat"], r["lon"], r["from"], r["patients"], r["top"], r["updates"], r["closed"]) == ("open", False, 44.51234, -72.54321, "Alpha", 2, "urgent", 0, None)
    f = r["fields"]
    assert f["callsign"] == "Dustoff 1" and f["remarks"] == "two by the bridge" and f["urgency"]["urgent"] == 1 and f["urgency"]["priority"] == 1 and (f["litter"], f["ambulatory"]) == (1, 1)
    assert (f["security"], f["marking"]) == (0, 2) and f["nationality"]["us_civilian"] == 2 and f["terrain"] == ["terrain_rough"] and f["zmist"][0]["i"] == "Head injury"
    assert r["teams"] == {"added": [], "note": "", "error": "", "missing": 2, "differs": False} and r["place"] is None      # Teams' list: not enabled; the place has no name without places:read
    assert b'uid="med-1"' in b"".join(b.read())                                             # passed on to the other devices as before
    v = view(server)
    assert v["counts"] == {"open": 1, "closed": 0} and v["conf"]["in"] is True and server.used == []
    # the device's later version of the same report updates the same entry
    first = r["first"]
    a.send(report("med-1", "MED.13.0915", 44.6, -72.6, "Dustoff 1", "now three", urgent=2, priority=1, litter=2, ambulatory=1))
    r = wait(lambda: (lambda x: x if x["updates"] == 1 else None)(reports(server)["MED.13.0915"]))
    assert len(view(server)["reports"]) == 1 and (r["id"], r["lat"], r["lon"], r["patients"], r["first"]) == (1, 44.6, -72.6, 3, first) and r["fields"]["remarks"] == "now three" and r["fields"]["zmist"] == []
    a.send(report("med-1", "MED.13.0915", 44.6, -72.6, "Dustoff 1", "now three", urgent=2, priority=1, litter=2, ambulatory=1))      # the same again: heard, not a change
    time.sleep(0.5)
    assert reports(server)["MED.13.0915"]["updates"] == 1
    # another device's report is another entry; a report that names no real place is kept without one
    b.send(report("med-2", "MED.B", 0, 0, "Bravo base", routine=1))
    r2 = wait(lambda: reports(server).get("MED.B"))
    assert (r2["lat"], r2["lon"], r2["from"], r2["top"], r2["id"]) == (None, None, "Bravo", "routine", 2)
    # its removal closes the entry: it is not deleted
    a.send(delete("med-1"))
    r = wait(lambda: (lambda x: x if x["state"] == "closed" else None)(reports(server)["MED.13.0915"]))
    assert (r["closed_how"], r["closed_by"], r["patients"]) == ("device", "Alpha", 3) and r["closed"] and view(server)["counts"] == {"open": 1, "closed": 1}
    assert server.delete("/api/tak-casualty/reports/2", headers=H).status_code == 400 and "MED.B" in reports(server)      # an open one is not deleted here either
    a.send(delete("med-unknown") + delete("med-1"))                                         # a deletion of nothing known, and one again: nothing changes
    time.sleep(0.4)
    assert reports(server)["MED.13.0915"]["closed"] == r["closed"]
    # sent again after its device deleted it: open again
    a.send(report("med-1", "MED.13.0915", 44.6, -72.6, "Dustoff 1", "now three", urgent=2, priority=1, litter=2, ambulatory=1))
    wait(lambda: reports(server)["MED.13.0915"]["state"] == "open")
    # closed by a person here: the same words again leave it closed, a change opens it again
    amy = TestClient(server.app)
    server.post("/api/accounts", json={"name": "amy", "role": "operator", "password": "a long password"}, headers=H)
    assert amy.post("/api/login", json={"name": "amy", "password": "a long password"}).status_code == 200
    assert amy.post("/api/tak-casualty/reports/1/close").json()["counts"] == {"open": 1, "closed": 1}
    r = reports(server)["MED.13.0915"]
    assert (r["state"], r["closed_how"], r["closed_by"]) == ("closed", "person", "amy")
    a.send(report("med-1", "MED.13.0915", 44.6, -72.6, "Dustoff 1", "now three", urgent=2, priority=1, litter=2, ambulatory=1))
    time.sleep(0.5)
    assert reports(server)["MED.13.0915"]["state"] == "closed"
    a.send(report("med-1", "MED.13.0915", 44.6, -72.6, "Dustoff 1", "now four", urgent=3, priority=1))
    r = wait(lambda: (lambda x: x if x["state"] == "open" else None)(reports(server)["MED.13.0915"]))
    assert r["patients"] == 4 and r["closed"] is None and r["closed_by"] == ""
    # reopened and deleted by an operator; only a closed one can be deleted
    assert amy.post("/api/tak-casualty/reports/1/close").status_code == 200 and amy.post("/api/tak-casualty/reports/1/reopen").json()["counts"]["open"] == 2
    assert amy.delete("/api/tak-casualty/reports/1").status_code == 400
    amy.post("/api/tak-casualty/reports/1/close")
    assert amy.delete("/api/tak-casualty/reports/1").status_code == 200 and list(reports(server)) == ["MED.B"]
    for call in (lambda: amy.post("/api/tak-casualty/reports/99/close"), lambda: amy.post("/api/tak-casualty/reports/99/reopen"), lambda: amy.delete("/api/tak-casualty/reports/99")):
        assert call().status_code == 400 and call().json()["detail"] == "There is no such casualty report."
    # what is not a report for everyone is never kept: one sent to one contact only, one MeshFu shows itself, one that cannot be read
    a.send(report("med-5", "PRIVATE", urgent=1, extra='<marti><dest callsign="Bravo"/></marti>'))
    a.send(report(MINE + "c7", "ECHO", urgent=1) + report("med-6", "BROKEN", urgent=1).replace(b"<_medevac_", b"<_medevac_ <"))
    a.send(report("med-7", "LAST", urgent=1))
    wait(lambda: reports(server).get("LAST"))
    assert sorted(reports(server)) == ["LAST", "MED.B"]
    assert [x for x in server.app.state.store.audit_list(50) if x["what"] == "plugin" and "a closed casualty report was deleted" in x["detail"]]
    a.close(); b.close()


def test_the_list_is_bounded_and_a_report_goes_stale(server):
    put(server, **{"in": True})
    cas = server.cas
    who = {"uid": "ANDROID-a", "callsign": "Alpha"}
    hear = lambda xml: cas.heard({"what": "event", "from": who, "type": MV.read_delete(xml) and "t-x-d-d" or "b-r-f-h-c", "uid": "x", "xml": xml.decode()})
    for n in range(M.MOST_REPORTS):
        assert hear(report("r-%d" % n, "R%d" % n, urgent=1)) == n + 1
    assert hear(report("r-over", "OVER", urgent=1)) is None and view(server)["counts"]["open"] == M.MOST_REPORTS      # full of open reports: a new one is not kept
    assert "The list is full (500 reports)" in view(server)["in_note"]
    assert hear(report("r-3", "R3 again", urgent=2)) == 4                                   # one that is on the list is still updated
    assert hear(delete("r-7")) == 8 and hear(delete("r-9")) == 10
    assert hear(report("r-over", "OVER", urgent=1)) == M.MOST_REPORTS + 1                    # the closed one that was closed longest ago made room
    titles = set(reports(server))
    assert "OVER" in titles and "R7" not in titles and "R9" in titles and len(titles) == M.MOST_REPORTS and view(server)["in_note"] == ""
    # a report whose stale time has passed is marked, not closed
    hear(delete("r-11"))
    assert hear(report("r-old", "OLD", urgent=1, stale="2020-01-01T00:00:00Z"))
    r = reports(server)["OLD"]
    assert r["state"] == "open" and r["stale"] is True and reports(server)["R12"]["stale"] is False
    # what is not an event for everyone is ignored whatever it holds
    before = view(server)["counts"]
    for data in (None, "x", {"what": "chat", "text": "hi"}, {"what": "event", "to": "c1", "from": who, "type": "b-r-f-h-c", "xml": report("r-to", urgent=1).decode()},
                 {"what": "event", "from": "nobody", "type": "b-r-f-h-c", "xml": ""}, {"what": "event", "from": who, "type": "a-h-G", "xml": report("r-kind", urgent=1).decode()}):
        assert cas.heard(data) is None
    assert view(server)["counts"] == before


def test_patients_reach_teams_list_only_through_its_service_and_only_when_enabled(server):
    i = incident(server)
    tm = server.tm
    hand = [patient(server, tag="A1", color="green", lat=44.1, lon=-72.1, where="Bridge", note="adult, leg"), patient(server, tag="TAK1-1", color="black", where="Entered by hand")]
    same = lambda: [tm.patient(p["id"]) for p in hand] == hand
    a = Device(server.port, "ANDROID-a", "Alpha")
    put(server, **{"in": True})
    # reading enabled, adding to Teams' list not: the entry is kept here and Teams is not asked anything
    a.send(report("med-1", "MED.ONE", 44.5, -72.5, urgent=1))
    r = wait(lambda: reports(server).get("MED.ONE"))
    assert r["id"] == 1 and r["teams"]["added"] == [] and server.used == [] and len(tm.patients(i["id"])) == 2
    put(server, to_teams=True)
    # its tag is taken by a patient a person entered: Teams refuses, and that patient stays exactly as it was
    a.send(report("med-1", "MED.ONE", 44.5, -72.5, urgent=1, remarks="again"))
    r = wait(lambda: (lambda x: x if x["teams"]["note"] else None)(reports(server)["MED.ONE"]))
    assert r["teams"] == {"added": [], "note": "refused", "error": "Tag TAK1-1 is on the list already.", "missing": 1, "differs": False} and same() and len(tm.patients(i["id"])) == 2
    # a second report: each patient it counts becomes a new row, with the color its precedence reads as
    a.send(report("med-2", "MED.TWO", 44.52, -72.52, "Dustoff 2", urgent=1, urgent_surgical=1, priority=2, routine=1, zmist=[("ZMIST1", "A3", "Fall", "Head injury", "Unconscious", "Airway")]))
    r = wait(lambda: (lambda x: x if x and len(x["teams"]["added"]) == 5 else None)(reports(server).get("MED.TWO")))
    assert [(p["tag"], p["color"]) for p in r["teams"]["added"]] == [("TAK2-1", "red"), ("TAK2-2", "red"), ("TAK2-3", "yellow"), ("TAK2-4", "yellow"), ("TAK2-5", "green")]
    assert r["teams"]["note"] == "" and r["teams"]["missing"] == 0 and r["teams"]["differs"] is False
    rows = {p["tag"]: p for p in tm.patients(i["id"])}
    assert len(rows) == 7 and all((rows[t]["via"], rows[t]["by"], rows[t]["lat"], rows[t]["lon"], rows[t]["where_"]) == ("tak-casualty", "TAK device Alpha", 44.52, -72.52, "TAK: MED.TWO") for t in rows if t.startswith("TAK2-"))
    assert rows["TAK2-2"]["note"] == "From a TAK casualty report: urgent surgical." and rows["TAK2-5"]["note"] == "From a TAK casualty report: routine."
    assert not [p for p in rows.values() if "Head injury" in json.dumps(p)]                 # what the report says of a patient stays in this plugin's list
    assert set(server.used) == {"teams.patients", "teams.patient_add"} and same()           # through the offered services, nothing else
    # the report changes: this plugin's entry follows; on Teams' list nothing is changed, only what is new is added
    added = [tm.patient(p["id"]) for p in r["teams"]["added"]]
    a.send(report("med-2", "MED.TWO", 44.7, -72.7, "Dustoff 2", urgent=3, urgent_surgical=1, routine=1))
    r = wait(lambda: (lambda x: x if x["updates"] == 1 else None)(reports(server)["MED.TWO"]))
    assert r["patients"] == 5 and r["teams"]["differs"] is True and r["teams"]["missing"] == 0 and [tm.patient(p["id"]) for p in r["teams"]["added"]] == added and len(tm.patients(i["id"])) == 7
    a.send(report("med-2", "MED.TWO", 44.7, -72.7, "Dustoff 2", urgent=3, urgent_surgical=1, routine=1, convenience=2))
    r = wait(lambda: (lambda x: x if len(x["teams"]["added"]) == 7 else None)(reports(server)["MED.TWO"]))
    assert [(p["tag"], p["color"]) for p in r["teams"]["added"]][5:] == [("TAK2-6", "green"), ("TAK2-7", "green")] and [tm.patient(p["id"]) for p in r["teams"]["added"]][:5] == added
    # a person changes one of them in Teams; then the device removes its report: the entry closes, every patient stays
    server.put("/api/teams/patients/%d" % added[0]["id"], json={"color": "yellow", "dest": "Central hospital"}, headers=H)
    edited = tm.patient(added[0]["id"])
    a.send(delete("med-2") + delete("med-1") + delete("TAK1-1") + delete("A1"))
    wait(lambda: reports(server)["MED.TWO"]["state"] == "closed")
    assert len(tm.patients(i["id"])) == 9 and tm.patient(added[0]["id"]) == edited and same()
    # no precedence given: there is no color to give, so nothing is added
    a.send(report("med-3", "MED.NONE", 44.5, -72.5, litter=2))
    r = wait(lambda: (lambda x: x if x and x["teams"]["note"] else None)(reports(server).get("MED.NONE")))
    assert r["teams"]["note"] == "no_precedence" and r["teams"]["added"] == [] and len(tm.patients(i["id"])) == 9
    # more than one report may add: twenty patients at most for each
    a.send(report("med-4", "MED.MANY", 44.5, -72.5, urgent=45))
    r = wait(lambda: (lambda x: x if x and len(x["teams"]["added"]) == M.MOST_PER_REPORT else None)(reports(server).get("MED.MANY")))
    assert r["patients"] == 45 and r["teams"]["missing"] == 0 and len(tm.patients(i["id"])) == 29
    # with no incident open nothing can be added; an operator adds them once one is
    server.post("/api/teams/incidents/%d/close" % i["id"], headers=H)
    a.send(report("med-5", "MED.LATE", 44.5, -72.5, priority=2))
    r = wait(lambda: (lambda x: x if x and x["teams"]["note"] else None)(reports(server).get("MED.LATE")))
    assert r["teams"]["note"] == "no_incident" and r["teams"]["missing"] == 2
    i2 = incident(server, "Second")
    out = server.post("/api/tak-casualty/reports/%d/patients" % r["id"], headers=H).json()
    assert out["added"] == 2 and [(p["tag"], p["color"], p["via"]) for p in tm.patients(i2["id"])] == [("TAK%d-1" % r["id"], "yellow", "tak-casualty"), ("TAK%d-2" % r["id"], "yellow", "tak-casualty")]
    assert server.post("/api/tak-casualty/reports/%d/patients" % r["id"], headers=H).json()["added"] == 0 and len(tm.patients(i2["id"])) == 2      # once each
    assert reports(server)["MED.TWO"]["teams"]["added"] == []                              # what it added belonged to the incident that was closed
    # the setting disabled again: nothing more is added, also not by the button
    put(server, to_teams=False)
    a.send(report("med-6", "MED.OFF", 44.5, -72.5, urgent=1))
    r = wait(lambda: reports(server).get("MED.OFF"))
    time.sleep(0.3)
    resp = server.post("/api/tak-casualty/reports/%d/patients" % r["id"], headers=H)
    assert resp.status_code == 400 and resp.json()["detail"] == "Adding patients to the patient list is disabled." and len(tm.patients(i2["id"])) == 2
    a.close()


def test_without_teams_the_plugin_keeps_its_own_list(tmp_path):
    port = free_port()
    c = start(tmp_path, teams=False, tak_port=port)
    try:
        v = put(c, **{"in": True, "to_teams": True, "out": True, "forms": True})
        assert v["teams"] is False and v["why"] == "teams_off" and v["patients"] == [] and v["forms"] == {"incident": None, "list": []}
        a = Device(port, "ANDROID-a", "Alpha")
        a.send(report("med-1", "MED.ALONE", 44.5, -72.5, urgent=1))
        r = wait(lambda: reports(c).get("MED.ALONE"))
        assert r["state"] == "open" and r["teams"]["note"] == "teams_off" and r["teams"]["added"] == [] and c.used == []      # a plugin that is not there is not even called
        a.send(delete("med-1"))
        wait(lambda: reports(c)["MED.ALONE"]["state"] == "closed")
        assert c.cas.refresh() == 0 and things(c) == {}
        for call, words in ((lambda: c.post("/api/tak-casualty/files", json={"form": "214", "tz": 0}, headers=H), "The Teams and incidents plugin is not enabled."),
                            (lambda: c.post("/api/tak-casualty/reports/1/patients", headers=H), "The Teams and incidents plugin is not enabled.")):
            assert call().status_code == 400 and call().json()["detail"] == words
        # Teams enabled later: the same plugin finds it
        assert c.put("/api/plugins/v2/teams", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
        incident(c)
        assert view(c)["teams"] is True and c.post("/api/tak-casualty/reports/1/patients", headers=H).json()["added"] == 1
        a.close()
    finally:
        c.put("/api/tak", json={"serve": {"on": False}}, headers=H)
        c.__exit__(None, None, None)


def test_a_place_is_named_only_with_the_permission(tmp_path):
    c = start(tmp_path, teams=False, optional=["places:read", *PATIENTS])
    try:
        put(c, **{"in": True})
        asked = []
        c.cas.ctx.place_near = lambda lat, lon: (asked.append((lat, lon)), {"name": "Springfield", "admin": "VT", "by": "boundary", "km": 0.0} if lat > 44 else {"name": "Shelbyville", "by": "nearest", "km": 80.0 if lat < 43 else 4.0})[1]
        who = {"uid": "ANDROID-a", "callsign": "Alpha"}
        hear = lambda xml: c.cas.heard({"what": "event", "from": who, "type": "b-r-f-h-c", "uid": "x", "xml": xml.decode()})
        hear(report("p-1", "IN", 44.5, -72.5, urgent=1)); hear(report("p-2", "NEAR", 43.5, -72.5, urgent=1)); hear(report("p-3", "FAR", 42.5, -72.5, urgent=1)); hear(report("p-4", "NOWHERE", 0, 0, urgent=1))
        got = reports(c)
        assert got["IN"]["place"] == {"name": "Springfield, VT", "near": False} and got["NEAR"]["place"] == {"name": "Shelbyville", "near": True} and got["FAR"]["place"] is None and got["NOWHERE"]["place"] is None
        assert asked == [(44.5, -72.5), (43.5, -72.5), (42.5, -72.5)]
        hear(report("p-1", "IN", 44.5, -72.5, urgent=2)); hear(report("p-2", "NEAR", 44.6, -72.5, urgent=1))      # asked again only when the place moved
        assert asked[3:] == [(44.6, -72.5)] and reports(c)["NEAR"]["place"]["name"] == "Springfield, VT"
    finally:
        c.__exit__(None, None, None)


# ---------------------------------------------------------------------------------------- out
def test_patients_are_markers_on_the_tak_devices_without_names_by_default(server):
    i = incident(server)
    tm = server.tm
    p1 = patient(server, tag="A1", color="red", lat=44.51, lon=-72.51, where="North lot", note="adult, leg")
    p2 = patient(server, tag="B2", color="yellow", where="No position")
    p3 = patient(server, tag="C3", color="green", lat=44.53, lon=-72.53, dest="Central hospital")
    p4 = server.app.state.phost.services[("teams", "patient_add")](tag="TAK9-1", color="red", lat=44.54, lon=-72.54, via="tak-casualty")["patient"]
    a = Device(server.port, "ANDROID-a", "Alpha")
    v = put(server, out=True)
    got = b"".join(a.read())
    # one marker, for the one patient with a position who is still there and did not come from a TAK device
    t = things(server)
    assert list(t) == ["p%d" % p1["id"]] and v["shown"] == 1 and got.count(MINE.encode()) == 1 and b'uid="%sp%d"' % (MINE.encode(), p1["id"]) in got
    ev = t["p%d" % p1["id"]]
    assert ev.get("type") == "b-m-p-s-m" and ev.get("how") == "h-e" and (float(ev.find("point").get("lat")), float(ev.find("point").get("lon"))) == (44.51, -72.51)
    assert name_of(ev) == "Patient %d RED" % p1["id"] and words_of(ev).startswith("Triage: RED (immediate).\nPatient %d on MeshFu's patient list.\nLast changed " % p1["id"]) and words_of(ev).endswith("UTC.\nFrom MeshFu.")
    assert ev.find("detail/color").get("argb") == "-2349530" and ev.find("detail/usericon").get("iconsetpath") == "COT_MAPPING_SPOTMAP/b-m-p-s-m/-2349530" and ev.find("detail/contact").get("endpoint") is None
    for private in (b"A1", b"North lot", b"adult", b"leg", b"B2", b"C3", b"Central hospital", b"TAK9"):
        assert private not in got, private                                                  # no tag number, no place in words, no note
    rows = {r["tag"]: r for r in v["patients"]}
    assert {k: r["on"] for k, r in rows.items()} == {"A1": "shown", "B2": "no_place", "C3": "taken", "TAK9-1": "from_tak"} and rows["A1"]["name"] == name_of(ev) and rows["A1"]["remarks"] == words_of(ev)
    assert "spec" not in rows["A1"] and v["incident"] == {"name": "River flood"} and v["why"] == "" and server.used and set(server.used) == {"teams.patients"}
    # a device that connects later is given it too; one that is unchanged is not sent again at each look
    late = Device(server.port)
    assert b"Patient %d RED" % p1["id"] in b"".join(late.read(1.0))
    assert server.cas.refresh() == 1 and MINE.encode() not in b"".join(a.read(0.4))
    assert server.cas.refresh(time.time() + M.RESEND_S + 1) == 1 and b"Patient %d RED" % p1["id"] in b"".join(a.read())      # put again before it would go stale
    assert M.STALE_S > M.RESEND_S + M.POLL_S
    # what a person changes in Teams follows at the next look: a color, a position given, a patient taken away
    server.put("/api/teams/patients/%d" % p1["id"], json={"color": "yellow"}, headers=H)
    server.put("/api/teams/patients/%d" % p2["id"], json={"lat": 44.52, "lon": -72.52}, headers=H)
    assert server.post("/api/tak-casualty/refresh", headers=H).json()["shown"] == 2
    got = b"".join(a.read())
    assert b"Patient %d YELLOW" % p1["id"] in got and b"Patient %d YELLOW" % p2["id"] in got and b"-1395960" in got
    server.put("/api/teams/patients/%d" % p2["id"], json={"dest": "Treatment area"}, headers=H)
    assert server.cas.refresh() == 1
    got = b"".join(a.read())
    assert b"t-x-d-d" in got and b'<link uid="%sp%d"' % (MINE.encode(), p2["id"]) in got and b"Treatment area" not in got
    # a device that deletes the marker deletes no patient, and the marker is put again
    before = tm.patient(p1["id"])
    a.send(delete("%sp%d" % (MINE, p1["id"])))
    wait(lambda: server.cas.shown["p%d" % p1["id"]]["at"] == 0)
    late.read()
    assert server.cas.refresh() == 1 and b"Patient %d YELLOW" % p1["id"] in b"".join(late.read()) and tm.patient(p1["id"]) == before and len(tm.patients(i["id"])) == 4
    # names enabled by an administrator: the tag number, where found and the note go out too
    v = put(server, names=True)
    ev = things(server)["p%d" % p1["id"]]
    assert name_of(ev) == "A1 YELLOW" and "Tag number: A1." in words_of(ev) and "Where found: North lot." in words_of(ev) and "Note: adult, leg" in words_of(ev)
    got = b"".join(a.read())
    assert b"A1 YELLOW" in got and b"North lot" in got and b"adult, leg" in got and {r["tag"]: r for r in v["patients"]}["A1"]["name"] == "A1 YELLOW"
    put(server, names=False)
    got = b"".join(a.read())
    assert b"Patient %d YELLOW" % p1["id"] in got and b"North lot" not in got and "North lot" not in words_of(things(server)["p%d" % p1["id"]])
    # as a casualty report instead: the marker goes, and an event of TAK's own casualty type comes, which reads back as one patient
    put(server, out_as="report")
    got = a.read()
    assert list(things(server)) == ["c%d" % p1["id"]] and [x for x in got if b"t-x-d-d" in x and b'<link uid="%sp%d"' % (MINE.encode(), p1["id"]) in x]
    sent = next(x for x in got if b'type="b-r-f-h-c"' in x)
    back = MV.read_report(sent)
    assert back["uid"] == "%sc%d" % (MINE, p1["id"]) and (back["lat"], back["lon"]) == (44.51, -72.51) and back["fields"]["title"] == "Patient %d YELLOW" % p1["id"]
    assert MV.triage(back["fields"]) == [("yellow", "priority")] and back["fields"]["callsign"] == "Patient %d YELLOW" % p1["id"] and "Triage: YELLOW (delayed)." in back["fields"]["medline_remarks"]
    assert b"North lot" not in sent and b"A1" not in sent and b"_flow-tags_" not in sent
    # the patient removed in Teams, the incident closed, the setting disabled: taken off the maps each time
    server.delete("/api/teams/patients/%d" % p1["id"], headers=H)
    assert server.cas.refresh() == 0 and b"t-x-d-d" in b"".join(a.read())
    p5 = patient(server, tag="E5", color="black", lat=44.55, lon=-72.55)
    assert server.cas.refresh() == 1 and not [k for k in MV.PRECEDENCES if things(server)["c%d" % p5["id"]].find("detail/_medevac_").get(k)]       # black: no precedence counted
    server.post("/api/teams/incidents/%d/close" % i["id"], headers=H)
    v = server.post("/api/tak-casualty/refresh", headers=H).json()
    assert things(server) == {} and v["why"] == "no_incident" and v["patients"] == []
    i2 = incident(server, "Second")
    p6 = patient(server, tag="F6", color="green", lat=44.56, lon=-72.56)
    assert put(server, out_as="marker")["shown"] == 1 and list(things(server)) == ["p%d" % p6["id"]]
    a.read()
    assert put(server, out=False)["shown"] == 0 and things(server) == {} and b"t-x-d-d" in b"".join(a.read())
    a.close(); late.close()


def test_what_a_device_sends_never_changes_a_patient_entered_in_meshfu(server):
    """Everything a device can send about a patient MeshFu shows (its own version of the report, a deletion), with every
    setting enabled: the patients a person entered stay exactly as they were."""
    i = incident(server)
    tm = server.tm
    hand = [patient(server, tag="A1", color="red", lat=44.51, lon=-72.51, where="North lot", note="adult, leg"), patient(server, tag="B2", color="green", lat=44.52, lon=-72.52)]
    put(server, **{"in": True, "to_teams": True, "out": True, "out_as": "report", "names": True, "forms": True})
    a = Device(server.port, "ANDROID-a", "Alpha")
    mine = ["%sc%d" % (MINE, p["id"]) for p in hand]
    assert sorted(things(server)) == sorted("c%d" % p["id"] for p in hand)
    # the device edits MeshFu's own report and sends it on, under the same uid, as TAK apps do with a shared marker; then deletes it
    a.send(report(mine[0], "A1 RED", 10.0, 10.0, "Mine now", "moved and downgraded", routine=1) + report(mine[1], "B2 GREEN", 10.0, 10.0, urgent=5))
    a.send(report("A1", "A1", 10.0, 10.0, urgent=1) + delete(mine[0]) + delete("A1") + delete("B2"))
    a.send(report("med-last", "LAST", 44.5, -72.5, routine=1))
    r = wait(lambda: (lambda x: x if x and x["teams"]["added"] else None)(reports(server).get("LAST")))
    assert [tm.patient(p["id"]) for p in hand] == hand                                      # tag, color, place, note, time changed: all as entered
    assert sorted(reports(server)) == ["A1", "LAST"]                                        # MeshFu's own reports sent back are not read as a device's
    rows = tm.patients(i["id"])
    assert sorted(p["tag"] for p in rows) == ["A1", "B2", "TAK1-1", "TAK%d-1" % r["id"]] and [p["via"] for p in rows if p["tag"] in ("A1", "B2")] == ["page", "page"]
    server.cas.refresh()
    assert sorted(things(server)) == sorted("c%d" % p["id"] for p in hand)                  # and both are still shown, where MeshFu has them
    assert float(things(server)["c%d" % hand[0]["id"]].find("point").get("lat")) == 44.51
    a.close()


def test_nothing_is_shown_while_meshfu_is_dark(server):
    incident(server)
    p = patient(server, tag="A1", color="red", lat=44.51, lon=-72.51)
    server.post("/api/teams/forms", json={"to": "Ops", "subject": "Water", "message": "Need 20 cases"}, headers=H)
    put(server, out=True, forms=True)
    assert list(things(server)) == ["p%d" % p["id"]]
    cas = server.cas
    cas.tick = 0.05
    server.loop.call_soon_threadsafe(cas.start)                                             # the timer, looking often
    time.sleep(0.3)
    assert server.post("/api/dark", json={"on": True}, headers=H).status_code == 200
    wait(lambda: not things(server))                                                        # taken away by the timer itself
    v = view(server)
    assert v["dark"] is True and v["shown"] == 0 and v["patients"][0]["on"] == "dark"
    put(server, names=True)                                                                 # a change of settings while dark shows nothing either
    assert things(server) == {}
    r = server.post("/api/tak-casualty/files", json={"form": "213-1", "tz": 0}, headers=H)
    assert r.status_code == 400 and r.json()["detail"] == "MeshFu is dark: nothing is shared with TAK devices." and server.get("/api/tak/files", headers=H).json()["files"] == []
    assert server.post("/api/dark", json={"on": False}, headers=H).status_code == 200
    assert cas.refresh() == 1 and name_of(things(server)["p%d" % p["id"]]) == "A1 RED"


# ---------------------------------------------------------------------------------------- forms
def ask(port, path):
    """What a TAK app asks the server's file door: (status, body)."""
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=5) as r:
        return r.status, r.read()


def test_a_form_is_shared_with_the_tak_devices_and_taken_back(server):
    i = incident(server)
    patient(server, tag="A1", color="red", where="Bridge")
    f = server.post("/api/teams/forms", json={"to": "Ops", "from": "Div A", "subject": "Water", "message": "Need 20 cases at staging", "approved": {"name": "Kim"}}, headers=H).json()
    server.put("/api/teams/incidents/%d" % i["id"], json={"plan": {"rows": [{"zone": "Mesh", "ch": 0, "name": "LongFast", "mode": "D"}], "special": "Net at :00"}}, headers=H)
    v = put(server, forms=True)
    assert v["forms"]["incident"] == {"name": "River flood", "closed": False} and [(x["id"], x["kind"], x["title"]) for x in v["forms"]["list"]] == [
        ("205", "ICS 205", "Incident Radio Communications Plan"), ("214", "ICS 214", "Activity Log"), ("213-%d" % f["id"], "ICS 213", "#1 Water")]
    assert v["files"] == [] and v["keep_days"] == 30 and set(server.used) == {"teams.forms"}
    # an operator shares one form: it is among the server's files for TAK devices, as a data package holding a PDF
    server.post("/api/accounts", json={"name": "amy", "role": "operator", "password": "a long password"}, headers=H)
    server.post("/api/accounts", json={"name": "vic", "role": "viewer", "password": "viewer pass"}, headers=H)
    amy, vic = TestClient(server.app), TestClient(server.app)
    assert amy.post("/api/login", json={"name": "amy", "password": "a long password"}).status_code == 200 and vic.post("/api/login", json={"name": "vic", "password": "viewer pass"}).status_code == 200
    out = amy.post("/api/tak-casualty/files", json={"form": "213-%d" % f["id"], "tz": -300})
    assert out.status_code == 200, out.text
    row = out.json()["shared"]
    assert row["name"] == "ICS 213 #1 Water.zip" and re.fullmatch("[0-9a-f]{64}", row["hash"]) and row["size"] > 1000
    listed = server.get("/api/tak/files", headers=H).json()["files"]
    assert [(x["name"], x["tool"], x["creator"], x["hash"], x["size"]) for x in listed] == [("ICS 213 #1 Water.zip", "public", "tak-casualty", row["hash"], row["size"])]
    mine = out.json()["files"]
    assert [(x["name"], x["form"], x["kind"], x["title"], x["incident"], x["by"], x["hash"], x["size"]) for x in mine] == [
        ("ICS 213 #1 Water.zip", "213-%d" % f["id"], "ICS 213", "ICS 213 #1 Water", "River flood", "amy", row["hash"], row["size"])]
    assert not [x for x in os.listdir(server.cas.ctx.data_dir) if x.startswith("share-")]   # the plugin keeps no copy of its own
    # a stand-in device asks the server's list of packages, as a TAK app does, and fetches the file
    status, body = ask(server.files_port, "/Marti/sync/search?keywords=missionpackage&tool=public")
    found = json.loads(body)
    assert status == 200 and found["resultCount"] == 1 and (found["results"][0]["Name"], found["results"][0]["Hash"], found["results"][0]["MIMEType"]) == ("ICS 213 #1 Water.zip", row["hash"], "application/x-zip-compressed")
    status, data = ask(server.files_port, "/Marti/sync/content?hash=" + row["hash"])
    z = zipfile.ZipFile(io.BytesIO(data))
    assert status == 200 and len(data) == row["size"] and z.namelist() == ["MANIFEST/manifest.xml", "ICS 213 #1 Water.pdf"]
    assert ET.fromstring(z.read("MANIFEST/manifest.xml")).find("Contents/Content").get("zipEntry") == "ICS 213 #1 Water.pdf"
    text = "\n".join(pdf_objects(z.read("ICS 213 #1 Water.pdf")).values())
    for words in ("(GENERAL MESSAGE \\(ICS 213\\))", "(River flood)", "(2. To \\(Name and Position\\):)", "(Ops)", "(Div A)", "(Water)", "(Need 20 cases at staging)", "(ICS 213 #1)", "(Times are UTC-05:00. From MeshFu.)"):
        assert words in text, words
    # the same form again, unchanged: the same file, not a second one
    again = amy.post("/api/tak-casualty/files", json={"form": "213-%d" % f["id"], "tz": -300}).json()
    assert again["shared"]["hash"] == row["hash"] and len(again["files"]) == 1 and len(server.get("/api/tak/files", headers=H).json()["files"]) == 1
    # the other forms: the radio plan and the activity log, which never has a patient's tag or place
    for form, name, has in (("205", "ICS 205 River flood", "(LongFast)"), ("214", "ICS 214 River flood", "(A patient was listed \\(api\\))")):
        got = amy.post("/api/tak-casualty/files", json={"form": form, "tz": 0}).json()["shared"]
        z = zipfile.ZipFile(io.BytesIO(ask(server.files_port, "/Marti/sync/content?hash=" + got["hash"])[1]))
        text = "\n".join(pdf_objects(z.read(name + ".pdf")).values())
        assert got["name"] == name + ".zip" and has in text and "(A1)" not in text and "Bridge" not in text
    assert sorted(x["kind"] for x in view(server)["files"]) == ["ICS 205", "ICS 213", "ICS 214"] and json.loads(ask(server.files_port, "/Marti/sync/search?keywords=missionpackage&tool=public")[1])["resultCount"] == 3
    # what is refused: a form that is not there, a name that is not a form's, a clock that is none, and anyone but an operator
    for body, words in (({"form": "213-999", "tz": 0}, "That form is not there anymore."), ({"form": "../x", "tz": 0}, "Choose a form from the list."), ({"form": 214, "tz": 0}, "Choose a form from the list."),
                        ({"tz": 0}, "Choose a form from the list."), ({"form": "214", "tz": 900}, "The clock's offset from UTC is a whole number of minutes from -840 to 840."),
                        ({"form": "214", "tz": "5"}, "The clock's offset from UTC is a whole number of minutes from -840 to 840."), ({"form": "214", "tz": True}, "The clock's offset from UTC is a whole number of minutes from -840 to 840.")):
        r = amy.post("/api/tak-casualty/files", json=body)
        assert r.status_code == 400 and r.json()["detail"] == words, body
    assert vic.post("/api/tak-casualty/files", json={"form": "214", "tz": 0}).status_code == 403 and vic.delete("/api/tak-casualty/files/" + row["hash"]).status_code == 403
    assert TestClient(server.app).post("/api/tak-casualty/files", json={"form": "214", "tz": 0}).status_code == 401
    assert [x["name"] for x in vic.get("/api/tak-casualty").json()["files"]] == [x["name"] for x in view(server)["files"]] and vic.get("/api/tak-casualty").json()["forms"]["list"] == []
    # taken back: MeshFu no longer offers it, and the list here no longer has it
    out = amy.delete("/api/tak-casualty/files/" + row["hash"])
    assert out.status_code == 200 and out.json()["removed"] is True and row["hash"] not in [x["hash"] for x in out.json()["files"]] and len(out.json()["files"]) == 2
    assert row["hash"] not in [x["hash"] for x in server.get("/api/tak/files", headers=H).json()["files"]]
    assert json.loads(ask(server.files_port, "/Marti/sync/search?keywords=missionpackage&tool=public")[1])["resultCount"] == 2
    with pytest.raises(urllib.error.HTTPError):
        ask(server.files_port, "/Marti/sync/content?hash=" + row["hash"])
    for digest in (row["hash"], "x", "0" * 64):
        r = amy.delete("/api/tak-casualty/files/" + digest)
        assert r.status_code == 400 and r.json()["detail"] == "There is no such file."
    # one an administrator removed on MeshFu's own files page is simply gone from the list here when taken back
    other = view(server)["files"][0]
    assert server.delete("/api/tak/files/" + other["hash"], headers=H).status_code == 200
    out = amy.delete("/api/tak-casualty/files/" + other["hash"])
    assert out.status_code == 200 and out.json()["removed"] is False and len(out.json()["files"]) == 1
    # a file of another plugin, or one a device uploaded, is not this plugin's to remove
    assert server.cas.ctx.tak_file_drop("f" * 64) is False
    # after the incident is closed its forms can still be shared; with the setting disabled nothing can
    server.post("/api/teams/incidents/%d/close" % i["id"], headers=H)
    assert view(server)["forms"]["incident"] == {"name": "River flood", "closed": True} and amy.post("/api/tak-casualty/files", json={"form": "214", "tz": 0}).status_code == 200
    put(server, forms=False)
    assert amy.post("/api/tak-casualty/files", json={"form": "214", "tz": 0}).status_code == 400 and view(server)["forms"] == {"incident": None, "list": []}
    assert [x for x in server.app.state.store.audit_list(80) if x["what"] == "plugin" and "shared ICS 213 #1 Water.zip with the TAK devices" in x["detail"] and x["who"].startswith("amy")]


# ---------------------------------------------------------------------------------------- settings and who may do what
def test_settings_are_checked_and_reports_and_patients_are_for_operators(server):
    said = lambda body: (lambda r: r.json()["detail"] if r.status_code == 400 else r.status_code)(server.put("/api/tak-casualty", json=body, headers=H))
    assert said({"in": "yes"}) == "A setting that is enabled or disabled must be true or false." and said({"names": 1}) == "A setting that is enabled or disabled must be true or false."
    assert said({"out_as": "alert"}) == "Patients are shown as markers (marker) or as casualty reports (report)." and said({"color": "red", "in": True}) == "Unknown setting: color."
    assert said({"in": True, "out": True, "forms": "x"}) == "A setting that is enabled or disabled must be true or false."
    assert view(server)["conf"] == M.DEFAULTS                                               # a refused change changes nothing, not even its good half
    assert server.put("/api/tak-casualty", json=["in"], headers=H).status_code == 422
    assert put(server, out_as="report")["conf"]["out_as"] == "report" and put(server, out_as="marker", names=True)["conf"] == dict(M.DEFAULTS, names=True)
    put(server, names=False)
    # kept over a restart of the plugin's server part
    assert M.Casualty(server.cas.ctx).conf() == M.DEFAULTS
    put(server, **{"in": True, "out": True})
    assert M.Casualty(server.cas.ctx).conf() == dict(M.DEFAULTS, **{"in": True, "out": True})
    # reports and patients are medical: operators and administrators see them, a viewer sees how many there are
    incident(server)
    p = patient(server, tag="A1", color="red", lat=44.51, lon=-72.51, where="North lot", note="adult, leg")
    a = Device(server.port, "ANDROID-a", "Alpha")
    a.send(report("med-1", "MED.ONE", 44.5, -72.5, urgent=1, remarks="head injury", zmist=[("ZMIST1", "A3", "Fall", "Head injury", "Unconscious", "Airway")]))
    wait(lambda: reports(server).get("MED.ONE"))
    server.cas.refresh()
    server.post("/api/accounts", json={"name": "vic", "role": "viewer", "password": "viewer pass"}, headers=H)
    server.post("/api/accounts", json={"name": "amy", "role": "operator", "password": "a long password"}, headers=H)
    vic, amy, nobody = TestClient(server.app), TestClient(server.app), TestClient(server.app)
    assert vic.post("/api/login", json={"name": "vic", "password": "viewer pass"}).status_code == 200 and amy.post("/api/login", json={"name": "amy", "password": "a long password"}).status_code == 200
    seen = vic.get("/api/tak-casualty")
    v = seen.json()
    assert seen.status_code == 200 and (v["staff"], v["reports"], v["patients"], v["counts"], v["shown"]) == (False, [], [], {"open": 1, "closed": 0}, 1) and v["conf"]["in"] is True
    for private in ("MED.ONE", "head injury", "Head injury", "A1", "North lot", "adult", "-72.5"):
        assert private not in seen.text, private
    full = amy.get("/api/tak-casualty").json()
    assert full["staff"] is True and full["reports"][0]["fields"]["zmist"][0]["i"] == "Head injury" and full["patients"][0]["tag"] == "A1" and full["patients"][0]["on"] == "shown"
    assert amy.put("/api/tak-casualty", json={"in": False}).status_code == 403 and vic.put("/api/tak-casualty", json={"in": False}).status_code == 403
    for call in (lambda: vic.post("/api/tak-casualty/refresh"), lambda: vic.post("/api/tak-casualty/reports/1/close"), lambda: vic.post("/api/tak-casualty/reports/1/reopen"),
                 lambda: vic.post("/api/tak-casualty/reports/1/patients"), lambda: vic.delete("/api/tak-casualty/reports/1")):
        assert call().status_code == 403
    for call in (lambda: nobody.get("/api/tak-casualty"), lambda: nobody.put("/api/tak-casualty", json={"in": False}), lambda: nobody.post("/api/tak-casualty/refresh"),
                 lambda: nobody.post("/api/tak-casualty/reports/1/close"), lambda: nobody.delete("/api/tak-casualty/reports/1"), lambda: nobody.delete("/api/tak-casualty/files/" + "0" * 64)):
        assert call().status_code == 401
    assert amy.post("/api/tak-casualty/refresh").json()["shown"] == 1 and reports(server)["MED.ONE"]["state"] == "open"
    assert [x for x in server.app.state.store.audit_list(80) if x["what"] == "plugin" and "settings changed (in=True, out=True)" in x["detail"]]
    # disabling the plugin takes its markers off the TAK devices' maps
    a.read()
    assert server.put("/api/plugins/v2/" + PID, json={"enabled": False}, headers=H).json()["enabled"] is False
    assert things(server) == {} and b'<link uid="%sp%d"' % (MINE.encode(), p["id"]) in b"".join(a.read()) and server.get("/api/tak-casualty", headers=H).status_code == 404
    a.close()


def test_without_the_patients_permission_teams_gives_nothing(tmp_path):
    """Teams' patients and forms are sensitive: MeshFu lets only a plugin that holds the patients permission itself
    read them or add a patient. Without it this plugin keeps its own list and Teams is not reached."""
    c = start(tmp_path, optional=[])
    try:
        with pytest.raises(Exception):
            c.app.state.phost.ctxs[PID].use("teams.patients")
        assert c.cas._teams("patients") is None and c.cas._teams("patient_add", tag="T1", color="red", via="tak-casualty") is None
        assert c.tm.patients(c.tm.current()["id"]) == [] if c.tm.current() else True
    finally:
        c.__exit__(None, None, None)
