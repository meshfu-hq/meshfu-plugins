"""The Coverage plugin's helper process: the heavy sums, away from MeshFu's own process.

Started by coverage.py as a program of its own (python -I helper.py), never as a copy of the running server: it holds
none of MeshFu's network ports, database or data-folder lock, only its own two pipes. It keeps its store of land
heights between jobs, and ends by itself when MeshFu closes the pipe or goes away.

On its input and output: frames of a 4-byte length and a pickle, between this plugin's own two halves only. The first
frame is the list of folders to load Python modules from (the same as the plugin's own); each later one is a job
(folder, dark, method, args, named args), answered with ("ok", result), ("error", class name, text) for the plugin's
own errors, or ("raise", pickled exception or text) for anything else."""
import importlib.util, os, pickle, struct, sys, threading, time


def frames(inp):
    while True:
        head = inp.read(4)
        if len(head) < 4:
            return                               # the pipe closed: MeshFu stopped the helper, or went away
        (n,) = struct.unpack(">I", head)
        body = inp.read(n)
        if len(body) < n:
            return
        yield pickle.loads(body)


def main():
    inp = sys.stdin.buffer
    out = os.fdopen(os.dup(1), "wb")             # answers leave by the real output...
    os.dup2(2, 1)                                # ...and anything a library prints goes with the errors, not into the answers
    parent = os.getppid()

    def watch():                                 # MeshFu gone without closing the pipe (killed): this ends too
        while True:
            time.sleep(2)
            if os.getppid() != parent:
                os._exit(0)
    threading.Thread(target=watch, daemon=True).start()
    jobs = frames(inp)
    sys.path[:] = [p for p in next(jobs, []) if isinstance(p, str)] or sys.path
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location("mfp_coverage_helper", os.path.join(here, "coverage.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    for folder, dark, method, a, k in jobs:
        try:
            res = ("ok", mod._helper(folder, dark, method, a, k))
        except mod.CoverageError as e:
            res = ("error", type(e).__name__, str(e))
        except Exception as e:
            try:
                res = ("raise", pickle.dumps(e))
            except Exception:
                res = ("raise", "%s: %s" % (type(e).__name__, e))
        data = pickle.dumps(res)
        out.write(struct.pack(">I", len(data)) + data)
        out.flush()


if __name__ == "__main__":
    main()
