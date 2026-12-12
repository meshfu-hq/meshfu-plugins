"""Handheld radios plugin: CHIRP CSV lists, light editing, and (where CHIRP is installed) reading and writing
CHIRP's sample radio images in place of a radio and a cable."""
import importlib.util, os, shutil, time

import pytest
from fastapi.testclient import TestClient

from meshfu.api.app import create_app
from meshfu.config import Config
from conftest import plugin_module
HH = plugin_module("handhelds", "handhelds")
CSV_FORMAT, Handhelds, HandheldError, clean_row, parse_csv, to_csv = HH.CSV_FORMAT, HH.Handhelds, HH.HandheldError, HH.clean_row, HH.parse_csv, HH.to_csv
SAMPLES = HH.SAMPLES


def fetch(url, max_bytes):
    import urllib.request
    return urllib.request.urlopen(url, timeout=30).read(max_bytes + 1)


class switched_on:
    """A MeshFu with the Handheld radios plugin switched on (and restarted, as switching on a plugin with a server part needs)."""
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        with TestClient(create_app(Config(data_dir=str(self.path), demo=True, token="tok"))) as c:
            assert c.put("/api/plugins/v2/handhelds", json={"enabled": True, "optional": ["devices:serial"]}, headers=H).json()["enabled"]
        self.c = TestClient(create_app(Config(data_dir=str(self.path), demo=True, token="tok")))
        return self.c.__enter__()

    def __exit__(self, *a):
        return self.c.__exit__(*a)

H = {"Authorization": "Bearer tok"}
HERE = os.path.dirname(__file__)
CHIRP = importlib.util.find_spec("chirp") is not None and importlib.util.find_spec("chirp.drivers") is not None
CHIRP_CSV = """Location,Name,Frequency,Duplex,Offset,Tone,rToneFreq,cToneFreq,DtcsCode,DtcsPolarity,RxDtcsCode,CrossMode,Mode,TStep,Skip,Power,Comment,URCALL,RPT1CALL,RPT2CALL,DVCODE
0,CALL,146.520000,,0.000000,,88.5,88.5,023,NN,023,Tone->Tone,FM,5.00,,5.0W,National simplex,,,,
1,RPT1,147.150000,+,0.600000,Tone,100.0,100.0,023,NN,023,Tone->Tone,FM,5.00,,,,,,,
2,GMRS15,462.550000,+,5.000000,TSQL,141.3,141.3,023,NN,023,Tone->Tone,FM,12.50,S,,,,,,
"""


def test_csv_round_trip_and_checks():
    rows = parse_csv(CHIRP_CSV)
    assert [r["Name"] for r in rows] == ["CALL", "RPT1", "GMRS15"] and rows[1]["Duplex"] == "+" and rows[2]["Skip"] == "S"
    assert to_csv(rows).splitlines()[0] == ",".join(CSV_FORMAT)
    assert parse_csv(to_csv(rows)) == rows                                       # what we write reads back the same
    short = parse_csv("Location,Frequency,Name\n5,446.00625,PMR1\n")           # columns missing or in another order are filled in
    assert short[0]["Frequency"] == "446.006250" and short[0]["Mode"] == "FM" and short[0]["Location"] == "5"
    for bad, word in ((dict(rows[0], Frequency="abc"), "frequency"), (dict(rows[0], rToneFreq="99.9"), "CTCSS"), (dict(rows[0], Duplex="x"), "duplex"),
                      (dict(rows[0], Mode="LoRa"), "mode"), (dict(rows[0], DtcsCode="999"), "DCS"), (dict(rows[0], Location="-1"), "whole number")):
        with pytest.raises(HandheldError) as e:
            clean_row(bad)
        assert word in str(e.value), word
    with pytest.raises(HandheldError):
        parse_csv(CHIRP_CSV + "1,DUP,147.000000,,0,,88.5,88.5,023,NN,023,Tone->Tone,FM,5.00,,,,,,,\n")
    with pytest.raises(HandheldError):
        parse_csv("just,some,text\n1,2,3\n")


def test_lists_edit_and_history(tmp_path):
    h = Handhelds(str(tmp_path))
    made = h.import_csv("Family plan", CHIRP_CSV, "jo")
    assert made["channels"] == 3 and [x["name"] for x in h.lists()] == ["Family plan"]
    rows = made["rows"]
    rows[0]["Name"] = "SIMPLEX"
    rows.append(dict(rows[0], Location="7", Name="NEW", Frequency="146.55"))
    saved = h.save(made["id"], "Family plan v2", rows, "jo")
    assert saved["name"] == "Family plan v2" and [r["Location"] for r in saved["rows"]] == ["0", "1", "2", "7"] and saved["rows"][3]["Frequency"] == "146.550000"
    assert len(os.listdir(os.path.join(str(tmp_path), "lists", ".history"))) == 1      # the previous version is kept
    name, text = h.export_csv(made["id"])
    assert name == "Family plan v2" and "SIMPLEX" in text
    with pytest.raises(HandheldError):
        h.save(made["id"], "", rows)
    with pytest.raises(HandheldError):
        h.get("../../etc")
    assert h.delete(made["id"]) == []


def test_api_and_plugin_switch(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        assert c.get("/api/handhelds", headers=H).status_code == 404                  # off until switched on
    with switched_on(tmp_path) as c:
        v = c.get("/api/handhelds", headers=H).json()
        assert v["lists"] == [] and v["job"] == {"state": "idle"} and v["available"] == CHIRP
        made = c.post("/api/handhelds/lists", json={"name": "Club", "csv": CHIRP_CSV}, headers=H).json()
        assert made["channels"] == 3
        r = c.get("/api/handhelds/lists/%s.csv" % made["id"], headers=H)
        assert r.status_code == 200 and r.text.startswith("Location,Name,Frequency") and 'filename="Club.csv"' in r.headers["content-disposition"]
        bad = c.put("/api/handhelds/lists/%s" % made["id"], json={"name": "Club", "rows": [dict(made["rows"][0], Frequency="x")]}, headers=H)
        assert bad.status_code == 400 and "frequency" in bad.json()["detail"]
        if not CHIRP:
            assert c.get("/api/handhelds/models", headers=H).status_code == 400            # says CHIRP is missing instead of failing


def test_lists_belong_to_users_and_keep_an_order(tmp_path):
    with switched_on(tmp_path) as c:
        c.post("/api/accounts", json={"name": "vic", "role": "viewer", "password": "viewer pass"}, headers=H)
        a = c.post("/api/handhelds/lists", json={"name": "Admin list", "csv": CHIRP_CSV}, headers=H).json()
        v = TestClient(c.app)                                      # a second browser, same running server
        assert v.post("/api/login", json={"name": "vic", "password": "viewer pass"}).status_code == 200
        mine = v.post("/api/handhelds/lists", json={"name": "Vic's list", "rows": []}).json()        # any user keeps lists of their own
        assert mine["owner"] == "vic"
        assert v.put("/api/handhelds/lists/%s" % mine["id"], json={"name": "Vic's list", "rows": a["rows"][:1]}).status_code == 200
        assert v.put("/api/handhelds/lists/%s" % a["id"], json={"name": "taken", "rows": []}).status_code == 400    # not someone else's
        assert v.delete("/api/handhelds/lists/%s" % a["id"]).status_code == 400
        assert v.post("/api/handhelds/order", json={"ids": [mine["id"], a["id"]]}).status_code == 403         # ordering is for operators
        names = [x["name"] for x in c.get("/api/handhelds", headers=H).json()["lists"]]
        assert names == ["Admin list", "Vic's list"]                                                   # new lists go to the end
        out = c.post("/api/handhelds/order", json={"ids": [mine["id"], a["id"]]}, headers=H).json()["lists"]
        assert [x["name"] for x in out] == ["Vic's list", "Admin list"]
        assert c.put("/api/handhelds/lists/%s" % mine["id"], json={"name": "Vic's list", "rows": []}, headers=H).json()["owner"] == "vic"   # an operator's edit keeps the owner
        assert c.delete("/api/handhelds/lists/%s" % mine["id"], headers=H).status_code == 200


def wait_job(h, seconds=120):
    end = time.time() + seconds
    while time.time() < end and h.status()["state"] == "running":
        time.sleep(0.2)
    return h.status()


@pytest.mark.skipif(not CHIRP, reason="CHIRP (MeshFu's optional part handhelds) is not installed")
def test_read_and_write_a_sample_radio_image(tmp_path):
    h = Handhelds(str(tmp_path))
    ids = {m["id"] for m in h.models()}
    assert "Baofeng_UV-5R" in ids and "Baofeng_BF-888" in ids and not any(i.startswith("Generic") for i in ids)
    img = str(tmp_path / "uv5r.img")
    shutil.copy(os.path.join(SAMPLES, "Baofeng_UV-5R.img"), img)
    h.read("Baofeng_UV-5R", "", "From the radio", image=img)
    st = wait_job(h)
    assert st["state"] == "done", st
    got = h.get(st["result"]["list"])
    assert got["channels"] == st["result"]["channels"] and os.path.exists(os.path.join(str(tmp_path), "backups", st["result"]["backup"]))
    plan = h.import_csv("Plan", CHIRP_CSV)
    out_img = str(tmp_path / "uv5r-written.img")
    h.write(plan["id"], "Baofeng_UV-5R", "", image=img, image_out=out_img)
    st = wait_job(h)
    assert st["state"] == "done", st
    assert st["result"]["written"] == 3 and not st["result"]["problems"]
    h.read("Baofeng_UV-5R", "", "Check", image=out_img)                              # read the written image back
    st = wait_job(h)
    back = h.get(st["result"]["list"])["rows"]
    assert [(r["Location"], r["Frequency"], r["Duplex"], r["Tone"]) for r in back] == [("0", "146.520000", "", ""), ("1", "147.150000", "+", "Tone"), ("2", "462.550000", "+", "TSQL")]
    assert [b["model"] for b in h.backups()][:1] == ["Baofeng_UV-5R"]


@pytest.mark.skipif(not CHIRP, reason="CHIRP (MeshFu's optional part handhelds) is not installed")
def test_write_reports_channels_the_radio_cannot_take(tmp_path):
    h = Handhelds(str(tmp_path))
    img = str(tmp_path / "888.img")
    shutil.copy(os.path.join(SAMPLES, "Baofeng_BF-888.img"), img)
    plan = h.import_csv("Too much", CHIRP_CSV + "40,FAR,446.000000,,0.000000,,88.5,88.5,023,NN,023,Tone->Tone,FM,5.00,,,,,,,\n3,AIR,121.500000,,0.000000,,88.5,88.5,023,NN,023,Tone->Tone,AM,5.00,,,,,,,\n")
    h.write(plan["id"], "Baofeng_BF-888", "", image=img, image_out=str(tmp_path / "888-out.img"))
    st = wait_job(h)
    assert st["state"] == "done", st
    probs = {p["channel"]: p["problem"] for p in st["result"]["problems"]}
    assert 40 in probs and 3 in probs                                              # 16 channels only; no airband on a UHF radio


def test_channel_library(tmp_path):
    with switched_on(tmp_path) as c:
        blocks = {b["id"]: b for b in c.get("/api/handhelds/library", headers=H).json()["blocks"]}
        assert {"noaa", "frs", "gmrs", "gmrs-rpt", "murs", "ham-call", "marine", "air"} <= set(blocks)
        wx = blocks["noaa"]["rows"]
        assert [r["Frequency"] for r in wx][:2] == ["162.550000", "162.400000"] and all(r["Duplex"] == "off" for r in wx)     # receive only
        assert len(blocks["frs"]["rows"]) == 22 and blocks["frs"]["rows"][7]["Power"] == "0.5W" and blocks["frs"]["rows"][14]["Frequency"] == "462.550000"
        assert all(r["Duplex"] == "+" and r["Offset"] == "5.000000" for r in blocks["gmrs-rpt"]["rows"])
        assert [r["Frequency"] for r in blocks["murs"]["rows"]] == ["151.820000", "151.880000", "151.940000", "154.570000", "154.600000"]
        made = c.post("/api/handhelds/lists", json={"name": "With weather", "rows": wx}, headers=H).json()    # library rows save as they are
        assert made["channels"] == 7


def test_library_public_service_and_server_blocks(tmp_path):
    with switched_on(tmp_path) as c:
        blocks = {b["id"]: b for b in c.get("/api/handhelds/library", headers=H).json()["blocks"]}
        assert [r["Frequency"] for r in blocks["interop-vhf"]["rows"]] == ["155.752500", "151.137500", "154.452500", "158.737500", "159.472500"]
        assert [r["Frequency"] for r in blocks["coast-guard"]["rows"]][:2] == ["156.800000", "157.100000"]
        assert all(r["Duplex"] == "off" for k in ("interop-vhf", "interop-uhf", "coast-guard") for r in blocks[k]["rows"])   # listening only
        state = c.post("/api/handhelds/lists", json={"name": "County plan", "csv": CHIRP_CSV}, headers=H).json()
        out = c.post("/api/handhelds/library", json={"list": state["id"], "name": "Our county", "note": "From the county plan"}, headers=H).json()["blocks"]
        own = [b for b in out if b["custom"]]
        assert [b["name"] for b in own] == ["Our county"] and len(own[0]["rows"]) == 3
        assert c.delete("/api/handhelds/library/noaa", headers=H).status_code == 400                  # built-in blocks stay
        assert not [b for b in c.delete("/api/handhelds/library/%s" % own[0]["id"], headers=H).json()["blocks"] if b["custom"]]


@pytest.mark.skipif(not CHIRP, reason="CHIRP (MeshFu's optional part handhelds) is not installed")
def test_driver_pack_update_check_self_test_and_undo(tmp_path, monkeypatch):
    import hashlib, http.server, json as J, tarfile, threading
    import chirp as installed
    src = os.path.dirname(installed.__file__)
    site = tmp_path / "site"; site.mkdir()

    def publish(commit, date, corrupt=False):
        name = "chirp-%s.tar.gz" % commit[:7]
        with tarfile.open(site / name, "w:gz") as t:
            t.add(src, arcname="chirp", filter=lambda m: None if "/wxui" in m.name or "__pycache__" in m.name or "/locale" in m.name or "/share" in m.name else m)
        data = (site / name).read_bytes()
        (site / "manifest.json").write_text(J.dumps({"commit": commit, "date": date, "pack": name, "models": 537,
                                                       "sha256": "0" * 64 if corrupt else hashlib.sha256(data).hexdigest()}))

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lambda *a, **k: Quiet(*a, directory=str(site), **k))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(HH, "PACKS_URL", "http://127.0.0.1:%d/" % srv.server_address[1])
    monkeypatch.delenv("MESHFU_CHIRP_PACK", raising=False)                     # this test installs packs of its own
    try:
        h = Handhelds(str(tmp_path / "data"), fetch)
        assert h.drivers()["source"] == "built in"
        publish("a" * 40, "2099-01-01T00:00:00Z", corrupt=True)
        assert h.check_update()["newer"]
        h.update_drivers(); st = wait_job(h, 300)
        assert st["state"] == "failed" and "checksum" in st["error"] and h.drivers()["source"] == "built in"     # nothing changed
        publish("a" * 40, "2099-01-01T00:00:00Z")
        h.update_drivers(); st = wait_job(h, 300)
        assert st["state"] == "done" and st["result"]["updated"], st
        d = h.drivers()
        assert d["source"] == "pack" and d["commit"] == "a" * 40 and d["models"] > 100 and h.chirp_path().endswith("a" * 12)
        assert h.models() and h._run({"job": "models"})["chirp"] == h.chirp_path()              # the worker really uses the pack
        assert not h.check_update()["newer"]
        publish("b" * 40, "2099-02-01T00:00:00Z")
        h.update_drivers(); assert wait_job(h, 300)["state"] == "done"
        assert h.drivers()["commit"] == "b" * 40 and h.drivers()["previous"]["commit"] == "a" * 40
        assert h.undo_drivers()["commit"] == "a" * 40                                         # back to the one before
    finally:
        srv.shutdown()


@pytest.mark.skipif(not CHIRP, reason="CHIRP is not installed")
def test_open_an_image_the_model_read_from_the_file(tmp_path):
    """File > Open of a .img, as CHIRP does: no model is named; it is read from the image itself."""
    h = Handhelds(str(tmp_path))
    data = open(os.path.join(SAMPLES, "Baofeng_UV-5R.img"), "rb").read()
    h.open_image("From a friend", data, "jo")
    end = time.time() + 120
    while h.status()["state"] == "running" and time.time() < end:
        time.sleep(0.2)
    st = h.status()
    assert st["state"] == "done", st
    assert st["result"]["model"] == "Baofeng_UV-5R" and st["result"]["channels"] > 0
    assert h.get(st["result"]["list"])["name"] == "From a friend"
    assert any(b["file"] == st["result"]["backup"] for b in h.backups())                 # the image is kept with the saved copies
    with pytest.raises(HandheldError):
        h.open_image("x", b"")


def test_saved_copies_rotate_without_the_working_files(tmp_path):
    h = Handhelds(str(tmp_path))
    b = tmp_path / "backups"
    b.mkdir()
    for i in range(HH.KEEP_BACKUPS + 1):
        (b / ("20260101-0000%02d-Baofeng_UV-5R.img" % i)).write_bytes(b"x")
    (b / ".save-1a2b3c4d.img").write_bytes(b"result")                  # a Save as radio image result the page has not fetched yet
    old = b / ".open-00000000.img"
    old.write_bytes(b"left over")
    os.utime(old, (time.time() - 7200, time.time() - 7200))
    newest = h._backup_path("Baofeng_UV-5R")
    open(newest, "wb").write(b"x")
    h._note_backup(newest, "Baofeng_UV-5R", "test")
    assert (b / ".save-1a2b3c4d.img").exists() and not old.exists()
    assert len([f for f in os.listdir(b) if HH.BACKUP_NAME.fullmatch(f)]) == HH.KEEP_BACKUPS
    assert os.path.exists(newest)


def test_worker_time_limit_holds_when_it_prints_nothing(tmp_path, monkeypatch):
    silent = tmp_path / "silent.py"
    silent.write_text("import time\ntime.sleep(60)\n")
    monkeypatch.setattr(HH, "WORKER", str(silent))
    monkeypatch.delenv("MESHFU_CHIRP_PACK", raising=False)
    t0 = time.time()
    with pytest.raises(HandheldError, match="did not finish in 1 seconds"):
        Handhelds(str(tmp_path))._run({"job": "models"}, timeout=1)
    assert time.time() - t0 < 10


def test_lists_saved_at_once_all_stay_in_the_index(tmp_path):
    import threading
    h, errors = Handhelds(str(tmp_path)), []

    def one(i):
        try:
            h.save(None, "List %d" % i, [{"Location": 1, "Frequency": "146.52"}], "u")
        except Exception as e:
            errors.append(e)
    ts = [threading.Thread(target=one, args=(i,)) for i in range(12)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert errors == [] and sorted(x["name"] for x in h.lists()) == sorted("List %d" % i for i in range(12))
    assert not [f for f in os.listdir(tmp_path / "lists") if f.endswith(".new")]


def test_csv_bad_numbers_are_named(tmp_path):
    head = "Location,Name,Frequency,Offset,DtcsCode\n"
    with pytest.raises(HandheldError, match="Line 2: the frequency"):
        parse_csv(head + "1,A,abc,0,023\n")
    with pytest.raises(HandheldError, match="Channel 1: the frequency"):
        parse_csv(head + "1,A,nan,0,023\n")
    with pytest.raises(HandheldError, match="Channel 1: the offset"):
        parse_csv(head + "1,A,146.52,inf,023\n")
    with pytest.raises(HandheldError, match="Channel 1: abc is not a DCS code"):
        parse_csv(head + "1,A,146.52,0,abc\n")


def test_opened_image_not_left_behind_and_write_back_needs_a_port(tmp_path, monkeypatch):
    h = Handhelds(str(tmp_path))
    h.job = {"state": "running"}
    with pytest.raises(HandheldError, match="being programmed"):
        h.open_image("x", b"\0" * 100)
    assert not [f for f in os.listdir(tmp_path / "backups") if f.startswith(".open-")]
    h.job = None
    monkeypatch.setattr(h, "_run", lambda *a, **k: (_ for _ in ()).throw(HandheldError("Unknown radio image.")))
    h.open_image("x", b"\0" * 100)
    for _ in range(100):
        if h.status()["state"] != "running":
            break
        time.sleep(0.05)
    assert h.status()["state"] == "failed" and not [f for f in os.listdir(tmp_path / "backups") if f.startswith(".open-")]
    with pytest.raises(HandheldError, match="Choose the serial port"):
        h.restore("20260101-000000-Baofeng_UV-5R.img", "")
