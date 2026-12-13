"""TAK record and replay: keeps a record of what the TAK devices connected to this server report, for a set time,
replays it on MeshFu's map and writes it as GPX or KML. Uses only ctx (interface version 2).

Recording   Off until an administrator enables it. Positions (thinned) and alerts are then kept; lines said to
            everyone and other events for everyone only if chosen. What devices send each other privately never
            reaches a plugin, so it is never recorded.
Limits      Days kept (7; 1 to 90) and the maximum record size (200 MB): the oldest goes first.
Who reads   Viewers: which devices were recorded and the time the record spans. Operators: positions, events and
            chat lines, the replay and the files. Administrators: the settings, and erasing a time span or everything
            (written to the audit log).
Replay      One moment of a time span as shapes for the map: each device's trail up to the moment and its place at
            it. The page draws them on the person's own map. MeshFu gives a layer of its own list (ctx.overlay) to
            everyone signed in, viewers too, so that layer ("Shared replay") exists only if an administrator enables
            it, and shows only what an operator chooses to show to everyone.

Nothing is sent to the TAK devices, fetched from the internet or sent over a radio."""
import math
from typing import List

from fastapi import Body, HTTPException, Query, Response

from . import export
from .record import EVENT_KINDS, LIST_EVENTS, MAX_CHOSEN, RecordError, Recorder, text


def setup(ctx):
    viewer, operator, admin = ctx.need("viewer"), ctx.need("operator"), ctx.need("admin")
    rec = Recorder(ctx)
    ctx.rec = rec                                    # for tests

    def heard(radio, data):
        rec.take(data)

    def started():
        # MeshFu drops a plugin's listener when the plugin is disabled, and an enabled plugin is started again, not
        # set up again: so the listener is set at every start too. Told twice, the recorder takes a thing once.
        ctx.on("tak", heard)
        rec.start()
    ctx.on("tak", heard)
    try:
        rec.prune()                                  # the limits apply before anything is read
    except Exception:
        ctx.log.exception("the limits of the TAK record could not be applied")
    rec.offer()
    ctx.on_start(started)
    ctx.on_stop(rec.stop)

    def span(t0, t1):
        if not all(isinstance(t, float) and math.isfinite(t) and 0 <= t <= 4e10 for t in (t0, t1)) or t0 > t1:
            raise HTTPException(400, "Give the time span as two times in seconds since 1970, the start not after the end.")
        return t0, t1

    def chosen(uids):
        uids = sorted({text(u, 200) for u in uids or [] if u})
        if len(uids) > MAX_CHOSEN:
            raise HTTPException(400, "Choose at most %d devices, or none for all of them." % MAX_CHOSEN)
        return uids or None

    def told():
        try:
            ctx.emit("changed", None)                # pages read the state again
        except Exception:
            pass

    @ctx.router.get("/api/tak-replay")
    def view(who=viewer):
        """Whether recording is on, what is kept and for how long, the time the record spans and how much it holds."""
        return rec.view()

    @ctx.router.put("/api/tak-replay")
    def change(body: dict = Body(...), who=admin):
        """Change the settings: on, days (1 to 90), max_mb, kinds {positions, chat, alerts, events}, share."""
        try:
            c = rec.set_conf(body)
        except RecordError as e:
            raise HTTPException(400, str(e))
        ctx.audit("TAK recording settings changed: recording %s; kept: %s; days kept: %d; maximum size: %d MB; shared replay layer %s"
                  % ("enabled" if c["on"] else "disabled", ", ".join(k for k, v in c["kinds"].items() if v) or "nothing", c["days"], c["max_mb"], "enabled" if c["share"] else "disabled"), who.get("name"))
        told()
        return rec.view()

    @ctx.router.get("/api/tak-replay/devices")
    def devices(who=viewer):
        """The devices something is kept of: name, team, first seen, last seen, points kept."""
        return {"devices": rec.devices()}

    @ctx.router.get("/api/tak-replay/events")
    def events(t0: float = Query(..., alias="from"), t1: float = Query(..., alias="to"), uid: List[str] = Query(default=[]), kind: List[str] = Query(default=[]),
               limit: int = LIST_EVENTS, who=operator):
        """The events of a time span, newest first: lines said to everyone, alerts and their cancellations, devices leaving, other events."""
        if any(k not in EVENT_KINDS for k in kind):
            raise HTTPException(400, "A kind is one of %s." % ", ".join(EVENT_KINDS))
        rows, more = rec.events(*span(t0, t1), chosen(uid), sorted(set(kind)) or None, max(1, min(int(limit), LIST_EVENTS)))
        return {"events": rows, "more": more}

    @ctx.router.get("/api/tak-replay/events/{event_id}")
    def event(event_id: int, who=operator):
        """One event, with its XML."""
        row = rec.event(event_id)
        if not row:
            raise HTTPException(404, "That event is not in the record.")
        return row

    @ctx.router.get("/api/tak-replay/moment")
    def moment(t0: float = Query(..., alias="from"), t1: float = Query(..., alias="to"), at: float = Query(...), uid: List[str] = Query(default=[]), who=operator):
        """One moment of a time span: GeoJSON shapes for the map (each device's trail up to the moment and its place
        at it), and the chat and alerts near it."""
        t0, t1 = span(t0, t1)
        if not math.isfinite(at):
            raise HTTPException(400, "Give the moment as a time in seconds since 1970.")
        return rec.moment(t0, t1, at, chosen(uid))

    @ctx.router.put("/api/tak-replay/shared")
    def share(body: dict = Body(...), who=operator):
        """Show a moment to everyone signed in, on the map layer "Shared replay": {from, to, at, uids}. It ends ten
        minutes after it was last set."""
        try:
            t0, t1, at = (float(body.get(k)) for k in ("from", "to", "at"))
        except (TypeError, ValueError):
            raise HTTPException(400, "Give from, to and at as times in seconds since 1970.")
        t0, t1 = span(t0, t1)
        uids = body.get("uids") or []
        if not math.isfinite(at) or not isinstance(uids, list) or not all(isinstance(u, str) for u in uids):
            raise HTTPException(400, "Give the moment as a time, and the devices as a list of their uids.")
        try:
            out = rec.share(t0, t1, at, chosen(uids), who.get("name") or "")
        except RecordError as e:
            raise HTTPException(409, str(e))
        return {"shared": out}

    @ctx.router.delete("/api/tak-replay/shared")
    def unshare(who=operator):
        """Stop showing a replay to everyone."""
        if rec.unshare():
            told()
        return {"shared": None}

    def a_file(kind, t0, t1, uid, who):
        t0, t1 = span(t0, t1)
        uids = chosen(uid)
        try:
            tracks = rec.tracks(t0, t1, uids)
            body = export.gpx(tracks, t0, t1) if kind == "gpx" else export.kml(tracks, rec.placed_events(t0, t1, uids), t0, t1)
        except RecordError as e:
            raise HTTPException(413, str(e))
        which = "1 device chosen" if uids and len(uids) == 1 else "%d devices chosen" % len(uids) if uids else "all devices"
        ctx.audit("TAK record written as a %s file: %s to %s, %s" % (kind.upper(), export.stamp(t0), export.stamp(t1), which), who.get("name"))
        return Response(body, media_type="application/gpx+xml" if kind == "gpx" else "application/vnd.google-earth.kml+xml",
                        headers={"Content-Disposition": 'attachment; filename="%s"' % export.file_name(t0, t1, kind)})

    @ctx.router.get("/api/tak-replay/export")
    def export_fits(t0: float = Query(..., alias="from"), t1: float = Query(..., alias="to"), uid: List[str] = Query(default=[]), kind: str = "gpx", who=operator):
        """How many points (and for KML, events) a file of a time span would hold, or why it cannot be written: asked by
        the page before a download, so that a refusal is said in words."""
        if kind not in ("gpx", "kml"):
            raise HTTPException(400, "A file is gpx or kml.")
        t0, t1 = span(t0, t1)
        try:
            return rec.fits(t0, t1, chosen(uid), events=kind == "kml")
        except RecordError as e:
            raise HTTPException(413, str(e))

    @ctx.router.get("/api/tak-replay/export.gpx")
    def export_gpx(t0: float = Query(..., alias="from"), t1: float = Query(..., alias="to"), uid: List[str] = Query(default=[]), who=operator):
        """A GPX file of a time span: one track for each device (all of them, or those chosen)."""
        return a_file("gpx", t0, t1, uid, who)

    @ctx.router.get("/api/tak-replay/export.kml")
    def export_kml(t0: float = Query(..., alias="from"), t1: float = Query(..., alias="to"), uid: List[str] = Query(default=[]), who=operator):
        """A KML file of a time span: the trails, and the events as placemarks."""
        return a_file("kml", t0, t1, uid, who)

    @ctx.router.post("/api/tak-replay/erase")
    def erase(body: dict = Body(...), who=admin):
        """Erase a time span ({from, to}) or everything ({all: true}). Written to the audit log."""
        if body.get("all") is True:
            out = rec.erase()
            ctx.audit("TAK record erased: everything (points: %d, events: %d)" % (out["points"], out["events"]), who.get("name"))
        else:
            try:
                t0, t1 = span(float(body.get("from")), float(body.get("to")))
            except (TypeError, ValueError):
                raise HTTPException(400, "Give the time span to erase as from and to, or all: true for everything.")
            out = rec.erase(t0, t1)
            ctx.audit("TAK record erased: %s to %s (points: %d, events: %d)" % (export.stamp(t0), export.stamp(t1), out["points"], out["events"]), who.get("name"))
        told()
        return {"erased": out, "view": rec.view()}
