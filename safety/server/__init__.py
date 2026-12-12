"""The Safety plugin's routes (everything is in safety.py).

Other plugins that list safety in their manifest's uses may call, for an account by its name:
  safety.status(account, state, circle=None, lat=None, lon=None, note="", code=None, drill=False)
      state "ok" | "help" | "pickup": one press, as the page's buttons (answers an open sweep, OK checks in)
  safety.me(account)        the account's circle, its open check-in and the sweeps asking it (what a page's strip shows)
  safety.board(account)     the latest state of each person in the account's circles
  safety.circles(account)   the circles the account's contact is in: [{id, name, members: [contact ids], channel:
                            {radio, index} or None}] (MeshFu uses it for an adult account's conversations and people)
MeshFu's own pages use the same through /api/safety (below)."""
from fastapi import Body, HTTPException, Response

from .safety import STATES, Safety, SafetyError


def setup(ctx):
    viewer, operator, admin = ctx.need("viewer"), ctx.need("operator"), ctx.need("admin")
    s = Safety(ctx)
    ctx.safety = s                                        # for tests
    ctx.on_start(s.start)
    ctx.on_stop(s.stop)

    def run(fn, *a, **k):
        try:
            return fn(*a, **k)
        except SafetyError as e:
            raise HTTPException(400, str(e))

    def as_viewer(account):
        return {"name": str(account), "role": "viewer"}

    ctx.offer("status", lambda account, state, circle=None, lat=None, lon=None, note="", code=None, drill=False:
              s.status(as_viewer(account), state, circle=circle, lat=lat, lon=lon, note=note, code=code, drill=drill, how="app"))
    ctx.offer("me", lambda account: s.bar(as_viewer(account)))
    ctx.offer("board", lambda account: s.view(as_viewer(account))["board"])
    ctx.offer("circles", lambda account: s.circles_for(str(account)))

    @ctx.router.get("/api/safety")
    def view(who=viewer):
        """What this account may see: its own settings, circles, check-ins, sweeps, the board of who is OK, notices; for
        operators also nets and radios; for administrators the setup."""
        return s.view(who)

    @ctx.router.get("/api/safety/bar")
    def bar(who=viewer):
        """For the strip above the page: urgent notices not seen yet, this account's open check-in, sweeps asking it."""
        return s.bar(who)

    @ctx.router.put("/api/safety/me")
    def me(body: dict = Body(...), who=viewer):
        """This account's own: circle told by default, circle told on duress, duress code, check-in code, ask for it."""
        return run(s.set_profile, who, body)

    @ctx.router.post("/api/safety/status")
    def status(body: dict = Body(...), who=viewer):
        """I'm OK, need help or pick me up: {state, circle?, lat?, lon?, note?, code?, drill?}."""
        if body.get("state") not in STATES:
            raise HTTPException(400, "Choose OK, need help or pick me up.")
        return run(s.status, who, body["state"], circle=body.get("circle"), lat=body.get("lat"), lon=body.get("lon"), note=body.get("note") or "",
                   code=body.get("code"), drill=bool(body.get("drill")))

    @ctx.router.post("/api/safety/notices/seen")
    def seen(body: dict = Body(...), who=viewer):
        return s.seen(who, body.get("ids") or [])

    # ---- check-ins
    @ctx.router.post("/api/safety/timers")
    def timer_add(body: dict = Body(...), who=viewer):
        """A check-in: {due (seconds since 1970), what, where, with, grace_min, circle, remind_min, drill, zone}."""
        return run(s.timer_add, who, body)

    @ctx.router.post("/api/safety/timers/{tid}/checkin")
    def checkin(tid: int, body: dict = Body(default={}), who=viewer):
        return run(s.checkin, who, tid, code=body.get("code"), lat=body.get("lat"), lon=body.get("lon"))

    @ctx.router.post("/api/safety/timers/{tid}/extend")
    def extend(tid: int, body: dict = Body(...), who=viewer):
        return run(s.extend, who, tid, body.get("due"))

    @ctx.router.delete("/api/safety/timers/{tid}")
    def cancel(tid: int, who=viewer):
        return run(s.cancel, who, tid)

    # ---- sweeps
    @ctx.router.post("/api/safety/sweeps")
    def sweep(body: dict = Body(...), who=operator):
        """Ask a circle "Are you OK?": {circle, question?, drill?}."""
        out = run(s.sweep_start, who, body.get("circle"), body.get("question") or "", bool(body.get("drill")))
        ctx.audit("sweep of %s started%s" % (out["circle_name"], " (drill)" if out["drill"] else ""), who["name"])
        return out

    @ctx.router.post("/api/safety/sweeps/{sid}/mark")
    def sweep_mark(sid: int, body: dict = Body(...), who=operator):
        """Mark a person's answer by hand (heard by voice or phone): {person, state} (state "" takes it back)."""
        return run(s.sweep_mark, who, sid, body.get("person"), body.get("state") or "")

    @ctx.router.post("/api/safety/sweeps/{sid}/again")
    def sweep_again(sid: int, who=operator):
        return run(s.sweep_again, who, sid)

    @ctx.router.post("/api/safety/sweeps/{sid}/close")
    def sweep_close(sid: int, who=operator):
        return run(s.sweep_close, who, sid)

    @ctx.router.get("/api/safety/sweeps/{sid}/csv")
    def sweep_csv(sid: int, who=operator):
        return Response(run(s.sweep_csv, sid), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="meshfu-sweep-%d.csv"' % sid})

    # ---- net control
    @ctx.router.post("/api/safety/nets")
    def net_open(body: dict = Body(...), who=operator):
        """Open a net: {name, radio?, channel?, auto?, circle?} (auto: log messages heard on that channel as check-ins)."""
        return run(s.net_open, who, body)

    @ctx.router.post("/api/safety/nets/{nid}/log")
    def net_log(nid: int, body: dict = Body(...), who=operator):
        """A check-in heard: {station, name?, remarks?, traffic?, person?}."""
        return run(s.net_log, who, nid, body)

    @ctx.router.delete("/api/safety/nets/{nid}/log/{n}")
    def net_unlog(nid: int, n: int, who=operator):
        return run(s.net_unlog, who, nid, n)

    @ctx.router.post("/api/safety/nets/{nid}/close")
    def net_close(nid: int, who=operator):
        return run(s.net_close, who, nid)

    @ctx.router.get("/api/safety/nets/{nid}/csv")
    def net_csv(nid: int, who=operator):
        return Response(run(s.net_csv, nid), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="meshfu-net-%d.csv"' % nid})

    # ---- setup (administrators)
    @ctx.router.put("/api/safety/setup")
    def setup_(body: dict = Body(...), who=admin):
        """Circles, which account is which contact (links), geofences, help_words, grace_min, nudge, practice, zone:
        whichever are given."""
        run(s.setup, body, who)
        return s.view(who)

    @ctx.router.post("/api/safety/areas")
    def area_add(body: dict = Body(...), who=admin):
        """A new area for geofences, kept by the Automation plugin: {name, lat, lon, radius_m}."""
        if not ctx.has("automation"):
            raise HTTPException(400, "Areas are kept by the Automation plugin: switch it on first.")
        try:
            out = ctx.use("automation.add_area", name=body.get("name"), lat=body.get("lat"), lon=body.get("lon"), radius_m=body.get("radius_m"))
        except Exception as e:
            raise HTTPException(400, str(e) or "The area was not added.")
        s._areas = (0.0, [])
        return out

    @ctx.router.post("/api/safety/watch")
    def watch(body: dict = Body(...), who=admin):
        """Cabin and vehicle watch: {kind: vehicle|freezer|door|visitor, radio, node, name?, radius_m?, value?, contains?,
        notify?, channel?: {radio, index}} made into Automation rules."""
        return run(s.watch, who, body)
