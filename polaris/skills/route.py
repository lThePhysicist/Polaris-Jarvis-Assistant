"""Directions: 'route to the nearest gas station', 'directions to Kadıköy', 'walk to the nearest pharmacy'.
Your position comes from Windows location (read locally). Only the start/end coordinates are sent to the
free OpenStreetMap routing service (OSRM); nothing else leaves the PC."""
import json
import logging
import math
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from polaris.core.text import fold
from polaris.skills import maps
from polaris.skills.base import Skill, Result

log = logging.getLogger("polaris.route")
_UA = maps._UA

# spoken words -> OpenStreetMap tags
CATEGORIES = {
    "gas station": '["amenity"="fuel"]', "petrol station": '["amenity"="fuel"]', "fuel": '["amenity"="fuel"]',
    "gas": '["amenity"="fuel"]', "charging station": '["amenity"="charging_station"]',
    "ev charger": '["amenity"="charging_station"]', "pharmacy": '["amenity"="pharmacy"]',
    "hospital": '["amenity"="hospital"]', "atm": '["amenity"="atm"]', "bank": '["amenity"="bank"]',
    "cafe": '["amenity"="cafe"]', "coffee": '["amenity"="cafe"]', "coffee shop": '["amenity"="cafe"]',
    "restaurant": '["amenity"="restaurant"]', "parking": '["amenity"="parking"]',
    "supermarket": '["shop"="supermarket"]', "market": '["shop"~"supermarket|convenience"]',
    "grocery": '["shop"~"supermarket|convenience"]', "grocery store": '["shop"~"supermarket|convenience"]',
    "convenience store": '["shop"="convenience"]', "bakery": '["shop"="bakery"]', "bus stop": '["highway"="bus_stop"]',
    "metro": '["station"="subway"]', "subway": '["station"="subway"]', "police": '["amenity"="police"]',
    "gym": '["leisure"="fitness_centre"]', "mosque": '["amenity"="place_of_worship"]["religion"="muslim"]',
    "toilet": '["amenity"="toilets"]', "post office": '["amenity"="post_office"]',
    "stadium": '["leisure"="stadium"]', "park": '["leisure"="park"]', "museum": '["tourism"="museum"]',
    "university": '["amenity"="university"]', "school": '["amenity"="school"]', "library": '["amenity"="library"]',
    "cinema": '["amenity"="cinema"]', "hotel": '["tourism"="hotel"]', "bus station": '["amenity"="bus_station"]',
    "train station": '["railway"="station"]', "airport": '["aeroway"="aerodrome"]', "mall": '["shop"="mall"]',
    "shopping mall": '["shop"="mall"]', "dentist": '["amenity"="dentist"]', "doctor": '["amenity"="doctors"]',
    "veterinarian": '["amenity"="veterinary"]', "vet": '["amenity"="veterinary"]', "car wash": '["amenity"="car_wash"]',
    "barber": '["shop"="hairdresser"]', "hairdresser": '["shop"="hairdresser"]', "bakery": '["shop"="bakery"]',
}
# shops: Nominatim "special phrases" + the OSM types we accept (so a place merely NAMED "Market" is ignored)
PHRASES = {
    "market": (["supermarket", "convenience store"], {"supermarket", "convenience"}),
    "grocery": (["supermarket", "convenience store"], {"supermarket", "convenience"}),
    "grocery store": (["supermarket", "convenience store"], {"supermarket", "convenience"}),
    "supermarket": (["supermarket"], {"supermarket"}),
    "convenience store": (["convenience store"], {"convenience"}),
    "bakery": (["bakery"], {"bakery"}),
    "stadium": (["stadium"], {"stadium", "sports_centre"}), "park": (["park"], {"park"}),
    "museum": (["museum"], {"museum"}), "hotel": (["hotel"], {"hotel"}), "mall": (["mall"], {"mall"}),
    "shopping mall": (["mall"], {"mall"}), "train station": (["train station"], {"station"}),
    "airport": (["airport"], {"aerodrome"}), "barber": (["hairdresser"], {"hairdresser"}),
    "hairdresser": (["hairdresser"], {"hairdresser"}),
}
_PROFILES = {"driving": ("routed-car", "driving"), "walking": ("routed-foot", "foot"), "cycling": ("routed-bike", "bike")}
_loc = (None, 0.0)

def locate():
    """(lat, lon) from Windows location services (Linux: IP geolocation), cached. None if location is off."""
    global _loc
    if _loc[0] and time.time() - _loc[1] < 600:          # a PC rarely moves; the PowerShell lookup costs seconds
        return _loc[0]
    import sys
    if sys.platform != "win32":                          # Linux: no Windows location API -> IP geolocation (city level)
        import json
        from polaris.skills.recipes import http_get
        try:
            d = json.loads(http_get("https://ipwho.is/", timeout=5)[0])
            pos = (float(d["latitude"]), float(d["longitude"])) if d.get("success") else None
        except Exception as e:
            log.warning("location unavailable: %s", e)
            return None
        if pos:
            _loc = (pos, time.time())
        return pos
    ps = ("Add-Type -AssemblyName System.Device; $w=New-Object System.Device.Location.GeoCoordinateWatcher('High');"
          "$w.Start(); $t=0; while(($w.Status -ne 'Ready') -and ($t -lt 50)){Start-Sleep -Milliseconds 200;$t++};"
          "$c=$w.Position.Location; if(-not $c.IsUnknown){'{0} {1}' -f $c.Latitude.ToString([cultureinfo]::InvariantCulture),"
          "$c.Longitude.ToString([cultureinfo]::InvariantCulture)}; $w.Stop()")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.split()
        pos = (float(out[0]), float(out[1]))
    except Exception as e:
        log.warning("location unavailable: %s", e)
        return None
    _loc = (pos, time.time())
    return pos

def re_sub_view(t):
    """'closest stadium from the view' -> 'stadium'"""
    import re
    return re.sub(r"(?i)\s+(?:from|in|on|near|around)\s+(?:the\s+|this\s+)?(?:view|map|here|screen|area)\s*$", "", t).strip()

def category(text):
    f = " ".join(fold(text).split())
    f = f[:-1] if f.endswith("s") and f[:-1] in CATEGORIES else f
    return f if f in CATEGORIES else None

def _nominatim_near(cat, lat, lon):
    """Fast path: Nominatim search inside a box around you (amenity=... or the category word)."""
    import re
    tag = CATEGORIES[cat]
    m = re.fullmatch(r'\["amenity"="(\w+)"\]', tag)
    for d in (0.03, 0.1, 0.3):
        url = ("https://nominatim.openstreetmap.org/search?format=jsonv2&limit=25&bounded=1&viewbox=%f,%f,%f,%f"
               % (lon - d * 1.4, lat + d, lon + d * 1.4, lat - d))
        if m:
            queries, types = ["&amenity=" + m.group(1)], None
        elif cat in PHRASES:
            queries, types = ["&q=" + urllib.parse.quote(q) for q in PHRASES[cat][0]], PHRASES[cat][1]
        else:
            queries, types = ["&q=" + urllib.parse.quote(cat)], None
        def fetch(q):
            with urllib.request.urlopen(urllib.request.Request(url + q, headers={"User-Agent": _UA}), timeout=5) as r:
                return json.loads(r.read())
        if len(queries) == 1:
            data = fetch(queries[0])
        else:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(len(queries)) as ex:
                data = [x for part in ex.map(fetch, queries) for x in part]
        if types:
            data = [x for x in data if x.get("type") in types]
        pts = [(maps._km(lat, lon, float(x["lat"]), float(x["lon"])), x.get("name") or cat.title(),
                float(x["lat"]), float(x["lon"])) for x in data]
        if pts:
            return min(pts)
    return None

def nearest(cat, lat, lon):
    try:
        hit = _nominatim_near(cat, lat, lon)
        if hit:
            return hit
    except Exception as e:
        log.warning("nominatim nearby: %s", e)
    tag = CATEGORIES[cat]
    for radius in (5000,):
        q = f"[out:json][timeout:10];(node{tag}(around:{radius},{lat},{lon});way{tag}(around:{radius},{lat},{lon}););out center tags 60;"
        try:
            els = maps._overpass(q)
        except Exception as e:
            log.warning("overpass: %s", e)
            return None
        pts = []
        for e in els:
            la, lo = (e.get("lat"), e.get("lon")) if "lat" in e else (e.get("center", {}).get("lat"), e.get("center", {}).get("lon"))
            if la is None:
                continue
            tags = e.get("tags", {})
            name = tags.get("name") or tags.get("brand") or tags.get("operator") or cat.title()
            pts.append((maps._km(lat, lon, la, lo), name, la, lo))
        if pts:
            pts.sort()
            return pts[0]
    return None

def route(a, b, mode="driving"):
    host, prof = _PROFILES.get(mode, _PROFILES["driving"])
    url = (f"https://routing.openstreetmap.de/{host}/route/v1/{prof}/{a[1]:.6f},{a[0]:.6f};{b[1]:.6f},{b[0]:.6f}"
           "?overview=full&geometries=geojson&steps=true")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": _UA}), timeout=12) as r:
        data = json.loads(r.read())
    if data.get("code") != "Ok" or not data.get("routes"):
        return None
    rt = data["routes"][0]
    steps = []
    for leg in rt["legs"]:
        for s in leg["steps"]:
            m = s["maneuver"]
            kind, mod, road = m.get("type", ""), m.get("modifier", ""), s.get("name") or ""
            if kind in ("depart", "arrive") and steps:
                if kind == "arrive":
                    steps.append("Arrive at destination")
                continue
            txt = {"depart": "Head out", "turn": f"Turn {mod}", "roundabout": "Take the roundabout",
                   "rotary": "Take the roundabout", "merge": "Merge", "fork": f"Keep {mod}",
                   "end of road": f"At the end of the road turn {mod}", "new name": "Continue",
                   "continue": f"Keep {mod}" if mod and mod not in ("straight", "uturn") else "Continue", "on ramp": "Take the ramp", "off ramp": "Take the exit"}.get(kind, kind.title())
            if kind == "depart":
                if road:
                    steps.append(f"Start on {road}")
                continue
            if road:
                txt += f" onto {road}"
            dist = s.get("distance", 0)
            if dist >= 50:
                txt += f" ({_dist(dist)})"
            steps.append(txt)
    path = [(c[1], c[0]) for c in rt["geometry"]["coordinates"]]
    return {"km": rt["distance"] / 1000, "min": rt["duration"] / 60, "path": path, "steps": steps}

def _dist(m):
    return f"{m / 1000:.1f} km" if m >= 1000 else f"{int(round(m, -1))} m"

def _mins(mn):
    mn = max(1, round(mn))
    return f"{mn // 60} h {mn % 60} min" if mn >= 60 else f"{mn} min"

def external_links(start, dest, mode="driving"):
    (la, lo), (sla, slo) = dest, start
    gm_mode = {"walking": "walking", "cycling": "bicycling"}.get(mode, "driving")
    ya_mode = {"walking": "pd", "cycling": "bc"}.get(mode, "auto")
    return {
        "google": f"https://www.google.com/maps/dir/?api=1&origin={sla:.6f},{slo:.6f}&destination={la:.6f},{lo:.6f}&travelmode={gm_mode}",
        "waze": f"https://waze.com/ul?ll={la:.6f},{lo:.6f}&navigate=yes",
        "yandex": f"https://yandex.com/maps/?rtext={sla:.6f},{slo:.6f}~{la:.6f},{lo:.6f}&rtt={ya_mode}",
    }

class RouteTo(Skill):
    name = "nav.route"
    description = ("Directions from the user's current location to a place or to the nearest kind of place "
                   "(gas station, pharmacy, cafe, hospital, atm...); shows the route on the map")
    risk = "none"
    slow = True
    params = {"target": "place name or a category like 'gas station'", "mode": "driving | walking | cycling"}

    def __init__(self, ctx, llm=None):
        self.ctx, self.llm = ctx, llm
        threading.Thread(target=locate, daemon=True, name="locate-warm").start()   # first route needn't wait for it

    def run(self, args):
        target = (args.get("target") or "").strip(" .?")
        target = re_sub_view(target)
        mode = (args.get("mode") or "driving").lower()
        if not target:
            return Result(False, "Where do you want to go?")
        start = locate()
        if not start:
            return Result(False, "I can't get your location. Turn on Windows location services and try again.")
        cat = category(target)
        if cat:
            hit = nearest(cat, *start)
            if not hit:
                return Result(False, f"I couldn't find a {cat} near you.")
            _, name, la, lo = hit
            title = name
        else:
            info, target = maps.smart_geocode(target, {"lat": start[0], "lon": start[1], "title": ""}, False, self.llm)
            if not info:
                return Result(False, f"I couldn't find {target}.")
            la, lo, title = info["lat"], info["lon"], info["name"].split(",")[0]
        try:
            rt = route(start, (la, lo), mode)
        except Exception as e:
            log.warning("routing failed: %s", e)
            rt = None
        if not rt:
            return Result(False, "I couldn't calculate a route right now.")
        lats = [p[0] for p in rt["path"]] + [start[0]]
        lons = [p[1] for p in rt["path"]] + [start[1]]
        bbox = (min(lats), max(lats), min(lons), max(lons))
        z = min(maps.fit_zoom(bbox, 17), 17)
        links = external_links(start, (la, lo), mode)
        st = {"lat": (bbox[0] + bbox[1]) / 2, "lon": (bbox[2] + bbox[3]) / 2, "z": z, "title": title,
              "caption": f"{title}  ·  {rt['km']:.1f} km  ·  {_mins(rt['min'])} {mode}",
              "marker": (la, lo), "start": start, "path": rt["path"], "bbox": None, "city": "",
              "text": "\n".join(f"{i + 1}. {s}" for i, s in enumerate(rt["steps"][:6])),
              "links": links}
        card = maps._card(st, "in", True)
        if not card:
            return Result(False, "I couldn't load the map tiles.")
        self.ctx.map = st
        self.ctx.route = {"dest": (la, lo), "start": start, "mode": mode, "title": title, "links": links}
        what = f"The nearest {cat} is {title}" if cat else f"{title} is"
        far = f"{rt['km']:.1f} kilometers" if rt["km"] >= 1 else f"{max(10, int(round(rt['km'] * 1000, -1)))} meters"
        log.info("route: %s -> %s (%.3f km)", start, (la, lo), rt["km"])
        return Result(True, f"{what}, {far} away, about {_mins(rt['min'])} {mode}. "
                            "The route is on the screen.", card)


class OpenNavigation(Skill):
    name = "nav.open"
    description = "Open the last route in Google Maps, Waze or Yandex Maps for turn-by-turn navigation"
    risk = "none"
    params = {"app": "google | waze | yandex"}

    def __init__(self, ctx):
        self.ctx = ctx

    def run(self, args):
        rt = getattr(self.ctx, "route", None)
        if not rt:
            return Result(False, "There is no route yet. Where do you want to go?")
        app = (args.get("app") or "google").lower()
        app = "google" if "google" in app else "waze" if "waze" in app else "yandex" if "yandex" in app else "google"
        webbrowser.open(rt["links"][app])
        return Result(True, f"Opening the route in {app.title()} Maps." if app != "waze" else "Opening the route in Waze.")
