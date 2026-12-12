"""Push-to-talk voice the way stock Meshtastic does it (the firmware's Audio module, AudioModule.cpp).

On the air: packets on port AUDIO_APP (9), sent to everyone, without acknowledgement, at the highest priority. Each
payload is a 4-byte header, c0 de c2 and the Codec2 mode, followed by whole Codec2 frames, as many as fit in one
packet (233 bytes). Sound is 8 kHz, 16-bit, mono. A transmission is simply packets one after another while the button
is held; the last one may be short.

The header's mode byte is the firmware's audio bitrate setting minus one: 0 is Codec2 3200, 1 2400, 2 1600, 3 1400,
4 1300, 5 1200. Bytes 6 and 7 are the firmware's "700" and "700B", old Codec2 modes that current Codec2 no longer has:
such sound cannot be played here, and the sender is told to choose 1300 or 1200 instead.

The firmware plays audio only where the region allows it (every region but EU_868) and only on fast enough channels
(the project says at least 2 kbit/s): MeshFu keeps to the same rules before it sends.
"""
MAGIC = b"\xc0\xde\xc2"
PORT = 9                                       # portnums_pb2.PortNum.AUDIO_APP
PAYLOAD = 233                                  # meshtastic_Constants_DATA_PAYLOAD_LEN
RATE = 8000                                    # samples a second
MODES = {0: 3200, 1: 2400, 2: 1600, 3: 1400, 4: 1300, 5: 1200}
OLD = {6: "700", 7: "700B"}
SEND_MODE = 4                                  # 1300 bit/s: a little over a second of speech in each packet
MAX_SECONDS = 60                               # one press, at most: the channel is everyone's
MIN_KBPS = 2.0
NO_AUDIO_REGIONS = {"EU_868"}
# the presets' data rates in kbit/s (Meshtastic's documentation)
PRESET_KBPS = {"SHORT_TURBO": 21.88, "SHORT_FAST": 10.94, "SHORT_SLOW": 6.25, "MEDIUM_FAST": 3.52, "MEDIUM_SLOW": 1.95,
               "LONG_FAST": 1.07, "LONG_MODERATE": 0.34, "LONG_SLOW": 0.18, "VERY_LONG_SLOW": 0.09}


class VoiceError(Exception):
    pass


def _codec(bitrate):
    try:
        import pycodec2
    except ImportError:
        raise VoiceError("Voice requires Codec2 (pycodec2), which is not installed with MeshFu.")
    return pycodec2.Codec2(bitrate)


def channel_kbps(lora):
    """The data rate of the radio's channel settings in kbit/s, from the preset or from bandwidth, spreading factor and
    coding rate. `lora` holds names and numbers: {use_preset, modem_preset, bandwidth, spread_factor, coding_rate}."""
    if lora.get("use_preset", True):
        return PRESET_KBPS.get(str(lora.get("modem_preset") or "LONG_FAST"))
    bw, sf, cr = float(lora.get("bandwidth") or 0), int(lora.get("spread_factor") or 0), int(lora.get("coding_rate") or 5)
    if not bw or not sf:
        return None
    bw = {31: 31.25, 62: 62.5, 7: 7.8, 10: 10.4, 15: 15.6, 20: 20.8, 41: 41.7}.get(int(bw), bw)            # as the firmware reads short values
    return sf * (bw * 1000 / 2 ** sf) * (4 / max(cr, 5)) / 1000


def may_send(lora):
    """None when this radio may send voice, else the reason in words."""
    region = str(lora.get("region") or "")
    if region in NO_AUDIO_REGIONS:
        return "Meshtastic does not allow voice in the %s region (its duty cycle limit is too low)." % region
    kbps = channel_kbps(lora)
    if kbps is None:
        return "The radio's channel speed is not known yet."
    if kbps < MIN_KBPS:
        return "This channel is too slow for voice (%.2f kbit/s; it needs at least %g). Stock Meshtastic plays voice only on fast settings such as Medium Fast or Short Fast." % (kbps, MIN_KBPS)
    return None


def read_payload(payload):
    """A received AUDIO_APP payload -> (bitrate, 16-bit PCM bytes at 8 kHz). Raises VoiceError with words otherwise."""
    payload = bytes(payload or b"")
    if len(payload) < 5 or payload[:3] != MAGIC:
        raise VoiceError("Not Codec2 voice.")
    mode = payload[3]
    if mode in OLD:
        raise VoiceError("Voice in Codec2 %s, which MeshFu cannot play. Set the sender's audio bitrate to 1300 or 1200." % OLD[mode])
    if mode not in MODES:
        raise VoiceError("Voice in an unknown Codec2 mode (%d)." % mode)
    bitrate = MODES[mode]
    c = _codec(bitrate)
    per = c.bytes_per_frame()
    body = payload[4:]
    out = bytearray()
    for i in range(0, len(body) - per + 1, per):
        out += bytes(c.decode(body[i:i + per]).astype("<i2").tobytes())
    return bitrate, bytes(out)


class Sender:
    """One press of the button: 16-bit PCM at 8 kHz in, ready-made AUDIO_APP payloads out, in order."""

    def __init__(self, mode=SEND_MODE):
        import numpy as np
        self.np, self.mode, self.c = np, mode, _codec(MODES[mode])
        self.per, self.samples = self.c.bytes_per_frame(), self.c.samples_per_frame()
        self.frames_per_packet = (PAYLOAD - len(MAGIC) - 1) // self.per
        self.pcm, self.frames, self.total = bytearray(), bytearray(), 0

    def _packet(self):
        return MAGIC + bytes([self.mode]) + bytes(self.frames)

    def add(self, pcm):
        """More sound; returns the payloads now full. Refuses past MAX_SECONDS."""
        if self.total + len(pcm) // 2 > MAX_SECONDS * RATE:
            raise VoiceError("One transmission is at most %d seconds." % MAX_SECONDS)
        self.total += len(pcm) // 2
        self.pcm += pcm
        out, step = [], self.samples * 2
        while len(self.pcm) >= step:
            block = self.np.frombuffer(bytes(self.pcm[:step]), dtype="<i2")
            del self.pcm[:step]
            self.frames += bytes(self.c.encode(block.astype(self.np.int16)))
            if len(self.frames) >= self.frames_per_packet * self.per:
                out.append(self._packet())
                self.frames = bytearray()
        return out

    def end(self):
        """The button let go: what is left, padded to a whole frame, as a last (short) payload, or nothing."""
        if self.pcm:
            pad = self.samples * 2 - len(self.pcm)
            block = self.np.frombuffer(bytes(self.pcm) + b"\0" * pad, dtype="<i2")
            self.frames += bytes(self.c.encode(block.astype(self.np.int16)))
            self.pcm = bytearray()
        out = [self._packet()] if self.frames else []
        self.frames = bytearray()
        return out

    @property
    def seconds(self):
        return self.total / RATE

