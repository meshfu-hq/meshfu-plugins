"""Translation: chat messages translated on this server, with no internet. Uses only ctx (interface version 2).
Language models (Argos Translate) live in the plugin's own folder; an administrator fetches them from the page
(internet:fetch to the Argos index and model hosts, an optional permission) or brings them in a data pack."""
import asyncio, os, threading

from fastapi import Body, HTTPException

from .translate import OFFERED, Translate, TranslateError

HOSTS = ("raw.githubusercontent.com", "argos-net.com")


def setup(ctx):
    viewer, admin = ctx.need("viewer"), ctx.need("admin")
    tr = Translate(ctx.data_dir)
    job = {"state": "", "step": "", "done": 0, "total": 0, "error": "", "got": []}
    starting = threading.Lock()                     # one download at a time, even when the button is pressed twice

    def add_model(path):                             # a model from a translation data pack (MeshFu's data packs)
        a, b = tr.add_file(path)
        return {"from": a, "to": b}
    ctx.offer("add_model", add_model)

    def can_fetch():
        """Whether this plugin may reach the index and the model files (internet:fetch, allowed in the Plugin manager)."""
        def covers(g, host):
            if g in ("internet:fetch", "internet:fetch@all"):
                return True
            return g.startswith("internet:fetch@") and host in g.split("@", 1)[1].split("?")[0].split(",")
        have = ctx.granted()
        return all(any(covers(g, h) for g in have) for h in HOSTS)

    @ctx.router.get("/api/translate")
    def status(who=viewer):
        """The engine, the installed language models and the languages they cover; for fetching more: the languages
        offered, whether this plugin may reach their hosts, and the download under way."""
        return dict(tr.status(), offered=OFFERED, can_fetch=can_fetch(), dark=ctx.dark(), job=job)

    @ctx.router.post("/api/translate/fetch")
    def fetch(body: dict = Body(...), who=admin):
        """Fetch the models to and from English for {langs: [code, ...]}, in the background."""
        langs = [str(x) for x in body.get("langs") or [] if str(x) in OFFERED][:12]
        if not langs:
            raise HTTPException(400, "Choose at least one language.")
        if ctx.dark():
            raise HTTPException(409, "MeshFu is dark, so nothing is downloaded.")
        if not can_fetch():
            raise HTTPException(409, "Allow Translation to reach the internet first (Plugin manager, Translation, Permissions…).")
        with starting:
            if job["state"] == "working":
                raise HTTPException(409, "Languages are still being fetched.")
            job.update(state="working", step="Starting", done=0, total=0, error="", got=[])

        def get(url, path, step):
            # MeshFu saves a download into the plugin's own folder under a plain name; it is moved where it is wanted
            job.update(step=step, done=0, total=0)
            name = os.path.basename(path)
            ctx.download(url, name, max_bytes=400 * 1024 ** 2, progress=lambda d, t=None: job.update(done=d, total=t or 0), timeout=120)
            if os.path.abspath(os.path.join(ctx.data_dir, name)) != os.path.abspath(path):
                os.replace(os.path.join(ctx.data_dir, name), path)

        def run():
            try:
                got = tr.fetch(langs, say=lambda _t: None, get=get)
                job.update(state="done", step="", got=["%s_%s" % p for p in got])
                ctx.audit("translation languages fetched: " + ", ".join(langs), who["name"])
            except Exception as e:                   # a refusal, a lost connection, a damaged file: said, and nothing half-installed stays
                job.update(state="failed", error=str(e)[:200] or e.__class__.__name__)
        threading.Thread(target=run, daemon=True).start()
        return job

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
