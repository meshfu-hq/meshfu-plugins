"""The Contour lines plugin: Contournado's contour lines on the map, for the datasets kept on this server (one for each administrative division) (offline once
fetched), with heights on the lines in feet or meters as each device chooses. Uses only ctx."""
import asyncio, os, shutil, tempfile

from fastapi import Body, HTTPException, Request

from .store import CODE, CREDIT, STEPS_FT, STEPS_M, ContourError, Contours

MAX_UPLOAD = 8 << 30               # 8 GB: a generous ceiling for one dataset
KEEP_FREE = 1 << 30                # an upload stops before the disk has less than 1 GB free (MeshFu's database writes there too)


def setup(ctx):
    viewer, admin = ctx.need("viewer"), ctx.need("admin")
    co = Contours(ctx)
    ctx.contours = co                                 # for tests

    def offer():
        s = co.settings()
        ctx.overlay("lines", "Contour lines", "tiles", tile=co.tile, attribution=CREDIT, minzoom=9, maxzoom=14, color="#a0826a", opacity=0.5,
                    vector_layers=["contours"], contour_step={"ft": s["step_ft"], "m": s["step_m"]})
    offer()

    # for other plugins (Plan and print's map sheets): the lines in a box, and what is kept here
    ctx.offer("lines", lambda south, west, north, east, zoom: co.lines(south, west, north, east, zoom))
    ctx.offer("about", lambda: {"states": [{"code": s["code"], "name": s["name"], "bounds": s["bounds"]} for s in co.states()],
                                "step": {"ft": co.settings()["step_ft"], "m": co.settings()["step_m"]}, "credit": CREDIT})

    def status():
        return {"states": co.states(), "job": co.job, "dark": ctx.dark(), "settings": co.settings(), "steps": {"ft": STEPS_FT, "m": STEPS_M}}

    @ctx.router.get("/api/contours")
    def show(who=viewer):
        """The states kept here, the fetch under way and the settings."""
        return status()

    @ctx.router.post("/api/contours/settings")
    def settings(body: dict = Body(...), who=admin):
        """{"step_ft", "step_m"}: the height between two numbers on the lines."""
        try:
            co.set_settings(body)
        except ContourError as e:
            raise HTTPException(400, str(e))
        offer()                                       # the map layer carries the new spacing; pages list it again
        return status()

    @ctx.router.get("/api/contours/offered")
    async def offered(fresh: bool = False, who=admin):
        """The states Contournado offers, with their sizes. The list is kept for a quarter of an hour; ?fresh=1 asks again."""
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so Contournado is not contacted.")
        try:
            return {"offered": await asyncio.to_thread(co.offered, fresh)}
        except Exception as e:
            raise HTTPException(502, str(e)[:200] if isinstance(e, ContourError) else "Contournado couldn't be reached (%s)." % (str(e)[:120] or e.__class__.__name__))

    @ctx.router.post("/api/contours/get")
    async def get(body: dict = Body(...), who=admin):
        """Fetch a dataset's contour lines in the background: {"code": "us-vt"}."""
        code = str(body.get("code") or "").lower()
        if co.job and co.job.get("step") in ("downloading", "checking"):
            raise HTTPException(409, "%s is still being fetched." % co.job["code"])
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so nothing is fetched.")
        co.job = {"code": code, "step": "downloading", "done": 0, "total": 0, "error": ""}

        def run():
            try:
                co.get(code)
                ctx.audit("contour lines fetched: " + code, who["name"])
            except Exception as e:                    # never left at "downloading": the page polls until the step changes
                if co.job and co.job.get("step") not in ("done", "failed"):
                    co.job.update(step="failed", error=str(e)[:160] or e.__class__.__name__)
        asyncio.get_running_loop().run_in_executor(None, run)
        return {"job": co.job}

    @ctx.router.put("/api/contours/file")
    async def from_file(request: Request, code: str, name: str = "", who=admin):
        """A dataset's contour file fetched elsewhere (<code>-contours.pmtiles from Contournado), as the request body."""
        if not CODE.match(code.strip().lower()):                 # before a byte is stored: a wrong code is not found out after gigabytes
            raise HTTPException(400, "Name the dataset by its code, for example us-vt.")
        try:
            said = int(request.headers.get("content-length") or 0)
        except ValueError:
            said = 0
        if said > MAX_UPLOAD:
            raise HTTPException(413, "That file is too large for a contour dataset.")
        if said and shutil.disk_usage(ctx.data_dir).free - said < KEEP_FREE:
            raise HTTPException(507, "There is not enough free disk space on this server for that file.")
        fd, path = tempfile.mkstemp(prefix="upload-", dir=ctx.data_dir)
        try:
            with os.fdopen(fd, "wb") as fh:
                got = 0
                async for chunk in request.stream():
                    got += len(chunk)
                    if got > MAX_UPLOAD:
                        raise HTTPException(413, "That file is too large for a contour dataset.")
                    if got % (64 << 20) < len(chunk) and shutil.disk_usage(ctx.data_dir).free < KEEP_FREE:     # looked at about every 64 MB
                        raise HTTPException(507, "There is not enough free disk space on this server for that file.")
                    fh.write(chunk)
            try:
                out = await asyncio.to_thread(co.take, code, path, {"code": code.strip().lower(), "name": name.strip()[:60]})
            except (ContourError, OSError, ValueError) as e:
                raise HTTPException(400, str(e))
            ctx.audit("contour lines added from file: " + code, who["name"])
            return out
        finally:
            if os.path.exists(path):
                os.remove(path)

    @ctx.router.delete("/api/contours/{code}")
    def remove(code: str, who=admin):
        try:
            co.remove(code)
        except ContourError as e:
            raise HTTPException(404, str(e))
        return status()
