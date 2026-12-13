"""The Drones plugin: drones heard nearby and the team's own vehicle on the TAK devices' maps, and a guarded way for one
named pilot to pass a few commands to that vehicle. Uses only ctx (interface version 2).

It has three parts, each with its own switch, all disabled at first. Written without access to a drone, a Remote ID
receiver or a vehicle: every part was checked only against stand-ins in the tests, and the page says so.

A  Remote ID (remoteid.py, odid.py)   Drones heard nearby by the broadcast they must send, as markers of unknown
                                      affiliation. MeshFu has no receiver: one a person connects posts what it hears to
                                      /api/tak-drones/remoteid/report with the key an administrator makes on the page.
B  The vehicle (vehicle.py, mavlink.py)   One vehicle's own MAVLink telemetry, read from the one TCP address an
                                      administrator names, shown as a friendly air marker with its state.
C  Control (vehicle.py)               Disabled until an administrator enables it and names ONE pilot, a MeshFu account.
                                      Only that person, signed in with their own password, can send one of eight
                                      commands; each is checked again when it is sent, sent once and logged with the
                                      vehicle's answer. Everyone else, administrators included, sees the state only.

Commands are taken from this plugin's own page route and from nowhere else: it listens to no radio message, no chat
line and no TAK device, offers no service to other plugins, and has no permission to send on a mesh radio. Control
works only over the vehicle's own direct link.

Who the pilot is: a route learns the signed-in account's name and role from ctx.need() (and, inside MeshFu, how the
session was made). The pilot is the account whose name the administrator entered, compared exactly. MeshFu's program
token ("api") and its break-glass sessions ("break-glass") are never the pilot.
"""
import asyncio, hashlib, hmac, ipaddress, json, math, re, secrets, threading, time

from fastapi import Body, HTTPException, Request

from . import remoteid as R, vehicle as V

INGEST = "/api/tak-drones/remoteid/report"
DEFAULTS = {"rid_on": False,                        # A: take Remote ID reports in and show the drones
            "rid_affiliation": "unknown",           # the drones' markers: unknown or neutral (never friendly, never hostile)
            "mav_on": False,                        # B: connect to the vehicle's telemetry
            "mav_host": "", "mav_port": 5760,       # the one address; 5760 is only where many setups offer MAVLink over TCP
            "name": "",                             # the vehicle's name: on the TAK maps, and typed by the pilot to arm it
            "control_on": False,                    # C: pass on the pilot's commands
            "pilot": "",                            # the one account that may send a command
            "battery_min": 30,                      # arming needs more battery than this (%)
            "fence_radius_m": 0, "fence_height_m": 0,      # the fence commands are kept inside: 0 means not set, which refuses arming
            "gcs_sysid": 255}                       # the MAVLink system ID MeshFu uses (ground stations are 255 by custom)
RANGES = {"mav_port": (1, 65535, "The port is 1 to 65535."), "battery_min": (10, 95, "The battery level for arming is 10 to 95 percent."),
          "fence_radius_m": (10, 5000, "The fence's radius is 10 to 5000 meters (0 for none)."), "fence_height_m": (5, 500, "The fence's maximum height is 5 to 500 meters (0 for none)."),
          "gcs_sysid": (1, 255, "A MAVLink system ID is 1 to 255.")}
ZERO_OK = ("fence_radius_m", "fence_height_m")
HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")       # a host name or an IPv4 address; an IPv6 address is checked whole, in host_ok()
WRONG_KEYS_MOST = 20                                # wrong keys in a minute before the ingest route answers nobody for the rest of it


class DronesError(Exception):
    pass


def host_ok(host):
    """A host name, an IPv4 address or an IPv6 address: without a port, a scheme or brackets."""
    if ":" in host:
        try:
            ipaddress.IPv6Address(host)
            return True
        except ValueError:
            return False
    return bool(HOST.match(host))


def clean(text, most):
    text = "".join(ch for ch in str(text or "") if ord(ch) >= 32 and not 0x7F <= ord(ch) <= 0x9F and not 0xD800 <= ord(ch) <= 0xDFFF and ord(ch) not in (0xFFFE, 0xFFFF))
    return " ".join(text.split())[:most]


class Drones:
    def __init__(self, ctx):
        self.ctx = ctx
        self.mu, self.db_mu = threading.RLock(), threading.RLock()
        with self.db_mu:
            ctx.db().execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
        self._conf = self._load()
        self._grants, self._grants_at = (), 0.0
        self._key_hash, self._wrong = None, []
        self.ingest_route = False                    # whether the route for receivers exists (it is made at start, with web:public)
        self.rid = R.RemoteId(ctx, self.conf)
        self.vehicle = V.Vehicle(ctx, self.conf, self.db_mu, self.grants)
        self.running, self.thread = False, None

    # ---- permissions (asked of ctx.granted() alone: asking never raises and writes nothing to the audit log)
    def grants(self):
        now = time.time()
        if now - self._grants_at > 2:
            try:
                self._grants = tuple(str(g) for g in self.ctx.granted())
            except Exception:
                self._grants = ()
            self._grants_at = now
        return self._grants

    def has(self, scope):
        return any(g.split("?", 1)[0].partition("@")[0] == scope for g in self.grants())

    # ---- settings
    def _get(self, key):
        with self.db_mu:
            row = self.ctx.db().execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def _put(self, key, value):
        with self.db_mu:
            if value is None:
                self.ctx.db().execute("DELETE FROM kv WHERE key=?", (key,))
            else:
                self.ctx.db().execute("INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)", (key, value))

    def _load(self):
        try:
            saved = json.loads(self._get("conf") or "{}")
        except ValueError:
            saved = {}
        out = dict(DEFAULTS)
        if isinstance(saved, dict):
            out.update({k: v for k, v in saved.items() if k in DEFAULTS and type(v) is type(DEFAULTS[k])})
        return out

    def conf(self):
        with self.mu:
            return dict(self._conf)

    def set_conf(self, body):
        """Change settings: only what the request names; all of it is checked first and nothing is saved when any of it
        is refused. Returns the names of what changed."""
        if not isinstance(body, dict):
            raise DronesError("Settings are sent as an object.")
        with self.mu:
            c = dict(self._conf)
            unknown = sorted(str(k)[:40] for k in body if k not in DEFAULTS)
            if unknown:
                raise DronesError("Unknown setting: %s." % ", ".join(unknown[:5]))
            for k in ("rid_on", "mav_on", "control_on"):
                if k in body:
                    if not isinstance(body[k], bool):
                        raise DronesError("A switch is true or false.")
                    c[k] = body[k]
            if "rid_affiliation" in body:
                if body["rid_affiliation"] not in R.AFFILIATIONS:
                    raise DronesError("Drones heard are shown as unknown or neutral.")
                c["rid_affiliation"] = body["rid_affiliation"]
            if "mav_host" in body:
                host = body["mav_host"]
                if not isinstance(host, str) or len(host) > 253 or (host.strip() and not host_ok(host.strip())):
                    raise DronesError("The telemetry address is a host name or an IP address, without a port.")
                c["mav_host"] = host.strip()
            for k, (lo, hi, why) in RANGES.items():
                if k in body:
                    x = body[k]
                    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or int(x) != x or not (lo <= x <= hi or (k in ZERO_OK and x == 0)):
                        raise DronesError(why)
                    c[k] = int(x)
            if "name" in body:
                if not isinstance(body["name"], str) or len(body["name"]) > 200:
                    raise DronesError("The vehicle's name is text of up to 40 characters.")
                c["name"] = clean(body["name"], 40)
            if "pilot" in body:
                pilot = body["pilot"]
                if not isinstance(pilot, str) or len(pilot) > 64 or pilot != clean(pilot, 64):
                    raise DronesError("The pilot must be the name of a MeshFu account, exactly as used to sign in.")
                if pilot in V.RESERVED_NAMES:
                    raise DronesError("That name is not a person's account: the pilot must be one person who signs in with their own password.")
                c["pilot"] = pilot
            if c["mav_on"] and not c["mav_host"]:
                raise DronesError("Enter the vehicle's telemetry address before enabling the link.")
            if c["control_on"] and not c["pilot"]:
                raise DronesError("Name the pilot before enabling control: one MeshFu account.")
            if (c["fence_radius_m"] > 0) != (c["fence_height_m"] > 0):
                raise DronesError("A fence needs a radius and a maximum height: set both, or 0 for both.")
            changed = sorted(k for k in c if c[k] != self._conf[k])
            self._put("conf", json.dumps(c))
            self._conf = c
        if "rid_affiliation" in changed or "rid_on" in changed:
            self.rid.tick()
            self.rid.refresh()
        return changed

    # ---- the key a receiver posts with: kept sealed, shown once
    def key_set(self):
        return bool(self._get("rid_key"))

    def key_make(self):
        key = "rid_" + secrets.token_urlsafe(24)
        self._put("rid_key", self.ctx.seal(key))
        self._key_hash = hashlib.sha256(key.encode()).digest()
        return key

    def key_remove(self):
        self._put("rid_key", None)
        self._key_hash = None

    def key_ok(self, given):
        if not isinstance(given, str) or not 8 <= len(given) <= 200:
            return False
        if self._key_hash is None:
            sealed = self._get("rid_key")
            plain = self.ctx.unseal(sealed) if sealed else ""
            if not plain:
                return False
            self._key_hash = hashlib.sha256(plain.encode()).digest()
        return hmac.compare_digest(hashlib.sha256(given.encode("utf-8", "replace")).digest(), self._key_hash)

    def wrong_key(self, now):
        """Counts a wrong key; True when there were too many in the last minute."""
        with self.mu:
            self._wrong = [t for t in self._wrong if now - t < 60][-WRONG_KEYS_MOST:] + [now]
            return len(self._wrong) > WRONG_KEYS_MOST

    def locked_out(self, now):
        with self.mu:
            return len([t for t in self._wrong if now - t < 60]) > WRONG_KEYS_MOST

    # ---- what the page shows
    def view(self, who):
        who = who or {}
        role, now, c = who.get("role"), time.time(), self.conf()
        conf = dict(c) if role == "admin" else {k: v for k, v in c.items() if k not in ("mav_host", "mav_port", "gcs_sysid")}       # where the vehicle is reached is for administrators
        v = self.vehicle
        return {"conf": conf, "address_set": bool(c["mav_host"]), "dark": bool(self.ctx.dark()),
                "me": {"name": str(who.get("name") or ""), "pilot": v.is_pilot(who, c)},
                "allowed": {"connect": self.has("network:connect"), "public": self.has("web:public"), "ingest": self.ingest_route},
                "rid": dict(self.rid.view(now), key=self.key_set(), path=INGEST),
                "vehicle": v.view(c, now, role),
                "control": {"active": v.control_on(c), "checks": v.arm_checks(c, now), "failsafe": v.failsafe(c, now), "fence": v.fence(c), "min_height": v.MIN_HEIGHT_M,
                            "commands": list(V.COMMANDS)},
                "types": {"rotary": V.TYPE_ROTARY, "view": V.TYPE_VIEW, "drone": R.drone_type(2, c["rid_affiliation"])}}

    # ---- life: one worker thread, started by MeshFu when the plugin is enabled and MeshFu is not dark
    def start(self):
        if self.thread is not None and self.thread.is_alive():
            return
        self.running = True
        self.thread = threading.Thread(target=self._work, name="tak-drones", daemon=True)
        self.thread.start()

    def _work(self):
        tick = 0.0
        while self.running:
            try:
                self.vehicle.step()
                if time.time() - tick >= 1.0:
                    tick = time.time()
                    self.rid.tick()
            except Exception:
                self.ctx.log.exception("the drones worker stumbled")
                time.sleep(1.0)

    def stop(self):
        self.running = False
        thread, self.thread = self.thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(V.Vehicle.CONNECT_S + 2)
        self.vehicle.stop()                          # the link is closed: the vehicle then does what its own failsafe says
        self.rid.stop()


def setup(ctx):
    viewer, operator, admin = ctx.need("viewer"), ctx.need("operator"), ctx.need("admin")
    drones = Drones(ctx)
    ctx.drones = drones                              # for tests
    ctx.on_start(drones.start)
    ctx.on_stop(drones.stop)

    def name(who):
        return (who or {}).get("name")

    @ctx.router.get("/api/tak-drones")
    def view(who=viewer):
        """The three switches and their settings, the drones heard, the vehicle's state, what stands in the way of
        arming, and whether the person asking is the pilot. The telemetry address is given to administrators only, a
        video stream's address to operators and administrators, the receivers' key to nobody."""
        return drones.view(who)

    @ctx.router.put("/api/tak-drones")
    def change(body: dict = Body(...), who=admin):
        """Change settings: any of {rid_on, rid_affiliation (unknown or neutral), mav_on, mav_host, mav_port, name,
        control_on, pilot, battery_min, fence_radius_m, fence_height_m, gcs_sysid}. What is left out stays."""
        try:
            changed = drones.set_conf(body)
        except DronesError as e:
            raise HTTPException(400, str(e))
        c = drones.conf()
        if "control_on" in changed or "pilot" in changed:
            ctx.audit("drones: control %s; the pilot is %s" % ("ENABLED" if c["control_on"] else "disabled", c["pilot"] or "nobody"), name(who))
        rest = [k for k in changed if k not in ("control_on", "pilot")]
        if rest:
            ctx.audit("drones: settings changed (%s)" % ", ".join(rest), name(who))
        ctx.emit("changed", None)
        return drones.view(who)

    @ctx.router.post("/api/tak-drones/remoteid/key")
    def key_make(who=admin):
        """Make the key a Remote ID receiver posts with (a new one replaces the old). It is in this answer and nowhere
        else afterwards: MeshFu keeps it sealed."""
        key = drones.key_make()
        ctx.audit("drones: a new key for Remote ID receivers was made", name(who))
        return dict(drones.view(who), new_key=key)

    @ctx.router.delete("/api/tak-drones/remoteid/key")
    def key_remove(who=admin):
        """Remove the receivers' key: no receiver can post until a new one is made."""
        drones.key_remove()
        ctx.audit("drones: the key for Remote ID receivers was removed", name(who))
        return drones.view(who)

    @ctx.router.post("/api/tak-drones/remoteid/clear")
    def clear(who=operator):
        """Forget the drones heard so far and take their markers off the TAK maps."""
        drones.rid.clear()
        return drones.view(who)

    if drones.has("web:public"):                     # a receiver is not signed in: its route exists only with that permission
        drones.ingest_route = True

        @ctx.router.post(INGEST)
        async def report(request: Request):
            """What a Remote ID receiver heard (remoteid.py says in what form), with the key an administrator made, in
            the header X-Drones-Key or as "Authorization: Bearer <key>". Answers {"taken", "refused"}."""
            now = time.time()
            c = drones.conf()
            if not drones.has("web:public") or not c["rid_on"] or not drones.key_set():
                raise HTTPException(404, "Not found.")
            if drones.locked_out(now):
                raise HTTPException(429, "Too many wrong keys. Try again in a minute.")
            auth = request.headers.get("authorization", "")
            given = request.headers.get("x-drones-key") or (auth[7:] if auth.startswith("Bearer ") else "")
            if not drones.key_ok(given):
                drones.wrong_key(now)
                raise HTTPException(401, "The key is missing or wrong.")
            if ctx.dark():
                raise HTTPException(503, "MeshFu is dark: nothing is taken in and nothing is shown.")
            try:
                length = int(request.headers.get("content-length") or 0)
            except ValueError:
                length = 0
            if length > R.BODY_MOST:
                raise HTTPException(413, "A post is at most %d bytes." % R.BODY_MOST)
            body = await request.body()
            if len(body) > R.BODY_MOST:
                raise HTTPException(413, "A post is at most %d bytes." % R.BODY_MOST)
            try:
                text = body.decode("utf-8")
                try:
                    data = json.loads(text)
                except ValueError:                   # lines of one JSON object each
                    data = [json.loads(line) for line in text.splitlines() if line.strip()]
            except (ValueError, RecursionError):
                raise HTTPException(400, "A post is JSON: one report, a list of reports, or one report on each line.")
            reports = data.get("reports") if isinstance(data, dict) and isinstance(data.get("reports"), list) else data if isinstance(data, list) else [data]
            if not reports or len(reports) > R.MOST_BATCH:
                raise HTTPException(400, "A post carries 1 to %d reports." % R.MOST_BATCH)
            out = await asyncio.to_thread(drones.rid.take, reports)
            if out["taken"]:
                ctx.emit("changed", None)
            elif out["refused"]:
                raise HTTPException(400, out["refused"][0])
            return out

    @ctx.router.post("/api/tak-drones/failsafe/read")
    def failsafe_read(who=operator):
        """Ask the vehicle for its link-loss failsafe settings again now (only while control is enabled)."""
        drones.vehicle.read_again()
        return drones.view(who)

    @ctx.router.post("/api/tak-drones/command")
    def command(body: dict = Body(...), who=operator):
        """One command from the pilot: {command: arm (with name: the vehicle's name) | takeoff (height) | hold | rtl |
        land | goto (lat, lon, height) | height (height) | disarm}. Heights are meters above home. Refused for anyone
        but the pilot, and whenever a check fails; the answer says what the result was, and the log keeps it."""
        if not isinstance(body, dict):
            raise HTTPException(400, "A command is sent as an object.")
        try:
            out = drones.vehicle.command(who, body)
        except V.Refused as r:
            raise HTTPException(r.status, r.line)
        return dict(out, view=drones.view(who))

    @ctx.router.get("/api/tak-drones/log")
    def log(limit: int = 300, who=viewer):
        """The command log, newest first: who, what, when and the result. It is only ever added to."""
        return {"log": drones.vehicle.log(limit)}
