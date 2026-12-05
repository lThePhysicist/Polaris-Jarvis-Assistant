import logging
import re
import threading
import time
from polaris.skills import websearch
from polaris.skills.base import Skill, Result

log = logging.getLogger("polaris.research")
_SCI = ("physic", "chemi", "biolog", "mathemat", "theor", "quantum", "scientif", "algorithm", "computer",
        "engineer", "protein", "molecul", "particle", "energy", "neural", "machine learning", "astronom",
        "medic", "genetic", "semiconductor", "battery", "cosmolog", "relativ", "statistic", "software",
        "artificial intelligence", "technolog")

def _sentences(text, limit=380):
    parts = re.split(r"(?<=[.!?])\s+", " ".join(text.split()))
    out = ""
    for p in parts:
        if out and len(out) + len(p) > limit:
            break
        out = (out + " " + p).strip()
    return out or text[:limit]

class QuickResearch(Skill):
    name = "research.quick"
    description = ("Quickly research a topic: reads a Wikipedia summary aloud right away while related images, "
                   "recent scientific papers and key facts appear on the stage")
    risk = "none"
    slow = True
    params = {"topic": "what to research"}

    def __init__(self, llm, show, ctx):
        self.llm, self.show, self.ctx = llm, show, ctx

    def run(self, args):
        topic = (args.get("topic") or "").strip(" .?")
        if not topic:
            return Result(False, "What should I research?")
        wiki = websearch.wikipedia(topic)
        has_hero = False
        if wiki:
            title, text = wiki["title"], wiki["extract"]
            hero = (websearch.inline_image(wiki["image"], 640) if wiki["image"] else "") or \
                   (websearch.inline_image(wiki["image_small"], 480) if wiki["image_small"] else "")
            has_hero = bool(hero)
            sci = any(k in (wiki["description"] + " " + text).lower() for k in _SCI)
            card = {"id": f"research:{title.lower()}", "kind": "research", "title": title,
                    "subtitle": wiki["description"], "text": text, "hero": hero, "images": [],
                    "papers": None, "facts": None, "sources": [{"title": "Wikipedia", "url": wiki["url"]}],
                    "pending": ["images", "facts"] + (["papers"] if sci else [])}
            say = _sentences(text)
        else:
            results = websearch.search(topic, 5)
            if not results:
                return Result(False, "I couldn't find anything on that. Check your internet connection.")
            title, sci = topic.title(), False
            text = " ".join(websearch.clip(r.get("body", ""), 200) for r in results[:3])
            card = {"id": f"research:{topic.lower()}", "kind": "research", "title": title, "subtitle": "Web results",
                    "text": text, "hero": "", "images": [], "papers": None, "facts": None,
                    "sources": [{"title": r.get("title", ""), "url": r.get("href", "")} for r in results[:4]],
                    "pending": ["images"]}
            say = f"Here is what I found about {topic}. " + _sentences(text, 300)
        self.ctx.topic = title
        threading.Thread(target=self._enrich, args=(card, topic, sci, 1 if has_hero else 0),
                         daemon=True, name="research").start()
        return Result(True, say, card)

    def _enrich(self, card, topic, sci, skip):
        """Konuşma sürerken karta görsel, makale ve önemli bilgileri ekler (aynı kart yerinde güncellenir)."""
        time.sleep(0.4)

        def push(done):
            card["pending"] = [p for p in card["pending"] if p != done]
            self.show(dict(card))

        try:
            card["images"] = websearch.images(topic, 4, skip=skip)
        except Exception:
            card["images"] = []
        push("images")
        if sci:
            try:
                card["papers"] = websearch.arxiv(topic, 4)
            except Exception:
                card["papers"] = []
            push("papers")
        if "facts" in card["pending"]:
            card["facts"] = self._facts(card)
            push("facts")

    def _facts(self, card):
        if not self.llm.available():
            return []
        try:
            out = self.llm.chat(
                [{"role": "system", "content": "List exactly 3 short key facts (max 14 words each), one per line, "
                                               "no numbering, no extra text."},
                 {"role": "user", "content": card["text"][:900]}], temperature=0.2, num_predict=110)
            facts = [re.sub(r"^[\-\*\d\.\)\s]+", "", l).strip() for l in out.splitlines() if l.strip()]
            return facts[:3]
        except Exception as e:
            log.warning("önemli bilgiler alınamadı: %s", e)
            return []