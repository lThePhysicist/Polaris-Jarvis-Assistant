"""Work with text you copied or the page you are reading: summarize, translate, explain, fix, and dictation."""
import sys
import time
from polaris.skills.base import Skill, Result
from polaris.skills.winutil import get_clipboard, set_clipboard  # noqa: F401 (platform-neutral)

if sys.platform == "win32":
    import ctypes
    import ctypes.wintypes as wt

    _u, _k = ctypes.windll.user32, ctypes.windll.kernel32
    _u.GetClipboardData.restype = wt.HANDLE
    _k.GlobalLock.restype = ctypes.c_void_p
    _k.GlobalLock.argtypes = [wt.HANDLE]
    _k.GlobalAlloc.restype = wt.HANDLE
    _k.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    _k.GlobalUnlock.argtypes = [wt.HANDLE]
    _u.GetClipboardData.argtypes = [wt.UINT]
    _u.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
    _u.SetClipboardData.restype = wt.HANDLE
    _u.OpenClipboard.argtypes = [wt.HWND]

    def _win_get_clipboard():
        for _ in range(5):
            if _u.OpenClipboard(None):
                break
            time.sleep(0.05)
        else:
            return ""
        try:
            h = _u.GetClipboardData(13)                     # CF_UNICODETEXT
            if not h:
                return ""
            p = _k.GlobalLock(h)
            try:
                return ctypes.wstring_at(p) if p else ""
            finally:
                _k.GlobalUnlock(h)
        finally:
            _u.CloseClipboard()

    def _win_set_clipboard(text):
        data = (text + "\0").encode("utf-16-le")
        h = _k.GlobalAlloc(0x0042, len(data))
        p = _k.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        _k.GlobalUnlock(h)
        for _ in range(5):
            if _u.OpenClipboard(None):
                break
            time.sleep(0.05)
        else:
            return False
        try:
            _u.EmptyClipboard()
            _u.SetClipboardData(13, h)
            return True
        finally:
            _u.CloseClipboard()

_TASKS = {
    "summarize": "Summarize this in 2-4 short sentences.",
    "translate": "Translate this into {lang}. Output only the translation.",
    "explain": "Explain this simply and briefly, like to a smart student. If it is code, say what it does and any bug you notice.",
    "fix": "Fix the spelling and grammar. Output only the corrected text.",
    "reply": "Write a short, friendly reply to this message. Output only the reply.",
    "bullets": "Turn this into 3-6 short bullet points.",
}

def _llm_task(llm, task, text, lang="Turkish"):
    prompt = _TASKS[task].format(lang=lang)
    return llm.chat([{"role": "system", "content": "You are a precise writing assistant. No preamble."},
                     {"role": "user", "content": f"{prompt}\n\n---\n{text[:6000]}"}], num_predict=500).strip()

class ClipboardTask(Skill):
    name = "text.clipboard"
    description = "Do something with the copied text: summarize, translate, explain (also code), fix grammar, write a reply, bullet points"
    risk = "none"
    slow = True
    params = {"task": "summarize|translate|explain|fix|reply|bullets", "lang": "target language for translate"}

    def __init__(self, llm, show):
        self.llm, self.show = llm, show

    def run(self, args):
        text = get_clipboard().strip()
        if not text:
            return Result(False, "Your clipboard is empty. Copy some text first.")
        task = args.get("task") or "summarize"
        if task not in _TASKS:
            task = "summarize"
        if not self.llm.available():
            return Result(False, "My language model isn't running.")
        out = _llm_task(self.llm, task, text, args.get("lang") or "Turkish")
        set_clipboard(out)                               # ready to paste
        self.show({"kind": "answer", "title": f"{task.title()} // clipboard", "text": out})
        import re
        plain = re.sub(r"[*_`#>]+", "", out)
        plain = re.sub(r"(?m)^\s*[-•]\s*", "", plain).replace("\n", " ")
        speak = plain[:600] if task in ("summarize", "explain") else plain[:200]
        return Result(True, speak + ("" if task in ("summarize", "explain") else " It's on your clipboard, ready to paste."))

class PageTask(Skill):
    name = "text.page"
    description = "Summarize or answer a question about the web page open in the browser"
    risk = "none"
    slow = True
    params = {"question": "optional question about the page"}

    def __init__(self, llm, show):
        self.llm, self.show = llm, show

    def run(self, args):
        from polaris.skills.keyinput import Controller, Key
        from polaris.skills import winutil
        from polaris.skills.web import browser_window
        hwnd = browser_window()
        if hwnd is None or not winutil.focus(hwnd):
            return Result(False, "I don't see an open browser page.")
        old = get_clipboard()
        kb = Controller()
        with kb.pressed(Key.ctrl):
            kb.tap("l")
        time.sleep(0.1)
        with kb.pressed(Key.ctrl):
            kb.tap("c")
        time.sleep(0.15)
        kb.tap(Key.esc)
        url = get_clipboard().strip()
        set_clipboard(old)
        if not url.startswith("http"):
            return Result(False, "I couldn't read the page address.")
        try:
            import trafilatura
            html = trafilatura.fetch_url(url)
            text = trafilatura.extract(html) if html else ""
        except Exception:
            text = ""
        if not text:
            return Result(False, "I couldn't read that page (it may need a login).")
        q = (args.get("question") or "").strip()
        msg = (f"Answer this question using only the page: {q}" if q else
               "Summarize this page in 3-4 short spoken sentences: what it is about and the key points.")
        out = self.llm.chat([{"role": "system", "content": "You read web pages for the user. Be brief, no markdown."},
                             {"role": "user", "content": f"{msg}\n\nPAGE ({url}):\n{text[:7000]}"}], num_predict=300).strip()
        self.show({"kind": "answer", "title": "Page // summary", "text": out, "sources": [{"title": url, "url": url}]})
        return Result(True, out)

class Dictation(Skill):
    name = "text.dictation"
    description = "Dictation mode: everything you say next is typed into the active window, until you say 'stop dictation'"
    risk = "none"
    params = {"on": "true or false"}

    def __init__(self, ctx):
        self.ctx = ctx

    def run(self, args):
        on = str(args.get("on", "true")).lower() not in ("false", "0", "off", "no")
        self.ctx.dictation = on
        return Result(True, "Dictation on. Speak, and say 'stop dictation' when you're done." if on else "Dictation off.")
