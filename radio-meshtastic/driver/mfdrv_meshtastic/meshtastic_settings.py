"""The settings a Meshtastic radio holds, as the page shows them: sections in the order of the Meshtastic app's menu,
plain names and hints for each setting, and the checks on what the page sends back. Also the words for readings a
node answers with, and how the answer to a route trace is read."""
import os, re

from meshfu.drivers.base import RadioError


def node_id(num):
    return "!%08x" % num


def route_hops(p, my_num):
    """The answer to a route trace as [{"id", "snr"}] from this radio to the far node; snr is None where not given."""
    from meshtastic.protobuf import mesh_pb2
    rd = mesh_pb2.RouteDiscovery()
    rd.ParseFromString((p.get("decoded", {}) or {}).get("payload") or b"")
    nums = [p.get("to") if p.get("to") is not None else my_num] + list(rd.route) + [p.get("from")]
    snrs = [None] + [None if v == -128 else v / 4.0 for v in rd.snr_towards]
    return [{"id": node_id(n) if n is not None else "?", "snr": snrs[i] if i < len(snrs) and len(snrs) == len(nums) else None} for i, n in enumerate(nums)]


def hops_of(packet):
    if packet.get("hopStart") is None:
        return None
    return packet.get("hopStart", 0) - packet.get("hopLimit", 0)


# The radio's settings, in the order of the Meshtastic app's menu: (where they live, name, title).
SECTIONS = (
    ("local", "lora", "LoRa"), ("local", "device", "Device"), ("local", "position", "Position"), ("local", "power", "Power"),
    ("local", "network", "Network"), ("local", "display", "Display"), ("local", "bluetooth", "Bluetooth"), ("local", "security", "Security"),
    ("module", "mqtt", "MQTT"), ("module", "serial", "Serial"), ("module", "external_notification", "External notification"),
    ("module", "store_forward", "Store and forward"), ("module", "range_test", "Range test"), ("module", "telemetry", "Telemetry"),
    ("module", "canned_message", "Canned messages"), ("module", "audio", "Audio"), ("module", "remote_hardware", "Remote hardware"),
    ("module", "neighbor_info", "Neighbor info"), ("module", "ambient_lighting", "Ambient lighting"),
    ("module", "detection_sensor", "Detection sensor"), ("module", "paxcounter", "Paxcounter"),
)
WORDS = {"gps": "GPS", "mqtt": "MQTT", "tls": "TLS", "ip": "IP", "dns": "DNS", "ntp": "NTP", "wifi": "Wi-Fi", "led": "LED", "gpio": "GPIO",
         "pwm": "PWM", "i2s": "I2S", "ptt": "PTT", "secs": "(seconds)", "ms": "(ms)", "id": "ID", "json": "JSON", "nmea": "NMEA", "ble": "Bluetooth",
         "oled": "OLED", "tft": "TFT", "utc": "UTC", "ipv4": "IPv4", "ipv6": "IPv6", "adc": "ADC", "tak": "TAK", "dhcp": "DHCP", "api": "API"}
# What each setting is called here. A setting newer than this list gets a name made from the firmware's own.
LABELS = {
    "lora.use_preset": "Use a modem preset", "lora.modem_preset": "Modem preset", "lora.bandwidth": "Bandwidth (kHz)", "lora.spread_factor": "Spreading factor",
    "lora.coding_rate": "Coding rate (4/x)", "lora.frequency_offset": "Frequency offset (MHz)", "lora.region": "Region", "lora.hop_limit": "Hop limit",
    "lora.tx_enabled": "Transmit enabled", "lora.tx_power": "Transmit power (dBm)", "lora.channel_num": "Frequency slot",
    "lora.override_duty_cycle": "Override duty cycle limit", "lora.sx126x_rx_boosted_gain": "Boosted receive gain (SX126x radios)",
    "lora.override_frequency": "Set frequency (MHz)", "lora.pa_fan_disabled": "Disable amplifier fan", "lora.ignore_mqtt": "Ignore MQTT messages",
    "lora.config_ok_to_mqtt": "Allow my messages to be uplinked to MQTT", "lora.fem_lna_mode": "Receive amplifier (LNA)", "lora.serial_hal_only": "Use only the serial radio link",
    "device.role": "Role", "device.button_gpio": "Button pin", "device.buzzer_gpio": "Buzzer pin", "device.rebroadcast_mode": "Rebroadcast mode",
    "device.node_info_broadcast_secs": "Node info broadcast interval (seconds)", "device.double_tap_as_button_press": "Double tap as button press",
    "device.disable_triple_click": "Disable triple-click GPS toggle", "device.tzdef": "Time zone", "device.led_heartbeat_disabled": "Disable heartbeat LED",
    "device.buzzer_mode": "Buzzer",
    "position.position_broadcast_secs": "Position broadcast interval (seconds)", "position.position_broadcast_smart_enabled": "Smart position broadcast",
    "position.fixed_position": "Fixed position", "position.gps_update_interval": "GPS update interval (seconds)", "position.position_flags": "Position flags",
    "position.rx_gpio": "GPS receive pin", "position.tx_gpio": "GPS transmit pin", "position.broadcast_smart_minimum_distance": "Smart broadcast: minimum distance (m)",
    "position.broadcast_smart_minimum_interval_secs": "Smart broadcast: minimum interval (seconds)", "position.gps_en_gpio": "GPS power pin",
    "position.gps_mode": "GPS receiver",
    "power.is_power_saving": "Power saving", "power.on_battery_shutdown_after_secs": "Shut down on battery after (seconds)",
    "power.adc_multiplier_override": "ADC multiplier override (battery reading)", "power.wait_bluetooth_secs": "Keep Bluetooth awake for (seconds)",
    "power.sds_secs": "Deep sleep after (seconds)", "power.ls_secs": "Light sleep after (seconds)", "power.min_wake_secs": "Minimum wake time (seconds)",
    "power.device_battery_ina_address": "Battery sensor address (INA)", "power.powermon_enables": "Power monitor (flags)",
    "network.wifi_enabled": "Wi-Fi", "network.wifi_ssid": "Wi-Fi network name (SSID)", "network.wifi_psk": "Wi-Fi password", "network.ntp_server": "Time server (NTP)",
    "network.eth_enabled": "Ethernet", "network.address_mode": "Address mode", "network.ipv4_config.ip": "Static IP address", "network.ipv4_config.gateway": "Static gateway",
    "network.ipv4_config.subnet": "Static subnet mask", "network.ipv4_config.dns": "Static DNS server", "network.rsyslog_server": "Log server (rsyslog)",
    "network.enabled_protocols": "Extra network protocols (flags)", "network.ipv6_enabled": "IPv6",
    "display.screen_on_secs": "Screen timeout (seconds)", "display.auto_screen_carousel_secs": "Auto-rotate screens every (seconds)", "display.flip_screen": "Flip the screen",
    "display.units": "Units", "display.oled": "Screen type", "display.displaymode": "Screen style", "display.heading_bold": "Bold headings",
    "display.wake_on_tap_or_motion": "Wake on tap or motion", "display.compass_orientation": "Compass orientation", "display.use_12h_clock": "12-hour clock",
    "display.use_long_node_name": "Show long node names", "display.enable_message_bubbles": "Message bubbles",
    "bluetooth.enabled": "Bluetooth", "bluetooth.mode": "Pairing mode", "bluetooth.fixed_pin": "Fixed PIN",
    "security.is_managed": "Managed remotely", "security.serial_enabled": "Serial console", "security.debug_log_api_enabled": "Debug log over API",
    "security.admin_channel_enabled": "Legacy admin channel",
    "mqtt.enabled": "MQTT", "mqtt.address": "Server address", "mqtt.username": "Username", "mqtt.password": "Password", "mqtt.encryption_enabled": "Encryption enabled",
    "mqtt.tls_enabled": "Secure connection (TLS)", "mqtt.root": "Root topic", "mqtt.proxy_to_client_enabled": "Proxy through the connected app",
    "mqtt.map_reporting_enabled": "Report to the public map", "mqtt.map_report_settings.publish_interval_secs": "Map report: interval (seconds)",
    "mqtt.map_report_settings.position_precision": "Map report: position precision (bits)", "mqtt.map_report_settings.should_report_location": "Map report: include position",
    "serial.enabled": "Serial module", "serial.echo": "Echo", "serial.rxd": "Receive pin", "serial.txd": "Transmit pin", "serial.baud": "Baud rate",
    "serial.timeout": "Timeout (ms)", "serial.mode": "Mode", "serial.override_console_serial_port": "Use the console's serial port",
    "external_notification.enabled": "External notification", "external_notification.output_ms": "Alert duration (ms)", "external_notification.output": "Light pin",
    "external_notification.output_vibra": "Vibration pin", "external_notification.output_buzzer": "Buzzer pin", "external_notification.active": "Active high",
    "external_notification.alert_message": "Message: light", "external_notification.alert_message_vibra": "Message: vibration",
    "external_notification.alert_message_buzzer": "Message: buzzer", "external_notification.alert_bell": "Bell: light",
    "external_notification.alert_bell_vibra": "Bell: vibration", "external_notification.alert_bell_buzzer": "Bell: buzzer",
    "external_notification.use_pwm": "Play tones on the buzzer (PWM)", "external_notification.nag_timeout": "Repeat the alert for (seconds)",
    "external_notification.use_i2s_as_buzzer": "Use I2S speaker as buzzer",
    "store_forward.enabled": "Store and forward", "store_forward.heartbeat": "Send heartbeat", "store_forward.records": "Stored message limit",
    "store_forward.history_return_max": "Maximum messages returned", "store_forward.history_return_window": "History window (minutes)",
    "store_forward.is_server": "Act as server",
    "range_test.enabled": "Range test", "range_test.sender": "Send test message every (seconds)", "range_test.save": "Save results on the radio",
    "range_test.clear_on_reboot": "Clear results on restart",
    "telemetry.device_update_interval": "Device readings every (seconds)", "telemetry.environment_update_interval": "Environment readings every (seconds)",
    "telemetry.environment_measurement_enabled": "Environment sensor", "telemetry.environment_screen_enabled": "Show environment on screen",
    "telemetry.environment_display_fahrenheit": "Show Fahrenheit", "telemetry.air_quality_enabled": "Air quality sensor",
    "telemetry.air_quality_interval": "Air quality readings every (seconds)", "telemetry.power_measurement_enabled": "Power sensor",
    "telemetry.power_update_interval": "Power readings every (seconds)", "telemetry.power_screen_enabled": "Show power on screen",
    "telemetry.health_measurement_enabled": "Health sensor", "telemetry.health_update_interval": "Health readings every (seconds)",
    "telemetry.health_screen_enabled": "Show health on screen", "telemetry.device_telemetry_enabled": "Send device readings to the mesh",
    "telemetry.air_quality_screen_enabled": "Show air quality on screen",
    "canned_message.rotary1_enabled": "Rotary knob", "canned_message.inputbroker_pin_a": "Knob pin A", "canned_message.inputbroker_pin_b": "Knob pin B",
    "canned_message.inputbroker_pin_press": "Knob press pin", "canned_message.inputbroker_event_cw": "Clockwise event",
    "canned_message.inputbroker_event_ccw": "Counterclockwise event", "canned_message.inputbroker_event_press": "Press event",
    "canned_message.updown1_enabled": "Up and down buttons", "canned_message.send_bell": "Send a bell with each message",
    "audio.codec2_enabled": "Voice (Codec 2)", "audio.ptt_pin": "Push-to-talk pin", "audio.bitrate": "Voice quality (bit/s)", "audio.i2s_ws": "I2S word select pin",
    "audio.i2s_sd": "I2S data in pin", "audio.i2s_din": "I2S data out pin", "audio.i2s_sck": "I2S clock pin",
    "remote_hardware.enabled": "Remote hardware", "remote_hardware.allow_undefined_pin_access": "Allow any pin",
    "neighbor_info.enabled": "Neighbor info", "neighbor_info.update_interval": "Send interval (seconds)", "neighbor_info.transmit_over_lora": "Send over the mesh",
    "ambient_lighting.led_state": "Light on", "ambient_lighting.current": "Current", "ambient_lighting.red": "Red (0 to 255)", "ambient_lighting.green": "Green (0 to 255)",
    "ambient_lighting.blue": "Blue (0 to 255)",
    "detection_sensor.enabled": "Detection sensor", "detection_sensor.minimum_broadcast_secs": "Minimum time between alerts (seconds)",
    "detection_sensor.state_broadcast_secs": "State report interval (seconds)", "detection_sensor.send_bell": "Send a bell with each alert",
    "detection_sensor.name": "Sensor name", "detection_sensor.monitor_pin": "Sensor pin", "detection_sensor.detection_trigger_type": "Trigger type",
    "detection_sensor.use_pullup": "Use pin pull-up",
    "paxcounter.enabled": "People counter", "paxcounter.paxcounter_update_interval": "Count interval (seconds)", "paxcounter.wifi_threshold": "Wi-Fi signal threshold (dBm)",
    "paxcounter.ble_threshold": "Bluetooth signal threshold (dBm)",
}
# Choices that need better words than the firmware's own names.
CHOICES = {
    "lora.fem_lna_mode": {"DISABLED": "Off", "ENABLED": "On", "NOT_PRESENT": "Not present"},
    "position.gps_mode": {"DISABLED": "Off", "ENABLED": "On", "NOT_PRESENT": "Not present"},
    "network.address_mode": {"DHCP": "Automatic (DHCP)", "STATIC": "Static"},
    "bluetooth.mode": {"RANDOM_PIN": "Random PIN, shown on the radio", "FIXED_PIN": "Fixed PIN (below)", "NO_PIN": "No PIN"},
    "device.buzzer_mode": {"ALL_ENABLED": "All sounds", "DISABLED": "Off", "NOTIFICATIONS_ONLY": "Notifications only", "SYSTEM_ONLY": "System sounds only", "DIRECT_MSG_ONLY": "Direct messages only"},
    "device.rebroadcast_mode": {"ALL": "All", "ALL_SKIP_DECODING": "All (skip decoding)", "LOCAL_ONLY": "Local channels only", "KNOWN_ONLY": "Known nodes only",
                                "NONE": "None", "CORE_PORTNUMS_ONLY": "Core message types only"},
    "display.oled": {"OLED_AUTO": "Auto-detect", "OLED_SSD1306": "SSD1306", "OLED_SH1106": "SH1106", "OLED_SH1107": "SH1107", "OLED_SH1107_128_128": "SH1107, 128 × 128",
                     "OLED_SH1107_ROTATED": "SH1107, rotated"},
    "display.displaymode": {"DEFAULT": "Standard", "TWOCOLOR": "Two-color", "INVERTED": "Inverted", "COLOR": "Color"},
    "serial.mode": {"DEFAULT": "Standard", "SIMPLE": "Simple", "PROTO": "Protobuf", "TEXTMSG": "Text messages", "NMEA": "NMEA", "CALTOPO": "CalTopo", "WS85": "WS85 weather station",
                    "VE_DIRECT": "VE.Direct", "MS_CONFIG": "MeshSolar settings", "LOG": "Log", "LOGTEXT": "Log as text"},
    "detection_sensor.detection_trigger_type": {"LOGIC_LOW": "Pin low", "LOGIC_HIGH": "Pin high", "FALLING_EDGE": "Falling edge", "RISING_EDGE": "Rising edge",
                                                "EITHER_EDGE_ACTIVE_LOW": "Either edge (active low)", "EITHER_EDGE_ACTIVE_HIGH": "Either edge (active high)"},
}
STRIP = {"serial.baud": "BAUD_", "audio.bitrate": "CODEC2_", "display.compass_orientation": "DEGREES_"}
# How closely a position is given on a channel, in bits as the radio counts them.
PRECISIONS = ((0, "Not shared"), (10, "Within about 23 km (14 mi)"), (11, "Within about 12 km (7 mi)"), (12, "Within about 6 km (3.6 mi)"), (13, "Within about 3 km (1.8 mi)"),
              (14, "Within about 1.5 km (0.9 mi)"), (15, "Within about 730 m (2400 ft)"), (16, "Within about 360 m (1200 ft)"), (17, "Within about 180 m (600 ft)"),
              (18, "Within about 90 m (300 ft)"), (19, "Within about 45 m (150 ft)"), (32, "Exact"))
DEFAULT_PRECISION = 12                   # a new channel shares the position to within about 6 km until told otherwise
HINTS = {
    "lora.region": "Sets the legal frequencies and power. Use the one for the country the radio is in.",
    "lora.modem_preset": "Every radio on a mesh must use the same preset. Changing it cuts this radio off from the others.",
    "lora.use_preset": "When off, the bandwidth, spreading factor and coding rate below are used instead of the preset.",
    "lora.tx_power": "In dBm. 0 uses the maximum the region allows.",
    "lora.hop_limit": "The maximum number of times a message from this radio is relayed. 3 suits most meshes.",
    "lora.channel_num": "The frequency slot. 0 lets the radio derive it from the primary channel's name.",
    "lora.tx_enabled": "When off, the radio does not transmit at all.",
    "lora.override_duty_cycle": "Ignores the region's duty cycle limit. This may be illegal where you are.",
    "lora.ignore_mqtt": "Do not relay messages that reached the mesh from the internet.",
    "lora.config_ok_to_mqtt": "Allows other nodes to uplink this radio's messages to the internet.",
    "device.role": "What the radio does for the mesh. Client suits most; router roles are for well-placed fixed radios only.",
    "device.rebroadcast_mode": "Which messages from other nodes this radio relays.",
    "device.node_info_broadcast_secs": "How often the radio announces its name.",
    "device.tzdef": "A POSIX time zone, like EST5EDT,M3.2.0,M11.1.0.",
    "position.position_broadcast_secs": "The maximum time between position reports.",
    "position.position_broadcast_smart_enabled": "Reports sooner when the radio has moved and later when it has not.",
    "position.fixed_position": "The radio reports a set position, not one from GPS.",
    "position.gps_mode": "Whether the radio's own GPS receiver is used.",
    "power.is_power_saving": "Sleeps between tasks to save battery. The radio is then slower to respond.",
    "network.wifi_enabled": "Changing network settings can disconnect a radio that is connected to this server over the network.",
    "bluetooth.enabled": "Disabling this disconnects a radio that is connected over Bluetooth.",
    "bluetooth.mode": "Random: the radio shows a new pairing PIN each time. Fixed: uses the PIN below. No PIN: pairs without one.",
    "bluetooth.fixed_pin": "The pairing PIN used in fixed mode.",
    "security.is_managed": "The radio accepts settings only from its remote administrators. It is easy to lock yourself out.",
    "security.serial_enabled": "Allows access to the radio over its USB serial port.",
    "security.admin_channel_enabled": "The legacy, less secure method of remote administration, over a channel named admin.",
    "mqtt.enabled": "Links the radio to an MQTT server over its own network connection.",
    "mqtt.address": "The MQTT server. Empty means the public Meshtastic one.",
    "mqtt.encryption_enabled": "Publishes messages still encrypted. When off, they are published in plain text.",
    "mqtt.proxy_to_client_enabled": "Use the connected app's internet connection instead of the radio's own.",
    "telemetry.device_update_interval": "Seconds between reports of battery and airtime.",
    "store_forward.enabled": "Stores messages for radios that were out of range and sends them on request. Requires a radio with spare memory.",
    "range_test.enabled": "Sends numbered test messages. For testing only: it congests the channel.",
    "lora.fem_lna_mode": "The low-noise amplifier some radios have ahead of the receiver. On improves reception of weak signals; off suits locations with strong signals nearby.",
    "device.tzdef": "Used for the clock on the radio's screen.",
    "store_forward.is_server": "The server stores messages and resends them on request. It requires a radio with spare memory (an ESP32 with PSRAM).",
    "store_forward.records": "0 lets the radio store as many as its memory allows.",
    "store_forward.history_return_max": "0 uses the firmware default, 25.",
    "store_forward.history_return_window": "0 uses the firmware default, 240 minutes.",
    "external_notification.enabled": "The radio lights up, vibrates or buzzes for the events selected below. MeshFu's alerts can follow the same choices: see Alerts.",
    "external_notification.alert_bell": "A bell is a message containing the bell character, sent to get attention.",
}
INT_RANGE = {"int": (-2147483648, 2147483647), "uint": (0, 4294967295)}


def _words(name):
    out = " ".join(WORDS.get(w, w) for w in name.lower().split("_"))
    return out[:1].upper() + out[1:]


def _choice(key, name):
    """Words for one choice of a setting, from the firmware's NAME_LIKE_THIS."""
    if key in CHOICES and name in CHOICES[key]:
        return CHOICES[key][name]
    if name == "UNSET":
        return "Not set"
    if key == "lora.region":
        return name.replace("_", " ")            # region names are written as they are: US, EU 868
    if key in STRIP and name.startswith(STRIP[key]):
        name = name[len(STRIP[key]):]
        return "Standard" if name == "DEFAULT" else name.replace("_INVERTED", "°, mirrored").replace("_", " ") + ("°" if key.startswith("display") and "°" not in name and "INVERTED" not in name else "")
    return _words(name)


_zones = None


def time_zones():
    """[[POSIX rule as the radio wants it, name of the place]] from this computer's time zone files; [] if it has none."""
    global _zones
    if _zones is None:
        out = []
        try:
            import zoneinfo
            roots = [r for r in zoneinfo.TZPATH if os.path.isdir(r)]
            for name in sorted(zoneinfo.available_timezones()):
                if "/" not in name or name.split("/")[0] in ("Etc", "posix", "right", "SystemV", "US", "Canada", "Brazil", "Chile", "Mexico"):
                    continue
                for r in roots:
                    try:
                        with open(os.path.join(r, name), "rb") as f:
                            rule = f.read().rsplit(b"\n", 2)[-2].decode("ascii")
                    except (OSError, IndexError, UnicodeDecodeError):
                        continue
                    if rule:
                        out.append([rule, name.replace("_", " ")])
                    break
        except Exception:
            out = []
        here = []
        try:
            name = os.path.realpath("/etc/localtime").split("/zoneinfo/", 1)[1].replace("_", " ")
            here = [[z[0], "This server's time zone (%s)" % name] for z in out if z[1] == name]
        except (OSError, IndexError):
            pass
        _zones = here + [["UTC0", "UTC"]] + out if out else []
    return _zones


def _ip_words(n):
    return ".".join(str((int(n) >> s) & 255) for s in (0, 8, 16, 24))


def _ip_number(text):
    parts = str(text).strip().split(".") if str(text).strip() else ["0"] * 4
    if len(parts) != 4 or not all(p.isdigit() and int(p) < 256 for p in parts):
        raise RadioError("An IP address must be four numbers, for example 192.168.1.20.")
    return sum(int(p) << s for p, s in zip(parts, (0, 8, 16, 24)))


def _repeated(fd):
    r = getattr(fd, "is_repeated", None)         # newer protobuf; older ones have a label
    return r if r is not None else fd.label == fd.LABEL_REPEATED


def _describe(msg, prefix, section, lead, out):
    """Add one entry per setting in a settings message (and the messages inside it) to out."""
    for fd in msg.DESCRIPTOR.fields:
        key = prefix + "." + fd.name
        label = LABELS.get(key) or lead + _words(fd.name)
        if fd.GetOptions().deprecated or _repeated(fd) or fd.type == fd.TYPE_BYTES:
            continue                             # lists and keys are not edited here
        value = getattr(msg, fd.name)
        f = {"key": key, "section": section, "label": label, "hint": HINTS.get(key, "")}
        if fd.type == fd.TYPE_MESSAGE:
            _describe(value, key, section, lead + _words(fd.name) + ": ", out)
            continue
        if fd.type == fd.TYPE_BOOL:
            f.update(kind="bool", value=bool(value))
        elif fd.type == fd.TYPE_ENUM:
            f.update(kind="choice", value=int(value), choices=[[v.number, _choice(key, v.name)] for v in fd.enum_type.values])
        elif key == "device.tzdef" and time_zones():
            zones = time_zones()
            extra = [] if any(z[0] == value for z in zones) else [[value, "Not set" if not value else "Current radio value: " + value]]
            f.update(kind="choice", strings=True, value=value, choices=extra + zones)
        elif fd.type == fd.TYPE_STRING:
            f.update(kind="text", value=value, max=200, empty=True, secret=fd.name in ("wifi_psk", "password"))
        elif fd.type in (fd.TYPE_FLOAT, fd.TYPE_DOUBLE):
            f.update(kind="number", value=round(float(value), 6), min=-1e9, max=1e9, step="any")
        elif fd.type == fd.TYPE_FIXED32 and "ipv4_config" in key:
            f.update(kind="text", value=_ip_words(value), max=15, empty=True, ip=True)
        else:
            lo, hi = INT_RANGE["uint" if fd.type in (fd.TYPE_UINT32, fd.TYPE_FIXED32, fd.TYPE_UINT64, fd.TYPE_FIXED64) else "int"]
            f.update(kind="number", value=int(value), min=lo, max=hi)
        out.append(f)
    if prefix == "lora":                         # the two most used, with their real limits
        for f in out:
            if f["key"] == "lora.hop_limit":
                f.update(min=0, max=7)
            if f["key"] == "lora.tx_power":
                f.update(min=0, max=30)


def _checked(f, v):
    """A value as it came from the page -> the value to store, or RadioError."""
    if f["kind"] == "bool":
        if not isinstance(v, bool):
            raise RadioError("%s must be on or off." % f["label"])
        return v
    if f["kind"] == "text":
        v = str(v).strip()
        if (not v and not f.get("empty")) or len(v.encode("utf-8")) > f["max"]:
            raise RadioError("%s must be %d to %d characters." % (f["label"], 0 if f.get("empty") else 1, f["max"]))
        if f.get("ip"):
            v = _ip_words(_ip_number(v))
        return v
    if f.get("strings"):
        v = str(v)
        if v not in [c[0] for c in f["choices"]]:
            raise RadioError("%s: not a valid option." % f["label"])
        return v
    try:
        v = float(v) if f.get("step") == "any" else int(v)
    except (TypeError, ValueError):
        raise RadioError("%s must be a number." % f["label"])
    if f["kind"] == "choice" and v not in [c[0] for c in f["choices"]]:
        raise RadioError("%s: not a valid option." % f["label"])
    if f["kind"] == "number" and not f["min"] <= v <= f["max"]:
        raise RadioError("%s must be %d to %d." % (f["label"], f["min"], f["max"]))
    return v


# requests for readings: name -> (the kind of telemetry asked for, what to call it)
READINGS = {"device": ("device_metrics", "device readings"), "sensors": ("environment_metrics", "sensor readings"),
            "power": ("power_metrics", "power readings"), "air": ("air_quality_metrics", "air quality")}
# a reading's name as the radio gives it -> (plain name, unit)
READING_WORDS = {
    "batteryLevel": ("Battery", "%"), "voltage": ("Voltage", "V"), "channelUtilization": ("Channel utilization", "%"), "airUtilTx": ("Transmit airtime", "%"),
    "uptimeSeconds": ("Uptime", "time"), "temperature": ("Temperature", "°C"), "relativeHumidity": ("Humidity", "%"),
    "barometricPressure": ("Air pressure", "hPa"), "gasResistance": ("Gas resistance", "MΩ"), "iaq": ("Indoor air quality index", ""),
    "distance": ("Distance", "mm"), "lux": ("Light", "lux"), "whiteLux": ("White light", "lux"), "irLux": ("Infrared light", "lux"), "uvLux": ("Ultraviolet light", "lux"),
    "windDirection": ("Wind direction", "°"), "windSpeed": ("Wind speed", "m/s"), "windGust": ("Wind gust", "m/s"), "windLull": ("Wind lull", "m/s"),
    "weight": ("Weight", "kg"), "radiation": ("Radiation", "µR/h"), "rainfall1h": ("Rain, last hour", "mm"), "rainfall24h": ("Rain, last 24 hours", "mm"),
    "soilMoisture": ("Soil moisture", "%"), "soilTemperature": ("Soil temperature", "°C"), "current": ("Current", "mA"),
    "pm10Standard": ("Particles up to 1 µm", "µg/m³"), "pm25Standard": ("Particles up to 2.5 µm", "µg/m³"), "pm100Standard": ("Particles up to 10 µm", "µg/m³"),
    "co2": ("Carbon dioxide", "ppm"), "co2Temperature": ("Temperature", "°C"), "co2Humidity": ("Humidity", "%"),
}


def reading_rows(metrics):
    """A set of readings as the radio library gives it, as [{label, value}] in plain words with units."""
    rows = []
    for key, value in (metrics or {}).items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        m = re.fullmatch(r"ch(\d)(Voltage|Current)", key)
        if m:
            label, unit = "Input %s %s" % (m.group(1), m.group(2).lower()), "V" if m.group(2) == "Voltage" else "mA"
        else:
            label, unit = READING_WORDS.get(key) or (re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", key).capitalize(), "")
        if unit == "time":
            s = int(value)
            text = "%d d %d h" % (s // 86400, s % 86400 // 3600) if s >= 86400 else "%d h %d min" % (s // 3600, s % 3600 // 60)
        else:
            text = ("%g" % round(value, 2)) + ("" if not unit else unit if unit == "°" else " " + unit)
        rows.append({"label": label, "value": text})
    return rows
