"""Handheld radios: CHIRP channel lists, edited on the page and written into analog handhelds through CHIRP.
Uses only ctx (interface version 2): its own folder, serial ports (devices:serial) for programming cables, and the
internet only through ctx.fetch, for CHIRP driver updates from the MeshFu project's releases."""
import base64, os, re

from fastapi import Body, HTTPException, Response
from fastapi.responses import FileResponse

from .handhelds import Handhelds, HandheldError


def setup(ctx):
    viewer, operator, admin = ctx.need("viewer"), ctx.need("operator"), ctx.need("admin")
    hh_ = Handhelds(ctx.data_dir, lambda url, max_bytes: ctx.fetch(url, timeout=120, max_bytes=max_bytes)[2])
    # for other plugins (Teams and incidents makes its ICS-205 radio plan from a list): the lists, and one list's channels
    ctx.offer("lists", lambda: [{"id": x["id"], "name": x["name"]} for x in hh_.lists()])
    ctx.offer("list", lambda list_id: hh_.get(list_id))

    def hh(fn, *a, **k):
        try:
            return fn(*a, **k)
        except HandheldError as e:
            raise HTTPException(400, str(e))

    @ctx.router.get("/api/handhelds")
    def view(who=viewer):
        return {"available": hh_.available(), "lists": hh(hh_.lists), "backups": hh_.backups() if who["role"] == "admin" else [],
                "job": hh_.status(), "drivers": hh_.drivers() if who["role"] == "admin" else None}

    @ctx.router.post("/api/handhelds/drivers/check")
    def drivers_check(who=admin):
        return hh(hh_.check_update)

    @ctx.router.post("/api/handhelds/drivers/update")
    def drivers_update(who=admin):
        ctx.audit("handheld radio drivers update", who["name"])
        return hh(hh_.update_drivers)

    @ctx.router.post("/api/handhelds/drivers/undo")
    def drivers_undo(who=admin):
        ctx.audit("handheld radio drivers put back", who["name"])
        return hh(hh_.undo_drivers)

    @ctx.router.get("/api/handhelds/models")
    def models(who=operator):
        return {"models": hh(hh_.models)}

    @ctx.router.get("/api/handhelds/library")
    def library(who=viewer):
        return {"blocks": hh(hh_.library)}

    @ctx.router.post("/api/handhelds/library")
    def library_add(body: dict = Body(...), who=operator):
        ctx.audit("handheld library block added: %s" % body.get("name"), who["name"])
        return {"blocks": hh(hh_.add_block, str(body.get("list") or ""), body.get("name"), body.get("note"), who["name"])}

    @ctx.router.delete("/api/handhelds/library/{bid}")
    def library_remove(bid: str, who=operator):
        ctx.audit("handheld library block removed: " + bid, who["name"])
        return {"blocks": hh(hh_.remove_block, bid)}

    @ctx.router.get("/api/handhelds/job")
    def job(who=viewer):
        return hh_.status()

    @ctx.router.get("/api/handhelds/lists/{lid}.csv")
    def list_csv(lid: str, who=viewer):
        name, text = hh(hh_.export_csv, lid)
        safe = re.sub(r"[^A-Za-z0-9 ._-]", "", name).strip() or "channels"
        return Response(text, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="%s.csv"' % safe})

    @ctx.router.get("/api/handhelds/lists/{lid}")
    def one(lid: str, who=viewer):
        return hh(hh_.get, lid)

    @ctx.router.post("/api/handhelds/lists")
    def new(body: dict = Body(...), who=viewer):
        if body.get("csv") is not None:
            out = hh(hh_.import_csv, body.get("name"), str(body["csv"])[:2000000], who["name"])
        else:
            out = hh(hh_.save, None, body.get("name"), body.get("rows") or [], who["name"])
        ctx.audit("handheld list saved: " + out["name"], who["name"])
        return out

    @ctx.router.put("/api/handhelds/lists/{lid}")
    def put(lid: str, body: dict = Body(...), who=viewer):
        hh(hh_.may_change, lid, who)
        out = hh(hh_.save, lid, body.get("name"), body.get("rows") or [], who["name"])
        ctx.audit("handheld list saved: " + out["name"], who["name"])
        return out

    @ctx.router.delete("/api/handhelds/lists/{lid}")
    def delete(lid: str, who=viewer):
        hh(hh_.may_change, lid, who)
        ctx.audit("handheld list deleted: " + lid, who["name"])
        return {"lists": hh(hh_.delete, lid)}

    @ctx.router.post("/api/handhelds/order")
    def order(body: dict = Body(...), who=operator):
        return {"lists": hh(hh_.reorder, [str(x) for x in (body.get("ids") or [])][:500])}

    def port_ok(port):
        if port and port not in {p["device"] for p in ctx.serial_ports()}:
            raise HTTPException(400, "That is not a serial port on this server.")
        return port

    @ctx.router.post("/api/handhelds/read")
    def read(body: dict = Body(...), who=admin):
        ctx.audit("handheld radio read: %s" % body.get("model"), who["name"])
        return hh(hh_.read, str(body.get("model") or ""), port_ok(str(body.get("port") or "")), body.get("name"), who["name"])

    @ctx.router.post("/api/handhelds/write")
    def write(body: dict = Body(...), who=admin):
        ctx.audit("handheld radio written: %s to %s" % (body.get("list"), body.get("model")), who["name"])
        return hh(hh_.write, str(body.get("list") or ""), str(body.get("model") or ""), port_ok(str(body.get("port") or "")), who["name"])

    @ctx.router.post("/api/handhelds/restore")
    def restore(body: dict = Body(...), who=admin):
        ctx.audit("handheld radio restored: %s" % body.get("backup"), who["name"])
        return hh(hh_.restore, str(body.get("backup") or ""), port_ok(str(body.get("port") or "")))

    @ctx.router.get("/api/handhelds/backups/{name}")
    def backup(name: str, who=admin):
        return FileResponse(hh(hh_.backup_path, name), media_type="application/octet-stream", filename=name)

    @ctx.router.post("/api/handhelds/open-image")
    def open_image(body: dict = Body(...), who=operator):
        """Open a radio image (.img, as CHIRP saves it) into a new list: {name, data (base64)}."""
        try:
            data = base64.b64decode(body.get("data") or "", validate=True)
        except ValueError:
            raise HTTPException(400, "The file did not arrive whole.")
        ctx.audit("handheld radio image opened: %s" % body.get("name"), who["name"])
        return hh(hh_.open_image, body.get("name"), data, who["name"])

    @ctx.router.post("/api/handhelds/save-image")
    def save_image(body: dict = Body(...), who=operator):
        """Write a list into a copy of a saved radio image (CHIRP's Save): {list, backup}. Fetch the result from
        /api/handhelds/images/<file> when the job is done."""
        return hh(hh_.save_image, str(body.get("list") or ""), str(body.get("backup") or ""), who["name"])

    @ctx.router.get("/api/handhelds/images/{name}")
    def image(name: str, who=operator):
        if not re.fullmatch(r"\.save-[0-9a-f]{8}\.img", name):
            raise HTTPException(404, "Image not found.")
        path = os.path.join(hh_._p("backups"), name)
        if not os.path.isfile(path):
            raise HTTPException(404, "Image not found.")
        return FileResponse(path, media_type="application/octet-stream", filename="radio.img")
