"""The Contour lines plugin: Contournado's contour lines on the map, for the datasets kept on this server (one for each administrative division) (offline once
downloaded), with heights on the lines in feet or meters as each device chooses. Uses only ctx."""
import asyncio, os, tempfile

from fastapi import Body, HTTPException, Request

from .store import CREDIT, STEPS_FT, STEPS_M, ContourError, Contours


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
        """The states kept here, the download under way and the settings."""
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
            raise HTTPException(409, "MeshFu is dark, so Contournado isn't asked.")
        try:
            return {"offered": await asyncio.to_thread(co.offered, fresh)}
        except Exception as e:
            raise HTTPException(502, str(e)[:200] if isinstance(e, ContourError) else "Contournado couldn't be reached (%s)." % (str(e)[:120] or e.__class__.__name__))

    @ctx.router.post("/api/contours/get")
    async def get(body: dict = Body(...), who=admin):
        """Download a dataset's contour lines in the background: {"code": "us-vt"}."""
        code = str(body.get("code") or "").lower()
        if co.job and co.job.get("step") in ("downloading", "checking"):
            raise HTTPException(409, "%s is still being downloaded." % co.job["code"])
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so nothing is downloaded.")
        co.job = {"code": code, "step": "downloading", "done": 0, "total": 0, "error": ""}

        def run():
            try:
                co.get(code)
                ctx.audit("contour lines downloaded: " + code, who["name"])
            except Exception:
                pass
        asyncio.get_running_loop().run_in_executor(None, run)
        return {"job": co.job}

    @ctx.router.put("/api/contours/file")
    async def from_file(request: Request, code: str, name: str = "", who=admin):
        """A dataset's contour file fetched elsewhere (<code>-contours.pmtiles from Contournado), as the request body."""
        fd, path = tempfile.mkstemp(prefix="upload-", dir=ctx.data_dir)
        try:
            with os.fdopen(fd, "wb") as fh:
                async for chunk in request.stream():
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
