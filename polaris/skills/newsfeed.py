"""News engine for the stage: many fresh stories, fast.
- Curated RSS feeds (tech first) + feeds Jarvis learned (learned_recipes.json) + DuckDuckGo news (last day),
  all fetched in parallel; each feed cached for 10 min and pre-warmed in the background -> the stage opens instantly.
- Only the last 24 h. Same story from several outlets is merged (title similarity) and counts as importance.
- Order: flagged important (breaking/urgent/live) -> technology -> the rest by importance (coverage + recency).
- Result is tabbed: Top, Tech, World, Türkiye, Science, Saved (and the topic tab for "news about X")."""
import email.utils
import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from polaris.core.text import fold

log = logging.getLogger("polaris.newsfeed")

FEEDS = {
    "Tech": [("The Verge", "https://www.theverge.com/rss/index.xml"),
             ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index"),
             ("TechCrunch", "https://techcrunch.com/feed/"),
             ("Hacker News", "https://hnrss.org/frontpage?points=120"),
             ("Wired", "https://www.wired.com/feed/rss"),
             ("MIT Tech Review", "https://www.technologyreview.com/feed/"),
             ("Engadget", "https://www.engadget.com/rss.xml")],
    "World": [("BBC", "https://feeds.bbci.co.uk/news/world/rss.xml"),
              ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml"),
              ("The Guardian", "https://www.theguardian.com/world/rss"),
              ("NPR", "https://feeds.npr.org/1001/rss.xml"),
              ("DW", "https://rss.dw.com/rdf/rss-en-all")],
    "Türkiye": [("Anadolu Agency", "https://www.aa.com.tr/en/rss/default?cat=guncel"),
                ("Daily Sabah", "https://www.dailysabah.com/rssFeed/turkiye"),
                ("Hürriyet Daily News", "https://www.hurriyetdailynews.com/rss")],
    "Science": [("ScienceDaily", "https://www.sciencedaily.com/rss/top.xml"),
                ("Nature", "https://www.nature.com/nature.rss"),
                ("Phys.org", "https://phys.org/rss-feed/")],
}
_TECH = re.compile(r"\b(?:ai|a\.i\.|artificial intelligence|openai|anthropic|claude|gpt|llm|chip|chips|semiconductor|nvidia|"
                   r"apple|google|microsoft|meta|amazon|tesla|spacex|robot\w*|software|app|apps|startup|cyber\w*|hack\w*|"
                   r"quantum|smartphone|iphone|android|windows|linux|tech\w*|computer\w*|gpu|data cent(?:er|re)s?|crypto\w*|"
                   r"bitcoin|5g|satellite|electric vehicle|ev|battery|algorithm|internet|browser|cloud)\b", re.I)
_BREAKING = re.compile(r"^\s*(?:breaking|urgent|just in|developing|live|son dakika|flash)\b|\b(?:breaking|live|update)\s*[:|]"
                       r"|\blive updates\b", re.I)     # not 'urgent restructure' in the middle of a headline
_ADS = re.compile(r"\b(?:promo\s+codes?|coupons?|discount\s+codes?|deals?\s+under|best\s+\w+\s+deals|sponsored)\b", re.I)
_TTL, _DAY = 600, 86400
_cache = {}                     # url -> (time, items)
_lock = threading.Lock()
_pool = ThreadPoolExecutor(12, thread_name_prefix="news")


def _ts(s):
    if not s:
        return 0.0
    s = s.strip()
    try:
        return email.utils.parsedate_to_datetime(s).timestamp()
    except (TypeError, ValueError, IndexError):
        pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0

def _img(it, desc):
    for c in it.iter():
        tag = c.tag.split("}")[-1]
        if tag in ("content", "thumbnail") and c.get("url") and (c.get("medium") in (None, "image") or "image" in (c.get("type") or "image")):
            return c.get("url")
        if tag == "enclosure" and "image" in (c.get("type") or "") and c.get("url"):
            return c.get("url")
    m = re.search(r'<img[^>]+src=["\']([^"\']+)', desc or "")
    return m.group(1) if m else ""

def parse(data, source):
    root = ET.fromstring(data)
    out = []
    for it in root.iter():
        if it.tag.split("}")[-1] not in ("item", "entry"):
            continue
        kids = {}
        for c in it:
            kids.setdefault(c.tag.split("}")[-1], c)
        title = " ".join(((kids["title"].text or "") if "title" in kids else "").split())
        if not title:
            continue
        link = ""
        if "link" in kids:
            link = (kids["link"].text or kids["link"].get("href") or "").strip()
        d = kids.get("description") if "description" in kids else kids.get("summary") if "summary" in kids else kids.get("encoded")
        desc = d.text if d is not None else ""
        date = next((kids[k].text for k in ("pubDate", "published", "updated", "date") if k in kids and kids[k].text), "")
        out.append({"title": title, "url": link, "source": source, "ts": _ts(date), "image": _img(it, desc),
                    "text": " ".join(re.sub(r"<[^>]+>", " ", desc or "").split())[:220]})
    return out

def _feed(source, url):
    now = time.time()
    with _lock:
        hit = _cache.get(url)
    if hit and now - hit[0] < _TTL:
        return hit[1]
    from polaris.skills.recipes import http_get
    try:
        items = parse(http_get(url, timeout=6)[0], source)
    except Exception as e:
        log.info("feed failed %s: %s", source, e)
        items = hit[1] if hit else []
    with _lock:
        _cache[url] = (now, items)
    return items

def _learned():
    from polaris.skills import recipes
    return [(r.get("title") or "Saved", r["url"]) for r in recipes._load(recipes.STORE).values()
            if r.get("type") == "rss" and r.get("url")]

def _ddg(query, n=30):
    from polaris.skills import websearch
    try:
        with websearch._ddgs() as d:
            res = list(d.news(query, max_results=n, timelimit="d"))
    except Exception as e:
        log.info("ddg news failed: %s", e)
        return []
    return [{"title": (r.get("title") or "").strip(), "url": r.get("url") or "", "source": r.get("source") or "",
             "ts": _ts(r.get("date") or ""), "image": r.get("image") or "", "text": (r.get("body") or "")[:220]}
            for r in res if r.get("title")]

def gather(groups, extra=None, budget=7.0):
    """Fetch feeds of the given groups in parallel -> {group: [items]} (only what arrived within budget)."""
    jobs = {}
    for g in groups:
        for src, url in (_learned() if g == "Saved" else FEEDS.get(g, [])):
            jobs[_pool.submit(_feed, src, url)] = g
    if extra:
        jobs[_pool.submit(*extra[1:])] = extra[0]
    out = {g: [] for g in list(groups) + ([extra[0]] if extra else [])}
    try:
        for f in as_completed(jobs, timeout=budget):
            try:
                out[jobs[f]] += f.result()
            except Exception:
                pass
    except Exception:
        log.info("news: some feeds were too slow, showing what arrived")
    return out

def prewarm():
    """Fill the cache in the background (called at startup and every 10 min)."""
    def loop():
        while True:
            gather(list(FEEDS) + ["Saved"], budget=30)
            time.sleep(_TTL - 30)
    threading.Thread(target=loop, daemon=True, name="news-prewarm").start()


def _words(t):
    return {w for w in re.findall(r"[a-z0-9]{3,}", fold(t)) if w not in _STOP}

_STOP = {"the", "and", "for", "with", "from", "that", "this", "after", "over", "into", "about", "says", "said", "new",
         "will", "has", "have", "are", "was", "its", "how", "why", "what", "who", "amid", "more", "than", "out"}

def rank(items, max_age=_DAY, tech_first=True):
    now = time.time()
    items = [x for x in items if not _ADS.search(x["title"])]
    fresh = [x for x in items if x["ts"] and now - x["ts"] <= max_age]
    if len(fresh) < 8:                                   # some feeds have no dates: keep undated ones at the end
        fresh += [x for x in items if not x["ts"]][:20]
    clusters = []                                        # merge the same story from several outlets
    for it in sorted(fresh, key=lambda x: -x["ts"]):
        w = _words(it["title"])
        for c in clusters:
            common = len(w & c["w"])
            if common >= 3 and common / max(1, min(len(w), len(c["w"]))) >= 0.5:
                c["n"].add(it["source"])
                if not c["it"]["image"] and it["image"]:
                    c["it"]["image"] = it["image"]
                break
        else:
            clusters.append({"it": dict(it), "w": w, "n": {it["source"]}})
    out = []
    for c in clusters:
        it = c["it"]
        age_h = (now - it["ts"]) / 3600 if it["ts"] else 24
        it["important"] = bool(_BREAKING.search(it["title"])) or len(c["n"]) >= 3
        it["tech"] = bool(_TECH.search(it["title"] + " " + it["text"][:120]))
        it["score"] = len(c["n"]) * 1.5 + max(0.0, 1 - age_h / 24) * 2 + (0.5 if it["image"] else 0)
        it["also"] = len(c["n"]) - 1
        out.append(it)
    out.sort(key=lambda x: (not x["important"], not (tech_first and x["tech"]), -x["score"]))
    return out

def _view(it):
    age = time.time() - it["ts"] if it["ts"] else None
    ago = "" if age is None else (f"{int(age // 60)}m ago" if age < 3600 else f"{int(age // 3600)}h ago")
    meta = " • ".join(x for x in (it["source"], ago, f"+{it['also']} sources" if it.get("also") else "") if x)
    return {"title": it["title"], "url": it["url"], "source": it["source"], "date": ago, "meta": meta,
            "image": it["image"], "text": it["text"], "important": it.get("important", False), "tech": it.get("tech", False)}

def _match(items, topic):
    keys = _words(topic)
    if not keys:
        return items
    return [x for x in items if keys & _words(x["title"] + " " + x["text"])]

def build(topic="", source=None):
    """-> (tabs, spoken_headlines). tabs = [{"name", "items"}]"""
    groups = list(FEEDS) + ["Saved"]
    extra = None
    if fold(topic).strip() in ("turkey", "turkiye", "turkiyes", "turkish"):   # not the bird / Thanksgiving
        topic = "Türkiye"
    if topic:
        extra = ("_q", _ddg, topic + (f" {source}" if source else ""), 30)
    got = gather(groups, extra)
    every = [x for g in groups for x in got.get(g, [])]
    tabs = []
    if source:                                           # "news about Turkey from Anadolu Agency"
        s = fold(source)
        from polaris.core.text import sounds_like
        pool = [x for x in every if sounds_like(fold(x["source"]), s) >= 0.7 or s in fold(x["source"])]
        hits = _match(pool, topic) if topic else pool
        name = source.title()
        if hits:
            tabs.append({"name": name + (f" // {topic}" if topic else ""), "items": rank(hits, tech_first=False)})
        if pool and hits is not pool:
            tabs.append({"name": name, "items": rank(pool, tech_first=False)})
    if topic == "Türkiye":
        mine = got.get("Türkiye", []) + _match(every, "Turkey Türkiye Turkish Ankara Istanbul Erdogan") + got.get("_q", [])
        tabs.append({"name": "Türkiye", "items": rank(mine, tech_first=False)})
    elif topic:
        mine = _match(every, topic) + got.get("_q", [])
        if mine:
            tabs.append({"name": topic.title(), "items": rank(mine, tech_first=False)})
    tabs.append({"name": "Top", "items": rank(every)})
    for g in groups:
        if got.get(g) and g not in {t["name"] for t in tabs}:
            tabs.append({"name": g, "items": rank(got[g], tech_first=(g == "Top"))})
    for t in tabs:
        t["items"] = [_view(x) for x in t["items"][:60]]
    tabs = [t for t in tabs if t["items"]]
    return tabs


# ---------------- location-aware topic news ("car theft news", "murder news") ----------------
_loc = {}

def location(cfg_city=""):
    """{'city', 'region', 'country', 'cc'} from Config.CITY or IP geolocation (cached for the session)."""
    if _loc:
        return _loc
    import json
    from polaris.skills.recipes import http_get
    try:
        d = json.loads(http_get("https://ipwho.is/", timeout=5)[0])
        if d.get("success"):
            _loc.update(city=d.get("city") or "", region=d.get("region") or "", country=d.get("country") or "",
                        cc=(d.get("country_code") or "").upper())
    except Exception as e:
        log.info("location lookup failed: %s", e)
    if cfg_city:
        _loc["city"] = cfg_city
    return _loc

_plans = {}

def _plan(topic, cc):
    """One LLM call (cached): the topic in the local language + a few synonym phrases in both languages.
    A headline matches when ALL words of one phrase appear in it (word stems), e.g. 'car theft' ->
    'stolen car', 'car thief', 'araba hırsızlığı', 'oto hırsızı'; exclude 'grand theft auto'."""
    if topic in _plans:
        return _plans[topic]
    plan = {"local": "", "phrases": [topic], "exclude": []}
    known = _TR.get(fold(topic).strip()) if cc == "TR" else None
    if known:                                            # the 4B model translates crime words badly ('kilo öldürme')
        plan.update(local=known[0], phrases=[topic] + list(known[1]), exclude=list(known[2]))
    else:
        plan = _plan_llm(topic, cc, plan)
    if plan["local"]:
        plan["phrases"].append(plan["local"])
    norm = lambda ps: [[_stem(w) for w in fold(p).split() if len(w) >= 3] for p in ps]
    plan["match"] = [m for m in norm(plan["phrases"]) if m][:14]
    plan["bad"] = [m for m in norm(plan["exclude"]) if m][:6]
    _plans[topic] = plan
    return plan

_GAME = ("video game", "gta", "grand theft auto", "oyun")
_TR = {   # topic -> (Turkish query, synonym phrases EN+TR, exclude)
    "car theft": ("araç hırsızlığı", ("stolen car", "car thief", "car thieves", "vehicle theft", "oto hırsızlığı",
                                       "araba hırsızlığı", "araç çaldı", "otomobil çalan", "oto hırsızı"), _GAME),
    "theft": ("hırsızlık", ("stolen", "thief", "thieves", "burglary", "hırsız", "çaldı", "çalındı"), _GAME),
    "murder": ("cinayet", ("murdered", "killed", "homicide", "stabbed", "shot dead", "cinayet", "öldürüldü",
                           "öldürdü", "bıçaklı", "silahlı saldırı"), _GAME + ("drone strike", "airstrike")),
    "robbery": ("soygun", ("robbed", "robber", "heist", "soygun", "gasp"), _GAME),
    "fraud": ("dolandırıcılık", ("scam", "fraudster", "dolandırıcı", "dolandırıcılık"), ()),
    "drugs": ("uyuşturucu", ("drug", "narcotics", "cocaine", "uyuşturucu", "narkotik"), ()),
    "fire": ("yangın", ("blaze", "wildfire", "yangın", "alev"), ("ceasefire", "fired", "fire coach")),
    "earthquake": ("deprem", ("quake", "tremor", "magnitude", "deprem", "sarsıntı"), ()),
    "traffic accident": ("trafik kazası", ("car crash", "road accident", "collision", "trafik kazası", "kaza"), _GAME),
    "accident": ("kaza", ("crash", "collision", "kaza", "kazası"), _GAME),
    "flood": ("sel", ("flooding", "flash flood", "sel baskını", "su baskını"), ()),
    "protest": ("protesto", ("protesters", "demonstration", "rally", "protesto", "eylem"), ()),
    "election": ("seçim", ("vote", "voters", "ballot", "seçim", "sandık"), ()),
    "inflation": ("enflasyon", ("consumer prices", "cpi", "enflasyon", "fiyat artışı"), ()),
    "shooting": ("silahlı saldırı", ("gunman", "shot", "gunfire", "silahlı saldırı", "kurşun"), _GAME),
    "kidnapping": ("kaçırma", ("abducted", "kidnapped", "kaçırıldı", "alıkoyma"), ()),
    "terror attack": ("terör saldırısı", ("terrorist", "bombing", "explosion", "terör", "patlama"), _GAME),
}

def _plan_llm(topic, cc, plan):
    try:
        import json
        from polaris.core.config import Config
        from polaris.llm.ollama import OllamaClient
        lang = "Turkish" if cc == "TR" else "the main language of country code " + (cc or "US")
        out = json.loads(OllamaClient(Config()).chat([
            {"role": "system", "content": "Help match news headlines to a topic. Reply ONLY JSON "
             '{"local": "<the topic translated to ' + lang + ', exactly, no extra words>", '
             '"phrases": ["<4-8 short phrases of 1-3 words, in English AND ' + lang + ', that a headline about exactly this '
             'topic would contain, like synonyms; no generic words like news, case, update, incident>"], '
             '"exclude": ["<2-4 phrases that mean something else, e.g. a video game title>"]}'},
            {"role": "user", "content": topic}], json_mode=True, temperature=0.0, num_predict=220))
        if isinstance(out, dict):
            plan["local"] = str(out.get("local") or "")[:60]
            plan["phrases"] += [p for p in out.get("phrases") or [] if isinstance(p, str)]
            plan["exclude"] = [p for p in out.get("exclude") or [] if isinstance(p, str)]
    except Exception as e:
        log.info("news plan failed: %s", e)
    # single generic words from the small model ('kilo', 'case') would match everything: keep 1-word phrases only
    # when they are the topic itself or long and specific
    tw = set(fold(topic).split())
    plan["phrases"] = [p for p in plan["phrases"] if len(p.split()) > 1 or fold(p) in tw or len(p) >= 7]
    return plan

def _stem(w):
    return w[:max(3, min(len(w) - 1, 5))] if len(w) > 4 else w

def _bing(query, mkt, n=30):
    import urllib.parse
    from polaris.skills.recipes import http_get
    url = "https://www.bing.com/news/search?" + urllib.parse.urlencode({"q": query, "format": "rss", "setmkt": mkt,
                                                                         "qft": 'interval="7"', "count": n})
    try:
        items = parse(http_get(url, timeout=6)[0], "")
    except Exception as e:
        log.info("bing news failed (%s): %s", query, e)
        return []
    for it in items:                                    # Bing puts the outlet in the description/url
        it["source"] = it["source"] or re.sub(r"^www\.", "", urllib.parse.urlparse(
            urllib.parse.parse_qs(urllib.parse.urlparse(it["url"]).query).get("url", [it["url"]])[0]).netloc) or "Bing"
    return items

def _ddg_region(query, region, n=25):
    from polaris.skills import websearch
    try:
        with websearch._ddgs() as d:
            res = list(d.news(query, region=region, max_results=n, timelimit="w"))
    except Exception as e:
        log.info("ddg news failed (%s): %s", query, e)
        return []
    return [{"title": (r.get("title") or "").strip(), "url": r.get("url") or "", "source": r.get("source") or "",
             "ts": _ts(r.get("date") or ""), "image": r.get("image") or "", "text": (r.get("body") or "")[:220]}
            for r in res if r.get("title")]

def _relevant(items, plan):
    out = []
    for x in items:
        words = re.findall(r"[a-z0-9]+", fold(x["title"] + " " + x["text"][:160]))
        has = lambda ph: all(any(w.startswith(st) for w in words) for st in ph)
        if any(has(b) for b in plan["bad"]):
            continue
        if any(has(m) for m in plan["match"]):
            out.append(x)
    return out

def build_local(topic, cfg_city=""):
    """Topic news from everywhere, nearest first: city -> country (in its language too) -> world. Today first;
    if today is thin, the last 3 days. Returns (tabs, loc, note)."""
    loc = location(cfg_city)
    city, country, cc = loc.get("city", ""), loc.get("country", ""), loc.get("cc", "")
    pf = _pool.submit(_plan, topic, cc)
    mkt = {"TR": "tr-TR", "DE": "de-DE", "FR": "fr-FR", "ES": "es-ES", "IT": "it-IT", "GB": "en-GB"}.get(cc, "en-US")
    jobs = [_pool.submit(_bing, topic, "en-US"), _pool.submit(_bing, topic, "en-GB"),
            _pool.submit(_ddg_region, topic, "wt-wt")]
    try:
        plan = pf.result(timeout=8)
    except Exception:
        plan = {"local": "", "match": [[_stem(w) for w in fold(topic).split()]], "bad": []}
    if plan["local"]:
        jobs += [_pool.submit(_bing, plan["local"], mkt), _pool.submit(_ddg_region, plan["local"], mkt.lower())]
        if city:
            jobs.append(_pool.submit(_bing, f'{plan["local"]} {city}', mkt))
    feeds = gather(list(FEEDS) + ["Saved"], budget=2)
    found = [x for g in feeds.values() for x in g]
    try:
        for f in as_completed(jobs, timeout=6):
            try:
                found += f.result()
            except Exception:
                pass
    except Exception:
        log.info("news: slow sources skipped")
    hits = _relevant(found, plan)
    near_keys = {k for k in (fold(city), fold(loc.get("region", ""))) if k}
    ctry_keys = {fold(country)} | ({"turkiye", "turkey", "turkish", "ankara", "izmir", "bursa", "antalya", "adana"} if cc == "TR" else set())
    local_hosts = (".tr",) if cc == "TR" else ()
    def where(x):
        t = fold(x["title"] + " " + x["text"])
        if any(k in t for k in near_keys):
            return 0
        host = urllib_host(x["url"])
        if any(k in t for k in ctry_keys) or (local_hosts and host.endswith(local_hosts)):
            return 1
        return 2
    note = ""
    pool = [x for x in hits if x["ts"] and time.time() - x["ts"] <= _DAY]
    if len(pool) < 6:
        pool = [x for x in hits if not x["ts"] or time.time() - x["ts"] <= 3 * _DAY]
        note = "Few stories today, showing the last 3 days"
    ranked = rank(pool, max_age=3 * _DAY, tech_first=False)
    ranked.sort(key=lambda x: (where(x), -x["ts"]))
    tabs = [{"name": f"All // {topic}", "items": ranked}]
    near = [x for x in ranked if where(x) == 0]
    ctry = [x for x in ranked if where(x) == 1]
    if near:
        tabs.append({"name": f"Near {city}", "items": near})
    if ctry:
        tabs.append({"name": country, "items": ctry})
    tabs.append({"name": "World", "items": [x for x in ranked if where(x) == 2]})
    for t in tabs:
        t["items"] = [_view(x) for x in t["items"][:60]]
    return [t for t in tabs if t["items"]], loc, note

def urllib_host(url):
    import urllib.parse
    q = urllib.parse.urlparse(url)
    real = urllib.parse.parse_qs(q.query).get("url", [url])[0]
    return urllib.parse.urlparse(real).netloc.lower()


# ---------------- reader: an article as a big stage page ----------------
def read_article(url):
    from polaris.skills.recipes import http_get
    import trafilatura
    html = http_get(url, timeout=10)[0].decode("utf-8", "replace")
    meta = trafilatura.extract_metadata(html, default_url=url)
    text = trafilatura.extract(html, url=url, include_comments=False, include_tables=False, favor_precision=True) or ""
    paras = [p.strip() for p in text.split("\n") if len(p.strip()) > 1][:80]
    img = ""
    m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', html, re.I) or \
        re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image', html, re.I)
    if m:
        img = m.group(1)
    title = (meta.title if meta and meta.title else "") or url
    src = (meta.sitename if meta and meta.sitename else "") or url.split("/")[2]
    date = meta.date if meta and meta.date else ""
    words = sum(len(p.split()) for p in paras)
    return {"kind": "article", "id": "art:" + url, "title": title, "source": src, "date": date, "image": img,
            "url": url, "paras": paras or ["I couldn't extract the text of this page. Use 'open in browser'."],
            "meta": f"{src} • {date} • {max(1, words // 220)} min read" if date else f"{src} • {max(1, words // 220)} min read"}
