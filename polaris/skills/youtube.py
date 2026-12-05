import logging
import re
import urllib.parse
import urllib.request
import webbrowser
from polaris.skills import websearch
from polaris.skills.base import Skill, Result

log = logging.getLogger("polaris.youtube")
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/124.0 Safari/537.36")
_IDX = {"first": 0, "top": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "fourth": 3, "fifth": 4}

def _find(query, n=8):
    out = []
    try:
        with websearch._ddgs() as d:
            for v in list(d.videos(query, max_results=n)):
                url = v.get("content") or ""
                if "youtube.com/watch" in url or "youtu.be/" in url:
                    out.append({"url": url, "title": v.get("title") or "the video"})
    except Exception as e:
        log.warning("video araması başarısız: %s", e)
    if len(out) >= 3:
        return out
    try:                                                   # yedek: arama sayfasındaki video kimlikleri
        req = urllib.request.Request("https://www.youtube.com/results?search_query=" + urllib.parse.quote(query),
                                     headers={"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"})
        html = urllib.request.urlopen(req, timeout=8).read().decode("utf-8", "ignore")
        seen = {v["url"] for v in out}
        for vid in dict.fromkeys(re.findall(r'"videoId":"([\w-]{11})"', html)):
            url = f"https://www.youtube.com/watch?v={vid}"
            if url not in seen:
                out.append({"url": url, "title": "the video"})
            if len(out) >= n:
                break
    except Exception as e:
        log.warning("youtube sayfası alınamadı: %s", e)
    return out

class YoutubePlay(Skill):
    name = "web.youtube_play"
    description = "Find a video on YouTube and open it directly (the first result, or the second, third...)"
    risk = "low"
    slow = True
    params = {"query": "what to play", "index": "first | second | third (default first)"}

    def run(self, args):
        q = (args.get("query") or "").strip()
        if not q:
            return Result(False, "What should I play?")
        vids = _find(q)
        if not vids:
            return Result(False, "I couldn't find a video for that.")
        i = _IDX.get(str(args.get("index", "first")).lower(), 0)
        v = vids[min(i, len(vids) - 1)]
        webbrowser.open(v["url"])
        title = websearch.clip(v["title"], 80)
        return Result(True, "Playing the video." if title == "the video" else f"Playing {title}.")