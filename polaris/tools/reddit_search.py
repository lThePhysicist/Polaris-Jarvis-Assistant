"""Reddit search without the Reddit API: DuckDuckGo 'site:reddit.com <query>' through the ddgs library.
Returns titles + URLs as JSON (no API key, no praw)."""
import json
import re
import time

_TIME = {"day": "d", "week": "w", "month": "m", "year": "y"}          # ddgs timelimit codes
_BACKENDS = ("auto", "google", "auto")         # ddgs engines tried in order (last = retry after a short pause)
_SUB = re.compile(r"reddit\.com/r/([^/?#]+)", re.I)


def _clean_sub(s):
    return s.strip().removeprefix("/").removeprefix("r/").strip("/")


def reddit_search(keyword, subreddits=None, limit=10, sort="relevance", time_filter="all"):
    """Searches Reddit posts via DuckDuckGo. subreddits: optional list (e.g. ['LocalLLaMA']); time_filter:
    day | week | month | year | all. Returns a JSON string:
    {"keyword", "count", "results": [{"title", "url", "subreddit", "snippet"}]} or the same with "error" set.
    'sort' is accepted for compatibility; DuckDuckGo orders by relevance."""
    try:
        from polaris.skills.websearch import _ddgs
        subs = [_clean_sub(s) for s in (subreddits or []) if _clean_sub(s)]
        # DuckDuckGo ignores paths in site: (site:reddit.com/r/x finds nothing), so name the subreddit in the
        # query and keep only URLs from that subreddit
        queries = [(f"site:reddit.com r/{s} {keyword}", s.lower()) for s in subs] or [(f"site:reddit.com {keyword}", "")]
        limit = max(1, min(int(limit or 10), 50))
        kw = {"timelimit": _TIME[time_filter]} if time_filter in _TIME else {}
        results, seen = [], set()
        with _ddgs() as d:
            for q, want in queries:
                per = max(limit // len(queries), 5) * 2
                found = []
                for i, backend in enumerate(_BACKENDS):   # 'auto' sometimes lands on an engine that ignores site:
                    if i == len(_BACKENDS) - 1:
                        time.sleep(1.5)
                    try:
                        found = d.text(q, max_results=per, backend=backend, **kw) or []
                    except Exception as e:
                        if "no results" not in str(e).lower():
                            raise
                    if any("reddit.com" in (r.get("href") or "") for r in found):
                        break
                for r in found:
                    url = r.get("href") or r.get("url") or ""
                    if "reddit.com" not in url or url in seen:
                        continue
                    if want and f"/r/{want}/" not in url.lower() + "/":
                        continue
                    seen.add(url)
                    m = _SUB.search(url)
                    results.append({"title": (r.get("title") or "").strip(), "url": url,
                                    "subreddit": m.group(1) if m else "", "snippet": (r.get("body") or "").strip()})
        results = results[:limit]
        out = {"keyword": keyword, "count": len(results), "results": results}
        if not results and kw:                       # DuckDuckGo's date filter is thin for Reddit: widen it once
            out = json.loads(reddit_search(keyword, subreddits, limit, sort, "all"))
            out["note"] = f"nothing found for time_filter={time_filter}; showing results from any time"
        return json.dumps(out, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"keyword": keyword, "count": 0, "results": [], "error": str(e)}, ensure_ascii=False)


REDDIT_TOOL = {
    "type": "function",
    "function": {
        "name": "reddit_search",
        "description": "Search Reddit posts (via DuckDuckGo) by keyword, optionally in specific subreddits; "
                       "returns titles, URLs and snippets as JSON.",
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "search phrase, e.g. 'yapay zeka'"},
                "subreddits": {"type": "array", "items": {"type": "string"},
                               "description": "subreddit names without 'r/', e.g. ['technology']; omit for all"},
                "limit": {"type": "integer", "description": "max posts (1-50)"},
                "time_filter": {"type": "string", "enum": ["day", "week", "month", "year", "all"],
                                "description": "default all; date filters often return nothing"},
            },
            "required": ["keyword"],
        },
    },
}

if __name__ == "__main__":
    print(reddit_search("qwen3", ["LocalLLaMA"], limit=5))
