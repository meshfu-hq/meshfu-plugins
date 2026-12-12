"""The Public page plugin: a read-only page for people who have no account, to link to or to put inside another site.

Off by default, and when switched on it shows nothing until an administrator chooses what:
  nodes     none, our own and team nodes, or every node, of the radios chosen, heard in the last hours chosen
  places    how closely a position is given: exact, or rounded to about 100 m, 1 km or 10 km (1 km unless changed)
  names     with or without node names
  boards    which bulletin boards are shown

Never shown, whatever is chosen: messages, channels, the home base, notes, people, signal details, telemetry.

The page lives at /public/<link>/ where the link is a long random word: whoever has the address can read the page,
and making a new link ends the old one. It is one small file with no outside parts; the map behind the nodes is
the server's own map, handed out only through this link and only when that is switched on.

Uses only ctx (interface version 2): nodes and positions as granted (positions are rounded further on top), the
boards through the Bulletin board plugin's services, the map through maps:use. Its pages answer people who are not
signed in, which is why it asks for web:public.
"""
import html, json, secrets, threading, time

from fastapi import Body, HTTPException, Request, Response
from fastapi.responses import JSONResponse

DEFAULTS = {"token": "", "title": "Mesh status", "nodes": "none", "radios": [], "hours": 24, "precision": 2, "names": True, "boards": [], "map": True, "note": ""}
PRECISION = {5: "exact", 3: "about 100 m", 2: "about 1 km", 1: "about 10 km"}
MAX_NODES, MAX_POSTS, CACHE_S = 500, 20, 15
ZOOMS, TILES_PER_MIN, MAX_VISITORS = (1, 17), 300, 5000      # the zooms the page itself offers; map tiles one address may ask for a minute


class Public:
    def __init__(self, ctx):
        self.ctx = ctx
        self._made, self._data, self._mine, self._visits = 0, None, set(), {}
        # one connection, used by the page's routes in several threads at once: one statement (or read-then-write) at a time,
        # or a read can come back empty or broken and the settings and the link would be replaced by the defaults
        self._lock = threading.RLock()
        db = self.db = ctx.db()
        with self._lock:
            db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
            if not db.execute("SELECT 1 FROM kv WHERE key='conf'").fetchone():
                try:
                    old = db.execute("SELECT value FROM adopted WHERE name='public'").fetchone()
                except Exception:
                    old = None
                if old:
                    db.execute("INSERT INTO kv (key, value) VALUES ('conf', ?)", (old[0],))
            c = self._read()
            if not c["token"]:                       # the link is made once, here, never on a read
                c["token"] = secrets.token_urlsafe(18)
                self._save(c)
            row = db.execute("SELECT value FROM kv WHERE key='mine'").fetchone()
            self._mine = set(json.loads(row[0])) if row else set()

    def _save(self, c):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))

    def _read(self):
        with self._lock:
            row = self.db.execute("SELECT value FROM kv WHERE key='conf'").fetchone()
        return dict(DEFAULTS, **(json.loads(row[0]) if row else {}))

    def conf(self):
        """The settings as saved. Never writes: a read that fails is an error, not 'no settings'."""
        return self._read()

    def _radios(self):
        try:
            return self.ctx.radios()
        except Exception:
            return []

    def set_conf(self, body):
        with self._lock:                             # read, change and save as one step
            return self._set_conf(body)

    def _set_conf(self, body):
        c = self.conf()
        if "title" in body:
            c["title"] = str(body["title"] or "").strip()[:80] or DEFAULTS["title"]
        if "note" in body:
            c["note"] = str(body["note"] or "").strip()[:300]
        if body.get("nodes") in ("none", "ours", "all"):
            c["nodes"] = body["nodes"]
        if isinstance(body.get("radios"), list):
            known = {r["id"] for r in self._radios()}
            c["radios"] = [r for r in body["radios"] if r in known]
        if "hours" in body:
            try:
                c["hours"] = max(1, min(24 * 30, int(body["hours"])))
            except (TypeError, ValueError):
                pass
        if body.get("precision") in PRECISION:
            c["precision"] = body["precision"]
        for k in ("names", "map"):
            if k in body:
                c[k] = bool(body[k])
        if isinstance(body.get("boards"), list):
            c["boards"] = [str(b)[:20] for b in body["boards"]][:20]
        if body.get("new_link") or not c["token"]:
            c["token"] = secrets.token_urlsafe(18)
        self._save(c)
        self._data = None
        return c

    def ok(self, token):
        t = self.conf()["token"]
        return bool(token) and bool(t) and secrets.compare_digest(str(token), t)

    def own_nodes(self, radios):
        """This server's own radio nodes (the radios' "me"), remembered, so a radio that is off now still never shows its
        node, and with it the home base, on the public page."""
        now = {r["me"] for r in radios if r.get("me")}
        if now - self._mine:
            with self._lock:
                self._mine |= now
                self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('mine', ?)", (json.dumps(sorted(self._mine)[-200:]),))
        return self._mine | now

    def allow_tile(self, addr, now=None):
        """At most TILES_PER_MIN map tiles a minute for one visitor's address: the page needs a few dozen when moved about,
        a script walking the zoom levels would make this server fetch and keep tiles without end."""
        now = now or time.time()
        with self._lock:
            if len(self._visits) > MAX_VISITORS:
                self._visits = {a: v for a, v in self._visits.items() if now - v[0] < 60}
            start, n = self._visits.get(addr, (now, 0))
            if now - start >= 60:
                start, n = now, 0
            if n >= TILES_PER_MIN:
                return False
            self._visits[addr] = (start, n + 1)
            return True

    def data(self, now=None):
        """What the page shows. Made at most every few seconds, however many people look."""
        now = now or time.time()
        if self._data is not None and now - self._made < CACHE_S:
            return self._data
        c, nodes = self.conf(), []
        if c["nodes"] != "none":
            radios = self._radios()
            labels, mine = {r["id"]: r.get("label") or r["id"] for r in radios if r["protocol"] not in ("adsb", "ais")}, self.own_nodes(radios)
            for rid in (c["radios"] or list(labels)):
                if rid not in labels:
                    continue
                try:
                    listed = self.ctx.nodes(rid)
                except Exception:
                    listed = []                          # nodes:read not allowed: no nodes shown
                for n in listed:
                    heard = n["last_heard"] or 0
                    if n["node_id"] in mine:            # this server's own radio: where it is, is the home base
                        continue
                    if now - heard > c["hours"] * 3600 or (c["nodes"] == "ours" and not (n.get("owned") or n.get("team"))):
                        continue
                    row = {"radio": labels[rid], "heard_s": int(now - heard)}
                    if c["names"]:
                        row["name"] = (n.get("nickname") or n.get("long_name") or n.get("short_name") or n["node_id"])[:40]
                    if n.get("lat") is not None and n.get("lon") is not None:
                        row["lat"], row["lon"] = round(n["lat"], c["precision"]), round(n["lon"], c["precision"])
                    nodes.append(row)
            nodes.sort(key=lambda r: r["heard_s"])
        boards = []
        for b in c["boards"]:
            try:
                got = self.ctx.use("board.posts", board=b, limit=MAX_POSTS)
                boards.append({"board": b, "posts": [{"text": p["text"], "who": (p.get("who") or "")[:40] if c["names"] else "", "t": p["t"]} for p in got]})
            except Exception:
                continue
        self._made = now
        self._data = {"title": c["title"], "note": c["note"], "t": now, "nodes": nodes[:MAX_NODES], "more": max(0, len(nodes) - MAX_NODES), "boards": boards, "map": bool(c["map"]),
                      "hours": c["hours"], "places": PRECISION[c["precision"]]}
        return self._data

    @staticmethod
    def page(title):
        return PAGE.replace("__TITLE__", html.escape(str(title)))


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex"><title>__TITLE__</title>
<style>
  body { margin: 0; font: 15px/1.4 system-ui, sans-serif; color: #17202a; background: #f4f6f8; }
  header { padding: 0.7em 1em; background: #17202a; color: #fff; } header h1 { margin: 0; font-size: 1.15em; } header p { margin: 0.2em 0 0; opacity: 0.8; font-size: 0.85em; }
  main { display: flex; flex-wrap: wrap; gap: 1em; padding: 1em; } section { background: #fff; border: 1px solid #d5dbe1; border-radius: 8px; padding: 0.8em; flex: 1; min-width: 17em; }
  h2 { margin: 0 0 0.4em; font-size: 1em; } th button { font: inherit; font-weight: bold; color: inherit; background: none; border: 0; padding: 0; cursor: pointer; } table { border-collapse: collapse; width: 100%; font-size: 0.9em; } td, th { text-align: left; padding: 0.2em 0.6em 0.2em 0; border-bottom: 1px solid #e6eaee; }
  #map { position: relative; height: 24em; overflow: hidden; background: #dfe6ec; border-radius: 6px; touch-action: none; cursor: grab; } #map img { position: absolute; width: 256px; height: 256px; user-select: none; -webkit-user-drag: none; }
  .dot { position: absolute; width: 12px; height: 12px; margin: -7px 0 0 -7px; border-radius: 50%; background: #1f6fd0; border: 2px solid #fff; box-shadow: 0 0 0 1px #0006; } .dot.old { background: #8a97a5; }
  .zoom { position: absolute; right: 8px; top: 8px; display: flex; flex-direction: column; gap: 4px; z-index: 2; } .zoom button { width: 2em; height: 2em; font-size: 1em; border: 1px solid #b8c1ca; border-radius: 6px; background: #fff; }
  .soft { color: #66727f; font-size: 0.85em; } .post { border-bottom: 1px solid #e6eaee; padding: 0.3em 0; }
  @media (prefers-color-scheme: dark) { body { background: #12171c; color: #e6eaee; } section { background: #1b232b; border-color: #2c3944; } td, th, .post { border-color: #2c3944; } .soft { color: #9aa7b4; } }
</style></head><body>
<header><h1 id="title">__TITLE__</h1><p id="note"></p></header>
<main><section id="mapbox" hidden><h2>Map</h2><div id="map"><div class="zoom"><button id="zin" aria-label="Zoom in">+</button><button id="zout" aria-label="Zoom out">&minus;</button></div></div><p class="soft" id="places"></p></section>
<section id="nodebox" hidden><h2 id="count"></h2><div style="overflow-x:auto"><table><thead><tr id="heads"></tr></thead><tbody id="rows"></tbody></table></div><p class="soft" id="cut"></p></section><div id="boards" style="flex:1;min-width:17em;display:flex;flex-direction:column;gap:1em"></div></main>
<p class="soft" style="padding:0 1em 1em" id="foot"></p>
<script>
(function () {
  var $ = function (id) { return document.getElementById(id); }, data = null, z = 2, cx = 0.5, cy = 0.5, fitted = false, map = $('map'), ROWS = 200;
  var sort = { key: 'heard', down: false };
  try { sort = JSON.parse(localStorage.getItem('meshfu-public-sort')) || sort; } catch (e) {}     // remembered; an embedded page may have no storage
  function el(tag, text, cls) { var e = document.createElement(tag); if (text != null) e.textContent = text; if (cls) e.className = cls; return e; }
  function ago(s) { return s < 90 ? 'just now' : s < 5400 ? Math.round(s / 60) + ' min ago' : s < 129600 ? Math.round(s / 3600) + ' h ago' : Math.round(s / 86400) + ' days ago'; }
  function wx(lon) { return (lon + 180) / 360; }
  function wy(lat) { var s = Math.sin(lat * Math.PI / 180); return 0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI); }
  function draw() {
    if (!data) return;
    var w = map.clientWidth, h = map.clientHeight, n = Math.pow(2, z), size = 256 * n, left = cx * size - w / 2, top = cy * size - h / 2;
    Array.prototype.slice.call(map.querySelectorAll('img, .dot')).forEach(function (e) { e.remove(); });
    if (data.map) for (var x = Math.floor(left / 256); x * 256 < left + w; x++) for (var y = Math.floor(top / 256); y * 256 < top + h; y++) {
      if (y < 0 || y >= n) continue;
      var img = el('img'); img.alt = ''; img.draggable = false; img.src = 'tiles/' + z + '/' + (((x % n) + n) % n) + '/' + y; img.style.left = (x * 256 - left) + 'px'; img.style.top = (y * 256 - top) + 'px'; img.onerror = function () { this.remove(); }; map.appendChild(img);
    }
    data.nodes.forEach(function (nd) { if (nd.lat == null) return; var d = el('div', null, 'dot' + (nd.heard_s > 7200 ? ' old' : '')); d.title = (nd.name || 'Node') + ', ' + ago(nd.heard_s); d.style.left = (wx(nd.lon) * size - left) + 'px'; d.style.top = (wy(nd.lat) * size - top) + 'px'; map.appendChild(d); });
  }
  function fit() {
    var pts = data.nodes.filter(function (n) { return n.lat != null; });
    if (!pts.length) return;
    var xs = pts.map(function (n) { return wx(n.lon); }), ys = pts.map(function (n) { return wy(n.lat); }), x0 = Math.min.apply(0, xs), x1 = Math.max.apply(0, xs), y0 = Math.min.apply(0, ys), y1 = Math.max.apply(0, ys);
    cx = (x0 + x1) / 2; cy = (y0 + y1) / 2; z = 13;
    while (z > 1 && (Math.max(x1 - x0, 1e-9) * 256 * Math.pow(2, z) > map.clientWidth * 0.8 || Math.max(y1 - y0, 1e-9) * 256 * Math.pow(2, z) > map.clientHeight * 0.8)) z--;
  }
  function show() {
    document.title = data.title; $('title').textContent = data.title; $('note').textContent = data.note || '';
    var placed = data.nodes.some(function (n) { return n.lat != null; });
    $('mapbox').hidden = !placed; $('nodebox').hidden = !data.nodes.length;
    $('places').textContent = placed ? 'Positions are ' + (data.places === 'exact' ? 'as reported' : 'rounded to ' + data.places) + '.' : '';
    var count = data.nodes.length, more = data.more ? '+' : '', days = Math.round(data.hours / 24);
    var span = data.hours >= 48 ? 'the last ' + days + ' days' : data.hours === 1 ? 'the last hour' : 'the last ' + data.hours + ' hours';
    $('count').textContent = (count === 1 && !more ? '1 node heard in ' : count + more + ' nodes heard in ') + span;
    table();
    var boards = $('boards'); boards.textContent = '';
    data.boards.forEach(function (b) { var s = el('section'); s.appendChild(el('h2', 'Bulletin board: ' + b.board)); if (!b.posts.length) s.appendChild(el('p', 'No posts.', 'soft'));
      b.posts.forEach(function (p) { var d = el('div', null, 'post'); d.appendChild(el('div', p.text)); d.appendChild(el('div', (p.who ? p.who + ', ' : '') + new Date(p.t * 1000).toLocaleString(), 'soft')); s.appendChild(d); }); boards.appendChild(s); });
    $('foot').textContent = 'Updated ' + new Date(data.t * 1000).toLocaleTimeString() + '. Read-only page from MeshFu.';
    if (placed && !fitted) { fit(); fitted = true; }
    draw();
  }
  function table() {
    var named = data.nodes.some(function (n) { return n.name; }), heads = $('heads'), rows = $('rows'); heads.textContent = ''; rows.textContent = '';
    var cols = (named ? [['name', 'Node']] : []).concat([['radio', 'Network'], ['heard', 'Last heard']]);
    if (!cols.some(function (c) { return c[0] === sort.key; })) sort = { key: 'heard', down: false };
    cols.forEach(function (c) {
      var th = el('th'), b = el('button', c[1] + (sort.key === c[0] ? (sort.down ? ' \u25BC' : ' \u25B2') : ''));
      th.setAttribute('aria-sort', sort.key === c[0] ? (sort.down ? 'descending' : 'ascending') : 'none');
      b.onclick = function () { sort = { key: c[0], down: sort.key === c[0] ? !sort.down : false }; try { localStorage.setItem('meshfu-public-sort', JSON.stringify(sort)); } catch (e) {} table(); };
      th.appendChild(b); heads.appendChild(th);
    });
    var list = data.nodes.slice().sort(function (a, b) {
      var r = sort.key === 'heard' ? a.heard_s - b.heard_s : String(a[sort.key] || '').localeCompare(String(b[sort.key] || ''), undefined, { numeric: true, sensitivity: 'base' });
      return sort.down ? -r : r;
    });
    list.slice(0, ROWS).forEach(function (n) { var tr = el('tr'); if (named) tr.appendChild(el('td', n.name || '')); tr.appendChild(el('td', n.radio)); tr.appendChild(el('td', ago(n.heard_s))); rows.appendChild(tr); });
    $('cut').textContent = list.length > ROWS ? 'The table shows the first ' + ROWS + ' of ' + list.length + (data.more ? '+' : '') + ' nodes in this order.' : data.more ? 'The table shows the ' + list.length + ' most recently heard nodes.' : '';
  }
  function load() { fetch('data.json', { cache: 'no-store' }).then(function (r) { if (!r.ok) throw 0; return r.json(); }).then(function (d) { data = d; show(); }).catch(function () { $('foot').textContent = 'This page is not available.'; }); }
  $('zin').onclick = function () { if (z < 17) { z++; draw(); } }; $('zout').onclick = function () { if (z > 1) { z--; draw(); } };
  var drag = null;
  map.onpointerdown = function (e) { if (e.target.tagName === 'BUTTON') return; drag = [e.clientX, e.clientY]; map.setPointerCapture(e.pointerId); };
  map.onpointermove = function (e) { if (!drag) return; var size = 256 * Math.pow(2, z); cx -= (e.clientX - drag[0]) / size; cy = Math.min(1, Math.max(0, cy - (e.clientY - drag[1]) / size)); drag = [e.clientX, e.clientY]; draw(); };
  map.onpointerup = function () { drag = null; };
  window.addEventListener('resize', draw);
  load(); setInterval(load, 60000);
})();
</script></body></html>
"""


HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
           "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'"}


def setup(ctx):
    admin = ctx.need("admin")
    pub = Public(ctx)
    ctx.public = pub                                 # for tests

    def view():
        try:
            boards = [b["board"] for b in ctx.use("board.boards")]
        except Exception:
            boards = []
        return {"conf": pub.conf(), "precisions": [[k, v] for k, v in sorted(PRECISION.items(), reverse=True)], "boards": boards, "preview": pub.data()}

    @ctx.router.get("/api/public")
    def settings(who=admin):
        """What the public page shows, its link, and a preview of its data."""
        return view()

    @ctx.router.put("/api/public")
    def change(body: dict = Body(...), who=admin):
        """Change what it shows ({nodes, radios, hours, precision, names, boards, map, title, note}), or {new_link: true}."""
        pub.set_conf(body)
        ctx.audit("public page settings changed: " + ("new link" if body.get("new_link") else ", ".join(sorted(k for k in body))[:120]), who.get("name"))
        return view()

    def known(token):
        if not pub.ok(token):
            raise HTTPException(404, "Not found.")

    # the pages for people without an account (web:public): only with the current link
    @ctx.router.get("/public/{token}/")
    def page(token: str):
        known(token)
        return Response(pub.page(pub.conf()["title"]), media_type="text/html", headers=HEADERS)

    @ctx.router.get("/public/{token}/data.json")
    def data(token: str):
        known(token)
        return JSONResponse(pub.data(), headers={"Cache-Control": "no-store"})

    @ctx.router.get("/public/{token}/tiles/{z}/{x}/{y}")
    async def tile(token: str, z: int, x: int, y: int, request: Request):
        known(token)
        if not pub.conf()["map"] or not ZOOMS[0] <= z <= ZOOMS[1] or not (0 <= x < 2 ** z and 0 <= y < 2 ** z):
            raise HTTPException(404, "Not found.")
        if not pub.allow_tile(request.client.host if request.client else "?"):
            raise HTTPException(429, "Too many requests.")
        try:
            body, kind = await ctx.tile(z, x, y)
        except Exception:
            raise HTTPException(404, "Not found.")
        return Response(body, media_type=kind, headers={"Cache-Control": "public, max-age=3600"})
