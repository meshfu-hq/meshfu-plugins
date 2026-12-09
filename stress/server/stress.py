"""Network stress test: how stable is the path to each node of a private network?

A test probes chosen nodes of one radio, round after round, and measures for each probe whether an answer came
back and how long it took. Two kinds of probe:
- "route": a route request (trace or path discovery). Nothing shows up in anyone's chat. The answer also tells the
  number of hops.
- "message": a short direct message with a delivery receipt. It shows in the recipient's chat, so it is the test
  closest to real use.

It transmits, so it is paced: one probe at a time, never closer together than MIN_GAP_S, and at most MAX_PROBES in
one test. It needs the operator role, is refused while dark, and stops when asked.
"""
import asyncio, statistics, time, uuid

MIN_GAP_S, MAX_PROBES, WAIT_S = 6, 240, 75        # tests shorten these
ROUTE_TOOLS = ("trace", "path")


class StressError(Exception):
    pass


def verdict(sent, answered, times):
    """Words for the result of one node or of the whole test."""
    if not sent:
        return "No data"
    rate = answered / sent
    slow = statistics.median(times) > 20 if times else False
    if rate >= 0.95 and not slow:
        return "Stable"
    if rate >= 0.8:
        return "Mostly stable" + (" (slow)" if slow else "")
    if rate >= 0.5:
        return "Unstable"
    return "Unreliable" if answered else "Unreachable"


class Stress:
    def __init__(self, ctx):
        self.ctx, self.is_dark = ctx, ctx.dark
        self.job, self.task, self.waiting = None, None, None
        ctx.on("tool", lambda radio, data: self._on_event(radio, "tool", data))
        ctx.on("message", lambda radio, data: self._on_event(radio, "message", data))

    # an answer to the probe that is out now
    def _on_event(self, radio_id, kind, data):
        w = self.waiting
        if not w or radio_id != w["radio"] or not isinstance(data, dict):
            return
        if w["kind"] == "route" and kind == "tool" and data.get("node_id") == w["node"] and data.get("tool") in ROUTE_TOOLS:
            w["hops"] = len(data.get("hops") or []) or None
            w["result"] = bool(data.get("ok"))
            w["event"].set()
        elif w["kind"] == "message" and kind == "message" and data.get("packet_id") is not None and str(data.get("packet_id")) == str(w.get("packet_id")):
            ack = data.get("ack") or "pending"
            if ack not in ("pending", "sent"):
                w["result"] = ack == "delivered"
                w["event"].set()

    def view(self):
        j = self.job
        if not j:
            return {"running": False}
        nodes = []
        for nid, n in j["nodes"].items():
            t = n["times"]
            nodes.append({"node_id": nid, "sent": n["sent"], "answered": n["answered"], "failed": n["sent"] - n["answered"],
                          "rate": round(100 * n["answered"] / n["sent"]) if n["sent"] else None, "median_s": round(statistics.median(t), 1) if t else None,
                          "worst_s": round(max(t), 1) if t else None, "hops": n["hops"], "verdict": verdict(n["sent"], n["answered"], t)})
        sent, answered = sum(n["sent"] for n in nodes), sum(n["answered"] for n in nodes)
        times = [x for n in j["nodes"].values() for x in n["times"]]
        return {"running": j["state"] == "running", "state": j["state"], "id": j["id"], "radio": j["radio"], "kind": j["kind"], "rounds": j["rounds"], "round": j["round"],
                "gap_s": j["gap_s"], "started": j["started"], "ended": j.get("ended"), "total": j["rounds"] * len(nodes), "sent": sent, "answered": answered,
                "rate": round(100 * answered / sent) if sent else None, "median_s": round(statistics.median(times), 1) if times else None,
                "verdict": verdict(sent, answered, times), "nodes": nodes, "note": j.get("note", ""), "by": j["by"]}

    def start(self, body, by):
        if self.job and self.job["state"] == "running":
            raise StressError("A test is already running.")
        if self.is_dark():
            raise StressError("MeshFu is dark. Go live to run a test.")
        radio = str(body.get("radio") or "")
        p = next((r for r in self.ctx.radios() if r["id"] == radio), None)
        if not p or p.get("state") != "connected":
            raise StressError("That radio is not connected.")
        nodes = [str(n) for n in body.get("nodes") or [] if n and n != p.get("me")][:40]
        if not nodes:
            raise StressError("Select at least one node to test.")
        kind = "message" if body.get("kind") == "message" else "route"
        tool = next((t for t in ROUTE_TOOLS if any(x[0] == t for x in p.get("tools") or [])), None)
        if kind == "route" and not tool:
            raise StressError("This type of radio has no route request. Use the message probe instead.")
        rounds = max(1, min(int(body.get("rounds") or 5), 50))
        gap = max(MIN_GAP_S, min(int(body.get("gap_s") or 15), 300))
        if rounds * len(nodes) > MAX_PROBES:
            raise StressError("That is %d probes. A test may send at most %d: use fewer rounds or fewer nodes." % (rounds * len(nodes), MAX_PROBES))
        self.job = {"id": uuid.uuid4().hex[:8], "radio": radio, "kind": kind, "tool": tool, "rounds": rounds, "round": 0, "gap_s": gap, "state": "running", "started": time.time(), "by": by,
                    "nodes": {n: {"sent": 0, "answered": 0, "times": [], "hops": None} for n in nodes}}
        self.task = asyncio.get_running_loop().create_task(self._run(self.job))
        self.ctx.audit("network stress test started: %s: %d nodes, %d rounds, %s probes" % (radio, len(nodes), rounds, kind), by)
        return self.view()

    def stop(self):
        if self.job and self.job["state"] == "running":
            self.job["state"] = "stopping"
        return self.view()

    async def _run(self, j):
        try:
            for rnd in range(j["rounds"]):
                j["round"] = rnd + 1
                for nid, n in j["nodes"].items():
                    if j["state"] != "running" or self.is_dark():
                        j["state"], j["note"] = "stopped", "Stopped before it finished."
                        return
                    began = time.time()
                    w = self.waiting = {"radio": j["radio"], "node": nid, "kind": j["kind"], "event": asyncio.Event(), "result": None, "hops": None}
                    n["sent"] += 1
                    try:
                        if j["kind"] == "route":
                            await self.ctx.call(j["radio"], "node_tool", name=j["tool"], node_id=nid)
                        else:
                            row = await self.ctx.send(j["radio"], "MeshFu link test %d/%d" % (rnd + 1, j["rounds"]), peer=nid)
                            w["packet_id"] = (row or {}).get("packet_id")
                        await asyncio.wait_for(w["event"].wait(), WAIT_S)
                    except asyncio.TimeoutError:
                        pass
                    except Exception as e:
                        j["note"] = "Last problem: %s" % (str(e)[:120] or e.__class__.__name__)
                    self.waiting = None
                    if w["result"]:
                        n["answered"] += 1
                        n["times"].append(time.time() - began)
                        n["hops"] = w["hops"] if w["hops"] is not None else n["hops"]
                    self.ctx.emit("changed")
                    rest = j["gap_s"] - (time.time() - began)
                    if rest > 0:
                        await asyncio.sleep(rest)
            j["state"] = "done"
        finally:
            j["ended"] = time.time()
            self.waiting = None
            if j["state"] == "stopping":
                j["state"] = "stopped"
            self.ctx.emit("changed")
