import base64
import io
import json
import logging
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger("polaris.websearch")
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/124.0 Safari/537.36")
_API_UA = "JarvisDesktopAssistant/1.0 (local personal assistant)"
_SRC_TAIL = re.compile(r"\s+[|\-–—]\s+[^|\-–—]{2,40}$")
_SKIP_IMG = ("flag", "coat_of", "icon", "logo", "emblem", "symbol", "seal", "locator", "commons-logo", "wiki", "stub")

def _ddgs():
    try:
        from ddgs import DDGS
    except ImportError:
        from duckduckgo_search import DDGS
    return DDGS()

def _get(url, timeout=6, ua=_API_UA, accept="application/json"):
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def clip(text, n=220):
    text = " ".join((text or "").split())
    if len(text) <= n:
        return text
    cut = text[:n]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[:end + 1] if end > 80 else cut.rstrip() + "..."

def headline(title):
    t = _SRC_TAIL.sub("", title).strip().rstrip(".…").replace("...", "")
    return (t[:107].rsplit(" ", 1)[0] + "…") if len(t) > 110 else t

def search(query, n=5):
    try:
        with _ddgs() as d:
            return list(d.text(query, max_results=n))
    except Exception as e:
        log.warning("web araması başarısız: %s", e)
        return []

def fetch(url, limit=2500):
    try:
        import trafilatura
        html = trafilatura.fetch_url(url)
        return (trafilatura.extract(html) or "")[:limit] if html else ""
    except Exception as e:
        log.warning("sayfa alınamadı %s: %s", url, e)
        return ""

# ---------- Wikipedia ve arXiv ----------
def wikipedia(topic):
    """Dönüş: {title, description, extract, image, image_small, url} ya da None."""
    try:
        q = urllib.parse.quote(topic)
        sr = json.loads(_get(f"https://en.wikipedia.org/w/api.php?action=opensearch&search={q}&limit=1&namespace=0&format=json"))
        if not sr[1]:
            return None
        title = sr[1][0]
        s = json.loads(_get("https://en.wikipedia.org/api/rest_v1/page/summary/"
                            + urllib.parse.quote(title.replace(" ", "_"), safe="")))
        if s.get("type") != "standard" or not s.get("extract"):
            return None
        small = (s.get("thumbnail") or {}).get("source", "") or (s.get("originalimage") or {}).get("source", "")
        big = re.sub(r"/(\d+)px-", "/640px-", small) if small else ""
        return {"title": s.get("title", title), "description": s.get("description", ""), "extract": s["extract"],
                "image": big, "image_small": small,
                "url": ((s.get("content_urls") or {}).get("desktop") or {}).get("page", "")}
    except Exception as e:
        log.warning("wikipedia başarısız: %s", e)
        return None

def wikipedia_full(title, limit=4500):
    """Makalenin düz metni (ilk `limit` karakter): 'daha fazla anlat' için kaynak."""
    try:
        data = json.loads(_get("https://en.wikipedia.org/w/api.php?action=query&prop=extracts&explaintext=1"
                               "&exsectionformat=plain&redirects=1&format=json&titles=" + urllib.parse.quote(title),
                               timeout=8))
        page = next(iter(data["query"]["pages"].values()))
        return (page.get("extract") or "")[:limit]
    except Exception as e:
        log.warning("wikipedia tam metin başarısız: %s", e)
        return ""

def arxiv(topic, n=4):
    """Konuyla ilgili makaleler: [{title, authors, year, url, summary}]"""
    try:
        q = urllib.parse.quote(f'all:"{topic}"')
        data = _get(f"https://export.arxiv.org/api/query?search_query={q}&start=0&max_results={n}&sortBy=relevance",
                    timeout=8, accept="application/atom+xml")
        ns = {"a": "http://www.w3.org/2005/Atom"}
        out = []
        for e in ET.fromstring(data).findall("a:entry", ns):
            out.append({"title": " ".join((e.findtext("a:title", "", ns) or "").split()),
                        "authors": [a.findtext("a:name", "", ns) for a in e.findall("a:author", ns)][:3],
                        "year": (e.findtext("a:published", "", ns) or "")[:4],
                        "url": e.findtext("a:id", "", ns) or "",
                        "summary": clip(e.findtext("a:summary", "", ns) or "", 300)})
        return out
    except Exception as e:
        log.warning("arxiv başarısız: %s", e)
        return []

# ---------- images: Python downloads, shrinks and embeds them in the card as data URIs ----------
def inline_image(url, max_w=560):
    try:
        if url.startswith("//"):
            url = "https:" + url
        if not url.lower().startswith(("http://", "https://")):
            return ""
        with urllib.request.urlopen(urllib.request.Request(
                url, headers={"User-Agent": _UA, "Accept": "image/*,*/*;q=0.8"}), timeout=5) as r:
            data = r.read(3_000_000)
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        im.load()
        im = im.convert("RGB")
        if im.width > max_w:
            im = im.resize((max_w, max(1, int(im.height * max_w / im.width))))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=78, optimize=True)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as e:
        log.debug("görsel alınamadı %s: %s", url[:80], e)
        return ""

def _first_ok(urls, max_w):
    for u in urls:
        if u:
            d = inline_image(u, max_w)
            if d:
                return d
    return ""

def _inline_many(groups, max_w, budget=7.0):
    if not groups:
        return []
    pool = ThreadPoolExecutor(max_workers=min(6, len(groups)))
    futs = [pool.submit(_first_ok, g, max_w) for g in groups]
    out, end = [], time.time() + budget
    for f in futs:
        try:
            out.append(f.result(timeout=max(0.2, end - time.time())))
        except Exception:
            out.append("")
    pool.shutdown(wait=False)
    return out

def _wiki_image_candidates(topic):
    """Konunun Wikipedia makalesinde kullanılan fotoğraflar: alakalı ve güvenli. [([url], başlık), ...]"""
    try:
        w = wikipedia(topic)
        title = (w or {}).get("title") or topic
        data = json.loads(_get("https://en.wikipedia.org/api/rest_v1/page/media-list/"
                               + urllib.parse.quote(title.replace(" ", "_"), safe="")))
        out = []
        for it in data.get("items", []):
            if it.get("type") != "image":
                continue
            name = (it.get("title") or "").lower()
            if name.endswith(".svg") or any(k in name for k in _SKIP_IMG):
                continue
            ss = it.get("srcset") or []
            if not ss:
                continue
            src = ss[-1].get("src", "")
            src = "https:" + src if src.startswith("//") else src
            cap = ((it.get("caption") or {}).get("text") or name.replace("file:", ""))[:80]
            out.append(([src], cap))
        return out
    except Exception as e:
        log.debug("wikipedia görselleri alınamadı: %s", e)
        return []

def _ddgs_images(query, n):
    try:
        with _ddgs() as d:
            try:
                return list(d.images(query, max_results=n, safesearch="on"))
            except TypeError:
                return list(d.images(query, max_results=n))
    except Exception as e:
        log.warning("görsel araması başarısız: %s", e)
        return []

def images(query, n=6, inline=True, wiki=True, skip=0):
    """wiki=True: önce konunun Wikipedia fotoğrafları, yetmezse güvenli web görsel araması.
    skip: baştaki kaç Wikipedia görselini atla (kapak görseli zaten kartta olduğunda)."""
    cands = _wiki_image_candidates(query)[skip:] if wiki else []
    if len(cands) < 3:
        for r in _ddgs_images(query, n + 4):
            cands.append(([r.get("thumbnail") or "", r.get("image") or ""], r.get("title") or ""))
    cands = [c for c in cands if any(c[0])]
    if not inline:
        return [{"src": g[0] or (g[1] if len(g) > 1 else ""), "title": t} for g, t in cands[:n]]
    datas = _inline_many([g for g, _ in cands[:n + 3]], 560)
    return [{"src": d, "title": t} for d, (_, t) in zip(datas, cands) if d][:n]

def news(query, n=6, inline=True):
    try:
        with _ddgs() as d:
            res = list(d.news(query, max_results=n))
    except Exception as e:
        log.warning("haber araması başarısız: %s", e)
        return []
    items, seen = [], set()
    for r in res:
        title = (r.get("title") or "").strip()
        if not title or title in seen:
            continue
        seen.add(title)
        items.append({"title": title, "source": r.get("source") or "", "date": (r.get("date") or "")[:10],
                      "image": r.get("image") or "", "url": r.get("url") or "",
                      "text": clip(r.get("body") or "", 180)})
    if inline and items:
        for it, d in zip(items, _inline_many([[it["image"]] for it in items], 480)):
            it["image"] = d
    return items