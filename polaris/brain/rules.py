import json
import logging
import os
import re
from pathlib import Path
from urllib.parse import urlparse
from polaris.brain.base import Action, Plan
from polaris.core.text import fold

log = logging.getLogger("polaris.rules")

_DOMAIN = re.compile(r"^(?:https?://)?[\w-]+(?:\.[\w-]+)+(?:/\S*)?$", re.I)
_IT = ("it", "that", "this", "them")
_PRONOUNS = {"that", "it", "this", "them", "that one", "this one", "current", "active"}
_BROWSER_WORDS = {"browser", "web browser", "internet", "edge", "microsoft edge", "chrome", "google chrome",
                  "firefox", "brave", "opera"}
_SHORTCUTS = {"copy": "ctrl+c", "paste": "ctrl+v", "cut": "ctrl+x", "undo": "ctrl+z",
              "redo": "ctrl+y", "select all": "ctrl+a", "save": "ctrl+s"}
_MEDIA = [
    (r"\bvolume\s+up\b|\b(?:turn|raise|increase)\s+(?:the\s+)?volume\b|\blouder\b|\bturn\s+it\s+up\b", "vol_up"),
    (r"\bvolume\s+down\b|\b(?:lower|decrease|reduce)\s+(?:the\s+)?volume\b|\bquieter\b|\bturn\s+it\s+down\b", "vol_down"),
    (r"\b(?:un)?mute\b", "mute"),
    (r"^\s*(?:pause|unpause|un\s+pause|resume|continue|play|stop)(?:\s+(?:playing|the|it|this|my))?"
     r"(?:\s+(?:music|video|song|track|playback|spotify|youtube|it))?(?:\s+(?:on\s+)?(?:spotify|youtube))?\s*$", "play_pause"),
    (r"^\s*(?:next|skip)(?:\s+(?:song|track|video|one))?\s*$|\bskip\s+(?:this|the)\s+(?:song|track|video)\b"
     r"|\bnext\s+(?:song|track|video)\b|\b(?:play\s+)?the\s+next\s+(?:one|song|track|video)\b", "next"),
    (r"^\s*(?:previous|back)(?:\s+(?:song|track|video|one))?\s*$|\bprevious\s+(?:song|track|video|one)\b"
     r"|\b(?:go\s+)?back\s+to\s+the\s+(?:previous|last)\s+(?:song|track|video)\b", "prev"),
]

# "can you open ...", "please open ...", "no, open ..." gibi nezaket/konuşma önekleri
_LEAD = re.compile(
    r"^\s*(?:(?:hey|ok|okay|so|um|uh|well|then|now|and|no|yes|yeah|oh|hmm)\s+)*"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?"
    r"|i\s+(?:want|need)\s+you\s+to\s+|i\s+(?:would|d)\s+like\s+you\s+to\s+"
    r"|go\s+ahead\s+and\s+|let\s+s\s+)?(?:please\s+)?")
# "... please", "... on my browser", "... online" gibi sondaki gereksiz kısımlar
_TRAIL = re.compile(
    r"(?:\s+(?:please|now|online"
    r"|(?:on|in|using|with)\s+(?:the\s+|my\s+)?(?:browser|internet|web|google|chrome|edge)))+\s*$")
# "... and read it to me", "... and tell me" => sonucu sesli oku
_READ_TAIL = re.compile(r"\s+and\s+(?:read|tell|summari[sz]e)\b.*$|\s+(?:and\s+)?read\s+(?:it|them|that)(?:\s+to\s+me)?\s*$")
# birleşik komutlar: "open X and Y", "open X, then Y"
_SPLIT = re.compile(r"\s*,?\s+(?:and\s+then|and|then)\s+", re.I)
_VERB = re.compile(r"^\s*(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?)?(?:please\s+)?(open|launch|start|run|close)\b", re.I)

_UNITS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
          "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}

def _g(raw, m, name):
    """Eşleşen grubu orijinal metinden alır (fold uzunluğu koruduğu için indeksler hizalı)."""
    return raw[m.start(name):m.end(name)].strip(" ,.!?")

def _clean(raw):
    """Nezaket önekleri ve gereksiz kuyrukları atar. raw ve fold(raw) aynı indekslerle kısalır."""
    f = fold(raw)
    m = _LEAD.match(f)
    if m and m.end():
        raw, f = raw[m.end():], f[m.end():]
    speak = False
    m = _READ_TAIL.search(f)
    if m:
        speak, raw, f = True, raw[:m.start()], f[:m.start()]
    while True:
        m = re.search(r"\s+for\s+me\b", f)
        if not m:
            break
        raw, f = raw[:m.start()] + raw[m.end():], f[:m.start()] + f[m.end():]
    m = _TRAIL.search(f)
    if m:
        raw, f = raw[:m.start()], f[:m.start()]
    return raw, f, speak

def _words_to_numbers(s):
    """'nine plus twenty five' -> '9 plus 25'"""
    toks, out, i = s.split(), [], 0
    while i < len(toks):
        t = toks[i]
        if t in _TENS:
            v = _TENS[t]
            if i + 1 < len(toks) and toks[i + 1] in _UNITS and 1 <= _UNITS[toks[i + 1]] <= 9:
                v += _UNITS[toks[i + 1]]
                i += 1
            out.append(str(v))
        elif t in _UNITS:
            out.append(str(_UNITS[t]))
        else:
            out.append(t)
        i += 1
    return " ".join(out)

def _math(raw):
    """Doğal dildeki hesapları ifadeye çevirir: 'what is the square of 9' -> ('(9)**2', 'the square of 9').
    Hesap değilse None."""
    s = raw.lower().strip(" ?!.,")
    s = re.sub(r"(?<=\d),(?=\d{3})", "", s)
    s = _words_to_numbers(s)
    s = re.sub(r"^(?:what\s+is|what\s*['’]?s|how\s+much\s+is|calculate|compute|solve|work\s+out|tell\s+me)\s+", "", s).strip()
    if not s:
        return None
    n = r"(\d+(?:\.\d+)?)"
    e = s
    e = re.sub(r"(?:the\s+)?square\s+root\s+of\s+" + n, r"sqrt(\1)", e)
    e = re.sub(r"(?:the\s+)?square\s+of\s+" + n, r"(\1)**2", e)
    e = re.sub(r"(?:the\s+)?cube\s+of\s+" + n, r"(\1)**3", e)
    e = re.sub(n + r"\s+squared", r"(\1)**2", e)
    e = re.sub(n + r"\s+cubed", r"(\1)**3", e)
    e = re.sub(r"\s*(?:to\s+the\s+power\s+of|to\s+the\s+power|power\s+of|\^)\s*", "**", e)
    e = re.sub(n + r"\s*(?:percent|%)\s+of\s+" + n, r"(\1/100*\2)", e)
    e = re.sub(r"\s+(?:multiplied\s+by|times)\s+|(?<=\d)\s*[x×]\s*(?=\d)", "*", e)
    e = re.sub(r"\s+(?:divided\s+by|over)\s+", "/", e)
    e = re.sub(r"\s+plus\s+", "+", e)
    e = re.sub(r"\s+minus\s+", "-", e)
    e = re.sub(r"\s+(?:mod|modulo)\s+", "%", e)
    e = e.replace("=", "").strip()
    if not re.fullmatch(r"[\d\s.+\-*/()%]+", e.replace("sqrt", "")):
        return None
    if not re.search(r"[+\-*/%]|sqrt", e):
        return None
    return e, s

class RuleBrain:
    """Hızlı ve kesin: önce senin user_commands.json'daki cümlelerin, sonra hesaplar ve yaygın İngilizce komut kalıpları.
    Birleşik komutları parçalar ("open X and Y"), son konuyu ve son açılan şeyi hatırlar ("close that").
    Anlamazsa None döner."""
    def __init__(self, cfg):
        self.cfg = cfg
        self._uc_path = Path(cfg.USER_COMMANDS) if cfg.USER_COMMANDS else Path(__file__).resolve().parents[2] / "user_commands.json"
        self._uc, self._uc_mtime = {}, None
        self._topic = None                      # son aranan/araştırılan konu
        self._expect = None                     # "search": bir sonraki cümle arama metni
        self._last = None                       # son açılan şey: ("tab", "YouTube") veya ("app", "spotify")

    def _user_commands(self):
        """Dosya değiştiyse yeniden okur: yeniden başlatmadan düzenleyebilirsin."""
        try:
            mtime = os.path.getmtime(self._uc_path)
        except OSError:
            self._uc, self._uc_mtime = {}, None
            return self._uc
        if mtime != self._uc_mtime:
            try:
                with open(self._uc_path, encoding="utf-8") as fh:
                    data = json.load(fh)
                self._uc = {fold(k).strip(): v for k, v in data.items()
                            if isinstance(v, list) and not k.startswith("_")}
                log.info("%d özel komut yüklendi", len(self._uc))
            except Exception as e:
                log.warning("user_commands.json okunamadı: %s", e)
                self._uc = {}
            self._uc_mtime = mtime
        return self._uc

    def _resolve(self, q):
        """'it/that' deyince son konuyu kullan."""
        return self._topic if fold(q).strip() in _IT else q

    def _close_last(self):
        if not self._last:
            return Plan(say="Tell me which app to close.")
        kind, val = self._last
        if kind == "tab":
            return Plan(actions=[Action("browser.close_tabs", {"match": val})])
        return Plan(actions=[Action("apps.close", {"name": val})])

    # ---------- giriş noktaları ----------
    def understand(self, text, addressed=True):
        expect, self._expect = self._expect, None
        plan = self._parse(text)
        if plan is None and expect == "search" and text.strip() and addressed:
            q = text.strip(" ,.!?")
            self._topic, self._last = q, ("tab", "Google Search")
            return Plan(actions=[Action("web.google_search", {"query": q})])
        return plan

    def _parse(self, text):
        raw, f, _ = _clean(text.strip())

        # "open YouTube and search for lofi" => doğrudan YouTube araması
        m = re.match(r"^\s*open(?:\s+up)?\s+(?:the\s+)?(?P<site>youtube|google)\s+and\s+(?:then\s+)?"
                     r"(?:search|look\s+up|find|play|watch)(?:\s+for)?\s+(?P<q>.+?)\s*$", f)
        if m:
            q = self._resolve(_g(raw, m, "q"))
            self._topic = q
            if m["site"] == "youtube":
                self._last = ("tab", "YouTube")
                return Plan(actions=[Action("web.youtube_search", {"query": q})])
            self._last = ("tab", "Google Search")
            return Plan(actions=[Action("web.google_search", {"query": q})])

        comp = self._compound(text)
        return comp if comp else self._parse_one(text)

    def _compound(self, text):
        """'open Spotify and Chrome', 'open Notepad and type hello': parçaları ayrı ayrı çözüp birleştirir.
        Parçalardan biri anlaşılmazsa None döner (tek komut olarak denenir)."""
        parts = [p for p in _SPLIT.split(text.strip()) if p.strip()]
        if not 2 <= len(parts) <= 4:
            return None
        saved = (self._topic, self._last, self._expect)
        verb_m = _VERB.match(parts[0])
        verb = verb_m.group(1).lower() if verb_m else None
        actions = []
        for i, p in enumerate(parts):
            plan = self._parse_one(p)
            if (plan is None or not plan.actions) and i > 0 and verb:
                plan = self._parse_one(f"{verb} {p}")       # "open YouTube and Spotify" -> "open Spotify"
            if plan is None or not plan.actions:
                self._topic, self._last, self._expect = saved
                return None
            actions += plan.actions
        return Plan(actions=actions)

    def _parse_one(self, text):
        raw, f, speak = _clean(text.strip())

        # 0) kendi komutların
        cmds = self._user_commands()
        if cmds:
            key = re.sub(r"^(?:run|start|activate|enable|launch|do)\s+", "", f).strip()
            steps = cmds.get(f.strip()) or cmds.get(key)
            if steps:
                actions = [Action(s["skill"], s.get("args") or {}) for s in steps
                           if isinstance(s, dict) and s.get("skill")]
                if actions:
                    return Plan(actions=actions)

        if re.search(r"^\s*(?:quit|exit)(?:\s+polaris)?\s*$|\bclose\s+yourself\b|\bshut\s+yourself\s+down\b|\bturn\s+yourself\s+off\b", f):
            return Plan(actions=[Action("system.quit")])

        # hesap makinesi (modelsiz çalışır)
        calc = _math(raw)
        if calc:
            return Plan(actions=[Action("math.calc", {"expression": calc[0], "label": calc[1]})])

        # sadece "search" dedi: sonraki cümleyi arama metni al
        if re.fullmatch(r"\s*(?:search|search\s+for|google|look\s+up|search\s+the\s+web)\s*", f):
            self._expect = "search"
            return Plan(say="What should I search for?")

        # makaleleri oku: "read some articles about X", "search articles about it and read to me"
        m = re.match(r"^\s*(?:read|search|find|get|look\s+up|show|tell)(?:\s+(?:for|me|about))*\s+"
                     r"(?:some\s+|the\s+|a\s+few\s+)?(?:articles?|news|information|info)"
                     r"(?:\s+(?:about|on|regarding))?\s*(?P<q>.*?)\s*(?:to\s+me)?\s*$", f)
        if m:
            q = self._resolve(_g(raw, m, "q")) if _g(raw, m, "q") else self._topic
            if not q:
                return Plan(say="What should I read about?")
            self._topic = q
            return Plan(actions=[Action("write.document", {"topic": q, "kind": "spoken",
                                                           "research": "true", "output": "say"})])

        # YouTube araması
        for pat in (r"^\s*(?:search\s+)?youtube\s+for\s+(?P<q>.+?)\s*$",
                    r"^\s*(?:play|watch|find|look\s+for|look\s+up|search(?:\s+for)?)\s+(?P<q>.+?)\s+(?:on|in|at)\s+youtube\s*$",
                    r"^\s*(?:search|find)\s+(?:on\s+|in\s+)?youtube\s+(?P<q>.+?)\s*$"):
            m = re.match(pat, f)
            if m:
                q = self._resolve(_g(raw, m, "q"))
                if not q:
                    return Plan(say="What should I search for?")
                self._topic, self._last = q, ("tab", "YouTube")
                return Plan(actions=[Action("web.youtube_search", {"query": q})])

        # Google / web araması
        m = re.match(r"^\s*(?:google|search\s+(?:google\s+for|the\s+web\s+for|the\s+internet\s+for|online\s+for|for)|look\s+up|search)\s+(?P<q>.+?)\s*$", f)
        if m:
            q = self._resolve(_g(raw, m, "q"))
            if not q:
                return Plan(say="What should I search for?")
            self._topic, self._last = q, ("tab", "Google Search")
            return Plan(actions=[Action("web.google_search", {"query": q})])

        # medya / ses
        m = re.search(r"\b(?:set\s+(?:the\s+)?)?volume\s+(?:to\s+|at\s+)?(?P<n>\d{1,3}|max|maximum|full|half)(?:\s*(?:percent|%))?\s*$", f)
        if m:
            n = {"max": 100, "maximum": 100, "full": 100, "half": 50}.get(m.group("n"), m.group("n"))
            return Plan(actions=[Action("media.volume", {"percent": n})])
        if re.search(r"\bwhat\s*(?:s|is)\s+(?:this\s+|the\s+)?(?:playing|song|track|video)\b|\bwhat\s+song\s+is\s+this\b|\bname\s+of\s+(?:the\s+|this\s+)?(?:song|track)\b"
                     r"|\bwho\s+(?:is\s+)?(?:singing|sings)\b|\bwhat\s+am\s+i\s+(?:listening|watching)\b", f):
            return Plan(actions=[Action("media.now_playing")])
        m = re.search(r"\b(?:privacy|private|offline|incognito)\s+mode\s+(?P<s>on|off)\b|\bgo\s+(?P<g>offline|private|online)\b"
                      r"|\b(?P<t>turn\s+(?:on|off))\s+(?:the\s+)?(?:privacy|private|offline)\s+mode\b", f)
        if m:
            on = (m.group("s") == "on") or (m.group("g") in ("offline", "private")) or (m.group("t") or "").endswith("on")
            return Plan(actions=[Action("system.privacy", {"on": on})])
        if re.search(r"\block\s+(?:the\s+|my\s+)?(?:computer|pc|screen|laptop)\b", f):
            return Plan(actions=[Action("system.lock")])
        if re.search(r"\b(?:what\s+are\s+)?my\s+reminders\b|\bwhat\s+do\s+i\s+have\s+(?:today|tomorrow|later)\b"
                     r"|\b(?:any|list|read)\s+(?:my\s+)?reminders\b", f):
            return Plan(actions=[Action("reminders.list")])
        if re.search(r"\bbattery\b", f):
            return Plan(actions=[Action("system.battery")])
        if re.search(r"\b(?:system|computer|pc)\s+(?:status|stats|health|usage)\b|\bcpu\b|\bram\s+usage\b|\bmemory\s+usage\b", f):
            return Plan(actions=[Action("system.status")])
        for pattern, action in _MEDIA:
            if re.search(pattern, f):
                return Plan(actions=[Action("media.key", {"action": action})])

        # speaker verification: "learn my voice" / "forget my voice"
        if re.search(r"\b(?:learn|remember|record|enroll|register)\s+(?:my\s+)?voice\b", f):
            return Plan(actions=[Action("voice.enroll")])
        if re.search(r"\b(?:forget|delete|remove|reset)\s+(?:my\s+)?voice\b", f):
            return Plan(actions=[Action("voice.enroll", {"forget": True})])

        # face scan -> 3D model in hand3d ("open the camera", "scan my face", "make a 3d model of my face")
        if re.search(r"\b(?:open|turn\s+on|start)\s+(?:the\s+|my\s+)?(?:camera|webcam)\b|\bscan\s+(?:my\s+)?face\b|"
                     r"\b(?:3\s*d|three\s+d)\s+(?:model|scan|mesh)\s+of\s+(?:my\s+)?face\b|\bface\s+(?:scan|model)\b|"
                     r"\b(?:model|scan|mesh)\s+of\s+(?:my|me|the)\s+face\b|"
                     r"\b(?:make|create|build)\s+(?:a|it|me\s+a)\s+(?:3\s*d|three\s*d|truly|tree\s*d)\s+mod(?:el|e)\b", f):
            return Plan(actions=[Action("face.scan")])

        # hand3d görüntüleyici
        if re.search(r"\b(?:open|start|launch|run)\s+(?:the\s+)?(?:hand\s*3\s*d|3\s*d\s+viewer|hand\s+viewer|viewer\s*$|model\s+viewer|hologram\s*$|the\s+hologram|hand\s+tracking)", f):
            return Plan(actions=[Action("hand3d.launch")])

        # saat / tarih
        if re.search(r"what\s+time|\btime\s+is\s+it|\bcurrent\s+time", f):
            return Plan(actions=[Action("system.time")])
        if re.search(r"what\s+(?:s\s+|is\s+)?(?:the\s+)?(?:date|day)\b|\btoday\s+s\s+date", f):
            return Plan(actions=[Action("system.date")])

        # ekran görüntüsü
        SHOT = r"(?:screen\s*shots?|screenshots?|sequence\s*shots?|screen\s+captures?)"   # "sequence shot" = misheard
        if re.search(r"\bwhere\s+(?:did|do|have)\s+you\s+(?:save|put|store|keep)\b.*\b" + SHOT, f) or \
                re.search(r"\bwhere\s+(?:is|are)\s+(?:the|my|that)\s+" + SHOT, f):
            return Plan(actions=[Action("desktop.screenshot_where")])
        if re.search(r"\bopen\s+(?:the\s+)?(?:" + SHOT + r"\s+folder|folder\s+(?:of|with|where|that|you|in\s+which).*\b" + SHOT + r")", f) or \
                re.search(r"\bshow\s+me\s+(?:the\s+|my\s+)?(?:last\s+)?" + SHOT + r"\b", f):
            return Plan(actions=[Action("desktop.screenshot_where", {"open": "true"})])
        m = re.search(r"\b(?:save|put|store)\s+(?:the\s+|my\s+|all\s+)?" + SHOT + r"\s+(?:to|on|in)\s+(?:the\s+|my\s+)?(?P<w>desktop|pictures?)\b", f)
        if m:                                                 # "save screenshots to my desktop" = change the default
            return Plan(actions=[Action("desktop.screenshot", {"where": "desktop" if m.group("w") == "desktop" else "pictures", "remember": "true"})])
        if re.search(r"\bscreenshot\b|\b(?:take|capture|grab)\s+(?:a\s+|another\s+|a\s+new\s+|one\s+more\s+)?(?:screen|sequence\s*shot)", f):
            m = re.search(r"\b(?:to|on|in)\s+(?:the\s+|my\s+)?(?P<w>desktop|pictures?)\b", f)
            return Plan(actions=[Action("desktop.screenshot", {"where": ("desktop" if m.group("w") == "desktop" else "pictures") if m else ""})])

        # pencere / klavye
        if re.search(r"\b(?:switch|change)\s+(?:the\s+)?window\b|\balt\s*tab\b", f):
            return Plan(actions=[Action("desktop.hotkey", {"keys": "alt+tab"})])
        if re.search(r"\bshow\s+(?:the\s+)?desktop\b|\bminimi[sz]e\s+(?:all|everything)\b", f):
            return Plan(actions=[Action("desktop.hotkey", {"keys": "win+d"})])
        if re.search(r"\bclose\s+(?:this\s+|the\s+)?tab\b", f):
            return Plan(actions=[Action("desktop.hotkey", {"keys": "ctrl+w"})])
        if re.search(r"\bclose\s+(?:this\s+|the\s+)?(?:window|app|program)\s*$", f):
            return Plan(actions=[Action("desktop.hotkey", {"keys": "alt+f4"})])

        # "close the YouTube pages/tabs/windows" => başlığında YouTube geçen tarayıcı sekmelerini kapat
        m = re.match(r"^\s*close\s+(?:all\s+)?(?:the\s+|my\s+|these\s+|those\s+)?(?P<x>.+?)\s+(?:pages?|tabs?|windows?)\s*$", f)
        if m:
            x = _g(raw, m, "x")
            fx = fold(x).strip()
            if fx in _PRONOUNS:
                return self._close_last()
            if fx in _BROWSER_WORDS:
                return Plan(actions=[Action("apps.close", {"name": x})])
            return Plan(actions=[Action("browser.close_tabs", {"match": x})])

        m = re.match(r"^\s*(copy|paste|cut|undo|redo|select all|save)(?:\s+(?:that|this|it))?\s*$", f)
        if m:
            return Plan(actions=[Action("desktop.hotkey", {"keys": _SHORTCUTS[m.group(1)]})])
        m = re.match(r"^\s*type\s+(?P<q>.+?)\s*$", f)
        if m:
            return Plan(actions=[Action("desktop.type_text", {"text": _g(raw, m, "q")})])

        # uygulama kapat ("close Spotify", "close the browser", "close that")
        m = re.match(r"^\s*(?:close|kill|terminate|quit|exit)\s+(?:the\s+)?(?P<app>.+?)\s*$", f)
        if m:
            name = _g(raw, m, "app")
            if fold(name).strip() in _PRONOUNS:
                return self._close_last()
            return Plan(actions=[Action("apps.close", {"name": name})])

        # araştır / yaz
        m = re.match(r"^\s*(?:research|look\s+into|find\s+out\s+about)\s+(?P<q>.+?)\s*$", f)
        if m:
            q = self._resolve(_g(raw, m, "q"))
            self._topic = q
            return Plan(actions=[Action("write.document", {"topic": q, "kind": "spoken" if speak else "summary",
                                                           "research": "true", "output": "say" if speak else "file"})])
        m = re.match(r"^\s*write\s+(?:me\s+)?(?:an?\s+)?(?P<kind>summary|essay|report|email|notes?|paragraph|article|post|letter)"
                     r"\s+(?:about|on|of|for|to)\s+(?P<q>.+?)\s*$", f)
        if m:
            kind = _g(raw, m, "kind").lower()
            research = "true" if kind in ("summary", "essay", "report", "article") else "false"
            q = self._resolve(_g(raw, m, "q"))
            self._topic = q
            return Plan(actions=[Action("write.document", {"topic": q, "kind": kind,
                                                           "research": research, "output": "file"})])

        # dosya aç
        m = re.match(r"^\s*open\s+(?:my\s+|the\s+)?(?P<q>.+?)\s+(?:file|folder|document)\s*$", f)
        if m:
            return Plan(actions=[Action("files.open", {"name": _g(raw, m, "q")})])

        # uygulama / site aç (en genel kural, en sonda)
        m = re.match(r"^\s*(?:open(?:\s+up)?|launch|start|run|go\s+to)\s+(?:the\s+)?(?P<app>.+?)\s*$", f)
        if m:
            target = _g(raw, m, "app")
            if _DOMAIN.match(target):
                host = urlparse(target if "//" in target else "//" + target).hostname or target
                self._last = ("tab", host.replace("www.", "").split(".")[0])
                return Plan(actions=[Action("web.open_url", {"url": target})])
            if len(target.split()) <= 4:                 # çok uzun "uygulama adı" büyük ihtimalle başka bir istek
                self._last = ("app", target)
                return Plan(actions=[Action("apps.open", {"name": target})])
            return None

        # sohbet
        if re.match(r"^\s*(?:hello|hi|hey)(?:\s+there)?\s*$", f):
            return Plan(say="Hello! How can I help?")
        if re.search(r"\bthank", f):
            return Plan(say="You're welcome.")
        if re.search(r"how\s+are\s+you", f):
            return Plan(say="I'm doing well, thanks. How can I help?")
        if re.search(r"who\s+are\s+you|your\s+name", f):
            return Plan(say="I'm Polaris, your local desktop assistant.")
        return None