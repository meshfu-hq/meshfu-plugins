"""The Resources plugin: what MeshFu and everything it runs cost this machine, in one place. Uses only ctx.

  machine     processor cores and how busy they are, memory in use, disk free where the data is
  MeshFu      the server itself and each radio's driver process (memory and processor share)
  servers     every container of the TAK, voice and video servers MeshFu manages, grouped by server
  plugins     each plugin with a server part: memory and processor share of its own process (with what it started),
              or "inside MeshFu" for one that runs in MeshFu's own process (its cost is part of the server's)
  ports       the listening TCP ports and the UDP ports of MeshFu's processes, who holds each, connections to each now;
              and each part's outgoing connections
  network     each network interface: bytes and packets in and out, totals and per second now

MeshFu's figures are read every ten seconds, which costs next to nothing. The servers' containers are asked of the
container tool, which takes a second or two, so that is done only while someone has the page open (and for two
minutes after). The last half hour is kept for the small charts. Processor figures are shares of ONE core: 100 % is
one core fully busy, and a machine with eight cores has 800 % to give.
"""
import asyncio, collections, time

EVERY_S, CONTAINERS_EVERY_S, WATCH_S, KEEP = 10, 30, 120, 180


class Sampler:
    def __init__(self, ctx):
        self.ctx = ctx
        self._task, self._watched, self._last_ticks, self._last_machine, self._containers_at = None, 0, {}, None, 0
        self._last_net = {}
        self.now = {"t": 0, "machine": {}, "meshfu": [], "plugins": [], "ports": [], "outgoing": [], "network": [], "servers": [], "containers_asked": False, "note": ""}
        self.history = collections.deque(maxlen=KEEP)

    def start(self):
        self._task = asyncio.get_running_loop().create_task(self._run())

    def stop(self):
        if self._task:
            self._task.cancel()
            self._task = None

    def view(self):
        self._watched = time.time()
        return dict(self.now, history=list(self.history), every_s=EVERY_S)

    async def _run(self):
        while True:
            try:
                await self.sample()
            except Exception:
                pass
            await asyncio.sleep(EVERY_S)

    def _share(self, key, pid, ticks, dt, hz):
        before = self._last_ticks.get(key)
        self._last_ticks[key] = (pid, ticks)
        if ticks is None or before is None or before[0] != pid or before[1] is None or dt <= 0:
            return None
        return round(max(0.0, (ticks - before[1]) / hz / dt * 100), 1)

    def _rate(self, key, value, dt):
        before = self._last_net.get(key)
        self._last_net[key] = value
        if value is None or before is None or value < before or dt <= 0:
            return None                              # the first sample, or the counter started again
        return round((value - before) / dt, 1)

    async def sample(self, now=None):
        now = now or time.time()
        dt = now - (self.now["t"] or now)
        snap = await asyncio.get_running_loop().run_in_executor(None, self.ctx.stats)
        hz = snap.get("tick_hz") or 100
        rows = []
        for p in snap["processes"]:
            row = {k: p.get(k) for k in ("id", "name", "kind", "kind_name", "running", "memory_mb")}
            row["cpu"] = self._share(p["id"], p.get("pid_key"), p.get("ticks"), dt, hz) if p.get("running") else None
            rows.append(row)
        plugins = []
        for p in snap.get("plugins", []):
            row = {k: p.get(k) for k in ("id", "name", "trust", "inside", "running", "processes", "memory_mb")}
            row["cpu"] = self._share("plugin:" + p["id"], p.get("pid_key"), p.get("ticks"), dt, hz) if p.get("running") and not p.get("inside") else None
            plugins.append(row)
        network = []
        for i in snap.get("network", []):
            row = dict(i)
            for k in ("rx_bytes", "tx_bytes"):
                row[k.split("_")[0] + "_per_s"] = self._rate((i["name"], k), i.get(k), dt)
            network.append(row)
        m = snap["machine"]
        total, idle, busy = m.get("ticks"), m.get("idle_ticks"), None
        if total is not None and self._last_machine and total > self._last_machine[0]:
            busy = round(100 * (1 - (idle - self._last_machine[1]) / (total - self._last_machine[0])), 1)
        self._last_machine = (total, idle) if total is not None else None
        machine = {k: m.get(k) for k in ("cores", "load", "memory_total_mb", "memory_used_mb", "disk_free_gb", "disk_total_gb")}
        machine["busy"] = busy
        servers, asked, note = self.now["servers"], self.now["containers_asked"], self.now["note"]
        if now - self._watched <= WATCH_S and now - self._containers_at >= CONTAINERS_EVERY_S:
            self._containers_at = now
            got = await asyncio.get_running_loop().run_in_executor(None, self.ctx.server_stats)
            servers, note, asked = got["servers"], got["note"], True
        elif now - self._watched > WATCH_S:
            asked = False                           # nobody is looking: the container figures shown would be stale
        self.now = {"t": now, "machine": machine, "meshfu": rows, "plugins": plugins, "ports": snap.get("ports", []), "outgoing": snap.get("outgoing", []),
                    "network": network, "servers": servers, "containers_asked": asked, "note": note}
        sum_of = lambda items, k: round(sum(x[k] or 0 for x in items), 1)
        boxes = [c for s in servers for c in s["containers"]] if asked else []
        self.history.append({"t": now, "busy": busy, "memory_used_mb": machine["memory_used_mb"], "meshfu_mb": sum_of(rows, "memory_mb"), "meshfu_cpu": sum_of(rows, "cpu"),
                             "servers_mb": sum_of(boxes, "memory_mb") if asked else None, "servers_cpu": sum_of(boxes, "cpu") if asked else None})
        return self.now


def setup(ctx):
    viewer = ctx.need("viewer")
    s = Sampler(ctx)
    ctx.sampler = s                                   # for tests
    ctx.on_start(s.start)
    ctx.on_stop(s.stop)

    @ctx.router.get("/api/resources")
    def view(who=viewer):
        """The machine, MeshFu's own processes, its plugins, ports and network, the managed servers, and the last half hour."""
        return s.view()
