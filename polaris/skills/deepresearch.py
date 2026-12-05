"""Deep research: plan sub-queries -> search the web in parallel (incl. Reddit/forums for lesser-known gems)
-> read the best pages -> one cited answer, or a ranked list of useful websites ("find me the best site for X").
Runs on the local LLM; without it, falls back to ranked search results."""
import json
import logging
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

from polaris.skills import websearch
from polaris.skills.base import Skill, Result

log = logging.getLogger("polaris.deepresearch")

_SITE_Q = re.compile(r"\b(?:best|good|top|useful|recommended|alternative)\b.*\b(?:sites?|websites?|apps?|tools?|"
                     r"services?|platforms?|resources?)\b|\bwhere\s+(?:can|do|should)\s+i\b|\bsites?\s+(?:like|for|to)\b")
_SKIP_DOMAINS = ("pinterest.", "facebook.com", "instagram.com", "tiktok.com", "quora.com/profile")
_POLICY = ("Recommend only legitimate services. Only if the request is clearly for pirated content (pirate streams, "
           "cracked software) say in one short sentence that you list the official or free legal options instead; "
           "otherwise do not mention legality at all.")


def _domain(url):
    d = urllib.parse.urlparse(url).netloc.lower()
    return d[4:] if d.startswith("www.") else d


class DeepResearch(Skill):
    name = "research.deep"
    description = ("Deep multi-source web research on a question: searches many queries (including Reddit and forums), "
                   "reads the best pages and answers with sources. Also finds the best, lesser-known useful websites, "
                   "tools or services for a task ('find me the best site for ...').")
    risk = "none"
    slow = True
    params = {"query": "the question or need", "mode": "answer | sites (optional; guessed from the query)"}

    def __init__(self, llm, show, ctx):
        self.llm, self.show, self.ctx = llm, show, ctx

    def describe(self, args):
        return "Researching that across the web. This takes about a minute."

    @staticmethod
    def _where():
        """'(The user is in Turkey.)' so availability/rights answers fit the user's country."""
        try:
            from polaris.skills import maps
            c = maps.home().get("country")
            return f"\n(The user is in {c}; prefer what is available there.)" if c else ""
        except Exception:
            return ""

    # ---------- steps ----------
    def _plan(self, q, sites):
        """3-5 diverse search queries. LLM when available, otherwise templates."""
        base = [q, f"{q} reddit", f"{q} forum recommendations" if sites else f"{q} explained",
                f"{q} {time.strftime('%Y')}"]
        if sites:
            base.append(f"{q} alternatives list")
        if not self.llm.available():
            return base
        try:
            out = self.llm.chat(
                [{"role": "system", "content": "You plan web searches. Reply only with JSON: {\"queries\": [...]} with 4 "
                                               "short, diverse search engine queries that together answer the request. "
                                               "Include one aimed at Reddit or forums (add 'reddit') and one with the "
                                               f"current year {time.strftime('%Y')}. " + _POLICY},
                 {"role": "user", "content": q}], json_mode=True, temperature=0.3, num_predict=160)
            qs = [str(x).strip() for x in json.loads(out).get("queries", []) if str(x).strip()]
            return (qs[:5] + [q]) if qs else base
        except Exception as e:
            log.warning("plan: %s", e)
            return base

    def _search(self, queries):
        hits, seen = [], set()
        with ThreadPoolExecutor(len(queries)) as ex:
            for res in ex.map(lambda s: websearch.search(s, 8), queries):
                for r in res:
                    url = r.get("href") or r.get("url") or ""
                    if not url.startswith("http") or url in seen or any(s in url for s in _SKIP_DOMAINS):
                        continue
                    seen.add(url)
                    hits.append({"title": r.get("title", ""), "url": url, "snippet": r.get("body", ""),
                                 "domain": _domain(url)})
        # rank: domains that show up for several queries first, max 2 pages per domain
        freq = {}
        for h in hits:
            freq[h["domain"]] = freq.get(h["domain"], 0) + 1
        hits.sort(key=lambda h: -freq[h["domain"]])
        out, per = [], {}
        for h in hits:
            if per.get(h["domain"], 0) < 2:
                per[h["domain"]] = per.get(h["domain"], 0) + 1
                out.append(h)
        return out

    def _read(self, hits, n=6, budget=900):
        """Reads up to n pages in parallel; a slow page falls back to its search snippet instead of blocking."""
        from concurrent.futures import wait
        ex = ThreadPoolExecutor(n)
        futs = {ex.submit(websearch.fetch, h["url"], budget): h for h in hits[:n]}
        wait(futs, timeout=15)
        pages = []
        for f, h in futs.items():
            txt = ""
            if f.done():
                try:
                    txt = f.result() or ""
                except Exception:
                    pass
            pages.append(dict(h, text=txt or h["snippet"]))
        ex.shutdown(wait=False, cancel_futures=True)
        order = {h["url"]: i for i, h in enumerate(hits)}
        return sorted(pages, key=lambda p: order[p["url"]])

    def _write(self, q, sites, pages, hits):
        src = "\n\n".join(f"[{i + 1}] {p['title']} ({p['domain']})\n{p['text']}" for i, p in enumerate(pages))
        extra = "\n".join(f"- {h['title']} ({h['domain']}): {h['snippet'][:160]}" for h in hits[len(pages):len(pages) + 12])
        if sites:
            task = ("List the 5 most useful websites/tools for the request, best first, as '1. Name (domain): why'. "
                    "No markdown. One sentence each on why it is good (speed, free, quality, what makes it special). Prefer sites that "
                    "several sources recommend, include lesser-known gems the user may not know.")
        else:
            task = ("Answer the question thoroughly but compactly (8-12 sentences): the key facts, numbers, "
                    "disagreements between sources, and a clear conclusion.")
        return self.llm.chat(
            [{"role": "system", "content": "You are a careful research assistant. Use only the sources; cite them like "
                                           "[1], [2]. Plain English, no headings. " + task + " " + _POLICY},
             {"role": "user", "content": f"Request: {q}{self._where()}\n\nSources:\n{src}\n\nOther search results:\n{extra}"}],
            temperature=0.2, num_ctx=6144, num_predict=380)

    # ---------- skill ----------
    def run(self, args):
        q = (args.get("query") or args.get("topic") or "").strip(" ?.")
        if not q:
            return Result(False, "What should I research?")
        sites = args.get("mode") == "sites" or bool(_SITE_Q.search(q.lower()))
        t0 = time.time()
        queries = self._plan(q, sites)
        hits = self._search(queries)
        log.info("deep research: %d queries, %d results (%.1fs)", len(queries), len(hits), time.time() - t0)
        if not hits:
            return Result(False, "The web search didn't return anything. Try again in a moment.")
        text = ""
        pages = []
        if self.llm.available():
            pages = self._read(hits)
            try:
                text = self._write(q, sites, pages, hits).strip()
            except Exception as e:
                log.warning("write: %s", e)
        if not text:                                          # no LLM: ranked results are still useful
            pages = hits[:6]
            text = "\n".join(f"[{i + 1}] {h['title']} ({h['domain']}): {websearch.clip(h['snippet'], 140)}"
                             for i, h in enumerate(pages))
        log.info("deep research done in %.1fs", time.time() - t0)
        self.ctx.topic = q
        sources = [{"title": f"[{i + 1}] {p['domain']}", "url": p["url"]} for i, p in enumerate(pages)]
        card = {"kind": "answer", "title": q[:90], "text": text, "sources": sources}
        spoken = re.sub(r"\s*\[\d+(?:,\s*\d+)*\]", "", text)
        spoken = websearch.clip(spoken, 420) + " The full answer and the links are on the screen."
        return Result(True, spoken, card)
