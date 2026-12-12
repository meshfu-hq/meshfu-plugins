"""How each feature type is shown: a USGS feature code (here 82010, a cemetery) hidden, coloured or given an icon,
and a whole kind for every source; hidden ones never sent; only an administrator changes them. Uses the made-up
Vermont sample of test_structures (a fire station, a school and a cemetery)."""
import io, zipfile

from fastapi.testclient import TestClient

from test_structures import H, client, gpkg, shapes  # noqa: F401  (client is a fixture)

VIEW = (-72.6, 44.1, -72.4, 44.3)


def _vermont(client, tmp_path):
    g = tmp_path / "vt.gpkg"
    gpkg(str(g))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(g, "STRUCT_Vermont_State_GPKG.gpkg")
    assert client.put("/api/structures/file?state=Vermont", content=buf.getvalue(), headers=H).status_code == 200


def test_a_feature_code_coloured_given_an_icon_and_hidden(client, tmp_path):
    _vermont(client, tmp_path)
    rows = {r["key"]: r for r in client.get("/api/structures/feature-types", headers=H).json()["rows"]}
    cem = rows["usgs:82010"]
    assert (cem["label"], cem["level"], cem["code"], cem["count"], cem["style"]) == ("Cemetery", "usgs", "82010", 1, {})
    assert rows["kind:fire"]["count"] == 1 and rows["kind:fire"]["level"] == "kind"
    before = shapes(client, "other", *VIEW)
    # every kind has an icon of its own to begin with, and a feature code its own where it has one: sent with the place
    assert [f["properties"]["title"] for f in before] == ["Hope Cemetery"] and before[0]["properties"]["icon"] == "🪦"
    assert cem["default_icon"] == "🪦" and rows["kind:fire"]["default_icon"] == "🚒" and rows["usgs:74026"]["default_icon"] == "🚒"
    assert all(r["default_icon"] for r in rows.values())                       # none is left without
    assert shapes(client, "emergency", *VIEW)[0]["properties"]["icon"] == "🚒"

    # another colour and icon: sent as the feature's properties
    r = client.put("/api/structures/feature-types", json={"key": "usgs:82010", "color": "#123ABC", "icon": "⭐"}, headers=H)
    assert r.status_code == 200, r.text
    assert {x["key"]: x for x in r.json()["rows"]}["usgs:82010"]["style"] == {"color": "#123abc", "icon": "⭐"}
    p = shapes(client, "other", *VIEW)[0]["properties"]
    assert (p["color"], p["icon"]) == ("#123abc", "⭐")
    # an icon stands by itself on the map; only a colour chosen on purpose puts a disc behind it
    assert p["icon_bg"] == "#123abc" and "icon_bg" not in before[0]["properties"] and "icon_bg" not in shapes(client, "emergency", *VIEW)[0]["properties"]

    # hidden: not sent at all; the kind's other places are untouched
    client.put("/api/structures/feature-types", json={"key": "usgs:82010", "hidden": True}, headers=H)
    assert shapes(client, "other", *VIEW) == []
    assert [f["properties"]["title"] for f in shapes(client, "emergency", *VIEW)] == ["Ridge Fire Station"]

    # back to the default
    assert client.put("/api/structures/feature-types", json={"key": "usgs:82010", "reset": True}, headers=H).status_code == 200
    p = shapes(client, "other", *VIEW)[0]["properties"]
    assert p["icon"] == "🪦" and p["color"] != "#123abc"                         # its own icon again
    audit = client.get("/api/audit", headers=H)
    if audit.status_code == 200:                                   # each change is in the audit log
        assert any("usgs:82010" in str(a) for a in audit.json() if isinstance(a, dict)) or "usgs:82010" in audit.text


def test_a_whole_kind_and_the_code_winning_over_it(client, tmp_path):
    _vermont(client, tmp_path)
    client.put("/api/structures/feature-types", json={"key": "kind:fire", "icon": "🚒", "color": "#aa0000"}, headers=H)
    p = shapes(client, "emergency", *VIEW)[0]["properties"]
    assert (p["icon"], p["color"]) == ("🚒", "#aa0000")
    client.put("/api/structures/feature-types", json={"key": "usgs:74026", "icon": "🔥"}, headers=H)        # the code's icon wins
    p = shapes(client, "emergency", *VIEW)[0]["properties"]
    assert (p["icon"], p["color"]) == ("🔥", "#aa0000")
    client.put("/api/structures/feature-types", json={"key": "kind:school", "hidden": True}, headers=H)
    assert shapes(client, "schools", *VIEW) == []


def test_only_an_administrator_changes_them_and_bad_values_are_refused(client, tmp_path):
    _vermont(client, tmp_path)
    for body in ({"key": "usgs:82010", "color": "red"}, {"key": "usgs:82010", "icon": "ab"}, {"key": "usgs:82010", "icon": "<b>"},
                 {"key": "kind:nonsense", "hidden": True}, {"key": "usgs:x", "hidden": True}):
        assert client.put("/api/structures/feature-types", json=body, headers=H).status_code == 400, body
    client.post("/api/accounts", json={"name": "vic", "role": "viewer", "password": "viewer pass"}, headers=H)
    v = TestClient(client.app)
    assert v.post("/api/login", json={"name": "vic", "password": "viewer pass"}).status_code == 200
    assert v.get("/api/structures/feature-types").status_code == 200                       # everyone sees the list
    assert v.put("/api/structures/feature-types", json={"key": "usgs:82010", "hidden": True}).status_code == 403
    assert len(shapes(client, "other", *VIEW)) == 1
