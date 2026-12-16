import pytest
from meshfu.core.store import Store
from meshfu.drivers.base import RadioError
from mfdrv_meshcore.meshcore_driver import PUBLIC_KEY, channel_packet, contact_facts, direct_packet, hashtag_key, is_private, parse_conn, rf_packet

KEY = "ab" * 32
CONTACTS = {KEY: {"adv_name": "Alice", "type": 1, "out_path_len": 2, "last_advert": 900, "adv_lat": 47.2, "adv_lon": 8.5}}


def test_conn_forms():
    assert parse_conn("tcp:10.0.0.1:5000") == ("tcp", "10.0.0.1", 5000)
    assert parse_conn("ble:AA:BB/123456") == ("ble", "AA:BB", "123456")
    for bad in ("tcp:host", "ble:AA/12x", "x"):
        with pytest.raises(RadioError):
            parse_conn(bad)


def test_which_channels_are_private():
    assert not is_private("Public", PUBLIC_KEY) and not is_private("#hike", hashtag_key("#hike")) and not is_private("x", bytes(16))
    assert is_private("Hikers", bytes(range(16))) and is_private("#hike", bytes(range(16)))


def test_messages_contacts_and_the_receive_log():
    s = Store(":memory:")
    s.record_packet("mc1", {"nolog": True, "facts": contact_facts(KEY, CONTACTS[KEY]) + contact_facts("cd" * 32, {"adv_name": "Silent", "type": 2, "out_path_len": -1})})
    n = s.node("mc1", KEY)
    assert (n["long_name"], n["role"], n["hops"], n["last_heard"], n["lat"]) == ("Alice", "companion", 2, 900, 47.2)
    assert s.node("mc1", "cd" * 32)["last_heard"] is None and s.node("mc1", "cd" * 32)["hops"] is None

    d = direct_packet({"pubkey_prefix": "abababababab", "text": "hi", "SNR": 7.5, "path_len": 255}, CONTACTS, "me")
    s.record_packet("mc1", d)
    m = s.messages("mc1", peer=KEY)[0]
    assert (m["text"], m["from_name"], m["snr"], m["hops"]) == ("hi", "Alice", 7.5, None)
    assert direct_packet({"pubkey_prefix": "ffffffffffff", "text": "?"}, CONTACTS, "me")["src"] == "ffffffffffff"

    c = channel_packet({"channel_idx": 3, "text": "Alice: on my way: now", "path_len": 1}, CONTACTS)
    s.record_packet("mc1", c)
    m = s.messages("mc1", channel=3)[0]
    # the name at the start is what the sender wrote: shown as that name, never credited to Alice's key
    assert (m["text"], m["from_name"], m["from_id"], m["hops"]) == ("on my way: now", "Alice", None, 1) and c["src"] is None
    assert channel_packet({"text": "no name here"}, CONTACTS)["facts"][0]["from_name"] is None

    r = rf_packet({"payload": "0a0b0c", "snr": -3.5, "rssi": -101, "recv_time": 5, "route_type": 1, "path": "x" * 500})
    s.record_packet("mc1", r)
    p = s.packets("mc1")[0]
    assert (p["kind"], p["size"], p["snr"], p["info"]) == ("rf", 3, -3.5, {"route_type": 1})


# ---- the radio's own settings, against a stand-in for the meshcore library
class _Ev:
    def __init__(self, payload, error=False):
        from meshcore import EventType
        self.type, self.payload = (EventType.ERROR if error else EventType.OK), payload


class _Commands:
    def __init__(self, mc, old=False):
        self.mc, self.old, self.calls = mc, old, []

    def __getattr__(self, name):
        async def call(*a, **k):
            self.calls.append((name, a))
            if name == "send_device_query":
                return _Ev({}, True) if self.old else _Ev({"fw ver": 9, "max_contacts": 350, "ble_pin": 123456, "model": "Stick", "ver": "1.12", "fw_build": "x", "repeat": False, "path_hash_mode": 0})
            if name == "get_tuning":
                return _Ev({}, True) if self.old else _Ev({"rx_delay": 0, "airtime_factor": 1000})
            if name == "get_custom_vars":
                return _Ev({}, True) if self.old else _Ev({"gps": "0"})
            return _Ev({})
        return call


def _driver(old=False):
    import asyncio, threading
    from mfdrv_meshcore.meshcore_driver import MeshCoreDriver
    d = MeshCoreDriver.__new__(MeshCoreDriver)
    d.loop = asyncio.new_event_loop()
    threading.Thread(target=d.loop.run_forever, daemon=True).start()
    d.state, d.error, d.me, d.emit = "connected", None, {}, lambda *a: None
    d.mc = type("MC", (), {})()
    d.mc.self_info = {"name": "Base", "tx_power": 20, "max_tx_power": 22, "radio_freq": 910.525, "radio_bw": 62.5, "radio_sf": 7, "radio_cr": 5,
                      "adv_lat": 0.0, "adv_lon": 0.0, "adv_loc_policy": 0, "multi_acks": 0, "manual_add_contacts": False,
                      "telemetry_mode_base": 0, "telemetry_mode_loc": 0, "telemetry_mode_env": 0}
    d.mc.commands = _Commands(d.mc, old)
    return d


def test_settings_cover_every_section_and_location_is_off():
    d = _driver()
    f = {x["key"]: x for x in d.settings()}
    assert {x["section"] for x in f.values()} >= {"Identity", "Radio", "Timing", "Position", "Telemetry", "Contacts", "Messages", "Paths", "Device"}
    assert f["adv_loc_policy"]["value"] == 0 and f["telemetry_mode_loc"]["value"] == 0
    assert f["ble_pin"]["value"] == "" and f["ble_pin"]["secret"]               # the PIN is never sent to the page
    assert f["var.gps"]["value"] == "0" and not f["repeat"].get("off")


def test_older_firmware_greys_out_what_it_lacks():
    f = {x["key"]: x for x in _driver(old=True).settings()}
    assert f["rx_delay"]["off"] and f["path_hash_mode"]["off"] and f["repeat"]["off"] and "firmware" not in f


def test_writing_settings():
    d = _driver()
    done = d.set_settings({"adv_loc_policy": 0, "manual_add_contacts": True, "telemetry_mode_base": 1, "airtime_factor": 2, "radio_sf": 8, "ble_pin": "", "var.gps": "1"})
    names = [c[0] for c in d.mc.commands.calls]
    assert "set_other_params_from_infos" in names and "set_tuning" in names and "set_radio" in names and "set_custom_var" in names
    assert "set_devicepin" not in names and "set_coords" not in names         # an empty PIN keeps it; the location was not touched
    other = next(a for n, a in d.mc.commands.calls if n == "set_other_params_from_infos")[0]
    assert other["manual_add_contacts"] is True and other["telemetry_mode_base"] == 1 and other["adv_loc_policy"] == 0
    assert next(a for n, a in d.mc.commands.calls if n == "set_tuning") == (0, 2000)
    assert next(a for n, a in d.mc.commands.calls if n == "set_radio")[2:] == (8, 5, 0)
    assert "timing" in done
    for bad in ({"ble_pin": "12"}, {"adv_loc_policy": 7}, {"radio_sf": 13}, {"firmware": "x"}, {"nope": 1}):
        with pytest.raises(RadioError):
            d.set_settings(bad)


def test_refusals_in_plain_words():
    # a slot the radio does not have, a contact it no longer keeps, and its other refusals (seen: "not found" on a send)
    from meshfu.drivers.base import RadioError
    from mfdrv_meshcore.meshcore_driver import NO_CHANNEL, NO_CONTACT
    d = _driver()
    refuse = {}

    async def answer(name, *a):
        d.mc.commands.calls.append((name, a))
        return _Ev({"error_code": refuse[name], "code_string": "x"}, True) if name in refuse else _Ev({"expected_ack": b"\x01\x02"})
    d.mc.commands.__class__ = type("Refusing", (_Commands,), {"__getattr__": lambda self, n: (lambda *a: answer(n, *a))})
    d._channels = None

    refuse["send_chan_msg"] = 2
    with pytest.raises(RadioError) as e:
        d.send_text("hello", channel=3)
    assert str(e.value) == NO_CHANNEL.replace("{0}", "3") and d._channels is None

    refuse["send_msg"] = 2
    with pytest.raises(RadioError) as e:
        d.send_text("hello", peer="ab" * 32)
    assert str(e.value) == NO_CONTACT

    refuse["send_chan_msg"] = 3
    with pytest.raises(RadioError) as e:
        d.send_text("hello", channel=0)
    assert str(e.value) == "The radio's list is full."

    # a channel the radio reported empty is not tried at all
    d._channels = [{"index": 0, "used": True}, {"index": 1, "used": False}]
    refuse.clear()
    before = len(d.mc.commands.calls)
    with pytest.raises(RadioError) as e:
        d.send_text("hello", channel=1)
    assert str(e.value) == NO_CHANNEL.replace("{0}", "1") and len(d.mc.commands.calls) == before
    assert d.send_text("hello", channel=0)["ack"] == "sent"


def test_a_radio_with_no_channels_gets_the_public_channel():
    # as MeshCore's own firmware starts; a radio with any channel is left alone
    import asyncio
    from mfdrv_meshcore.meshcore_driver import PUBLIC_KEY

    def run(slots):
        d = _driver()
        logs, calls = [], []
        d.emit = lambda kind, data=None: logs.append((kind, data))

        class Cmds:
            async def get_channel(self, i):
                if i >= len(slots):
                    return _Ev({"error_code": 2}, True)
                name, key = slots[i]
                return _Ev({"channel_idx": i, "channel_name": name, "channel_secret": key})

            async def set_channel(self, i, name, key):
                calls.append((i, name, key))
                slots[i] = (name, key)
                return _Ev({})
        asyncio.run_coroutine_threadsafe(d._default_channel(Cmds() and type("MC", (), {"commands": Cmds()})()), d.loop).result(10)
        return d, calls, logs

    d, calls, logs = run([("", bytes(16))] * 8)
    assert calls == [(0, "Public", PUBLIC_KEY)]
    assert d._channels[0]["used"] and d._channels[0]["name"] == "Public" and not d._channels[0]["private"]
    assert any("Public channel was added" in (x or {}).get("text", "") for k, x in logs if k == "log")

    d, calls, _ = run([("", bytes(16)), ("Team", b"\x01" * 16)] + [("", bytes(16))] * 6)
    assert calls == [] and [c["used"] for c in d._channels][:2] == [False, True]

    # the page offers it by name, with its key
    from mfdrv_meshcore.meshcore_driver import MeshCoreDriver
    assert MeshCoreDriver.known_channels[0][:2] == ("Public", "izOH6cXN6mrJ5e26oRXNcg==")


def test_the_meshfu_channel_is_the_hashtag_channel_meshfu():
    # docs/MESHFU-CHANNEL.md: any MeshCore app joining "#meshfu" has this key
    import base64, hashlib
    from mfdrv_meshcore.meshcore_driver import MeshCoreDriver, hashtag_key, is_private
    key = hashlib.sha256(b"#meshfu").digest()[:16]
    assert hashtag_key("#meshfu") == key
    assert ("#meshfu", base64.b64encode(key).decode()) in [k[:2] for k in MeshCoreDriver.known_channels]
    assert not is_private("#meshfu", key)          # shown as open: anyone can read it


def test_a_missing_contact_on_a_radio_that_adds_contacts_by_hand():
    from meshfu.drivers.base import RadioError
    from mfdrv_meshcore.meshcore_driver import NO_CONTACT_MANUAL
    d = _driver()
    d.mc.self_info["manual_add_contacts"] = True

    async def refuse(name, *a):
        return _Ev({"error_code": 2, "code_string": "ERR_CODE_NOT_FOUND"}, True)
    d.mc.commands.__class__ = type("Refusing", (_Commands,), {"__getattr__": lambda self, n: (lambda *a: refuse(n, *a))})
    with pytest.raises(RadioError) as e:
        d.send_text("hello", peer="ab" * 32)
    assert str(e.value) == NO_CONTACT_MANUAL and "manually" in str(e.value)


def test_a_repeaters_reply_to_a_command_reaches_the_command_tool():
    import time
    from mfdrv_meshcore import meshcore_driver as M
    d = _driver()
    d.me = {"id": "me"}
    d.mc.contacts = CONTACTS
    out = []
    d.emit = lambda kind, data: out.append((kind, data))
    assert d.remote_command(KEY, "ver") == "Command sent. Waiting for the reply."
    d._on_direct({"pubkey_prefix": KEY[:12], "txt_type": 1, "text": "v1.12.0"})
    tools = [x for k, x in out if k == "tool"]
    assert [(t["tool"], t["node_id"], t["ok"], t["text"]) for t in tools] == [("command", KEY, True, "v1.12.0")]
    pk = [x for k, x in out if k == "packet"]
    assert pk and not [f for f in pk[0]["facts"] if f["fact"] == "message"]          # not shown as chat
    d._on_direct({"pubkey_prefix": KEY[:12], "txt_type": 0, "text": "hello"})          # an ordinary message still is
    assert [f["text"] for k, x in out if k == "packet" for f in x["facts"] if f["fact"] == "message"] == ["hello"]
    # no reply at all: the tool is told, not left waiting
    out.clear()
    was, M.COMMAND_WAIT_S = M.COMMAND_WAIT_S, 0.05
    try:
        d.remote_command(KEY, "ver")
        time.sleep(0.3)
    finally:
        M.COMMAND_WAIT_S = was
    tools = [x for k, x in out if k == "tool"]
    assert len(tools) == 1 and tools[0]["ok"] is False and tools[0]["node_id"] == KEY


def _contact_frame(key, name, lat=47.0, lon=8.0, lastmod=1000):
    import struct
    return (bytes([3]) + key + bytes([1, 0, 0xFF]) + bytes(64) + name.encode().ljust(32, b"\0") +
            struct.pack("<Iiii", 900, int(lat * 1e6), int(lon * 1e6), lastmod))


def test_one_contact_the_radio_reports_badly_is_skipped_and_the_rest_are_read():
    """While the contact list was read, one frame the library could not read (a contact cut short, or a message frame
    that came in meanwhile) ended the whole list with "The radio returned an error while reading the contacts
    ({'reason': 'parse_error', 'packet_type': 16})" and the radio was connected again a minute later. Now that frame is
    skipped, said in one line of the log, and every other contact is read. The real meshcore library reads the frames."""
    import asyncio, struct, threading
    from meshcore import MeshCore
    from mfdrv_meshcore.meshcore_driver import MeshCoreDriver
    a, b = bytes([0xA1]) * 32, bytes([0xB2]) * 32
    frames = [bytes([2]) + struct.pack("<I", 3), _contact_frame(a, "Alice"),
              bytes([16, 0, 0]),                                          # a message frame cut short: parse_error, packet_type 16
              bytes([3]) + bytes([0xC3]) * 10,                            # a contact cut short: parse_error, packet_type 3
              _contact_frame(b, "Bob", 46.5, 7.5), bytes([4]) + struct.pack("<I", 1000)]

    class Link:
        reader = None
        async def connect(self):
            return True
        async def disconnect(self):
            pass
        def set_reader(self, reader):
            self.reader = reader
        def set_disconnect_callback(self, cb):
            pass
        async def send(self, data):
            if data[:1] == b"\x04":
                async def answer():
                    for f in frames:
                        await self.reader.handle_rx(bytearray(f))
                asyncio.ensure_future(answer())

    d = MeshCoreDriver.__new__(MeshCoreDriver)
    d.loop = asyncio.new_event_loop()
    threading.Thread(target=d.loop.run_forever, daemon=True).start()
    said = []
    d.emit = lambda kind, data: said.append((kind, data))

    async def go():
        mc = MeshCore(Link())
        await mc.dispatcher.start()
        await mc.connection_manager.connect()
        d.mc = mc
        try:
            await d._contacts()
        finally:
            await mc.dispatcher.stop()
    asyncio.run_coroutine_threadsafe(go(), d.loop).result(20)
    d.loop.call_soon_threadsafe(d.loop.stop)
    facts = [f for k, x in said if k == "packet" for f in x["facts"]]
    names = {f["node_id"]: f.get("long_name") for f in facts if f["fact"] == "node" and f.get("long_name")}
    assert names == {a.hex(): "Alice", b.hex(): "Bob"}
    logs = [x["text"] for k, x in said if k == "log"]
    assert len(logs) == 2 and any("one contact" in t for t in logs) and all("skipped" in t for t in logs)
