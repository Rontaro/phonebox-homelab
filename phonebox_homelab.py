#!/usr/bin/env python3
"""PhoneBox Homelab: push a Linux server's state to a PhoneBox panel.

Runs from cron every minute on the server (a Raspberry Pi or any Linux box). Every service is optional and
configured in an env file (see config.example.env). Standard library only, Python 3.8 or later.

It talks to PhoneBox through the agent's webhook endpoints on the Wi-Fi port (HTTPS, port 8766). The agent's
certificate is self-signed, so the script pins it by its SHA-256 fingerprint: nothing is sent unless the
certificate the PC presents on that very connection matches PB_FINGERPRINT.

Usage:
  phonebox_homelab.py                    push once (what cron runs)
  phonebox_homelab.py --dry-run          collect everything and print the payloads instead of sending them
  phonebox_homelab.py --fingerprint      print the SHA-256 of the certificate PB_URL presents (see README)
  phonebox_homelab.py --config FILE      use another env file (default ~/.config/phonebox-homelab.env)
"""
import argparse, base64, calendar, hashlib, http.client, json, os, re, shutil, socket, ssl, stat, subprocess, sys, time
import urllib.parse, urllib.request

VERSION = "0.1.0"
USER_AGENT = f"phonebox-homelab/{VERSION}"
CACHE = os.path.join(os.path.expanduser("~"), ".cache", "phonebox-homelab")
DRY = False
CFG = {}


# ---------------------------------------------------------------- settings
def load_env(path):
    cfg = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                cfg[k.strip()] = v
    if os.name == "posix" and os.stat(path).st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        print(f"warning: {path} can be read by other users, run: chmod 600 {path}", file=sys.stderr)
    return cfg


def opt(name, default=""):
    return CFG.get(name, default).strip()


def flag(name, default=False):
    v = opt(name).lower()
    return default if not v else v in ("1", "true", "yes", "on")


def num(name, default):
    try:
        return float(opt(name)) if opt(name) else default
    except ValueError:
        return default


# ---------------------------------------------------------------- PhoneBox transport (pinned TLS, webhook key)
def pb_target():
    u = urllib.parse.urlparse(opt("PB_URL").rstrip("/"))
    if u.scheme != "https" or not u.hostname:
        sys.exit("PB_URL must look like https://<pc-address>:8766")
    return u.hostname, u.port or 8766


def peer_fingerprint(host, port):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE   # self-signed: identity comes from the pinned fingerprint instead
    with socket.create_connection((host, port), timeout=5) as raw:
        with ctx.wrap_socket(raw, server_hostname=host) as s:
            return hashlib.sha256(s.getpeercert(binary_form=True)).hexdigest()


class PinError(Exception):
    pass


class Pinned(http.client.HTTPSConnection):
    """HTTPS connection that refuses to send anything unless the server's certificate has the pinned SHA-256."""

    def __init__(self, host, port, pin):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        super().__init__(host, port, timeout=8, context=ctx)
        self.pin = pin

    def connect(self):
        super().connect()
        got = hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest()
        if got != self.pin:
            self.close()
            raise PinError("PhoneBox certificate does not match PB_FINGERPRINT: nothing sent")


def post(path, payload):
    body = json.dumps(payload, ensure_ascii=False)
    if DRY:
        print(f"POST {path}\n{json.dumps(payload, ensure_ascii=False, indent=1)}\n")
        return
    host, port = pb_target()
    pin = opt("PB_FINGERPRINT").replace(":", "").replace(" ", "").lower()
    c = Pinned(host, port, pin)
    try:
        c.request("POST", path, body=body.encode("utf-8"),
                  headers={"Content-Type": "application/json", "Authorization": "Bearer " + opt("PB_TOKEN")})
        r = c.getresponse()
        r.read()
        if r.status >= 300:
            raise RuntimeError(f"PhoneBox answered {r.status} to {path}")
    finally:
        c.close()


def push(key, payload):
    post("/api/push/" + urllib.parse.quote(key, safe=""), payload)


def notify(title, text, level="info", wake=False, sound=None):
    n = {"title": title, "text": text, "level": level, "wake": wake}
    if sound is not None:
        n["sound"] = sound
    post("/api/notify", n)


# ---------------------------------------------------------------- small helpers
def state(name, default=None):
    try:
        with open(os.path.join(CACHE, name + ".state.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_state(name, value):
    if DRY:
        return   # a dry run must not change what the next real run notifies about
    with open(os.path.join(CACHE, name + ".state.json"), "w") as f:
        json.dump(value, f)


def every(name, seconds, fn):
    """Runs fn at most every `seconds`, keeping its result in the cache between runs."""
    path = os.path.join(CACHE, name + ".json")
    try:
        if time.time() - os.path.getmtime(path) < seconds:
            with open(path) as f:
                return json.load(f)
    except (OSError, ValueError):
        pass
    data = fn()
    if not DRY:
        with open(path, "w") as f:
            json.dump(data, f)
    return data


def http_json(url, headers=None, method="GET", body=None, timeout=10):
    data = json.dumps(body).encode() if body is not None else None
    h = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    if data is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        return json.loads(raw.decode("utf-8")) if raw else {}


def http_text(url, headers=None, timeout=10):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def warn(part, ex):
    # only the exception text: URLs with keys are never built, keys travel in headers
    print(f"{time.strftime('%F %T')} {part}: {type(ex).__name__}: {ex}", file=sys.stderr)


def gauge(v, warn_at, err_at):
    return "error" if v >= err_at else "warn" if v >= warn_at else "ok"


# ---------------------------------------------------------------- host metrics (/proc, /sys)
def host_metrics():
    temp = None
    zone = opt("TEMP_SENSOR", "/sys/class/thermal/thermal_zone0/temp")
    try:
        with open(zone) as f:
            temp = int(f.read()) / 1000
    except (OSError, ValueError):
        pass

    def cpu_times():
        with open("/proc/stat") as f:
            p = [int(x) for x in f.readline().split()[1:]]
        return p[3] + p[4], sum(p)
    i1, t1 = cpu_times()
    time.sleep(1)
    i2, t2 = cpu_times()
    cpu = 100 * (1 - (i2 - i1) / max(t2 - t1, 1))

    mem = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            mem[k] = int(v.split()[0])
    ram = 100 * (1 - mem["MemAvailable"] / mem["MemTotal"])
    du = shutil.disk_usage(opt("DISK_PATH", "/"))
    with open("/proc/uptime") as f:
        up = float(f.read().split()[0])
    return {"temp": None if temp is None else round(temp), "cpu": round(cpu), "ram": round(ram),
            "disk": round(100 * du.used / du.total), "up": int(up)}


# ---------------------------------------------------------------- Docker (docker CLI, read-only)
def docker():
    out = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}|{{.State}}"],
                         capture_output=True, text=True, timeout=15)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip()[:200] or "docker ps failed")
    rows = [l.split("|", 1) for l in out.stdout.split() if "|" in l]
    ignore = {x.strip() for x in opt("DOCKER_IGNORE").split(",") if x.strip()}
    rows = [r for r in rows if r[0] not in ignore]
    return {"total": len(rows), "down": sorted(n for n, s in rows if s != "running")}


# ---------------------------------------------------------------- Jellyfin (REST API, read-only)
def jellyfin():
    """Number of sessions playing something, or None when Jellyfin does not answer."""
    base = opt("JELLYFIN_URL").rstrip("/")
    try:
        sessions = http_json(base + "/Sessions?activeWithinSeconds=960",
                             {"X-Emby-Token": opt("JELLYFIN_API_KEY")})
    except Exception as ex:
        warn("jellyfin", ex)
        return None
    return sum(1 for s in sessions if s.get("NowPlayingItem"))


# ---------------------------------------------------------------- Sonarr / Radarr (API v3, read-only)
def arr_apps():
    apps = []
    for app in ("sonarr", "radarr"):
        url, key = opt(app.upper() + "_URL").rstrip("/"), opt(app.upper() + "_API_KEY")
        if url and key:
            apps.append((app, url, {"X-Api-Key": key}))
    return apps


def poster(images):
    if not flag("POSTERS", True):
        return None
    url = next((i.get("remoteUrl") for i in images or [] if i.get("coverType") == "poster" and i.get("remoteUrl")), None)
    if url and "image.tmdb.org/t/p/original/" in url:
        url = url.replace("/t/p/original/", "/t/p/w300/")   # TMDB serves smaller sizes itself
    return url if url and url.startswith("https://") else None   # the phone's WebView blocks http images


def ep_code(e):
    return f"{e.get('seasonNumber', 0)}x{e.get('episodeNumber', 0):02d}"


def arr():
    """Downloads in progress, latest imports and the coming week, from Sonarr and Radarr."""
    queue, recent, cal = [], [], []
    start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    end = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 7 * 86400))
    for app, base, h in arr_apps():
        extra = "includeSeries=true&includeEpisode=true" if app == "sonarr" else "includeMovie=true"
        try:
            for r in http_json(f"{base}/api/v3/queue?pageSize=20&{extra}", h).get("records", []):
                size, left = r.get("size") or 0, r.get("sizeleft") or 0
                if app == "sonarr":
                    s, e = r.get("series") or {}, r.get("episode") or {}
                    t, sub, img = s.get("title", r.get("title", "?")), ep_code(e), poster(s.get("images"))
                else:
                    m = r.get("movie") or {}
                    t, sub, img = m.get("title", r.get("title", "?")), str(m.get("year") or ""), poster(m.get("images"))
                queue.append({"t": t, "s": sub, "img": img, "pct": round((1 - left / size) * 100) if size else None,
                              "eta": r.get("timeleft"), "st": r.get("trackedDownloadState") or r.get("status")})
            hist = http_json(f"{base}/api/v3/history?page=1&pageSize=40&sortKey=date&sortDirection=descending&{extra}", h)
            for r in hist.get("records", []):
                # renamed files count too: some setups import outside Sonarr/Radarr and let them rename
                if r.get("eventType") not in ("downloadFolderImported", "episodeFileRenamed", "movieFileRenamed"):
                    continue
                if app == "sonarr":
                    s, e = r.get("series") or {}, r.get("episode") or {}
                    recent.append({"t": s.get("title", "?"), "s": ep_code(e), "film": False,
                                   "img": poster(s.get("images")), "d": r.get("date", "")})
                else:
                    m = r.get("movie") or {}
                    recent.append({"t": m.get("title") or r.get("sourceTitle", "?"), "s": str(m.get("year") or ""),
                                   "film": True, "img": poster(m.get("images")), "d": r.get("date", "")})
            extra = "&includeSeries=true" if app == "sonarr" else ""
            for r in http_json(f"{base}/api/v3/calendar?start={start}&end={end}&unmonitored=false{extra}", h):
                if app == "sonarr":
                    s = r.get("series") or {}
                    cal.append({"t": s.get("title", "?"), "s": ep_code(r), "film": False, "d": r.get("airDateUtc") or r.get("airDate"),
                                "img": poster(s.get("images")), "has": bool(r.get("hasFile"))})
                else:
                    d = r.get("digitalRelease") or r.get("physicalRelease") or r.get("inCinemas")
                    if d and start <= d <= end:
                        cal.append({"t": r.get("title", "?"), "s": str(r.get("year") or ""), "film": True, "d": d,
                                    "img": poster(r.get("images")), "has": bool(r.get("hasFile"))})
        except Exception as ex:   # one app down must not hide the other
            warn(app, ex)
    seen, uniq = set(), []
    for r in sorted(recent, key=lambda x: x["d"], reverse=True):
        if (r["t"], r["s"]) not in seen:
            seen.add((r["t"], r["s"]))
            uniq.append(r)
    cal.sort(key=lambda x: x["d"] or "")
    return {"queue": queue, "recent": uniq[:10], "cal": cal[:12]}


# ---------------------------------------------------------------- Pi-hole v6 (REST API, read-only)
def pihole():
    base = opt("PIHOLE_URL").rstrip("/")
    pw = opt("PIHOLE_PASSWORD")
    sid = None
    if pw:
        sid = http_json(base + "/api/auth", method="POST", body={"password": pw})["session"]["sid"]
    h = {"X-FTL-SID": sid, "sid": sid} if sid else {}
    try:
        summary = http_json(base + "/api/stats/summary", h)
        blocking = http_json(base + "/api/dns/blocking", h)
    finally:
        if sid:   # Pi-hole limits open sessions: close ours every time
            try:
                http_json(base + "/api/auth", h, method="DELETE")
            except Exception:
                pass
    q = summary["queries"]
    return {"pct": round(q["percent_blocked"]), "blocked": q["blocked"], "total": q["total"],
            "on": blocking.get("blocking") == "enabled"}


# ---------------------------------------------------------------- Uptime Kuma (Prometheus /metrics, API key)
def kuma():
    """Every monitor with its status, from Uptime Kuma's /metrics (1 up, 0 down, 2 pending, 3 maintenance)."""
    key = opt("KUMA_API_KEY")   # Uptime Kuma takes any user name with the API key as the password
    h = {"Authorization": "Basic " + base64.b64encode(("phonebox:" + key).encode()).decode()} if key else {}
    text = http_text(opt("KUMA_URL").rstrip("/") + "/metrics", h)
    out = {}
    for m in re.finditer(r'^monitor_status\{([^}]*)\}\s+(\d+)', text, re.M):
        labels = dict(re.findall(r'(\w+)="((?:[^"\\]|\\.)*)"', m.group(1)))
        # Prometheus escapes \\ \" and \n inside label values
        name = re.sub(r'\\(.)', lambda x: " " if x.group(1) == "n" else x.group(1), labels.get("monitor_name", "?"))
        out[name] = int(m.group(2))
    return [{"n": n, "up": st != 0} for n, st in sorted(out.items(), key=lambda x: x[0].lower())]


# ---------------------------------------------------------------- backups (newest file in the configured folders)
def backup_age():
    """Hours since the newest matching file in BACKUP_DIRS was written, or None when there is none."""
    suffix = opt("BACKUP_SUFFIX")
    newest = 0
    for d in (x.strip() for x in opt("BACKUP_DIRS").split(",") if x.strip()):
        d = os.path.expanduser(d)
        for name in os.listdir(d) if os.path.isdir(d) else []:
            p = os.path.join(d, name)
            if (not suffix or name.endswith(suffix)) and os.path.isfile(p):
                newest = max(newest, os.path.getmtime(p))
    return round((time.time() - newest) / 3600, 1) if newest else None


# ---------------------------------------------------------------- the Homelab push
def collect():
    """Everything the Homelab page shows. A part that is not configured is None, and the page hides its box."""
    lab = {"name": opt("HOST_LABEL", socket.gethostname()), "at": int(time.time())}
    lab["host"] = host_metrics() if flag("HOST_METRICS", True) else None
    lab["ct"] = None
    if flag("DOCKER"):
        try:
            lab["ct"] = docker()
        except Exception as ex:
            warn("docker", ex)
            lab["ct"] = {"total": 0, "down": [], "err": True}
    lab["jf"] = jellyfin() if opt("JELLYFIN_URL") else None
    lab["jf_on"] = bool(opt("JELLYFIN_URL"))
    lab["arr"] = every("arr", 60, arr) if arr_apps() else None
    lab["ph"] = None
    if opt("PIHOLE_URL"):
        try:
            lab["ph"] = every("pihole", 300, pihole)
        except Exception as ex:
            warn("pihole", ex)
            lab["ph"] = {"err": True}
    lab["svc"] = None
    if opt("KUMA_URL"):
        try:
            lab["svc"] = every("kuma", 60, kuma)
        except Exception as ex:
            warn("uptime kuma", ex)
    lab["bk"] = backup_age() if opt("BACKUP_DIRS") else None
    lab["bk_on"] = bool(opt("BACKUP_DIRS"))
    lab["bk_max"] = num("BACKUP_MAX_AGE_HOURS", 26)

    issues = []
    host = lab["host"] or {}
    if lab["ct"]:
        issues += ["Docker does not answer"] if lab["ct"].get("err") else [f"{n} stopped" for n in lab["ct"]["down"]]
    down_ct = set((lab["ct"] or {}).get("down", []))
    issues += [f"{s['n']} down" for s in lab["svc"] or [] if not s["up"] and s["n"] not in down_ct]
    if lab["bk_on"] and (lab["bk"] is None or lab["bk"] >= lab["bk_max"]):
        issues.append("old backup" if lab["bk"] is not None else "no backup")
    if host.get("disk", 0) >= num("DISK_WARN", 85):
        issues.append(f"disk {host['disk']}%")
    if host.get("temp") is not None and host["temp"] >= num("TEMP_WARN", 75):
        issues.append(f"{host['temp']}°C")
    if lab["jf_on"] and lab["jf"] is None:
        issues.append("Jellyfin does not answer")
    if lab["ph"] and lab["ph"].get("err"):
        issues.append("Pi-hole does not answer")
    lab["issues"] = issues
    lab["ok"] = not issues
    return lab


def push_homelab(lab):
    push(opt("PUSH_KEY", "homelab"), lab)
    # a small value for a "Pushed value" tile on any page (Home, for example)
    host = lab["host"] or {}
    sub = "all ok" if lab["ok"] else " · ".join(lab["issues"][:2])
    push(opt("PUSH_KEY", "homelab") + "-status",
         {"title": lab["name"], "value": f"{host['temp']}°" if host.get("temp") is not None else ("OK" if lab["ok"] else "!"),
          "sub": sub, "level": "ok" if lab["ok"] else "error"})


def alerts(lab):
    """Notifications: a monitor going down / up, an old backup (once a day), new arrivals (opt-in)."""
    sound = True if flag("ALERT_SOUND", True) else None
    if lab["svc"] is not None:
        down = sorted(s["n"] for s in lab["svc"] if not s["up"])
        was = state("svc-down")
        if was is not None:
            for name in down:
                if name not in was:
                    notify("Service down", f"{name} does not answer (Uptime Kuma)", "error", wake=True, sound=sound)
            for name in was:
                if name not in down:
                    notify("Service back up", name, "ok")
        save_state("svc-down", down)
    if lab["bk_on"] and (lab["bk"] is None or lab["bk"] >= lab["bk_max"]):
        today = time.strftime("%Y-%m-%d")
        if state("backup-warned") != today:
            text = f"The newest backup is {lab['bk']:.0f} h old" if lab["bk"] is not None else "No backup found"
            notify(f"Backup on {lab['name']}", text, "error", wake=True, sound=sound)
            save_state("backup-warned", today)
    if flag("NOTIFY_NEW") and lab["arr"]:
        labels = [f"{r['t']} {r['s']}".strip() for r in lab["arr"]["recent"]]
        seen = state("recent")
        if seen is not None:
            for label in reversed([l for l in labels if l not in seen]):
                notify("New in the library", label, "ok")
        save_state("recent", labels)


# ---------------------------------------------------------------- opt-in module: free games and wishlist deals
def deals():
    out = {"epic_now": [], "epic_next": [], "steam": []}
    if flag("EPIC_FREE_GAMES"):
        c = opt("EPIC_COUNTRY", "US").upper()
        d = http_json("https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
                      f"?locale=en-US&country={urllib.parse.quote(c)}&allowCountries={urllib.parse.quote(c)}")
        for e in d["data"]["Catalog"]["searchStore"]["elements"]:
            p = e.get("promotions") or {}
            for key, kind in (("promotionalOffers", "epic_now"), ("upcomingPromotionalOffers", "epic_next")):
                for g in p.get(key) or []:
                    for o in g.get("promotionalOffers") or []:
                        if o["discountSetting"]["discountPercentage"] == 0:
                            out[kind].append({"title": e["title"], "start": o["startDate"], "end": o["endDate"]})
    sid = opt("STEAM_ID")
    if sid:
        cc = urllib.parse.quote(opt("STEAM_COUNTRY", "us").lower())
        items = http_json("https://api.steampowered.com/IWishlistService/GetWishlist/v1/?steamid="
                          + urllib.parse.quote(sid))["response"].get("items", [])
        ids = [str(i["appid"]) for i in items]
        names = state("steam-names", {})
        for i in ids:
            if i not in names:
                try:
                    names[i] = http_json(f"https://store.steampowered.com/api/appdetails?appids={i}&cc={cc}&filters=basic")[i]["data"]["name"]
                except Exception:
                    names[i] = f"App {i}"
        save_state("steam-names", names)
        for k in range(0, len(ids), 50):
            prices = http_json("https://store.steampowered.com/api/appdetails?appids=" + ",".join(ids[k:k + 50])
                               + f"&cc={cc}&filters=price_overview")
            for app, v in prices.items():
                po = v.get("data", {}).get("price_overview") if isinstance(v.get("data"), dict) else None
                if po and po.get("discount_percent"):
                    out["steam"].append({"id": app, "name": names.get(app, app), "pct": po["discount_percent"],
                                         "price": po["final_formatted"], "was": po["initial_formatted"]})
        out["steam"].sort(key=lambda x: -x["pct"])
    return out


def short_date(iso):
    # Epic dates are UTC
    return time.strftime("%b %d", time.localtime(calendar.timegm(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))))


def push_deals(g):
    items = [{"label": f"🎁 {e['title']}", "value": f"free until {short_date(e['end'])}", "level": "ok"} for e in g["epic_now"]]
    items += [{"label": f"🔜 {e['title']}", "value": f"free from {short_date(e['start'])}"} for e in g["epic_next"]]
    items += [{"label": f"🏷️ {s['name']}", "value": f"-{s['pct']}% · {s['price']}", "level": "warn" if s["pct"] >= 50 else None}
              for s in g["steam"]]
    push(opt("DEALS_PUSH_KEY", "game-deals"), {"title": "Game deals", "items": items or ["no deals right now"]})
    seen = state("deals-seen")
    first = seen is None   # the first run only records what is there, without a burst of toasts
    seen = seen or {"epic": [], "steam": {}}
    for e in g["epic_now"]:
        if e["title"] not in seen["epic"]:
            if not first:
                notify("🎁 Free on Epic", f"{e['title']} · until {short_date(e['end'])}", "ok")
            seen["epic"].append(e["title"])
    seen["epic"] = seen["epic"][-40:]
    steam = {}
    for s in g["steam"]:
        if not first and s["pct"] > seen["steam"].get(s["id"], 0):
            notify("🏷️ Wishlist sale", f"{s['name']} -{s['pct']}% · {s['price']} (was {s['was']})", "ok")
        steam[s["id"]] = s["pct"]
    seen["steam"] = steam
    save_state("deals-seen", seen)


# ---------------------------------------------------------------- main
def main():
    global DRY, CFG
    ap = argparse.ArgumentParser(description="Push a Linux server's state to a PhoneBox panel.")
    ap.add_argument("--config", default=os.path.join(os.path.expanduser("~"), ".config", "phonebox-homelab.env"))
    ap.add_argument("--dry-run", action="store_true", help="print the payloads instead of sending them")
    ap.add_argument("--fingerprint", action="store_true", help="print the SHA-256 of the certificate PB_URL presents")
    a = ap.parse_args()
    DRY = a.dry_run
    try:
        CFG = load_env(a.config)
    except OSError as ex:
        sys.exit(f"cannot read {a.config}: {ex.strerror}")
    if a.fingerprint:
        print(peer_fingerprint(*pb_target()))
        return
    if not DRY:
        missing = [k for k in ("PB_URL", "PB_TOKEN", "PB_FINGERPRINT") if not opt(k)]
        if missing:
            sys.exit("missing in the config: " + ", ".join(missing))
    if not DRY:
        os.makedirs(CACHE, exist_ok=True)

    try:
        lab = collect()
        push_homelab(lab)
        alerts(lab)
    except PinError as ex:
        sys.exit(str(ex))
    except Exception as ex:
        warn("homelab", ex)
    if flag("EPIC_FREE_GAMES") or opt("STEAM_ID"):
        try:
            push_deals(every("deals", 3 * 3600, deals))
        except Exception as ex:
            warn("deals", ex)


if __name__ == "__main__":
    main()
