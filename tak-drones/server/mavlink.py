"""A small MAVLink reader and writer: the frames of MAVLink 1 and 2 and the few messages this plugin needs. Written for
MeshFu from the public specification; no MAVLink library is used. It could not be tried on a real vehicle: the tests
check it against frames built by hand from the same specification.

What it follows (mavlink.io, the MAVLink Developer Guide):
  Packet serialization   https://mavlink.io/en/guide/serialization.html
      MAVLink 1 frame: 0xFE, payload length, sequence, system ID, component ID, message ID (1 byte), payload, checksum.
      MAVLink 2 frame: 0xFD, payload length, incompatibility flags, compatibility flags, sequence, system ID,
      component ID, message ID (3 bytes, little-endian), payload, checksum, and a 13-byte signature when the
      incompatibility flag 0x01 is set. A frame with an incompatibility flag this reader does not know is not read.
      Checksum: CRC-16/MCRF4XX (the "X.25" checksum: polynomial 0x1021 reflected, start 0xFFFF, nothing added at the
      end) over everything after the first byte up to the end of the payload, then over one more byte, the message's
      CRC_EXTRA. It is sent low byte first.
      CRC_EXTRA: the same checksum over the message's name and, for every field that is not an extension, in the order
      they are sent, its type and its name (each followed by a space) and its array length if it is an array; the two
      bytes of the result are XORed together.
      Order of fields in a payload: those that are not extensions sorted by the size of their type, largest first,
      keeping the order of the definition among equals; then the extensions in the order of the definition.
      MAVLink 2 leaves the zero bytes at the end of a payload out (never the first byte): a shorter payload is filled
      up with zeros. MAVLink 1 carries no extensions.
  Message definitions    https://mavlink.io/en/messages/common.html and https://mavlink.io/en/messages/minimal.html
      (the files common.xml and minimal.xml of github.com/mavlink/mavlink, read on 2026-12-12)
  Message signing        https://mavlink.io/en/guide/message_signing.html (signatures are skipped, never checked: there is no key)

The CRC_EXTRA of every message is worked out here from its definition and compared, when this file is loaded, with the
value the MAVLink project publishes in its generated headers: a field typed wrong in the list below cannot go unnoticed.
"""
import math, struct

V1, V2 = 0xFE, 0xFD
SIGNED = 0x01                                        # the one incompatibility flag there is: the frame carries a signature
SIGNATURE = 13
BUFFER_MOST = 8192                                   # bytes kept while looking for a frame

# name -> (struct letter, bytes)
TYPES = {"uint64_t": ("Q", 8), "int64_t": ("q", 8), "double": ("d", 8), "uint32_t": ("I", 4), "int32_t": ("i", 4), "float": ("f", 4),
         "uint16_t": ("H", 2), "int16_t": ("h", 2), "uint8_t": ("B", 1), "int8_t": ("b", 1), "char": ("c", 1)}

# id, name, the fields in the order of the definition (type:name), extensions after "|"
DEFINITIONS = """
0 HEARTBEAT uint8_t:type uint8_t:autopilot uint8_t:base_mode uint32_t:custom_mode uint8_t:system_status uint8_t:mavlink_version
1 SYS_STATUS uint32_t:onboard_control_sensors_present uint32_t:onboard_control_sensors_enabled uint32_t:onboard_control_sensors_health uint16_t:load uint16_t:voltage_battery int16_t:current_battery int8_t:battery_remaining uint16_t:drop_rate_comm uint16_t:errors_comm uint16_t:errors_count1 uint16_t:errors_count2 uint16_t:errors_count3 uint16_t:errors_count4 | uint32_t:onboard_control_sensors_present_extended uint32_t:onboard_control_sensors_enabled_extended uint32_t:onboard_control_sensors_health_extended
20 PARAM_REQUEST_READ uint8_t:target_system uint8_t:target_component char[16]:param_id int16_t:param_index
22 PARAM_VALUE char[16]:param_id float:param_value uint8_t:param_type uint16_t:param_count uint16_t:param_index
24 GPS_RAW_INT uint64_t:time_usec uint8_t:fix_type int32_t:lat int32_t:lon int32_t:alt uint16_t:eph uint16_t:epv uint16_t:vel uint16_t:cog uint8_t:satellites_visible | int32_t:alt_ellipsoid uint32_t:h_acc uint32_t:v_acc uint32_t:vel_acc uint32_t:hdg_acc uint16_t:yaw
30 ATTITUDE uint32_t:time_boot_ms float:roll float:pitch float:yaw float:rollspeed float:pitchspeed float:yawspeed
33 GLOBAL_POSITION_INT uint32_t:time_boot_ms int32_t:lat int32_t:lon int32_t:alt int32_t:relative_alt int16_t:vx int16_t:vy int16_t:vz uint16_t:hdg
74 VFR_HUD float:airspeed float:groundspeed int16_t:heading uint16_t:throttle float:alt float:climb
75 COMMAND_INT uint8_t:target_system uint8_t:target_component uint8_t:frame uint16_t:command uint8_t:current uint8_t:autocontinue float:param1 float:param2 float:param3 float:param4 int32_t:x int32_t:y float:z
76 COMMAND_LONG uint8_t:target_system uint8_t:target_component uint16_t:command uint8_t:confirmation float:param1 float:param2 float:param3 float:param4 float:param5 float:param6 float:param7
77 COMMAND_ACK uint16_t:command uint8_t:result | uint8_t:progress int32_t:result_param2 uint8_t:target_system uint8_t:target_component
86 SET_POSITION_TARGET_GLOBAL_INT uint32_t:time_boot_ms uint8_t:target_system uint8_t:target_component uint8_t:coordinate_frame uint16_t:type_mask int32_t:lat_int int32_t:lon_int float:alt float:vx float:vy float:vz float:afx float:afy float:afz float:yaw float:yaw_rate
147 BATTERY_STATUS uint8_t:id uint8_t:battery_function uint8_t:type int16_t:temperature uint16_t[10]:voltages int16_t:current_battery int32_t:current_consumed int32_t:energy_consumed int8_t:battery_remaining | int32_t:time_remaining uint8_t:charge_state uint16_t[4]:voltages_ext uint8_t:mode uint32_t:fault_bitmask
242 HOME_POSITION int32_t:latitude int32_t:longitude int32_t:altitude float:x float:y float:z float[4]:q float:approach_x float:approach_y float:approach_z | uint64_t:time_usec
245 EXTENDED_SYS_STATE uint8_t:vtol_state uint8_t:landed_state
253 STATUSTEXT uint8_t:severity char[50]:text | uint16_t:id uint8_t:chunk_seq
265 MOUNT_ORIENTATION uint32_t:time_boot_ms float:roll float:pitch float:yaw | float:yaw_absolute
269 VIDEO_STREAM_INFORMATION uint8_t:stream_id uint8_t:count uint8_t:type uint16_t:flags float:framerate uint16_t:resolution_h uint16_t:resolution_v uint32_t:bitrate uint16_t:rotation uint16_t:hfov char[32]:name char[160]:uri | uint8_t:encoding uint8_t:camera_device_id uint16_t:vfov
271 CAMERA_FOV_STATUS uint32_t:time_boot_ms int32_t:lat_camera int32_t:lon_camera int32_t:alt_camera int32_t:lat_image int32_t:lon_image int32_t:alt_image float[4]:q float:hfov float:vfov | uint8_t:camera_device_id uint8_t:stream_id
285 GIMBAL_DEVICE_ATTITUDE_STATUS uint8_t:target_system uint8_t:target_component uint32_t:time_boot_ms uint16_t:flags float[4]:q float:angular_velocity_x float:angular_velocity_y float:angular_velocity_z uint32_t:failure_flags | float:delta_yaw float:delta_yaw_velocity uint8_t:gimbal_device_id
"""
# the CRC_EXTRA of each as the MAVLink project publishes it (the generated C headers' MAVLINK_MESSAGE_CRCS)
PUBLISHED = {0: 50, 1: 124, 20: 214, 22: 220, 24: 24, 30: 39, 33: 104, 74: 20, 75: 158, 76: 152, 77: 143, 86: 5, 147: 154, 242: 104, 245: 130, 253: 83,
             265: 26, 269: 109, 271: 22, 285: 137}

# the numbers this plugin uses, from the same definitions
HEARTBEAT, SYS_STATUS, PARAM_REQUEST_READ, PARAM_VALUE, GPS_RAW_INT, ATTITUDE, GLOBAL_POSITION_INT, VFR_HUD = 0, 1, 20, 22, 24, 30, 33, 74
COMMAND_INT, COMMAND_LONG, COMMAND_ACK, SET_POSITION_TARGET_GLOBAL_INT, BATTERY_STATUS, HOME_POSITION, EXTENDED_SYS_STATE, STATUSTEXT = 75, 76, 77, 86, 147, 242, 245, 253
MOUNT_ORIENTATION, VIDEO_STREAM_INFORMATION, CAMERA_FOV_STATUS, GIMBAL_DEVICE_ATTITUDE_STATUS = 265, 269, 271, 285
MAV_TYPE_GCS, MAV_AUTOPILOT_ARDUPILOT, MAV_AUTOPILOT_INVALID, MAV_AUTOPILOT_PX4 = 6, 3, 8, 12
MAV_MODE_FLAG_ARMED, MAV_MODE_FLAG_CUSTOM = 128, 1
MAV_STATE = {0: "not initialized", 1: "starting", 2: "calibrating", 3: "standby", 4: "active", 5: "critical", 6: "emergency", 7: "powering off", 8: "flight terminated"}
MAV_COMP_AUTOPILOT, MAV_COMP_GCS = 1, 190            # MAV_COMP_ID_AUTOPILOT1; MAV_COMP_ID_MISSIONPLANNER, what a ground station calls itself
LANDED = {0: "", 1: "on the ground", 2: "in the air", 3: "taking off", 4: "landing"}
ON_GROUND, IN_AIR = 1, 2
FIX = {0: "no GPS", 1: "no fix", 2: "2D fix", 3: "3D fix", 4: "3D fix (DGPS)", 5: "3D fix (RTK float)", 6: "3D fix (RTK fixed)", 7: "static", 8: "3D fix (PPP)"}
RESULT = {0: "accepted", 1: "temporarily rejected", 2: "denied", 3: "unsupported", 4: "failed", 5: "in progress", 6: "cancelled",
          7: "accepted only as COMMAND_LONG", 8: "accepted only as COMMAND_INT", 9: "unsupported frame", 10: "not in control"}
ACCEPTED, IN_PROGRESS = 0, 5
MAV_FRAME_GLOBAL = 0                                 # latitude, longitude, altitude above mean sea level
PARAM_INTEGER_TYPES = {1: "B", 2: "b", 3: "H", 4: "h", 5: "I", 6: "i"}      # MAV_PARAM_TYPE of whole numbers of up to 32 bits -> struct letter
SEVERITY = {0: "emergency", 1: "alert", 2: "critical", 3: "error", 4: "warning", 5: "notice", 6: "info", 7: "debug"}


class MavError(ValueError):
    pass


def x25(data, crc=0xFFFF):
    """The checksum MAVLink uses (CRC-16/MCRF4XX), continued from crc."""
    for b in data:
        tmp = b ^ (crc & 0xFF)
        tmp = (tmp ^ (tmp << 4)) & 0xFF
        crc = ((crc >> 8) ^ (tmp << 8) ^ (tmp << 3) ^ (tmp >> 4)) & 0xFFFF
    return crc


class Message:
    """One message's definition: its fields as they are sent, and its CRC_EXTRA."""

    def __init__(self, msgid, name, base, extensions):
        self.id, self.name = msgid, name
        ordered = sorted(base, key=lambda f: -TYPES[f[0]][1])            # stable: equals keep the definition's order
        self.fields = ordered + list(extensions)                        # (type, name, array length or 0), as sent
        self.base_len = sum(TYPES[t][1] * (n or 1) for t, _, n in ordered)
        self.full_len = self.base_len + sum(TYPES[t][1] * (n or 1) for t, _, n in extensions)
        crc = x25((name + " ").encode())
        for t, field, n in ordered:
            crc = x25((t + " " + field + " ").encode(), crc)
            if n:
                crc = x25(bytes([n]), crc)
        self.crc_extra = (crc & 0xFF) ^ (crc >> 8)
        self.format = "<" + "".join(("%ds" % n if t == "char" else "%d%s" % (n, TYPES[t][0])) if n else TYPES[t][0] for t, _, n in self.fields)
        assert struct.calcsize(self.format) == self.full_len

    def pack(self, values, extensions=True):
        """The payload for these values (a field left out is zero). Text fields take a str, arrays a list."""
        unknown = [k for k in values if k not in {f[1] for f in self.fields}]
        if unknown:
            raise MavError("%s has no field %s." % (self.name, ", ".join(sorted(unknown))))
        flat = []
        for t, field, n in self.fields:
            v = values.get(field, "" if t == "char" else [0] * n if n else 0)
            if t == "char":
                raw = v if isinstance(v, bytes) else str(v).encode("ascii", "replace")
                if len(raw) > n:
                    raise MavError("%s.%s takes %d characters." % (self.name, field, n))
                flat.append(raw.ljust(n, b"\0"))
            elif n:
                if len(v) != n:
                    raise MavError("%s.%s takes %d values." % (self.name, field, n))
                flat.extend(v)
            else:
                flat.append(v)
        try:
            payload = struct.pack(self.format, *flat)
        except (struct.error, TypeError) as e:
            raise MavError("%s: a value does not fit its field (%s)." % (self.name, e))
        return payload if extensions else payload[:self.base_len]

    def unpack(self, payload):
        """The values in a payload that is already as long as the full message."""
        flat = list(struct.unpack(self.format, payload))
        out = {}
        for t, field, n in self.fields:
            if t == "char":
                raw = flat.pop(0).split(b"\0", 1)[0]
                out[field] = "".join(chr(b) for b in raw if 32 <= b < 127)
            elif n:
                out[field], flat = flat[:n], flat[n:]
            else:
                out[field] = flat.pop(0)
        return out


def _load():
    out = {}
    for line in DEFINITIONS.strip().splitlines():
        head, _, tail = line.partition(" | ")
        parts = head.split()
        msgid, name = int(parts[0]), parts[1]

        def fields(words):
            got = []
            for w in words:
                t, _, field = w.partition(":")
                n = 0
                if t.endswith("]"):
                    t, _, count = t[:-1].partition("[")
                    n = int(count)
                got.append((t, field, n))
            return got
        m = Message(msgid, name, fields(parts[2:]), fields(tail.split()))
        if PUBLISHED.get(msgid) != m.crc_extra:
            raise MavError("The definition of %s here does not give the published CRC_EXTRA (%s, not %s)." % (name, m.crc_extra, PUBLISHED.get(msgid)))
        out[msgid] = m
    return out


MESSAGES = _load()
NAMES = {m.name: m for m in MESSAGES.values()}


def pack(msgid, values, sysid, compid, seq=0, version=2):
    """One frame, unsigned. MAVLink 2 by default (zero bytes at the end of the payload left out); version 1 for a
    message whose ID fits one byte, without its extensions."""
    m = MESSAGES.get(msgid)
    if m is None:
        raise MavError("Message %s is not one this plugin writes." % msgid)
    if not (0 < sysid < 256 and 0 < compid < 256):
        raise MavError("System and component IDs are 1 to 255.")
    if version == 2:
        payload = m.pack(values).rstrip(b"\0") or b"\0"
        head = struct.pack("<BBBBBBBHB", V2, len(payload), 0, 0, seq & 255, sysid, compid, msgid & 0xFFFF, msgid >> 16)
    elif version == 1:
        if msgid > 255:
            raise MavError("%s cannot be sent as MAVLink 1." % m.name)
        payload = m.pack(values, extensions=False)
        head = struct.pack("<BBBBBB", V1, len(payload), seq & 255, sysid, compid, msgid)
    else:
        raise MavError("MAVLink version 1 or 2.")
    crc = x25(bytes([m.crc_extra]), x25(head[1:] + payload))
    return head + payload + struct.pack("<H", crc)


class Frame:
    __slots__ = ("id", "name", "sysid", "compid", "seq", "version", "signed", "fields", "payload")

    def __init__(self, m, sysid, compid, seq, version, signed, fields, payload):
        self.id, self.name, self.sysid, self.compid, self.seq, self.version, self.signed, self.fields, self.payload = m.id, m.name, sysid, compid, seq, version, signed, fields, payload


class Parser:
    """Frames out of a stream of bytes. A frame whose checksum is wrong, whose length does not fit its message or whose
    flags are not understood is refused and counted; so is a message this plugin has no definition for (skipped whole,
    since its checksum cannot be checked without its CRC_EXTRA)."""

    def __init__(self):
        self.buf = bytearray()
        self.good = self.bad = self.unknown = self.skipped = 0

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            start = next((i for i, b in enumerate(self.buf) if b in (V1, V2)), -1)
            if start < 0:
                self.skipped += len(self.buf)
                self.buf.clear()
                break
            if start:
                self.skipped += start
                del self.buf[:start]
            v2 = self.buf[0] == V2
            head = 10 if v2 else 6
            if len(self.buf) < head:
                break
            n = self.buf[1]
            if v2:
                incompat = self.buf[2]
                if incompat & ~SIGNED:                               # a way of framing this reader does not know
                    self.bad += 1
                    del self.buf[:1]
                    continue
                msgid = self.buf[7] | (self.buf[8] << 8) | (self.buf[9] << 16)
                seq, sysid, compid = self.buf[4], self.buf[5], self.buf[6]
                total = head + n + 2 + (SIGNATURE if incompat & SIGNED else 0)
            else:
                incompat, msgid = 0, self.buf[5]
                seq, sysid, compid = self.buf[2], self.buf[3], self.buf[4]
                total = head + n + 2
            if len(self.buf) < total:
                break
            m = MESSAGES.get(msgid)
            if m is None:
                self.unknown += 1
                del self.buf[:total]
                continue
            payload = bytes(self.buf[head:head + n])
            crc = x25(bytes([m.crc_extra]), x25(bytes(self.buf[1:head + n])))
            fits = (0 < n) if v2 else (n == m.base_len)              # MAVLink 2: any length (zeros cut, or newer extensions); MAVLink 1: exactly the message
            if not fits or crc != (self.buf[head + n] | (self.buf[head + n + 1] << 8)) or sysid == 0:
                self.bad += 1
                del self.buf[:1]                                     # not a frame after all: look again from the next byte
                continue
            del self.buf[:total]
            full = payload[:m.full_len].ljust(m.full_len, b"\0")
            try:
                fields = m.unpack(full)
            except struct.error:
                self.bad += 1
                continue
            self.good += 1
            out.append(Frame(m, sysid, compid, seq, 2 if v2 else 1, bool(incompat & SIGNED), fields, full))
        if len(self.buf) > BUFFER_MOST:                              # never more kept than a few frames
            self.skipped += len(self.buf) - BUFFER_MOST
            del self.buf[:len(self.buf) - BUFFER_MOST]
        return out


def param_number(frame, bytewise):
    """The number in a PARAM_VALUE (https://mavlink.io/en/services/parameter.html, "Parameter Encoding"): the value's
    four bytes are the whole number itself when the vehicle encodes bytewise (PX4) and the parameter is a whole
    number; else they are a float holding its value (ArduPilot)."""
    raw = frame.payload[:4]                                          # param_value is the first field sent
    letter = PARAM_INTEGER_TYPES.get(frame.fields["param_type"])
    if bytewise and letter:
        return float(struct.unpack("<" + letter, raw[:struct.calcsize(letter)])[0])
    value = struct.unpack("<f", raw)[0]
    return value if math.isfinite(value) else None
