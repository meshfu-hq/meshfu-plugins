"""The Teams and incidents plugin (interface version 2): a status board for people, vehicles and teams; the ICS-205,
ICS-213 and ICS-214 forms of an incident; and START triage tags. See teams.py for what it keeps and forms.py for what
goes over the mesh. Uses only ctx: radios, nodes and map shapes always; positions, messages, contacts and the
incident list only when allowed in its permissions (none of them to begin with)."""
import asyncio, csv, io

from fastapi import Body, HTTPException, Response

from .teams import Teams, TeamsError, cell
from .forms import FormError


def setup(ctx):
    viewer, operator, admin = ctx.need("viewer"), ctx.need("operator"), ctx.need("admin")
    allowed = lambda scope: any(g == scope or g.startswith(scope + "@") or g.startswith(scope + "?") for g in ctx.granted())
    tm = Teams(ctx, allowed)
    ctx.teams = tm                                     # for tests
    loop = {"aio": None}

    def started():
        loop["aio"] = asyncio.get_running_loop()
    ctx.on_start(started)

    # ---- what comes over the mesh, on the radios and channels chosen
    last, seen = {}, {}

    def on_message(radio_id, data):
        if not isinstance(data, dict) or data.get("direction") != "rx":
            return                                     # (while dark, what is heard is still recorded: only the answer waits)
        mid = (radio_id, data.get("id"))
        if data.get("id") is not None:
            if mid in seen:
                return                                 # the same message again (a mark on it changed)
            seen[mid] = True
            if len(seen) > 5000:
                seen.clear()
        try:
            answer = tm.heard(radio_id, data)
        except (TeamsError, FormError):
            return
        node = data.get("from_id") or data.get("peer")
        if answer and data.get("peer") and tm.conf()["answer"] and allowed("messages:send") and loop["aio"] and not ctx.dark():
            import time
            if time.time() - last.get((radio_id, node), 0) < 10:
                return
            last[(radio_id, node)] = time.time()

            async def say():
                try:
                    await ctx.send(radio_id, answer, peer=data.get("peer"))
                except Exception:
                    pass                               # dark, over the limit or not connected
            asyncio.run_coroutine_threadsafe(say(), loop["aio"])
    ctx.on("message", on_message)
    ctx.on("incident", lambda radio_id, data: tm.heard_incident(data))

    ctx.overlay("teams", "Teams (status board)", "live", shapes=lambda view: tm.unit_layer(view), color="#2563eb")
    ctx.overlay("triage", "Triage tags (tag and color only)", "live", shapes=lambda view: tm.triage_layer(view), color="#dc2626")

    # ---- for other plugins (one that lists this one in its manifest's uses or depends): reading the patients and the
    # forms, and adding a patient. A patient is only ever added: no service changes or removes one that is listed.
    # patients and incident forms are sensitive: MeshFu lets only a plugin that holds the permission itself use these
    ctx.offer("patients", lambda: tm.offered_patients(), needs="patients:read")
    ctx.offer("patient_add", lambda tag, color, lat=None, lon=None, where="", dest="", note="", by="", via="":
              tm.offered_patient_add(tag, color, lat, lon, where, dest, note, by, via), needs="patients:write")
    ctx.offer("forms", lambda: tm.offered_forms(), needs="patients:read")
    ctx.offer("form", lambda id, tz=0: tm.offered_form(id, tz), needs="patients:read")

    def go(fn):
        try:
            return fn()
        except (TeamsError, FormError) as e:
            raise HTTPException(400, str(e))

    async def ago(coro):
        try:
            return await coro
        except (TeamsError, FormError) as e:
            raise HTTPException(400, str(e))

    def radios_for_sending():
        out = []
        for r in ctx.radios():
            if r.get("protocol") in ("sms", "iridium"):
                continue
            out.append({"id": r["id"], "label": r.get("label") or r["id"], "protocol": r.get("protocol"), "state": r.get("state"),
                        "channels": [{"index": c.get("index"), "name": c.get("name") or c.get("title") or "", "private": bool(c.get("private"))}
                                     for c in ctx.channels(r["id"]) if c.get("used") is not False]})
        return out

    def can():
        return {"send": allowed("messages:send"), "hear": allowed("messages:read"), "contacts": allowed("contacts:read"),
                "incidents": allowed("incidents:read"), "positions": allowed("positions:read")}

    @ctx.router.get("/api/teams")
    def view(who=viewer):
        """The open incident with its board, forms and log; patients for operators; settings for administrators."""
        i = tm.current()
        staff = who["role"] in ("admin", "operator")
        out = {"can": can(), "incident": tm.incident(i["id"]) if i else None, "incidents": tm.incidents(), "units": tm.board(),
               "forms": tm.forms(i["id"]) if i else [], "log": tm.log(i["id"]) if i else [],
               "patients": tm.patients(i["id"]) if i and staff else [], "overdue_min": tm.conf()["overdue_min"],
               "part_bytes": tm.conf()["part_bytes"]}
        if staff:
            out["radios"] = radios_for_sending()
            out["handhelds"] = tm.handheld_lists()
            out["contacts"] = [{"id": p["id"], "name": p["name"]} for p in ctx.contacts()] if allowed("contacts:read") else []
            out["reports"] = [{"id": r["id"], "words": r.get("words") or r.get("text") or "", "from_name": r.get("from_name"), "t": r.get("t"),
                               "drill": bool(r.get("drill"))} for r in ctx.incidents("open")] if allowed("incidents:read") else []
        if who["role"] == "admin":
            out["conf"] = tm.conf()
        return out

    @ctx.router.put("/api/teams/settings")
    def settings(body: dict = Body(...), who=admin):
        """{listen: {radio: {direct, channels}}, answer, overdue_min, part_bytes, map_triage}"""
        out = go(lambda: tm.set_conf(body))
        ctx.audit("settings changed", who["name"])
        return out

    @ctx.router.get("/api/teams/nodes")
    def nodes(who=operator):
        """Nodes to link to a member of the board: [{radio, id, name}]."""
        return [{"radio": n["radio_id"], "id": n["node_id"], "name": n.get("long_name") or n.get("short_name") or n["node_id"]} for n in ctx.nodes()][:2000]

    # ---- incidents
    @ctx.router.post("/api/teams/incidents")
    def start(body: dict = Body(...), who=operator):
        return go(lambda: tm.start(body, who["name"]))

    @ctx.router.get("/api/teams/incidents/{iid}")
    def one(iid: int, who=viewer):
        """A past incident, with its forms and log (its patient records were deleted when it closed)."""
        i = go(lambda: tm.incident(iid))
        return dict(i, forms=tm.forms(iid), log=tm.log(iid),
                    patients=tm.patients(iid) if who["role"] in ("admin", "operator") else [])

    @ctx.router.put("/api/teams/incidents/{iid}")
    def change(iid: int, body: dict = Body(...), who=operator):
        return go(lambda: tm.update_incident(iid, body, who["name"]))

    @ctx.router.post("/api/teams/incidents/{iid}/close")
    def close(iid: int, who=operator):
        return go(lambda: tm.close(iid, who["name"]))

    @ctx.router.delete("/api/teams/incidents/{iid}")
    def remove(iid: int, who=admin):
        go(lambda: tm.remove(iid))
        ctx.audit("incident deleted", who["name"])
        return {"ok": True}

    @ctx.router.get("/api/teams/plan-rows")
    def plan_rows(handhelds: str = "", who=operator):
        """ICS-205 rows from MeshFu's radios and channels, and from a handheld list when one is named."""
        return go(lambda: tm.plan_rows(handhelds or None))

    # ---- the board
    @ctx.router.post("/api/teams/units")
    def unit_add(body: dict = Body(...), who=operator):
        return go(lambda: tm.add_unit(body, who["name"]))

    @ctx.router.put("/api/teams/units/{uid}")
    def unit_change(uid: int, body: dict = Body(...), who=operator):
        return go(lambda: tm.update_unit(uid, body, who["name"]))

    @ctx.router.post("/api/teams/units/{uid}/checkin")
    def unit_checkin(uid: int, body: dict = Body(default={}), who=operator):
        return go(lambda: tm.checkin(uid, who["name"], (body or {}).get("note", "")))

    @ctx.router.delete("/api/teams/units/{uid}")
    def unit_remove(uid: int, who=operator):
        go(lambda: tm.remove_unit(uid, who["name"]))
        return {"ok": True}

    # ---- ICS-214 lines written by hand
    @ctx.router.post("/api/teams/log")
    def log_add(body: dict = Body(...), who=operator):
        go(lambda: tm._need_current())
        return {"id": go(lambda: tm.note(body.get("text"), who["name"], auto=False))}

    @ctx.router.delete("/api/teams/log/{entry_id}")
    def log_remove(entry_id: int, who=operator):
        go(lambda: tm.unnote(entry_id))
        return {"ok": True}

    # ---- ICS-213
    @ctx.router.post("/api/teams/forms")
    def form_new(body: dict = Body(...), who=operator):
        return go(lambda: tm.save_form(body, who["name"]))

    @ctx.router.put("/api/teams/forms/{fid}")
    def form_change(fid: int, body: dict = Body(...), who=operator):
        return go(lambda: tm.save_form(body, who["name"], fid))

    @ctx.router.get("/api/teams/forms/{fid}/lines")
    def form_lines(fid: int, who=operator):
        """The lines the message would go out as."""
        return go(lambda: tm.lines_of(fid))

    @ctx.router.post("/api/teams/forms/{fid}/send")
    async def form_send(fid: int, body: dict = Body(...), who=operator):
        """{radio, channel, peer}"""
        return await ago(tm.send_form(fid, str(body.get("radio") or ""), body.get("channel") or 0, body.get("peer") or None, who["name"]))

    @ctx.router.post("/api/teams/forms/{fid}/reply")
    async def form_reply(fid: int, body: dict = Body(...), who=operator):
        """{reply, by, send}: send false records a reply given another way (on paper, by voice)."""
        return await ago(tm.reply_form(fid, body.get("reply"), body.get("by"), who["name"], send=body.get("send", True) is not False))

    @ctx.router.delete("/api/teams/forms/{fid}")
    def form_remove(fid: int, who=operator):
        go(lambda: tm.remove_form(fid))
        return {"ok": True}

    # ---- triage
    @ctx.router.post("/api/teams/patients")
    def patient_new(body: dict = Body(...), who=operator):
        return go(lambda: tm.save_patient(body, who["name"]))

    @ctx.router.put("/api/teams/patients/{pid}")
    def patient_change(pid: int, body: dict = Body(...), who=operator):
        return go(lambda: tm.save_patient(body, who["name"], pid))

    @ctx.router.post("/api/teams/patients/{pid}/send")
    async def patient_send(pid: int, body: dict = Body(...), who=operator):
        return await ago(tm.send_patient(pid, str(body.get("radio") or ""), body.get("channel") or 0, body.get("peer") or None, who["name"]))

    @ctx.router.delete("/api/teams/patients/{pid}")
    def patient_remove(pid: int, who=operator):
        go(lambda: tm.remove_patient(pid, who["name"]))
        return {"ok": True}

    @ctx.router.get("/api/teams/patients.csv")
    def patients_csv(who=operator):
        """The open incident's patient list, for a record that must be kept after it closes."""
        i = go(lambda: tm._need_current())
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["tag", "color", "where", "latitude", "longitude", "taken_to", "note", "first_listed_utc", "changed_utc"])
        import time
        stamp = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t)) if t else ""
        for p in tm.patients(i["id"]):
            w.writerow([cell(p["tag"]), p["color"], cell(p["where_"] or ""), "" if p["lat"] is None else p["lat"], "" if p["lon"] is None else p["lon"],
                        cell(p["dest"] or ""), cell(p["note"] or ""), stamp(p["t"]), stamp(p["changed"])])
        ctx.audit("patient list downloaded", who["name"])
        return Response(out.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="patients.csv"'})
