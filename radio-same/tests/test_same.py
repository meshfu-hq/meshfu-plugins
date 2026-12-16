"""Weather radio alerts. multimon-output.txt is what multimon-ng 1.3.1 (Debian 13's package), run as MeshFu runs it
(multimon-ng -q -c -a EAS -t raw -), printed for test audio of six SAME headers, each sent three times, and the end of
message three times."""
import calendar, os, socket, stat, sys, threading, time

import pytest
from mfdrv_same import same as W
from meshfu.drivers.base import RadioError
from conftest import driver_class as load

HERE = os.path.dirname(os.path.abspath(__file__))
OUTPUT = open(os.path.join(HERE, "multimon-output.txt")).read().splitlines()
NOW = calendar.timegm((2026, 12, 11, 19, 20, 0))                 # day 345 of 2026, 19:20 UTC


def test_reading_headers():
    h = W.parse_header(OUTPUT[0], NOW)
    assert h["originator"] == "WXR" and h["event"] == "TOR" and h["locations"] == ["029095", "029037"] and h["sender"] == "KEAX/NWS"
    assert h["issued"] == calendar.timegm((2026, 12, 10, 16, 0, 0)) and h["expires"] - h["issued"] == 1800
    assert W.parse_header(OUTPUT[2], NOW)["sender"] == "KXYZ/FM"                      # the sender is 8 characters, padded
    assert W.parse_header(OUTPUT[3], NOW)["expires"] - W.parse_header(OUTPUT[3], NOW)["issued"] == 6 * 3600
    assert [W.parse_header(l, NOW) for l in OUTPUT[6:]] == [None, None, None]          # the end of message
    assert W.parse_header("EAS (part): ZCZC-WXR-TOR-029095+0030-3441600-KEAX/NWS-", NOW) is None
    assert W.parse_header("ZCZC-WXR-TOR-029095+0030-3441600-KEAX/NWS-", NOW)["event"] == "TOR"
    # the year is the one that puts the day nearest now: day 365 seen on January 2nd is last year's
    assert W.issued("3652300", calendar.timegm((2027, 1, 2, 0, 0, 0))) == calendar.timegm((2026, 12, 31, 23, 0, 0))


def test_levels_and_what_rings():
    assert [W.level(e) for e in ("TOR", "CAE", "EVI", "FFA", "BLU", "SVS", "RWT", "DMO", "ADR", "QQW")] == \
        ["urgent", "urgent", "urgent", "attention", "attention", "info", "info", "info", "info", "urgent"]
    assert W.rings("TOR", "warnings") and not W.rings("FFA", "warnings") and W.rings("FFA", "watches")
    assert not W.rings("RWT", "watches") and W.rings("RWT", "all") and not W.rings("TOR", "none") and not W.rings("SVS", "watches")


def test_areas_in_words_and_kept():
    assert W.area_name("029095") == "Jackson County, MO" and W.area_name("129095") == "northwest Jackson County, MO"
    assert W.area_name("039000") == "all of Ohio" and W.area_name("000000") == "the whole country" and W.area_name("099999") == "area 099999"
    assert W.in_areas(["029095"], []) and W.in_areas(["029095", "029037"], ["029037"])
    assert W.in_areas(["129095"], ["029095"]) and W.in_areas(["029095"], ["129095"])       # a whole county and a part of it
    assert not W.in_areas(["129095"], ["929095"]) and W.in_areas(["029000"], ["029095"]) and W.in_areas(["000000"], ["039049"])
    assert not W.in_areas(["039049"], ["029095"])
    assert W.in_areas(["029095"], ["029000"]) and W.in_areas(["129095"], ["029000"]) and not W.in_areas(["039049"], ["029000"])     # a whole state kept
    assert W.in_areas(["039049"], ["000000"])                                                                                      # the whole country kept


def test_alerts_in_plain_words():
    title, text = W.describe(W.parse_header(OUTPUT[0], NOW), NOW)
    assert title == "Tornado Warning" and text.startswith("Tornado Warning for Jackson County, MO and Cass County, MO until ")
    assert text.endswith(". From the weather service (KEAX/NWS).")
    title, text = W.describe(W.parse_header(OUTPUT[1], NOW), NOW)
    assert text == "Required Weekly Test for Jackson County, MO, Cass County, MO and 3 more areas. From the weather service (KEAX/NWS)."
    assert W.describe(W.parse_header(OUTPUT[2], NOW), NOW)[1].startswith("Child Abduction Emergency for all of Ohio until ")
    assert "From civil authorities (KXYZ/FM)." in W.describe(W.parse_header(OUTPUT[2], NOW), NOW)[1]
    assert W.describe(W.parse_header("ZCZC-WXR-QQQ-029095+0030-3441600-KEAX/NWS-", NOW), NOW)[0] == "Alert code QQQ"


def test_sources():
    assert W.parse_conn("same:sdr") == ("sdr", None) and W.parse_conn("same:udp:7373") == ("udp", ("", 7373))
    assert W.parse_conn("same:tcp:10.1.2.3:7373") == ("tcp", ("10.1.2.3", 7373))
    for bad in ("same:udp:x", "same:tcp:7373", "rtl433:sdr"):
        with pytest.raises(RadioError):
            W.parse_conn(bad)
    assert load("same") is W.SameDriver


def stand_in(tmp_path, name, body):
    p = tmp_path / name
    p.write_text("#!%s\nimport sys, time\n%s\n" % (sys.executable, body))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def collect(conn, until, options=None, seconds=10):
    events = []
    d = W.SameDriver(conn, lambda ev, data=None: events.append((ev, data)), options or {})
    d.start()
    end = time.time() + seconds
    while time.time() < end and not until(events):
        time.sleep(0.05)
    d.stop()
    return d, events


def messages(events):
    return [f for ev, data in events if ev == "packet" for f in data["facts"] if f["fact"] == "message"]


def alerts(events):
    return [data for ev, data in events if ev == "alert"]


def test_the_commands_meshfu_runs(monkeypatch):
    monkeypatch.setenv("MESHFU_RTL_FM", "/opt/x/rtl_fm")
    monkeypatch.setenv("MESHFU_MULTIMON", "/opt/x/multimon-ng")
    radio, decoder = W.SameDriver("same:sdr", None, {"frequency": "162.400M", "device": ":00000002", "gain": "42.1", "ppm": 5}).commands()
    assert radio == ["/opt/x/rtl_fm", "-f", "162.400M", "-M", "fm", "-s", "22050", "-E", "dc", "-d", "00000002", "-g", "42.1", "-p", "5", "-"]
    assert decoder == ["/opt/x/multimon-ng", "-q", "-c", "-a", "EAS", "-t", "raw", "-"]
    for bad in ({"frequency": "146.52M"}, {"device": "x;y"}, {"gain": "max"}):
        with pytest.raises(RadioError):
            W.SameDriver("same:sdr", None, bad).commands()
    monkeypatch.delenv("MESHFU_MULTIMON")
    monkeypatch.setattr(W.shutil, "which", lambda name: None)
    with pytest.raises(RadioError, match="multimon-ng is not installed"):
        W.SameDriver("same:sdr", None, {}).commands()
    with pytest.raises(RadioError, match="six-digit"):
        W.SameDriver("same:udp:7373", lambda *a: None, {"areas": ["29095"]}).start()


def test_alerts_from_the_programs_run_here(tmp_path, monkeypatch):
    # rtl_fm stands in by sending silence; multimon-ng by reading it and printing what the real one printed
    monkeypatch.setenv("MESHFU_RTL_FM", stand_in(tmp_path, "rtl_fm", "while True:\n    sys.stdout.buffer.write(bytes(4410)); sys.stdout.flush(); time.sleep(0.1)"))
    monkeypatch.setenv("MESHFU_MULTIMON", stand_in(tmp_path, "multimon-ng", "sys.stdin.buffer.read(100)\nfor l in %r: print(l, flush=True)\nfor l in %r: print(l, flush=True)\nwhile sys.stdin.buffer.read(4410): pass" % (OUTPUT, OUTPUT[:3])))
    d, ev = collect("same:sdr", lambda e: len(messages(e)) >= 6 and any(x == "status" and y["state"] == "connected" for x, y in e))
    said = messages(ev)
    assert len(said) == 6 and said[0]["from_id"] == "KEAX/NWS" and said[0]["channel"] == 0       # repeats are said once
    rang = alerts(ev)
    assert [a["title"] for a in rang] == ["Tornado Warning", "Child Abduction Emergency", "Flash Flood Watch", "Blue Alert"]
    assert [a["level"] for a in rang] == ["urgent", "urgent", "attention", "attention"] and rang[0]["kind"] == "same"
    pkt = next(data for e, data in ev if e == "packet")
    assert pkt["kind"] == "same" and pkt["info"]["header"].startswith("ZCZC-WXR-TOR-") and not pkt.get("nolog")
    assert any(f.get("long_name") == "KXYZ/FM" for e, data in ev if e == "packet" for f in data["facts"] if f["fact"] == "node")
    assert d.channels()[0]["name"] == "Alerts"
    with pytest.raises(RadioError):
        d.send_text("x")


def test_only_some_areas_and_rings(tmp_path):
    d = W.SameDriver("same:udp:1", lambda *a: None, {"areas": ["029095"], "ring": "warnings"})
    got = []
    d.emit = lambda ev, data=None: got.append((ev, data))
    d.kind, d.addr, d.areas, d.ring, d.seen, d.named = "udp", ("", 1), ["029095"], "warnings", {}, set()
    for line in OUTPUT:
        d.take(line, NOW)
    said = [f["text"].split(" for ")[0] for e, data in got if e == "packet" for f in data["facts"] if f["fact"] == "message"]
    assert said == ["Tornado Warning", "Required Weekly Test", "Flash Flood Watch", "Severe Weather Statement"]   # not Ohio's
    assert [data["title"] for e, data in got if e == "alert"] == ["Tornado Warning"]


def test_when_the_receiver_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("MESHFU_RTL_FM", stand_in(tmp_path, "rtl_fm", "print('No supported devices found.', file=sys.stderr, flush=True)\nsys.exit(1)"))
    monkeypatch.setenv("MESHFU_MULTIMON", stand_in(tmp_path, "multimon-ng", "sys.stdin.buffer.read()"))
    d, ev = collect("same:sdr", lambda e: any(x == "status" and y["state"] == "error" for x, y in e))
    err = next(y["error"] for x, y in ev if x == "status" and y["state"] == "error")
    assert err.startswith("No SDR receiver was found on this server.")


def test_from_lines_over_udp_and_tcp():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    events = []
    d = W.SameDriver("same:udp:%d" % port, lambda ev, data=None: events.append((ev, data)))
    d.start()
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    end = time.time() + 5
    while time.time() < end and not messages(events):
        out.sendto((OUTPUT[0] + "\n").encode(), ("127.0.0.1", port))
        time.sleep(0.2)
    d.stop()
    assert len(messages(events)) == 1 and alerts(events)[0]["title"] == "Tornado Warning"

    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)

    def serve():
        c, _ = srv.accept()
        c.sendall(("\n".join(OUTPUT) + "\n").encode()); time.sleep(2); c.close()
    threading.Thread(target=serve, daemon=True).start()
    d, ev = collect("same:tcp:127.0.0.1:%d" % srv.getsockname()[1], lambda e: len(messages(e)) >= 6, {"ring": "none"})
    srv.close()
    assert len(messages(ev)) == 6 and not alerts(ev)


def test_distinct_alerts_with_the_same_event_and_sender_are_each_raised():
    """One alert is one whole header: its three bursts, multimon-ng's confirmations and a station's later repeats of the
    same header are one alert. Alerts that differ in any field of the header - issue time, areas, how long valid - are
    separate alerts, even with the same event from the same sender; before, two headers that differed only in how long
    they were valid were taken for one."""
    d = W.SameDriver("same:udp:1", lambda *a: None, {})
    got = []
    d.emit = lambda ev, data=None: got.append((ev, data))
    d.kind, d.addr, d.areas, d.ring, d.seen, d.named = "udp", ("", 1), [], "watches", {}, set()
    base = "ZCZC-WXR-SVR-050023-050007+%s-%s-KBTV/NWS-"
    headers = [base % ("0030", "3451900"),
               base % ("0100", "3451900"),                                         # how long valid differs
               base % ("0030", "3451901"),                                         # issued a minute later
               "ZCZC-WXR-SVR-050023+0030-3451900-KBTV/NWS-",                       # other areas
               "ZCZC-CIV-SVR-050023-050007+0030-3451900-KBTV/NWS-",                # another originator
               base.replace("KBTV/NWS", "KGYX/NWS") % ("0030", "3451900")]         # another sender: another node
    for h in headers:
        for line in ("EAS (part): " + h, "EAS: " + h, "EAS: " + h, "EAS: NNNN", "EAS: NNNN", "EAS: NNNN"):
            d.take(line, NOW)
    for line in ("EAS: " + headers[0], "EAS: " + headers[2]):                      # a station repeats two of them later
        d.take(line, NOW + 600)
    rang = [data for e, data in got if e == "alert"]
    assert len(rang) == len(headers) and len({a["key"] for a in rang}) == len(headers)
    assert all(a["title"] == "Severe Thunderstorm Warning" for a in rang)
    assert sum(1 for a in rang if a["node_id"] == "KBTV/NWS") == 5
