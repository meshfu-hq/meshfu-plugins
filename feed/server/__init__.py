"""The Data feed plugin: what MeshFu hears, handed to other tools as it happens. Uses only ctx (interface version 2).

MQTT   Every message, packet and node update is published to a broker you name, as JSON, under
       <prefix>/<radio>/message, <prefix>/<radio>/packet and <prefix>/<radio>/node/<node id>. Node-RED, Home
       Assistant, Grafana (through MQTT or a database fed by Node-RED) and scripts read it from there. Direct and
       private-channel messages are left out, and node updates are not retained, unless an administrator chooses so. If you
       allow it, a tool can also send: publish {"radio": "...", "text": "...", "channel": 0} or {"radio", "text",
       "to": "<node id>"} to <prefix>/send. Sends go through MeshFu's limits for automatic messages.
Harbor Scale (was Telemetry Harbor)
       Every few minutes the new readings (battery, voltage, temperature...) are pushed to your harbor's batch
       address: one point for each reading, with the node as the "ship" and the kind of reading as the "cargo".

Nothing is sent anywhere until an administrator turns a feed on, says where to, and allows it the abilities it
needs. The broker connection is opened by MeshFu (network:connect), positions follow positions:read, passwords
and keys are sealed with MeshFu's key. While MeshFu is dark, nothing is published or pushed.
"""
import asyncio, json, re, threading, time, urllib.parse

from fastapi import Body, HTTPException

# private: also publish direct messages and private-channel messages; retain: keep node updates (with their positions) on the broker
DEFAULTS = {"mqtt": {"on": False, "host": "", "port": 1883, "tls": False, "user": "", "password": "", "prefix": "meshfu", "send": False, "private": False, "retain": False,
                     "kinds": {"message": True, "packet": False, "node": True}},
            "harbor": {"on": False, "url": "", "key": "", "minutes": 5}}
PREFIX = re.compile(r"^[A-Za-z0-9_-]{1,40}(/[A-Za-z0-9_-]{1,40}){0,3}$")
KEEP = ("id", "t", "direction", "channel", "peer", "from_id", "from_name", "text", "snr", "hops", "via", "radio_id", "node_id", "long_name", "short_name",
        "nickname", "lat", "lon", "alt", "battery", "voltage", "last_heard", "hw", "role", "kind", "src", "dst", "rssi", "bytes", "dir", "packet_id", "emoji", "reply_to")
EVENT_SCOPE = {"message": "messages:read", "packet": "packets:read", "node": "nodes:read"}


class FeedError(Exception):
    pass


def granted(ctx, want):
    """Whether one of the plugin's grants covers a scope (without raising, and without logging a refusal). Read from
    ctx.granted() alone: a plugin uses nothing of MeshFu but ctx."""
    area, _, target = want.partition("@")
    try:
        have = ctx.granted()
    except Exception:
        return False
    for g in have:
        g_area, _, g_target = str(g).split("?", 1)[0].partition("@")
        if g_area != area:
            continue
        if g_target in ("", "all") or (target and target in [t.strip() for t in g_target.split(",")]):
            return True
    return False


class Feed:
    def __init__(self, ctx, client=None, post=None):
        self.ctx = ctx
        self._make, self._post = client, post or self._http_post
        self._client, self._task = None, None
        self.note = {"mqtt": "", "harbor": ""}
        self.count = {"published": 0, "received": 0, "pushed": 0}
        self._pushed_to = time.time()
        self._lock = threading.Lock()
        # the one database connection is used from MeshFu's loop (every event), paho's thread and the routes' threads:
        # one statement, or one read-change-save, at a time
        self._db_lock = threading.RLock()
        self.running = False
        db = ctx.db()
        with self._db_lock:
            db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
            if not db.execute("SELECT 1 FROM kv WHERE key='conf'").fetchone():
                old = None
                try:
                    old = db.execute("SELECT value FROM adopted WHERE name='feed'").fetchone()
                except Exception:
                    pass
                if old:
                    db.execute("INSERT INTO kv (key, value) VALUES ('conf', ?)", (old[0],))
        for kind in EVENT_SCOPE:
            ctx.on(kind, lambda radio, data, kind=kind: self._on_event(radio, kind, data))

    # ---- settings
    def conf(self):
        with self._db_lock:
            row = self.ctx.db().execute("SELECT value FROM kv WHERE key='conf'").fetchone()
        saved = json.loads(row[0]) if row else {}
        out = {k: dict(v, **(saved.get(k) or {})) for k, v in DEFAULTS.items()}
        out["mqtt"]["kinds"] = dict(DEFAULTS["mqtt"]["kinds"], **(out["mqtt"].get("kinds") or {}))
        return out

    def _save(self, c):
        with self._db_lock:
            self.ctx.db().execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))

    def missing(self):
        """Abilities the chosen feeds need that an administrator has not allowed yet, in words."""
        c, out = self.conf(), []
        m, h = c["mqtt"], c["harbor"]
        if m["on"]:
            for kind, on in m["kinds"].items():
                if on and not granted(self.ctx, EVENT_SCOPE[kind]):
                    out.append("read %ss (%s)" % (kind, EVENT_SCOPE[kind]))
            if not (granted(self.ctx, "network:connect@local") or granted(self.ctx, "network:connect@any")):
                out.append("connect to the broker (network:connect)")
            if m["send"] and not granted(self.ctx, "messages:send"):
                out.append("send messages (messages:send)")
        if h["on"]:
            if not granted(self.ctx, "metrics:read"):
                out.append("read sensor readings (metrics:read)")
            host = (urllib.parse.urlsplit(h["url"]).hostname or "").lower()
            if host and not granted(self.ctx, "internet:fetch@" + host):
                out.append("connect to %s (internet:fetch)" % host)
        return out

    def view(self):
        c = self.conf()
        c["mqtt"] = dict(c["mqtt"], password="", has_password=bool(c["mqtt"]["password"]))
        c["harbor"] = dict(c["harbor"], key="", has_key=bool(c["harbor"]["key"]))
        return {"conf": c, "note": self.note, "count": self.count, "missing": self.missing(),
                "positions": granted(self.ctx, "positions:read")}

    def set_conf(self, body):
        with self._db_lock:                          # read, change and save as one step
            self._set_conf(body)
        self.restart()
        return self.view()

    def _set_conf(self, body):
        c = self.conf()
        if isinstance(body.get("mqtt"), dict):
            m, b = c["mqtt"], body["mqtt"]
            for k in ("on", "tls", "send", "private", "retain"):
                if k in b:
                    m[k] = bool(b[k])
            if "host" in b:
                m["host"] = str(b["host"] or "").strip()[:200]
            if "port" in b:
                try:
                    m["port"] = int(b["port"])
                    assert 1 <= m["port"] <= 65535
                except (TypeError, ValueError, AssertionError):
                    raise FeedError("A port is a number from 1 to 65535.")
            if "user" in b:
                m["user"] = str(b["user"] or "")[:100]
            if b.get("password"):
                m["password"] = self.ctx.seal(str(b["password"])[:200])
            if "prefix" in b:
                if not PREFIX.match(str(b["prefix"] or "")):
                    raise FeedError("The topic prefix is letters, digits, dashes and underscores, with at most three slashes inside it.")
                m["prefix"] = str(b["prefix"])
            if isinstance(b.get("kinds"), dict):
                m["kinds"] = {k: bool(b["kinds"].get(k, m["kinds"].get(k))) for k in DEFAULTS["mqtt"]["kinds"]}
            if m["on"] and not m["host"]:
                raise FeedError("Give the address of the MQTT broker.")
        if isinstance(body.get("harbor"), dict):
            h, b = c["harbor"], body["harbor"]
            if "on" in b:
                h["on"] = bool(b["on"])
            if "url" in b:
                url = str(b["url"] or "").strip().rstrip("/")
                if url and not re.match(r"^https://[^\s/]+/[^\s]*ingest/[^\s/]+$", url):
                    raise FeedError("Give your harbor's address as the service shows it: https://…, ending in /ingest/ and the harbor's ID.")
                h["url"] = url
            if b.get("key"):
                h["key"] = self.ctx.seal(str(b["key"])[:300])
            if "minutes" in b:
                h["minutes"] = max(1, min(60, int(b["minutes"] or 5)))
            if h["on"] and not (h["url"] and h["key"]):
                raise FeedError("Give the harbor's address and its key.")
        self._save(c)

    # ---- life (started by MeshFu when on and not dark; stopped when dark or switched off)
    def start(self):
        self.running = True
        self._task = asyncio.get_running_loop().create_task(self._harbor_loop())
        self.restart()

    def stop(self):
        self.running = False
        if self._task:
            self._task.cancel()
            self._task = None
        self._stop_mqtt()

    def _stop_mqtt(self):
        with self._lock:
            c, self._client = self._client, None
        if c:
            try:
                c.loop_stop()
                c.disconnect()
            except Exception:
                pass

    def _new_client(self):
        """A paho client whose connections MeshFu opens (and checks): no socket of its own."""
        import paho.mqtt.client as mqtt
        ctx = self.ctx

        class Checked(mqtt.Client):
            def _create_socket_connection(self):
                return ctx.connect(self._host, self._port, timeout=getattr(self, "_connect_timeout", 10))
        cid = "meshfu-feed-%d" % (time.time() % 100000)
        try:
            return Checked(mqtt.CallbackAPIVersion.VERSION2, client_id=cid)
        except AttributeError:                      # older paho
            return Checked(client_id=cid)

    def restart(self):
        self._stop_mqtt()
        m = self.conf()["mqtt"]
        if not (m["on"] and m["host"] and self.running) or self.ctx.dark():
            self.note["mqtt"] = ""
            return
        try:
            c = self._make() if self._make else self._new_client()
            if m["user"]:
                c.username_pw_set(m["user"], self.ctx.unseal(m["password"]) if m["password"] else None)
            if m["tls"]:
                c.tls_set()
            prefix = m["prefix"]

            def connected(client, *_a):
                self.note["mqtt"] = "Connected to %s port %d" % (m["host"], m["port"])
                if m["send"]:
                    client.subscribe(prefix + "/send")

            def lost(*_a):
                self.note["mqtt"] = "Not connected to %s port %d; trying again" % (m["host"], m["port"])
            c.on_connect, c.on_disconnect, c.on_message = connected, lost, self._on_mqtt
            c.will_set(prefix + "/status", "offline", retain=True)
            self.note["mqtt"] = "Connecting to %s port %d…" % (m["host"], m["port"])
            c.connect_async(m["host"], m["port"], keepalive=60)
            c.loop_start()
            with self._lock:
                self._client = c
        except Exception as e:
            self.note["mqtt"] = "The MQTT feed could not start: %s" % (str(e)[:120] or e.__class__.__name__)

    # ---- out (events arrive already filtered and blurred to the grants)
    def _on_event(self, radio_id, kind, data):
        c = self._client
        if not c or not radio_id or not isinstance(data, dict) or self.ctx.dark():
            return
        m = self.conf()["mqtt"]
        if not m["kinds"].get(kind):
            return
        if kind == "message" and not m["private"] and self._private(radio_id, data):
            return                                   # direct and private-channel messages stay here unless an administrator chose otherwise
        body = {k: data[k] for k in KEEP if data.get(k) is not None}
        body["radio"] = radio_id
        topic = "%s/%s/%s" % (m["prefix"], radio_id, kind) + ("/" + str(data.get("node_id")).lstrip("!") if kind == "node" and data.get("node_id") else "")
        try:
            c.publish(topic, json.dumps(body, default=str), qos=0, retain=(kind == "node" and bool(m["retain"])))
            self.count["published"] += 1
        except Exception:
            pass

    def _private(self, radio_id, data):
        """A direct message, or one on a channel that is private or not known to be public."""
        if data.get("peer") or data.get("channel") is None:
            return True
        try:
            chans = self.ctx.channels(radio_id)
        except Exception:
            return True
        if not chans:
            return False                             # a radio with no channels of its own (APRS and the like): its traffic is public
        ch = next((x for x in chans if x.get("index") == data.get("channel")), None)
        return ch is None or bool(ch.get("private"))

    # ---- in
    def _on_mqtt(self, _client, _userdata, msg):
        m = self.conf()["mqtt"]
        if not m["send"] or msg.topic != m["prefix"] + "/send" or self.ctx.dark() or not self.loop:
            return
        try:
            b = json.loads(msg.payload.decode("utf-8"))
            radio, text = str(b["radio"]), " ".join(str(b["text"]).split())[:200]
            assert text
        except (ValueError, KeyError, AssertionError, UnicodeDecodeError):
            self.note["mqtt_in"] = "A send request was not readable: it needs radio and text."
            return
        self.count["received"] += 1
        asyncio.run_coroutine_threadsafe(self._send(radio, text, b.get("to"), b.get("channel")), self.loop)

    async def _send(self, radio, text, to, channel):
        try:
            if to:
                await self.ctx.send(radio, text, peer=str(to))
            else:
                await self.ctx.send(radio, text, channel=int(channel or 0))
            self.note["mqtt_in"] = "Sent a message asked for over MQTT."
        except Exception as e:
            self.note["mqtt_in"] = "A message asked for over MQTT was not sent: %s" % (str(e)[:120] or e.__class__.__name__)

    # ---- Harbor Scale
    def _http_post(self, url, key, points):
        st, _h, _b = self.ctx.fetch(url, "POST", json.dumps(points).encode(), {"Content-Type": "application/json", "X-API-Key": key}, timeout=30)
        return st

    def harbor_points(self, since, limit=2000):
        names, out, newest = {}, [], since
        for m in self.ctx.metrics_since(since, limit=limit):
            if m["radio_id"] not in names:
                try:
                    names[m["radio_id"]] = {n["node_id"]: n.get("nickname") or n.get("long_name") or n["node_id"] for n in self.ctx.nodes(m["radio_id"])}
                except Exception:
                    names[m["radio_id"]] = {}                       # without nodes:read the node's id names it
            ship = re.sub(r"[^A-Za-z0-9_.-]+", "-", names[m["radio_id"]].get(m["node_id"], m["node_id"])).strip("-")[:60] or m["node_id"].lstrip("!")
            out.append({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(m["t"])), "ship_id": ship, "cargo_id": m["key"], "value": m["value"]})
            newest = max(newest, m["t"])
        return out, newest

    async def push_now(self):
        h = self.conf()["harbor"]
        if not (h["url"] and h["key"]):
            raise FeedError("Give the harbor's address and its key first.")
        if self.ctx.dark():
            raise FeedError("MeshFu is dark: nothing is sent out.")
        points, newest = self.harbor_points(self._pushed_to)
        if not points:
            self.note["harbor"] = "No new readings since the last push."
            return 0
        try:
            for i in range(0, len(points), 500):
                await asyncio.to_thread(self._post, h["url"] + "/batch", self.ctx.unseal(h["key"]), points[i:i + 500])
        except Exception as e:
            self.note["harbor"] = "The push failed: %s" % (str(e)[:140] or e.__class__.__name__)
            raise FeedError(self.note["harbor"])
        self._pushed_to = newest
        self.count["pushed"] += len(points)
        self.note["harbor"] = "Pushed %d readings at %s." % (len(points), time.strftime("%H:%M"))
        return len(points)

    async def _harbor_loop(self):
        while True:
            await asyncio.sleep(60 * self.conf()["harbor"]["minutes"])
            h = self.conf()["harbor"]                 # read again after the wait: disabled meanwhile means nothing is pushed
            if h["on"] and self.running and not self.ctx.dark():
                try:
                    await self.push_now()
                except FeedError:
                    pass


def setup(ctx):
    admin = ctx.need("admin")
    feed = Feed(ctx)
    ctx.feed = feed                                  # for tests

    def started():
        feed.loop = asyncio.get_running_loop()
        feed.start()
    feed.loop = None
    ctx.on_start(started)
    ctx.on_stop(feed.stop)

    @ctx.router.get("/api/feed")
    def view(who=admin):
        """The feeds' settings (without passwords and keys), their state, and abilities still to be allowed."""
        return feed.view()

    @ctx.router.put("/api/feed")
    def change(body: dict = Body(...), who=admin):
        """Change the MQTT ({mqtt: {...}}) or Harbor Scale ({harbor: {...}}) settings. A password or key left empty is kept."""
        try:
            out = feed.set_conf(body)
        except FeedError as e:
            raise HTTPException(400, str(e))
        ctx.audit("data feed settings changed: " + ", ".join(k for k in ("mqtt", "harbor") if k in body), who.get("name"))
        return out

    @ctx.router.post("/api/feed/push")
    async def push(who=admin):
        """Push the new readings to Harbor Scale now."""
        try:
            return {"pushed": await feed.push_now(), "view": feed.view()}
        except FeedError as e:
            raise HTTPException(400, str(e))
