"""Meshtastic heard with a software-defined radio, receive only.

An SDR receiver (an RTL-SDR and the like) with a LoRa decoder hears every Meshtastic packet in range on the
frequency and preset it is tuned to, including ones a single radio would not hand over. MeshFu does not run the
decoder: it takes the frames the decoder puts out and reads them, decrypting with the channel keys it is given.
Nothing is ever transmitted.

Where the frames come from, written as the radio's connection:
  sdr:udp:PORT             the decoder sends each frame to this server as one UDP datagram
  sdr:tcp:HOST:PORT        MeshFu connects and reads one frame a line
  sdr:zmq:tcp://HOST:PORT  a ZeroMQ publisher, as the gr-lora_sdr flowgraphs of the Meshtastic_SDR project use
A frame is the LoRa payload as it was on the air (the 16-byte Meshtastic header and what follows): raw bytes, the
same as hexadecimal text, or JSON {"payload": "<hex>", "rssi": -97, "snr": 6.5}.
"""
import base64, binascii, json, socket, threading, time

from meshfu.drivers.base import Driver, RadioError, fingerprint
from mfdrv_meshtastic.meshtastic_driver import Seen, is_private, read_packet
from mfdrv_meshtastic_mqtt.meshtastic_mqtt import channel_hash, envelope_to_packet

HEADER = 16


def parse_conn(conn):
    conn = (conn or "").strip()
    try:
        if conn.startswith("sdr:udp:") and 1 <= int(conn[8:]) <= 65535:
            return "udp", "", int(conn[8:])
        if conn.startswith("sdr:tcp:"):
            host, _, port = conn[8:].rpartition(":")
            if host and 1 <= int(port) <= 65535:
                return "tcp", host, int(port)
        if conn.startswith("sdr:zmq:tcp://"):
            host, _, port = conn[14:].rpartition(":")
            if host and 1 <= int(port) <= 65535:
                return "zmq", host, int(port)
    except ValueError:
        pass
    raise RadioError("Enter the decoder's output as sdr:udp:PORT, sdr:tcp:HOST:PORT or sdr:zmq:tcp://HOST:PORT.")


def read_frame(data):
    """What a decoder sent -> (frame bytes, rssi, snr), or None. A frame comes as hex, as JSON with the hex in payload
    (or data), or as the raw bytes. Text that is none of these (a decoder's status line, a JSON payload that is not
    hex) is not a frame: read as bytes it would make up nodes that are not there."""
    rssi = snr = None
    text = None
    try:
        text = data.decode("ascii").strip()
    except UnicodeDecodeError:
        pass
    if text is not None:
        if text[:1] == "{":
            try:
                d = json.loads(text)
            except (ValueError, RecursionError):            # broken, or nested deeper than Python reads: not a frame
                return None
            if not isinstance(d, dict):
                return None
            rssi, snr, text = d.get("rssi"), d.get("snr"), d.get("payload") or d.get("data") or ""
            if not isinstance(text, str):
                return None
            text = text.strip()
        if not (len(text) >= HEADER * 2 and len(text) % 2 == 0 and all(c in "0123456789abcdefABCDEF" for c in text)):
            return None
        data = binascii.unhexlify(text)
    return (data, rssi, snr) if HEADER < len(data) <= 256 else None


def frame_to_packet(frame, channels, rssi=None, snr=None):
    """A LoRa frame as it was on the air -> the packet as the Meshtastic library would hand it over, or None."""
    from meshtastic.protobuf import mesh_pb2, mqtt_pb2
    if len(frame) <= HEADER:
        return None
    to, frm, pid = (int.from_bytes(frame[i:i + 4], "little") for i in (0, 4, 8))
    flags, chan = frame[12], frame[13]
    if not frm or not pid:
        return None
    mp = mesh_pb2.MeshPacket(to=to, id=pid, hop_limit=flags & 0x07, want_ack=bool(flags & 0x08), hop_start=(flags >> 5) & 0x07, channel=chan, encrypted=bytes(frame[HEADER:]), rx_time=int(time.time()))
    setattr(mp, "from", frm)
    if isinstance(snr, (int, float)):
        mp.rx_snr = float(snr)
    if isinstance(rssi, (int, float)):
        mp.rx_rssi = int(rssi)
    # everything heard on the air is logged: a frame on none of our channels stays in the packet log as encrypted traffic
    pkt = envelope_to_packet(mqtt_pb2.ServiceEnvelope(packet=mp, channel_id="").SerializeToString(), channels, keep_unknown=True)
    if pkt:
        pkt["viaMqtt"] = bool(flags & 0x10)             # heard on the air; the flag says whether it had come through a broker on its way
        if "decoded" in pkt:                            # which of our channels it was on: the one whose mark the frame carries
            pkt["channel"] = next((i for i, c in enumerate(channels) if channel_hash(c["name"], c["key"]) == chan), 0)
    return pkt


class LoraSdrDriver(Driver):
    protocol, title, mark = "lora-sdr", "LoRa by SDR (receive only)", "SD"
    capabilities = ("receive_only", "channels", "position", "telemetry")
    max_text = 0

    def start(self):
        self.kind, self.host, self.port = parse_conn(self.conn)
        o = self.options
        self.chans = [{"name": str(c.get("name") or "LongFast"), "key": base64.b64decode(c.get("key_b64") or "AQ==")} for c in (o.get("channels") or [{"name": "LongFast", "key_b64": "AQ=="}])]
        self.me = {"id": "sdr-listener", "name": o.get("name") or "SDR listener"}
        self.alive, self.heard, self.unread = True, 0, 0
        self.set_state("connecting")
        threading.Thread(target=self._listen, daemon=True).start()

    def stop(self):
        self.alive = False
        self.set_state("disconnected")

    def _take(self, data):
        try:
            got = read_frame(data)
        except Exception:                                    # whatever one line holds, the link stays up
            got = None
        if not got:
            return
        self.heard += 1
        try:
            pkt = frame_to_packet(got[0], self.chans, got[1], got[2])
            if not hasattr(self, "_seen"):
                self._seen = Seen()
            if pkt and self._seen.again(pkt["from"], pkt.get("id")):
                return                                       # the same packet relayed by another node
            ev = read_packet(pkt, 0) if pkt else None
            if ev:
                self.emit("packet", ev)
            else:
                self.unread += 1
        except Exception as e:
            self.emit("log", {"level": "warning", "text": "SDR frame not read: %s" % e})

    def _listen(self):
        while self.alive:
            s = sock = None
            try:
                if self.kind == "udp":
                    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    s.bind(("0.0.0.0", self.port))
                    s.settimeout(2)
                    self.set_state("connected")
                    while self.alive:
                        try:
                            self._take(s.recvfrom(4096)[0])
                        except socket.timeout:
                            continue
                elif self.kind == "tcp":
                    s = socket.create_connection((self.host, self.port), timeout=10)
                    s.settimeout(None)
                    self.set_state("connected")
                    buf = b""
                    while self.alive:
                        data = s.recv(4096)
                        if not data:
                            raise OSError("the decoder closed the connection")
                        buf += data
                        while b"\n" in buf:
                            line, buf = buf.split(b"\n", 1)
                            self._take(line.strip())
                else:
                    try:
                        import zmq
                    except ImportError:
                        raise RadioError("Reading a ZeroMQ publisher needs the pyzmq package on this server (pip install pyzmq).")
                    sock = zmq.Context.instance().socket(zmq.SUB)
                    sock.setsockopt(zmq.SUBSCRIBE, b"")
                    sock.setsockopt(zmq.RCVTIMEO, 2000)
                    sock.connect("tcp://%s:%d" % (self.host, self.port))
                    self.set_state("connected")
                    while self.alive:
                        try:
                            self._take(sock.recv())
                        except zmq.Again:
                            continue
            except RadioError as e:
                self.set_state("error", str(e))
                return
            except OSError as e:
                if self.alive:
                    self.set_state("connecting", "The decoder's output is not reachable (%s). Trying again." % (str(e)[:100] or e.__class__.__name__))
                    time.sleep(5)
            except Exception as e:              # anything else (a ZeroMQ error after a network change): said, and tried again, not a silent end
                if self.alive:
                    self.set_state("error", "Reading the decoder failed (%s). Trying again." % (str(e)[:100] or e.__class__.__name__))
                    time.sleep(5)
            finally:
                for x in (s, sock):
                    try:
                        if x is not None:
                            x.close()
                    except Exception:
                        pass

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        raise RadioError("An SDR only listens. Nothing can be sent with it.")

    def channels(self):
        return [{"index": i, "used": True, "name": c["name"], "primary": i == 0, "private": is_private(c["key"]), "precision": None, "title": "",
                 "key_b64": base64.b64encode(c["key"]).decode(), "fp": fingerprint(c["key"])} for i, c in enumerate(self.chans)]
