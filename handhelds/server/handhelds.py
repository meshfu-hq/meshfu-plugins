"""Handheld radios: channel lists in CHIRP's CSV format, edited on the page and written to analog handhelds.

Lists are CHIRP CSV files in the data folder (handhelds/lists/), so a list exported from here opens in CHIRP and a
CHIRP export can be imported. Every save keeps the previous version (handhelds/lists/.history/, the newest 10 per list).
Each list belongs to the user who made it: any signed-in user can keep lists of their own, and operators and
administrators can change anyone's. The lists keep an order, changed by moving them up and down.

Radios are programmed through CHIRP (GPL-3.0, https://chirpmyradio.com, MeshFu's optional part "handhelds") in a
worker process of its own (meshfu/handhelds_worker.py), one job at a time: a radio that stops answering can hang the
worker, never the server. Only clone-mode radios are offered (the analog handhelds that are programmed with a cable:
Baofeng, Retevis, Radioddity, TYT, Wouxun and the like). A write always reads the radio first and keeps that image
(handhelds/backups/), so the radio can be put back exactly as it was. Programming a radio transmits nothing; using the
channels is the license holder's part.

CHIRP's radio drivers are kept current without a new MeshFu: a weekly job (tools/chirp_update.py) packs each new
CHIRP, tests it and publishes it as the release "chirp-pack" of the MeshFu repository. An administrator's "Update
radio drivers" downloads that pack, checks its sha256, unpacks it into the data folder (handhelds/chirp/), runs a
self-test (the model list, and reading and writing CHIRP's sample images) and only then uses it. The pack before is
kept, so the update can be undone. Without a pack, the CHIRP installed with MeshFu is used.
"""
import csv, hashlib, io, json, math, os, queue, re, secrets, shutil, subprocess, sys, tarfile, threading, time

CSV_FORMAT = ["Location", "Name", "Frequency", "Duplex", "Offset", "Tone", "rToneFreq", "cToneFreq", "DtcsCode", "DtcsPolarity",
              "RxDtcsCode", "CrossMode", "Mode", "TStep", "Skip", "Power", "Comment", "URCALL", "RPT1CALL", "RPT2CALL", "DVCODE"]
# CHIRP's own value lists (chirp/chirp_common.py), so a list checked here imports cleanly into CHIRP
TONES = (67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5, 107.2, 110.9, 114.8, 118.8, 123.0, 127.3,
         131.8, 136.5, 141.3, 146.2, 151.4, 156.7, 159.8, 162.2, 165.5, 167.9, 171.3, 173.8, 177.3, 179.9, 183.5, 186.2, 189.9, 192.8,
         196.6, 199.5, 203.5, 206.5, 210.7, 218.1, 225.7, 229.1, 233.6, 241.8, 250.3, 254.1)
DTCS_CODES = tuple(a * 100 + b * 10 + c for a in range(8) for b in range(8) for c in range(8))
TONE_MODES = ("", "Tone", "TSQL", "DTCS", "DTCS-R", "TSQL-R", "Cross")
CROSS_MODES = ("Tone->Tone", "DTCS->", "->DTCS", "Tone->DTCS", "DTCS->Tone", "->Tone", "DTCS->DTCS", "Tone->")
DUPLEXES = ("", "+", "-", "split", "off")
MODES = ("WFM", "FM", "NFM", "AM", "NAM", "DV", "USB", "LSB", "CW", "RTTY", "DIG", "PKT", "NCW", "NCWR", "CWR", "P25", "Auto", "RTTYR",
         "FSK", "FSKR", "DMR", "DN", "NXDN")
SKIPS = ("", "S", "P")
DEFAULTS = {"Duplex": "", "Offset": "0.000000", "Tone": "", "rToneFreq": "88.5", "cToneFreq": "88.5", "DtcsCode": "023", "DtcsPolarity": "NN",
            "RxDtcsCode": "023", "CrossMode": "Tone->Tone", "Mode": "FM", "TStep": "5.00", "Skip": "", "Power": "", "Comment": "",
            "URCALL": "", "RPT1CALL": "", "RPT2CALL": "", "DVCODE": ""}
ID = re.compile(r"^[a-z0-9]{12}$")
KEEP_HISTORY, KEEP_BACKUPS, MAX_ROWS = 10, 60, 2000
PACKS_URL = "https://github.com/meshfu-hq/meshfu/releases/download/chirp-pack/"
HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLES = os.path.join(HERE, "handhelds_samples")
PIN_FILE = os.path.join(HERE, "handhelds_pin.json")
MAX_PACK = 60 * 1024 * 1024
WORKER = os.path.join(HERE, "handhelds_worker.py")


BACKUP_NAME = re.compile(r"\d{8}-\d{6}-[A-Za-z0-9_.-]+\.img")          # a saved copy of a radio (the hidden working files are not)


class HandheldError(Exception):
    pass


def _write_json(path, data):
    tmp = "%s.%s.new" % (path, secrets.token_hex(4))           # a name of its own: two writers never share one temporary file
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


# ---- the channel library: common US frequencies, as blocks to add to a list ------------------------------------
def _ch(name, mhz, mode="FM", duplex="", offset=0.0, power="", comment=""):
    return {"Name": name, "Frequency": "%.6f" % mhz, "Duplex": duplex, "Offset": "%.6f" % offset, "Mode": mode, "Power": power, "Comment": comment}


def _library():
    frs = [462.5625 + 0.025 * i for i in range(7)] + [467.5625 + 0.025 * i for i in range(7)] + [462.550 + 0.025 * i for i in range(8)]
    wx = [162.550, 162.400, 162.475, 162.425, 162.450, 162.500, 162.525]            # WX1 to WX7, in the order NOAA numbers them
    return [
        {"id": "noaa", "name": "NOAA Weather Radio (WX1-WX7)", "note": "Receive only: weather forecasts and warnings. Set to never transmit.",
         "rows": [_ch("WX%d" % (i + 1), f, "FM", "off", comment="NOAA Weather Radio, receive only") for i, f in enumerate(wx)]},
        {"id": "frs", "name": "FRS 1-22", "note": "No license needed. FRS radios: 2 W on 1-7 and 15-22, 0.5 W on 8-14, narrow FM.",
         "rows": [_ch("FRS%d" % (i + 1), f, "NFM", power="0.5W" if 7 <= i <= 13 else "2.0W", comment="FRS") for i, f in enumerate(frs)]},
        {"id": "gmrs", "name": "GMRS 1-22", "note": "Needs a GMRS license (no test; one per family). 8-14 are 0.5 W narrow; the others may use more power and wide FM.",
         "rows": [_ch("GMRS%d" % (i + 1), f, "NFM" if 7 <= i <= 13 else "FM", power="0.5W" if 7 <= i <= 13 else "", comment="GMRS, license needed") for i, f in enumerate(frs)]},
        {"id": "gmrs-rpt", "name": "GMRS repeaters 15R-22R", "note": "Needs a GMRS license. Transmits 5 MHz up. Most repeaters need a tone: set the one your repeater uses.",
         "rows": [_ch("GMRS%dR" % (15 + i), 462.550 + 0.025 * i, "FM", "+", 5.0, comment="GMRS repeater, license needed; set the repeater's tone") for i in range(8)]},
        {"id": "murs", "name": "MURS 1-5", "note": "No license needed. At most 2 W; 1-3 narrow FM, 4-5 may use wide FM.",
         "rows": [_ch("MURS%d" % (i + 1), f, "NFM" if i < 3 else "FM", power="2.0W", comment="MURS") for i, f in enumerate([151.820, 151.880, 151.940, 154.570, 154.600])]},
        {"id": "ham-call", "name": "Amateur calling frequencies", "note": "Needs an amateur radio license to transmit. National FM simplex calling frequencies.",
         "rows": [_ch("2M CALL", 146.520, comment="2 m national simplex calling, amateur license needed"), _ch("70CMCALL", 446.000, comment="70 cm national simplex calling, amateur license needed"),
                  _ch("220CALL", 223.500, comment="1.25 m national simplex calling, amateur license needed"), _ch("6M CALL", 52.525, comment="6 m national FM simplex calling, amateur license needed")]},
        {"id": "marine", "name": "Marine VHF (listen)", "note": "Receive only on a handheld like these: transmitting on marine channels needs a marine radio. Set to never transmit.",
         "rows": [_ch("MAR16", 156.800, duplex="off", comment="Marine 16: distress and calling, receive only"), _ch("MAR09", 156.450, duplex="off", comment="Marine 9: boater calling, receive only"),
                  _ch("MAR13", 156.650, duplex="off", comment="Marine 13: bridge to bridge, receive only"), _ch("MAR22A", 157.100, duplex="off", comment="Marine 22A: Coast Guard, receive only")]},
        {"id": "interop-vhf", "name": "National interoperability, VHF (listen)",
         "note": "Public-safety mutual-aid channels from the National Interoperability Field Operations Guide (CISA). Receive only: transmitting needs public-safety authorization.",
         "rows": [_ch(n, f, "NFM", "off", comment="%s, national interoperability, receive only" % n) for n, f in
                  (("VCALL10", 155.7525), ("VTAC11", 151.1375), ("VTAC12", 154.4525), ("VTAC13", 158.7375), ("VTAC14", 159.4725))]},
        {"id": "interop-uhf", "name": "National interoperability, UHF (listen)",
         "note": "Public-safety mutual-aid channels from the National Interoperability Field Operations Guide (CISA), the frequencies repeaters and base stations transmit on. Receive only: transmitting needs public-safety authorization.",
         "rows": [_ch(n, f, "NFM", "off", comment="%s, national interoperability, receive only" % n) for n, f in
                  (("UCALL40", 453.2125), ("UTAC41", 453.4625), ("UTAC42", 453.7125), ("UTAC43", 453.8625))]},
        {"id": "coast-guard", "name": "Coast Guard (listen)",
         "note": "U.S. Coast Guard VHF channels (Navigation Center channel list): distress and safety broadcasts on 16 and 22A, Coast Guard working channels. Receive only.",
         "rows": [_ch(n, f, duplex="off", comment=c) for n, f, c in
                  (("USCG16", 156.800, "Channel 16: distress, safety and calling, receive only"), ("USCG22A", 157.100, "Channel 22A: Coast Guard safety broadcasts and liaison, receive only"),
                   ("USCG21A", 157.050, "Channel 21A: Coast Guard only, receive only"), ("USCG23A", 157.150, "Channel 23A: Coast Guard only, receive only"),
                   ("USCG81A", 157.075, "Channel 81A: U.S. Government environmental operations, receive only"), ("USCG83A", 157.175, "Channel 83A: Coast Guard only, receive only"))]},
        {"id": "air", "name": "Aviation emergency (listen)", "note": "Receive only, AM. Most Baofeng-type handhelds cannot tune it; the radio reports it when the list is written.",
         "rows": [_ch("AIR EMRG", 121.500, "AM", "off", comment="Aviation emergency, receive only")]},
    ]


LIBRARY = _library()


def _num(v, what, lo=None, hi=None):
    try:
        x = float(str(v).strip())
    except ValueError:
        raise HandheldError("%s must be a number, not %r." % (what, v))
    if not math.isfinite(x):                                    # float() takes "nan" and "inf"; CHIRP would fail on them later
        raise HandheldError("%s must be a number, not %r." % (what, v))
    if (lo is not None and x < lo) or (hi is not None and x > hi):
        raise HandheldError("%s must be between %s and %s." % (what, lo, hi))
    return x


def clean_row(row, n=None):
    """One channel, checked and written the way CHIRP writes it. Raises HandheldError naming the channel."""
    r = {k: str(row.get(k) if row.get(k) is not None else DEFAULTS.get(k, "")).strip() for k in CSV_FORMAT}
    where = "Channel %s" % (r["Location"] or n)
    try:
        loc = int(float(r["Location"]))
        if not 0 <= loc <= 9999:
            raise ValueError
        r["Location"] = str(loc)
        f = _num(r["Frequency"], "the frequency (MHz)", 0.1, 10000)
        r["Frequency"] = "%.6f" % f
        if r["Duplex"] not in DUPLEXES:
            raise HandheldError("the duplex must be one of: none, +, -, split, off")
        r["Offset"] = "%.6f" % _num(r["Offset"] or 0, "the offset (MHz)", 0, 10000)
        if r["Tone"] not in TONE_MODES:
            raise HandheldError("the tone mode must be one of: none, %s" % ", ".join(TONE_MODES[1:]))
        for k in ("rToneFreq", "cToneFreq"):
            t = _num(r[k] or 88.5, "the tone (Hz)")
            if t not in TONES:
                raise HandheldError("%s Hz is not a standard CTCSS tone" % t)
            r[k] = ("%.1f" % t)
        for k in ("DtcsCode", "RxDtcsCode"):
            try:
                c = int(r[k] or "23")
            except ValueError:                                  # not the channel number's message, below
                raise HandheldError("%s is not a DCS code" % r[k])
            if c not in DTCS_CODES:
                raise HandheldError("%s is not a DCS code" % r[k])
            r[k] = "%03d" % c
        if r["DtcsPolarity"] not in ("NN", "NR", "RN", "RR"):
            raise HandheldError("the DCS polarity must be NN, NR, RN or RR")
        if r["CrossMode"] not in CROSS_MODES:
            raise HandheldError("the cross mode must be one of: %s" % ", ".join(CROSS_MODES))
        if r["Mode"] not in MODES:
            raise HandheldError("the mode must be one of: FM, NFM, AM, ... (%s is not)" % r["Mode"])
        r["TStep"] = "%.2f" % _num(r["TStep"] or 5, "the tuning step (kHz)", 0.1, 1000)
        if r["Skip"] not in SKIPS:
            raise HandheldError("skip must be empty, S or P")
        if r["Power"] == HIGHEST:
            r["Power"] = ""                                         # shown as "highest" on the page
        if r["Power"] and not re.fullmatch(r"\d+(\.\d+)?W?|-?\d+(\.\d+)?dBm", r["Power"]):
            raise HandheldError("the power must be like 5W, 0.5W or empty for the radio's highest")
        if len(r["Name"]) > 32 or len(r["Comment"]) > 200:
            raise HandheldError("the name is longer than 32 characters" if len(r["Name"]) > 32 else "the comment is too long")
    except HandheldError as e:
        raise HandheldError("%s: %s." % (where, str(e).rstrip(".")))
    except ValueError:
        raise HandheldError("%s: the channel number must be a whole number from 0 to 9999." % where)
    return r


def parse_csv(text):
    """CHIRP CSV text -> checked rows. Columns may be missing or in any order; '#' lines are comments."""
    text = text.lstrip("﻿")
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    reader = csv.DictReader(lines)
    if not reader.fieldnames or "Frequency" not in reader.fieldnames or "Location" not in reader.fieldnames:
        raise HandheldError("This is not a CHIRP CSV file: the first line must name the columns, with at least Location and Frequency.")
    rows = []
    for i, raw in enumerate(reader, 2):
        f = str(raw.get("Frequency") or "").strip()
        try:
            if not f or float(f) == 0:
                continue                                        # an empty memory
        except ValueError:
            raise HandheldError("Line %d: the frequency (MHz) must be a number, not %r." % (i, f))
        rows.append(clean_row(raw, i))
    return check_rows(rows)


def check_rows(rows):
    if len(rows) > MAX_ROWS:
        raise HandheldError("A list holds at most %d channels." % MAX_ROWS)
    seen = set()
    for r in rows:
        if r["Location"] in seen:
            raise HandheldError("Channel %s appears twice." % r["Location"])
        seen.add(r["Location"])
    return sorted(rows, key=lambda r: int(r["Location"]))


HIGHEST = "50W"      # CHIRP's own default; a radio given it takes its highest power level. CHIRP refuses an empty power.


def to_csv(rows):
    buf = io.StringIO(newline="")
    w = csv.writer(buf)
    w.writerow(CSV_FORMAT)
    for r in rows:
        w.writerow([(r.get(k) or HIGHEST) if k == "Power" else r.get(k, "") for k in CSV_FORMAT])
    return buf.getvalue()


class Handhelds:
    def __init__(self, folder, fetch=None):
        """folder: the plugin's own folder. fetch(url, max_bytes) -> bytes: the plugin's checked fetch (ctx.fetch), the
        only way to the internet (and never while MeshFu is dark)."""
        self.dir = folder or ""
        self.fetch = fetch
        self.lock = threading.Lock()
        self.files = threading.RLock()          # index.json and library.json: read, changed and written by one request at a time
        self.job = None
        self._models = None

    # ---- lists ---------------------------------------------------------------------------------
    def _p(self, *a):
        if not self.dir:
            raise HandheldError("This server keeps nothing on disk.")
        return os.path.join(self.dir, *a)

    def _index(self):
        try:
            return json.load(open(self._p("lists", "index.json")))
        except (OSError, ValueError):
            return {}

    def _save_index(self, idx):
        os.makedirs(self._p("lists"), exist_ok=True)
        _write_json(self._p("lists", "index.json"), idx)

    def lists(self):
        idx = self._index()
        return sorted(({"id": k, **v} for k, v in idx.items()), key=lambda x: (x.get("order", 1e9), x["name"].lower()))

    def may_change(self, lid, who):
        """Operators and administrators change any list; other users their own."""
        if who.get("role") in ("admin", "operator"):
            return
        if self._index().get(lid, {}).get("owner") != who.get("name"):
            raise HandheldError("This list belongs to %s. Ask them, or an operator, to change it." % (self._index().get(lid, {}).get("owner") or "someone else"))

    def reorder(self, ids):
        with self.files:
            return self._reorder(ids)

    def _reorder(self, ids):
        idx = self._index()
        ids = [i for i in ids if i in idx]
        rest = [x["id"] for x in self.lists() if x["id"] not in ids]
        for n, lid in enumerate(ids + rest):
            idx[lid]["order"] = n
        self._save_index(idx)
        return self.lists()

    def get(self, lid):
        if not ID.match(str(lid)) or lid not in self._index():
            raise HandheldError("List not found.")
        rows = parse_csv(open(self._p("lists", lid + ".csv"), encoding="utf-8").read()) if os.path.getsize(self._p("lists", lid + ".csv")) > 30 else []
        return {"id": lid, **self._index()[lid], "rows": rows}

    def save(self, lid, name, rows, who=""):
        name = " ".join(str(name or "").split())[:60]
        if not name:
            raise HandheldError("Enter a list name.")
        rows = check_rows([clean_row(r, i + 1) for i, r in enumerate(rows or [])])
        with self.files:
            return self._save(lid, name, rows, who)

    def _save(self, lid, name, rows, who):
        idx = self._index()
        if lid is None:
            lid = secrets.token_hex(6)
        elif not ID.match(str(lid)) or lid not in idx:
            raise HandheldError("List not found.")
        path = self._p("lists", lid + ".csv")
        os.makedirs(self._p("lists", ".history"), exist_ok=True)
        if os.path.exists(path):                                     # the previous version is kept
            shutil.copy2(path, self._p("lists", ".history", "%s-%s.csv" % (lid, time.strftime("%Y%m%d-%H%M%S"))))
            old = sorted(f for f in os.listdir(self._p("lists", ".history")) if f.startswith(lid + "-"))
            for f in old[:-KEEP_HISTORY]:
                os.remove(self._p("lists", ".history", f))
        tmp = "%s.%s.new" % (path, secrets.token_hex(4))
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(to_csv(rows))
        os.replace(tmp, path)
        old = idx.get(lid, {})
        idx[lid] = {"name": name, "channels": len(rows), "updated": time.time(), "by": who, "owner": old.get("owner", who),
                    "order": old.get("order", max([x.get("order", 0) for x in idx.values()] + [-1]) + 1)}
        self._save_index(idx)
        return self.get(lid)

    def import_csv(self, name, text, who=""):
        return self.save(None, name, parse_csv(text), who)

    def export_csv(self, lid):
        d = self.get(lid)
        return d["name"], to_csv(d["rows"])

    def delete(self, lid):
        with self.files:
            return self._delete(lid)

    def _delete(self, lid):
        idx = self._index()
        if lid not in idx:
            raise HandheldError("List not found.")
        idx.pop(lid)
        self._save_index(idx)
        try:
            os.remove(self._p("lists", lid + ".csv"))
        except OSError:
            pass
        return self.lists()

    # ---- the library: built-in blocks plus blocks saved on this server (state and regional lists) -------
    def library(self):
        out = [dict(b, rows=[clean_row(dict(r, Location=i), i) for i, r in enumerate(b["rows"])], custom=False) for b in LIBRARY]
        try:
            own = json.load(open(self._p("library.json")))
        except (OSError, ValueError, HandheldError):
            own = []
        return out + [dict(b, custom=True) for b in own]

    def add_block(self, lid, name, note, who=""):
        d = self.get(lid)
        name = " ".join(str(name or d["name"]).split())[:80]
        if not d["rows"]:
            raise HandheldError("The list has no channels.")
        with self.files:
            try:
                own = json.load(open(self._p("library.json")))
            except (OSError, ValueError):
                own = []
            block = {"id": "own-" + secrets.token_hex(4), "name": name, "note": " ".join(str(note or "").split())[:300] or "Added on this server by %s." % who,
                     "rows": d["rows"], "by": who, "t": time.time()}
            own.append(block)
            _write_json(self._p("library.json"), own)
        return self.library()

    def remove_block(self, bid):
        with self.files:
            try:
                own = json.load(open(self._p("library.json")))
            except (OSError, ValueError):
                own = []
            if not any(b["id"] == bid for b in own):
                raise HandheldError("Only blocks added on this server can be removed.")
            _write_json(self._p("library.json"), [b for b in own if b["id"] != bid])
        return self.library()

    # ---- the worker ------------------------------------------------------------------------------
    def _run(self, job, progress=None, timeout=600, chirp_path=None):
        """Run one worker job and return its result; raises HandheldError with the worker's message."""
        path = chirp_path or self.chirp_path()
        if path:
            job = dict(job, chirp_path=path)
        p = subprocess.Popen([sys.executable, "-I", WORKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        p.stdin.write(json.dumps(job))
        p.stdin.close()
        # the worker's lines are read in a thread of their own, so the time limit holds even when a radio (or CHIRP on
        # the port) hangs and the worker prints nothing at all
        lines, end = queue.Queue(), time.time() + timeout
        threading.Thread(target=lambda: ([lines.put(x) for x in p.stdout], lines.put(None)), daemon=True).start()
        done, err = None, None
        while True:
            try:
                line = lines.get(timeout=max(0.01, end - time.time()))
            except queue.Empty:
                line = False
            if line is False or time.time() > end:
                p.kill()
                p.wait(timeout=10)
                raise HandheldError("The radio did not finish in %d seconds." % timeout)
            if line is None:
                break
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "progress" in msg and progress:
                progress(msg["progress"], msg.get("msg", ""))
            done, err = msg.get("done", done), msg.get("error", err)
        p.wait(timeout=10)
        if err:
            raise HandheldError(err)
        if done is None:
            raise HandheldError("The programming worker stopped without an answer.")
        return done

    def available(self):
        """Is CHIRP here, as a driver pack or installed? Checked without importing it into the server."""
        if self.chirp_path():
            return True
        import importlib.util
        return importlib.util.find_spec("chirp") is not None and importlib.util.find_spec("chirp.drivers") is not None

    # ---- CHIRP driver packs -------------------------------------------------------------------------
    def _packs(self):
        return self._p("chirp")

    def _current(self, which="current"):
        try:
            return json.load(open(os.path.join(self._packs(), which + ".json")))
        except (OSError, ValueError, HandheldError):
            return None

    def chirp_path(self):
        if os.environ.get("MESHFU_CHIRP_PACK"):                   # the update job tests a pack this way
            return os.environ["MESHFU_CHIRP_PACK"]
        cur = self._current() if self.dir else None
        path = os.path.join(self._packs(), cur["commit"][:12]) if cur else None
        return path if path and os.path.isfile(os.path.join(path, "chirp", "chirp_common.py")) else None

    def drivers(self):
        """Which CHIRP is in use, and the one before (if an update can be undone)."""
        try:
            pin = json.load(open(PIN_FILE))
        except (OSError, ValueError):
            pin = {}
        cur = self._current() if self.dir and self.chirp_path() else None
        prev = self._current("previous") if self.dir else None
        if cur:
            return {"source": "pack", "commit": cur["commit"], "date": cur["date"], "models": cur.get("models"), "installed": cur.get("installed"), "previous": prev}
        return {"source": "built in" if self.available() else "none", "commit": pin.get("commit"), "date": pin.get("date"), "models": pin.get("models"), "previous": None}

    def check_update(self):
        try:
            if self.fetch is None:
                raise HandheldError("no internet access was granted to this plugin")
            man = json.loads(self.fetch(PACKS_URL + "manifest.json", 1024 * 1024))
        except Exception as e:
            raise HandheldError("The update could not be checked (%s). It needs the internet." % (getattr(e, "reason", None) or e))
        if not re.fullmatch(r"[0-9a-f]{40}", str(man.get("commit"))) or not re.fullmatch(r"chirp-[0-9a-f]{7}\.tar\.gz", str(man.get("pack"))):
            raise HandheldError("The published update does not look right; nothing was changed.")
        now = self.drivers()
        return {"available": man, "newer": man["commit"] != now.get("commit") and str(man["date"]) > str(now.get("date") or ""), "current": now}

    def self_test(self, path):
        """The model list, and a read and a write of CHIRP's sample images, with the pack at `path`."""
        got = self._run({"job": "models"}, chirp_path=path, timeout=300)
        ids = {m["id"] for m in got["models"]}
        if "Baofeng_UV-5R" not in ids or "Baofeng_BF-888" not in ids or len(ids) < 100:
            raise HandheldError("The new radio drivers did not pass the self-test (model list).")
        tmp = os.path.join(self._packs(), ".selftest")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        try:
            img = os.path.join(tmp, "uv5r.img")
            shutil.copy(os.path.join(SAMPLES, "Baofeng_UV-5R.img"), img)
            out = self._run({"job": "read", "model": "Baofeng_UV-5R", "port": "image:" + img, "backup": "", "csv": os.path.join(tmp, "r.csv")}, chirp_path=path, timeout=120)
            if out["channels"] < 1:
                raise HandheldError("The new radio drivers did not pass the self-test (reading).")
            with open(os.path.join(tmp, "w.csv"), "w", newline="") as f:
                f.write(to_csv([clean_row(dict(r, Location=i), i) for i, r in enumerate(LIBRARY[0]["rows"])]))
            w = self._run({"job": "write", "model": "Baofeng_UV-5R", "port": "image:" + img, "image_out": os.path.join(tmp, "o.img"), "backup": "", "csv": os.path.join(tmp, "w.csv")},
                          chirp_path=path, timeout=120)
            if w["written"] != len(LIBRARY[0]["rows"]):
                raise HandheldError("The new radio drivers did not pass the self-test (writing).")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return len(ids)

    def update_drivers(self):
        def work(progress):
            info = self.check_update()
            man = info["available"]
            if not info["newer"]:
                return {"updated": False, "commit": info["current"].get("commit"), "date": info["current"].get("date")}
            progress(10, "downloading %s" % man["pack"])
            data = self.fetch(PACKS_URL + man["pack"], MAX_PACK)
            if len(data) > MAX_PACK or hashlib.sha256(data).hexdigest() != man["sha256"]:
                raise HandheldError("The downloaded radio drivers are not the published file (checksum differs); nothing was changed.")
            dest = os.path.join(self._packs(), man["commit"][:12])
            shutil.rmtree(dest + ".new", ignore_errors=True)
            os.makedirs(dest + ".new")
            progress(40, "unpacking")
            with tarfile.open(fileobj=io.BytesIO(data)) as t:
                members = [m for m in t.getmembers() if m.name == "chirp" or m.name.startswith("chirp/")]
                t.extractall(dest + ".new", members=members, filter="data")
            progress(60, "testing the new drivers")
            try:
                n = self.self_test(dest + ".new")
            except Exception:
                shutil.rmtree(dest + ".new", ignore_errors=True)
                raise
            shutil.rmtree(dest, ignore_errors=True)
            os.replace(dest + ".new", dest)
            cur = self._current()
            if cur:
                json.dump(cur, open(os.path.join(self._packs(), "previous.json"), "w"))
            json.dump({"commit": man["commit"], "date": man["date"], "models": n, "installed": time.time()}, open(os.path.join(self._packs(), "current.json"), "w"))
            keep = {man["commit"][:12]} | ({cur["commit"][:12]} if cur else set())
            for d in os.listdir(self._packs()):                       # the pack in use and the one before
                if re.fullmatch(r"[0-9a-f]{12}", d) and d not in keep:
                    shutil.rmtree(os.path.join(self._packs(), d), ignore_errors=True)
            self._models = None
            return {"updated": True, "commit": man["commit"], "date": man["date"], "models": n}
        os.makedirs(self._packs(), exist_ok=True)
        return self._start("drivers", work)

    def undo_drivers(self):
        prev, cur = self._current("previous"), self._current()
        if not prev or not os.path.isdir(os.path.join(self._packs(), prev["commit"][:12])):
            raise HandheldError("There is no earlier version of the radio drivers to go back to.")
        json.dump(prev, open(os.path.join(self._packs(), "current.json"), "w"))
        if cur:
            json.dump(cur, open(os.path.join(self._packs(), "previous.json"), "w"))
        self._models = None
        return self.drivers()

    def models(self):
        if self._models is None:
            if not self.available():
                raise HandheldError("CHIRP is not installed on this server, so no radios can be programmed. It is MeshFu's optional part \"handhelds\".")
            self._models = self._run({"job": "models"}, timeout=120)["models"]
        return self._models

    # ---- radio jobs: one at a time, in a thread, polled by the page -------------------------------
    def status(self):
        return dict(self.job) if self.job else {"state": "idle"}

    def _start(self, kind, fn):
        with self.lock:
            if self.job and self.job["state"] == "running":
                raise HandheldError("A radio is being programmed. Wait for it to finish.")
            self.job = {"id": secrets.token_hex(4), "kind": kind, "state": "running", "progress": 0, "msg": "starting", "t": time.time()}
            job = self.job

        def go():
            try:
                job["result"] = fn(lambda pct, msg: job.update(progress=pct, msg=msg))
                job.update(state="done", progress=100, msg="done")
            except HandheldError as e:
                job.update(state="failed", error=str(e), msg="failed")
            except Exception as e:                                    # never leave the job looking busy
                job.update(state="failed", error="%s: %s" % (type(e).__name__, e), msg="failed")
        threading.Thread(target=go, daemon=True).start()
        return dict(job)

    def _model(self, model):
        if model not in {m["id"] for m in self.models()}:
            raise HandheldError("Choose the radio's model from the list.")
        return model

    def _backup_path(self, model):
        os.makedirs(self._p("backups"), exist_ok=True)
        return self._p("backups", "%s-%s.img" % (time.strftime("%Y%m%d-%H%M%S"), re.sub(r"[^A-Za-z0-9_.-]", "_", model)))

    def _note_backup(self, path, model, what):
        json.dump({"model": model, "what": what}, open(path + ".json", "w"))
        # only real saved copies count and rotate: the hidden working files (.save-, .open-, .read-, .write-) sort
        # first and would be removed while still in use, a "Save as radio image" result before the page fetched it
        names = os.listdir(self._p("backups"))
        files = sorted(f for f in names if BACKUP_NAME.fullmatch(f))
        for f in files[:-KEEP_BACKUPS]:
            for x in (f, f + ".json"):
                if os.path.exists(self._p("backups", x)):
                    os.remove(self._p("backups", x))
        for f in names:                                     # working files left behind (a job cut off) go after an hour
            if f.startswith(".") and not BACKUP_NAME.fullmatch(f):
                try:
                    if time.time() - os.path.getmtime(self._p("backups", f)) > 3600:
                        os.remove(self._p("backups", f))
                except OSError:
                    pass

    def _backup_model(self, name):
        try:
            return json.load(open(self._p("backups", name + ".json")))["model"]
        except (OSError, ValueError, KeyError):
            return name[16:-4]

    def backups(self):
        if not self.dir or not os.path.isdir(self._p("backups")):
            return []
        out = []
        for f in sorted(os.listdir(self._p("backups")), reverse=True):
            if f.endswith(".img") and not f.startswith("."):
                st = os.stat(self._p("backups", f))
                try:
                    note = json.load(open(self._p("backups", f + ".json")))
                except (OSError, ValueError):
                    note = {}
                out.append({"file": f, "model": note.get("model") or f[16:-4], "what": note.get("what", ""), "t": st.st_mtime, "bytes": st.st_size})
        return out

    def backup_path(self, name):
        if not BACKUP_NAME.fullmatch(str(name)) or not os.path.isfile(self._p("backups", name)):
            raise HandheldError("Backup not found.")
        return self._p("backups", name)

    def read(self, model, port, list_name, who="", image=None):
        model = self._model(model)
        name = " ".join(str(list_name or "").split())[:60] or "Read from %s %s" % (model, time.strftime("%Y-%m-%d %H:%M"))

        def work(progress):
            backup = self._backup_path(model)
            tmp = self._p("backups", ".read-%s.csv" % secrets.token_hex(4))
            try:
                out = self._run({"job": "read", "model": model, "port": "image:" + image if image else port, "backup": backup, "csv": tmp}, progress)
                text = open(tmp, encoding="utf-8").read()
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
            self._note_backup(backup, model, "read into the list \"%s\"" % name)
            made = self.import_csv(name, text, who) if out["channels"] else self.save(None, name, [], who)
            return {"list": made["id"], "channels": out["channels"], "backup": os.path.basename(backup)}
        return self._start("read", work)

    def open_image(self, name, data, who=""):
        """A radio image (.img, as CHIRP saves) opened into a new list; the model is read from the image itself. The
        image is kept with the saved copies of radios."""
        if not data or len(data) > 4 * 1024 * 1024:
            raise HandheldError("That is not a radio image (or it is too large).")
        os.makedirs(self._p("backups"), exist_ok=True)
        tmp = self._p("backups", ".open-%s.img" % secrets.token_hex(4))
        with open(tmp, "wb") as f:
            f.write(data)
        name = " ".join(str(name or "").split())[:60] or "Opened %s" % time.strftime("%Y-%m-%d %H:%M")

        def work(progress):
            out_csv = self._p("backups", ".open-%s.csv" % secrets.token_hex(4))
            try:
                try:
                    out = self._run({"job": "read", "model": "", "port": "image:" + tmp, "backup": "", "csv": out_csv}, progress)
                    text = open(out_csv, encoding="utf-8").read()
                finally:
                    if os.path.exists(out_csv):
                        os.remove(out_csv)
                model = self._model(out["model"])
                kept = self._backup_path(model)
                shutil.move(tmp, kept)
            finally:
                if os.path.exists(tmp):                     # an image that could not be read is not kept
                    os.remove(tmp)
            self._note_backup(kept, model, "opened from the file \"%s\"" % name)
            made = self.import_csv(name, text, who) if out["channels"] else self.save(None, name, [], who)
            return {"list": made["id"], "channels": out["channels"], "model": model, "backup": os.path.basename(kept)}
        try:
            return self._start("read", work)
        except HandheldError:
            os.remove(tmp)                                  # another job is running: nothing was started
            raise

    def save_image(self, lid, backup, who=""):
        """The list written into a copy of a saved radio image (as CHIRP's Save): a .img for that model."""
        src = self.backup_path(backup)
        model = self._model(self._backup_model(backup))
        out_path = self._p("backups", ".save-%s.img" % secrets.token_hex(4))
        job = self.write(lid, model, "", who, image=src, image_out=out_path)
        return dict(job, file=os.path.basename(out_path))

    def write(self, lid, model, port, who="", image=None, image_out=None):
        model = self._model(model)
        d = self.get(lid)
        if not d["rows"]:
            raise HandheldError("The list has no channels.")

        def work(progress):
            backup = self._backup_path(model)
            tmp = self._p("backups", ".write-%s.csv" % secrets.token_hex(4))
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                f.write(to_csv(d["rows"]))
            try:
                out = self._run({"job": "write", "model": model, "port": "image:" + image if image else port, "image_out": image_out,
                                 "backup": backup, "csv": tmp}, progress)
            finally:
                os.remove(tmp)
            self._note_backup(backup, model, "taken before writing the list \"%s\"" % d["name"])
            return dict(out, backup=os.path.basename(backup), list=lid)
        return self._start("write", work)

    def restore(self, name, port, image_out=None):
        if not port and not image_out:                      # never a guess: the whole image goes to the port chosen for it
            raise HandheldError("Choose the serial port the radio is on.")
        path = self.backup_path(name)
        model = self._model(self._backup_model(name))

        def work(progress):
            return self._run({"job": "restore", "model": model, "port": ("image:" + image_out) if image_out else port, "image": path, "image_out": image_out}, progress)
        return self._start("restore", work)
