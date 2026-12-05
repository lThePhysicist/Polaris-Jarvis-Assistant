"""Learned recipes: new abilities Jarvis builds for itself when no existing skill can do a request.
No generated code ever runs: a recipe is data, executed by the fixed runners below.

Layer 1 - web recipes (read-only HTTP GET):
  {"type": "rss",  "url": ..., "title": ..., "count": 5}                       headlines from an RSS/Atom feed
  {"type": "json", "url": ..., "path": "rates.TRY", "say": "... {value} ..."}  one value from a JSON API
  {"type": "page", "url": ..., "selector": "h2 a", "count": 5, "title": ...}   headlines/links from a web page
Layer 2 - desktop recipes (steps from a small, fixed set of primitives):
  {"type": "desktop", "steps": [{"do": "open_app", "name": "notepad"}, {"do": "wait", "s": 1},
                                {"do": "hotkey", "keys": "ctrl+n"}, {"do": "type", "text": "hi"},
                                {"do": "click", "window": "Notepad", "control": "File"}, {"do": "focus", "window": "..."}]}

Flow: RecipeBuilder.build(request) finds/creates a recipe -> dry run -> "Shall I save it?" ->
recipe.save stores it in learned_recipes.json and binds the phrase in user_commands.json -> recipe.run."""
import ipaddress
import json
import logging
import os
import re
import socket
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from polaris.core.text import fold
from polaris.skills.base import Result, Skill

log = logging.getLogger("polaris.recipes")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STORE = os.path.join(_ROOT, "learned_recipes.json")
UC = os.path.join(_ROOT, "user_commands.json")
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
_MAX_BYTES = 1_500_000
_PRIMITIVES = {"open_app", "wait", "hotkey", "type", "click", "focus"}
_BAD_KEYS = re.compile(r"\bwin\s*\+\s*(?:r|x)\b|ctrl\s*\+\s*alt\s*\+\s*del", re.I)    # run box / power menu / CAD


# ---------------- storage ----------------
def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}

def _save(path, d):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(d, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)

def _slug(text):
    return re.sub(r"[^a-z0-9]+", "_", fold(text)).strip("_")[:48] or f"recipe_{int(time.time())}"


# ---------------- safe HTTP ----------------
def _public_host(host):
    try:
        for info in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        return True
    except (OSError, ValueError):
        return False

def http_get(url, timeout=8):
    """GET only, http(s) only, public hosts only, size-capped. Returns (bytes, content_type)."""
    u = urllib.parse.urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname or not _public_host(u.hostname):
        raise ValueError(f"blocked url: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(_MAX_BYTES), (r.headers.get("Content-Type") or "").lower()


# ---------------- runners ----------------
def _strip_html(s):
    return " ".join(re.sub(r"<[^>]+>", " ", s or "").split())

def parse_feed(data):
    """RSS 2.0 / Atom -> [{"title", "url", "text", "date"}]"""
    root = ET.fromstring(data)
    items = []
    for it in root.iter():
        tag = it.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        get = {c.tag.split("}")[-1]: c for c in it}
        title = (get["title"].text or "").strip() if "title" in get else ""
        link = ""
        if "link" in get:
            link = (get["link"].text or get["link"].get("href") or "").strip()
        desc = get.get("description") if "description" in get else get.get("summary")
        date = get.get("pubDate") if "pubDate" in get else get.get("updated")
        if title:
            items.append({"title": title, "url": link, "text": _strip_html(desc.text if desc is not None else "")[:180],
                          "date": (date.text or "")[:16] if date is not None else ""})
    return items

def json_path(obj, path):
    for part in [p for p in re.split(r"\.|\[(\d+)\]", path or "") if p]:
        if isinstance(obj, list):
            obj = obj[int(part)]
        elif isinstance(obj, dict):
            obj = obj[part]
        else:
            raise KeyError(path)
    return obj

def page_items(html, selector, base):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for el in soup.select(selector or "h2 a, h3 a"):
        t = " ".join(el.get_text(" ").split())
        if len(t) < 12 or t in seen:
            continue
        seen.add(t)
        a = el if el.name == "a" else el.find("a")
        href = urllib.parse.urljoin(base, a.get("href")) if a is not None and a.get("href") else ""
        out.append({"title": t, "url": href, "text": "", "date": ""})
    return out

def run_desktop(steps, registry):
    from polaris.skills.keyinput import Controller, Key
    kb = Controller()
    for st in steps:
        do = st.get("do")
        if do == "wait":
            time.sleep(min(float(st.get("s", 1)), 10))
        elif do == "open_app":
            app = registry.get("apps.open")
            r = app.run({"name": st.get("name", "")}) if app else Result(False)
            if not r.ok:
                return Result(False, f"I couldn't open {st.get('name')}.")
            time.sleep(1.5)
        elif do == "hotkey":
            keys = [k.strip().lower() for k in str(st.get("keys", "")).split("+") if k.strip()]
            mods = {"ctrl": Key.ctrl, "control": Key.ctrl, "alt": Key.alt, "shift": Key.shift, "win": Key.cmd}
            named = {"enter": Key.enter, "tab": Key.tab, "esc": Key.esc, "escape": Key.esc, "space": Key.space,
                     "backspace": Key.backspace, "delete": Key.delete, "up": Key.up, "down": Key.down,
                     "left": Key.left, "right": Key.right, "home": Key.home, "end": Key.end,
                     **{f"f{i}": getattr(Key, f"f{i}") for i in range(1, 13)}}
            seq = [mods.get(k) or named.get(k) or (k if len(k) == 1 else None) for k in keys]
            if not seq or None in seq:
                return Result(False, f"I don't know the key {st.get('keys')}.")
            for k in seq:
                kb.press(k)
            for k in reversed(seq):
                kb.release(k)
            time.sleep(0.3)
        elif do == "type":
            kb.type(str(st.get("text", ""))[:2000])
            time.sleep(0.2)
        elif do in ("click", "focus") and sys.platform != "win32":
            # Linux: focus by window title (wmctrl). Clicking a named control needs Windows UI Automation.
            from polaris.skills import winutil
            title = (st.get("window") or "").lower()
            wins = [w for w in winutil.list_windows() if title and title in w[1].lower()]
            if not wins or not winutil.focus(wins[0][0]):
                return Result(False, f"I couldn't find {st.get('window') or 'that window'} on the screen.")
            if do == "click":
                return Result(False, f"I opened {st.get('window')}, but clicking buttons by name only works on Windows.")
            time.sleep(0.4)
        elif do in ("click", "focus"):
            from pywinauto import Desktop
            title = st.get("window", "")
            try:
                win = Desktop(backend="uia").window(title_re=f"(?i).*{re.escape(title)}.*", found_index=0)
                win.wait("exists", timeout=6)
                win.set_focus()
                if do == "click":
                    ctl = st.get("control", "")
                    win.child_window(title_re=f"(?i)^{re.escape(ctl)}$", found_index=0).click_input()
                time.sleep(0.4)
            except Exception as e:
                log.info("desktop step failed %s: %s", st, e)
                return Result(False, f"I couldn't find {st.get('control') or title} on the screen.")
    return Result(True, "Done.")

def run_recipe(rec, registry=None):
    t = rec.get("type")
    try:
        if t == "desktop":
            return run_desktop(rec.get("steps") or [], registry)
        data, ctype = http_get(rec["url"])
        if t == "rss":
            items = parse_feed(data)[: int(rec.get("count", 5))]
        elif t == "page":
            items = page_items(data.decode("utf-8", "replace"), rec.get("selector"), rec["url"])[: int(rec.get("count", 5))]
        elif t == "json":
            val = json_path(json.loads(data), rec.get("path", ""))
            if isinstance(val, float):
                val = round(val, 2)
            say = (rec.get("say") or "{value}").replace("{value}", str(val))
            return Result(True, say, {"kind": "info", "title": rec.get("title") or "Result", "text": say})
        else:
            return Result(False, "That recipe looks broken.")
    except Exception as e:
        log.info("recipe failed (%s): %s", rec.get("url") or t, e)
        return Result(False, "The source didn't answer. Maybe the site is down.")
    if not items:
        return Result(False, "The source answered, but I found nothing in it.")
    title = rec.get("title") or "Headlines"
    heads = ". ".join(f"{o}, {it['title']}" for o, it in zip(("First", "Second", "Third"), items))
    return Result(True, f"From {title}. {heads}.", {"kind": "news", "title": title, "items": items})


def official_site(name):
    """Organisation name -> its official website from Wikidata (P856). The small LLM guesses domains badly."""
    try:
        q = urllib.parse.urlencode({"action": "wbsearchentities", "search": name, "language": "en", "limit": 3, "format": "json"})
        hits = json.loads(http_get("https://www.wikidata.org/w/api.php?" + q)[0]).get("search", [])
        for h in hits:
            ent = json.loads(http_get(f"https://www.wikidata.org/wiki/Special:EntityData/{h['id']}.json")[0])
            claims = ent["entities"][h["id"]].get("claims", {}).get("P856", [])
            if claims:
                return claims[0]["mainsnak"]["datavalue"]["value"]
    except Exception as e:
        log.info("wikidata lookup failed for %s: %s", name, e)
    return ""


# ---------------- builder ----------------
class RecipeBuilder:
    def __init__(self, llm, registry):
        self.llm, self.reg = llm, registry

    def _ask(self, system, user, n=400):
        try:
            return json.loads(self.llm.chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                                            json_mode=True, temperature=0.1, num_predict=n))
        except Exception as e:
            log.info("recipe LLM failed: %s", e)
            return {}

    def classify(self, request):
        d = self._ask(
            "Classify a voice request a Windows assistant couldn't do. Reply ONLY JSON "
            '{"kind": "web"|"desktop"|"other", "source": "<site, organisation or API that has the data, or empty>", '
            '"what": "<headlines|value|other>", "domain": "<official domain of that source, e.g. reuters.com, or empty>", "url_guess": "<an RSS feed or public JSON API URL you are sure exists, or empty>"}. '
            "web = needs information from a specific website, feed or online service. "
            "desktop = needs clicking/typing inside a Windows app.", request, 200)
        return d if isinstance(d, dict) else {}

    # ---- layer 1 ----
    def _feeds_in(self, url):
        """A URL that is a feed itself, or the feeds an HTML page links to."""
        try:
            data, ctype = http_get(url)
        except Exception:
            return []
        head = data[:600].lstrip().lower()
        if b"<rss" in head or b"<feed" in head or b"<?xml" in head and b"<rss" in data[:3000].lower():
            return [url]
        html = data.decode("utf-8", "replace")
        links = re.findall(r'<link[^>]+type=["\']application/(?:rss|atom)\+xml["\'][^>]*>', html, re.I)
        out = [urllib.parse.urljoin(url, m.group(1)) for l in links for m in [re.search(r'href=["\']([^"\']+)', l)] if m]
        out += [urllib.parse.urljoin(url, h) for h in re.findall(r'href=["\']([^"\']*(?:/rss|/feed|\.rss|\.xml)[^"\']*)', html, re.I)]
        out = list(dict.fromkeys(out))
        out.sort(key=lambda f: 0 if re.search(r"/en(?:/|$|[-_?])|lang=en", f) else 1)   # Jarvis speaks English
        return out[:8]

    def _try_feed(self, url, title):
        try:
            data, _ = http_get(url)
            items = parse_feed(data)
        except Exception:
            return None
        return {"type": "rss", "url": url, "title": title, "count": 5} if len(items) >= 2 else None

    def find_web(self, request, info):
        from polaris.skills import websearch
        source = (info.get("source") or "").strip() or request
        title = source[:40].title() if info.get("source") else "Headlines"
        guess = (info.get("url_guess") or "").strip()
        if guess:
            rec = self._try_feed(guess, title) or self._try_json(guess, request, title)
            if rec:
                return rec
        site = official_site(source) if info.get("source") else ""
        dom = re.sub(r"^https?://|/.*$", "", (site or info.get("domain") or "").strip().lower())
        if dom and "." in dom:                                      # known site: homepage feed links + usual feed paths
            base = "https://" + (dom if dom.count(".") > 1 else "www." + dom)
            for url in [base + "/en", base] + [base + p for p in ("/rss", "/feed", "/rss.xml", "/feed.xml", "/en/rss/default")]:
                for f in self._feeds_in(url):
                    rec = self._try_feed(f, title)
                    if rec:
                        return rec
        cands = []
        for q in (f"{source} RSS feed", f"{source} official website"):
            cands += [r.get("href") for r in websearch.search(q, 4) if r.get("href")]
        for url in list(dict.fromkeys(cands))[:6]:
            for f in self._feeds_in(url):
                rec = self._try_feed(f, title)
                if rec:
                    return rec
        for url in cands[:3]:                                          # no feed anywhere: headlines from the page
            try:
                data, ctype = http_get(url)
            except Exception:
                continue
            if "html" in ctype and len(page_items(data.decode("utf-8", "replace"), "h2 a, h3 a", url)) >= 3:
                return {"type": "page", "url": url, "selector": "h2 a, h3 a", "count": 5, "title": title}
        return None

    def _try_json(self, url, request, title):
        try:
            data, ctype = http_get(url)
            obj = json.loads(data)
        except Exception:
            return None
        sample = json.dumps(obj, ensure_ascii=False)[:1500]
        d = self._ask("Given a JSON sample and a request, reply ONLY JSON "
                      '{"path": "<dot path to the answer, list indexes as [0]>", "say": "<one short English sentence with {value}>"}',
                      f"Request: {request}\nJSON: {sample}", 150)
        try:
            json_path(obj, d.get("path", ""))
        except Exception:
            return None
        return {"type": "json", "url": url, "path": d["path"], "say": d.get("say") or "{value}", "title": title}

    # ---- layer 2 ----
    def find_desktop(self, request):
        d = self._ask(
            "Turn a Windows desktop task into steps. Allowed steps ONLY:\n"
            '{"do":"open_app","name":"<app>"}, {"do":"wait","s":<seconds>}, {"do":"hotkey","keys":"ctrl+shift+n"}, '
            '{"do":"type","text":"..."}, {"do":"focus","window":"<window title part>"}, '
            '{"do":"click","window":"<window title part>","control":"<exact button or menu text>"}.\n'
            'Prefer keyboard shortcuts you are sure about. Reply ONLY JSON {"steps": [...], "summary": "<short sentence>"}. '
            'If it is not possible with these steps reply {"steps": []}.', request, 500)
        steps = [s for s in (d.get("steps") or []) if isinstance(s, dict) and s.get("do") in _PRIMITIVES]
        if not steps or any(s.get("do") == "hotkey" and _BAD_KEYS.search(str(s.get("keys", ""))) for s in steps):
            return None
        return {"type": "desktop", "steps": steps[:15], "summary": d.get("summary") or ""}

    def build(self, request):
        info = self.classify(request)
        kind = info.get("kind")
        log.info("recipe builder: %s", info)
        if kind == "desktop":
            return self.find_desktop(request)
        if kind == "web":
            return self.find_web(request, info)
        return None


def describe_steps(rec):
    names = {"open_app": lambda s: f"open {s.get('name')}", "wait": lambda s: "wait",
             "hotkey": lambda s: f"press {s.get('keys')}", "type": lambda s: f"type '{str(s.get('text'))[:30]}'",
             "click": lambda s: f"click {s.get('control')}", "focus": lambda s: f"switch to {s.get('window')}"}
    return ", ".join(names[s["do"]](s) for s in rec.get("steps", []) if s.get("do") != "wait")

def save_recipe(phrase, rec):
    name = _slug(phrase)
    store = _load(STORE)
    store[name] = {**rec, "phrase": phrase, "created": time.strftime("%Y-%m-%d %H:%M")}
    _save(STORE, store)
    uc = _load(UC)
    uc[" ".join(fold(phrase).split()).strip(" '\".?!")] = [{"skill": "recipe.run", "args": {"name": name}}]
    _save(UC, uc)
    return name


# ---------------- skills ----------------
class RunRecipe(Skill):
    name = "recipe.run"
    description = "Run a recipe Jarvis learned earlier (by name)"
    risk = "low"
    params = {"name": "recipe name"}

    def __init__(self, registry):
        self.reg = registry

    def run(self, args):
        rec = _load(STORE).get(args.get("name", ""))
        if not rec:
            return Result(False, "I forgot how to do that one.")
        return run_recipe(rec, self.reg)

class SaveRecipe(Skill):
    name = "recipe.save"
    description = "Save a recipe Jarvis just built (internal, used after confirmation)"
    risk = "low"
    params = {"phrase": "trigger phrase", "recipe": "the recipe"}

    def __init__(self, registry):
        self.reg = registry

    def run(self, args):
        rec, phrase = args.get("recipe") or {}, args.get("phrase") or ""
        if rec.get("type") == "desktop":                    # first real run only after you said yes
            r = run_recipe(rec, self.reg)
            if not r.ok:
                return Result(False, r.say + " I didn't save it.")
        save_recipe(phrase, rec)
        return Result(True, f"Saved. Say '{phrase}' any time.")


def find_source(name):
    """A learned feed/page recipe whose title matches a news source name ('anatolian agency', 'the AA')."""
    from polaris.core.text import sounds_like
    n = fold(name).replace("the ", "").strip()
    if len(n) < 3:
        return None
    for rec in _load(STORE).values():
        if rec.get("type") in ("rss", "page") and rec.get("title") and sounds_like(fold(rec["title"]), n) >= 0.75:
            return rec
    return None
