"""DuckDuckGo search tools: ddg_search() via the ddgs library (default), ddg_search_html() + parse_results() for the raw HTML page.
No filtering: results come back in DuckDuckGo's order."""
import urllib.parse

import requests
from bs4 import BeautifulSoup

_URL = "https://html.duckduckgo.com/html/"
_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/124.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9"}


def _real_url(href):
    """DuckDuckGo wraps links as //duckduckgo.com/l/?uddg=<encoded target>; unwrap them."""
    if href.startswith("//"):
        href = "https:" + href
    q = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
    return q["uddg"][0] if "uddg" in q else href


def parse_results(html, n=5):
    """Parses a DuckDuckGo HTML results page -> list of {"title", "url"} (first n, ads skipped)."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for res in soup.select("div.result"):
        if "result--ad" in (res.get("class") or []):
            continue
        a = res.select_one("a.result__a")
        if not a or not a.get("href"):
            continue
        out.append({"title": a.get_text(" ", strip=True), "url": _real_url(a["href"])})
        if len(out) >= n:
            break
    return out


def ddg_search(query, n=5, region=None):
    """Web search through the ddgs library (the same one Jarvis's own search uses).
    Returns {"query", "count", "results": [{"title", "url"}]} in DuckDuckGo's order, unfiltered,
    or the same with "error" set."""
    try:
        from polaris.skills.websearch import _ddgs
        with _ddgs() as d:
            kw = {"region": region} if region else {}          # e.g. "tr-tr", "us-en"; ddgs breaks on "wt-wt"
            raw = list(d.text(query, max_results=n, **kw))
        res = [{"title": (r.get("title") or "").strip(), "url": r.get("href") or r.get("url") or ""} for r in raw]
        res = [r for r in res if r["url"]][:n]
        return {"query": query, "count": len(res), "results": res}
    except Exception as e:
        return {"query": query, "count": 0, "results": [], "error": str(e)}


def ddg_search_html(query, n=5, region="wt-wt", timeout=10):
    """Same output from DuckDuckGo's HTML page with requests + BeautifulSoup (often answered with a bot check)."""
    try:
        html = _fetch(query, region, timeout)
        if html is None:
            return {"query": query, "count": 0, "results": [], "error": "blocked by DuckDuckGo bot check"}
        res = parse_results(html, n)
        return {"query": query, "count": len(res), "results": res}
    except Exception as e:
        return {"query": query, "count": 0, "results": [], "error": str(e)}


def _blocked(status, html):
    return status == 202 or "anomaly-modal" in html or "result__a" not in html and "No results" not in html


def _fetch(query, region, timeout):
    """None when DuckDuckGo answers with its 202 'anomaly' bot check (we don't try to get around it)."""
    r = requests.post(_URL, data={"q": query, "kl": region}, headers=_HEADERS, timeout=timeout)
    return None if _blocked(r.status_code, r.text) else r.text


DDG_TOOL = {
    "type": "function",
    "function": {
        "name": "ddg_search",
        "description": "Web search (DuckDuckGo); returns the first results' titles and URLs.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}, "n": {"type": "integer", "description": "1-10"}},
            "required": ["query"],
        },
    },
}

if __name__ == "__main__":
    import json
    print(json.dumps(ddg_search("python web scraping tutorial"), indent=2, ensure_ascii=False))
