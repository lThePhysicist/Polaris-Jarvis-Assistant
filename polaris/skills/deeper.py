import logging
from concurrent.futures import ThreadPoolExecutor
from polaris.skills import websearch
from polaris.skills.base import Skill, Result

log = logging.getLogger("polaris.deeper")

# facet: (card label, LLM instruction, image search hint)
_FACETS = {
    "more": ("Detail", "Explain this in more detail: the key concepts, how it works and why it matters.", ""),
    "examples": ("Examples", "Give three concrete, easy-to-picture examples, each in one or two sentences.", "examples"),
    "how": ("How it works", "Explain how it works step by step in simple words.", "diagram"),
    "why": ("Why", "Explain why this is the case: the main causes or reasons.", ""),
    "history": ("History", "Summarize the history with the most important dates and turning points.", "history"),
    "simple": ("Simply put", "Explain it very simply, as to a curious twelve-year-old, with one everyday analogy.", ""),
}

class DeeperResearch(Skill):
    name = "research.deeper"
    description = ("Go deeper into the current topic: more detail, examples, how it works, why, history, "
                   "a simple explanation, or a specific aspect such as history, economy, culture, geography")
    risk = "none"
    slow = True
    params = {"topic": "topic (defaults to the current conversation topic)",
              "facet": "more | examples | how | why | history | simple",
              "focus": "optional aspect, e.g. economy, culture, geography, climate"}

    def __init__(self, llm, show, ctx):
        self.llm, self.show, self.ctx = llm, show, ctx

    def run(self, args):
        topic = (args.get("topic") or self.ctx.topic or "").strip()
        facet = args.get("facet", "more")
        facet = facet if facet in _FACETS else "more"
        focus = (args.get("focus") or "").strip()
        if not topic:
            return Result(False, "What should I go deeper into?")
        label, instruction, hint = _FACETS[facet]
        if focus:
            label = focus.title()
            instruction = f"Explain the {focus} of this topic: the key facts, numbers and notable points."
            hint = focus

        wiki = websearch.wikipedia(topic)
        title = wiki["title"] if wiki else topic
        full = websearch.wikipedia_full(title, 4500) if wiki else ""
        card0 = self.ctx.last_card or {}
        context = (full or card0.get("text") or "")[:4500]
        for p in (card0.get("papers") or [])[:3]:
            context += f"\n- Paper: {p.get('title', '')}. {p.get('summary', '')}"

        pool = ThreadPoolExecutor(max_workers=1)
        fut = pool.submit(websearch.images, f"{title} {hint}", 3, True, False) if hint \
            else pool.submit(websearch.images, title, 3, True, True, 2)

        text = ""
        if self.llm.available() and context:
            try:
                text = self.llm.chat(
                    [{"role": "system", "content": f"You are a knowledgeable assistant speaking aloud. {instruction} "
                                                   "Use the source text for facts; say so briefly if it does not cover something. "
                                                   "Plain spoken English, 6 to 8 sentences, no lists, no headings."},
                     {"role": "user", "content": f"Topic: {title}\n\nSource:\n{context}"}],
                    temperature=0.3, num_predict=260)
            except Exception as e:
                log.warning("LLM detay hatası: %s", e)
        if not text.strip():
            text = self._fallback(full or card0.get("text", ""))
        if not text.strip():
            pool.shutdown(wait=False)
            return Result(False, "I couldn't find more details on that.")

        try:
            imgs = fut.result(timeout=6)
        except Exception:
            imgs = []
        pool.shutdown(wait=False)
        self.ctx.topic = title
        src = [{"title": "Wikipedia", "url": wiki["url"]}] if wiki else []
        card = {"kind": "answer", "title": f"{title} // {label}", "text": text, "images": imgs, "sources": src}
        return Result(True, text, card)

    def _fallback(self, full):
        """Dil modeli yokken: makalenin sıradaki paragraflarını oku."""
        paras = [p.strip() for p in full.split("\n") if len(p.strip()) > 80]
        d = self.ctx.depth
        chunk = paras[1 + d * 2: 3 + d * 2]
        self.ctx.depth = d + 1
        return " ".join(chunk)[:700]