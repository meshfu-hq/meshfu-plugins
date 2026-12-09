"""Network stress test: route requests or test messages, round after round. Uses only ctx (interface version 2)."""
from fastapi import Body, HTTPException

from .stress import Stress, StressError


def setup(ctx):
    viewer, operator = ctx.need("viewer"), ctx.need("operator")
    stress = Stress(ctx)

    @ctx.router.get("/api/stress")
    def view(who=viewer):
        return stress.view()

    @ctx.router.post("/api/stress")
    async def start(body: dict = Body(...), who=operator):
        try:
            return stress.start(body, who["name"])
        except StressError as e:
            raise HTTPException(400, str(e))

    @ctx.router.delete("/api/stress")
    def stop(who=operator):
        return stress.stop()
