"""Meshtastic over MQTT: a broker that Meshtastic nodes pass their packets to, read without any radio of our own.

Written mqtt:HOST or mqtt:HOST:PORT (mqtts: for TLS). Options: {"user", "password", "root": "msh/US", "channels":
[{"name": "LongFast", "key_b64": "AQ=="}], "node": our own node number for sending (if absent, worked out from this
machine and the broker settings, so it stays the same across restarts), "listen_only": true to never publish}.
Packets are decrypted here with the keys given (the one-byte key "AQ==" stands for the well-known default key);
a packet on one of these channels that its key does not open is logged as encrypted, and a packet on any other
channel is left out. Everything heard this way is marked as having come through MQTT. Sending publishes to the
broker; whether it reaches the air depends on a node there having downlink switched on. A direct message is
encrypted with the channel's key only (not the recipient's own key), so it is sent only on a private channel, and
everyone with that channel's key can read it."""
import base64, hashlib, os, random, socket, threading, time

from meshfu.drivers.base import Driver, RadioError, fingerprint
from mfdrv_meshtastic.meshtastic_driver import DEFAULT_KEY, Seen, is_private, node_id, read_packet

BROADCAST = 0xFFFFFFFF


def parse_conn(conn):
    conn = (conn or "").strip()
    for scheme, tls, port in (("mqtts:", True, 8883), ("mqtt:", False, 1883)):
        if conn.startswith(scheme):
            host, _, p = conn[len(scheme):].rpartition(":")
            if not host:
                host, p = p, ""
            if host and (not p or p.isdigit()):
                return host, int(p or port), tls
    raise RadioError("Enter an MQTT broker as mqtt:HOST, mqtt:HOST:PORT or mqtts:HOST.")


def full_key(key):
    """The key as AES wants it: the one-byte stand-ins mean the well-known default key (with its last byte moved)."""
    key = bytes(key)
    if len(key) == 0:
        return None
    if len(key) == 1:
        return DEFAULT_KEY[:-1] + bytes([(DEFAULT_KEY[-1] + key[0] - 1) & 0xFF])
    return key


def channel_hash(name, key):
    h = 0
    for b in name.encode("utf-8") + (full_key(key) or b""):
        h ^= b
    return h


def crypt(key, packet_id, sender, data):
    """AES-CTR as Meshtastic uses it: the same call encrypts and decrypts."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    nonce = packet_id.to_bytes(8, "little") + sender.to_bytes(8, "little")
    c = Cipher(algorithms.AES(full_key(key)), modes.CTR(nonce)).encryptor()
    return c.update(data) + c.finalize()


def envelope_to_packet(raw, channels, keep_unknown=False):
    """One message from the broker -> the packet as the Meshtastic library would hand it over (see read_packet), or None.
    keep_unknown: a packet on none of these channels is handed over too, as encrypted traffic with no channel (a
    receiver listening to the air logs everything it hears; a broker's listener leaves other channels out)."""
    from google.protobuf import json_format
    from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2, telemetry_pb2
    env = mqtt_pb2.ServiceEnvelope()
    try:
        env.ParseFromString(raw)
    except Exception:
        return None
    mp = env.packet
    if not getattr(mp, "from"):
        return None
    named = next((i for i, c in enumerate(channels) if c["name"] == env.channel_id), None)
    out = {"from": getattr(mp, "from"), "to": mp.to, "id": mp.id, "rxTime": mp.rx_time or time.time(), "viaMqtt": True, "raw": mp, "wantAck": mp.want_ack,
           "hopLimit": mp.hop_limit, "channel": named}
    if mp.hop_start:
        out["hopStart"] = mp.hop_start
    if mp.rx_snr:
        out["rxSnr"] = mp.rx_snr
    if mp.rx_rssi:
        out["rxRssi"] = mp.rx_rssi
    data = None
    if mp.HasField("decoded"):
        data = mp.decoded
    elif mp.encrypted:
        for i, c in enumerate(channels):
            keyless = full_key(c["key"]) is None
            # a channel with no key sends its packets unencrypted: read only under its own name (any bytes could look like one)
            if c["name"] == env.channel_id or (not keyless and channel_hash(c["name"], c["key"]) == mp.channel):
                try:
                    d = mesh_pb2.Data()
                    d.ParseFromString(mp.encrypted if keyless else crypt(c["key"], mp.id, getattr(mp, "from"), mp.encrypted))
                    if d.portnum:
                        data, out["channel"] = d, i      # the slot whose key opened it, whatever name the gateway gave
                        break
                except Exception:
                    continue
    if out["channel"] is None:
        if not keep_unknown or data is not None:
            return None                          # none of this listener's channels: not filed under channel 0 (or any other)
        del out["channel"]                       # heard, unreadable, on no channel of ours: traffic for the packet log only
    if data is None:
        return out                               # one of ours, but its key does not open it: logged as encrypted
    port = portnums_pb2.PortNum.Name(data.portnum) if data.portnum in portnums_pb2.PortNum.values() else str(data.portnum)
    dec = out["decoded"] = {"portnum": port, "payload": data.payload}
    if data.request_id:
        dec["requestId"] = data.request_id
    if data.reply_id:
        dec["replyId"] = data.reply_id
    if data.emoji:
        dec["emoji"] = data.emoji
    try:
        if port == "TEXT_MESSAGE_APP":
            dec["text"] = data.payload.decode("utf-8", "replace")
        elif port == "POSITION_APP":
            p = mesh_pb2.Position()
            p.ParseFromString(data.payload)
            d = json_format.MessageToDict(p)
            if p.latitude_i or p.longitude_i:
                d["latitude"], d["longitude"] = p.latitude_i * 1e-7, p.longitude_i * 1e-7
            dec["position"] = d
        elif port == "NODEINFO_APP":
            u = mesh_pb2.User()
            u.ParseFromString(data.payload)
            dec["user"] = json_format.MessageToDict(u)
        elif port == "TELEMETRY_APP":
            t = telemetry_pb2.Telemetry()
            t.ParseFromString(data.payload)
            dec["telemetry"] = json_format.MessageToDict(t)
        elif port == "ROUTING_APP":
            r = mesh_pb2.Routing()
            r.ParseFromString(data.payload)
            dec["routing"] = json_format.MessageToDict(r) or {"errorReason": "NONE"}
    except Exception:
        pass
    return out


def text_envelope(text, sender, channel, to=BROADCAST, reply_to=None, packet_id=None):
    """A text message as an encrypted envelope for the broker -> (bytes, packet id)."""
    from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2
    data = mesh_pb2.Data(portnum=portnums_pb2.PortNum.TEXT_MESSAGE_APP, payload=text.encode("utf-8"))
    if reply_to:
        data.reply_id = int(reply_to)
    pid = packet_id or random.getrandbits(32) or 1
    mp = mesh_pb2.MeshPacket(to=to, id=pid, hop_limit=3, hop_start=3, channel=channel_hash(channel["name"], channel["key"]))
    setattr(mp, "from", sender)
    mp.encrypted = crypt(channel["key"], pid, sender, data.SerializeToString()) if full_key(channel["key"]) else data.SerializeToString()
    return mqtt_pb2.ServiceEnvelope(packet=mp, channel_id=channel["name"], gateway_id=node_id(sender)).SerializeToString(), pid


def own_number(host, port, root, user=None, name=None):
    """This listener's node number when none is set: the same on every start (a new one each time would make it a new node
    on the mesh, and replies to the old number would be lost), and different on other machines with the same settings."""
    try:
        machine = open("/etc/machine-id").read().strip()
    except OSError:
        machine = ""
    seed = "|".join(str(x or "") for x in (machine, socket.gethostname(), host, port, root, user, name))
    return 0x70000000 | int.from_bytes(hashlib.sha256(seed.encode()).digest()[:3], "big")


class MeshtasticMqttDriver(Driver):
    protocol, title, mark = "meshtastic-mqtt", "Meshtastic over MQTT", "MQ"
    capabilities = ("channels", "direct", "position", "replies", "telemetry", "mqtt_marks")
    max_text, key_lengths, max_name = 200, (0, 1, 16, 32), 11

    def start(self):
        import paho.mqtt.client as mqtt
        self.host, self.port, tls = parse_conn(self.conn)
        o = self.options
        self.root = (o.get("root") or "msh").strip("/")
        self.chans = [{"name": str(c.get("name") or "LongFast"), "key": base64.b64decode(c.get("key_b64") or "AQ==")} for c in (o.get("channels") or [{"name": "LongFast", "key_b64": "AQ=="}])]
        self.num = int(o.get("node") or own_number(self.host, self.port, self.root, o.get("user"), o.get("name")))
        self.me = {"id": node_id(self.num), "name": o.get("name") or "MQTT listener"}
        self._stopping = False
        self.set_state("connecting")
        try:
            c = self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="meshfu-%08x" % self.num)
        except AttributeError:                    # older paho
            c = self.client = mqtt.Client(client_id="meshfu-%08x" % self.num)
        if o.get("user"):
            c.username_pw_set(o["user"], o.get("password") or "")
        if tls:
            c.tls_set()
        c.on_connect = self._on_connect
        c.on_disconnect = self._on_disconnect
        c.on_message = self._on_message
        c.reconnect_delay_set(2, 60)
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            self.client.connect(self.host, self.port, keepalive=60)
            self.client.loop_forever(retry_first_connection=False)
        except Exception as e:
            if not self._stopping:
                self.set_state("error", str(e)[:200] or e.__class__.__name__)
                time.sleep(0.2)
                os._exit(3)

    def stop(self):
        self._stopping = True
        try:
            self.client.disconnect()
        except Exception:
            pass
        self.set_state("disconnected")

    def _on_connect(self, client, userdata, flags, rc, *more):
        code = getattr(rc, "value", rc)
        if code not in (0, "Success"):
            self.set_state("error", "The broker refused the connection (%s)." % rc)
            return
        client.subscribe("%s/2/e/#" % self.root)
        self.set_state("connected")

    def _on_disconnect(self, *a):
        if not self._stopping:
            self.set_state("connecting", "Connection to the broker lost. Reconnecting.")

    def _on_message(self, client, userdata, msg):
        try:
            pkt = envelope_to_packet(msg.payload, self.chans)
            if not hasattr(self, "_seen"):
                self._seen = Seen()
            if pkt and pkt["from"] != self.num and not self._seen.again(pkt["from"], pkt.get("id")):
                ev = read_packet(pkt, self.num)
                if ev:
                    ev["info"]["topic"] = msg.topic[:120]
                    self.emit("packet", ev)
        except Exception as e:
            self.emit("log", {"level": "warning", "text": "MQTT packet not read: %s" % e})

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        if self.state != "connected":
            raise RadioError("The broker is not connected.")
        if self.options.get("listen_only"):
            raise RadioError("This MQTT connection is set to listen only. Disable Listen only in its settings to send.")
        if emoji:
            raise RadioError("Reactions cannot be sent over MQTT.")
        if not text or len(text.encode()) > self.max_text:
            raise RadioError("A message must be 1 to %d bytes." % self.max_text)
        if not 0 <= int(channel or 0) < len(self.chans):
            raise RadioError("Channel not found.")
        ch = self.chans[int(channel or 0)]
        if peer and not is_private(ch["key"]):
            # sealed with the channel's key alone: on a channel with a published key (or none), anyone on the broker reads it
            raise RadioError("Direct messages over MQTT are encrypted only with the channel's key, and the key of %s is public. Send it on a private channel, or through a radio." % ch["name"])
        to = int(peer[1:], 16) if peer else BROADCAST
        raw, pid = text_envelope(text, self.num, ch, to=to, reply_to=reply_to)
        info = self.client.publish("%s/2/e/%s/%s" % (self.root, ch["name"], node_id(self.num)), raw)
        if info.rc != 0:
            raise RadioError("The broker did not accept the message.")
        # a direct message here is readable by everyone with the channel's key: said with its state, not shown as private
        return {"packet_id": pid, "from_id": self.me["id"], "from_name": self.me["name"],
                "ack": "sent: readable by anyone with the channel's key" if peer else "sent"}

    def channels(self):
        return [{"index": i, "used": True, "name": c["name"], "primary": i == 0, "private": is_private(c["key"]), "precision": None, "title": "",
                 "key_b64": base64.b64encode(c["key"]).decode(), "fp": fingerprint(c["key"])} for i, c in enumerate(self.chans)]
