"""Sensors to TAK: readings kept by MeshFu, shown as sensor markers on the TAK devices' maps. The nodes and readings
here are made up and stored the way a radio's packet stores them (the store's record_packet); the TAK devices are
stand-ins: plain connections on this machine that send and read the events a TAK app does. No radio and no internet."""
import importlib.util, os, socket, time
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config
from meshfu.plugin_host import scopes as S

H = {"Authorization": "Bearer tok"}
PID = "tak-sensors"
ALL = ["positions:read@all?precision=exact", "radios:read"]
REQUIRED = ["metrics:read", "nodes:read", "tak:write"]
RADIO = "sim1"                                       # a radio that exists only as the id its nodes and readings are kept under


def module():
    """The plugin's server part, loaded under a name of its own (for its plain functions)."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server", "__init__.py")
    spec = importlib.util.spec_from_file_location("mfp_tak_sensors_server", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = module()


# ---- stand-in TAK devices (as in MeshFu's own tests of its TAK server)
def sa(uid, callsign, lat=44.4, lon=-72.4):
    """A device's own position report, as ATAK sends it."""
    return ('<?xml version="1.0" encoding="UTF-8"?><event version="2.0" uid="%s" type="a-f-G-U-C" how="m-g" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2099-01-01T00:00:00Z">'
            '<point lat="%s" lon="%s" hae="400" ce="5" le="5"/><detail><takv os="34" version="5.2.0.6 (abc).1719" device="GOOGLE PIXEL 8" platform="ATAK-CIV"/>'
            '<contact endpoint="*:-1:stcp" callsign="%s"/><uid Droid="%s"/><__group role="Team Member" name="Cyan"/><status battery="87"/><track course="12.5" speed="1.2"/></detail></event>'
            % (uid, lat, lon, callsign, callsign)).encode()


class Device:
    def __init__(self, port):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.buf = b""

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
        out, self.buf = self.buf.split(b"</event>")[:-1], b""
        return out

    def close(self):
        self.s.close()


# ---- MeshFu with the plugin enabled
def start(path, optional=ALL, tak_port=None):
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    try:
        if tak_port:
            c.put("/api/plugins/takdevices", json={"enabled": True}, headers=H)
            assert "Listening" in c.put("/api/tak", json={"files": {"on": False}, "serve": {"on": True, "port": tak_port}}, headers=H).json()["note"]["serve"]
        assert c.put("/api/plugins/v2/" + PID, json={"enabled": True, "optional": optional}, headers=H).json()["enabled"]
        c.s = c.app.state.phost.ctxs[PID].sensors
    except Exception:
        c.__exit__(None, None, None)
        raise
    return c


@pytest.fixture
def mf(tmp_path):
    c = start(tmp_path)
    yield c
    c.__exit__(None, None, None)


@pytest.fixture
def server(tmp_path):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()        # a free port, asked of the system
    c = start(tmp_path, tak_port=port)
    c.port = port
    yield c
    c.put("/api/tak", json={"serve": {"on": False}}, headers=H)
    c.__exit__(None, None, None)


def hear(c, node, name=None, lat=None, lon=None, readings=None, ago=60, radio=RADIO, precision=32, **more):
    """A made-up node as a radio's packet would store it: who it is, where it is (if anywhere), what it measured and when."""
    now = time.time()
    facts = [dict({"fact": "node", "node_id": node}, **({"long_name": name, "short_name": name[:4].upper()} if name else {}), **more)]
    if lat is not None:
        facts.append({"fact": "position", "node_id": node, "lat": lat, "lon": lon, "alt": 250, "precision": precision})
    if readings:
        facts.append({"fact": "metric", "node_id": node, "values": readings, "t": now - ago})
    c.app.state.store.record_packet(radio, {"nolog": True, "t": now, "facts": facts})


def things(c):
    """What the plugin shows to TAK devices now, as MeshFu keeps it: {marker name: its event, parsed}."""
    out = {}
    for xml in c.app.state.tak.things.current():
        ev = ET.fromstring(xml)
        if ev.get("uid").startswith("meshfu-%s-" % PID):
            out[ev.find("detail/contact").get("callsign")] = ev
    return out


def lines(ev):
    return (ev.find("detail/remarks").text or "").split("\n")


def put(c, **body):
    r = c.put("/api/tak-sensors", json=body, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def rows(view):
    return {r["name"]: r for r in view["rows"]}


def test_readings_in_words_units_ages_and_names():
    assert [M.reading_text(k, v) for k, v in (("battery", 87), ("voltage", 4.12), ("temperature", 21.5), ("relative_humidity", 40), ("barometric_pressure", 1013.2),
                                             ("wind_speed", 5), ("wind_direction", 270), ("rain_total", 12.7), ("pm2_5", 8.24), ("temperature_2", -3.04))] == \
        ["87 %", "4.1 V", "21.5 °C", "40 %", "1013 hPa", "5 m/s", "270°", "12.7 mm", "8.2 µg/m³", "-3 °C"]
    assert [M.reading_text(k, v, "imperial") for k, v in (("temperature", 21.5), ("barometric_pressure", 1013.2), ("wind_speed", 5), ("rain_total", 12.7), ("tire_pressure", 220),
                                                         ("depth", 30), ("battery", 87), ("voltage", 4.12))] == ["70.7 °F", "29.92 inHg", "11.2 mph", "0.5 in", "31.9 psi", "11.8 in", "87 %", "4.1 V"]
    assert [M.reading_text("battery", 101), M.reading_text("battery_ok", 1), M.reading_text("battery_ok", 0), M.reading_text("battery_ok", 0.4)] == ["external power", "OK", "low", "40 %"]
    assert [M.reading_text("uptime_seconds", v) for v in (1800, 7200, 500000)] == ["30 min", "2 h", "6 d"]
    assert [M.label(k) for k in ("battery", "relative_humidity", "barometric_pressure", "temperature_2", "battery_ok", "something_new")] == \
        ["Battery", "Humidity", "Pressure", "Temperature 2", "Sensor battery", "Something new"]
    assert [M.unit("temperature"), M.unit("temperature", "imperial"), M.unit("temperature_2", "imperial"), M.unit("wind_gust", "imperial"), M.unit("uv_index")] == ["°C", "°F", "°F", "mph", ""]
    assert [M.ago(s) for s in (-20, 5, 59, 60, 179, 3599, 3600, 7300, 172799, 200000)] == ["just now", "just now", "just now", "1 min ago", "2 min ago", "59 min ago", "1 h ago", "2 h ago", "47 h ago", "2 d ago"]
    # the marker's name says what it is, whatever the node is called; and fits a TAK name
    assert M.marker_name("Hilltop") == "Hilltop sensor" and M.marker_name("Soil Sensor") == "Soil Sensor" and M.marker_name("") == "Unnamed sensor"
    assert len(M.marker_name("x" * 80)) == 60 and M.marker_name("x" * 80).endswith(" sensor") and M.marker_name("two\nlines\x01here") == "two lineshere sensor"
    # its id: the same each time, letters and digits only, another for another radio or node
    assert M.marker_id("r1", "!abc") == M.marker_id("r1", "!abc") != M.marker_id("r2", "!abc") and M.marker_id("r1", '=HYPERLINK("x")').isalnum() and len(M.marker_id("r1", "n" * 99)) == 25
    # what the permission's precision means, read from the grants alone (as MeshFu itself works it out)
    for text in ("exact", "50m", "1500m", "3km", "12km", "900km"):
        assert M.precision_bits(text) == S.precision_bits(text)
    assert M.position_bits(["nodes:read", "positions:read@all?precision=exact"], "r1") == 32 and M.position_bits(["nodes:read"], "r1") == 0
    assert M.position_bits(["positions:read?precision=3km", "positions:read@r1?precision=exact"], "r1") == 32 and M.position_bits(["positions:read?precision=3km", "positions:read@r1"], "r2") == 12
    assert M.within_m(32) == 0 and M.within_m(13) == 2881 and (M.far(2881, "metric"), M.far(2881, "imperial"), M.far(45, "metric"), M.far(45, "imperial")) == ("2.9 km", "1.8 mi", "45 m", "150 ft")
    assert "meshfu.plugin_host" not in open(M.__file__).read() and "import meshfu" not in open(M.__file__).read()      # it uses nothing of MeshFu but ctx


def test_nothing_is_shown_until_chosen(mf):
    hear(mf, "!00000a01", "Hilltop", 44.5, -72.5, {"battery": 87, "temperature": 21.5})
    asked, real = [], mf.s.ctx.metrics_latest
    mf.s.ctx.metrics_latest = lambda *a, **k: (asked.append(a), real(*a, **k))[1]
    try:
        v = mf.get("/api/tak-sensors", headers=H).json()
        assert v["conf"]["on"] is False and v["conf"]["radios"] == [] and v["conf"]["which"] == "all" and v["rows"] == [] and v["counts"]["shown"] == 0
        assert (v["conf"]["max_age_min"], v["conf"]["low_battery"], v["conf"]["refresh_min"], v["conf"]["most"], v["conf"]["units"], v["units"]) == (120, 20, 5, 200, "", "metric")
        assert v["conf"]["readings"] == ["temperature", "relative_humidity", "barometric_pressure"] and v["type"] == "a-n-G-E-S"      # battery and voltage only when chosen
        assert mf.s.refresh() == 0 and things(mf) == {} and asked == []                 # enabled as a plugin: nothing shown, no reading even looked at
        put(mf, on=True)                                                                # enabled, but no radio chosen yet
        assert things(mf) == {} and asked == []
        v = put(mf, on=False, radios=[RADIO])                                           # a radio chosen, but showing disabled
        assert things(mf) == {} and rows(v)["Hilltop"]["state"] == "off" and not rows(v)["Hilltop"].get("sent") and v["counts"] == dict(v["counts"], shown=0, waiting=1)
        asked.clear()
        assert mf.s.refresh() == 0 and asked == []                                      # the timer's refresh reads nothing while disabled
        v = put(mf, on=True)
        assert list(things(mf)) == ["Hilltop sensor"] and rows(v)["Hilltop"]["state"] == "shown" and v["counts"]["shown"] == 1 and asked
        v = put(mf, on=False)                                                           # disabled again: taken away
        assert things(mf) == {} and rows(v)["Hilltop"]["state"] == "off"
        put(mf, on=True)
        assert list(things(mf)) == ["Hilltop sensor"]
        assert put(mf, radios=[])["rows"] == [] and things(mf) == {}                    # its radio no longer chosen: taken away
    finally:
        del mf.s.ctx.metrics_latest


def test_the_marker_its_remarks_and_units(mf):
    hear(mf, "!00000a01", "Hilltop", 44.5, -72.5, {"battery": 87, "voltage": 4.12, "temperature": 21.5, "relative_humidity": 40, "barometric_pressure": 1013.2,
                                                    "wind_speed": 5, "snr": -7.5}, ago=185)
    v = put(mf, on=True, radios=[RADIO])
    ev = things(mf)["Hilltop sensor"]
    updated = "From MeshFu, radio sim1. Updated %s UTC." % time.strftime("%H:%M", time.gmtime(mf.s.at))
    assert lines(ev) == ["Temperature: 21.5 °C, 3 min ago", "Humidity: 40 %, 3 min ago", "Pressure: 1013 hPa, 3 min ago", updated]        # battery and voltage are not listed unless chosen
    # a neutral sensor at the node's own position, with its battery, under an id and a name that are not the mesh node's own marker
    pt = ev.find("point")
    assert ev.get("type") == "a-n-G-E-S" and ev.get("how") == "m-g" and (float(pt.get("lat")), float(pt.get("lon")), pt.get("hae"), pt.get("ce")) == (44.5, -72.5, "250.0", "9999999")
    assert ev.get("uid") == "meshfu-tak-sensors-" + M.marker_id(RADIO, "!00000a01") and ev.get("uid") != "meshfu-%s-00000a01" % RADIO
    assert ev.find("detail/status").get("battery") == "87" and ev.find("detail/contact").get("endpoint") is None            # shown, not something to write to
    # it lasts a little longer than the refresh (5 minutes), so it never lapses between two
    stamp = lambda t: time.mktime(time.strptime(t, "%Y-%m-%dT%H:%M:%SZ"))
    assert stamp(ev.get("stale")) - stamp(ev.get("time")) == 450 == v["stale_s"]
    row = rows(v)["Hilltop"]
    assert row["marker"] == "Hilltop sensor" and row["remarks"] == ev.find("detail/remarks").text and row["position"] == "exact" and row["battery"] == 87 and not row["low"]
    assert [r["text"] for r in row["readings"]] == ["21.5 °C", "40 %", "1013 hPa"] and "lat" not in row and row["radio"] == "sim1"
    assert {k["key"]: (k["unit"], k["nodes"]) for k in v["kinds"]}["wind_speed"] == ("m/s", 1) and [k["key"] for k in v["kinds"]][:3] == ["battery", "voltage", "temperature"]
    # battery and voltage chosen too: listed first, as the page orders them
    v = put(mf, readings=["temperature", "relative_humidity", "barometric_pressure", "voltage", "battery"])
    assert lines(things(mf)["Hilltop sensor"])[:5] == ["Battery: 87 %, 3 min ago", "Voltage: 4.1 V, 3 min ago", "Temperature: 21.5 °C, 3 min ago", "Humidity: 40 %, 3 min ago", "Pressure: 1013 hPa, 3 min ago"]
    assert [r["text"] for r in rows(v)["Hilltop"]["readings"]] == ["87 %", "4.1 V", "21.5 °C", "40 %", "1013 hPa"]
    # US units, other readings chosen, in the page's order whatever order they were sent in
    v = put(mf, units="imperial", readings=["snr", "wind_speed", "barometric_pressure", "temperature"])
    assert v["conf"]["readings"] == ["temperature", "barometric_pressure", "wind_speed", "snr"] and v["units"] == "imperial"
    assert lines(things(mf)["Hilltop sensor"])[:4] == ["Temperature: 70.7 °F, 3 min ago", "Pressure: 29.92 inHg, 3 min ago", "Wind: 11.2 mph, 3 min ago", "Signal to noise: -7.5 dB, 3 min ago"]
    assert {k["key"]: k["unit"] for k in v["kinds"]}["temperature"] == "°F"
    # a node with none of the chosen readings is no sensor; a refresh every 10 minutes lasts 15
    hear(mf, "!00000a02", "Relay", 44.6, -72.6, {"channel_utilization": 12})
    v = put(mf, refresh_min=10)
    assert list(things(mf)) == ["Hilltop sensor"] and "Relay" not in rows(v) and v["stale_s"] == 900
    ev = things(mf)["Hilltop sensor"]
    assert stamp(ev.get("stale")) - stamp(ev.get("time")) == 900
    # names from the mesh go in as text, whatever is in them
    hear(mf, "!00000a03", 'A <b>&"node"\x02', 44.7, -72.7, {"temperature": 1})
    put(mf)
    assert 'A <b>&"node" sensor' in things(mf)


def test_the_age_limit(mf):
    hear(mf, "!00000a01", "Hilltop", 44.5, -72.5, {"battery": 87}, ago=60)
    hear(mf, "!00000a01", readings={"temperature": 21.5}, ago=3 * 3600)                 # older than the 2 hours allowed
    hear(mf, "!00000a02", "Barn", 44.6, -72.6, {"temperature": 9}, ago=3 * 3600)         # nothing young enough at all
    hear(mf, "!00000a03", "Gate", 44.7, -72.7, {"temperature": 4}, ago=119 * 60)         # just inside
    v = put(mf, on=True, radios=[RADIO], readings=["battery", "temperature"])
    assert sorted(things(mf)) == ["Gate sensor", "Hilltop sensor"] and "Barn" not in rows(v)
    assert lines(things(mf)["Hilltop sensor"])[:-1] == ["Battery: 87 %, just now"] or lines(things(mf)["Hilltop sensor"])[:-1] == ["Battery: 87 %, 1 min ago"]
    assert lines(things(mf)["Gate sensor"])[0] == "Temperature: 4 °C, 1 h ago"
    v = put(mf, max_age_min=240)                                                        # four hours allowed: the older ones count again
    assert sorted(things(mf)) == ["Barn sensor", "Gate sensor", "Hilltop sensor"]
    assert lines(things(mf)["Hilltop sensor"])[1] == "Temperature: 21.5 °C, 3 h ago" and lines(things(mf)["Barn sensor"])[0] == "Temperature: 9 °C, 3 h ago"
    v = put(mf, max_age_min=30)
    assert sorted(things(mf)) == ["Hilltop sensor"] and list(rows(v)) == ["Hilltop"]


def test_low_battery(mf):
    hear(mf, "!00000b01", "Low", 44.51, -72.5, {"battery": 15})
    hear(mf, "!00000b02", "Edge", 44.52, -72.5, {"battery": 20})
    hear(mf, "!00000b03", "Mains", 44.53, -72.5, {"battery": 101})                       # Meshtastic's word for outside power
    hear(mf, "!00000b04", "Rain gauge", 44.54, -72.5, {"battery_ok": 0, "temperature": 3})
    hear(mf, "!00000b05", "Thermometer", 44.55, -72.5, {"battery_ok": 1, "temperature": 4})
    hear(mf, "!00000b06", "Probe", 44.56, -72.5, {"battery_ok": 0.1, "temperature": 5})
    hear(mf, "!00000b07", "Weak", 44.57, -72.5, {"battery": 12, "temperature": 6})
    put(mf, on=True, radios=[RADIO])
    t = things(mf)                                                                       # as it starts, the battery is no reading of its own: a low one is still said
    assert lines(t["Weak sensor"])[:2] == ["Low battery: 12 %.", "Temperature: 6 °C, 1 min ago"] and t["Weak sensor"].find("detail/status").get("battery") == "12"
    assert "Low sensor" not in t and "Edge sensor" not in t                              # nodes that report nothing but their battery are no sensors until it is chosen
    v = put(mf, readings=["battery", "temperature"])
    t = things(mf)
    assert lines(t["Low sensor"])[:2] == ["Low battery: 15 %.", "Battery: 15 %, 1 min ago"] and t["Low sensor"].find("detail/status").get("battery") == "15"
    assert lines(t["Edge sensor"])[0] == "Battery: 20 %, 1 min ago"                      # 20 is not below 20
    assert lines(t["Mains sensor"])[0] == "Battery: external power, 1 min ago" and t["Mains sensor"].find("detail/status") is None
    assert lines(t["Rain gauge sensor"])[:2] == ["Low battery.", "Temperature: 3 °C, 1 min ago"]                # the sensor itself says its battery is low
    assert lines(t["Thermometer sensor"])[0] == "Temperature: 4 °C, 1 min ago"
    assert lines(t["Probe sensor"])[0] == "Low battery: 10 %." and t["Probe sensor"].find("detail/status").get("battery") == "10"
    by = rows(v)
    assert [(n, by[n]["low"], by[n]["battery"], by[n]["battery_text"]) for n in ("Low", "Edge", "Mains", "Rain gauge", "Thermometer")] == \
        [("Low", True, 15, "15 %"), ("Edge", False, 20, "20 %"), ("Mains", False, None, "external power"), ("Rain gauge", True, None, "low"), ("Thermometer", False, None, "OK")]
    put(mf, low_battery=50)
    assert lines(things(mf)["Edge sensor"])[0] == "Low battery: 20 %."
    put(mf, low_battery=0)                                                               # never say it
    assert not [n for n, ev in things(mf).items() if "Low battery" in ev.find("detail/remarks").text]
    put(mf, low_battery=20, readings=["battery_ok", "temperature"])                      # the sensor's own word as a reading
    assert lines(things(mf)["Rain gauge sensor"])[:3] == ["Low battery.", "Temperature: 3 °C, 1 min ago", "Sensor battery: low, 1 min ago"]


def test_nodes_without_a_position_are_left_out_and_counted(mf):
    hear(mf, "!00000c01", "Hilltop", 44.5, -72.5, {"temperature": 21.5})
    hear(mf, "!00000c02", "Cellar", readings={"temperature": 8})
    hear(mf, "Acme-Tower-A-1234", "Acme-Tower A 1234", readings={"temperature": 2.5, "relative_humidity": 81, "battery_ok": 1}, role="sensor")      # a wireless sensor: it reports no position
    hear(mf, "!00000c04", "Nowhere", 0, 0, {"temperature": 1})                           # 0, 0 is a radio without a fix, not a place
    v = put(mf, on=True, radios=[RADIO])
    assert list(things(mf)) == ["Hilltop sensor"]
    assert v["counts"]["no_position"] == 3 and v["counts"]["shown"] == 1
    assert {n: (r["state"], r["position"]) for n, r in rows(v).items()} == {"Hilltop": ("shown", "exact"), "Cellar": ("no_position", None), "Acme-Tower A 1234": ("no_position", None),
                                                                           "Nowhere": ("no_position", None)}
    # an administrator places the wireless sensor by hand: shown there, and said so
    key = RADIO + "|Acme-Tower-A-1234"
    for bad in ({key: {"lat": 91, "lon": 0}}, {key: {"lat": "44.6", "lon": -72.6}}, {key: {"lat": 0, "lon": 0}}, {key: {"lat": 44.6}}, {key: [44.6, -72.6]}, {"no bar": {"lat": 1, "lon": 2}},
                {"bad radio|x": {"lat": 1, "lon": 2}}, [key]):
        assert mf.put("/api/tak-sensors", json={"places": bad}, headers=H).status_code == 400, bad
    v = put(mf, places={key: {"lat": 44.61234567, "lon": -72.6}})
    ev = things(mf)["Acme-Tower A 1234 sensor"]
    assert (float(ev.find("point").get("lat")), float(ev.find("point").get("lon")), ev.get("how"), ev.find("point").get("hae")) == (44.612346, -72.6, "h-e", "9999999")
    assert lines(ev)[:3] == ["Temperature: 2.5 °C, 1 min ago", "Humidity: 81 %, 1 min ago", "Position set by hand."]
    assert v["conf"]["places"] == {key: {"lat": 44.612346, "lon": -72.6}} and rows(v)["Acme-Tower A 1234"]["position"] == "hand" and v["counts"]["no_position"] == 2
    # a position the node itself reports is used before one set by hand
    put(mf, places={RADIO + "|!00000c01": {"lat": 10, "lon": 10}})
    assert float(things(mf)["Hilltop sensor"].find("point").get("lat")) == 44.5
    v = put(mf, places={key: None})                                                      # removed: not shown any more
    assert list(things(mf)) == ["Hilltop sensor"] and key not in v["conf"]["places"] and v["counts"]["no_position"] == 3
    # a node placed by hand stays in the list when nothing is heard of it any more, so its position can be found and removed
    v = put(mf, places={RADIO + "|gone-1": {"lat": 44.8, "lon": -72.8}})
    assert (rows(v)["gone-1"]["state"], rows(v)["gone-1"]["position"]) == ("old", "hand") and "gone-1 sensor" not in things(mf)
    assert "gone-1" not in rows(put(mf, places={RADIO + "|gone-1": None}))


def test_a_selected_list_the_marker_limit_and_what_is_no_longer_chosen(mf):
    for i, name in enumerate(("Alder", "Birch", "Cedar", "Dogwood")):
        hear(mf, "!00000d0%d" % i, name, 44.5 + i / 100, -72.5, {"temperature": 10 + i}, ago=60 + 60 * i)
    hear(mf, "!00000e01", "Elsewhere", 44.9, -72.9, {"temperature": 1}, radio="sim2")
    v = put(mf, on=True, radios=[RADIO])
    assert sorted(things(mf)) == ["Alder sensor", "Birch sensor", "Cedar sensor", "Dogwood sensor"] and [r["id"] for r in v["radios"]] == ["sim1", "sim2"]     # only the chosen radio's nodes
    # a list: only the selected ones; the others stay in the list on the page, to be selected
    v = put(mf, which="list", nodes=[RADIO + "|!00000d00", RADIO + "|!00000d02", RADIO + "|!00000d09"])
    assert sorted(things(mf)) == ["Alder sensor", "Cedar sensor"]
    assert {n: (r["state"], r["selected"]) for n, r in rows(v).items()} == {"Alder": ("shown", True), "Cedar": ("shown", True), "Birch": ("not_chosen", False), "Dogwood": ("not_chosen", False),
                                                                           "!00000d09": ("old", True)}       # selected, but nothing heard of it: listed, so it can be taken out
    assert v["counts"] == {"shown": 2, "no_position": 0, "not_chosen": 2, "over": 0, "old": 1, "waiting": 0}
    put(mf, nodes=[RADIO + "|!00000d00"])                                                # Cedar no longer selected: taken away
    assert list(things(mf)) == ["Alder sensor"]
    # every node again, with a marker limit of two: the two read most recently
    v = put(mf, which="all", most=2)
    assert sorted(things(mf)) == ["Alder sensor", "Birch sensor"] and v["counts"]["over"] == 2 and rows(v)["Dogwood"]["state"] == "over"
    put(mf, most=200, radios=[RADIO, "sim2"])
    assert len(things(mf)) == 5
    put(mf, radios=["sim2"])                                                             # the first radio no longer chosen
    assert list(things(mf)) == ["Elsewhere sensor"]


def test_positions_as_exactly_as_the_grant_allows(mf):
    hear(mf, "!00000f01", "Hilltop", 44.512345, -72.598765, {"temperature": 21.5})
    hear(mf, "!00000f02", "Coarse", 44.6, -72.6, {"temperature": 20}, precision=13)      # the mesh itself gave this one only roughly
    v = put(mf, on=True, radios=[RADIO])
    t = things(mf)
    assert (float(t["Hilltop sensor"].find("point").get("lat")), float(t["Hilltop sensor"].find("point").get("lon"))) == (44.512345, -72.598765)
    assert v["positions"] == {"how": "exact", "within": "", "allowed": True} and rows(v)["Hilltop"]["position"] == "exact" and "approximate" not in t["Hilltop sensor"].find("detail/remarks").text
    assert rows(v)["Coarse"]["position"] == "approximate" and lines(t["Coarse sensor"])[1] == "Position approximate: within about 2.9 km." and t["Coarse sensor"].find("point").get("ce") == "2881.0"
    # the administrator's grant makes positions coarser: the marker sits where MeshFu's own rule puts it, and says so
    host = mf.app.state.phost
    host.store.set_grants(PID, [(s, True, True) for s in REQUIRED] + [("positions:read@all?precision=3km", False, True), ("radios:read", False, True)])
    mf.s.refresh()
    v = mf.get("/api/tak-sensors", headers=H).json()
    ev = things(mf)["Hilltop sensor"]
    bits = S.precision_bits("3km")
    assert (float(ev.find("point").get("lat")), float(ev.find("point").get("lon"))) == S.blur(44.512345, -72.598765, bits) != (44.512345, -72.598765)
    assert lines(ev)[1] == "Position approximate: within about 5.8 km." and ev.find("point").get("ce") == "5762.0" and ev.find("point").get("hae") == "9999999"
    assert v["positions"] == {"how": "approximate", "within": "5.8 km", "allowed": True} and rows(v)["Hilltop"]["position"] == "approximate"
    put(mf, units="imperial")
    assert lines(things(mf)["Hilltop sensor"])[1] == "Position approximate: within about 3.6 mi."


def test_a_radio_of_meshfus_own_with_its_name(mf):
    """MeshFu's demo radio (it transmits nothing): the radio is offered by its name, and the marker names it."""
    rid = mf.post("/api/radios", json={"protocol": "demo", "conn": "x", "label": "Base camp", "options": {"period": 3600}}, headers=H).json()["id"]
    end = time.time() + 10
    while len(mf.get("/api/radios/%s/nodes" % rid, headers=H).json()) < 5 and time.time() < end:
        time.sleep(0.05)
    v = mf.get("/api/tak-sensors", headers=H).json()
    assert {"id": rid, "label": "Base camp"} in v["radios"] and v["names"] is True and v["rows"] == []
    hear(mf, "!demo0001", readings={"battery": 55, "temperature": 12.5}, radio=rid)      # a reading of the demo radio's first node, Alpha
    v = put(mf, on=True, radios=[rid])
    ev = things(mf)["Alpha sensor"]
    node = next(n for n in mf.get("/api/radios/%s/nodes" % rid, headers=H).json() if n["node_id"] == "!demo0001")
    assert (float(ev.find("point").get("lat")), float(ev.find("point").get("lon"))) == (node["lat"], node["lon"])
    assert lines(ev)[0] == "Temperature: 12.5 °C, 1 min ago" and lines(ev)[-1].startswith("From MeshFu, radio Base camp. Updated ") and ev.find("detail/status").get("battery") == "55"
    assert rows(v)["Alpha"]["radio"] == "Base camp" and [r["name"] for r in v["rows"]] == ["Alpha"]        # the other demo nodes have no readings: no sensors
    assert ev.get("uid") != "meshfu-%s-demo0001" % rid                                   # not the id of MeshFu's own marker for that node


def test_without_the_optional_permissions(tmp_path):
    c = start(tmp_path, optional=[])
    try:
        hear(c, "!00000f01", "Hilltop", 44.5, -72.5, {"temperature": 21.5})
        hear(c, "!00000f02", "Barn", 44.6, -72.6, {"temperature": 9})
        v = put(c, on=True, radios=[RADIO])
        assert things(c) == {} and v["positions"] == {"how": "none", "within": "", "allowed": False} and v["counts"]["no_position"] == 2 and v["names"] is False
        assert v["radios"] == [{"id": "sim1", "label": "sim1"}]                           # no radios:read: the radios are known by their ids
        v = put(c, places={RADIO + "|!00000f02": {"lat": 44.6, "lon": -72.6}})            # only what was placed by hand is shown
        assert list(things(c)) == ["Barn sensor"] and "Position set by hand." in lines(things(c)["Barn sensor"])
        assert not [a for a in c.app.state.store.audit_list(500) if a["what"] == "permission denied"]       # it never asked for what it was not allowed
    finally:
        c.__exit__(None, None, None)


def test_settings_are_checked_and_kept_to_their_roles(mf):
    hear(mf, "!00000a01", "Hilltop", 44.5, -72.5, {"temperature": 21.5})
    put(mf, radios=[RADIO], most=50)
    for bad in ({"on": "yes"}, {"on": 1}, {"radios": "sim1"}, {"radios": ["bad radio!"]}, {"radios": ["r%d" % i for i in range(51)]}, {"radios": [7]}, {"which": "some"},
                {"nodes": ["sim1"]}, {"nodes": ["sim1|" + "n" * 101]}, {"nodes": ["sim1|a\x00b"]}, {"nodes": ["sim1|n%d" % i for i in range(501)]}, {"nodes": "sim1|n"},
                {"readings": ["Temperature"]}, {"readings": ["a b"]}, {"readings": ["k%d" % i for i in range(61)]}, {"readings": "temperature"},
                {"max_age_min": 4}, {"max_age_min": 10081}, {"max_age_min": "120"}, {"max_age_min": 12.5}, {"max_age_min": True}, {"units": "si"},
                {"low_battery": -1}, {"low_battery": 101}, {"refresh_min": 0}, {"refresh_min": 61}, {"most": 0}, {"most": 1001}, {"most": None},
                {"places": {"sim1|n": {"lat": 100, "lon": 0}}}, {"color": "red"}, {"on": True, "most": 5000}):
        r = mf.put("/api/tak-sensors", json=bad, headers=H)
        assert r.status_code == 400 and r.json()["detail"], bad
    said = lambda body: mf.put("/api/tak-sensors", json=body, headers=H).json()["detail"]
    assert said({"most": 0}) == "The marker limit is a number from 1 to 1000." and said({"max_age_min": 4}) == "Enter a reading age from 5 minutes to 7 days."
    assert said({"on": "yes"}) == "Enabled must be true or false." and said({"places": {"no bar": {"lat": 1, "lon": 2}}}) == "Choose a node from the list to set its position."
    assert said({"low_battery": 101}) == "The low battery level is 0 to 100 percent." and said({"refresh_min": 0}) == "Markers are refreshed every 1 to 60 minutes."
    assert said({"color": "red"}) == "Unknown setting: color." and said({"places": {"sim1|n": {"lat": 100, "lon": 0}}}) == "A position is a latitude from -90 to 90 and a longitude from -180 to 180."
    v = mf.get("/api/tak-sensors", headers=H).json()
    assert v["conf"]["on"] is False and v["conf"]["most"] == 50 and v["conf"]["radios"] == [RADIO] and things(mf) == {}          # a refused change changes nothing, not even its good half
    assert mf.put("/api/tak-sensors", json=["on"], headers=H).status_code == 422
    assert put(mf, radios=[RADIO, RADIO], readings=["temperature", "temperature"], nodes=["sim1|a", "sim1|a"])["conf"]["radios"] == [RADIO]
    # reading for viewers, refreshing for operators, settings for administrators
    mf.post("/api/accounts", json={"name": "vic", "role": "viewer", "password": "viewer pass"}, headers=H)
    mf.post("/api/accounts", json={"name": "amy", "role": "operator", "password": "a long password"}, headers=H)
    put(mf, on=True, places={RADIO + "|!0000zz": {"lat": 44.654321, "lon": -72.654321}})
    vic, amy, nobody = TestClient(mf.app), TestClient(mf.app), TestClient(mf.app)
    assert vic.post("/api/login", json={"name": "vic", "password": "viewer pass"}).status_code == 200 and amy.post("/api/login", json={"name": "amy", "password": "a long password"}).status_code == 200
    seen = vic.get("/api/tak-sensors").json()
    assert rows(seen)["Hilltop"]["state"] == "shown" and "places" not in seen["conf"] and "44.654321" not in vic.get("/api/tak-sensors").text and "44.654321" in mf.get("/api/tak-sensors", headers=H).text        # where hand-placed sensors are is not for viewers
    assert vic.put("/api/tak-sensors", json={"on": False}).status_code == 403 and vic.post("/api/tak-sensors/refresh").status_code == 403
    assert amy.put("/api/tak-sensors", json={"on": False}).status_code == 403
    out = amy.post("/api/tak-sensors/refresh")
    assert out.status_code == 200 and out.json()["counts"]["shown"] == 1 and "places" not in out.json()["conf"]
    for call in (lambda: nobody.get("/api/tak-sensors"), lambda: nobody.put("/api/tak-sensors", json={"on": False}), lambda: nobody.post("/api/tak-sensors/refresh")):
        assert call().status_code == 401
    assert list(things(mf)) == ["Hilltop sensor"]
    assert [a for a in mf.app.state.store.audit_list(50) if a["what"] == "plugin" and "settings changed (on, places)" in a["detail"]]


def test_stand_in_tak_devices_receive_a_marker_and_its_removal(server):
    a = Device(server.port)
    a.send(sa("ANDROID-a", "Alpha"))
    time.sleep(0.5); a.read()
    hear(server, "!00000a01", "Hilltop", 44.5, -72.5, {"battery": 15, "temperature": 21.5}, ago=30 * 60)
    uid = ("meshfu-tak-sensors-" + M.marker_id(RADIO, "!00000a01")).encode()
    assert a.read(0.4) == []                                                             # nothing chosen: the device is sent nothing
    put(server, on=True, radios=[RADIO])
    got = b"".join(a.read())
    assert b'uid="%s"' % uid in got and b'type="a-n-G-E-S"' in got and b'callsign="Hilltop sensor"' in got and b'lat="44.5000000" lon="-72.5000000"' in got
    assert b"<remarks>Low battery: 15 %.\nTemperature: 21.5 \xc2\xb0C, 30 min ago\nFrom MeshFu, radio sim1. Updated " in got and b'<status battery="15"/>' in got
    # a device that connects later is given it too
    late = Device(server.port)
    late.send(sa("ANDROID-b", "Bravo"))
    assert uid in b"".join(late.read(1.0))
    a.read()
    # the readings age past the two hours allowed: at the next refresh the marker is taken off every device's map
    assert server.s.refresh(now=time.time() + 2 * 3600) == 0 and things(server) == {}
    for d in (a, late):
        got = b"".join(d.read())
        assert b"t-x-d-d" in got and b'<link uid="%s" relation="none" type="none"/>' % uid in got and b"__forcedelete" in got
    # heard again: shown again; disabled: removed again
    hear(server, "!00000a01", readings={"temperature": 19.5}, ago=10)
    server.s.refresh()
    assert b"Temperature: 19.5" in b"".join(a.read()) and list(things(server)) == ["Hilltop sensor"]
    put(server, on=False)
    assert b"__forcedelete" in b"".join(a.read()) and things(server) == {}
    a.close(); late.close()


def test_the_timer_puts_the_markers_again_and_stopping_takes_them_away(server):
    s = server.s
    a = Device(server.port)
    a.send(sa("ANDROID-a", "Alpha"))
    time.sleep(0.5); a.read()
    hear(server, "!00000a01", "Hilltop", 44.5, -72.5, {"temperature": 21.5})
    s.tick = 0.05
    s.loop.call_soon_threadsafe(s.start)                                                 # the timer again, looking more often than every five seconds
    end = time.time() + 5
    while s.due < time.time() and time.time() < end:                                     # its first look, with nothing chosen
        time.sleep(0.05)
    c = s.conf()
    c.update(on=True, radios=[RADIO])
    s._save(c)                                                                           # saved without the refresh a change of settings brings
    assert things(server) == {}
    s.due = 0                                                                            # the next refresh is due
    end = time.time() + 5
    while not things(server) and time.time() < end:
        time.sleep(0.05)
    assert list(things(server)) == ["Hilltop sensor"] and b"Hilltop sensor" in b"".join(a.read())
    assert 290 < s.due - time.time() <= 300                                              # and the one after that in five minutes
    hear(server, "!00000a01", readings={"temperature": 25}, ago=1)
    s.due = 0
    end = time.time() + 5
    while "25 °C" not in things(server)["Hilltop sensor"].find("detail/remarks").text and time.time() < end:
        time.sleep(0.05)
    assert b"Temperature: 25 \xc2\xb0C" in b"".join(a.read())
    # MeshFu stopping the plugin: its markers leave the devices' maps
    s.loop.call_soon_threadsafe(s.stop)
    end = time.time() + 5
    while things(server) and time.time() < end:
        time.sleep(0.05)
    assert things(server) == {} and s.shown == {} and b"__forcedelete" in b"".join(a.read())
    a.close()


def test_disabling_the_plugin_ends_it(server):
    a = Device(server.port)
    a.send(sa("ANDROID-a", "Alpha"))
    time.sleep(0.5); a.read()
    hear(server, "!00000a01", "Hilltop", 44.5, -72.5, {"temperature": 21.5})
    put(server, on=True, radios=[RADIO])
    assert list(things(server)) == ["Hilltop sensor"] and b"Hilltop sensor" in b"".join(a.read())
    assert server.put("/api/plugins/v2/" + PID, json={"enabled": False}, headers=H).json()["enabled"] is False
    assert server.get("/api/tak-sensors", headers=H).status_code == 404 and server.s._task is None and server.s.shown == {}
    uid = ("meshfu-tak-sensors-" + M.marker_id(RADIO, "!00000a01")).encode()
    got = b"".join(a.read())                                                             # MeshFu takes a disabled plugin's markers off the devices at once
    assert b'<link uid="%s" relation="none" type="none"/>' % uid in got and b"__forcedelete" in got and things(server) == {}
    late = Device(server.port)                                                           # and a device that connects now is not given them
    late.send(sa("ANDROID-b", "Bravo"))
    assert b"meshfu-tak-sensors-" not in b"".join(late.read(1.0))
    assert not [x for x in server.app.state.store.audit_list(500) if x["what"] == "permission denied"]      # the plugin itself asked for nothing it may no longer do
    # enabled again, it shows its sensors again by itself: its settings were kept
    assert server.put("/api/plugins/v2/" + PID, json={"enabled": True, "optional": ALL}, headers=H).json()["enabled"]
    end = time.time() + 6
    while not things(server) and time.time() < end:
        time.sleep(0.05)
    assert list(things(server)) == ["Hilltop sensor"] and uid in b"".join(a.read())
    a.close(); late.close()


def test_nothing_is_shown_while_meshfu_is_dark(mf):
    hear(mf, "!00000a01", "Hilltop", 44.5, -72.5, {"temperature": 21.5})
    put(mf, on=True, radios=[RADIO])
    assert list(things(mf)) == ["Hilltop sensor"]
    s = mf.s
    s.tick = 0.05
    s.loop.call_soon_threadsafe(s.start)                                                 # the timer, looking often
    time.sleep(0.3)
    assert mf.post("/api/dark", json={"on": True}, headers=H).status_code == 200
    end = time.time() + 5
    while things(mf) and time.time() < end:                                              # taken away by the timer itself, well before the next refresh is due
        time.sleep(0.05)
    v = mf.get("/api/tak-sensors", headers=H).json()
    assert things(mf) == {} and v["dark"] is True and rows(v)["Hilltop"]["state"] == "dark" and v["counts"]["shown"] == 0
    put(mf, refresh_min=10)                                                              # a change of settings while dark shows nothing either
    assert things(mf) == {}
    assert mf.post("/api/dark", json={"on": False}, headers=H).status_code == 200
    assert s.refresh() == 1 and list(things(mf)) == ["Hilltop sensor"]


def test_many_readings_fit_a_tak_remark(mf):
    keys = ["reading_%02d" % i for i in range(40)]
    hear(mf, "!00000a01", "Station", 44.5, -72.5, {k: i for i, k in enumerate(keys)})
    put(mf, on=True, radios=[RADIO], readings=keys)
    text = things(mf)["Station sensor"].find("detail/remarks").text
    assert len(text) <= 1000 and text.split("\n")[0] == "Reading 00: 0, 1 min ago" and text.split("\n")[23:25] == ["Reading 23: 23, 1 min ago", "And 16 more readings."]
    assert text.count("\n") == 25 and text.split("\n")[-1].startswith("From MeshFu, radio sim1.")
    put(mf, readings=keys[:25])
    assert things(mf)["Station sensor"].find("detail/remarks").text.split("\n")[23:25] == ["Reading 23: 23, 1 min ago", "And 1 more reading."]
    put(mf, readings=keys[:24])
    assert "more reading" not in things(mf)["Station sensor"].find("detail/remarks").text
