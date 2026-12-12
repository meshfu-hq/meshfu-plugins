"""The Household plugin: a family plan seen only by its household, private notes sealed on disk, cards used once and
ended by a newer one, a street showing of each household only what it shares, weekend groups ending by themselves and
deleted later, and a household's or group's channel written into a free slot of a radio here (and taken off again)."""
import base64, threading, time

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

from household.server import cards

H = {"Authorization": "Bearer tok"}
OPTIONAL = ["radios:read", "radios:control"]
ADMIN = {"name": "api", "role": "admin"}
ANN, BOB, CID = {"name": "ann", "role": "viewer"}, {"name": "bob", "role": "viewer"}, {"name": "cid", "role": "viewer"}
BASE = "https://meshfu.example:8443"


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c0:
        assert c0.put("/api/plugins/v2/household", json={"enabled": True, "optional": OPTIONAL}, headers=H).json()["enabled"]
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        c.rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
        for _ in range(100):
            if (c.app.state.host.get(c.rid).status or {}).get("state") == "connected":
                break
            time.sleep(0.1)
        c.ctx = c.app.state.phost.ctxs["household"]
        c.h = c.ctx.household
        c.path = tmp_path
        yield c


def plan(c, who=ANN):
    h = c.h.house_add(who, {"name": "Smith household"})
    return c.h.house_save(who, h["id"], {
        "home": {"where": "12 Elm St", "lat": 44.26, "lon": -72.58}, "phone": "+1 802 555 0100",
        "meet": {"near": {"name": "Big maple at the corner"}, "neighborhood": {"name": "Library"}, "away": {"name": "Aunt May's", "where": "Montpelier"}},
        "call": [{"name": "Aunt May", "phone": "+1 802 555 0199", "note": "out of the area"}],
        "members": [{"name": "Ann", "kind": "adult", "takes": "radio, water", "notes": "Takes lisinopril 10 mg every morning"},
                    {"name": "Bob", "kind": "child", "takes": "jacket"}, {"name": "Rex", "kind": "pet", "takes": "leash"}],
        "notes": "Spare key with the neighbors", "settings": {"lang": "fr", "units": "metric"}})


def raw_db(c):
    return (c.path / "plugins" / "household" / "plugin.db").read_bytes() if (c.path / "plugins" / "household" / "plugin.db").exists() else \
        b"".join(p.read_bytes() for p in c.path.rglob("plugin.db*") if "household" in str(p))


def test_the_family_plan_is_seen_only_by_its_household_and_notes_are_sealed(client):
    c = client
    h = plan(c)
    assert [m["name"] for m in h["members"]] == ["Ann", "Bob", "Rex"] and h["members"][0]["notes"].startswith("Takes lisinopril")
    assert h["notes"] == "Spare key with the neighbors" and h["meet"]["away"]["name"] == "Aunt May's" and h["call"][0]["phone"] == "+1 802 555 0199"
    assert b"lisinopril" not in raw_db(c) and b"Spare key" not in raw_db(c)                   # sealed with MeshFu's own key on disk
    assert [x["id"] for x in c.h.view(ANN)["households"]] == [h["id"]]
    assert c.h.view(BOB)["households"] == []                                                    # not his
    with pytest.raises(Exception, match="not yours"):
        c.h.house_save(BOB, h["id"], {"name": "Mine now"})
    assert c.h.view(ADMIN)["households"][0]["members"][0]["notes"].startswith("Takes")          # administrators see all
    with pytest.raises(Exception, match="phone number"):
        c.h.house_save(ANN, h["id"], {"phone": "call me"})
    # the plan is kept as is where a part is left out; a person's notes stay when not sent again
    again = c.h.house_save(ANN, h["id"], {"members": [{k: v for k, v in m.items() if k != "notes"} for m in h["members"]]})
    assert again["members"][0]["notes"].startswith("Takes lisinopril")


def test_a_card_joins_once_and_a_newer_card_ends_it(client):
    c = client
    h = plan(c)
    bob_id = h["members"][1]["id"]
    card = c.h.card(ANN, h["id"], bob_id, BASE)
    assert card["url"].startswith(BASE + "/?join=") and card["url"].endswith("#plugin:household") and card["qr"].startswith("<svg")
    ch = card["channel"]
    assert ch["meshtastic"].startswith("https://meshtastic.org/e/?add=true#") and ch["meshcore"].startswith("meshcore://channel/add?name=")
    assert c.h.view(ANN)["households"][0]["members"][1]["card"]["used"] is False
    j = c.h.join(BOB, card["code"])
    assert j["kind"] == "household" and j["person"] == "Bob" and j["settings"] == {"lang": "fr", "units": "metric"} and j["channel"]["name"] == ch["name"]
    assert [x["id"] for x in c.h.view(BOB)["households"]] == [h["id"]]                         # Bob's account now belongs to it
    with pytest.raises(Exception, match="used already"):
        c.h.join(BOB, card["code"])                                                             # used once means once, also for him
    with pytest.raises(Exception, match="used already"):
        c.h.join(CID, card["code"])
    newer = c.h.card(ANN, h["id"], bob_id, BASE)
    with pytest.raises(Exception, match="replaced"):
        c.h.join(BOB, card["code"])
    body, mac = newer["code"].split(".")
    with pytest.raises(Exception, match="not one of this server's"):
        c.h.join(CID, body[:-2] + "xx." + mac)                                                  # changed by hand
    with pytest.raises(Exception, match="not one of this server's"):
        c.h.join(CID, cards.sign(b"another server's key 0123456789", {"k": "h", "h": h["id"], "m": bob_id, "n": "x"}))
    assert c.h.view(CID)["households"] == []
    with pytest.raises(Exception, match="address of this MeshFu"):
        c.h.card(ANN, h["id"], bob_id, "javascript:alert(1)")


def test_channel_names():
    from household.server.household import channel_name
    assert channel_name("The Smiths") == "Smiths" and channel_name("Ski weekend 2027") == "Skiweekend2" and channel_name("Le Café") == "Cafe" and channel_name("!!") == "Home"


def test_a_new_household_key_ends_the_cards(client):
    c = client
    h = plan(c)
    card = c.h.card(ANN, h["id"], h["members"][1]["id"], BASE)
    old = card["channel"]["meshtastic"]
    h2 = c.h.channel_make(ANN, h["id"])
    assert h2["channel"]["meshtastic"] != old and h2["members"][1]["card"] is None
    with pytest.raises(Exception, match="replaced"):
        c.h.join(BOB, card["code"])


def test_a_street_shows_only_what_each_household_shares(client):
    c = client
    smith = plan(c)
    jones = c.h.house_add(BOB, {"name": "Jones"})
    c.h.house_save(BOB, jones["id"], {"home": {"lat": 44.2617, "lon": -72.5833}, "phone": "+1 802 555 0111"})
    st = c.h.street_add(ANN, {"name": "Elm Street"})
    with pytest.raises(Exception, match="in a household"):
        c.h.street_add(CID, {"name": "Nobody's street"})
    code = c.h.street_code(ANN, st["id"], BASE)
    c.h.street_join(ANN, code["code"], smith["id"])
    assert c.h.join(BOB, code["code"])["kind"] == "street"
    c.h.street_join(BOB, code["code"], jones["id"])
    c.h.street_entry(BOB, st["id"], jones["id"], {"offers": ["generator", "made up"], "needs": ["oxygen"], "needs_text": "Dad uses oxygen at night"})
    view = c.h.street_view(ANN, c.h._street(st["id"]))
    j = next(r for r in view["households"] if r["id"] == jones["id"])
    assert j["offers"] == [] and j["needs"] == [] and j["needs_text"] == "" and j["phone"] == "" and j["lat"] is None   # the defaults share nothing
    c.h.street_entry(BOB, st["id"], jones["id"], {"share": {"offers": True, "needs": False, "where": "none", "phone": False}})
    j = next(r for r in c.h.street_view(ANN, c.h._street(st["id"]))["households"] if r["id"] == jones["id"])
    assert j["offers"] == ["generator"] and j["needs"] == []
    mine = next(r for r in view["households"] if r["id"] == smith["id"])
    assert mine["mine"] and mine["lat"] == 44.26                                                # its own household in full
    c.h.street_entry(BOB, st["id"], jones["id"], {"share": {"offers": True, "needs": True, "where": "near", "phone": True}, "status": "help"})
    j = next(r for r in c.h.street_view(ANN, c.h._street(st["id"]))["households"] if r["id"] == jones["id"])
    assert j["needs"] == ["oxygen"] and j["phone"] == "+1 802 555 0111" and j["rough"] and (j["lat"], j["lon"]) == (44.26, -72.585)
    assert c.h.street_view(ANN, c.h._street(st["id"]))["help"] == 1
    assert c.h.view(CID)["streets"] == []                                                       # outsiders see nothing of it
    c.h.street_leave(BOB, st["id"], jones["id"])
    assert c.h.view(BOB)["streets"] == []
    with pytest.raises(Exception, match="Only whoever started"):
        c.h.street_leave(BOB, st["id"], None)
    assert c.h.street_leave(ANN, st["id"], None)["removed"] == st["id"]


def test_a_weekend_group_ends_by_itself_and_is_deleted_later(client):
    c = client
    now = time.time()
    g = c.h.group_add(ANN, {"name": "Ski weekend", "ends": now + 3600, "keep_days": 1, "meet": {"name": "Base lodge", "lat": 44.53, "lon": -72.78, "t": now + 1800}})
    assert g["channel"]["meshtastic"].startswith("https://meshtastic.org/e/?add=true#") and g["meet"]["name"] == "Base lodge"
    with pytest.raises(Exception, match="at most"):
        c.h.group_add(ANN, {"name": "Too long", "ends": now + 40 * 86400})
    code = c.h.group_code(ANN, g["id"], BASE)
    assert c.h.join(BOB, code["code"])["kind"] == "group"
    assert [x["id"] for x in c.h.view(BOB)["groups"]] == [g["id"]] and c.h.view(CID)["groups"] == []
    with pytest.raises(Exception, match="Only whoever made"):
        c.h.group_save(BOB, g["id"], {"name": "Bob's now"})
    c.portal.call(c.h.tick, now + 3601)
    ended = c.h.view(ANN)["groups"][0]
    assert ended["state"] == "ended" and ended["channel"] is None
    with pytest.raises(Exception, match="ended"):
        c.h.join(CID, code["code"])
    c.portal.call(c.h.tick, now + 3600 + 0.5 * 86400)
    assert len(c.h.view(ANN)["groups"]) == 1
    c.portal.call(c.h.tick, time.time() + 86400 + 60)
    assert c.h.view(ANN)["groups"] == [] and c.h._get("groups", g["id"]) is None                 # deleted after the day chosen


def test_a_radio_here_gets_the_channel_in_a_free_slot_and_a_group_takes_it_off(client):
    c = client
    h = plan(c)
    c.h.channel_make(ANN, h["id"], "Smiths")
    assert c.h.view(ANN)["radios"][0]["id"] == c.rid
    used = {x["index"] for x in c.app.state.radios.channels(c.rid)}
    free = [i for i in range(1, 8) if i not in used]
    out = c.portal.call(c.h.radio_setup, ANN, c.rid, h["id"], None, None)
    assert (out["channel"], out["slot"], out["named"]) == ("Smiths", free[0], "")                # the first free slot, never the primary
    names = [x["name"] for x in c.app.state.radios.channels(c.rid)]
    assert "Smiths" in names                                                                    # MeshFu's own list knows it at once
    with pytest.raises(Exception, match="already has"):
        c.portal.call(c.h.radio_setup, ANN, c.rid, h["id"], None, None)
    g = c.h.group_add(ANN, {"name": "Fair", "ends": time.time() + 3600, "channel_name": "Fair"})
    assert c.portal.call(c.h.radio_setup, ANN, c.rid, None, g["id"], None)["slot"] == free[1]
    with pytest.raises(Exception, match="Only whoever made"):
        c.portal.call(c.h.radio_setup, BOB, c.rid, None, g["id"], None)
    c.portal.call(c.h.group_end, ANN, g["id"])
    names = [x["name"] for x in c.app.state.radios.channels(c.rid)]
    assert "Fair" not in names and "Smiths" in names                                            # the group's channel is taken off, the household's stays


def test_routes(client):
    c = client
    v = c.get("/api/household", headers=H).json()
    assert v["households"] == [] and v["me"]["role"] == "admin" and "generator" in v["offers"]
    h = c.post("/api/household/households", json={"name": "Lodge", "join": True}, headers=H).json()
    assert c.put("/api/household/households/%s" % h["id"], json={"phone": "nope!"}, headers=H).status_code == 400
    r = c.post("/api/household/join", json={"code": "nonsense"}, headers=H)
    assert r.status_code == 400 and "not one of this server's" in r.json()["detail"]
    assert c.get("/api/household", headers=H).json()["all"][0]["name"] == "Lodge"


def test_an_account_taken_out_cannot_come_back_with_its_old_card(client):
    c = client
    h = plan(c)
    card = c.h.card(ANN, h["id"], h["members"][1]["id"], BASE)
    c.h.join(BOB, card["code"])
    c.h.accounts_set(ADMIN, h["id"], ["ann"])                                                   # an administrator takes bob out
    assert c.h.view(BOB)["households"] == [] and c.h._get("households", h["id"])["members"][1]["account"] == ""
    with pytest.raises(Exception):
        c.h.join(BOB, card["code"])
    assert c.h.view(BOB)["households"] == []


def test_a_card_is_used_once_under_two_requests_at_once(client):
    c = client
    h = plan(c)
    card = c.h.card(ANN, h["id"], h["members"][1]["id"], BASE)
    real = c.h._get

    def slow(table, key):                                                                       # widen the gap between read and write
        out = real(table, key)
        if table == "households":
            time.sleep(0.2)
        return out
    c.h._get = slow
    done, errors, go = [], [], threading.Barrier(2)

    def open_it(who):
        go.wait()
        try:
            done.append(c.h.join(who, card["code"]))
        except Exception as e:
            errors.append(str(e))
    ts = [threading.Thread(target=open_it, args=(w,)) for w in (BOB, CID)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    c.h._get = real
    assert len(done) == 1 and len(errors) == 1 and "used already" in errors[0]
    assert len([a for a in c.h._get("households", h["id"])["accounts"] if a in ("bob", "cid")]) == 1


def test_a_group_code_works_until_the_group_ends_even_when_the_end_is_moved(client):
    c = client
    now = time.time()
    g = c.h.group_add(ANN, {"name": "Fair", "ends": now + 3600})
    code = c.h.group_code(ANN, g["id"], BASE)["code"]
    c.h.group_save(ANN, g["id"], {"ends": now + 2 * 86400})
    assert cards.read(c.h._secret(), code, now=now + 7200) is not None                           # after the first end, still good
    assert c.h.join(BOB, code)["kind"] == "group"


def test_radios_need_both_permissions(client):
    c = client
    c.ctx.granted = lambda: ["map:draw", "radios:control"]
    v = c.h.view(ANN)
    assert v["radios"] == [] and v["radios_missing"] == ["radios:read"]
