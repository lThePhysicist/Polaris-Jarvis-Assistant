import json
import logging
import math
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from polaris.skills import maps, websearch
from polaris.skills.base import Skill, Result

log = logging.getLogger("polaris.cams")
_UA = "JarvisDesktopAssistant/1.0 (personal desktop assistant)"
_cache = {}

def _jget(url, timeout=15):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": _UA}), timeout=timeout) as r:
        return json.loads(r.read())

def _cached(key, fn, ttl=600):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    _cache[key] = (time.time(), val)
    return val

def _dist(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = 0.5 - math.cos((lat2 - lat1) * p) / 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * (1 - math.cos((lon2 - lon1) * p)) / 2
    return 12742 * math.asin(math.sqrt(a))

def _tfl(lat, lon, n):
    """Londra: TfL'nin herkese açık trafik kameraları (JamCam)."""
    data = _cached("tfl", lambda: _jget("https://api.tfl.gov.uk/Place/Type/JamCam"))
    out = []
    for c in data:
        props = {p.get("key"): p.get("value") for p in c.get("additionalProperties", [])}
        if props.get("available") == "false" or not props.get("imageUrl"):
            continue
        out.append((_dist(lat, lon, c["lat"], c["lon"]), c.get("commonName", "London camera"), props["imageUrl"]))
    out.sort(key=lambda t: t[0])
    return [{"title": t, "source": "TfL JamCam", "img": u, "url": u} for _, t, u in out[:n]]

def _nyc(lat, lon, n):
    """New York: NYC DOT'un herkese açık trafik kameraları."""
    data = _cached("nyc", lambda: _jget("https://webcams.nyctmc.org/api/cameras"))
    data = data if isinstance(data, list) else data.get("cameras", [])
    out = []
    for c in data:
        try:
            if str(c.get("isOnline", "true")).lower() == "false":
                continue
            d = _dist(lat, lon, float(c["latitude"]), float(c["longitude"]))
        except (KeyError, TypeError, ValueError):
            continue
        img = c.get("imageUrl") or f"https://webcams.nyctmc.org/api/cameras/{c['id']}/image"
        out.append((d, c.get("name", "NYC camera"), img))
    out.sort(key=lambda t: t[0])
    return [{"title": t, "source": "NYC DOT", "img": u, "url": u} for _, t, u in out[:n]]

def _live_streams(place, n=5):
    """Herkese açık YouTube canlı yayın kameraları (şehirler, turizm kurumları, mekanlar tarafından yayınlanan)."""
    try:
        with websearch._ddgs() as d:
            vids = list(d.videos(f"{place} live webcam", max_results=14))
    except Exception as e:
        log.warning("canlı yayın araması başarısız: %s", e)
        return []
    out = []
    for v in vids:
        url, title = v.get("content") or "", v.get("title") or ""
        if ("youtube.com/watch" not in url and "youtu.be/" not in url) or not re.search(r"live|webcam|cam\b|camera", title, re.I):
            continue
        im = v.get("images") or {}
        out.append({"title": title, "source": v.get("publisher") or v.get("uploader") or "YouTube",
                    "img": im.get("medium") or im.get("small") or "", "url": url})
    return out[:n]

class ShowCameras(Skill):
    name = "cams.show"
    description = ("Show live public cameras for a place: official traffic cameras (London, New York) with refreshing "
                   "snapshots, or public YouTube live webcam streams elsewhere")
    risk = "none"
    slow = True
    params = {"place": "city, street or landmark; defaults to the current topic"}

    def __init__(self, show, ctx):
        self.show, self.ctx = show, ctx
        self._gen = 0

    def run(self, args):
        place = (args.get("place") or self.ctx.topic or "").strip(" .?")
        if not place:
            return Result(False, "Which place should I look at?")
        try:
            info = maps.geocode(place)
        except Exception:
            info = None
        self._gen += 1
        gen, cams = self._gen, []
        if info:
            lat, lon = info["lat"], info["lon"]
            try:
                if 51.2 < lat < 51.75 and -0.6 < lon < 0.4:
                    cams = _tfl(lat, lon, 4)
                elif 40.45 < lat < 40.95 and -74.3 < lon < -73.65:
                    cams = _nyc(lat, lon, 4)
            except Exception as e:
                log.warning("kamera listesi alınamadı: %s", e)
        self.ctx.topic = place
        if cams:
            return self._snapshots(place, cams, gen)
        return self._streams(place)

    def _fetch(self, cams, bust=False):
        suffix = f"?t={int(time.time())}" if bust else ""
        with ThreadPoolExecutor(4) as pool:
            return list(pool.map(lambda c: websearch.inline_image(c["img"] + (suffix if "?" not in c["img"] else ""), 480), cams))

    def _items(self, cams, imgs, live=True):
        stamp = time.strftime("%H:%M:%S")
        return [{"title": c["title"], "source": c["source"], "date": f"LIVE {stamp}" if live else "",
                 "image": im, "url": c["url"]} for c, im in zip(cams, imgs)]

    def _snapshots(self, place, cams, gen):
        imgs = self._fetch(cams)
        card = {"id": "cams", "kind": "news", "title": f"Live cameras // {place}",
                "header": "Official public traffic cameras • snapshots refresh every few seconds",
                "items": self._items(cams, imgs), "focus": True}
        threading.Thread(target=self._refresh, args=(gen, cams, imgs, card), daemon=True, name="cams").start()
        return Result(True, f"Here are live traffic cameras near {place}.", card)

    def _refresh(self, gen, cams, imgs, card):
        end = time.time() + 180
        while time.time() < end:
            time.sleep(8)
            if gen != self._gen:
                return
            new = self._fetch(cams, bust=True)
            imgs = [n or o for n, o in zip(new, imgs)]
            card = dict(card, items=self._items(cams, imgs), focus=False)
            self.show(card)

    def _streams(self, place):
        vids = _live_streams(place)
        if not vids:
            return Result(False, "I couldn't find public cameras there. I only use cameras their owners publish openly.")
        with ThreadPoolExecutor(4) as pool:
            imgs = list(pool.map(lambda v: websearch.inline_image(v["img"], 480) if v["img"] else "", vids))
        items = [{"title": v["title"], "source": v["source"], "date": "LIVE", "image": im, "url": v["url"]}
                 for v, im in zip(vids, imgs)]
        card = {"id": "cams", "kind": "news", "title": f"Live webcams // {place}",
                "header": "Public live streams • say 'open the first one' to watch", "items": items, "focus": True}
        return Result(True, f"I found live webcam streams for {place}. Say open the first one to watch.", card)