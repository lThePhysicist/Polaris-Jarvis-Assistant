import base64
import difflib
import io
import json
import logging
import math
import os
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from polaris.skills import websearch
from polaris.core import learn
from polaris.core.text import fold
from polaris.core.vocab import Vocabulary
from polaris.skills.base import Skill, Result

log = logging.getLogger("polaris.maps")
_UA = "JarvisDesktopAssistant/1.0 (personal desktop assistant)"
CACHE = os.path.join(os.path.expanduser("~"), ".jarvis_cache", "tiles")
W, H, COLS, ROWS = 1024, 640, 6, 5
MAXZ = 19
# (ad, adres, alt alan adları, açık renkli harita mı: True ise ters çevrilir)
SOURCES = [("osm", "https://tile.openstreetmap.org/{z}/{x}/{y}.png", "", True)]
_LEVELS = {"street": 17, "building": 18, "block": 16, "neighborhood": 15, "district": 14, "city": 11,
           "region": 8, "country": 5, "world": 2}
_geo = {}
_VOCAB = Vocabulary()
_POOL = ThreadPoolExecutor(max_workers=2)
_photon_down_until = 0.0

def _get(url, timeout=8):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": _UA}), timeout=timeout) as r:
        return r.read()

_STREET_W = re.compile(r"\b(?:street|st|avenue|ave|road|rd|boulevard|blvd|caddesi|cadde|cd|sokak|sk|sokagi|bulvari|"
                       r"square|meydani|alley|lane|district|neighbou?rhood|mahallesi|mah)\b", re.I)
_STOP = {"it", "that", "this", "there", "here", "do", "to", "in", "on", "map", "the"}
_PHON = (("sh", "s"), ("ch", "c"), ("ph", "f"), ("ck", "k"), ("kh", "h"), ("gh", "g"),
         ("w", "v"), ("q", "k"), ("x", "ks"), ("y", "i"), ("c", "k"))
# For every ASCII letter: all Latin letters that fold to it (s -> sşšśŝ...), used in Overpass regexes
_CLS = {}
for _cp in list(range(0x41, 0x5B)) + list(range(0x61, 0x7B)) + list(range(0xC0, 0x250)):
    _f = fold(chr(_cp))
    if len(_f) == 1 and "a" <= _f <= "z":
        _CLS[_f] = _CLS.get(_f, "") + chr(_cp)

def _phon(s):
    """Duyulan (yanlış yazılmış) ismi ve gerçek ismi aynı 'ses' biçimine getirir: Sick-Tash ~ Beşiktaş."""
    s = re.sub(r"[^a-z ]", "", fold(s or ""))
    for a, b in _PHON:
        s = s.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", s.replace(" ", ""))

def _score(a, b):
    a, b = _phon(a), _phon(b)
    if not a or not b:
        return 0.0
    r = difflib.SequenceMatcher(None, a, b).ratio()
    if len(a) >= 4 and (a in b or b in a):
        r = max(r, 0.86)
    return r

def _mk(d):
    s, n, w, e = (float(x) for x in d["boundingbox"])
    return {"name": d.get("display_name", ""), "lat": float(d["lat"]), "lon": float(d["lon"]), "bbox": (s, n, w, e)}

_AREA = {"country", "state", "region", "province", "county", "city", "town", "village", "municipality",
         "suburb", "quarter", "neighbourhood", "borough", "district", "city_district", "island", "administrative",
         "locality", "hamlet"}
_BIG = {"country", "state", "region", "province", "county", "city", "town", "municipality", "borough", "suburb",
        "district", "city_district", "administrative", "island"}
_STREETS = {"primary", "secondary", "tertiary", "residential", "pedestrian", "trunk", "living_street", "footway",
            "unclassified", "square", "street"}
_PAD = {"country": 4.0, "state": 1.5, "region": 1.5, "province": 1.0, "county": 0.4, "city": 0.12,
        "municipality": 0.12, "town": 0.06, "borough": 0.04, "suburb": 0.03, "district": 0.03, "quarter": 0.015,
        "neighbourhood": 0.01, "village": 0.02}

def _nominatim(q, near=None, bounded=False, limit=1):
    url = ("https://nominatim.openstreetmap.org/search?format=jsonv2&accept-language=en&limit=%d&q=" % limit
           + urllib.parse.quote(q))
    if near:
        dy, dx = 0.35, 0.5
        url += "&viewbox=%f,%f,%f,%f" % (near["lon"] - dx, near["lat"] + dy, near["lon"] + dx, near["lat"] - dy)
        if bounded:
            url += "&bounded=1"
    data = json.loads(_get(url))
    if limit == 1:
        return _mk(data[0]) if data else None
    out = []
    for d in data:
        c = _mk(d)
        c.update(kind=d.get("addresstype") or d.get("type") or "", cls=d.get("category") or d.get("class") or "",
                 short=d.get("name") or c["name"].split(",")[0], imp=float(d.get("importance") or 0))
        c["pos"] = len(out)
        out.append(c)
    return out

def _photon(q, near=None, limit=6):
    """Photon (OSM, typo tolerant): finds 'Beshiktash' -> Beşiktaş, 'Panavezis' -> Panevėžys."""
    global _photon_down_until
    if time.time() < _photon_down_until:                   # the service is down: do not wait for it again
        return []
    url = "https://photon.komoot.io/api/?limit=%d&q=%s" % (limit, urllib.parse.quote(q))
    if near:
        url += "&lat=%f&lon=%f" % (near["lat"], near["lon"])
    out = []
    try:
        feats = json.loads(_get(url, timeout=4)).get("features", [])
    except Exception:
        _photon_down_until = time.time() + 600
        raise
    for f in feats:
        pr, (lon, lat) = f.get("properties", {}), f["geometry"]["coordinates"]
        name = pr.get("name")
        if not name:
            continue
        kind = pr.get("osm_value") or pr.get("type") or ""
        ext = pr.get("extent")
        if ext:
            bbox = (ext[3], ext[1], ext[0], ext[2])
        else:
            pad = _PAD.get(kind, 0.004)
            bbox = (lat - pad, lat + pad, lon - pad, lon + pad)
        parts = [name] + [pr.get(k) for k in ("district", "city", "state", "country") if pr.get(k) and pr.get(k) != name]
        out.append({"name": ", ".join(parts), "short": name, "lat": lat, "lon": lon, "bbox": bbox,
                    "kind": kind, "cls": pr.get("osm_key") or "", "imp": 0.0, "pos": len(out)})
    return out

def _km(a_lat, a_lon, b_lat, b_lon):
    return 111.0 * math.hypot(a_lat - b_lat, (a_lon - b_lon) * math.cos(math.radians((a_lat + b_lat) / 2)))

def _rank(core, cands, near, street):
    """Best candidate by how it sounds + what kind of place it is (a district beats a bar with the same name)."""
    best, bs = None, 0.0
    for c in cands:
        sim = max(_score(core, c["short"]), _score(core, _STREET_W.sub(" ", c["short"]).strip() or c["short"]))
        kind, cls = c.get("kind", ""), c.get("cls", "")
        if kind in _AREA or cls in ("place", "boundary"):
            bonus = (0.12 if kind in _BIG else 0.06) if not street else 0.0
        elif kind in _STREETS or cls == "highway":
            bonus = 0.12 if street else 0.0
        elif cls in ("tourism", "historic", "leisure", "natural", "building", "railway", "aeroway", "man_made"):
            bonus = 0.05
        else:
            bonus = -0.08                                  # shops, bars, offices...
        bonus += min(c.get("imp", 0.0), 1.0) * 0.08 + max(0, 3 - c.get("pos", 3)) * 0.02   # source's own ranking
        if near and _km(near["lat"], near["lon"], c["lat"], c["lon"]) < 60:
            bonus += 0.06
        sc = sim + bonus
        if sc > bs:
            best, bs = c, sc
    log.info("geocode '%s' -> %s (%.2f)", core, best and best["name"][:60], bs)
    return best if best and bs >= 0.72 else None

def _pooled(q, core, near, street):
    """Ask Nominatim and Photon in parallel (with and without generic words like 'Avenue'), then rank."""
    jobs = [lambda: _nominatim(q, near, False, 5), lambda: _photon(q, near)]
    if core and fold(core) != fold(q):
        jobs.append(lambda: _photon(core, near))
    cands = []
    with ThreadPoolExecutor(max_workers=len(jobs)) as ex:
        for fut in [ex.submit(j) for j in jobs]:
            try:
                cands += fut.result(timeout=12) or []
            except Exception as e:
                log.warning("geocode source failed: %s", e)
    return _rank(core or q, cands, near, street)

def _overpass(query):
    req = urllib.request.Request("https://overpass-api.de/api/interpreter",
                                 data=urllib.parse.urlencode({"data": query}).encode(), headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.loads(r.read()).get("elements", [])

def _fuzzy(core, near, street):
    """Haritadaki bölgenin mahalle/semt/cadde adları arasında okunuşa en çok benzeyeni bulur."""
    lat, lon = near["lat"], near["lon"]
    city = near.get("city") or near.get("title") or ""
    cands = []
    try:
        box = "%f,%f,%f,%f" % (lat - 0.4, lon - 0.5, lat + 0.4, lon + 0.5)
        q = ('[out:json][timeout:12];node["place"~"^(city|town|suburb|neighbourhood|quarter|village|borough|district|'
             'island|locality)$"]["name"](%s);out tags center 900;' % box)
        cands += [(e["tags"], e["lat"], e["lon"], 0.03) for e in _overpass(q) if "lat" in e]
    except Exception as ex:
        log.warning("overpass yerler: %s", ex)
    word = re.sub(r"[^a-z]", "", _phon(core.split()[0])) if core.split() else ""
    if street and len(word) >= 3:
        rx = "".join("[%s]" % _CLS.get(ch, ch) for ch in re.sub(r"[^a-z]", "", fold(core))[:3])
        try:
            box = "%f,%f,%f,%f" % (lat - 0.12, lon - 0.15, lat + 0.12, lon + 0.15)
            q = ('[out:json][timeout:12];way["highway"]["name"~"^%s",i](%s);out center tags 120;' % (rx, box))
            cands += [(e["tags"], e["center"]["lat"], e["center"]["lon"], 0.004) for e in _overpass(q) if "center" in e]
        except Exception as ex:
            log.warning("overpass sokaklar: %s", ex)
    best, bs = None, 0.0
    for tags, la, lo, pad in cands:
        for key in ("name:en", "name", "int_name"):
            nm = tags.get(key)
            if not nm:
                continue
            sc = _score(core, _STREET_W.sub("", nm).strip() or nm)
            if sc > bs:
                best, bs = (tags.get("name:en") or tags.get("name"), la, lo, pad), sc
    log.info("bulanık arama '%s' -> %s (%.2f)", core, best and best[0], bs)
    if best and bs >= 0.72:
        nm, la, lo, pad = best
        return {"name": f"{nm}, {city}" if city else nm, "lat": la, "lon": lo,
                "bbox": (la - pad, la + pad, lo - pad, lo + pad), "fuzzy": True}
    return None

def geocode(q, near=None, local=False):
    """Yer adı -> koordinat. local=True: açık haritanın çevresinde ara (yanlış duyulan mahalle/cadde adlarını da düzeltir)."""
    q = (q or "").strip(" .?!,")
    core = _STREET_W.sub(" ", re.sub(r"^(?:the)\s+", "", q, flags=re.I)).strip() or q
    street = bool(_STREET_W.search(q))
    key = (fold(q).strip(), (round(near["lat"], 2), round(near["lon"], 2)) if (near and local) else None)
    if key in _geo:
        return _geo[key]
    out = None

    def attempt(fn):
        try:
            return fn()
        except Exception as ex:
            log.warning("arama hatası: %s", ex)
            return None

    if local and near:
        out = attempt(lambda: _nominatim(q, near, True))
        if not out:
            out = attempt(lambda: _fuzzy(core, near, street))
        if not out:
            out = attempt(lambda: _pooled(q, core, near, street))
    else:
        out = attempt(lambda: _pooled(q, core, near, street))
        if not out:
            out = attempt(lambda: _nominatim(q))
        if not out and near:
            out = attempt(lambda: _fuzzy(core, near, street))
    if out:                       # do not cache failures (network hiccups)
        _geo[key] = out
    return out

def _short(display):
    p = [x.strip() for x in display.split(",")]
    return ", ".join(p[:2] + (p[-1:] if len(p) > 3 else []))

def _xy(lat, lon, z):
    n = 2 ** z
    lat = max(min(lat, 85.0511), -85.0511)
    return (lon + 180.0) / 360.0 * n, (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n

def _ll(x, y, z):
    n = 2 ** z
    return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n)))), x / n * 360.0 - 180.0

def fit_zoom(bbox, cap=18):
    s, n, w, e = bbox
    for z in range(cap, 1, -1):
        x0, y0 = _xy(n, w, z)
        x1, y1 = _xy(s, e, z)
        if abs(x1 - x0) * 256 <= W * 0.8 and abs(y1 - y0) * 256 <= H * 0.8:
            return z
    return 2

def _fetch_tile(src, z, x, y):
    from PIL import Image
    name, url, subs, _ = src
    n = 2 ** z
    if not 0 <= y < n:
        return None
    x %= n
    path = os.path.join(CACHE, name, str(z), str(x), f"{y}.png")
    try:
        if os.path.exists(path):
            return Image.open(path).convert("RGB")
        data = _get(url.format(s=subs[(x + y) % len(subs)] if subs else "", z=z, x=x, y=y), 6)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        return Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:
        return None

def render(lat, lon, z, marker=None, bbox=None, path=None, start=None):
    """Harita karolarını birleştirir, hologram renklerine boyar. data URI döndürür (olmazsa None)."""
    from PIL import Image, ImageDraw, ImageOps
    cx, cy = _xy(lat, lon, z)
    xs, ys = math.floor(cx - COLS / 2), math.floor(cy - ROWS / 2)
    grid = [(i, j) for j in range(ROWS) for i in range(COLS)]
    canvas, inv = None, False
    for src in SOURCES:
        with ThreadPoolExecutor(8) as pool:
            tiles = list(pool.map(lambda ij: _fetch_tile(src, z, xs + ij[0], ys + ij[1]), grid))
        if sum(t is not None for t in tiles) >= len(grid) // 2:
            canvas = Image.new("RGB", (COLS * 256, ROWS * 256), (4, 10, 16))
            for (i, j), t in zip(grid, tiles):
                if t is not None:
                    canvas.paste(t, (i * 256, j * 256))
            inv = src[3]
            break
    if canvas is None:
        return None
    left, top = int((cx - xs) * 256 - W / 2), int((cy - ys) * 256 - H / 2)
    view = canvas.crop((left, top, left + W, top + H)).convert("L")
    if inv:
        view = ImageOps.invert(view)
    view = ImageOps.autocontrast(view, cutoff=1)
    img = ImageOps.colorize(view, black=(2, 10, 16), mid=(8, 60, 90), white=(160, 235, 255)).convert("RGB")
    d = ImageDraw.Draw(img)

    def px(la, lo):
        x, y = _xy(la, lo, z)
        return (x - cx) * 256 + W / 2, (y - cy) * 256 + H / 2

    if bbox:
        x0, y0 = px(bbox[1], bbox[2])
        x1, y1 = px(bbox[0], bbox[3])
        if 30 < x1 - x0 < W * 3:
            d.rectangle([x0, y0, x1, y1], outline=(0, 220, 255), width=2)
    if path and len(path) > 1:                          # route: glow + bright line, then the start dot
        pts = [px(la, lo) for la, lo in path]
        d.line(pts, fill=(0, 90, 130), width=11, joint="curve")
        d.line(pts, fill=(255, 190, 60), width=5, joint="curve")
    if start:
        sx, sy = px(*start)
        d.ellipse([sx - 9, sy - 9, sx + 9, sy + 9], fill=(0, 230, 255), outline=(255, 255, 255), width=2)
    if marker:
        mx, my = px(*marker)
        if 0 <= mx < W and 0 <= my < H:
            d.ellipse([mx - 16, my - 16, mx + 16, my + 16], outline=(0, 230, 255), width=3)
            d.ellipse([mx - 4, my - 4, mx + 4, my + 4], fill=(255, 170, 40))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=82)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

def _card(st, anim="", focus=True):
    data = render(st["lat"], st["lon"], st["z"], st.get("marker"), st.get("bbox") if st["z"] < 16 else None,
                  st.get("path"), st.get("start"))
    if not data:
        return None
    gmaps = f"https://www.google.com/maps/@{st['lat']:.6f},{st['lon']:.6f},{st['z']}z"
    return {"id": "map", "kind": "map", "title": f"Map // {st['title']}", "image": data, "caption": st["caption"],
            "coords": f"{st['lat']:.4f}°, {st['lon']:.4f}°  Z{st['z']}",
            "attribution": "© OpenStreetMap contributors", "anim": anim, "focus": focus,
            "text": st.get("text", ""),
            "sources": ([{"title": "Google Maps", "url": st["links"]["google"]}, {"title": "Waze", "url": st["links"]["waze"]},
                         {"title": "Yandex Maps", "url": st["links"]["yandex"]}] if st.get("links")
                        else [{"title": "Open in Google Maps", "url": gmaps}])}

_home = {}

def home():
    """Where you are (city, region, country, lat, lon), from Windows location + one reverse lookup, cached."""
    if _home.get("t", 0) > time.time() - 6 * 3600 or _home.get("fail", 0) > time.time() - 300:
        return _home                                    # after a failure, don't retry (and wait) for 5 minutes
    try:
        from polaris.skills.route import locate
        pos = locate()
        if not pos:
            return _home
        d = json.loads(_get("https://nominatim.openstreetmap.org/reverse?format=jsonv2&zoom=10&accept-language=en"
                            "&lat=%f&lon=%f" % pos))
        a = d.get("address", {})
        _home.update(lat=pos[0], lon=pos[1], city=a.get("city") or a.get("town") or a.get("province") or "",
                     region=a.get("state") or a.get("province") or "", country=a.get("country") or "", t=time.time())
    except Exception as e:
        log.warning("home lookup: %s", e)
        _home["fail"] = time.time()
    return _home

def llm_fix_place(llm, heard):
    """English speech recognition mangles local names ('Toutrash Stadium' = Tüpraş Stadyumu, 'Kojale' = Kocaeli).
    Ask the local LLM what was most likely meant, given where the user is."""
    if llm is None:
        return None
    h = home()
    where = ", ".join(x for x in (h.get("city"), h.get("region"), h.get("country")) if x) or "unknown"
    try:
        if not llm.available():
            return None
        out = llm.chat([{"role": "system", "content":
            "An English speech recognizer often misspells non-English place names, writing what they sound like in "
            "English. Given the heard text and where the user is, reply with the real place they most likely meant, "
            "in its usual local spelling (e.g. 'Toutrash Stadium' -> 'Tüpraş Stadyumu', 'Kojale' -> 'Kocaeli', "
            "'basic trash' -> 'Beşiktaş'). Keep the kind of place the user named (a stadium stays a stadium, not "
            "the district it is in). Give up to 3 candidates, most likely first; if the text already is a real, "
            'correctly spelled place, return it as the only candidate. Reply ONLY with JSON {"places": ["...", ...]}.'},
            {"role": "user", "content": f"User location: {where}\nHeard: {heard}"}],
            json_mode=True, temperature=0, num_predict=80)
        d = json.loads(out)
        cands = d.get("places") or ([d["place"]] if d.get("place") else [])
        return [str(c).strip() for c in cands if str(c).strip() and fold(str(c)) != fold(heard)][:3]
    except Exception as e:
        log.warning("llm place fix: %s", e)
        return None

def smart_geocode(place, near, local, llm):
    """geocode + common-sense check: if nothing is found, or the hit is on another continent while a better
    reading of the words exists near you, use the corrected name."""
    alias = learn.place_alias(place)                       # corrected once before: no need to ask again
    if alias:
        place = alias
    info = geocode(place, near, local)
    h = home() if llm is not None else {}
    far = bool(info and h.get("lat") and _km(h["lat"], h["lon"], info["lat"], info["lon"]) > 1500)
    famous = bool(info and info.get("imp", 0) >= 0.45)          # Madrid, Paris...: far but clearly meant
    if info and (not far or famous):
        return info, place
    bias = near or ({"lat": h["lat"], "lon": h["lon"], "title": h.get("city", "")} if h.get("lat") else None)
    for fixed in llm_fix_place(llm, place) or []:
        info2 = geocode(fixed, bias, local)
        if info2 and (not info or not h.get("lat") or _km(h["lat"], h["lon"], info2["lat"], info2["lon"]) < 1500):
            log.info("place fixed by LLM: '%s' -> '%s'", place, fixed)
            learn.learn_place_alias(place, fixed)
            return info2, fixed
    return info, place

class ShowMap(Skill):
    name = "map.show"
    description = ("Show a place on a map on the stage (country, city, street, landmark). "
                   "zoom can be: street, building, neighborhood, city, region, country")
    risk = "none"
    slow = True
    params = {"place": "place name; defaults to the current topic", "zoom": "optional zoom level word",
              "local": "true to search near the open map (neighborhood, street)"}

    def __init__(self, ctx, llm=None):
        self.ctx, self.llm = ctx, llm

    def run(self, args):
        place = (args.get("place") or self.ctx.topic or "").strip(" .?")
        if not place:
            return Result(False, "Which place should I show?")
        if len(place) < 3 or place.lower() in _STOP:
            return Result(False, "I didn't catch the place name. Could you say it again?")
        known = learn.best_place(place, _VOCAB.places())
        if known and known != place:
            log.info("place fixed: '%s' -> '%s'", place, known)
            place = known
        level = (args.get("zoom") or "").lower().strip()
        near = self.ctx.map
        local = bool(args.get("local")) and bool(near)
        info, place = smart_geocode(place, near, local, self.llm)
        title0 = info["name"].split(",")[0].strip() if info else place
        wiki_f = _POOL.submit(websearch.wikipedia, title0) if info and not level and not local else None
        if not info:
            return Result(False, f"I couldn't find {place} on the map.")
        fit = fit_zoom(info["bbox"], 18)
        z = max(16, min(fit, 18)) if level == "street" else _LEVELS.get(level) or fit
        city = (near.get("city") or near["title"]) if local else info["name"].split(",")[0].strip()
        st = {"lat": info["lat"], "lon": info["lon"], "z": z, "title": info["name"].split(",")[0].strip(),
              "caption": _short(info["name"]), "marker": (info["lat"], info["lon"]), "bbox": info["bbox"], "city": city}
        card = _card(st, "in", True)
        if not card:
            return Result(False, "I couldn't load the map tiles. Check your internet connection.")
        self.ctx.map = st
        learn.learn_place(st["title"])
        say = f"Showing {st['title']}." if local else ""
        if not level and not local:
            try:
                wiki = wiki_f.result(timeout=6) if wiki_f else None
            except Exception:
                wiki = None
            if wiki:
                say = re.split(r"(?<=[.!?])\s+", wiki["extract"])[0][:240] + " Here it is on the map."
                self.ctx.topic = wiki["title"]
        return Result(True, say, card)

class ZoomMap(Skill):
    name = "map.zoom"
    description = "Zoom the open map in or out (a bit, a lot, all the way, or to a level like street, city, country)"
    risk = "none"
    params = {"direction": "in or out", "amount": "bit | lot | max | street | city | country"}

    def __init__(self, ctx):
        self.ctx = ctx

    def run(self, args):
        st = self.ctx.map
        if not st:
            return Result(False, "There is no map open yet. Which place should I show?")
        zin = (args.get("direction") or "in").lower() != "out"
        amount = (args.get("amount") or "bit").lower()
        z = st["z"]
        if amount in _LEVELS:
            nz = _LEVELS[amount]
        elif amount in ("max", "maximum"):
            nz = MAXZ if zin else 2
        elif any(k in amount for k in ("lot", "much", "way")):
            nz = z + (3 if zin else -3)
        else:
            nz = z + (1 if zin else -1)
        nz = max(2, min(MAXZ, nz))
        if nz == z:
            return Result(True, "That's as close as it goes." if zin else "That's the widest view.")
        st["z"] = nz
        card = _card(st, "in" if nz > z else "out", True)
        if not card:
            st["z"] = z
            return Result(False, "I couldn't load the map tiles.")
        return Result(True, "", card)

class PanMap(Skill):
    name = "map.pan"
    description = "Move the open map north, south, east or west"
    risk = "none"
    params = {"direction": "north | south | east | west"}

    def __init__(self, ctx):
        self.ctx = ctx

    def run(self, args):
        st = self.ctx.map
        if not st:
            return Result(False, "There is no map open yet.")
        d = (args.get("direction") or "north").lower()
        dx = (W * 0.35 / 256) * (1 if d == "east" else -1 if d == "west" else 0)
        dy = (H * 0.35 / 256) * (1 if d == "south" else -1 if d == "north" else 0)
        cx, cy = _xy(st["lat"], st["lon"], st["z"])
        old = (st["lat"], st["lon"])
        st["lat"], st["lon"] = _ll(cx + dx, cy + dy, st["z"])
        card = _card(st, "pan", True)
        if not card:
            st["lat"], st["lon"] = old
            return Result(False, "I couldn't load the map tiles.")
        return Result(True, "", card)