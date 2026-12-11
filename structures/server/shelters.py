"""Shelters open now: FEMA's list of open shelters (its ESF#6 Shelter System, kept in step with the American Red Cross's
shelters every morning and checked by FEMA every 20 minutes). Fetched by this plugin when MeshFu is online and an
administrator allowed it (an optional internet:fetch permission for gis.fema.gov), every few hours while the layer is
on the map, and kept here with the time it was fetched, so the last list is still shown, with its age, offline.
Nothing is fetched while MeshFu is dark.

The places that can be opened as shelters are in the place files (kind "shelter", from FEMA's shelter locations);
this is only the ones open now. The contact people's names and numbers are never asked for.
"""
import json, logging, os, threading, time, urllib.parse

log = logging.getLogger("meshfu.plugin.structures")

HOSTS = ("gis.fema.gov",)
SERVICE = "https://gis.fema.gov/arcgis/rest/services/NSS/OpenShelters/FeatureServer/0/query"
FIELDS = ("shelter_id,shelter_name,address,city,state,zip,shelter_status,evacuation_capacity,post_impact_capacity,total_population,"
          "org_name,ada_compliant,pet_accommodations_code,wheelchair_accessible")
EVERY = 4 * 3600         # seconds between two fetches: six times a day at most
RETRY = 15 * 60          # after a failure
MOST = 5000              # shelters kept at most
CREDIT = "FEMA open shelters (FEMA, Mass Care, American Red Cross)"


def _int(v):
    try:
        x = int(float(v))
    except (TypeError, ValueError):
        return None
    return x if x >= 0 else None


def _yes(v):
    return str(v or "").strip().upper() in ("YES", "Y", "TRUE", "1")


def _clean(v, n=120):
    return " ".join(str(v or "").split())[:n]


def age_text(seconds):
    """How long ago, in a few words."""
    s = max(0, int(seconds))
    if s < 90:
        return "just now"
    if s < 5400:
        return "%d min ago" % round(s / 60)
    if s < 2 * 86400:
        return "%d h ago" % round(s / 3600)
    return "%d days ago" % round(s / 86400)


def shelter_of(f):
    """One shelter from the service's answer, or None (no position)."""
    a, g = f.get("attributes") or {}, f.get("geometry") or {}
    try:
        lon, lat = float(g.get("x")), float(g.get("y"))
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    town = " ".join(x for x in (_clean(a.get("city"), 60), _clean(a.get("state"), 4), _clean(a.get("zip"), 10)) if x)
    return {"id": _clean(a.get("shelter_id"), 20), "name": _clean(a.get("shelter_name")) or "Shelter", "lat": round(lat, 6), "lon": round(lon, 6),
            "address": ", ".join(x for x in (_clean(a.get("address")), town) if x), "status": _clean(a.get("shelter_status"), 20).upper(),
            "people": _int(a.get("total_population")), "capacity": _int(a.get("evacuation_capacity")) or _int(a.get("post_impact_capacity")),
            "wheelchair": _yes(a.get("wheelchair_accessible")) or _yes(a.get("ada_compliant")), "pets": _clean(a.get("pet_accommodations_code"), 40),
            "org": _clean(a.get("org_name"), 80)}


class OpenShelters:
    def __init__(self, ctx, allowed, path=None):
        self.ctx, self.allowed = ctx, allowed           # allowed(host) -> bool
        self.path = path or os.path.join(ctx.data_dir, "open-shelters.json")
        self.lock = threading.Lock()
        self.busy, self.tried, self.error = False, 0.0, ""
        self.on_new = None                              # called after a new list is kept (the layer's attribution names its time)
        self.list, self.at = [], 0.0
        try:
            with open(self.path, encoding="utf-8") as fh:
                kept = json.load(fh)
            self.list, self.at = list(kept.get("shelters") or [])[:MOST], float(kept.get("at") or 0)
        except (OSError, ValueError, TypeError):
            pass

    def can(self):
        return all(self.allowed(h) for h in HOSTS)

    def status(self, now=None):
        now = now or time.time()
        with self.lock:
            return {"count": len(self.list), "at": self.at or None, "age": (now - self.at) if self.at else None, "busy": self.busy,
                    "error": self.error, "can": self.can(), "dark": self.ctx.dark()}

    def credit(self):
        with self.lock:
            at = self.at
        return CREDIT + (", fetched " + time.strftime("%Y-%m-%d %H:%M", time.localtime(at)) if at else ", not fetched yet")

    # ---- fetching (on a thread)
    def refresh(self, force=False, wait=False, done=None):
        """Fetch the list again if it is older than EVERY (or force), unless MeshFu is dark or it isn't allowed."""
        if self.ctx.dark() or not self.can():
            return False
        now = time.time()
        with self.lock:
            if self.busy or (not force and (now - self.at < EVERY or now - self.tried < RETRY)):
                return False
            self.busy, self.tried = True, now
        t = threading.Thread(target=self._fetch, args=(done,), daemon=True)
        t.start()
        if wait:
            t.join(60)
        return True

    def _fetch(self, done=None):
        try:
            got, offset = [], 0
            while len(got) < MOST:
                q = urllib.parse.urlencode({"where": "1=1", "outFields": FIELDS, "returnGeometry": "true", "outSR": 4326, "orderByFields": "shelter_id",
                                            "resultOffset": offset, "resultRecordCount": 2000, "f": "json"})
                status, _h, body = self.ctx.fetch(SERVICE + "?" + q, timeout=30)
                if status != 200:
                    raise RuntimeError("HTTP %s" % status)
                d = json.loads(body)
                if d.get("error"):
                    raise RuntimeError(str((d["error"] or {}).get("message") or d["error"])[:120])
                feats = d.get("features") or []
                got += [s for s in (shelter_of(f) for f in feats) if s and s["status"] in ("", "OPEN")]
                if not feats or not d.get("exceededTransferLimit"):
                    break
                offset += len(feats)
            at = time.time()
            with self.lock:
                self.list, self.at, self.error = got[:MOST], at, ""
            tmp = self.path + ".part"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"at": at, "shelters": got[:MOST]}, fh)
            os.replace(tmp, self.path)
            then = done or self.on_new
            if then:
                then()
        except Exception as e:                          # a service down or a refusal: said on the page and in the log, tried again later
            with self.lock:
                self.error = str(e)[:160] or e.__class__.__name__
            log.warning("open shelters: %s", self.error)
        finally:
            with self.lock:
                self.busy = False

    # ---- the map layer
    def lines(self, s, now):
        with self.lock:
            at = self.at
        out = ["Open now, as FEMA listed it %s." % age_text(now - at) if at else "Open now."]
        if s.get("people") is not None:
            here = "1 person here" if s["people"] == 1 else "%d people here" % s["people"]
            out.append("%s, room for %d." % (here, s["capacity"]) if s.get("capacity") else here + ".")
        elif s.get("capacity"):
            out.append("Room for %d people." % s["capacity"])
        if s.get("wheelchair"):
            out.append("Wheelchair accessible.")
        if s.get("pets"):
            out.append("Pets: %s." % s["pets"].rstrip("."))
        if s.get("org"):
            out.append("Run by %s." % s["org"].rstrip("."))
        if self.ctx.dark():
            out.append("MeshFu is dark, so this list is not being refreshed.")
        elif at and now - at > 2 * EVERY:
            out.append("This list may be out of date: it is refreshed when MeshFu is online.")
        out.append("Source: FEMA open shelters (FEMA, Mass Care, American Red Cross)")
        return out

    def layer(self, view, color):
        self.refresh()
        if not view:
            return {"type": "FeatureCollection", "features": []}
        w, s_, e, n = view
        now = time.time()
        with self.lock:
            here = [s for s in self.list if s_ <= s["lat"] <= n and w <= s["lon"] <= e]
        feats = []
        for s in here[:2000]:
            props = {"title": s["name"], "lines": self.lines(s, now), "color": color, "kind": "open_shelter"}
            if s.get("address"):
                props["address"] = s["address"]
            feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [s["lon"], s["lat"]]}, "properties": props})
        return {"type": "FeatureCollection", "features": feats}
