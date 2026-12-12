"""Two things the Reticulum driver shows in MeshFu's own screens: chat rooms (Reticulum Relay Chat, through Loom's
Rooms plugin) as channels, and voice notes played in the page.

Rooms are MeshFu channels numbered from ROOM_BASE up, after the groups (0, 1, 2...). A room keeps its number for as
long as this radio exists, even when it is left and joined again, so its messages stay together. The numbers and the
last line passed on for each room are kept in rooms.json in the radio's folder, so lines said while MeshFu was not
listening are caught up from Loom's own history, once each.

A voice note received over LXMF is Codec2 (raw frames with no header: the mode is in the name Loom keeps it under,
voice-note-2400.c2) or Opus in an Ogg file. Codec2 is turned into a WAV file here, with pycodec2 (libcodec2,
LGPL-2.1), which the Reticulum plugin already carries; Ogg files are handed to the browser as they are."""
import hashlib, io, json, os, re, threading, wave

ROOM_BASE = 64                      # rooms are channels from here on; groups take 0, 1, 2...
ROOM_LINE = 350                     # a line in a room, in bytes (RRC's limit)
CATCH_UP = 50                       # lines fetched for a room seen for the first time
NOTE = re.compile(r"voice-note(?:-([0-9a-z]+))?\.(c2|ogg)")
CODEC2_RATES = {"700c": 700, "1200": 1200, "1300": 1300, "1400": 1400, "1600": 1600, "2400": 2400, "3200": 3200}
GUESSED_MODE = "2400"               # notes kept before Loom 0.99.3 have no mode in their name: Sideband sends Codec2 at 2400 bit/s
MAX_NOTE_S = 600                    # ten minutes at most is turned into sound (8 kHz, 16-bit: about 9.6 MB)
_LXMF_DELIVERY = hashlib.sha256(b"lxmf.delivery").digest()[:10]


def lxmf_address(identity_hash):
    """The LXMF address (lxmf.delivery destination) of a Reticulum identity, from the identity's hash: what a room
    line's sender is called elsewhere in MeshFu (their chat, their node)."""
    return hashlib.sha256(_LXMF_DELIVERY + bytes.fromhex(identity_hash)).digest()[:16].hex()


class RoomMap:
    """Room ("hub/room") -> {"index", "last"}: the channel number a room has, and the last line passed on."""

    def __init__(self, folder):
        self.path = os.path.join(folder, "rooms.json") if folder else None
        self.lock = threading.Lock()
        self.rooms = {}
        if self.path and os.path.isfile(self.path):
            try:
                with open(self.path, encoding="utf-8") as fh:
                    self.rooms = {k: {"index": int(v["index"]), "last": int(v.get("last") or 0)} for k, v in json.load(fh).items()}
            except (ValueError, KeyError, TypeError, OSError):
                self.rooms = {}

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".new"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(self.rooms, fh)
        os.replace(tmp, self.path)

    def entry(self, key):
        """The room's entry, numbered now if it is new. Returns (entry, new)."""
        with self.lock:
            e = self.rooms.get(key)
            if e:
                return e, False
            used = [v["index"] for v in self.rooms.values()]
            e = self.rooms[key] = {"index": max(used + [ROOM_BASE - 1]) + 1, "last": 0}
            self._save()
            return e, True

    def get(self, key):
        return self.rooms.get(key)

    def at(self, index):
        return next((k for k, v in self.rooms.items() if v["index"] == int(index)), None)

    def passed_on(self, key, line_id):
        """Whether this line is new for the room (and note it as passed on)."""
        with self.lock:
            e = self.rooms.get(key)
            if not e or int(line_id) <= e["last"]:
                return False
            e["last"] = int(line_id)
            self._save()
            return True


class GroupMap:
    """Loom group id -> the channel number it has in MeshFu (0, 1, 2... below ROOM_BASE), kept in groups.json in the
    radio's folder. A group keeps its number when an older one is deleted (here or on Loom's own page), so the stored
    history of each channel stays with its group. Numbered first in the order the groups were created, as before."""

    def __init__(self, folder):
        self.path = os.path.join(folder, "groups.json") if folder else None
        self.lock = threading.Lock()
        self.groups = {}
        if self.path and os.path.isfile(self.path):
            try:
                with open(self.path, encoding="utf-8") as fh:
                    self.groups = {str(k): int(v) for k, v in json.load(fh).items()}
            except (ValueError, TypeError, AttributeError, OSError):
                self.groups = {}

    def number(self, ids):
        """Group ids (oldest first) -> {id: index}; new groups get the next number never used before."""
        with self.lock:
            changed = False
            for gid in ids:
                if gid not in self.groups:
                    used = set(self.groups.values())
                    n = max(used | {-1}) + 1
                    if n >= ROOM_BASE:                   # all numbers used once: the lowest one no group has now
                        held = {self.groups[g] for g in ids if g in self.groups}
                        n = next((i for i in range(ROOM_BASE) if i not in held), None)
                        if n is None:
                            continue                     # more groups than channels: this one is not a channel
                        self.groups = {g: i for g, i in self.groups.items() if i != n}
                    self.groups[gid] = n
                    changed = True
            if changed and self.path:
                os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
                tmp = self.path + ".new"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(self.groups, fh)
                os.replace(tmp, self.path)
            return {g: self.groups[g] for g in ids if g in self.groups}


def note_kind(name):
    """For a voice note's name: ("c2", mode, guessed) or ("ogg", None, False); None when it is not a voice note."""
    m = NOTE.fullmatch(str(name or ""))
    if not m:
        return None
    if m.group(2) == "ogg":
        return "ogg", None, False
    return "c2", m.group(1) or GUESSED_MODE, m.group(1) is None


def codec2_wav(data, mode):
    """Raw Codec2 frames at a mode ("2400", "700c"...) -> a WAV file (8 kHz, 16-bit, mono). Raises ValueError for a
    mode that cannot be played here, ImportError when pycodec2 is missing."""
    rate = CODEC2_RATES.get(mode)
    if not rate:
        raise ValueError(mode)
    import pycodec2
    c2 = pycodec2.Codec2(rate)
    per, spf = c2.bytes_per_frame(), c2.samples_per_frame()
    frames = min(len(data) // per, MAX_NOTE_S * 8000 // spf)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        for i in range(frames):
            w.writeframes(c2.decode(data[i * per:(i + 1) * per]).astype("<i2").tobytes())
    return out.getvalue()
