"""The route planner, fetched and run here with one press: BRouter-Web (the planner page), the BRouter route engine,
a Java runtime for it and the routing data for the area around the home base. Everything goes into this plugin's
folder, and works without internet afterwards.

  <data>/site          BRouter-Web (github.com/nrenner/brouter-web, MIT), served at /plan/
  <data>/profiles2     BRouter's routing profiles (shared by the engine and the page's profile editor)
  <data>/engine/       brouter.jar (github.com/abrensch/brouter, MIT), jre/ (Eclipse Temurin, GPLv2 with the Classpath
                       Exception), segments4/ (routing data from brouter.de, made from OpenStreetMap: ODbL)

The program files are fixed versions, each checked against its SHA-256 before it is used. The routing data changes
weekly and has no published checksum: it comes over HTTPS from brouter.de. The engine runs as this plugin's child
process, on 127.0.0.1 only, started with the plugin and stopped with it.
"""
import math, os, platform, shutil, socket, subprocess, tarfile, threading, time, zipfile

PARTS = {
    "web": {"name": "BRouter-Web 0.18.1 (the planner page)", "license": "MIT", "bytes": 5157367,
            "url": "https://github.com/nrenner/brouter-web/releases/download/0.18.1/brouter-web.0.18.1.zip",
            "sha256": "9d5b98e6286d3170962459f2689b1f125d9847e7a4b804d61cf68c0d847f195f"},
    "engine": {"name": "BRouter 1.7.10 (the route engine)", "license": "MIT", "bytes": 6724983,
               "url": "https://github.com/abrensch/brouter/releases/download/v1.7.10/brouter-1.7.10.zip",
               "sha256": "023fec3ba997758e8cd7ab9e1bae52e962af3f00b57683e3de86b84ffad01532"},
    "java": {"name": "Eclipse Temurin 21 Java runtime", "license": "GPLv2 with the Classpath Exception",
             "x86_64": {"bytes": 52219104, "url": "https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.13.1%2B2/OpenJDK21U-jre_x64_linux_hotspot_21.0.13.1_2.tar.gz",
                        "sha256": "18f44fab9065217f3ba61d0eef8a7b5f3c3713aa7293001b0d4ac10ede3850f0"},
             "arm64": {"bytes": 51275776, "url": "https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.13.1%2B2/OpenJDK21U-jre_aarch64_linux_hotspot_21.0.13.1_2.tar.gz",
                       "sha256": "52bc58323d9266538a6361a3cf8365fc1186dd9510d7f33f623681c4aabb7e72"}},
}
SEGMENTS = "https://brouter.de/brouter/segments4/"
CREDIT = "Routing: BRouter (MIT) with data from OpenStreetMap (ODbL), © OpenStreetMap contributors"


class EngineError(Exception):
    pass


def machine():
    m = platform.machine().lower()
    return "arm64" if m in ("aarch64", "arm64") else "x86_64"


def tile_of(lat, lon):
    """The name of brouter.de's 5-degree square holding a point (named by its south-west corner: W75_N40)."""
    x, y = int(math.floor(lon / 5.0)) * 5, int(math.floor(lat / 5.0)) * 5
    return "%s%d_%s%d.rd5" % ("W" if x < 0 else "E", abs(x), "S" if y < 0 else "N", abs(y))


def tiles_around(lat, lon, km):
    """The squares a circle of km around a point touches: every square of the box around the circle (sampling a few
    points skips whole squares once the circle is wider than a square, at 500 km and more)."""
    dlat, dlon = km / 111.0, km / (111.0 * max(0.05, math.cos(math.radians(lat))))
    y0, y1 = int(math.floor(max(-89.9, lat - dlat) / 5.0)), int(math.floor(min(89.9, lat + dlat) / 5.0))
    x0, x1 = int(math.floor((lon - dlon) / 5.0)), int(math.floor((lon + dlon) / 5.0))
    if x1 - x0 >= 71:                                    # the circle goes all the way round
        x0, x1 = -36, 35
    out = []
    for y in range(y0, y1 + 1):
        for x in range(x0, x1 + 1):
            t = tile_of(y * 5 + 2.5, ((x * 5 + 2.5 + 180) % 360) - 180)      # the square's middle, longitude wrapped
            if t not in out:
                out.append(t)
    return out


def _safe_extract(archive, dest, strip=1, only=None):
    """Unpack a zip or tar.gz into dest, dropping the first `strip` path parts; nothing may land outside dest. only(parts)
    is given each entry's whole path, split at /, and says whether to take it."""
    os.makedirs(dest, exist_ok=True)
    root = os.path.realpath(dest)
    if archive.endswith(".zip"):
        z = zipfile.ZipFile(archive)
        items = [(i.filename, i, i.is_dir()) for i in z.infolist()]
        read = lambda i: z.open(i)
    else:
        z = tarfile.open(archive, "r:gz")
        items = [(m.name, m, m.isdir()) for m in z.getmembers() if m.isfile() or m.isdir()]
        read = lambda m: z.extractfile(m)
    for name, item, is_dir in items:
        whole = [p for p in name.split("/") if p and p != "."]
        parts = whole[strip:]
        if not parts or any(p == ".." for p in whole) or (only and not only(whole)):
            continue
        target = os.path.realpath(os.path.join(dest, *parts))
        if not target.startswith(root + os.sep):
            raise EngineError("The archive holds a file outside its folder: %s" % name)
        if is_dir:
            os.makedirs(target, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with read(item) as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out)
        if not archive.endswith(".zip") and item.mode & 0o111:
            os.chmod(target, 0o755)


class Engine:
    def __init__(self, ctx, base, site=None, profiles=None):
        self.ctx, self.base = ctx, base
        self.site = site or os.path.join(base, "site")              # the planner's own folders, where it reads them
        self.profiles = profiles or os.path.join(base, "profiles2")
        self.dir = os.path.join(base, "engine")
        self.proc, self.port, self.job = None, 0, None
        self.lock = threading.Lock()
        self.used, self.resting = time.monotonic(), False    # when a route was last asked for; stopped for having had nothing to do

    # ---- what is here
    def java(self):
        return os.path.join(self.dir, "jre", "bin", "java")

    def jar(self):
        return os.path.join(self.dir, "brouter.jar")

    def segments(self):
        d = os.path.join(self.dir, "segments4")
        return sorted(f for f in os.listdir(d) if f.endswith(".rd5")) if os.path.isdir(d) else []

    def installed(self):
        return os.path.isfile(self.java()) and os.path.isfile(self.jar()) and bool(self.segments())

    def running(self):
        return bool(self.proc and self.proc.poll() is None)

    IDLE = 20 * 60               # with no route asked for this long the engine is stopped; the next one starts it again

    def address(self, use=False):
        """Where the engine answers, while it runs. `use` says a route is about to be asked for: an engine that was
        stopped for having had nothing to do is started again first (a second or two), and the use is noted."""
        if use:
            if self.resting and not self.running():
                try:
                    self.start()
                except Exception as e:
                    self.job = {"step": "failed", "error": str(e)[:200]}
            self.used = time.monotonic()
        return "http://127.0.0.1:%d" % self.port if self.running() else ""

    def available(self):
        """Running, or resting and started again by the next route."""
        return self.running() or (self.resting and self.installed())

    def rest(self, now=None):
        """Stop an engine that nobody has asked for a route in a while: its Java runtime holds memory while it waits
        (about 46 MB, measured). Called now and then; not while routing data is being fetched or added."""
        now = time.monotonic() if now is None else now
        if not self.running() or now - self.used < self.IDLE or (self.job and self.job.get("step") not in (None, "done", "failed")):
            return False
        self.stop()
        self.resting = True
        return True

    def status(self):
        d = os.path.join(self.dir, "segments4")
        return {"installed": self.installed(), "running": self.available(), "resting": bool(self.resting and not self.running()), "segments": [{"name": f, "bytes": os.path.getsize(os.path.join(d, f))} for f in self.segments()],
                "job": self.job, "credit": CREDIT, "parts": [{"id": k, "name": v["name"], "license": v["license"]} for k, v in PARTS.items()]}

    # ---- getting it
    def _fetch(self, part, url, sha, size, step):
        """One program file into the plugin's folder, checked against its SHA-256."""
        import hashlib
        name = "dl-" + part + (".zip" if url.endswith(".zip") else ".tar.gz")
        self.job.update(step=step, done=0, total=size)
        self.ctx.download(url, name, max_bytes=size * 2 + 1024 * 1024, progress=lambda done, total=None: self.job.update(done=done))
        path = os.path.join(self.ctx.data_dir, name)
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for c in iter(lambda: fh.read(1 << 20), b""):
                h.update(c)
        if h.hexdigest() != sha:
            os.remove(path)
            raise EngineError("%s did not match its checksum; nothing was installed from it." % PARTS[part]["name"])
        return path

    def install(self, center, km=100):
        """Everything, in turn: the page, the engine, the Java runtime, the routing data around center (lat, lon)."""
        try:
            web = self._fetch("web", PARTS["web"]["url"], PARTS["web"]["sha256"], PARTS["web"]["bytes"], "Getting the planner page")
            site = self.site
            shutil.rmtree(site + ".new", ignore_errors=True)
            _safe_extract(web, site + ".new", strip=0)
            shutil.rmtree(site, ignore_errors=True)
            os.replace(site + ".new", site)
            os.remove(web)

            eng = self._fetch("engine", PARTS["engine"]["url"], PARTS["engine"]["sha256"], PARTS["engine"]["bytes"], "Getting the route engine")
            os.makedirs(self.dir, exist_ok=True)
            with zipfile.ZipFile(eng) as z:
                jar = next(n for n in z.namelist() if n.endswith("-all.jar"))
                with z.open(jar) as src, open(self.jar() + ".new", "wb") as out:
                    shutil.copyfileobj(src, out)
            os.replace(self.jar() + ".new", self.jar())
            profiles = self.profiles
            _safe_extract(eng, profiles, strip=2, only=lambda whole: len(whole) == 3 and whole[1] == "profiles2")   # brouter-x/profiles2/<file>
            os.remove(eng)

            j = PARTS["java"][machine()]
            jre = self._fetch("java", j["url"], j["sha256"], j["bytes"], "Getting the Java runtime")
            shutil.rmtree(os.path.join(self.dir, "jre.new"), ignore_errors=True)
            _safe_extract(jre, os.path.join(self.dir, "jre.new"), strip=1)
            shutil.rmtree(os.path.join(self.dir, "jre"), ignore_errors=True)
            os.replace(os.path.join(self.dir, "jre.new"), os.path.join(self.dir, "jre"))
            os.remove(jre)

            self.add_area(center, km)
            self.job.update(step="Starting the route engine")
            self.stop()
            self.start()
            self.job.update(step="done")
        except Exception as e:
            self.job.update(step="failed", error=str(e)[:200] or e.__class__.__name__)
            raise

    def add_area(self, center, km=100):
        """The routing data for the squares around center that are not here yet."""
        d = os.path.join(self.dir, "segments4")
        os.makedirs(d, exist_ok=True)
        for t in tiles_around(center[0], center[1], km):
            if os.path.isfile(os.path.join(d, t)):
                continue
            self.job.update(step="Getting the routing data: " + t, done=0, total=0)
            try:
                self.ctx.download(SEGMENTS + t, "seg-" + t, max_bytes=2 * 1024 ** 3, progress=lambda done, total=None: self.job.update(done=done, total=total or 0))
            except Exception as e:
                if "404" in str(e):                  # a square of open sea has no file
                    continue
                raise
            os.replace(os.path.join(self.ctx.data_dir, "seg-" + t), os.path.join(d, t))

    def remove(self):
        self.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    # ---- running it
    def _free_port(self, want=17777):
        for port in [want] + list(range(17778, 17800)):
            with socket.socket() as s:
                try:
                    s.bind(("127.0.0.1", port))
                    return port
                except OSError:
                    continue
        raise EngineError("No free port for the route engine.")

    def start(self):
        with self.lock:
            if self.running() or not self.installed():
                return
            self.port = self._free_port()
            os.makedirs(os.path.join(self.dir, "customprofiles"), exist_ok=True)
            log = open(os.path.join(self.dir, "engine.log"), "ab")
            # the same settings as BRouter's own server script; on this machine's loopback only
            self.proc = subprocess.Popen([self.java(), "-Xmx256M", "-Xms128M", "-Xmn8M", "-DmaxRunningTime=300", "-DuseRFCMimeType=false",
                                         "-cp", self.jar(), "btools.server.RouteServer", os.path.join(self.dir, "segments4"),
                                         self.profiles, os.path.join(self.dir, "customprofiles"), str(self.port), "2", "127.0.0.1"],
                                        cwd=self.dir, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            log.close()
            self.resting, self.used = False, time.monotonic()
            for _ in range(60):                       # ready when it answers on its port
                if self.proc.poll() is not None:
                    raise EngineError("The route engine stopped at once; see engine/engine.log in the plugin's folder.")
                with socket.socket() as s:
                    s.settimeout(0.5)
                    if s.connect_ex(("127.0.0.1", self.port)) == 0:
                        return
                time.sleep(0.5)

    def stop(self):
        with self.lock:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(10)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            self.proc = None
