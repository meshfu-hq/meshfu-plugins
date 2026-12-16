"""MeshCore: a companion radio on a serial port (serial:/dev/ttyACM0), on the network (tcp:HOST:PORT, for example a
companion offered by a repeater program on a Linux machine) or over Bluetooth (ble:ADDRESS, or ble:ADDRESS/PIN).
Uses the meshcore library, which is asyncio based: the driver runs its loop on a thread of this process.

A companion hands over messages, adverts and acknowledgements, not every packet on the air; each of those is
logged as a packet. Where the firmware also sends its receive log, those raw packets are logged too (kind "rf")."""
import asyncio, base64, hashlib, os, threading, time

from meshfu.drivers.base import Driver, RadioError, fingerprint

MAX_CHANNELS = 40                                               # newer firmware has up to 40 slots; reading stops at the first refusal
# the companion's error codes (meshcore library, events.ErrorMessages), in plain words; "not found" (2) depends on what
# was asked, so the caller says it
REPEAT_KHZ = (433000, 869495, 918000)     # where MeshCore's standard firmware allows client repeat (repeat_freq_ranges)
REFUSALS = {1: "The radio's firmware does not support this.", 3: "The radio's list is full.", 4: "The radio was not ready. Try again.",
            5: "The radio could not read or write its storage.", 6: "The radio did not accept these values."}
NO_CHANNEL = "This radio has no channel {0}. Add one under Radios, Channels, for example the Public channel."
NO_CONTACT = "This contact is no longer in the radio's contact list, which holds a limited number. It returns when the radio next hears from them."
NO_CONTACT_MANUAL = ("This contact is not in the radio's contact list, and the radio is set to add contacts by hand (\"Add contacts manually only\" in its settings). Add the contact, or disable that setting so it is added when the radio next hears from them.")
PUBLIC_KEY = bytes.fromhex("8b3387e9c5cdea6ac9e5edbaa115cd72")  # the well-known key of the "Public" channel
TYPES = {1: "companion", 2: "repeater", 3: "room server", 4: "sensor"}


def parse_conn(conn):
    """-> ("serial", device), ("tcp", host, port) or ("ble", address, pin or None)."""
    conn = (conn or "").strip()
    if conn.startswith("tcp:"):
        host, _, port = conn[4:].rpartition(":")
        if not host or not port.isdigit():
            raise RadioError("Enter a network companion as tcp:HOST:PORT.")
        return ("tcp", host, int(port))
    if conn.startswith("serial:") and conn[7:]:
        return ("serial", conn[7:])
    if conn.startswith("ble:") and conn[4:].strip():
        addr, _, pin = conn[4:].strip().partition("/")
        if pin and not pin.isdigit():
            raise RadioError("The Bluetooth pairing PIN must contain only digits: ble:ADDRESS/123456.")
        return ("ble", addr, pin or None)
    raise RadioError("Enter a MeshCore radio as serial:/dev/ttyACM0, tcp:HOST:PORT or ble:ADDRESS.")


def hashtag_key(name):
    """Channels named "#something" are open to anyone who knows the name: the key is made from the name."""
    return hashlib.sha256(name.encode("utf-8")).digest()[:16]


def is_private(name, key):
    return bool(key) and any(key) and key != PUBLIC_KEY and not (name.startswith("#") and key == hashtag_key(name))


def _hops(n):
    return None if n in (None, 255) or n < 0 else n


def contact_facts(key, c):
    """A contact as the radio keeps it -> facts."""
    last = c.get("last_advert") or None
    facts = [{"fact": "node", "node_id": key, "long_name": c.get("adv_name"), "role": TYPES.get(c.get("type"), str(c.get("type") or "")) or None,
              "public_key": key, "hops": _hops(c.get("out_path_len")), "last_heard": last, "heard": bool(last)}]
    lat, lon = c.get("adv_lat"), c.get("adv_lon")
    if lat and lon and last:
        facts.append({"fact": "position", "node_id": key, "lat": lat, "lon": lon, "precision": 32, "source": "advert", "t": last, "once": True})
    return facts


def full_key(contacts, prefix):
    """A direct message names its sender by the first 6 bytes of the key; find the contact it belongs to."""
    return next((k for k in contacts or {} if prefix and k.startswith(prefix)), prefix)


def direct_packet(p, contacts, me):
    key = full_key(contacts, p.get("pubkey_prefix") or "")
    return {"t": time.time(), "dir": "rx", "src": key, "dst": me, "kind": "text", "snr": p.get("SNR"), "hops": _hops(p.get("path_len")),
            "info": {"sent_at": p.get("sender_timestamp"), "txt_type": p.get("txt_type")},
            "facts": [{"fact": "node", "node_id": key}, {"fact": "message", "direction": "rx", "peer": key, "from_id": key, "text": p.get("text", "")}]}


def channel_packet(p, contacts=None):
    text, name = p.get("text", ""), None
    # a channel message carries no sender id: the sender's name is the start of the text, "Name: words". Anyone can write
    # any name there, so it is shown as the name the sender chose, never as the contact who has that name (no from_id)
    if ": " in text:
        name, text = text.split(": ", 1)
    ch = int(p.get("channel_idx", 0))
    # "claims" is the contact whose name the text begins with: used for one thing only, so that messages under a blocked
    # contact's name stay hidden (a block must not be undone by the name being unverified); it never credits anyone
    claims = next((k for k, c in (contacts or {}).items() if name and c.get("adv_name") == name), None)
    return {"t": time.time(), "dir": "rx", "src": None, "claims": claims, "dst": "^all", "channel": ch, "kind": "text", "snr": p.get("SNR"), "hops": _hops(p.get("path_len")),
            "info": {"sent_at": p.get("sender_timestamp")},
            "facts": [{"fact": "message", "direction": "rx", "channel": ch, "from_id": None, "from_name": name, "text": text}]}


def rf_packet(p):
    """One line of the firmware's receive log."""
    raw = bytes.fromhex(p.get("payload") or p.get("raw_hex") or "")
    info = {k: v for k, v in p.items() if k not in ("payload", "raw_hex", "snr", "rssi", "recv_time") and isinstance(v, (str, int, float, bool)) and len(str(v)) < 200}
    return {"t": p.get("recv_time") or time.time(), "dir": "rx", "kind": "rf", "snr": p.get("snr"), "rssi": p.get("rssi"), "hops": _hops(p.get("path_len")),
            "raw_b64": base64.b64encode(raw).decode() if raw else None, "size": len(raw) or None, "info": info, "facts": []}


class MeshCoreDriver(Driver):
    protocol, title, mark = "meshcore", "MeshCore", "MC"
    capabilities = ("channels", "direct", "position", "acks", "contacts", "advert", "repeaters", "rooms")
    extras = ("remote_login", "remote_logout", "remote_status", "remote_command", "remote_neighbours", "sync_time", "flood_scope")
    max_text = 140
    node_tools = (("path", "Discover route"), ("telemetry", "Request telemetry"), ("reset_path", "Reset stored route"))
    actions = (("advert", "Send advert"), ("advert_flood", "Send advert (flood)"), ("sync_clock", "Set the radio's clock from the server"), ("reboot", "Restart the radio"))
    backup_parts = (("identity", "Name and identity key"), ("channels", "Channels and keys"), ("contacts", "Contacts"), ("radio", "Radio settings"))
    known_channels = (("Public", base64.b64encode(PUBLIC_KEY).decode(),
                       "The channel every MeshCore radio starts with. Its key is published, so anyone with MeshCore can read it."),
                      # the MeshFu channel: a hashtag channel, so any MeshCore app that joins "#meshfu" has the same key
                      ("#meshfu", base64.b64encode(hashtag_key("#meshfu")).decode(),
                       "The MeshFu channel: open to everyone who uses MeshFu, and to anyone who joins #meshfu in a MeshCore app."))
    def start(self):
        self.kind = parse_conn(self.conn)
        self.mc, self._channels, self._stopping = None, None, False
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True, name="meshcore-loop").start()
        self.set_state("connecting")
        asyncio.run_coroutine_threadsafe(self._open(), self.loop)

    def stop(self):
        self._stopping = True
        mc, self.mc = self.mc, None
        if mc is not None:
            try:
                asyncio.run_coroutine_threadsafe(mc.disconnect(), self.loop).result(5)
            except Exception:
                pass
        self.set_state("disconnected")

    def _end(self, why):
        if not self._stopping:
            self.set_state("error", why)
            time.sleep(0.2)
            os._exit(3)

    def run(self, coro, timeout=60):
        try:
            return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout=timeout)
        except (asyncio.TimeoutError, TimeoutError):
            raise RadioError("The radio did not respond in time.")

    def ok(self, ev, what, not_found=None):
        """The answer's payload, or a RadioError in plain words. not_found: what to say when the radio answers that the
        thing named (a channel, a contact) does not exist on it."""
        from meshcore import EventType
        if ev is None or getattr(ev, "type", None) == EventType.ERROR:
            p = getattr(ev, "payload", None)
            code = p.get("error_code") if isinstance(p, dict) else None
            if code == 2 and not_found:
                raise RadioError(not_found)
            if code in REFUSALS:
                raise RadioError(REFUSALS[code])
            raise RadioError("The radio returned an error while %s (%s)." % (what, p or "no response"))
        return ev.payload

    async def _open(self):
        try:
            from meshcore import EventType, MeshCore
            if self.kind[0] == "tcp":
                mc = await MeshCore.create_tcp(self.kind[1], self.kind[2], default_timeout=8)
            elif self.kind[0] == "ble":
                mc = await MeshCore.create_ble(self.kind[1], pin=self.kind[2], default_timeout=12)
            else:
                mc = await MeshCore.create_serial(self.kind[1], default_timeout=8)
            if mc is None or not mc.self_info:
                raise RadioError("No response from the radio. Is another program using it?")
            si = mc.self_info
            self.me = {"id": si.get("public_key"), "name": si.get("name"), "lat": si.get("adv_lat") or None, "lon": si.get("adv_lon") or None,
                       "radio": "%s MHz, bandwidth %s kHz, SF%s, CR%s, %s dBm" % (si.get("radio_freq"), si.get("radio_bw"), si.get("radio_sf"), si.get("radio_cr"), si.get("tx_power"))}
            sub = lambda name, fn: mc.subscribe(getattr(EventType, name), fn) if hasattr(EventType, name) else None
            sub("CONTACT_MSG_RECV", lambda ev: self._on_direct(ev.payload or {}))
            sub("CHANNEL_MSG_RECV", lambda ev: self._packet(channel_packet(ev.payload or {}, mc.contacts)))
            sub("RX_LOG_DATA", lambda ev: self._packet(rf_packet(ev.payload or {})))
            sub("ACK", self._on_ack)
            sub("ADVERTISEMENT", self._on_advert)
            sub("NEW_CONTACT", self._on_advert)
            sub("DISCONNECTED", lambda ev: self._end("connection lost"))
            sub("PATH_RESPONSE", self._on_path)
            for name in ("LOGIN_SUCCESS", "LOGIN_FAILED", "STATUS_RESPONSE", "CLI_REPLY", "NEIGHBOURS_RESPONSE"):
                sub(name, lambda ev, name=name: self._on_remote(name, ev))
            sub("TELEMETRY_RESPONSE", self._on_telemetry)
            await mc.start_auto_message_fetching()
            self.mc = mc
            await self._contacts()
            self.set_state("connected")
            asyncio.ensure_future(self._default_channel(mc))
            while True:
                await asyncio.sleep(120)
                await self._contacts()
        except Exception as e:
            self._end(str(e)[:200] or e.__class__.__name__)

    async def _default_channel(self, mc):
        """A radio with no channels at all gets the Public channel in slot 0, as MeshCore's own firmware starts. A radio
        that has any channel is left as it is."""
        try:
            chans = await self._read_channels(mc)
            if chans and not any(c["used"] for c in chans):
                self.ok(await mc.commands.set_channel(0, "Public", PUBLIC_KEY), "adding the Public channel")
                chans = await self._read_channels(mc)
                self.emit("log", {"level": "info", "text": "The radio had no channels, so the Public channel was added in slot 0."})
            self._channels = chans
        except Exception as e:
            self.emit("log", {"level": "warning", "text": "channels not checked after connecting: %s" % (str(e)[:160] or e.__class__.__name__)})

    def _packet(self, pkt):
        try:
            self.emit("packet", pkt)
        except Exception as e:
            self.emit("log", {"level": "warning", "text": "packet not read: %s" % e})

    async def _contacts(self):
        mc = self.mc
        got = self.ok(await self._read_contacts(mc), "reading the contacts")
        known = dict(mc.contacts or {})
        known.update(got if isinstance(got, dict) else {})
        facts = [f for key, c in known.items() for f in contact_facts(key, c)]
        self.emit("packet", {"nolog": True, "t": time.time(), "facts": facts})

    async def _read_contacts(self, mc, timeout=5):
        """The radio's contact list: the CONTACTS event (its payload is {key: contact}), the radio's own error, or None
        when it stops answering. As the meshcore library's get_contacts, with one difference: that one ends at any
        ERROR, and the library reports a frame it could not read (a contact cut short or garbled, or any other reply
        that arrives meanwhile) as an ERROR with a "packet_type" and no error code. Such a frame is skipped with one line
        in the log and the rest of the list is read; before, one bad contact failed the whole list and the radio was
        connected again a minute later, with the same result."""
        from meshcore import EventType
        loop = asyncio.get_running_loop()
        done, state = loop.create_future(), {"activity": False}

        def on_next(ev):
            state["activity"] = True

        def on_end(ev):
            p = ev.payload
            if ev.type == EventType.ERROR and isinstance(p, dict) and "packet_type" in p and "error_code" not in p:
                state["activity"] = True
                what = "one contact" if p.get("packet_type") == 3 else "a frame (type %s)" % p.get("packet_type")
                self.emit("log", {"level": "warning", "text": "While reading the contacts the radio sent %s that could not be read (%s); it was skipped and the rest of the list was read." % (
                    what, p.get("reason") or "unreadable")})
                return
            if not done.done():
                done.set_result(ev)

        if not hasattr(mc.commands, "get_contacts_async"):     # an older library: its own reading
            return await mc.commands.get_contacts()
        subs = [mc.subscribe(EventType.NEXT_CONTACT, on_next), mc.subscribe(EventType.CONTACTS, on_end), mc.subscribe(EventType.ERROR, on_end)]
        try:
            await mc.commands.get_contacts_async()
            while True:
                state["activity"] = False
                try:
                    return await asyncio.wait_for(asyncio.shield(done), timeout)
                except (asyncio.TimeoutError, TimeoutError):
                    if not state["activity"]:                 # nothing for a while: no answer
                        return None
        finally:
            for sub in subs:
                try:
                    sub.unsubscribe()
                except Exception:
                    pass

    async def _on_advert(self, ev):
        p = ev.payload or {}
        key = p.get("public_key")
        self._packet({"t": time.time(), "dir": "rx", "src": key, "dst": "^all", "kind": "advert", "facts": [{"fact": "node", "node_id": key}] if key else []})
        try:
            await self._contacts()
        except Exception as e:
            self.emit("log", {"level": "warning", "text": "contacts after an advert: %s" % e})

    def _on_direct(self, p):
        pkt = direct_packet(p, self.mc.contacts if self.mc else {}, self.me.get("id"))
        if p.get("txt_type") == 1:
            # CLI data: a repeater's or room server's reply to a command sent to it (remote_command); the library gives CLI_REPLY
            # only for this radio's own command line. To the command tool, not the chat; the packet is logged without its text
            self._command_reply(pkt["src"], str(p.get("text") or ""))
            pkt["facts"] = pkt["facts"][:1]
        self._packet(pkt)

    def _on_ack(self, ev):
        code = (ev.payload or {}).get("code")
        if code:
            self._packet({"t": time.time(), "dir": "rx", "kind": "ack", "facts": [{"fact": "ack", "packet_id": code, "ack": "delivered"}]})

    def _mc(self):
        if self.state != "connected" or self.mc is None:
            raise RadioError("The radio is not connected.")
        return self.mc

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        if emoji:
            raise RadioError("MeshCore does not support reactions.")
        if not text:
            raise RadioError("The message is empty.")
        if len(text.encode()) > self.max_text:
            raise RadioError("That message is too long for one packet (%d bytes maximum)." % self.max_text)
        mc = self._mc()
        me = {"from_id": self.me.get("id"), "from_name": self.me.get("name")}
        if peer:
            if len(peer) < 64:
                raise RadioError("This sender is not in the radio's contacts yet, so you cannot reply.")
            p = self.ok(self.run(mc.commands.send_msg(peer, text)), "sending the message", not_found=NO_CONTACT_MANUAL if (getattr(mc, "self_info", None) or {}).get("manual_add_contacts") else NO_CONTACT)
            code = p.get("expected_ack") if isinstance(p, dict) else None
            return dict(me, packet_id=code.hex() if isinstance(code, (bytes, bytearray)) else None)
        ch = int(channel or 0)
        # a slot the radio has reported empty is not tried (the radio would refuse it); the list is read again after a
        # refusal, in case it was changed in another app
        known = getattr(self, "_channels", None)
        if known is not None and not any(c["index"] == ch and c["used"] for c in known):
            raise RadioError(NO_CHANNEL.replace("{0}", str(ch)))
        try:
            self.ok(self.run(mc.commands.send_chan_msg(ch, text)), "sending the message", not_found=NO_CHANNEL.replace("{0}", str(ch)))
        except RadioError:
            self._channels = None
            raise
        return dict(me, packet_id=None, ack="sent")           # a channel message is never acknowledged

    async def _read_channels(self, mc):
        from meshcore import EventType
        out = []
        for i in range(MAX_CHANNELS):
            # the library hands back the next channel answer whatever slot it is for, so an answer left over from
            # an earlier command can arrive here: accept only the one for this slot (seen on a real radio)
            for _ in range(4):
                ev = await mc.commands.get_channel(i)
                if ev is None or ev.type == EventType.ERROR or not isinstance(ev.payload, dict) or ev.payload.get("channel_idx") == i:
                    break
                await asyncio.sleep(0.3)
            else:
                raise RadioError("The radio returned an inconsistent channel list. Try again.")
            if ev is None or ev.type == EventType.ERROR or not isinstance(ev.payload, dict):
                break
            name, key = ev.payload.get("channel_name", ""), bytes(ev.payload.get("channel_secret") or b"")
            used = bool(name or any(key))
            private = used and is_private(name, key)
            out.append({"index": i, "used": used, "name": name if used else "", "primary": False, "private": private, "title": "",
                        "key_b64": base64.b64encode(key).decode() if used else "", "fp": fingerprint(key) if used else "", "precision": None})
        return out

    def channels(self):
        mc = self._mc()
        if self._channels is None:
            self._channels = self.run(self._read_channels(mc), timeout=90)
        return self._channels

    def set_channel(self, index, name, key_b64, precision=None):
        key = base64.b64decode(key_b64 or "")
        self.check_channel(name, key)
        if not name:
            raise RadioError("A MeshCore channel requires a name.")
        if precision is not None:
            raise RadioError("MeshCore does not support per-channel position precision.")
        mc = self._mc()
        self.ok(self.run(mc.commands.set_channel(int(index), name, key)), "writing channel %d" % int(index))
        self._channels = None
        return self.channels()

    def clear_channel(self, index):
        mc = self._mc()
        self.ok(self.run(mc.commands.set_channel(int(index), "", bytes(16))), "clearing channel %d" % int(index))
        self._channels = None
        return self.channels()

    def set_position(self, lat, lon, alt=None):
        self.ok(self.run(self._mc().commands.set_coords(float(lat), float(lon))), "writing the position")
        self.me = dict(self.me, lat=float(lat), lon=float(lon))
        self.emit("status", {"state": self.state, "error": self.error, "me": self.me})
        return True

    # ---- asking a node, and the contact list
    def node_tool(self, name, node_id):
        mc = self._mc()
        if len(node_id or "") < 64:
            raise RadioError("This sender is not in the radio's contacts yet.")
        if name == "path":
            self.ok(self.run(mc.commands.send_path_discovery(node_id)), "requesting the route")
            self._packet({"t": time.time(), "dir": "tx", "src": self.me.get("id"), "dst": node_id, "kind": "path", "info": {"want_response": True}, "facts": []})
            return "Route requested. The response can take a minute."
        if name == "telemetry":
            self.ok(self.run(mc.commands.send_telemetry_req(node_id)), "requesting telemetry")
            self._packet({"t": time.time(), "dir": "tx", "src": self.me.get("id"), "dst": node_id, "kind": "telemetry", "info": {"want_response": True}, "facts": []})
            return "Telemetry requested. The response can take a minute."
        if name == "reset_path":
            self.ok(self.run(mc.commands.reset_path(node_id)), "resetting the route")
            return "Stored route reset. The next message will discover a new one."
        raise RadioError("Unknown request.")

    def _on_path(self, ev):
        p = ev.payload or {}
        key = full_key(self.mc.contacts if self.mc else {}, p.get("pubkey_pre") or "")
        size = lambda k: 2 * int(p.get(k) or 1)
        cut = lambda hx, n: [hx[i:i + n] for i in range(0, len(hx), n)]
        out, back = cut(p.get("out_path") or "", size("out_path_hash_len")), cut(p.get("in_path") or "", size("in_path_hash_len"))
        self.emit("tool", {"tool": "path", "node_id": key, "ok": True, "t": time.time(), "hops": [{"id": h, "snr": None} for h in out],
                           "text": "Outbound: %s; return: %s" % (" → ".join(out) or "direct", " → ".join(back) or "direct")})

    def _on_telemetry(self, ev):
        p = ev.payload or {}
        key = full_key(self.mc.contacts if self.mc else {}, p.get("pubkey_pre") or p.get("pubkey_prefix") or "")
        rows = [r for r in (p.get("lpp") or []) if isinstance(r, dict)]
        values = {str(r.get("type")): r["value"] for r in rows if isinstance(r.get("value"), (int, float)) and not isinstance(r.get("value"), bool)}
        facts = [{"fact": "metric", "node_id": key, "values": values}] if values else []
        if isinstance(values.get("voltage"), (int, float)):
            volts = float(values["voltage"])
            facts.append({"fact": "node", "node_id": key, "voltage": volts, "battery": max(0.0, min(100.0, (volts - 3.3) / 0.9 * 100))})
        if facts:
            self._packet({"t": time.time(), "dir": "rx", "src": key, "kind": "telemetry", "facts": facts})
        self.emit("tool", {"tool": "telemetry", "node_id": key, "ok": True, "t": time.time(),
                           "rows": [{"label": str(r.get("type") or "reading").replace("_", " ").capitalize(), "value": lpp_value(r.get("value"))} for r in rows],
                           "text": ", ".join("%s %s" % (r.get("type"), lpp_value(r.get("value"))) for r in rows)[:300] or "Empty response"})

    def forget_node(self, node_id):
        if len(node_id or "") < 64:
            return False
        self.ok(self.run(self._mc().commands.remove_contact(node_id)), "removing the contact")
        (self.mc.contacts or {}).pop(node_id, None)
        return True

    def import_contact(self, text):
        text = (text or "").strip()
        if text.lower().startswith("meshcore://"):
            text = text[11:]
        try:
            card = bytes.fromhex(text)
        except ValueError:
            raise RadioError("A contact card must start with meshcore:// followed by hexadecimal characters.")
        if len(card) < 40:
            raise RadioError("That contact card is incomplete.")
        self.ok(self.run(self._mc().commands.import_contact(card)), "adding the contact")
        self.run(self._contacts())
        return "contact added"

    def export_card(self):
        p = self.ok(self.run(self._mc().commands.export_contact()), "reading this radio's contact card")
        return p.get("uri") if isinstance(p, dict) else None

    # ---- the radio's own settings
    # ---- the radio's own settings: everything the companion firmware lets a client read and write, by section
    TELEMETRY = [[0, "Nobody"], [1, "Contacts with permission"], [2, "Anyone"]]

    async def _reads(self, mc):
        """What the firmware tells beyond its self info: device details, timing, its own variables. Older firmware
        answers some of these with an error; those parts are left out."""
        from meshcore import EventType
        out = {}
        for name, call in (("device", mc.commands.send_device_query), ("tuning", mc.commands.get_tuning), ("vars", mc.commands.get_custom_vars)):
            try:
                ev = await call()
                if ev is not None and getattr(ev, "type", None) != EventType.ERROR and isinstance(ev.payload, dict):
                    out[name] = ev.payload
            except Exception:
                pass
        return out

    def settings(self):
        mc = self._mc()
        si = mc.self_info or {}
        r = self.run(self._reads(mc))
        dev, tun, var = r.get("device") or {}, r.get("tuning"), r.get("vars") or {}
        older = "Not available in this radio's firmware."
        def choice(key, section, label, value, choices, **k):
            ch = [list(c) for c in choices]
            if value is not None and value not in [c[0] for c in ch]:
                ch.append([value, "Other (%s)" % value])
            return dict({"key": key, "section": section, "label": label, "kind": "choice", "value": value, "choices": ch}, **k)
        out = [
            {"key": "name", "section": "Identity", "label": "Name", "kind": "text", "value": si.get("name") or "", "max": 31,
             "hint": "Shown to everyone who receives this radio's adverts."},
            {"key": "ble_pin", "section": "Identity", "label": "Bluetooth PIN", "kind": "text", "secret": True, "kept": True, "value": "", "max": 6,
             "hint": "The 6-digit code a phone enters to pair over Bluetooth. Leave blank to keep the current one.",
             **({} if "ble_pin" in dev else {"off": older})},
            {"key": "radio_freq", "section": "Radio", "label": "Frequency (MHz)", "kind": "number", "value": si.get("radio_freq"), "min": 137, "max": 1020, "step": 0.001,
             "hint": "Frequency, bandwidth, spreading factor and coding rate must match the other radios on the mesh and must be legal where the radio operates."},
            {"key": "radio_bw", "section": "Radio", "label": "Bandwidth (kHz)", "kind": "number", "value": si.get("radio_bw"), "min": 7.8, "max": 500, "step": 0.01},
            {"key": "radio_sf", "section": "Radio", "label": "Spreading factor", "kind": "number", "value": si.get("radio_sf"), "min": 5, "max": 12},
            {"key": "radio_cr", "section": "Radio", "label": "Coding rate", "kind": "number", "value": si.get("radio_cr"), "min": 5, "max": 8},
            {"key": "tx_power", "section": "Radio", "label": "Transmit power (dBm)", "kind": "number", "value": si.get("tx_power"), "min": 1, "max": si.get("max_tx_power") or 30,
             "hint": "Highest this radio allows: %s dBm." % (si.get("max_tx_power") or "?")},
            {"key": "repeat", "section": "Radio", "label": "Repeat packets from other radios (client repeat)", "kind": "bool", "value": bool(dev.get("repeat")),
             **({"hint": "Off by default. The firmware allows this only on some frequencies."} if "repeat" in dev else {"off": older})},
            {"key": "rx_delay", "section": "Timing", "label": "Receive delay base", "kind": "number", "value": (tun or {}).get("rx_delay", 0) / 1000.0, "min": 0, "max": 20, "step": 0.1,
             **({"hint": "How long a repeater waits before forwarding a weak packet. Use 0 for a companion radio."} if tun else {"off": older})},
            {"key": "airtime_factor", "section": "Timing", "label": "Airtime factor", "kind": "number", "value": (tun or {}).get("airtime_factor", 1000) / 1000.0, "min": 0, "max": 9, "step": 0.1,
             **({"hint": "Quiet time after sending, as a multiple of airtime. Usually 1."} if tun else {"off": older})},
            choice("adv_loc_policy", "Position", "Include location in adverts", si.get("adv_loc_policy"),
                   [[0, "No"], [1, "Yes, the location below"]],
                   hint="No by default. With Yes, anyone who receives an advert sees this location."),
            {"key": "adv_lat", "section": "Position", "label": "Latitude", "kind": "number", "value": si.get("adv_lat"), "min": -90, "max": 90, "step": 0.000001},
            {"key": "adv_lon", "section": "Position", "label": "Longitude", "kind": "number", "value": si.get("adv_lon"), "min": -180, "max": 180, "step": 0.000001,
             "hint": "0, 0 means no location. Used only when location is included in adverts."},
            choice("telemetry_mode_base", "Telemetry", "Share battery and basic readings with", si.get("telemetry_mode_base"), self.TELEMETRY),
            choice("telemetry_mode_loc", "Telemetry", "Share location with", si.get("telemetry_mode_loc"), self.TELEMETRY),
            choice("telemetry_mode_env", "Telemetry", "Share sensor readings with", si.get("telemetry_mode_env"), self.TELEMETRY,
                   hint="Give a contact permission in its details."),
            {"key": "manual_add_contacts", "section": "Contacts", "label": "Add contacts manually only", "kind": "bool", "value": bool(si.get("manual_add_contacts")),
             "hint": "When off, every radio heard advertising is added as a contact. This radio holds up to %s contacts." % (dev.get("max_contacts") or "?")},
            choice("multi_acks", "Messages", "Acknowledgments for direct messages", si.get("multi_acks"), [[0, "One"], [1, "Two (helps on weak links)"]]),
            choice("path_hash_mode", "Paths", "Path hash size", dev.get("path_hash_mode"), [[0, "1 byte (most meshes)"], [1, "2 bytes"], [2, "3 bytes"]],
                   **({"hint": "Must match the rest of the mesh. Larger sizes tell repeaters apart better in busy meshes, but allow fewer hops."} if "path_hash_mode" in dev else {"off": older})),
        ]
        for k, v in sorted(var.items()):
            out.append({"key": "var." + k, "section": "Device", "label": "Firmware setting: " + k, "kind": "text", "value": str(v), "max": 40,
                        "hint": "A setting specific to this radio's firmware (for example gps)."})
        if dev:
            out.append({"key": "firmware", "section": "Device", "label": "Firmware", "kind": "text", "value": "%s %s (%s)" % (dev.get("model") or "", dev.get("ver") or "", dev.get("fw_build") or ""),
                        "off": "Read from the radio. Use the flasher to update firmware."})
        return out

    async def _set_settings(self, mc, want, now):
        done = []
        if "name" in want:
            self.ok(await mc.commands.set_name(want["name"]), "writing the name")
            done.append("name")
        if "ble_pin" in want:
            self.ok(await mc.commands.set_devicepin(int(want["ble_pin"])), "writing the Bluetooth PIN")
            done.append("Bluetooth PIN")
        if any(k.startswith("radio_") for k in want) or "repeat" in want:
            v = lambda k: want.get(k, now[k]["value"])
            rep = None if now["repeat"].get("off") else int(bool(v("repeat")))
            try:
                self.ok(await mc.commands.set_radio(float(v("radio_freq")), float(v("radio_bw")), int(v("radio_sf")), int(v("radio_cr")), rep), "writing the radio settings")
            except RadioError:
                if rep:                                  # the firmware allows client repeat only on a few frequencies
                    raise RadioError("The radio refused: client repeat is on, and MeshCore allows it only on certain frequencies "
                                     "(usually %s MHz). Turn off \"Repeat packets from other radios\" to use %.3f MHz."
                                     % (", ".join("%.3f" % (k / 1000) for k in REPEAT_KHZ), float(v("radio_freq"))))
                raise
            done.append("radio settings")
        if "tx_power" in want:
            self.ok(await mc.commands.set_tx_power(int(want["tx_power"])), "writing the transmit power")
            done.append("transmit power")
        if "rx_delay" in want or "airtime_factor" in want:
            v = lambda k: want.get(k, now[k]["value"])
            self.ok(await mc.commands.set_tuning(int(round(float(v("rx_delay")) * 1000)), int(round(float(v("airtime_factor")) * 1000))), "writing the timing")
            done.append("timing")
        if "adv_lat" in want or "adv_lon" in want:
            v = lambda k: want.get(k, now[k]["value"]) or 0
            self.ok(await mc.commands.set_coords(float(v("adv_lat")), float(v("adv_lon"))), "writing the location")
            done.append("location")
        others = ("manual_add_contacts", "telemetry_mode_base", "telemetry_mode_loc", "telemetry_mode_env", "adv_loc_policy", "multi_acks")
        if any(k in want for k in others):
            si = dict(mc.self_info or {})
            infos = {k: (want[k] if k in want else si.get(k, 0)) for k in others}
            infos = {k: (bool(x) if k == "manual_add_contacts" else int(x or 0)) for k, x in infos.items()}
            self.ok(await mc.commands.set_other_params_from_infos(infos), "writing the advert, contact and telemetry settings")
            done.append("advert, contact and telemetry settings")
        if "path_hash_mode" in want:
            self.ok(await mc.commands.set_path_hash_mode(int(want["path_hash_mode"])), "writing the path size")
            done.append("path size")
        for k in [k for k in want if k.startswith("var.")]:
            self.ok(await mc.commands.set_custom_var(k[4:], str(want[k])), "writing " + k[4:])
            done.append(k[4:])
        if done:
            await mc.commands.send_appstart()          # reads the radio's own details again
        return done

    def regions(self):
        """MeshCore's suggested radio settings by region (presets.json, kept with the plugin)."""
        import json as _json, os as _os
        with open(_os.path.join(_os.path.dirname(__file__), "presets.json")) as fh:
            doc = _json.load(fh)
        return [{"id": p["id"], "name": p["name"], "source": doc["source"],
                 "note": "%.3f MHz, %g kHz, SF%d, CR%d" % (p["frequency_mhz"], p["bandwidth_khz"], p["spreading_factor"], p["coding_rate"]),
                 # client repeat off: the presets are for ordinary use, and the firmware refuses most frequencies with it on
                 "values": {"radio_freq": p["frequency_mhz"], "radio_bw": p["bandwidth_khz"], "radio_sf": p["spreading_factor"], "radio_cr": p["coding_rate"],
                            "repeat": False}}
                for p in doc["presets"]]

    def set_settings(self, values):
        now = {f["key"]: f for f in self.settings()}
        want = {}
        for k, v in values.items():
            f = now.get(k)
            if f is None:
                raise RadioError("Unknown setting: %s" % k)
            if f.get("off"):
                raise RadioError("%s cannot be changed here." % f["label"])
            if k == "ble_pin":
                v = str(v or "").strip()
                if not v:
                    continue
                if not (v.isdigit() and len(v) == 6):
                    raise RadioError("The Bluetooth PIN is six digits.")
            elif f["kind"] == "bool":
                v = bool(v)
            elif f["kind"] == "choice":
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    raise RadioError("%s: choose one of the choices." % f["label"])
                if v not in [c[0] for c in f["choices"]]:
                    raise RadioError("%s: choose one of the choices." % f["label"])
            elif f["kind"] == "text":
                v = str(v).strip()
                if (not v and k == "name") or len(v.encode("utf-8")) > f["max"]:
                    raise RadioError("%s must be 1 to %d characters." % (f["label"], f["max"]))
            else:
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    raise RadioError("%s must be a number." % f["label"])
                if not f["min"] <= v <= f["max"]:
                    raise RadioError("%s must be %s to %s." % (f["label"], f["min"], f["max"]))
            if v != f["value"]:
                want[k] = v
        done = self.run(self._set_settings(self._mc(), want, now)) if want else []
        if done:
            si = self.mc.self_info or {}
            self.me = dict(self.me, name=si.get("name"))
            self.emit("status", {"state": self.state, "error": self.error, "me": self.me})
        return done

    def action(self, name):
        if name == "sync_clock":
            return sync_time(self)
        if name == "reboot":
            self.run(self._mc().commands.reboot())
            return "The radio is restarting; MeshFu connects again when it is back."
        if name not in ("advert", "advert_flood"):
            raise RadioError("Unknown action.")
        self.ok(self.run(self._mc().commands.send_advert(flood=name == "advert_flood")), "sending the advert")
        return "advert sent"

    # ---- backup and restore
    async def _snapshot(self, mc, with_private_key):
        si = dict(mc.self_info or {})
        snap = {"node_id": si.get("public_key"), "name": si.get("name"), "has_private_key": False,
                "self_info": {k: v for k, v in si.items() if not isinstance(v, (bytes, bytearray))},
                "channels": [{"index": c["index"], "name": c["name"], "key_b64": c["key_b64"]} for c in await self._read_channels(mc) if c["used"]]}
        got = self.ok(await self._read_contacts(mc), "reading the contacts")
        known = dict(mc.contacts or {})
        known.update(got if isinstance(got, dict) else {})
        snap["contacts"] = {k: {a: b for a, b in c.items() if not isinstance(b, (bytes, bytearray))} for k, c in known.items()}
        if with_private_key:
            from meshcore import EventType
            ev = await mc.commands.export_private_key()
            if ev is None or ev.type != EventType.PRIVATE_KEY:
                raise RadioError("This radio does not export its identity key (disabled in the firmware).")
            key = ev.payload.get("private_key") if isinstance(ev.payload, dict) else ev.payload
            snap["private_key_b64"] = base64.b64encode(bytes(key)).decode()
            snap["has_private_key"] = True
        return snap

    def snapshot(self, with_private_key=False):
        return self.run(self._snapshot(self._mc(), with_private_key), timeout=120)

    async def _restore(self, mc, snap, parts):
        done = []
        si = snap.get("self_info") or {}
        if "identity" in parts:
            if snap.get("private_key_b64"):
                self.ok(await mc.commands.import_private_key(base64.b64decode(snap["private_key_b64"])), "writing the identity key")
                done.append("identity key")
            if snap.get("name"):
                self.ok(await mc.commands.set_name(str(snap["name"])), "writing the name")
                done.append("name")
        if "radio" in parts and si.get("radio_freq"):
            self.ok(await mc.commands.set_radio(float(si["radio_freq"]), float(si["radio_bw"]), int(si["radio_sf"]), int(si["radio_cr"])), "writing the radio settings")
            if si.get("tx_power") is not None:
                self.ok(await mc.commands.set_tx_power(int(si["tx_power"])), "writing the transmit power")
            done.append("radio settings")
        if "channels" in parts:
            for c in snap.get("channels") or []:
                self.ok(await mc.commands.set_channel(int(c["index"]), c["name"], base64.b64decode(c["key_b64"])), "writing channel %s" % c["index"])
            done.append("%d channels" % len(snap.get("channels") or []))
        if "contacts" in parts:
            n = 0
            for key, c in (snap.get("contacts") or {}).items():
                c = dict(c)
                c.setdefault("public_key", key)
                self.ok(await mc.commands.add_contact(c), "writing contact %s" % (c.get("adv_name") or key[:12]))
                n += 1
            done.append("%d contacts" % n)
        if "identity" in parts or "radio" in parts:
            try:
                await mc.commands.reboot()
                done.append("restart")
            except Exception:
                pass
        return done

    def restore(self, snap, parts):
        done = self.run(self._restore(self._mc(), snap, set(parts)), timeout=300)
        self._channels = None
        return done


def lpp_value(v):
    """One reading from a MeshCore node, as words."""
    if isinstance(v, dict):
        return ", ".join("%s %s" % (k, lpp_value(x)) for k, x in v.items())
    if isinstance(v, float):
        return "%g" % round(v, 3)
    return str(v)


# ---- repeaters and room servers: signing in, their state, and their command line
STATUS_WORDS = (("bat", "Battery", "mV"), ("uptime", "Running for", "s"), ("noise_floor", "Noise floor", "dBm"), ("last_rssi", "Last RSSI", "dBm"), ("last_snr", "Last SNR", "dB"),
                ("tx_queue_len", "Transmit queue", ""), ("nb_recv", "Packets received", ""), ("nb_sent", "Packets sent", ""), ("airtime", "Transmit airtime", "s"),
                ("rx_airtime", "Receive airtime", "s"), ("sent_flood", "Sent, flood", ""), ("sent_direct", "Sent, direct", ""), ("recv_flood", "Received, flood", ""),
                ("recv_direct", "Received, direct", ""), ("direct_dups", "Repeats, direct", ""), ("flood_dups", "Repeats, flood", ""))


def _need_contact(self, node_id):
    c = (self._mc().contacts or {}).get(node_id)
    if c is None:
        raise RadioError("That node is not in the radio's contacts.")
    return c


def remote_login(self, node_id, password=""):
    self.ok(self.run(self._mc().commands.send_login(_need_contact(self, node_id), str(password or ""))), "signing in")
    return "Sign-in sent. Waiting for the response."


def remote_logout(self, node_id):
    self.ok(self.run(self._mc().commands.send_logout(_need_contact(self, node_id))), "signing out")
    return "signed out"


def remote_status(self, node_id):
    self.ok(self.run(self._mc().commands.send_statusreq(_need_contact(self, node_id))), "requesting its status")
    return "Status requested. The response can take a minute."


def remote_command(self, node_id, command):
    command = str(command or "").strip()
    if not command or len(command) > 160:
        raise RadioError("A command must be 1 to 160 characters.")
    self.ok(self.run(self._mc().commands.send_cmd(_need_contact(self, node_id), command)), "sending the command")
    _await_reply(self, node_id)
    return "Command sent. Waiting for the reply."


COMMAND_WAIT_S = 90                     # how long a command's reply is waited for before the tool says none came


def _await_reply(self, node_id):
    """After a command: if no reply comes in time, the command tool is told so (it would otherwise wait forever)."""
    timers = self.__dict__.setdefault("_cmd_timers", {})
    old = timers.pop(node_id, None)
    if old:
        old.cancel()

    def none_came():
        if timers.get(node_id) is t:
            timers.pop(node_id, None)
            self.emit("tool", {"tool": "command", "node_id": node_id, "ok": False, "t": time.time(),
                               "text": "No reply came. The node may be out of range, or you may need to sign in to it again."})
    t = threading.Timer(COMMAND_WAIT_S, none_came)
    t.daemon = True
    timers[node_id] = t
    t.start()


def _command_reply(self, key, text):
    t = self.__dict__.setdefault("_cmd_timers", {}).pop(key, None)
    if t:
        t.cancel()
    self.emit("tool", {"tool": "command", "node_id": key, "ok": True, "text": text[:600], "t": time.time()})


def remote_neighbours(self, node_id):
    self.run(self._mc().commands.req_neighbours_async(_need_contact(self, node_id)))
    return "Neighbors requested. The response can take a minute."


def sync_time(self):
    self.ok(self.run(self._mc().commands.set_time(int(time.time()))), "setting the clock")
    return "The radio's clock was set from the server."


def flood_scope(self, scope=""):
    """Limit which repeaters pass this radio's floods on, by a region name such as #valley; empty lifts the limit."""
    c = self._mc().commands
    self.ok(self.run(c.set_flood_scope(str(scope)) if scope else c.reset_flood_scope()), "setting the flood scope")
    return "Flood scope set to %s." % scope if scope else "Flood scope cleared."


def _on_remote(self, name, ev):
    p = ev.payload if isinstance(ev.payload, dict) else {"text": str(ev.payload)}
    key = full_key(self.mc.contacts if self.mc else {}, p.get("pubkey_prefix") or p.get("pubkey_pre") or "")
    say = lambda tool, ok, text, **more: self.emit("tool", dict({"tool": tool, "node_id": key, "ok": ok, "text": text, "t": time.time()}, **more))
    if name == "LOGIN_SUCCESS":
        say("login", True, "signed in" + (" as administrator" if p.get("is_admin") else ""))
    elif name == "LOGIN_FAILED":
        say("login", False, "Sign-in refused: wrong password, or this radio is not authorized.")
    elif name == "STATUS_RESPONSE":
        rows = [{"label": label, "value": ("%s %s" % (p[k], unit)).strip()} for k, label, unit in STATUS_WORDS if p.get(k) is not None]
        say("status", True, ", ".join("%s %s" % (r["label"], r["value"]) for r in rows[:6]), rows=rows)
    elif name == "CLI_REPLY":
        say("command", True, str(p.get("text") or p.get("reply") or p)[:600])
    elif name == "NEIGHBOURS_RESPONSE":
        rows = [{"label": full_key(self.mc.contacts if self.mc else {}, str(n.get("pubkey") or n.get("pubkey_prefix") or ""))[:16], "value": "SNR %s dB, %s s ago" % (n.get("snr"), n.get("secs_ago"))}
                for n in (p.get("neighbours") or [])]
        say("neighbours", True, "%d neighbors" % len(rows), rows=rows)


for _f in (remote_login, remote_logout, remote_status, remote_command, remote_neighbours, sync_time, flood_scope, _on_remote, _command_reply):
    setattr(MeshCoreDriver, _f.__name__, _f)
