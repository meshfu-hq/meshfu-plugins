"""The Automation plugin: things MeshFu does by itself when something happens. Off by default; every rule is off until made.

  rules       when ... then ...
              when:  a message arrives (on a radio, a channel or direct, containing some words, from some node)
                     a node is heard for the first time
                     a node enters or leaves an area
                     a node's battery falls to a level
                     a node's reading (a temperature, a voltage...) goes above or below a value
                     the server raises an operational alert
              (enter, leave, battery and reading rules may watch one node only)
              then:  answer the sender directly, send a message to a channel or a node, raise an alert on the page,
                     or send a notification outside (below)
  areas       named circles on the map (geofences) for the enter and leave rules
  outside     notifications through Apprise (github.com/caronc/apprise, BSD), which reaches e-mail, ntfy, Signal,
              Matrix, Telegram, Pushover and many more from one address each. Addresses hold secrets and are sealed.

What keeps this from becoming a nuisance on the air:
  - a rule never fires on what MeshFu itself sent, on a bridged message, or on a message that is a command of another
    feature (MECP reports, bulletin board commands, game moves);
  - an answer to a message goes to its sender directly, never back onto a channel;
  - a message may only be sent to a private channel or to one node, never onto an open channel;
  - each rule rests at least a minute after it fired (longer if set); a rule about nodes or messages rests for each
    node (each sender) and fires at most 5 times within its rest in all; everything sent goes through the radio's airtime gate as automatic traffic;
  - while MeshFu is dark nothing is sent and nothing is notified.

A text may hold variables, {node} or <node>, from the one list every message MeshFu fills in uses (the core's
services/variables.py; Help, Variables in messages): the node concerned, its message, this server and radio, the
time. What the rule itself knows goes first: {node}, {id}, {text}, {area}, {battery} (the level), {value} (the reading).

Other plugins (that list automation in their manifest's uses) may read the areas, add one, add rules made ready for
them (the Safety plugin's cabin and vehicle watch), and send a notification to one of the outside addresses:
automation.areas, automation.add_area, automation.add_rules, automation.addresses, automation.notify.

Uses only ctx (interface version 2): what it hears and does follows its grants; notifications reach outside through
connections MeshFu opens and checks (ctx.routed, network:connect); addresses are sealed for this plugin alone.
"""
import asyncio, json, math, re, secrets, threading, time

from fastapi import Body, HTTPException

from .textmatch import MODES as MATCH_MODES, MatchError, Matcher

WHEN = ("message", "new_node", "enter", "leave", "battery", "reading", "alert")
ONE_NODE = ("enter", "leave", "battery", "reading")       # rules that may watch one node only
THEN = ("reply", "send", "alert", "notify")
DEFAULTS = {"rules": [], "areas": [], "notify": []}
MAX_RULES, MAX_AREAS, MAX_NOTIFY, MIN_REST_S, READ_EVERY_S = 40, 30, 8, 60, 60
PER_NODE = ("new_node", "enter", "leave", "battery", "reading")   # rules about a node rest per node: each node's own event fires once
RULE_BURST = 5          # and a rule about every node fires at most this many times within its rest, whatever the number of nodes
BATTERY_REARM, READING_REARM, AREA_BAND = 3, 0.05, (20, 0.10)  # a value must get this far back (points; share of the value) before it counts again; an area is left only beyond the radius + max(20 m, 10 %)
NOT_OURS = re.compile(r"^(MECP/|BB( |$)|CHESS |CHECKERS |invite(_accepted|_rejected)?\b|left_game$|playAgain|[XO]:[0-8]$)", re.I)


class AutomationError(Exception):
    pass


def meters(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    h = math.sin((lat2 - lat1) * p / 2) ** 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    return 12742017.6 * math.asin(min(1, math.sqrt(h)))


def _int(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(float(v))))
    except (TypeError, ValueError):
        return default


class Automation:
    def __init__(self, ctx, notifier=None):
        self.ctx, self._notifier = ctx, notifier
        self._loop, self._fired, self._inside, self._known, self._battery = None, {}, {}, None, {}
        self._readings, self._read_since, self._reader, self._burst = {}, 0.0, None, {}
        self._conf_lock = threading.RLock()         # rules, areas and addresses are one stored value: changes from page requests and other plugins take turns
        self.log = []                               # the last things done: [{t, rule, what}]
        self.running = False
        db = self.db = ctx.db()
        db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
        if not db.execute("SELECT 1 FROM kv WHERE key='conf'").fetchone():
            try:
                old = db.execute("SELECT value FROM adopted WHERE name='automation'").fetchone()
            except Exception:
                old = None
            if old:
                db.execute("INSERT INTO kv (key, value) VALUES ('conf', ?)", (old[0],))
        for kind in ("message", "node", "alert"):
            ctx.on(kind, lambda radio, data, kind=kind: self._on_event(radio, kind, data))

    def start(self):
        self._loop = asyncio.get_running_loop()
        self.running = True
        known = set()
        for r in self._radios():
            try:
                known |= {(r["id"], n["node_id"]) for n in self.ctx.nodes(r["id"])}
            except Exception:
                pass
        self._known = known
        self._read_since = time.time() - 900                # readings of the last quarter hour count as the first ones
        if self._reader is None:
            self._reader = self._loop.create_task(self._read_loop())

    def stop(self):
        self.running = False
        if self._reader is not None:
            self._reader.cancel()
            self._reader = None

    def _radios(self):
        try:
            return self.ctx.radios()
        except Exception:
            return []

    def _radio(self, rid):
        return next((r for r in self._radios() if r["id"] == rid), None)

    # ---- settings
    def conf(self):
        with self._conf_lock:
            row = self.db.execute("SELECT value FROM kv WHERE key='conf'").fetchone()
        c = dict(DEFAULTS, **(json.loads(row[0]) if row else {}))
        return {"rules": list(c["rules"]), "areas": list(c["areas"]), "notify": list(c["notify"])}

    def choices(self):
        """What the page offers to choose from: radios with their private channels, and nodes heard lately."""
        radios, nodes, since = [], {}, time.time() - 30 * 86400
        for r in self._radios():
            try:
                chans = [{"index": c["index"], "name": c.get("name") or "", "private": bool(c.get("private"))} for c in self.ctx.channels(r["id"]) if c.get("index") is not None]
            except Exception:
                chans = []
            radios.append({"id": r["id"], "label": r.get("label") or r["id"], "channels": chans})
            try:
                nodes[r["id"]] = sorted(({"id": n["node_id"], "name": n.get("nickname") or n.get("long_name") or n.get("short_name") or n["node_id"]}
                                         for n in self.ctx.nodes(r["id"]) if (n.get("last_heard") or 0) > since), key=lambda x: x["name"].lower())[:500]
            except Exception:
                nodes[r["id"]] = []
        try:
            loc = self.ctx.location()
            fix = {"lat": loc["lat"], "lon": loc["lon"]} if loc and loc.get("lat") is not None else None
        except Exception:
            fix = None
        return {"radios": radios, "nodes": nodes, "fix": fix}

    def view(self):
        c = self.conf()
        try:
            import apprise      # noqa: F401
            have = True
        except ImportError:
            have = False
        return dict({"rules": c["rules"], "areas": c["areas"], "notify": [{"id": n["id"], "name": n["name"]} for n in c["notify"]], "log": self.log[-40:][::-1], "apprise": have,
                     "limits": {"rules": MAX_RULES, "areas": MAX_AREAS, "notify": MAX_NOTIFY, "rest_s": MIN_REST_S}, "granted": self.ctx.granted()}, **self.choices())

    def _channel_ok(self, radio_id, index):
        ch = next((c for c in self.ctx.channels(radio_id) if c["index"] == index), None)
        if ch is None:
            raise AutomationError("That channel is not on the radio.")
        if not ch.get("private"):
            raise AutomationError("A rule may send to a private channel or to one node, never onto an open channel.")

    def _rule(self, body, areas, notify):
        when, then = body.get("when") or {}, body.get("then") or {}
        if when.get("type") not in WHEN or then.get("type") not in THEN:
            raise AutomationError("Choose what the rule waits for and what it then does.")
        name = str(body.get("name") or "").strip()[:60]
        if not name:
            raise AutomationError("Enter a rule name.")
        w = {"type": when["type"], "radio": str(when.get("radio") or "")[:20], "who": when.get("who") if when.get("who") in ("ours", "all") else "all"}
        if w["radio"] and not self._radio(w["radio"]):
            raise AutomationError("That radio no longer exists.")
        if w["type"] == "message":
            # "Containing" in one of three modes (textmatch.py); a rule saved without one keeps the exact-text match it had
            w.update(where=when.get("where") if when.get("where") in ("any", "direct", "channel") else "any", contains=str(when.get("contains") or "").strip()[:200],
                     match=when.get("match") if when.get("match") in MATCH_MODES else "text", sender=str(when.get("sender") or "").strip()[:80])
            try:
                Matcher(w["match"], w["contains"])
            except MatchError as e:
                raise AutomationError(str(e))
            if w["where"] == "channel":
                w["channel"] = _int(when.get("channel"), 0, 255, 0)
        if w["type"] in ("enter", "leave"):
            w["area"] = str(when.get("area") or "")
            if w["area"] not in {a["id"] for a in areas}:
                raise AutomationError("Choose an area for the rule.")
        if w["type"] == "battery":
            w["below"] = _int(when.get("below"), 1, 99, 20)
        if w["type"] == "reading":
            key = str(when.get("key") or "").strip().lower()
            if not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", key):
                raise AutomationError("Choose the reading the rule watches.")
            try:
                value = float(when.get("value"))
            except (TypeError, ValueError):
                raise AutomationError("Enter the value the reading is compared with.")
            w.update(key=key, op="below" if when.get("op") == "below" else "above", value=value)
        if w["type"] in ONE_NODE and str(when.get("node") or "").strip():
            w["node"] = str(when["node"]).strip()[:80]
        t = {"type": then["type"], "text": " ".join(str(then.get("text") or "").split())[:180]}
        if t["type"] == "reply" and w["type"] != "message":
            raise AutomationError("Only a message can be answered.")
        if t["type"] in ("reply", "send", "alert", "notify") and not t["text"]:
            raise AutomationError("Write the text the rule sends or shows.")
        if t["type"] == "send":
            t["radio"], t["peer"] = str(then.get("radio") or ""), str(then.get("peer") or "").strip()[:80] or None
            if not self._radio(t["radio"]):
                raise AutomationError("Choose the radio to send on.")
            if not t["peer"]:
                t["channel"] = _int(then.get("channel"), 0, 255, 0)
                self._channel_ok(t["radio"], t["channel"])
        if t["type"] == "notify":
            t["to"] = str(then.get("to") or "")
            if t["to"] not in {n["id"] for n in notify}:
                raise AutomationError("Choose where the notification goes.")
        return {"id": re.sub(r"[^A-Za-z0-9_-]", "", str(body.get("id") or ""))[:24] or "r" + secrets.token_hex(6), "name": name, "on": bool(body.get("on", True)), "when": w, "then": t,
                "rest_s": _int(body.get("rest_s"), MIN_REST_S, 86400, 300)}

    def save(self, body):
        """Take the whole of rules, areas or notification addresses, whichever are given."""
        with self._conf_lock:
            return self._save(body)

    def _save(self, body):
        c = self.conf()
        if "areas" in body:
            areas = []
            for a in (body["areas"] or [])[:MAX_AREAS]:
                try:
                    lat, lon, r = float(a["lat"]), float(a["lon"]), float(a["radius_m"])
                except (KeyError, TypeError, ValueError):
                    raise AutomationError("An area needs a center and a radius.")
                name = str(a.get("name") or "").strip()[:40]
                if not name or abs(lat) > 90 or abs(lon) > 180 or not 20 <= r <= 500000:
                    raise AutomationError("An area needs a name, a position, and a radius from 20 m to 500 km.")
                areas.append({"id": re.sub(r"[^A-Za-z0-9_-]", "", str(a.get("id") or ""))[:24] or "a" + secrets.token_hex(6), "name": name, "lat": lat, "lon": lon, "radius_m": round(r)})
            c["areas"] = areas
            self._inside = {}
        if "notify" in body:
            old, out = {n["id"]: n for n in c["notify"]}, []
            for n in (body["notify"] or [])[:MAX_NOTIFY]:
                nid, name, url = str(n.get("id") or ""), str(n.get("name") or "").strip()[:40], str(n.get("url") or "").strip()
                if not name:
                    raise AutomationError("Enter a name for the notification address.")
                if url:
                    if not re.match(r"^[a-z][a-z0-9+]{1,20}://\S+$", url) or len(url) > 600:
                        raise AutomationError("A notification address looks like service://... (see the Apprise list of services).")
                    sealed = self.ctx.seal(url)
                elif nid in old:
                    sealed = old[nid]["url"]            # kept as it was: the page never gets an address back
                else:
                    raise AutomationError("Enter the notification address.")
                out.append({"id": re.sub(r"[^A-Za-z0-9_-]", "", nid)[:24] or "n" + secrets.token_hex(6), "name": name, "url": sealed})
            c["notify"] = out
        if "rules" in body:
            c["rules"] = [self._rule(r, c["areas"], c["notify"]) for r in (body["rules"] or [])[:MAX_RULES]]
            seen = set()
            for r in c["rules"]:                        # each rule rests by its own identifier, so no two may share one
                if r["id"] in seen:
                    r["id"] = "r" + secrets.token_hex(6)
                seen.add(r["id"])
        else:                                           # an area or an address that went away takes its rules' switch with it
            areas, notes = {a["id"] for a in c["areas"]}, {n["id"] for n in c["notify"]}
            for r in c["rules"]:
                if (r["when"].get("area") and r["when"]["area"] not in areas) or (r["then"].get("to") and r["then"]["to"] not in notes):
                    r["on"] = False
        self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))
        return self.view()

    # ---- what happens
    def _on_event(self, radio_id, kind, data):
        if self._loop is None or self._known is None or not isinstance(data, dict):
            return
        new = False
        if kind == "node" and radio_id and data.get("node_id"):         # kept up even while the plugin is off, so switching it on greets nobody twice
            new = (radio_id, data["node_id"]) not in self._known
            self._known.add((radio_id, data["node_id"]))
        if not self.running:
            return
        try:
            if kind == "message":
                self._message(radio_id, data)
            elif kind == "node" and radio_id:
                self._node(radio_id, data, new)
            elif kind == "alert":
                if str(data.get("key") or "").startswith("plugin|automation|"):
                    return                                  # an alert one of these rules raised is not the server's: a rule would notify of another rule's alert
                self._match("alert", data.get("radio"), {"node": "", "id": data.get("node_id") or "", "text": "%s: %s" % (data.get("title"), data.get("text"))}, alert=True)
        except Exception:
            pass

    def _name(self, radio_id, node_id):
        n = next((x for x in self.ctx.nodes(radio_id) if x["node_id"] == node_id), None) if node_id else None
        return (n and (n.get("nickname") or n.get("long_name") or n.get("short_name"))) or node_id or ""

    def _message(self, radio_id, m):
        text = (m.get("text") or "").strip()
        if m.get("direction") != "rx" or m.get("emoji") or m.get("relay") or not text or NOT_OURS.match(text) or not m.get("from_id"):
            return
        if m["from_id"] in {r.get("me") for r in self._radios() if r.get("me")}:
            return                                      # sent by another radio of this server: two radios on one mesh would answer each other
        self._match("message", radio_id, {"node": m.get("from_name") or self._name(radio_id, m["from_id"]), "id": m["from_id"], "text": text}, message=m)

    def _node(self, radio_id, n, new=False):
        key, nid = (radio_id, n.get("node_id")), n.get("node_id")
        if not nid:
            return
        facts = {"node": n.get("nickname") or n.get("long_name") or n.get("short_name") or nid, "id": nid, "text": "", "ours": bool(n.get("owned") or n.get("team"))}
        if new:
            self._match("new_node", radio_id, facts)
        b = n.get("battery")
        if b is not None:
            for r in self._rules("battery", radio_id, nid):
                k, below = (r["id"],) + key, r["when"]["below"]
                if b <= below:                          # low: said once, until the level is back a few points above (a level going 20, 21, 20... is one event)
                    if not self._battery.get(k):
                        self._battery[k] = True
                        self._fire(r, radio_id, dict(facts, battery="%d%%" % round(b)))
                elif b >= below + BATTERY_REARM:
                    self._battery[k] = False
        if n.get("lat") is not None and n.get("lon") is not None:
            for a in self.conf()["areas"]:
                d, was = meters(n["lat"], n["lon"], a["lat"], a["lon"]), self._inside.get((key, a["id"]))
                # a position wandering across the edge is not coming and going: between the radius and the band past it, nothing changes
                inside = True if d <= a["radius_m"] else False if (was is None or d > a["radius_m"] + max(AREA_BAND[0], AREA_BAND[1] * a["radius_m"])) else was
                self._inside[(key, a["id"])] = inside
                if was is None or was == inside:
                    continue                            # the first position only says where it is; a change is the event
                for r in self._rules("enter" if inside else "leave", radio_id, nid):
                    if r["when"]["area"] == a["id"]:
                        self._fire(r, radio_id, dict(facts, area=a["name"]))

    def _rules(self, kind, radio_id, node_id=None):
        return [r for r in self.conf()["rules"] if r["on"] and r["when"]["type"] == kind and (not r["when"].get("radio") or r["when"]["radio"] == radio_id)
                and (node_id is None or not r["when"].get("node") or r["when"]["node"] == node_id)]

    # ---- readings (temperature, voltage...): asked for once a minute, as they come with no event of their own
    async def _read_loop(self):
        while self.running:
            try:
                self.read_once()
            except Exception:
                pass
            await asyncio.sleep(READ_EVERY_S)

    def read_once(self, now=None):
        """Look at the readings that came in since the last look, for the reading rules; a rule fires when a node's
        reading crosses its value (the first reading heard counts as a crossing when it is already past it)."""
        rules = [r for r in self.conf()["rules"] if r["on"] and r["when"]["type"] == "reading"]
        if not rules or "metrics:read" not in " ".join(self.ctx.granted()):
            return
        since, self._read_since = self._read_since, (now or time.time())
        rows = sorted(self.ctx.metrics_latest(since=since), key=lambda x: x["t"])
        names = {}
        for row in rows:
            for r in rules:
                w = r["when"]
                if row["key"] != w["key"] or (w.get("radio") and w["radio"] != row["radio_id"]) or (w.get("node") and w["node"] != row["node_id"]):
                    continue
                m = abs(w["value"]) * READING_REARM     # back by this much before a new crossing counts (a reading going 25.1, 24.9, 25.1... is one event)
                past = (lambda v: v < w["value"]) if w["op"] == "below" else (lambda v: v > w["value"])
                back = (lambda v: v >= w["value"] + m) if w["op"] == "below" else (lambda v: v <= w["value"] - m)
                k = (r["id"], row["radio_id"], row["node_id"])
                was = self._readings.get(k)
                if back(row["value"]):
                    self._readings[k] = False
                elif past(row["value"]):
                    self._readings[k] = True
                if past(row["value"]) and not was:
                    if row["radio_id"] not in names:
                        try:
                            names[row["radio_id"]] = {n["node_id"]: n for n in self.ctx.nodes(row["radio_id"])}
                        except Exception:
                            names[row["radio_id"]] = {}
                    n = names[row["radio_id"]].get(row["node_id"]) or {}
                    facts = {"node": n.get("nickname") or n.get("long_name") or n.get("short_name") or row["node_id"], "id": row["node_id"], "text": "",
                             "ours": bool(n.get("owned") or n.get("team")), "value": ("%g" % round(row["value"], 2))}
                    self._fire(r, row["radio_id"], facts)

    # ---- services for other plugins (those that list automation in their manifest's uses)
    def areas(self):
        return self.conf()["areas"]

    def add_area(self, name, lat, lon, radius_m):
        """Add one area; returns it (with its identifier)."""
        with self._conf_lock:
            c = self.conf()
            if len(c["areas"]) >= MAX_AREAS:
                raise AutomationError("There are already %d areas, the most there may be." % MAX_AREAS)
            before = {a["id"] for a in c["areas"]}
            out = self.save({"areas": c["areas"] + [{"name": name, "lat": lat, "lon": lon, "radius_m": radius_m}]})
        return next(a for a in out["areas"] if a["id"] not in before)

    def add_rules(self, rules, by=""):
        """Add rules made ready by another plugin (each checked as one made on the page); returns their identifiers."""
        with self._conf_lock:
            c = self.conf()
            made = [self._rule(dict(r, id=""), c["areas"], c["notify"]) for r in (rules or [])[:10]]
            if len(c["rules"]) + len(made) > MAX_RULES:
                raise AutomationError("There may be at most %d rules, and there are already %d." % (MAX_RULES, len(c["rules"])))
            c["rules"] += made
            self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))
        self.ctx.audit("automation rules added: " + ", ".join(r["name"] for r in made), by or None)
        return [r["id"] for r in made]

    def addresses(self):
        return [{"id": n["id"], "name": n["name"]} for n in self.conf()["notify"]]

    async def notify(self, to, title, text):
        """Send one notification outside, to an address by its identifier. True when the service took it."""
        dest = next((n for n in self.conf()["notify"] if n["id"] == to), None)
        if not dest or self.ctx.dark():
            return False
        return bool(await asyncio.get_running_loop().run_in_executor(None, self._notify, self.ctx.unseal(dest["url"]), str(title)[:80], str(text)[:500]))

    def _matcher(self, w):
        key = (w.get("match") or "text", w.get("contains") or "")
        cache = self.__dict__.setdefault("_matchers", {})
        if key not in cache:
            if len(cache) > 500:
                cache.clear()
            try:
                cache[key] = Matcher(*key)
            except MatchError:
                cache[key] = Matcher("text", key[1])       # saved before the check: matched as plain text
        return cache[key]

    def _match(self, kind, radio_id, facts, message=None, alert=False):
        for r in self._rules(kind, radio_id):
            w = r["when"]
            if message is not None:
                direct = bool(message.get("peer"))
                if (w["where"] == "direct" and not direct) or (w["where"] == "channel" and (direct or message.get("channel") != w.get("channel"))):
                    continue
                caps = self._matcher(w).match(facts["text"])
                if caps is None:
                    continue
                if caps:                                # what a pattern captured: {match}, {1}…, its named groups
                    facts = dict(facts, _caps=caps)
                if w["sender"] and w["sender"].lower() not in ("%s %s" % (facts["node"], facts["id"])).lower():
                    continue
            if alert and r["then"]["type"] == "alert":
                continue                                # an alert that raises an alert would never end
            self._fire(r, radio_id, facts, message)

    def _fire(self, r, radio_id, facts, message=None):
        if r["when"].get("who") == "ours" and r["when"]["type"] != "message" and not facts.get("ours", True):
            return
        now, rest = time.time(), max(MIN_REST_S, r["rest_s"])
        # a rule about nodes or messages rests per node (per sender), so a second node's event inside the rest is not
        # lost while the same node cannot set it off again (two people range testing at once are both answered); on top,
        # the rule as a whole fires at most RULE_BURST times within its rest (a rule about every node cannot burst when
        # many nodes move or write at once). Alert rules rest as a whole.
        per_node = (r["when"]["type"] in PER_NODE or r["when"]["type"] == "message") and facts.get("id")
        key = (r["id"], radio_id, facts["id"]) if per_node else r["id"]
        if now - self._fired.get(key, 0) < rest:
            return
        recent = [t for t in self._burst.get(r["id"], ()) if now - t < rest]
        if len(recent) >= (RULE_BURST if per_node else 1):
            self._burst[r["id"]] = recent
            return
        self._fired[key], self._burst[r["id"]] = now, recent + [now]
        if len(self._fired) > 5000:                     # forget rests long over (one entry per rule and node)
            self._fired = {k: t for k, t in self._fired.items() if now - t < 86400}
        words = {k: v for k, v in dict(facts, time=time.strftime("%H:%M")).items() if k not in ("ours", "_caps") and v not in (None, "")}
        template, mid = r["then"]["text"], (message or {}).get("id")
        caps = facts.get("_caps") or {}
        if caps:                                        # a pattern's captures are this rule's own: put in here, before the shared list
            template = re.sub(r"[{<](\w+)[}>]", lambda m: str(caps[m.group(1)])[:120] if m.group(1) in caps else m.group(0), template)
        try:
            # the one list of variables every message uses (Help, Variables in messages); what the rule itself knows goes first
            text = self.ctx.fill(template, radio=radio_id or None, node=facts.get("id") or None, message=mid if isinstance(mid, int) else None, given=words)["text"][:200]
        except Exception:
            # a MeshFu without that list: the few this plugin always had
            words["radio"] = radio_id or ""
            text = re.sub(r"\{(\w+)\}", lambda m: str(words.get(m.group(1), m.group(0))), template)[:200]
        self._loop.call_soon_threadsafe(lambda: self._loop.create_task(self._do(r, radio_id, text, message)))

    def _note(self, rule, what):
        self.log.append({"t": time.time(), "rule": rule["name"], "what": what})
        del self.log[:-200]

    async def _do(self, r, radio_id, text, message):
        t = r["then"]
        try:
            if t["type"] == "alert":
                self.ctx.alert("rule", text, title=r["name"], radio=radio_id)
                return self._note(r, "alert shown")
            if self.ctx.dark():
                return self._note(r, "not done: MeshFu is dark")
            if t["type"] == "reply":
                await self.ctx.send(radio_id, text, peer=message["from_id"])
                return self._note(r, "answered %s" % (message.get("from_name") or message["from_id"]))
            if t["type"] == "send":
                if not t.get("peer"):
                    self._channel_ok(t["radio"], t["channel"])          # the channel may have been made open since the rule was saved
                await self.ctx.send(t["radio"], text, channel=t.get("channel") or 0, peer=t.get("peer"))
                return self._note(r, "message sent")
            if t["type"] == "notify":
                dest = next((n for n in self.conf()["notify"] if n["id"] == t["to"]), None)
                if not dest:
                    return self._note(r, "not done: the notification address is gone")
                ok = await self._loop.run_in_executor(None, self._notify, self.ctx.unseal(dest["url"]), r["name"], text)
                return self._note(r, "notification sent to %s" % dest["name"] if ok else "the notification to %s was not accepted" % dest["name"])
        except Exception as e:
            self._note(r, "not done: %s" % (str(e)[:120] or e.__class__.__name__))

    def _notify(self, url, title, text):
        if self._notifier:
            return self._notifier(url, title, text)
        import apprise
        a = apprise.Apprise()
        if not a.add(url):
            return False
        with self.ctx.routed():                         # its connections are opened by MeshFu, as network:connect allows
            return bool(a.notify(title="MeshFu: " + title, body=text))

    async def test_notify(self, nid):
        dest = next((n for n in self.conf()["notify"] if n["id"] == nid), None)
        if not dest:
            raise AutomationError("That notification address no longer exists.")
        if self.ctx.dark():
            raise AutomationError("MeshFu is dark: nothing is sent outside.")
        try:
            ok = await asyncio.get_running_loop().run_in_executor(None, self._notify, self.ctx.unseal(dest["url"]), "test", "This is a test notification from MeshFu.")
        except ImportError:
            raise AutomationError("Notifications need the apprise package on the server (pip install apprise).")
        if not ok:
            raise AutomationError("The service did not accept the notification. Check the address.")
        return {"ok": True}


def setup(ctx):
    admin = ctx.need("admin")
    a = Automation(ctx)
    ctx.automation = a                                # for tests
    ctx.on_start(a.start)
    ctx.on_stop(a.stop)
    ctx.offer("areas", lambda: a.areas())
    ctx.offer("add_area", lambda name, lat, lon, radius_m: a.add_area(name, lat, lon, radius_m))
    ctx.offer("add_rules", lambda rules, by="": a.add_rules(rules, by))
    ctx.offer("addresses", lambda: a.addresses())
    ctx.offer("notify", lambda to, title, text: a.notify(to, title, text))

    @ctx.router.get("/api/automation")
    def view(who=admin):
        """Rules, areas, notification addresses (names only), the last things done, and what the page may choose from."""
        return a.view()

    @ctx.router.put("/api/automation")
    def change(body: dict = Body(...), who=admin):
        """Replace the rules, the areas or the notification addresses, whichever are given."""
        try:
            out = a.save(body)
        except AutomationError as e:
            raise HTTPException(400, str(e))
        ctx.audit("automation changed: " + ", ".join(k for k in ("rules", "areas", "notify") if k in body), who.get("name"))
        return out

    @ctx.router.post("/api/automation/match-test")
    def match_test(body: dict = Body(...), who=admin):
        """Try "Containing" on a sample message: {match: text|words|regex, contains, text} -> {matched, captures} or {error}."""
        try:
            caps = Matcher(body.get("match") if body.get("match") in MATCH_MODES else "text", str(body.get("contains") or "")[:200]).match(str(body.get("text") or "")[:2000])
        except MatchError as e:
            return {"error": str(e)}
        return {"matched": caps is not None, "captures": caps or {}}

    @ctx.router.post("/api/automation/notify/{nid}/test")
    async def test(nid: str, who=admin):
        """Send a test notification to one address."""
        try:
            return await a.test_notify(nid)
        except AutomationError as e:
            raise HTTPException(400, str(e))
