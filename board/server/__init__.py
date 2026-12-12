"""The Bulletin board plugin: notices that stay, for people on the page and for nodes on the mesh.

Boards are named lists of short posts (general, weather, roads...). People signed in to MeshFu read and post on the
page. A node on the mesh does the same with direct messages to a radio that an administrator opted in:

    BB                      what this is, and the commands
    BB LIST                 the boards, with how many posts each holds
    BB READ board           the newest posts on a board (three, newest first)
    BB POST board words     put a post on a board

Nothing is sent on a radio that is not opted in. Answers go out through MeshFu's limits for plugins, at most three
for one command, and one command per node every ten seconds. Posts expire after a set number of days. Uses only
ctx (interface version 2); the posts are in the plugin's own database (taken over from MeshFu's once). Offers the
Public page plugin its boards and posts (services board.boards and board.posts).
"""
import asyncio, json, re, threading, time

from fastapi import Body, HTTPException

DEFAULTS = {"radios": {}, "keep_days": 30, "boards": ["general"]}
BOARD = re.compile(r"^[a-z0-9][a-z0-9-]{0,19}$")
MAX_TEXT, GAP_S, READ_N = 180, 10, 3


class BoardError(Exception):
    pass


class Board:
    def __init__(self, ctx):
        self.ctx = ctx
        self._last = {}                             # (radio, node) -> when it last gave a command
        self._loop = None
        self._lock = threading.RLock()
        db = self.db = ctx.db()
        db.execute("CREATE TABLE IF NOT EXISTS bulletins (id INTEGER PRIMARY KEY AUTOINCREMENT, board TEXT NOT NULL, text TEXT NOT NULL, who TEXT, via TEXT, radio_id TEXT, node_id TEXT, t REAL)")
        db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
        if not db.execute("SELECT 1 FROM kv WHERE key='conf'").fetchone():
            try:
                old = db.execute("SELECT value FROM adopted WHERE name='board'").fetchone()
            except Exception:
                old = None
            if old:
                db.execute("INSERT INTO kv (key, value) VALUES ('conf', ?)", (old[0],))
        ctx.on("message", lambda radio, data: self._on_event(radio, "message", data))

    def _do(self, sql, args=()):
        """One statement at a time, read to its end. The database is used from several threads at once (each request
        from the page, and the mesh), and two statements at once on its one connection fail (seen: three browsers
        opening the board in the same moment, and one got an error)."""
        with self._lock:
            cur = self.db.execute(sql, args)
            return cur.fetchall() if cur.description else []

    def _all(self, sql, args=()):
        return [dict(r) for r in self._do(sql, args)]

    # ---- settings
    def conf(self):
        row = (self._do("SELECT value FROM kv WHERE key='conf'") or [None])[0]
        return dict(DEFAULTS, **(json.loads(row[0]) if row else {}))

    def set_conf(self, body):
        c = self.conf()
        if isinstance(body.get("radios"), dict):
            c["radios"] = {str(k): True for k, v in body["radios"].items() if v}
        if "keep_days" in body:
            try:
                c["keep_days"] = max(1, min(365, int(body["keep_days"])))
            except (TypeError, ValueError):
                raise BoardError("Days to keep a post: a number from 1 to 365.")
        if isinstance(body.get("boards"), list):
            names = []
            for b in body["boards"]:
                names.append(self._board(b))
            c["boards"] = sorted(set(names)) or ["general"]
        self._do("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))
        return c

    @staticmethod
    def _board(name):
        name = str(name or "").strip().lower().replace(" ", "-")
        if not BOARD.match(name):
            raise BoardError("A board name is up to 20 letters, digits and dashes.")
        return name

    # ---- posts
    def _clean(self):
        self._do("DELETE FROM bulletins WHERE t<?", (time.time() - self.conf()["keep_days"] * 86400,))

    def boards(self):
        self._clean()
        counts = {r["board"]: r for r in self._all("SELECT board, COUNT(*) AS n, MAX(t) AS t FROM bulletins GROUP BY board")}
        names = sorted(set(self.conf()["boards"]) | set(counts))
        return [{"board": b, "posts": (counts.get(b) or {"n": 0})["n"], "newest": (counts.get(b) or {"t": None})["t"]} for b in names]

    def posts(self, board, limit=100):
        return self._all("SELECT * FROM bulletins WHERE board=? ORDER BY t DESC LIMIT ?", (self._board(board), max(1, min(500, int(limit)))))

    def post(self, board, text, who, via="page", radio_id=None, node_id=None):
        board, text = self._board(board), " ".join(str(text or "").split())[:MAX_TEXT]
        if not text:
            raise BoardError("Enter a message to post.")
        if via != "page" and board not in self.conf()["boards"]:
            raise BoardError("There is no board named %s." % board)       # only people on the page start new boards
        now = time.time()
        self._do("INSERT INTO bulletins (board, text, who, via, radio_id, node_id, t) VALUES (?,?,?,?,?,?,?)", (board, text, str(who)[:60], via, radio_id, node_id, now))
        self.ctx.emit("changed", {"board": board})
        return self.posts(board, 1)[0]

    def remove(self, post_id):
        self._do("DELETE FROM bulletins WHERE id=?", (int(post_id),))
        self.ctx.emit("changed", None)

    # ---- the mesh side
    def answer(self, radio_id, node_id, name, text):
        """What to say back to one command: a list of at most three short messages, or None when it is not a command."""
        words = str(text or "").strip().split()
        if not words or words[0].upper() != "BB":
            return None
        cmd = words[1].upper() if len(words) > 1 else "HELP"
        try:
            if cmd == "LIST":
                rows = self.boards()
                return ["Boards: " + ", ".join("%s (%d)" % (b["board"], b["posts"]) for b in rows)[:190]]
            if cmd == "READ":
                if len(words) < 3:
                    return ["Usage: BB READ board. Boards: " + ", ".join(b["board"] for b in self.boards())[:160]]
                got = self.posts(words[2], READ_N)
                if not got:
                    return ["Nothing on %s yet." % self._board(words[2])]
                return [("%s %s: %s" % (time.strftime("%m-%d %H:%M", time.localtime(p["t"])), p["who"][:16], p["text"]))[:200] for p in got]
            if cmd == "POST":
                if len(words) < 4:
                    return ["Usage: BB POST board your words"]
                self.post(words[2], " ".join(words[3:]), name, via="mesh", radio_id=radio_id, node_id=node_id)
                return ["Posted to %s." % self._board(words[2])]
        except BoardError as e:
            return [str(e)[:190]]
        return ["Bulletin board. BB LIST | BB READ board | BB POST board words"]

    def _on_event(self, radio_id, kind, data):
        if kind != "message" or not data or data.get("direction") != "rx" or data.get("peer") is None or self.ctx.dark():
            return
        if not self.conf()["radios"].get(radio_id) or not str(data.get("text") or "").strip().upper().startswith("BB"):
            return
        node, now = data.get("from_id") or data.get("peer"), time.time()
        if now - self._last.get((radio_id, node), 0) < GAP_S:
            return
        self._last[(radio_id, node)] = now
        if len(self._last) > 5000:
            self._last.clear()
        out = self.answer(radio_id, node, data.get("from_name") or node, data.get("text"))
        # a reply is never itself a command, so two boards (or a board and an echo bot) cannot keep answering each other
        out = [line if not line.split() or line.split()[0].upper() != "BB" else "> " + line for line in out or []]
        if out and self._loop:
            asyncio.run_coroutine_threadsafe(self._say(radio_id, data.get("peer"), out[:READ_N]), self._loop)

    async def _say(self, radio_id, peer, lines):
        for i, line in enumerate(lines):
            try:
                await self.ctx.send(radio_id, line, peer=peer)
            except Exception:
                return                              # dark, over the limit or not connected: say no more
            if i + 1 < len(lines):
                await asyncio.sleep(4)


def setup(ctx):
    viewer, operator, admin = ctx.need("viewer"), ctx.need("operator"), ctx.need("admin")
    b = Board(ctx)
    ctx.board = b                                    # for tests

    def started():
        b._loop = asyncio.get_running_loop()
    ctx.on_start(started)
    ctx.offer("boards", lambda: b.boards())
    ctx.offer("posts", lambda board, limit=100: b.posts(board, limit))

    def bb(fn):
        try:
            return fn()
        except BoardError as e:
            raise HTTPException(400, str(e))

    @ctx.router.get("/api/board")
    def view(who=viewer):
        """The boards (with how many posts each holds) and the settings."""
        return {"boards": b.boards(), "conf": b.conf()}

    @ctx.router.put("/api/board")
    def change(body: dict = Body(...), who=admin):
        """Change the settings: radios opted in ({radio: true}), days to keep a post, board names."""
        return {"conf": bb(lambda: b.set_conf(body)), "boards": b.boards()}

    @ctx.router.get("/api/board/{name}")
    def posts(name: str, who=viewer):
        """The newest posts on a board."""
        return bb(lambda: b.posts(name))

    @ctx.router.post("/api/board/{name}")
    def post(name: str, body: dict = Body(...), who=operator):
        """Post a notice: {text}."""
        return bb(lambda: b.post(name, body.get("text"), who["name"]))

    @ctx.router.delete("/api/board/posts/{post_id}")
    def remove(post_id: int, who=operator):
        """Delete a post."""
        b.remove(post_id)
        return {"ok": True}
