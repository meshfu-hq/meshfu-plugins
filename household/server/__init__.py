"""The Household plugin's routes (everything is in household.py). Every route answers only with what the signed-in
account may see: its households, the streets its households are in, the groups it is in; administrators see all."""
from fastapi import Body, HTTPException

from .household import Household, HouseholdError


def setup(ctx):
    viewer, admin = ctx.need("viewer"), ctx.need("admin")
    h = Household(ctx)
    ctx.household = h                                      # for tests
    ctx.on_start(h.start)
    ctx.on_stop(h.stop)

    def run(fn, *a, **k):
        try:
            return fn(*a, **k)
        except HouseholdError as e:
            raise HTTPException(400, str(e))

    async def arun(fn, *a, **k):
        try:
            return await fn(*a, **k)
        except HouseholdError as e:
            raise HTTPException(400, str(e))

    @ctx.router.get("/api/household")
    def view(who=viewer):
        """This account's households (family plans), streets and groups; this server's radios to set up."""
        return h.view(who)

    @ctx.router.post("/api/household/join")
    def join(body: dict = Body(...), who=viewer):
        """Open a household card or a group's code: {code}. A street's code answers with the households that may join it."""
        return run(h.join, who, body.get("code") or "")

    # ---- households
    @ctx.router.post("/api/household/households")
    def house_add(body: dict = Body(...), who=viewer):
        """A new household: {name}. Its maker belongs to it (an administrator only when {join: true})."""
        return run(h.house_add, who, body)

    @ctx.router.put("/api/household/households/{hid}")
    def house_save(hid: str, body: dict = Body(...), who=viewer):
        """The family plan (see Household.house_save)."""
        return run(h.house_save, who, hid, body)

    @ctx.router.delete("/api/household/households/{hid}")
    def house_remove(hid: str, who=viewer):
        return run(h.house_remove, who, hid)

    @ctx.router.put("/api/household/households/{hid}/accounts")
    def accounts(hid: str, body: dict = Body(...), who=admin):
        """Administrators: the accounts that belong to a household: {accounts: [names]}."""
        return run(h.accounts_set, who, hid, body.get("accounts") or [])

    @ctx.router.post("/api/household/households/{hid}/channel")
    def channel(hid: str, body: dict = Body(default={}), who=viewer):
        """Make the household's private channel, or make it again with a new key: {name?}."""
        return run(h.channel_make, who, hid, body.get("name"))

    @ctx.router.post("/api/household/households/{hid}/members/{mid}/card")
    def card(hid: str, mid: str, body: dict = Body(...), who=viewer):
        """A join card for one person: {base_url} (this MeshFu's address as phones reach it)."""
        return run(h.card, who, hid, mid, body.get("base_url"))

    @ctx.router.post("/api/household/households/{hid}/radio")
    async def house_radio(hid: str, body: dict = Body(...), who=viewer):
        """Write the household's channel into a free slot of a radio on this server: {radio, name?}."""
        return await arun(h.radio_setup, who, body.get("radio") or "", hid=hid, name=body.get("name"))

    # ---- our street
    @ctx.router.post("/api/household/streets")
    def street_add(body: dict = Body(...), who=viewer):
        return run(h.street_add, who, body)

    @ctx.router.post("/api/household/streets/{sid}/code")
    def street_code(sid: str, body: dict = Body(...), who=viewer):
        """The street's code to hand to neighbors: {base_url, new?}."""
        return run(h.street_code, who, sid, body.get("base_url"), bool(body.get("new")))

    @ctx.router.post("/api/household/streets/join")
    def street_join(body: dict = Body(...), who=viewer):
        """A household joins a street with its code: {code, household}."""
        return run(h.street_join, who, body.get("code") or "", body.get("household") or "")

    @ctx.router.put("/api/household/streets/{sid}/{hid}")
    def street_entry(sid: str, hid: str, body: dict = Body(...), who=viewer):
        """What the household shares, or how it is: {offers, offers_text, needs, needs_text, share, status, tell?}."""
        out = run(h.street_entry, who, sid, hid, body)
        if body.get("status") in ("ok", "help") and body.get("tell"):
            out = dict(out, told=h.tell_circle(who, body["status"], body.get("lat"), body.get("lon")))
        return out

    @ctx.router.delete("/api/household/streets/{sid}/{hid}")
    def street_leave(sid: str, hid: str, who=viewer):
        return run(h.street_leave, who, sid, hid)

    @ctx.router.delete("/api/household/streets/{sid}")
    def street_remove(sid: str, who=viewer):
        return run(h.street_leave, who, sid, None)

    # ---- weekend groups
    @ctx.router.post("/api/household/groups")
    def group_add(body: dict = Body(...), who=viewer):
        """A group for a trip or an event: {name, ends, keep_days, meet: {name, where, lat, lon, t}, note}."""
        return run(h.group_add, who, body)

    @ctx.router.put("/api/household/groups/{gid}")
    def group_save(gid: str, body: dict = Body(...), who=viewer):
        return run(h.group_save, who, gid, body)

    @ctx.router.post("/api/household/groups/{gid}/code")
    def group_code(gid: str, body: dict = Body(...), who=viewer):
        """The group's QR code to join it: {base_url, new?}."""
        return run(h.group_code, who, gid, body.get("base_url"), bool(body.get("new")))

    @ctx.router.post("/api/household/groups/{gid}/leave")
    def group_leave(gid: str, body: dict = Body(default={}), who=viewer):
        return run(h.group_leave, who, gid, body.get("account"))

    @ctx.router.post("/api/household/groups/{gid}/end")
    async def group_end(gid: str, who=viewer):
        return await arun(h.group_end, who, gid)

    @ctx.router.post("/api/household/groups/{gid}/radio")
    async def group_radio(gid: str, body: dict = Body(...), who=viewer):
        """Write the group's channel into a free slot of a radio on this server: {radio}. Taken off again when the group ends."""
        return await arun(h.radio_setup, who, body.get("radio") or "", gid=gid)
