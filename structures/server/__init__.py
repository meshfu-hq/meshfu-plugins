"""The USGS structures plugin: the National Structures Dataset on the map, for the states downloaded here (offline
once downloaded). Uses only ctx."""
import asyncio, os, tempfile

from fastapi import Body, HTTPException, Request

from .nsd import GROUPS, CREDIT, Structures, NSDError


def setup(ctx):
    viewer, admin = ctx.need("viewer"), ctx.need("admin")
    st = Structures(ctx)
    ctx.structures = st                               # for tests

    for grp, (name, color) in GROUPS.items():
        ctx.overlay(grp, name, "live", shapes=lambda view, g=grp: st.points(g, view), color=color, attribution=CREDIT)
    ctx.overlay("outlines", "Building outlines (zoom in close)", "live", shapes=lambda view: st.outlines(view), color="#8c8c8c", attribution=CREDIT, minzoom=14)

    @ctx.router.get("/api/structures")
    def status(who=viewer):
        """The states downloaded here and the one being downloaded."""
        return {"states": st.states(), "job": st.job, "dark": ctx.dark()}

    @ctx.router.get("/api/structures/offered")
    async def offered(who=admin):
        """The states USGS offers, with their download sizes (asks The National Map)."""
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so USGS isn't asked.")
        try:
            return {"offered": await asyncio.to_thread(st.offered)}
        except Exception as e:
            raise HTTPException(502, "The National Map couldn't be reached (%s)." % (str(e)[:120] or e.__class__.__name__))

    @ctx.router.post("/api/structures/get")
    async def get(body: dict = Body(...), who=admin):
        """Download a state from USGS in the background: {"state", "outlines": bool}."""
        state = str(body.get("state") or "")
        if st.job and st.job.get("step") in ("downloading", "unpacking", "reading"):
            raise HTTPException(409, "%s is still being downloaded." % st.job["state"])
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so nothing is downloaded.")
        st.job = {"state": state, "step": "downloading", "done": 0, "total": 0, "error": ""}

        def run():
            try:
                st.get(state, bool(body.get("outlines")))
                ctx.audit("structures downloaded: %s%s" % (state, " with building outlines" if body.get("outlines") else ""), who["name"])
            except Exception:
                pass
        asyncio.get_running_loop().run_in_executor(None, run)
        return {"job": st.job}

    @ctx.router.put("/api/structures/file")
    async def from_file(request: Request, state: str, outlines: bool = False, who=admin):
        """A state's file fetched elsewhere (the USGS GeoPackage zip, or the .gpkg), sent as the request body."""
        if not state.strip() or len(state) > 60:
            raise HTTPException(400, "Name the state.")
        fd, path = tempfile.mkstemp(prefix="upload-", dir=ctx.data_dir)
        try:
            with os.fdopen(fd, "wb") as fh:
                async for chunk in request.stream():
                    fh.write(chunk)
            try:
                out = await asyncio.to_thread(st.take, state.strip(), path, outlines)
            except (NSDError, OSError, ValueError) as e:
                raise HTTPException(400, str(e))
            except Exception as e:
                raise HTTPException(400, "That file couldn't be read (%s)." % (str(e)[:120] or e.__class__.__name__))
            ctx.audit("structures added from file: " + state, who["name"])
            return out
        finally:
            if os.path.exists(path):
                os.remove(path)

    @ctx.router.delete("/api/structures/{state}")
    def remove(state: str, who=admin):
        st.remove(state)
        return {"states": st.states()}
