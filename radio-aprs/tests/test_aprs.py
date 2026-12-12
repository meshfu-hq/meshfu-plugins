"""APRS: what is an acknowledgement, and which digipeater paths are used. No radio and no network."""
from mfdrv_aprs.aprs_driver import AprsDriver, read_line


def facts(pkt, kind):
    return [f for f in pkt["facts"] if f["fact"] == kind]


def test_only_the_exact_form_of_an_acknowledgement_is_one():
    m = read_line("W1XYZ>APRS::W1AW     :Ack, I will be late{12", mine="W1AW")
    assert m["kind"] == "text" and facts(m, "message")[0]["text"] == "Ack, I will be late" and m["info"]["number"] == "12"
    m = read_line("W1XYZ>APRS::W1AW     :Rejoice{13", mine="W1AW")
    assert facts(m, "message")[0]["text"] == "Rejoice" and not facts(m, "ack")
    m = read_line("W1XYZ>APRS::W1AW     :ACK7", mine="W1AW")                       # APRS writes them in lower case
    assert facts(m, "message") and not facts(m, "ack")
    a = read_line("W1XYZ>APRS::W1AW     :ack7", mine="W1AW", sent=["W1XYZ:7"])
    assert facts(a, "ack") == [{"fact": "ack", "packet_id": "W1XYZ:7", "ack": "delivered"}]
    r = read_line("W1XYZ>APRS::W1AW     :rej7}AB", mine="W1AW", sent=["W1XYZ:7"])
    assert facts(r, "ack")[0]["ack"].startswith("failed")
    stale = read_line("W1XYZ>APRS::W1AW     :ack8", mine="W1AW", sent=["W1XYZ:7"])   # not a message this station sent: updates nothing
    assert stale["kind"] == "ack" and not facts(stale, "ack") and not facts(stale, "message")


def test_a_path_entry_with_a_letter_ssid_is_left_out_and_said():
    events = []
    d = AprsDriver("aprs:kiss:127.0.0.1:1", lambda ev, data=None: events.append((ev, data)), {"path": "WIDE1-1, TEMP1-A,WIDE2-16"})
    d._run = lambda: None                                                             # no connection is made
    d.start()
    d.alive = False
    assert d.path == ["WIDE1-1"]
    assert any(ev == "log" and "TEMP1-A" in data["text"] and "WIDE2-16" in data["text"] for ev, data in events)
