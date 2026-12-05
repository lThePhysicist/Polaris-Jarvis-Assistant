"""Opens a URL in the default browser (stdlib webbrowser). Only well-formed http(s) URLs are accepted."""
import urllib.parse
import webbrowser

MAX_LEN = 2048


def validate_url(url):
    """Returns (clean_url, None) or (None, reason)."""
    url = (url or "").strip().strip("<>\"'")
    if not url:
        return None, "empty url"
    if len(url) > MAX_LEN:
        return None, "url too long"
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        return None, "url contains spaces or control characters"
    p = urllib.parse.urlsplit(url)
    if p.scheme.lower() not in ("http", "https"):
        return None, "only http:// and https:// urls are allowed"
    if not p.hostname or "." not in p.hostname and p.hostname != "localhost":
        return None, "url has no valid host"
    if p.username or p.password:
        return None, "urls with embedded credentials are not allowed"
    return url, None


def open_url_in_browser(url, new_tab=True):
    """Opens the url in the default browser. Returns {"ok", "url"} or {"ok": False, "error"}."""
    clean, err = validate_url(url)
    if err:
        return {"ok": False, "url": url, "error": err}
    try:
        ok = webbrowser.open(clean, new=2 if new_tab else 0)
        return {"ok": bool(ok), "url": clean} if ok else {"ok": False, "url": clean, "error": "no browser available"}
    except Exception as e:
        return {"ok": False, "url": clean, "error": str(e)}


BROWSER_TOOL = {
    "type": "function",
    "function": {
        "name": "open_url_in_browser",
        "description": "Open a URL in a new tab of the user's default browser. Use only when the user asks to open, "
                       "launch or show a link (e.g. 'open it', 'start it in a tab'); pass the exact URL from earlier "
                       "search results.",
        "parameters": {"type": "object",
                       "properties": {"url": {"type": "string", "description": "full http:// or https:// URL"}},
                       "required": ["url"]},
    },
}
