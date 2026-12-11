"""Power forecast: each solar node's battery tonight, from its own readings and the sun.

For every node that reports a battery level:
- how fast it drains at night: a straight line fitted through its readings taken while the sun was well down (more
  than 6 degrees below the horizon) over the last three nights, in percent an hour;
- whether it charges by day: a rise of at least 5 points while the sun was up, on one of the last three days;
- how much it will have when the sun is useful again (15 degrees up): the reading now, less the drain for the hours
  until then. Any charge still to come this afternoon is left out, so the figure errs low;
- with the Weather plugin on, tomorrow's sunshine (Open-Meteo's daily shortwave radiation) beside the last days'.

Sun heights come from NOAA's "General Solar Position Calculations" (fractional year, equation of time and declination
as Fourier series). A forecast for planning: a node's real use and panel are not known.
"""
import math, time

DARK_SUN, USEFUL_SUN = -6.0, 15.0           # degrees: night for draining, and the sun high enough to charge
DARK_AT, LOW_AT = 5.0, 20.0                 # percent left at sunrise: likely to go dark; low
RAD = math.pi / 180


def sun_height(lat, lon, t):
    """The sun's height above the horizon in degrees at a place and a Unix time (NOAA)."""
    g = time.gmtime(t)
    leap = (g.tm_year % 4 == 0 and g.tm_year % 100 != 0) or g.tm_year % 400 == 0
    hour = g.tm_hour + g.tm_min / 60 + g.tm_sec / 3600
    y = 2 * math.pi / (366 if leap else 365) * (g.tm_yday - 1 + (hour - 12) / 24)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(y) - 0.032077 * math.sin(y) - 0.014615 * math.cos(2 * y) - 0.040849 * math.sin(2 * y))
    decl = (0.006918 - 0.399912 * math.cos(y) + 0.070257 * math.sin(y) - 0.006758 * math.cos(2 * y) + 0.000907 * math.sin(2 * y)
            - 0.002697 * math.cos(3 * y) + 0.00148 * math.sin(3 * y))
    tst = hour * 60 + eqtime + 4 * lon
    ha = (tst / 4 - 180) * RAD
    cz = math.sin(lat * RAD) * math.sin(decl) + math.cos(lat * RAD) * math.cos(decl) * math.cos(ha)
    return 90 - math.acos(max(-1.0, min(1.0, cz))) / RAD


def next_useful_sun(lat, lon, now, step=600):
    """When the sun is next at least USEFUL_SUN high (now, if it already is), within two days; None near the poles."""
    for i in range(0, 2 * 86400 // step):
        t = now + i * step
        if sun_height(lat, lon, t) >= USEFUL_SUN:
            return t
    return None


def fit(points):
    """Slope of a straight line through (t, v) points, in v per hour; None for fewer than four points or under an hour."""
    if len(points) < 4 or points[-1][0] - points[0][0] < 3600:
        return None
    n = len(points)
    mt, mv = sum(p[0] for p in points) / n, sum(p[1] for p in points) / n
    den = sum((p[0] - mt) ** 2 for p in points)
    return sum((p[0] - mt) * (p[1] - mv) for p in points) / den * 3600 if den else None


def nights(points, lat, lon):
    """The readings split into nights (runs taken while the sun was below DARK_SUN)."""
    out, run = [], []
    for t, v in points:
        if sun_height(lat, lon, t) < DARK_SUN:
            run.append((t, v))
        elif run:
            out.append(run)
            run = []
    if run:
        out.append(run)
    return out


def charges(points, lat, lon, rise=5.0):
    """Whether the battery rose by `rise` points or more while the sun was up, on any day in the readings."""
    day = []
    for t, v in points + [(None, None)]:
        if t is not None and sun_height(lat, lon, t) > 0:
            day.append(v)
            continue
        if day and max(day) - min(day[: max(1, day.index(max(day)) + 1)]) >= rise:
            return True
        day = []
    return False


def forecast(points, lat, lon, now=None):
    """One node: {battery, drain_per_h, charges, useful_at, hours, at_sunrise, state} from its battery readings
    [(t, percent)] over the last days. state: dark (likely to go dark before the sun is useful), low, ok or unknown."""
    now = now or time.time()
    points = sorted((float(t), float(v)) for t, v in points if v is not None)
    if not points:
        return {"state": "unknown", "why": "no_readings"}
    battery = points[-1][1]
    out = {"battery": round(battery, 1), "reading_t": points[-1][0], "state": "unknown"}
    if lat is None or lon is None:
        out["why"] = "no_position"
        return out
    slopes = [s for s in (fit(n) for n in nights(points, lat, lon)) if s is not None]
    drain = -sum(slopes) / len(slopes) if slopes else None
    out["charges"] = charges(points, lat, lon)
    out["drain_per_h"] = round(drain, 2) if drain is not None else None
    useful = next_useful_sun(lat, lon, now)
    out["useful_at"] = useful
    if drain is None:
        out["why"] = "no_night"
        return out
    if useful is None:
        out["why"] = "polar"
        return out
    hours = max(0.0, (useful - now) / 3600)
    left = battery - max(0.0, drain) * hours
    out.update(hours=round(hours, 1), at_sunrise=round(max(0.0, left), 1), state="dark" if left <= DARK_AT else "low" if left <= LOW_AT else "ok")
    if left <= 0 and drain > 0:
        out["dark_at"] = now + battery / drain * 3600
    return out


def tomorrow(solar):
    """Tomorrow's sunshine as a share of the last three days', from the Weather plugin's answer; None if not known."""
    days = [d for d in (solar or {}).get("days") or [] if d.get("mj_m2") is not None]
    if len(days) < 5:
        return None
    today = time.strftime("%Y-%m-%d", time.localtime())
    idx = next((i for i, d in enumerate(days) if d["date"] == today), 3)
    past = [d["mj_m2"] for d in days[max(0, idx - 3):idx]]
    if idx + 1 >= len(days) or not past or not sum(past):
        return None
    nxt = days[idx + 1]["mj_m2"]
    return {"date": days[idx + 1]["date"], "mj_m2": nxt, "share": round(nxt / (sum(past) / len(past)), 2)}
