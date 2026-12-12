"""Telemetry: what nodes report about themselves, across the fleet and over time. Uses only ctx (interface version 2)."""
import csv, io, re, time

from fastapi import HTTPException, Response

from . import power as P

UNITS = {"battery": "%", "voltage": "V", "channel_utilization": "%", "air_util_tx": "%", "temperature": "°C", "relative_humidity": "%",
         "barometric_pressure": "hPa", "snr": "dB", "rssi": "dBm", "noise_floor": "dBm", "current": "mA", "lux": "lx", "uptime_seconds": "s",
         "gas_resistance": "MΩ", "wind_speed": "m/s", "wind_direction": "°", "wind_gust": "m/s", "rain_total": "mm", "rain_rate": "mm/h",
         "tire_pressure": "kPa", "soil_moisture": "%", "co2": "ppm", "pm2_5": "µg/m³", "pm10": "µg/m³", "depth": "cm", "power": "W", "setpoint": "°C"}


def cell(text):
    """A text for the CSV file: names are chosen by anyone on the mesh, and a spreadsheet runs a cell that starts with
    = + - @ as a formula, so such a text gets an apostrophe in front."""
    text = str(text)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def unit(key):
    """The unit of one kind of reading; a sensor's second probe (temperature_2) has the first one's."""
    return UNITS.get(key) or UNITS.get(re.sub(r"_\d$", "", key), "")


def setup(ctx):
    viewer = ctx.need("viewer")

    def names(rid):
        return {n["node_id"]: n.get("nickname") or n.get("long_name") or n.get("short_name") or n["node_id"] for n in ctx.nodes(rid)}

    def marks(rid):
        """{node id: (one of ours, on the team)}, as the nodes are labeled in MeshFu."""
        return {n["node_id"]: (bool(n.get("owned")), bool(n.get("team"))) for n in ctx.nodes(rid)}

    def channels_of(rids):
        """The channels of those radios with the nodes heard on each, for showing readings by channel."""
        out = []
        for rid in rids:
            try:
                rows = ctx.channels(rid) or []
            except Exception:
                continue                                # a radio whose channels are not known here
            for c in rows:
                if c.get("used") is False:
                    continue
                try:
                    members = ctx.channel_members(rid, c.get("index") or 0)
                except Exception:
                    members = []
                if members:
                    out.append({"radio_id": rid, "index": c.get("index") or 0, "name": c.get("name") or c.get("title") or ("Channel %d" % (c.get("index") or 0)), "members": members})
        return out

    def labels():
        return {r["id"]: r.get("label") or r["id"] for r in ctx.radios()}

    @ctx.router.get("/api/telemetry")
    def latest(radio: str = "", days: float = 7, who=viewer):
        """The newest reading of every kind from every node heard in the last days. Each node says whether it is
        labeled one of ours (owned) or on the team; channels lists each radio's channels with the nodes heard on
        them, so the page can show the readings of a channel's nodes."""
        since, rows, keys, named, marked, lab = time.time() - max(0.04, min(90, days)) * 86400, {}, {}, {}, {}, labels()
        for m in ctx.metrics_latest(radio or None, since):
            rid = m["radio_id"]
            if rid not in named:
                named[rid], marked[rid] = names(rid), marks(rid)
            owned, team = marked[rid].get(m["node_id"], (False, False))
            row = rows.setdefault((rid, m["node_id"]), {"radio_id": rid, "radio": lab.get(rid, rid), "node_id": m["node_id"],
                                                        "name": named[rid].get(m["node_id"], m["node_id"]), "owned": owned, "team": team, "t": 0, "values": {}})
            row["values"][m["key"]], row["t"] = {"v": m["value"], "t": m["t"]}, max(row["t"], m["t"])
            keys[m["key"]] = keys.get(m["key"], 0) + 1
        chans = [dict(c, radio=lab.get(c["radio_id"], c["radio_id"])) for c in channels_of(sorted(named))]
        return {"nodes": sorted(rows.values(), key=lambda x: -x["t"]), "channels": chans,
                "keys": [{"key": k, "nodes": n, "unit": unit(k)} for k, n in sorted(keys.items(), key=lambda kv: -kv[1])]}

    @ctx.router.get("/api/telemetry/series")
    def series(key: str, hours: float = 24, radio: str = "", nodes: str = "", format: str = "", who=viewer):
        """One kind of reading over time, one line for each node (averaged into at most about 300 steps)."""
        if not re.fullmatch(r"[a-z0-9_]{1,40}", key):
            raise HTTPException(400, "That is not a kind of reading.")
        hours = max(1, min(24 * 90, hours))
        since, step = time.time() - hours * 3600, max(60, int(hours * 3600 / 300))
        want = [n for n in nodes.split(",") if n][:40]
        lines, named = {}, {}
        for m in ctx.metrics_series(key, since, step, radio or None, want):
            if m["radio_id"] not in named:
                named[m["radio_id"]] = names(m["radio_id"])
            k = (m["radio_id"], m["node_id"])
            lines.setdefault(k, {"radio_id": k[0], "node_id": k[1], "name": named[k[0]].get(k[1], k[1]), "points": []})["points"].append([m["b"], round(m["v"], 3)])
        out = sorted(lines.values(), key=lambda x: -len(x["points"]))[:40 if want else 12]
        if format == "csv":
            buf = io.StringIO(newline="")
            w = csv.writer(buf, lineterminator="\n")
            w.writerow(["time_utc", "radio", "node", "name", key])
            for l in out:
                text = [cell(l["radio_id"]), cell(l["node_id"]), cell(l["name"])]
                w.writerows([time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(p[0]))] + text + [p[1]] for p in l["points"])
            return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="telemetry-%s.csv"' % key})
        return {"key": key, "unit": unit(key), "step_s": step, "lines": out}

    def where():
        """Rough node positions (with the optional positions permission) and the home base (with location), for sun times."""
        nodes, home = {}, None
        try:
            for r in ctx.radios():
                for n in ctx.nodes(r["id"]):
                    if n.get("lat") is not None:
                        nodes[(r["id"], n["node_id"])] = (n["lat"], n["lon"])
        except Exception:
            pass
        try:
            fix = ctx.location()
            home = (fix["lat"], fix["lon"]) if fix else None
        except Exception:
            home = None
        return nodes, home

    @ctx.router.get("/api/telemetry/power")
    def power(who=viewer):
        """Each node's battery tonight: its night drain, whether it charges by day, what is likely left when the sun is
        useful again, and tomorrow's sunshine where the Weather plugin is on (services: weather.solar)."""
        now, out, lab, named, sunny = time.time(), [], labels(), {}, {}
        latest = [m for m in ctx.metrics_latest(None, now - 6 * 3600) if m["key"] == "battery"]
        spots, home = where()
        wanted = {}
        for m in latest:
            wanted.setdefault(m["radio_id"], []).append(m["node_id"])
        series = {}
        for rid, ids in wanted.items():
            for i in range(0, len(ids), 40):                         # ctx gives the series of at most 40 nodes a call
                for row in ctx.metrics_series("battery", now - 72 * 3600, 1200, rid, ids[i:i + 40]):
                    series.setdefault((rid, row["node_id"]), []).append((row["b"], row["v"]))
        weather = ctx.has("weather")
        for m in latest:
            rid, nid = m["radio_id"], m["node_id"]
            if rid not in named:
                named[rid] = names(rid)
            pos, home_used = spots.get((rid, nid)), False
            if pos is None and home:
                pos, home_used = home, True
            row = {"radio_id": rid, "radio": lab.get(rid, rid), "node_id": nid, "name": named[rid].get(nid, nid), "position": "node" if not home_used and pos else "home" if pos else None}
            if m["value"] > 100:                                     # Meshtastic reports 101 for a node on outside power
                row.update(state="powered", battery=None)
            else:
                row.update(P.forecast(series.get((rid, nid), [(m["t"], m["value"])]), *(pos or (None, None)), now=now))
            if weather and pos:
                key = (round(pos[0] * 2) / 2, round(pos[1] * 2) / 2)          # one question for each half-degree square
                if key not in sunny:
                    try:
                        sunny[key] = P.tomorrow(ctx.use("weather.solar", lat=pos[0], lon=pos[1]))
                    except Exception:
                        sunny[key] = None
                row["tomorrow"] = sunny[key]
            out.append(row)
        order = {"dark": 0, "low": 1, "ok": 2, "unknown": 3, "powered": 4}
        out.sort(key=lambda r: (order.get(r["state"], 5), r.get("at_sunrise") if r.get("at_sunrise") is not None else 999))
        return {"nodes": out, "weather": weather, "t": now, "sun_needed": P.USEFUL_SUN, "dark_below": P.DARK_AT, "low_below": P.LOW_AT}

    @ctx.router.get("/api/telemetry/prometheus")
    def prometheus(who=viewer):
        """The newest readings (at most an hour old) in the Prometheus text format, for Grafana and the like."""
        esc = lambda v: str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
        out, named = ["# HELP meshfu_reading The newest reading of one kind from one mesh node.", "# TYPE meshfu_reading gauge"], {}
        for m in ctx.metrics_latest(None, time.time() - 3600):
            if m["radio_id"] not in named:
                named[m["radio_id"]] = names(m["radio_id"])
            out.append('meshfu_reading{radio="%s",node="%s",name="%s",kind="%s"} %s %d' % (esc(m["radio_id"]), esc(m["node_id"]), esc(named[m["radio_id"]].get(m["node_id"], m["node_id"])),
                                                                                          esc(m["key"]), m["value"], m["t"] * 1000))
        return Response("\n".join(out) + "\n", media_type="text/plain; version=0.0.4")
