"""Teams and incidents: the short forms, the board, the forms of an incident, triage kept private and deleted with the
incident, and what is heard over the mesh only on the radios and channels chosen."""
import time

from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

import importlib.util, os, sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("teams_forms", os.path.join(HERE, "server", "forms.py"))
F = importlib.util.module_from_spec(spec)
spec.loader.exec_module(F)

H = {"Authorization": "Bearer tok"}
ALL = ("positions:read", "messages:read", "messages:send?rate=lora:20/h,hf:6/h,ip:120/h,other:20/h", "contacts:read", "incidents:read")


def start(path, optional=ALL, before=None):
    with TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok"))) as c0:
        if before:
            before(c0)
        assert c0.put("/api/plugins/v2/teams", json={"enabled": True, "optional": list(optional)}, headers=H).json()["enabled"]
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    return c, c.app.state.phost.ctxs["teams"].teams


def wait(cond, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


# ---- the short forms
def test_ics213_lines_split_and_join():
    one = F.form_lines(7, "Operations", "Division A", "Water", "Need 20 cases at staging")
    assert one == ["ICS213 #7 TO:Operations|FR:Division A|SU:Water|Need 20 cases at staging"]
    long = "Need twenty cases of water at the staging area by fourteen hundred, and a second pallet for the shelter at the school. " * 2
    lines = F.form_lines(8, "Logistics", "Division B | north", "Water and more", long, size=120)
    assert len(lines) > 1 and all(len(x.encode()) <= 120 for x in lines) and lines[0].startswith("ICS213 #8 1/%d TO:Logistics|FR:Division B / north|" % len(lines))
    parts = {}
    for x in lines:
        p = F.parse_form(x)
        parts[p["part"]] = p["text"]
        assert p["number"] == 8 and p["parts"] == len(lines)
    got = F.form_fields(F.join_parts(parts))
    assert got["to"] == "Logistics" and got["from"] == "Division B / north" and got["subject"] == "Water and more"
    assert got["message"].split() == long.split()
    assert F.parse_form(F.reply_line(8, "Sending at 1330", "Logistics")) == {"number": 8, "reply": "Sending at 1330", "by": "Logistics"}
    assert F.parse_form("hello") is None and F.parse_form("ICS213 #3 4/2 x") is None
    assert len(F.split_bytes("é" * 100, 15)[0].encode()) <= 15                              # never half a character


def test_triage_and_status_lines():
    line = F.triage_line("a-123", "Red", 44.260123, -72.575412, "North lot | by the bus", "Central hospital")
    assert line == "TRIAGE A-123 RED|@44.26012,-72.57541|AT:North lot / by the bus|TO:Central hospital"
    assert F.parse_triage(line) == {"tag": "A-123", "color": "red", "lat": 44.26012, "lon": -72.57541, "where": "North lot / by the bus", "to": "Central hospital"}
    assert F.parse_triage("TRIAGE B7 green") == {"tag": "B7", "color": "green", "lat": None, "lon": None, "where": "", "to": ""}
    assert F.parse_triage("TRIAGE B7 PURPLE") is None
    for bad in (("", "red"), ("x y", "red"), ("A1", "blue")):
        try:
            F.triage_line(*bad)
            raise AssertionError(bad)
        except F.FormError:
            pass
    assert F.parse_status("status deployed Division A") == {"status": "deployed", "note": "Division A"}
    assert F.parse_status("ST AV") == {"status": "available", "note": ""}
    assert F.parse_status("STATUS out of service flat tire") == {"status": "out", "note": "flat tire"}
    assert F.parse_status("check in all well") == {"checkin": True, "note": "all well"}
    assert F.parse_status("status report follows") is None and F.parse_status("hello") is None


def test_plan_rows_from_a_handheld_list():
    rows = F.rows_from_handhelds({"name": "County", "rows": [
        {"Location": "1", "Name": "RPT", "Frequency": "146.940000", "Duplex": "-", "Offset": "0.600000", "Tone": "Tone", "rToneFreq": "100.0", "Mode": "FM"},
        {"Location": "2", "Name": "SIMPLEX", "Frequency": "146.520000", "Duplex": "", "Offset": "0", "Tone": "TSQL", "cToneFreq": "88.5", "Mode": "NFM"},
        {"Location": "3", "Name": "WX", "Frequency": "162.550000", "Duplex": "off", "Offset": "0", "Tone": "", "Mode": "FM", "Comment": "NOAA"}]})
    assert rows[0]["rx"] == "146.9400 W" and rows[0]["tx"] == "146.3400 W" and rows[0]["tx_tone"] == "100.0" and rows[0]["rx_tone"] == ""
    assert rows[1]["rx"] == rows[1]["tx"] == "146.5200 N" and rows[1]["rx_tone"] == rows[1]["tx_tone"] == "88.5"
    assert rows[2]["tx"] == "" and rows[2]["remarks"] == "Receive only; NOAA" and all(r["mode"] == "A" for r in rows)


# ---- the plugin
def test_board_forms_log_and_private_triage(tmp_path):
    c, tm = start(tmp_path)
    try:
        v = c.get("/api/teams", headers=H).json()
        assert v["incident"] is None and v["can"]["send"] and v["conf"]["listen"] == {} and v["conf"]["map_triage"] is False
        assert c.post("/api/teams/forms", json={"message": "x"}, headers=H).status_code == 400          # no incident yet
        i = c.post("/api/teams/incidents", json={"name": "River flood", "period_from": "0600"}, headers=H).json()
        assert c.post("/api/teams/incidents", json={"name": "Another"}, headers=H).status_code == 400  # one at a time
        a = c.post("/api/teams/units", json={"name": "Medic 1", "kind": "vehicle", "nodes": [["dm1", "!demo0001"]]}, headers=H).json()
        assert a["status"] == "available"
        c.put("/api/teams/units/%d" % a["id"], json={"status": "deployed", "assignment": "Division A"}, headers=H)
        c.post("/api/teams/units/%d/checkin" % a["id"], json={"note": "on scene"}, headers=H)
        assert c.put("/api/teams/units/%d" % a["id"], json={"status": "lunch"}, headers=H).status_code == 400
        f = c.post("/api/teams/forms", json={"to": "Ops", "from": "Div A", "subject": "Water", "message": "Need 20 cases", "approved": {"name": "Kim"}}, headers=H).json()
        assert f["state"] == "draft" and f["number"] == 1
        assert c.get("/api/teams/forms/%d/lines" % f["id"], headers=H).json() == ["ICS213 #1 TO:Ops|FR:Div A|SU:Water|Need 20 cases"]
        p = c.post("/api/teams/patients", json={"tag": "a1", "color": "red", "where": "Bridge", "note": "adult, leg"}, headers=H).json()
        assert p["tag"] == "A1" and c.post("/api/teams/patients", json={"tag": "A1", "color": "green"}, headers=H).status_code == 400
        c.put("/api/teams/patients/%d" % p["id"], json={"color": "yellow", "dest": "Central hospital"}, headers=H)
        c.put("/api/teams/incidents/%d" % i["id"], json={"plan": {"rows": [{"zone": "Mesh", "ch": 0, "name": "LongFast", "mode": "D"}], "special": "Net at :00"},
                                                       "header": {"name": "Kim", "position": "Comms", "resources": [{"name": "Lee", "position": "Runner"}, {"name": ""}]}},
              headers=H)
        c.post("/api/teams/log", json={"text": "Briefing done"}, headers=H)
        v = c.get("/api/teams", headers=H).json()
        texts = [x["text"] for x in v["log"]]
        assert texts[0] == "Incident started: River flood" and "Medic 1: Deployed, Division A" in texts and "Medic 1 checked in: on scene" in texts
        # the log is read by viewers and kept after the close: it says that a patient was listed, never the tag, color or places
        assert "A patient was listed" in texts and "A patient's triage color was changed" in texts and "A patient was taken away" in texts
        assert not [t for t in texts if "A1" in t or "RED" in t or "YELLOW" in t or "Bridge" in t or "Central hospital" in t]
        assert texts[-1] == "Briefing done" and v["incident"]["plan"]["rows"][0]["name"] == "LongFast"
        assert v["incident"]["header"]["resources"] == [{"name": "Lee", "position": "Runner", "agency": ""}]
        auto = next(x for x in v["log"] if x["auto"])
        assert c.delete("/api/teams/log/%d" % auto["id"], headers=H).status_code == 400            # what MeshFu wrote stays
        assert c.get("/api/teams/patients.csv", headers=H).text.splitlines()[1].startswith("A1,yellow,Bridge")
        # closing deletes the patient records, keeps forms and log
        c.post("/api/teams/incidents/%d/close" % i["id"], headers=H)
        old = c.get("/api/teams/incidents/%d" % i["id"], headers=H).json()
        assert old["patients"] == [] and len(old["forms"]) == 1 and old["log"][-1]["text"] == "Incident closed; 1 patient records deleted"
        assert not [x for x in old["log"] if "A1" in x["text"] or "Central hospital" in x["text"]]
        assert c.get("/api/teams", headers=H).json()["incident"] is None
        assert c.get("/api/teams", headers=H).json()["units"][0]["name"] == "Medic 1"           # the board stays
    finally:
        c.__exit__(None, None, None)


def test_what_is_heard_over_the_mesh(tmp_path):
    c, tm = start(tmp_path)
    try:
        c.post("/api/teams/incidents", json={"name": "Search"}, headers=H)
        u = c.post("/api/teams/units", json={"name": "Team 2", "kind": "team", "nodes": [["r1", "!aa"]]}, headers=H).json()
        msg = lambda text, peer=None, channel=0, node="!aa", name="Alex": {"direction": "rx", "text": text, "peer": peer, "channel": None if peer else channel,
                                                                         "from_id": node, "from_name": name}
        # nothing is read until a radio and channel are chosen
        assert tm.heard("r1", msg("STATUS DEPLOYED Sector 4", peer="!aa")) is None
        assert tm.unit(u["id"])["status"] == "available"
        c.put("/api/teams/settings", json={"listen": {"r1": {"direct": True, "channels": [2]}}, "answer": True}, headers=H)
        assert tm.heard("r1", msg("STATUS DEPLOYED Sector 4", peer="!aa")) == "Status: Deployed."
        got = tm.unit(u["id"])
        assert got["status"] == "deployed" and got["assignment"] == "Sector 4" and got["checkin"]
        assert tm.heard("r1", msg("check in", peer="!aa")) == "Checked in."
        assert tm.heard("r1", msg("STATUS AVAILABLE", peer="!bb", node="!bb")) == "Your node is not on the status board."
        assert tm.heard("r1", msg("STATUS AVAILABLE", channel=5)) is None and tm.unit(u["id"])["status"] == "deployed"   # channel 5 not chosen
        # an ICS-213 in two parts on channel 2, then our own message answered
        lines = F.form_lines(4, "Base", "Team 2", "Found", "Found the hiker at the trail junction, walking out with us, ETA one hour. " * 2, size=100)
        assert len(lines) >= 2
        tm.heard("r1", msg(lines[0], channel=2))
        f = [x for x in tm.forms(tm.current()["id"]) if x["dir"] == "in"][0]
        assert f["state"] == "partial" and f["missing"]
        for x in lines[1:]:
            tm.heard("r1", msg(x, channel=2))
        f = [x for x in tm.forms(tm.current()["id"]) if x["dir"] == "in"][0]
        assert f["state"] == "received" and f["subject"] == "Found" and f["from_"] == "Team 2" and f["missing"] == []
        mine = c.post("/api/teams/forms", json={"to": "Team 2", "subject": "Return", "message": "Come back to base"}, headers=H).json()
        tm.heard("r1", msg("ICS213 #%d RE:On our way|BY:Team 2 lead" % mine["number"], channel=2))
        assert tm.form(mine["id"])["reply"] == "On our way" and tm.form(mine["id"])["state"] == "replied"
        # triage over the mesh: tag, color and places only
        tm.heard("r1", msg("TRIAGE C9 BLACK|AT:Ravine", channel=2))
        tm.heard("r1", msg("TRIAGE C9 BLACK|AT:Ravine|TO:Morgue", channel=2))
        tm.heard("r1", msg("TRIAGE C9 BLACK|@44.10000,-72.20000", channel=2))
        tm.heard("r1", msg("TRIAGE C9 BLACK", channel=2))                       # what a line leaves out stays
        ps = tm.patients(tm.current()["id"])
        assert len(ps) == 1 and ps[0]["tag"] == "C9" and ps[0]["dest"] == "Morgue" and ps[0]["via"] == "mesh"
        assert ps[0]["where_"] == "Ravine" and ps[0]["lat"] == 44.1
        texts = [x["text"] for x in tm.log(tm.current()["id"])]
        assert "Team 2: Deployed, Sector 4 (over the mesh)" in texts and "ICS-213 #4 received from Alex: Found" in texts
        assert "A patient was taken away (over the mesh)" in texts and not [t for t in texts if "C9" in t or "Morgue" in t or "Ravine" in t]
        # the triage layer stays empty until switched on, and then shows the tag and color only
        assert tm.triage_layer(None)["features"] == []
        c.put("/api/teams/settings", json={"map_triage": True}, headers=H)
        f = tm.triage_layer(None)["features"]
        assert len(f) == 1 and f[0]["properties"]["title"] == "Tag C9" and f[0]["properties"]["lines"] == ["BLACK"]
    finally:
        c.__exit__(None, None, None)


def test_sending_over_a_radio(tmp_path):
    c, tm = start(tmp_path)
    try:
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "t1", "options": {"period": 3600}}, headers=H).json()["id"]
        wait(lambda: next(r for r in c.get("/api/radios", headers=H).json() if r["id"] == rid)["status"]["state"] == "connected")
        c.get("/api/radios/%s/channels" % rid, headers=H)
        c.post("/api/teams/incidents", json={"name": "Drill"}, headers=H)
        f = c.post("/api/teams/forms", json={"to": "Ops", "from": "Base", "subject": "Test", "message": "Radio check"}, headers=H).json()
        out = c.post("/api/teams/forms/%d/send" % f["id"], json={"radio": rid, "channel": 0}, headers=H).json()
        assert out["state"] == "sent"
        sent = [m["text"] for m in c.get("/api/radios/%s/messages?channel=0" % rid, headers=H).json()]
        assert "ICS213 #1 TO:Ops|FR:Base|SU:Test|Radio check" in sent
        p = c.post("/api/teams/patients", json={"tag": "Z1", "color": "green", "note": "never sent"}, headers=H).json()
        chans = c.get("/api/radios/%s/channels" % rid, headers=H).json()
        open_ch = next((x["index"] for x in chans if x.get("used") and not x.get("private")), None)
        if open_ch is not None:
            r = c.post("/api/teams/patients/%d/send" % p["id"], json={"radio": rid, "channel": open_ch}, headers=H)
            assert r.status_code == 400 and "private" in r.json()["detail"]
        r = c.post("/api/teams/patients/%d/send" % p["id"], json={"radio": rid, "peer": "!demo0001"}, headers=H)
        assert r.status_code == 200
        sent = [m["text"] for m in c.get("/api/radios/%s/messages?peer=!demo0001" % rid, headers=H).json()]
        assert any(t.startswith("TRIAGE Z1 GREEN") and "never sent" not in t for t in sent)
        rows = c.get("/api/teams/plan-rows", headers=H).json()
        assert any(r["zone"] for r in rows) and all(r["mode"] == "D" for r in rows)
    finally:
        c.__exit__(None, None, None)


def test_without_its_optional_permissions(tmp_path):
    c, tm = start(tmp_path, optional=())
    try:
        v = c.get("/api/teams", headers=H).json()
        assert v["can"] == {"send": False, "hear": False, "contacts": False, "incidents": False, "positions": False}
        assert v["contacts"] == [] and v["reports"] == []
        c.post("/api/teams/incidents", json={"name": "Quiet"}, headers=H)
        f = c.post("/api/teams/forms", json={"message": "hello"}, headers=H).json()
        r = c.post("/api/teams/forms/%d/send" % f["id"], json={"radio": "x"}, headers=H)
        assert r.status_code == 400 and "permissions" in r.json()["detail"]
    finally:
        c.__exit__(None, None, None)


def test_heard_while_dark_is_still_recorded(tmp_path):
    c, tm = start(tmp_path)
    try:
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "t2", "options": {"period": 3600}}, headers=H).json()["id"]
        wait(lambda: next(r for r in c.get("/api/radios", headers=H).json() if r["id"] == rid)["status"]["state"] == "connected")
        c.post("/api/teams/incidents", json={"name": "Quiet op"}, headers=H)
        c.put("/api/teams/settings", json={"listen": {rid: {"direct": False, "channels": [0]}}}, headers=H)
        assert c.post("/api/dark", json={"on": True}, headers=H).status_code == 200
        c.portal.call(c.app.state.radios.record, rid, {"t": time.time(), "dir": "rx", "src": "!c9", "dst": "^all", "channel": 0, "kind": "text",
                                                       "facts": [{"fact": "message", "direction": "rx", "from_id": "!c9", "from_name": "Team 9", "channel": 0, "text": "TRIAGE C9 RED|AT:Ravine"}]})
        ps = wait(lambda: tm.patients(tm.current()["id"]))
        assert ps[0]["tag"] == "C9" and ps[0]["color"] == "red"
        c.post("/api/dark", json={"on": False}, headers=H)
    finally:
        c.__exit__(None, None, None)


def test_patient_csv_never_runs_as_a_formula(tmp_path):
    c, tm = start(tmp_path)
    try:
        c.post("/api/teams/incidents", json={"name": "Flood"}, headers=H)
        c.post("/api/teams/patients", json={"tag": "B2", "color": "red", "where": "=HYPERLINK(1)", "dest": "@x", "note": "-2+3"}, headers=H)
        row = c.get("/api/teams/patients.csv", headers=H).text.splitlines()[1]
        assert row.startswith("B2,red,'=HYPERLINK(1),") and ",'@x,'-2+3," in row
    finally:
        c.__exit__(None, None, None)


def test_a_send_that_stops_partway_goes_on_with_the_rest(tmp_path, monkeypatch):
    c, tm = start(tmp_path)
    try:
        import asyncio
        c.post("/api/teams/incidents", json={"name": "Long"}, headers=H)
        c.put("/api/teams/settings", json={"part_bytes": 60}, headers=H)
        f = c.post("/api/teams/forms", json={"to": "Ops", "subject": "Long", "message": "Need water and blankets at the school shelter tonight. " * 3}, headers=H).json()
        n = len(tm.lines_of(f["id"]))
        assert n >= 3
        sent, fail = [], {"at": 2}
        real_sleep = asyncio.sleep

        async def send(radio, text, channel=0, peer=None, account=None):
            if len(sent) + 1 == fail["at"]:
                fail["at"] = 0
                from meshfu.plugin_host.scopes import RateLimited
                raise RateLimited(60)
            sent.append(text)
        monkeypatch.setattr(tm.ctx, "send", send)
        monkeypatch.setattr(asyncio, "sleep", lambda s: real_sleep(0))
        r = c.post("/api/teams/forms/%d/send" % f["id"], json={"radio": "r1", "channel": 0}, headers=H)
        assert r.status_code >= 400 and len(sent) == 1 and tm.form(f["id"])["state"] == "draft"
        assert any("1 of %d parts sent" % n in x["text"] for x in tm.log(tm.current()["id"]))
        assert [x for x in tm.forms(tm.current()["id"]) if x["id"] == f["id"]][0]["sent_parts"] == [1]
        c.post("/api/teams/forms/%d/send" % f["id"], json={"radio": "r1", "channel": 0}, headers=H)
        assert len(sent) == n and len(set(sent)) == n and tm.form(f["id"])["state"] == "sent"     # each part once
    finally:
        c.__exit__(None, None, None)


# ---- what other plugins are offered (ctx.offer): reading the patients and the forms, and adding a patient
def offered(c, name):
    return c.app.state.phost.services[("teams", name)]


def test_other_plugins_read_the_patients_and_only_ever_add_one(tmp_path):
    c, tm = start(tmp_path)
    try:
        patients, add = offered(c, "patients"), offered(c, "patient_add")
        assert patients() == {"incident": None, "patients": []}
        assert add(tag="K1", color="red", via="tak-casualty") == {"ok": False, "error": "Start an incident first."}
        i = c.post("/api/teams/incidents", json={"name": "River flood"}, headers=H).json()
        mine = c.post("/api/teams/patients", json={"tag": "a1", "color": "red", "where": "Bridge", "note": "adult, leg"}, headers=H).json()
        # a tag a person entered: refused, and the row stays exactly as it was
        out = add(tag="a1", color="green", lat=44.5, lon=-72.5, where="Elsewhere", note="other words", by="TAK device Alpha", via="tak-casualty")
        assert out == {"ok": False, "error": "Tag A1 is on the list already."} and tm.patient(mine["id"]) == mine
        # a new tag: one new row, with who added it and how
        out = add(tag="k1", color="Yellow", lat=44.5, lon=-72.5, where="North lot", note="from a report", by="TAK device Alpha", via="tak-casualty")
        assert out["ok"] and out["incident"] == i["id"]
        p = out["patient"]
        assert (p["tag"], p["color"], p["lat"], p["lon"], p["where"], p["note"], p["via"], p["by"], p["dest"]) == ("K1", "yellow", 44.5, -72.5, "North lot", "from a report", "tak-casualty", "TAK device Alpha", "")
        # the same tag again, also from the plugin that added it: refused, nothing changed
        assert add(tag="K1", color="red", via="tak-casualty")["ok"] is False and tm.patient(p["id"])["color"] == "yellow" and tm.patient(p["id"])["changed"] == p["changed"]
        for bad in ({"via": ""}, {"via": "page"}, {"via": "mesh"}, {"via": "Two Words"}, {"color": "purple"}, {"tag": "no good"}, {"lat": 91, "lon": 0}, {"lat": "x", "lon": "y"}):
            assert add(**dict({"tag": "K2", "color": "red", "via": "tak-casualty"}, **bad))["ok"] is False
        got = patients()
        assert got["incident"] == {"id": i["id"], "name": "River flood"} and [(x["tag"], x["color"], x["via"]) for x in got["patients"]] == [("A1", "red", "page"), ("K1", "yellow", "tak-casualty")]
        assert got["patients"][0]["note"] == "adult, leg" and got["patients"][0]["where"] == "Bridge" and got["patients"][1]["id"] == p["id"]
        # the page and the mesh work as before, also on a row a plugin added
        assert [x["tag"] for x in c.get("/api/teams", headers=H).json()["patients"]] == ["A1", "K1"]
        assert c.put("/api/teams/patients/%d" % p["id"], json={"color": "green"}, headers=H).json()["color"] == "green"
        texts = [x["text"] for x in tm.log(i["id"])]
        assert texts.count("A patient was listed") == 2 and not [t for t in texts if "K1" in t or "North lot" in t]       # the log never has the tag or the place
        assert next(x for x in tm.log(i["id"]) if x["who"] == "TAK device Alpha")["text"] == "A patient was listed"
        c.post("/api/teams/incidents/%d/close" % i["id"], headers=H)
        assert patients() == {"incident": None, "patients": []} and add(tag="K3", color="red", via="tak-casualty")["ok"] is False
    finally:
        c.__exit__(None, None, None)


def test_other_plugins_read_the_forms_as_sheets(tmp_path):
    c, tm = start(tmp_path)
    try:
        forms, form = offered(c, "forms"), offered(c, "form")
        assert forms() == {"incident": None, "forms": []} and form(id="214") is None
        i = c.post("/api/teams/incidents", json={"name": "River flood", "period_from": "2026-12-11T06:00", "period_to": "2026-12-11T18:00"}, headers=H).json()
        f = c.post("/api/teams/forms", json={"to": "Ops", "from": "Div A", "subject": "Water", "message": "Need 20 cases\nat staging", "approved": {"name": "Kim", "position": "Lead"}}, headers=H).json()
        c.put("/api/teams/incidents/%d" % i["id"], json={"plan": {"rows": [{"zone": "Mesh", "ch": 0, "name": "LongFast", "mode": "D", "remarks": "Meshtastic, open"}], "special": "Net at :00", "prepared_by": "Lee"},
                                                       "header": {"name": "Kim", "position": "Comms", "agency": "County", "resources": [{"name": "Lee", "position": "Runner"}]}}, headers=H)
        c.post("/api/teams/patients", json={"tag": "A1", "color": "red", "where": "Bridge"}, headers=H)
        c.post("/api/teams/log", json={"text": "Briefing done"}, headers=H)
        got = forms()
        assert got["incident"] == {"id": i["id"], "name": "River flood", "closed": False}
        assert [(x["id"], x["kind"], x["title"], x["count"], x["state"]) for x in got["forms"]] == [("205", "ICS 205", "Incident Radio Communications Plan", 1, ""), ("214", "ICS 214", "Activity Log", 3, ""),
                                                                                                  ("213-%d" % f["id"], "ICS 213", "#1 Water", None, "draft")]
        # ICS 213: FEMA's boxes, the date and time on the clock asked for
        s = form(id="213-%d" % f["id"], tz=-300)
        box = {p["label"]: p.get("value") for p in s["parts"]}
        assert (s["kind"], s["title"], s["name"], s["landscape"], s["footer"], s["zone"]) == ("ICS 213", "GENERAL MESSAGE (ICS 213)", "ICS 213 #1 Water", False, "ICS 213 #1", "UTC-05:00")
        assert box["1. Incident Name (Optional):"] == "River flood" and box["2. To (Name and Position):"] == "Ops" and box["3. From (Name and Position):"] == "Div A" and box["4. Subject:"] == "Water"
        assert box["7. Message:"] == "Need 20 cases\nat staging" and "Name: Kim" in box["8. Approved by:"] and "Position/Title: Lead" in box["8. Approved by:"] and box["9. Reply:"] == ""
        assert (box["5. Date:"], box["6. Time:"]) == F._when(f["t"], -300) and F._when(86400 + 3600, -300) == ("1970-01-01", "2000") and F._when(None, 0) == ("", "")
        assert [F.zone_name(z) for z in (0, -300, 330, 840)] == ["UTC", "UTC-05:00", "UTC+05:30", "UTC+14:00"]
        # ICS 205: the radio plan as a table
        s = form(id="205")
        table = next(p for p in s["parts"] if "columns" in p)
        assert s["landscape"] and s["zone"] == "UTC" and len(table["columns"]) == 11 and table["columns"][3][0] == "Channel Name/Trunked Radio System Talkgroup"
        assert table["rows"] == [["Mesh", "0", "", "LongFast", "", "", "", "", "", "D", "Meshtastic, open"]]
        assert next(p for p in s["parts"] if p["label"] == "3. Operational Period:")["value"] == "Date From: 2026-12-11   Date To: 2026-12-11\nTime From: 0600   Time To: 1800"
        assert next(p for p in s["parts"] if p["label"] == "5. Special Instructions:")["value"] == "Net at :00" and "Name: Lee" in s["parts"][-1]["value"]
        # ICS 214: the log, which never has a patient's tag or place
        s = form(id="214", tz="not a number")
        tables = [p for p in s["parts"] if "columns" in p]
        assert tables[0]["rows"] == [["Lee", "Runner", ""]] and [r[1] for r in tables[1]["rows"]] == ["Incident started: River flood (api)", "A patient was listed (api)", "Briefing done (api)"]
        assert not [r for r in tables[1]["rows"] if "A1" in r[1] or "Bridge" in r[1]] and next(p for p in s["parts"] if p["label"] == "3. Name:")["value"] == "Kim"
        assert form(id="999") is None and form(id="213-9999") is None and form(id="213-x") is None and form(id=None) is None
        # after the close the newest incident's forms can still be read
        c.post("/api/teams/incidents/%d/close" % i["id"], headers=H)
        assert forms()["incident"]["closed"] is True and len(forms()["forms"]) == 3 and form(id="214")["parts"][-2]["rows"][-1][1].startswith("Incident closed")
    finally:
        c.__exit__(None, None, None)
