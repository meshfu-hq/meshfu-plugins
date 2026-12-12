"""Stream gauges: where they are comes from the place files (kind "gauge", each with its ids: "usgs:USGS-01135500",
"nws:ARLV1", "wsc:01AD003"); their latest readings are fetched when MeshFu is online and an administrator allowed it
(an optional internet:fetch permission for the three services), for the gauges in view, and kept for a while.
Nothing is fetched while MeshFu is dark.

  - USGS (api.waterdata.usgs.gov, the service that replaces Water Services): latest gauge height (00065) and flow (00060).
  - NOAA's National Water Prediction Service (api.water.noaa.gov): the stage and flood category at NWS forecast gauges,
    and the stages at which each flood category begins.
  - Water Survey of Canada (api.weather.gc.ca): latest level and discharge. Data Source: Environment and Climate Change
    Canada.
"""
import datetime, json, logging, threading, time, urllib.parse

log = logging.getLogger("meshfu.plugin.structures")

HOSTS = ("api.waterdata.usgs.gov", "api.water.noaa.gov", "api.weather.gc.ca")
USGS = "https://api.waterdata.usgs.gov/ogcapi/v1/collections/latest-continuous/items"
NWPS = "https://api.water.noaa.gov/nwps/v1/gauges"
WSC = "https://api.weather.gc.ca/collections/hydrometric-realtime/items"
FRESH = 600              # seconds a reading is kept before it is asked for again
FLOOD_FRESH = 86400      # flood stages change rarely
RETRY = 300              # seconds a service that failed is left alone before it is asked again
MOST = 40                # gauges asked about at once
UNITS = {"ft^3/s": "ft³/s", "m^3/s": "m³/s"}
CATEGORY = {"no_flooding": "No flooding (NWS).", "action": "Action stage reached (NWS).", "minor": "Minor flooding (NWS).",
            "moderate": "Moderate flooding (NWS).", "major": "Major flooding (NWS)."}
BEGINS = {"action": "Action stage begins at {0} {1}.", "minor": "Minor flooding begins at {0} {1}.",
          "moderate": "Moderate flooding begins at {0} {1}.", "major": "Major flooding begins at {0} {1}."}


def ids(ref):
    """{"usgs": ..., "nws": ..., "wsc": ...} from a place's ref ("usgs:USGS-01135500 nws:ARLV1")."""
    out = {}
    for part in str(ref or "").split():
        k, _, v = part.partition(":")
        if k in ("usgs", "nws", "wsc") and v:
            out[k] = v
    return out


def _age(t, now):
    """Minutes or hours since an ISO time, or None."""
    try:
        when = datetime.datetime.fromisoformat(str(t).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None
    return max(0, now - when)


def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if x <= -999 else x


def _fmt(x):
    return ("%.2f" % x).rstrip("0").rstrip(".") if abs(x) < 100 else "{:,.0f}".format(x)


def reading_lines(rd, now):
    """A reading as whole sentences for the popup."""
    lines = []
    # USGS's and the Water Survey's gauge height and flow; then NOAA's own stage at its forecast point with the stages at
    # which flooding begins, all on NOAA's datum (it can differ from the gauge height's: never compared with it)
    for key, label in (("level", "Water level"), ("flow", "Flow rate"), ("nws_stage", "NWS forecast point stage")):
        v = rd.get(key)
        if not v:
            continue
        val, unit, t = v
        age = _age(t, now)
        unit = UNITS.get(unit, unit)
        if age is None:
            lines.append("%s %s %s." % (label, _fmt(val), unit))
        elif age < 5400:
            lines.append("%s %s %s, %d min ago." % (label, _fmt(val), unit, round(age / 60)))
        else:
            lines.append("%s %s %s, %d h ago." % (label, _fmt(val), unit, round(age / 3600)))
    if rd.get("category") in CATEGORY:
        lines.append(CATEGORY[rd["category"]])
    if rd.get("nws_stage"):
        for cat in ("action", "minor", "moderate", "major"):
            st = (rd.get("stages") or {}).get(cat)
            if st is not None:
                lines.append(BEGINS[cat].replace("{0}", _fmt(st)).replace("{1}", rd.get("stage_unit") or "ft"))
                break                                   # the first one reached is the one to watch
    if rd.get("provisional"):
        lines.append("Provisional data, subject to revision.")
    return lines


class Gauges:
    def __init__(self, ctx, allowed):
        self.ctx, self.allowed = ctx, allowed           # allowed(host) -> bool
        self.lock = threading.Lock()
        self.readings, self.stages, self.busy = {}, {}, False
        self.failed = {}                                # service -> when it last failed

    def can(self):
        return all(self.allowed(h) for h in HOSTS)

    def lines(self, ref, now=None):
        """The popup's lines for a gauge, from what is kept here."""
        now = now or time.time()
        g = ids(ref)
        rd, fetched, failed = {}, False, False
        with self.lock:
            for k in ("usgs", "wsc", "nws"):
                got = self.readings.get((k, g.get(k)))
                failed = failed or (k in g and now - self.failed.get(k, 0) < RETRY)
                if got:
                    fetched = True                      # asked and answered, even when the answer held no reading
                    for f, v in got[1].items():
                        rd.setdefault(f, v)
            st = self.stages.get(g.get("nws"))
            if st:
                rd.setdefault("stages", st[1].get("stages"))
                rd.setdefault("stage_unit", st[1].get("unit"))
        out = reading_lines(rd, now)
        if not out:
            if self.ctx.dark():
                out = ["MeshFu is dark, so no readings are fetched."]
            elif not self.can():
                out = ["Readings come when Places may reach the gauge services (Plugin manager, Places, Permissions…)."]
            elif fetched:
                out = ["No current reading."]
            elif failed:
                out = ["The latest reading couldn't be fetched. MeshFu tries again in a few minutes."]
            else:
                out = ["The latest reading is being fetched."]
        return out

    # ---- fetching (on a thread; the map asks again and sees what arrived)
    def refresh(self, rows, view):
        if self.ctx.dark() or not self.can():
            return
        now = time.time()
        with self.lock:
            if self.busy:
                return
            stale = lambda key: (now - self.readings.get(key, (0,))[0]) > FRESH
            want = {k: [] for k in ("usgs", "nws", "wsc")}
            for r in rows:
                for k, v in ids(r.get("ref")).items():
                    if now - self.failed.get(k, 0) < RETRY:   # a service that just failed: not asked at every map move
                        continue
                    if stale((k, v)) and len(want[k]) < MOST:
                        want[k].append(v)
            if not any(want.values()):
                return
            self.busy = True
        threading.Thread(target=self._fetch, args=(want, view), daemon=True).start()

    def _json(self, url):
        status, _h, body = self.ctx.fetch(url, timeout=30)
        if status != 200:
            raise RuntimeError("HTTP %s" % status)
        return json.loads(body)

    def _fetch(self, want, view):
        # each service on its own: one down doesn't keep the others' readings from coming
        jobs = (("usgs", lambda: self._usgs(want["usgs"])), ("nws", lambda: self._nws(want["nws"], view)),
                ("wsc", lambda: [self._wsc(sid) for sid in want["wsc"][:20]]))
        try:
            for k, job in jobs:
                if not want[k]:
                    continue
                try:
                    job()
                except Exception as e:                  # a service down or a refusal: said in the log, tried again after RETRY
                    with self.lock:
                        self.failed[k] = time.time()
                    log.warning("stream gauge readings (%s): %s", k, str(e)[:160] or e.__class__.__name__)
        finally:
            with self.lock:
                self.busy = False

    def _keep(self, kind, key, values):
        with self.lock:
            self.readings[(kind, key)] = (time.time(), values)

    def _usgs(self, sites):
        q = urllib.parse.urlencode({"f": "json", "monitoring_location_id": ",".join(sites), "parameter_code": "00065,00060", "limit": 500,
                                    "properties": "monitoring_location_id,parameter_code,time,value,unit_of_measure,approval_status"})
        got = {s: {} for s in sites}
        for f in self._json(USGS + "?" + q).get("features") or []:
            p = f.get("properties") or {}
            site, val = p.get("monitoring_location_id"), _num(p.get("value"))
            if site not in got or val is None:
                continue
            field = "level" if p.get("parameter_code") == "00065" else "flow"
            got[site][field] = (val, p.get("unit_of_measure") or "", p.get("time"))
            if str(p.get("approval_status") or "").lower().startswith("prov"):
                got[site]["provisional"] = True
        for site, values in got.items():
            self._keep("usgs", site, values)

    def _nws(self, lids, view):
        w, s, e, n = view
        q = urllib.parse.urlencode({"bbox.xmin": w, "bbox.ymin": s, "bbox.xmax": e, "bbox.ymax": n, "srid": "EPSG_4326"})
        data = self._json(NWPS + "?" + q)
        listed = {str(g.get("lid") or "").upper(): g for g in (data.get("gauges", data) if isinstance(data, dict) else data) or []}
        for lid in lids:
            g = listed.get(lid.upper())
            values = {}
            if g:
                obs = (g.get("status") or {}).get("observed") or {}
                stage, flow = _num(obs.get("primary")), _num(obs.get("secondary"))
                if stage is not None:
                    values["nws_stage"] = (stage, obs.get("primaryUnit") or "ft", obs.get("validTime"))
                if flow is not None and obs.get("secondaryUnit") == "kcfs":
                    values["flow"] = (flow * 1000, "ft^3/s", obs.get("validTime"))
                if obs.get("floodCategory") in CATEGORY:
                    values["category"] = obs["floodCategory"]
            self._keep("nws", lid, values)
            with self.lock:
                known = self.stages.get(lid)
            if not known or time.time() - known[0] > FLOOD_FRESH:
                try:
                    d = self._json(NWPS + "/" + urllib.parse.quote(lid))
                    fl = d.get("flood") or {}
                    stages = {c: _num((fl.get("categories") or {}).get(c, {}).get("stage")) for c in ("action", "minor", "moderate", "major")}
                    with self.lock:
                        self.stages[lid] = (time.time(), {"stages": {c: v for c, v in stages.items() if v is not None}, "unit": fl.get("stageUnits") or "ft"})
                except Exception:
                    with self.lock:
                        self.stages[lid] = (time.time(), {"stages": {}, "unit": "ft"})

    def _wsc(self, sid):
        q = urllib.parse.urlencode({"f": "json", "STATION_NUMBER": sid, "sortby": "-DATETIME", "limit": 1})
        feats = self._json(WSC + "?" + q).get("features") or []
        values = {}
        if feats:
            p = feats[0].get("properties") or {}
            if _num(p.get("LEVEL")) is not None:
                values["level"] = (_num(p["LEVEL"]), "m", p.get("DATETIME"))
            if _num(p.get("DISCHARGE")) is not None:
                values["flow"] = (_num(p["DISCHARGE"]), "m^3/s", p.get("DATETIME"))
            values["provisional"] = True                # real-time data, not yet reviewed
        self._keep("wsc", sid, values)

    # ---- the map layer
    def layer(self, rows, view, color):
        self.refresh(rows, view)
        now = time.time()
        feats = []
        for r in rows:
            lines = [r["label"] or "Stream gauge"]
            if r["note"]:
                lines.append(r["note"])
            lines += self.lines(r.get("ref"), now)
            lines.append("Source: %s" % (r["src_name"] + (", " + r["as_of"] if r["as_of"] else "")))
            props = {"title": r["name"] or "Stream gauge", "lines": lines, "color": color, "kind": "gauge"}
            if r["website"]:
                props["website"] = r["website"]
            feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [round(r["lon"], 6), round(r["lat"], 6)]}, "properties": props})
        return {"type": "FeatureCollection", "features": feats}
