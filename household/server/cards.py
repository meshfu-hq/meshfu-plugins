"""What a card carries: a private channel's links for the Meshtastic and MeshCore apps, QR codes drawn here, and join
codes signed by this server.

The Meshtastic link is the app's own "add a channel" link (https://meshtastic.org/e/?add=true#...), a ChannelSet
written by hand in the protobuf wire format (field numbers from meshtastic/protobufs apponly.proto and channel.proto):
ChannelSet.settings = 1; ChannelSettings.psk = 2, name = 3, module_settings = 7; ModuleSettings.position_precision = 1.
The MeshCore link is the app's channel link, meshcore://channel/add?name=...&secret=<32 hex digits>.

A join code is the payload (JSON, base64url) and an HMAC-SHA256 of it under a key only this server holds, cut to 16
bytes: "<payload>.<mac>". It says which household or group, which person, a random number used once, and when it ends.
"""
import base64, hashlib, hmac, json, secrets, time
from urllib.parse import quote


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _field(num, data):
    return bytes([num << 3 | 2]) + _varint(len(data)) + data


def channel_settings(name, key, precision=0):
    """One ChannelSettings: the key, the name (at most 11 bytes, as the app allows) and how exactly positions go out
    on it (0: none; 32: exact)."""
    name = name.encode()[:11].decode("utf-8", "ignore").encode()
    module = (bytes([0x08]) + _varint(int(precision))) if precision else b""
    return _field(2, bytes(key)) + _field(3, name) + _field(7, module)


def meshtastic_add_url(name, key, precision=0):
    """The link the Meshtastic app reads to ADD one channel, keeping the ones a radio already has."""
    cs = _field(1, channel_settings(name, key, precision))
    return "https://meshtastic.org/e/?add=true#" + base64.urlsafe_b64encode(cs).decode().rstrip("=")


def meshcore_add_url(name, key):
    """The MeshCore app's channel link (a 16-byte key only)."""
    if len(key) != 16:
        return ""
    return "meshcore://channel/add?name=%s&secret=%s" % (quote(name, safe=""), bytes(key).hex())


def new_key():
    """A channel key: 16 random bytes (AES-128, which both Meshtastic and MeshCore channels use)."""
    return secrets.token_bytes(16)


def qr_svg(text):
    """A QR code as an SVG picture, drawn on this server so that the key never goes to another service."""
    import qrcode, qrcode.image.svg
    q = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4, image_factory=qrcode.image.svg.SvgPathImage)
    q.add_data(text)
    q.make(fit=True)
    return q.make_image().to_string(encoding="unicode")


def _b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(secret, payload):
    """A join code: the payload and this server's mark on it."""
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    mac = hmac.new(secret, body.encode(), hashlib.sha256).digest()[:16]
    return body + "." + _b64(mac)


def read(secret, code, now=None):
    """The payload of a join code made here, or None: not ours, changed, or over."""
    try:
        body, mac = str(code).strip().split(".", 1)
        if not hmac.compare_digest(_unb64(mac), hmac.new(secret, body.encode(), hashlib.sha256).digest()[:16]):
            return None
        payload = json.loads(_unb64(body))
    except Exception:
        return None
    if not isinstance(payload, dict) or (payload.get("until") and payload["until"] < (now or time.time())):
        return None
    return payload
