"""Telemetry: what nodes report about themselves, across the fleet and over time. Uses only ctx (interface version 2)."""
import re, time

from fastapi import HTTPException, Response

UNITS = {"battery": "%", "voltage": "V", "channel_utilization": "%", "air_util_tx": "%", "temperature": "°C", "relative_humidity": "%",
         "barometric_pressure": "hPa", "snr": "dB", "rssi": "dBm", "noise_floor": "dBm", "current": "mA", "lux": "lx", "uptime_seconds": "s",
         "gas_resistance": "MΩ", "wind_speed": "m/s", "wind_direction": "°", "wind_gust": "m/s", "rain_total": "mm", "rain_rate": "mm/h",
         "tire_pressure": "kPa", "soil_moisture": "%", "co2": "ppm", "pm2_5": "µg/m³", "pm10": "µg/m³", "depth": "cm", "power": "W", "setpoint": "°C"}


def unit(key):
    """The unit of one kind of reading; a sensor's second probe (temperature_2) has the first one's."""
    return UNITS.get(key) or UNITS.get(re.sub(r"_\d$", "", key), "")


def setup(ctx):
    viewer = ctx.need("viewer")

    def names(rid):
        return {n["node_id"]: n.get("nickname") or n.get("long_name") or n.get("short_name") or n["node_id"] for n in ctx.nodes(rid)}

    def labels():
        return {r["id"]: r.get("label") or r["id"] for r in ctx.radios()}

    @ctx.router.get("/api/telemetry")
    def latest(radio: str = "", days: float = 7, who=viewer):
        """The newest reading of every kind from every node heard in the last days."""
        since, rows, keys, named, lab = time.time() - max(0.04, min(90, days)) * 86400, {}, {}, {}, labels()
        for m in ctx.metrics_latest(radio or None, since):
            rid = m["radio_id"]
            if rid not in named:
                named[rid] = names(rid)
            row = rows.setdefault((rid, m["node_id"]), {"radio_id": rid, "radio": lab.get(rid, rid), "node_id": m["node_id"],
                                                        "name": named[rid].get(m["node_id"], m["node_id"]), "t": 0, "values": {}})
            row["values"][m["key"]], row["t"] = {"v": m["value"], "t": m["t"]}, max(row["t"], m["t"])
            keys[m["key"]] = keys.get(m["key"], 0) + 1
        return {"nodes": sorted(rows.values(), key=lambda x: -x["t"]),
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
            rows = ["time_utc,radio,node,name,%s" % key] + ["%s,%s,%s,%s,%s" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(p[0])), l["radio_id"], l["node_id"],
                                                                             '"%s"' % l["name"].replace('"', "'"), p[1]) for l in out for p in l["points"]]
            return Response("\n".join(rows) + "\n", media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="telemetry-%s.csv"' % key})
        return {"key": key, "unit": unit(key), "step_s": step, "lines": out}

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
