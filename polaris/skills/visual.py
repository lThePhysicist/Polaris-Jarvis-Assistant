import re
import time
import webbrowser
from polaris.core.text import fold
from polaris.skills import websearch
from polaris.skills.base import Skill, Result

_ORD = ("First", "Second", "Third")
_LOCAL = re.compile(r"\s*\b(?:near\s+me|nearby|local|around\s+here)\b\s*", re.I)
_IDX = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "fourth": 3, "4th": 3,
        "fifth": 4, "5th": 4, "last": -1}
_NAMES = ("first", "second", "third", "fourth", "fifth")

class ShowNews(Skill):
    name = "news.show"
    description = "Show the latest news about a topic as visual cards on the fullscreen stage and read the top headlines"
    risk = "none"
    slow = True
    params = {"topic": "topic, country or person; empty for today's top news", "source": "news outlet, optional"}

    def run(self, args):
        from polaris.skills import newsfeed
        topic = (args.get("topic") or "").strip(" .")
        topic = re.sub(r"^(?:world|today|the\s+world|important|the\s+important|top|latest|breaking)(?:\s+news)?(?:\s+for\s+today)?$",
                       "", topic, flags=re.I).strip()
        source = (args.get("source") or "").strip(" .") or None
        m = re.match(r"^(?:(?P<t>.+?)\s+)?(?:from|by|on|at)\s+(?:the\s+)?(?P<s>[\w .'-]*?(?:agency|news|times|post|"
                     r"bbc|cnn|reuters|al jazeera|guardian|verge|techcrunch|wired|sabah|hurriyet|anadolu|aa|dw|npr)[\w .'-]*)$",
                     topic, re.I)
        if m:
            topic, source = (m.group("t") or "").strip(), m.group("s").strip()
            if re.search(r"anatol|anadolu", source, re.I):
                source = "Anadolu Agency"
        note = ""
        if topic and not source and (fold(topic).strip() in newsfeed._TR or args.get("local") or _LOCAL.search(topic)):
            topic = _LOCAL.sub(" ", topic).strip()
            tabs, loc, note = newsfeed.build_local(topic, getattr(self, "city", ""))
            if tabs:
                heads = " ".join(f"{_ORD[n]}, {websearch.headline(it['title'])}." for n, it in enumerate(tabs[0]["items"][:2]))
                near = f", nearest to {loc.get('city')} first" if loc.get("city") else ""
                return Result(True, f"{len(tabs[0]['items'])} {topic} stories{near}. {heads}",
                              {"kind": "news", "title": f"News // {topic}", "tabs": tabs, "tab": 0, "items": tabs[0]["items"],
                               "updated": time.strftime("%H:%M"), "note": note})
        tabs = newsfeed.build(topic, source)
        if not tabs:
            return Result(False, "I couldn't find any news. Check your internet connection.")
        first = tabs[0]["items"]
        heads = " ".join(f"{_ORD[n]}, {websearch.headline(it['title'])}." for n, it in enumerate(first[:3]))
        total = len({it["title"] for t in tabs for it in t["items"]})
        what = topic or source or "today"
        intro = (f"{total} stories from the last 24 hours, {len(tabs)} tabs." if not topic and not source
                 else f"Here is the latest about {what}.")
        card = {"kind": "news", "title": "News" if not (topic or source) else f"News // {what}", "tabs": tabs, "tab": 0,
                "items": first, "updated": time.strftime("%H:%M")}
        return Result(True, f"{intro} {heads}", card)

class ShowImages(Skill):
    name = "images.show"
    description = "Show pictures of something as a gallery on the fullscreen stage"
    risk = "none"
    slow = True
    params = {"topic": "what to show pictures of"}

    def run(self, args):
        topic = (args.get("topic") or "").strip(" .")
        if not topic:
            return Result(False, "What should I show?")
        imgs = websearch.images(topic, 6)
        if not imgs:
            return Result(False, "I couldn't load any pictures. Check your internet connection.")
        return Result(True, f"Here are some pictures of {topic}.",
                      {"kind": "images", "title": f"Images // {topic}", "images": imgs})

class StageControl(Skill):
    name = "ui.stage"
    description = "Show or hide the fullscreen hologram stage"
    risk = "none"
    params = {"visible": "true to show, false to hide"}

    def __init__(self, on_stage):
        self.on_stage = on_stage

    def run(self, args):
        visible = str(args.get("visible", "true")).lower() != "false"
        self.on_stage(visible)
        return Result(True, "Stage online." if visible else "Back to the desktop.")

class CardNav(Skill):
    name = "ui.card"
    description = "Go to the next or previous card on the stage"
    risk = "none"
    params = {"dir": "1 for next, -1 for previous"}

    def __init__(self, show):
        self.show = show

    def run(self, args):
        try:
            d = int(args.get("dir", 1))
        except (TypeError, ValueError):
            d = 1
        self.show({"kind": "_nav", "dir": d})
        return Result(True, "")

class OpenItem(Skill):
    name = "ui.open_item"
    description = "Open the first, second, third... story, paper or source of the card on the stage in the browser"
    risk = "low"
    params = {"index": "first | second | third | fourth | fifth | last"}

    def __init__(self, ctx, show=None):
        self.ctx, self.show = ctx, show

    def run(self, args):
        card = self.ctx.last_card or {}
        if card.get("tabs") and self.show:                 # tabbed news: the stage knows the open tab
            raw = str(args.get("index", "first")).lower()
            n = int(raw) if raw.isdigit() else (_IDX.get(raw, 0) + 1 if _IDX.get(raw, 0) >= 0 else -1)
            self.show({"kind": "_ui", "action": "open", "index": n})
            return Result(True, "Opening it.")
        lst = card.get("items") or card.get("papers") or card.get("sources") or []
        urls = [x.get("url") for x in lst if isinstance(x, dict) and x.get("url")]
        if not urls:
            return Result(False, "There is nothing to open on the screen.")
        i = _IDX.get(str(args.get("index", "first")).lower(), 0)
        try:
            url = urls[i]
        except IndexError:
            return Result(False, "There aren't that many items.")
        webbrowser.open(url)
        name = "last" if i == -1 or i == len(urls) - 1 and i > 4 else _NAMES[i] if 0 <= i < 5 else "that"
        return Result(True, f"Opening the {name} one.")
class StageView(Skill):
    name = "ui.view"
    description = ("Control the stage: make cards smaller/bigger, show all cards (overview), go to card N, close this card, "
                   "clear the stage, full screen, compare with the previous card")
    risk = "none"
    params = {"action": "smaller|bigger|reset_size|overview|goto|close_card|clear|full|compare|back|tab|scroll|zoom|browser",
              "index": "card number for goto; +1/-1 for tab or scroll", "name": "tab name (tech, world, top...) or a scene tag for zoom (face 1, car 2; empty = zoom out)",
              "on": "true/false for full and compare"}

    def __init__(self, show, on_stage):
        self.show, self.on_stage = show, on_stage

    def run(self, args):
        a = args.get("action", "")
        on = str(args.get("on", "true")).lower() != "false"
        self.on_stage(True)
        self.show({"kind": "_ui", "action": a, "index": args.get("index"), "on": on, "name": args.get("name")})
        return Result(True, {"overview": "All cards.", "close_card": "Closed.", "clear": "Stage cleared.",
                             "compare": "Side by side." if on else "", "full": "", "smaller": "", "bigger": "",
                             "tab": "", "scroll": ""}.get(a, ""))
