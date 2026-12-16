"""USB LoRa sticks (Escrima): the sticks MeshFu Escrima (the companion container) drives, the role of each, and each
one added to MeshFu as a radio. Uses only ctx (interface version 2)."""
from fastapi import Body, HTTPException

ROLES = ("meshtastic", "meshcore", "reticulum", "none")
# the radio each role becomes in MeshFu: its kind and its connection (the companion's host name, the stick's port)
RADIO = {"meshtastic": ("meshtastic", "tcp:%s:%d"), "meshcore": ("meshcore", "tcp:%s:%d"), "reticulum": ("reticulum", "rns:%s:%d")}
NAMES = {"meshtastic": "Meshtastic", "meshcore": "MeshCore", "reticulum": "Reticulum"}


def setup(ctx):
    viewer, admin = ctx.need("viewer"), ctx.need("admin")
    db = ctx.db()
    # which radio was added for which stick in which role (a radio's connection is not shown to plugins)
    db.execute("CREATE TABLE IF NOT EXISTS added (serial TEXT, role TEXT, port INTEGER, radio_id TEXT, PRIMARY KEY (serial, role, port))")

    def ask(method, path, body=None):
        try:
            status, ans = ctx.companion(method, path, body)
        except Exception as e:
            raise HTTPException(503, "MeshFu Escrima does not answer (%s). Check it under Plugins, USB LoRa sticks, Companion container." % (str(e)[:120] or "no answer"))
        if status == 401:
            raise HTTPException(503, "MeshFu Escrima refused the token. Set the token from its escrima.env under Plugins, USB LoRa sticks, Companion container.")
        if status >= 300:
            raise HTTPException(status if status < 500 else 502, (ans or {}).get("detail", "MeshFu Escrima answered %d." % status) if isinstance(ans, dict) else "MeshFu Escrima answered %d." % status)
        return ans

    def conn_of(stick, host):
        kind, fmt = RADIO[stick["role"]]
        return kind, fmt % (host, stick["port"])

    def listing():
        ans = ask("GET", "/api/sticks")
        host = ctx.companion_host()
        radios = {r["id"]: r for r in ctx.radios()}
        for s in ans.get("sticks", []):
            s["radio"] = None
            if s.get("role") in RADIO and s.get("port"):
                s["conn"] = conn_of(s, host)[1]
                row = db.execute("SELECT radio_id FROM added WHERE serial=? AND role=? AND port=?", (s["serial"], s["role"], s["port"])).fetchone()
                r = radios.get(row["radio_id"]) if row else None
                s["radio"] = {"id": r["id"], "label": r.get("label"), "state": r.get("state")} if r else None
        ans["host"] = host
        return ans

    @ctx.router.get("/api/escrima")
    def view(who=viewer):
        return listing()

    @ctx.router.get("/api/escrima/regions")
    def regions(who=viewer):
        return ask("GET", "/api/regions")

    @ctx.router.put("/api/escrima/sticks/{serial}")
    def set_role(serial: str, body: dict = Body(...), who=admin):
        role, region = body.get("role"), body.get("region")
        if role is None and region is None:
            raise HTTPException(400, "Choose a role or a region.")
        if role is not None and role not in ROLES:
            raise HTTPException(400, "Choose Meshtastic, MeshCore, Reticulum or none.")
        ask("PUT", "/api/sticks/" + serial, {**({"role": role} if role is not None else {}), **({"region": str(region)} if region is not None else {}),
                                             **({"name": str(body["name"])[:40]} if body.get("name") else {})})
        ctx.audit("stick %s set to %s by %s" % (serial, ("role " + role) if role is not None else ("region " + str(region)), who["name"]))
        return listing()

    @ctx.router.post("/api/escrima/sticks/{serial}/radio")
    def add_radio(serial: str, who=admin):
        stick = next((s for s in listing()["sticks"] if s["serial"] == serial), None)
        if not stick or stick.get("role") not in RADIO:
            raise HTTPException(404, "That stick has no role yet: choose Meshtastic, MeshCore or Reticulum first.")
        kind, conn = conn_of(stick, ctx.companion_host())
        label = stick.get("name") or "%s stick %s" % (NAMES[stick["role"]], serial[-4:])
        try:
            r = ctx.radio_add(kind, conn, label)
        except Exception as e:
            raise HTTPException(409, str(e)[:300])
        db.execute("INSERT OR REPLACE INTO added (serial, role, port, radio_id) VALUES (?,?,?,?)", (serial, stick["role"], stick["port"], r["id"]))
        return {"radio": r, "sticks": listing()}

    @ctx.router.get("/api/escrima/sticks/{serial}/log")
    def log(serial: str, who=admin):
        return ask("GET", "/api/sticks/%s/log" % serial)
