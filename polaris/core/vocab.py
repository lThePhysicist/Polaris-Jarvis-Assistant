import difflib
import os
import re
from pathlib import Path
from polaris.core.text import fold

def _sk(w):
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[aeiouy]", "", w))

_PROTECT = {  # everyday command words are never "corrected" into a vocabulary term (close -> Colosseum)
    "close", "open", "play", "pause", "stop", "next", "show", "search", "find", "start", "launch", "scan", "route",
    "mute", "unmute", "louder", "quieter", "volume", "back", "forward", "skip", "resume", "music", "screen", "camera",
    "yourself", "youtube", "google", "window", "windows", "tab", "tabs", "page", "map", "maps", "zoom", "move",
    "learn", "forget", "voice", "face", "time", "weather", "news", "note", "notes", "remind", "reminder", "timer",
}

class Vocabulary:
    """Özel isimler listesi (vocabulary.txt): Whisper'a ipucu verir ve yanlış duyulanları düzeltir."""
    def __init__(self, path=""):
        self.path = Path(path) if path else Path(__file__).resolve().parents[2] / "vocabulary.txt"
        self._terms, self._m = [], None

    def terms(self):
        try:
            m = os.path.getmtime(self.path)
        except OSError:
            self._terms, self._m = [], None
            return self._terms
        if m != self._m:
            lines = self.path.read_text(encoding="utf-8").splitlines()
            self._terms = [l.strip() for l in lines if l.strip() and not l.lstrip().startswith("#")]
            self._m = m
        from polaris.core import learn
        return self._terms + [p for p in learn.places() if p not in self._terms]

    def places(self):
        """Lines under the '# Places' heading of vocabulary.txt."""
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out, on = [], False
        for l in lines:
            t = l.strip()
            if t.startswith("#"):
                on = t.lower().startswith("# places")
            elif t and on:
                out.append(t)
        return out

    def hotwords(self, limit=8):
        """Only the terms above '# Places': feeding Whisper a long name list makes it recite the list
        on noise/music ('Eiffel Tower, Kaunas, Taksim, ...'). Places are still fixed afterwards by correct()."""
        out = []
        for l in self.path.read_text(encoding="utf-8").splitlines() if self.path.exists() else []:
            if l.lstrip().startswith("#") and "place" in l.lower():
                break
            if l.strip() and not l.lstrip().startswith("#"):
                out.append(l.strip())
        return ", ".join(out[:limit])

    def recited(self, text):
        """Text that is mostly a comma list of vocabulary terms = a hotword hallucination."""
        items = [fold(x).strip(" .!?") for x in text.split(",") if x.strip()]
        if len(items) < 2:
            return False
        known = [fold(t).strip() for t in self.terms()]
        hits = sum(1 for x in items if any(difflib.SequenceMatcher(None, x, k).ratio() >= 0.75 for k in known))
        if hits >= max(2, len(items) // 2):
            return True
        parts = [x.strip() for x in text.split(",") if x.strip()]      # "Eiffel Tower, Kizal, Ollam": bare name list
        return len(parts) >= 3 and all(len(x.split()) <= 2 and x[:1].isupper() for x in parts)

    def correct(self, text):
        terms = self.terms()
        if not terms or not text:
            return text
        toks = text.split()
        for term in terms:
            tt, tl = term.split(), fold(term).strip()
            n = len(tt)
            if len(tl) < 4:
                continue
            i = 0
            while i <= len(toks) - n:
                win = toks[i:i + n]
                w = fold(" ".join(re.sub(r"[^\w']", "", x) for x in win)).strip()
                if w and w == tl and " ".join(win).strip(".,!?") != term:   # besiktas -> Beşiktaş
                    tail = re.search(r"[^\w']+$", win[-1])
                    toks[i:i + n] = [term + (tail.group(0) if tail else "")]
                elif w and w != tl and w not in _PROTECT and 0.75 <= len(w) / len(tl) <= 1.33:
                    r = difflib.SequenceMatcher(None, w, tl).ratio()
                    sk = difflib.SequenceMatcher(None, _sk(w), _sk(tl)).ratio() if len(tl) >= 6 else 0.0
                    if r >= 0.88 or (sk >= 0.8 and r >= 0.6 and w[0] == tl[0]):
                        tail = re.search(r"[^\w']+$", win[-1])
                        toks[i:i + n] = [term + (tail.group(0) if tail else "")]
                i += 1
        return " ".join(toks)