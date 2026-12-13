"""The Tracks to TAK plugin: people on TAK devices connected to this server see, as moving markers on their maps, what
MeshFu already tracks that is not a mesh node of theirs: aircraft, ships, APRS stations and satellite trackers.
Uses only ctx (interface version 2).

Aircraft and ships   the nodes of the radios of the Aircraft and ships plugin (ADS-B, AIS)
APRS stations        the nodes of the radios of the APRS plugin
Trackers             KML or GeoJSON feeds an administrator adds by address (the share feed of a satellite messenger,
                     for example), fetched through MeshFu at the interval the administrator sets

Every source has its own switch and all of them start off: enabling the plugin reads, fetches and shows nothing.
Types are honest: aircraft, ships, stations and trackers are neutral, never friendly and never hostile; only a
tracker feed an administrator marks as "ours" is shown as friendly. MeshFu's own mesh nodes are shown to TAK devices
by MeshFu itself and are not repeated here. What is shown and when is in tracks.py, the types and words in kinds.py,
the reading of feeds in feeds.py.
"""
from fastapi import Body, HTTPException

from . import tracks as T


def setup(ctx):
    viewer, admin = ctx.need("viewer"), ctx.need("admin")
    tracks = T.Tracks(ctx)
    ctx.tracks = tracks                              # for tests
    ctx.on_start(tracks.start)
    ctx.on_stop(tracks.stop)

    def job(fn, *args):
        try:
            return fn(*args)
        except T.TracksError as e:
            raise HTTPException(400, str(e))
        except KeyError:
            raise HTTPException(404, "There is no such feed.")

    def now(who):
        tracks.tick(force=True)                      # a change shows, or takes away, at once
        return tracks.view(admin=who.get("role") == "admin")

    @ctx.router.get("/api/tak-tracks")
    def view(who=viewer):
        """The switches and limits, the tracks being shown to the TAK devices (name, kind, distance, when heard, source)
        with their counts by source, and what stands in the way of a source. Feed addresses are never given."""
        return tracks.view(admin=who.get("role") == "admin")

    @ctx.router.put("/api/tak-tracks")
    def change(body: dict = Body(...), who=admin):
        """Change the switches and limits: {most, aircraft: {on, radios, km, minutes, most}, ships: {...}, aprs: {...},
        trackers: {on, km, minutes, most}}. Only what is sent changes."""
        job(tracks.set_conf, body)
        ctx.audit("tracks to TAK settings changed: " + ", ".join(k for k in ("most",) + T.SOURCES if k in body), who.get("name"))
        return now(who)

    @ctx.router.post("/api/tak-tracks/feeds")
    def feed_add(body: dict = Body(...), who=admin):
        """Add a tracker feed: {name, url (https only), minutes (2 to 1440), ours, on}. It starts disabled unless on is true."""
        fid = job(tracks.feed_add, body)
        ctx.audit("tracks to TAK: tracker feed added (%s)" % str(body.get("name"))[:40], who.get("name"))
        return dict(now(who), added=fid)

    @ctx.router.put("/api/tak-tracks/feeds/{fid}")
    def feed_change(fid: int, body: dict = Body(...), who=admin):
        """Change a tracker feed: any of {name, url, minutes, ours, on}. An address left out is kept."""
        job(tracks.feed_change, fid, body)
        ctx.audit("tracks to TAK: tracker feed %d changed (%s)" % (fid, ", ".join(k for k in ("name", "url", "minutes", "ours", "on") if k in body)), who.get("name"))
        return now(who)

    @ctx.router.delete("/api/tak-tracks/feeds/{fid}")
    def feed_remove(fid: int, who=admin):
        """Remove a tracker feed; its tracks are taken off the TAK devices' maps."""
        job(tracks.feed_remove, fid)
        ctx.audit("tracks to TAK: tracker feed %d removed" % fid, who.get("name"))
        return now(who)
