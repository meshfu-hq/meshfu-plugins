"""Games: tic-tac-toe, checkers and chess over direct messages. Uses only ctx (interface version 2)."""
import asyncio

from fastapi import Body, HTTPException

from .games import Db, GameError, Games

KINDS = ("tictactoe", "checkers", "chess")


def setup(ctx):
    viewer, operator = ctx.need("viewer"), ctx.need("operator")

    def offered():
        o = ctx.options() or {}
        kinds = o.get("kinds") or o.get("replaced") or list(KINDS)
        return [k for k in kinds if k in KINDS]

    async def send(radio, text, peer):
        await ctx.send(radio, text, peer=peer)

    games = Games(Db(ctx.db()), send, lambda kind: ctx.emit("changed", {"kind": kind}), lambda kind: kind in offered())
    ctx.on("message", lambda radio, m: games._on_event(radio, "message", m))

    async def job(kind, fn):
        if kind not in offered():
            raise HTTPException(404, "Unknown game.")
        try:
            out = fn()
            return await out if asyncio.iscoroutine(out) else out
        except GameError as e:
            raise HTTPException(400, str(e))
        except HTTPException:
            raise
        except Exception as e:                      # a radio that is not connected, a refused send
            if type(e).__name__ in ("PermissionDenied", "RateLimited"):
                raise
            raise HTTPException(400, str(e))

    @ctx.router.get("/api/games")
    def kinds(who=viewer):
        """The games this server offers."""
        return {"kinds": offered()}

    @ctx.router.get("/api/games/{kind}")
    async def listing(kind: str, who=viewer):
        return await job(kind, lambda: games.list(kind))

    @ctx.router.post("/api/games/{kind}")
    async def invite(kind: str, body: dict = Body(...), who=operator):
        if str(body.get("radio") or "") not in {r["id"] for r in ctx.radios()}:
            raise HTTPException(404, "Radio not found.")
        return await job(kind, lambda: games.invite(kind, body["radio"], body.get("peer"), who["name"]))

    @ctx.router.post("/api/games/{kind}/{game_id}/{action}")
    async def act(kind: str, game_id: int, action: str, body: dict = Body(default={}), who=operator):
        jobs = {"accept": lambda: games.answer(game_id, kind, True, body.get("side"), body.get("first")), "decline": lambda: games.answer(game_id, kind, False),
                "move": lambda: games.move(game_id, kind, body.get("move")), "leave": lambda: games.leave(game_id, kind), "again": lambda: games.again(game_id, kind),
                "sync": lambda: games.sync(game_id, kind), "remove": lambda: games.remove(game_id, kind)}
        if action not in jobs:
            raise HTTPException(404, "Unknown action.")
        out = await job(kind, jobs[action])
        return out if out is not None else {"ok": True}
