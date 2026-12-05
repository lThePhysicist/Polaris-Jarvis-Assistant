import time
import webbrowser
from urllib.parse import quote_plus
from polaris.skills.base import Skill, Result

def browser_window():
    """The open browser window to use: the one in front if it is a browser, else the most recent one."""
    from polaris.skills import winutil
    fg = winutil.foreground()                     # platform-neutral (was user32 directly; broke on Linux)
    best = None
    for hwnd, title, pid in winutil.list_windows():
        if winutil.proc_base(pid) in winutil.BROWSERS and title.strip():
            if fg and int(hwnd) == int(fg):
                return hwnd
            best = best or hwnd
    return best

def go(url, new_tab=False):
    """Opens url in YOUR open browser window (current tab, or a new tab), instead of a new window."""
    from polaris.skills.keyinput import Controller, Key
    from polaris.skills import winutil
    hwnd = browser_window()
    if hwnd is None or not winutil.focus(hwnd):
        webbrowser.open(url)
        return False
    kb = Controller()
    with kb.pressed(Key.ctrl):
        kb.tap("t" if new_tab else "l")
    time.sleep(0.12)
    kb.type(url)
    time.sleep(0.05)
    kb.tap(Key.enter)
    return True

class OpenUrl(Skill):
    name = "web.open_url"
    description = "Open a web address (for example github.com) in the browser"
    params = {"url": "web address"}

    def describe(self, args):
        return f"I'll open {args.get('url')} in your browser."

    def run(self, args):
        url = args.get("url", "").strip()
        if not url:
            return Result(False, "I need an address.")
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url
        go(url, new_tab=bool(args.get("new_tab")))
        return Result(True, "Opened.")

class YoutubeSearch(Skill):
    name = "web.youtube_search"
    description = "Search YouTube"
    params = {"query": "what to search for"}

    def describe(self, args):
        return f"I'll search YouTube for {args.get('query')}."

    def run(self, args):
        go("https://www.youtube.com/results?search_query=" + quote_plus(args.get("query", "")))
        return Result(True, "Here are the YouTube results.")

class GoogleSearch(Skill):
    name = "web.google_search"
    description = "Search Google"
    params = {"query": "what to search for"}

    def describe(self, args):
        return f"I'll search Google for {args.get('query')}."

    def run(self, args):
        go("https://www.google.com/search?q=" + quote_plus(args.get("query", "")))
        return Result(True, "Here are the Google results.")

class BrowserAction(Skill):
    name = "browser.action"
    description = "Control the open browser: back, forward, refresh, new tab, next/previous tab, find on page, zoom"
    risk = "none"
    params = {"action": "back | forward | refresh | new_tab | next_tab | prev_tab | find | zoom_in | zoom_out", "text": "for find"}

    _KEYS = {"back": ("alt", "left"), "forward": ("alt", "right"), "refresh": (None, "f5"), "new_tab": ("ctrl", "t"),
             "next_tab": ("ctrl", "tab"), "prev_tab": ("ctrl+shift", "tab"), "find": ("ctrl", "f"),
             "zoom_in": ("ctrl", "="), "zoom_out": ("ctrl", "-")}

    def run(self, args):
        from polaris.skills.keyinput import Controller, Key
        from polaris.skills import winutil
        act = args.get("action", "")
        if act not in self._KEYS:
            return Result(False, "I don't know that browser action.")
        hwnd = browser_window()
        if hwnd is None or not winutil.focus(hwnd):
            return Result(False, "I don't see an open browser window.")
        mod, key = self._KEYS[act]
        kb = Controller()
        k = getattr(Key, key, None) if len(key) > 1 else key
        mods = [getattr(Key, m) for m in mod.split("+")] if mod else []
        for m in mods:
            kb.press(m)
        kb.tap(k)
        for m in reversed(mods):
            kb.release(m)
        if act == "find" and args.get("text"):
            time.sleep(0.15)
            kb.type(args["text"])
        return Result(True, {"back": "Back.", "forward": "Forward.", "refresh": "Refreshed.", "new_tab": "New tab."}.get(act, "Done."))
