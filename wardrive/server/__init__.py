"""Wardrive: packets heard, logged with this server's position. Receiving only. Uses only ctx (interface version 2)."""
from fastapi import Body, Response

from .wardrive import Db, Wardrive


def setup(ctx):
    viewer, operator = ctx.need("viewer"), ctx.need("operator")
    wd = Wardrive(Db(ctx.db()), ctx.location)
    ctx.on("packet", lambda radio, p: wd._on_event(radio, "packet", p))

    @ctx.router.get("/api/wardrive")
    def view(who=viewer):
        return wd.view()

    @ctx.router.post("/api/wardrive")
    def switch(body: dict = Body(...), who=operator):
        out = wd.set(bool(body.get("on")), body.get("name"))
        ctx.audit("wardrive session %s: %s" % ("started" if out["on"] else "stopped", out.get("session") or ""), who["name"])
        ctx.emit("changed")
        return out

    @ctx.router.get("/api/wardrive/points")
    def points(session: str | None = None, format: str = "geojson", who=viewer):
        if format == "csv":
            return Response(wd.csv(session), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="wardrive.csv"'})
        return wd.geojson(session)

    @ctx.router.delete("/api/wardrive")
    def remove(session: str, who=operator):
        wd.remove(session)
        ctx.audit("wardrive session deleted: " + session, who["name"])
        return wd.view()
