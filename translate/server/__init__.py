"""Translation: chat messages translated on this server, with no internet. Uses only ctx (interface version 2).
Language models (Argos Translate) live in the plugin's own folder."""
import asyncio

from fastapi import Body, HTTPException

from .translate import Translate, TranslateError


def setup(ctx):
    viewer = ctx.need("viewer")
    tr = Translate(ctx.data_dir)

    def add_model(path):                             # a model from a translation data pack (MeshFu's data packs)
        a, b = tr.add_file(path)
        return {"from": a, "to": b}
    ctx.offer("add_model", add_model)

    @ctx.router.get("/api/translate")
    def status(who=viewer):
        """The engine, the installed language models and the languages they cover."""
        return tr.status()

    @ctx.router.post("/api/translate")
    async def translate(body: dict = Body(...), who=viewer):
        """Translate a text into a language: {text, to, from?}."""
        to = str(body.get("to") or "en")[:3].lower()
        try:
            return await asyncio.to_thread(tr.translate, body.get("text"), to, body.get("from") or None)
        except TranslateError as e:
            raise HTTPException(400, str(e))
        except ImportError:
            raise HTTPException(503, "The translation engine is not installed on this server.")
