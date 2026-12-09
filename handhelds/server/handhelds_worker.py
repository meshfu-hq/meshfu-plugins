"""The handheld programmer's worker: everything that talks to CHIRP and to a radio, in its own process.

Run by meshfu.services.handhelds as  python -I -m meshfu.handhelds_worker  with one JSON job on standard input.
It prints one JSON object per line: {"progress": 0-100, "msg": ...} while it works, then {"done": {...}} or
{"error": "..."}. A radio that stops answering can only hang this process, never the server.

Jobs:
  {"job": "models"}                                     the clone-mode radios CHIRP can program
  {"job": "read",    "model", "port", "backup", "csv"}  read the radio: its image to `backup`, its channels to `csv`
  {"job": "write",   "model", "port", "backup", "csv"}  read the radio (to `backup`), put the channels of `csv` in, write it back
  {"job": "restore", "model", "port", "image"}          write a saved image back to the radio
For tests and dry runs, "port" may be "image:<file>": the radio is that image file, and a write saves to "image_out".
Every job may name "chirp_path": a folder holding a CHIRP driver pack (its chirp/ package), used instead of the
CHIRP installed with MeshFu.
"""
import json
import os
import sys


def say(**kw):
    sys.stdout.write(json.dumps(kw) + "\n")
    sys.stdout.flush()


CHIRP_PATH = None


def chirp():
    if CHIRP_PATH:
        if not os.path.isfile(os.path.join(CHIRP_PATH, "chirp", "chirp_common.py")):
            raise ValueError("The CHIRP driver pack at %s is incomplete." % CHIRP_PATH)
        sys.path.insert(0, CHIRP_PATH)
    import builtins
    if not hasattr(builtins, "_"):                  # CHIRP's messages call _() for translation, which its own programs install
        builtins._ = lambda text: text
    from chirp import chirp_common, directory, errors, import_logic
    from chirp.drivers import generic_csv
    directory.import_drivers()
    return chirp_common, directory, errors, import_logic, generic_csv


def model_id(directory, cls):
    return directory.radio_class_id(cls)


def models():
    chirp_common, directory, *_ = chirp()
    import chirp as package
    out = []
    for ident, cls in directory.DRV_TO_RADIO.items():
        if not issubclass(cls, chirp_common.CloneModeRadio) or getattr(cls, "VENDOR", "") in ("Generic", ""):
            continue
        out.append({"id": ident, "vendor": cls.VENDOR, "model": cls.MODEL, "variant": getattr(cls, "VARIANT", "") or ""})
    out.sort(key=lambda m: (m["vendor"].lower(), m["model"].lower(), m["variant"]))
    return {"models": out, "chirp": os.path.dirname(os.path.dirname(os.path.abspath(package.__file__)))}


def open_radio(job, directory, chirp_common):
    port = str(job.get("port") or "")
    if port.startswith("image:") and not job.get("model"):
        radio = directory.get_radio_by_image(port[6:])  # the model is written in the image itself, as CHIRP reads it
        job["model"] = model_id(directory, type(radio))
        return radio, None
    cls = directory.get_radio(job["model"])
    if port.startswith("image:"):
        radio = cls(port[6:])                       # a saved image stands in for the radio
        return radio, None
    import serial
    pipe = serial.Serial(port=port, baudrate=cls.BAUD_RATE, timeout=0.5, write_timeout=2, rtscts=getattr(cls, "HARDWARE_FLOW", False))
    if hasattr(pipe, "dtr"):
        pipe.dtr = bool(getattr(cls, "WANTS_DTR", True))
        pipe.rts = bool(getattr(cls, "WANTS_RTS", True))
    radio = cls(pipe)

    def status(st):
        try:
            say(progress=round(100.0 * st.cur / max(st.max, 1)), msg=str(st.msg))
        except Exception:
            pass
    radio.status_fn = status
    return radio, pipe


def read_radio(job, chirp_common, directory):
    radio, pipe = open_radio(job, directory, chirp_common)
    try:
        if pipe is not None:
            say(progress=0, msg="reading the radio")
            radio.sync_in()
        if job.get("backup"):
            radio.save_mmap(job["backup"])
        return radio
    finally:
        if pipe is not None:
            pipe.close()


def to_csv(radio, generic_csv, path):
    rf = radio.get_features()
    lo, hi = rf.memory_bounds
    out = generic_csv.CSVRadio(None, max_memory=max(hi, 0))
    out.clear()
    count = 0
    for n in range(lo, hi + 1):
        mem = radio.get_memory(n)
        if mem.empty:
            continue
        out.set_memory(mem)                         # the CSV driver's own conversion (power levels and the like)
        count += 1
    out.save(path)
    return count, (lo, hi)


def read(job):
    chirp_common, directory, errors, import_logic, generic_csv = chirp()
    radio = read_radio(job, chirp_common, directory)
    count, bounds = to_csv(radio, generic_csv, job["csv"])
    return {"channels": count, "bounds": bounds, "model": job["model"]}


def write(job):
    chirp_common, directory, errors, import_logic, generic_csv = chirp()
    radio = read_radio(job, chirp_common, directory)              # always read first: the backup, and the settings the list does not hold
    rf = radio.get_features()
    lo, hi = rf.memory_bounds
    src = generic_csv.CSVRadio(job["csv"])
    mems = [m for m in src.get_memories() if not m.empty]
    if not mems:
        raise ValueError("The list has no channels.")
    shift = lo - min(m.number for m in mems) if min(m.number for m in mems) < lo else 0       # a list numbered from 0 on a radio that starts at 1
    problems, written = [], 0
    if job.get("clear", True):                                    # channels the list does not name are emptied, so the radio holds exactly the list
        wanted = {m.number + shift for m in mems}
        for n in range(lo, hi + 1):
            if n not in wanted:
                cur = radio.get_memory(n)
                if not cur.empty:
                    radio.erase_memory(n)
    for m in mems:
        n = m.number + shift
        if not lo <= n <= hi:
            problems.append({"channel": m.number, "name": m.name, "problem": "the radio has channels %d to %d only" % (lo, hi)})
            continue
        try:
            dst = import_logic.import_mem(radio, src.get_features(), m, overrides={"number": n})
            radio.set_memory(dst)
            written += 1
        except Exception as e:                                     # import_logic.DestNotCompatible and the driver's own refusals
            problems.append({"channel": m.number, "name": m.name, "problem": str(e)})
    port = str(job.get("port") or "")
    if port.startswith("image:"):
        radio.save_mmap(job.get("image_out") or port[6:])
    else:
        import serial
        cls = type(radio)
        pipe = serial.Serial(port=port, baudrate=cls.BAUD_RATE, timeout=0.5, write_timeout=2, rtscts=getattr(cls, "HARDWARE_FLOW", False))
        try:
            radio.pipe = pipe
            radio.status_fn = lambda st: say(progress=round(100.0 * st.cur / max(st.max, 1)), msg=str(st.msg))
            say(progress=0, msg="writing the radio")
            radio.sync_out()
        finally:
            pipe.close()
    return {"written": written, "problems": problems, "shift": shift, "bounds": (lo, hi)}


def restore(job):
    chirp_common, directory, errors, import_logic, generic_csv = chirp()
    cls = directory.get_radio(job["model"])
    radio = cls(job["image"])
    port = str(job.get("port") or "")
    if port.startswith("image:"):
        radio.save_mmap(job.get("image_out") or port[6:])
        return {"restored": True}
    import serial
    pipe = serial.Serial(port=port, baudrate=cls.BAUD_RATE, timeout=0.5, write_timeout=2, rtscts=getattr(cls, "HARDWARE_FLOW", False))
    try:
        radio.pipe = pipe
        radio.status_fn = lambda st: say(progress=round(100.0 * st.cur / max(st.max, 1)), msg=str(st.msg))
        radio.sync_out()
    finally:
        pipe.close()
    return {"restored": True}


def main():
    try:
        job = json.loads(sys.stdin.read() or "{}")
        global CHIRP_PATH
        CHIRP_PATH = job.get("chirp_path") or None
        fn = {"models": lambda j: models(), "read": read, "write": write, "restore": restore}.get(job.get("job"))
        if not fn:
            raise ValueError("unknown job")
        say(done=fn(job))
    except ImportError:
        say(error="CHIRP is not installed on this server (MeshFu's optional part \"handhelds\").")
    except Exception as e:
        say(error="%s: %s" % (type(e).__name__, e) if str(e) else type(e).__name__)


if __name__ == "__main__":
    main()
