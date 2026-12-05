"""Fixes short commands that speech recognition mishears, before the brain sees them.
'Pouse' -> 'pause', 'Unpouse' / 'Onpouse' -> 'unpause', 'What is playing?' -> "what's playing"."""
import re
from polaris.core import learn
from polaris.core.text import fold, sounds_like

_CANON = ["pause", "unpause", "resume", "play", "stop", "next", "next song", "next video", "skip",
          "previous", "previous song", "previous video", "mute", "unmute", "volume up", "volume down",
          "louder", "quieter", "what's playing", "battery", "system status", "zoom in", "zoom out",
          "lock the computer", "screenshot", "what time is it", "close the viewer", "open viewer", "open edge", "go back", "new tab", "next tab", "previous tab", "scroll down", "scroll up", "refresh the page"]
_REWRITE = [
    # "scan my face" misheard: "let's get in my face", "skin my face", "scam my face"
    (re.compile(r"^\s*(?:(?:jarvis\s+)?(?:let\s*s|lets|can|go)\s+)?(?:scan|skin|scam|scar|get\s+in|can|sken)\s+(?:in\s+)?my\s+face\s*$"), "scan my face"),
    # Whisper often hears "route" as role / road / root / rout / wrote
    (re.compile(r"^(.*?\b(?:make|give|get|show|find|draw|plan)\s+(?:me\s+)?(?:a\s+|the\s+)?)(?:role|road|root|rout|wrote|roads|roles)(\s+(?:to|for)\b.*)$"), "\\1route\\2"),
    (re.compile(r"^\s*(explain|summari[sz]e|fix|translate)\s+(?:this|the|my)\s+(?:claude|cloud|clod|clode|cod|god|card)\s*$"), None),
    (re.compile(r"^\s*(?:go|get|come|be)\s+(?:back\s+)?online\s*$"), "privacy mode off"),
    (re.compile(r"^\s*go\s+(?:offline|private)\s*$"), "privacy mode on"),
    (re.compile(r"^\s*what\s*(?:s|is)\s+(?:this\s+|the\s+)?(?:playing|play|song|track|music)\s*$"), "what's playing"),
    (re.compile(r"^\s*what\s+(?:song|track)\s+is\s+(?:this|playing|that)\s*$"), "what's playing"),
    (re.compile(r"^\s*(?:on|un|an)\s*(?:pause|pose|pouse|paws|paz|pas|pa)\s*$"), "unpause"),
    (re.compile(r"^\s*(?:pose|pouse|paws|paz|pawz|pas)\s*$"), "pause"),
]

_KNOWN = None

def _known():
    global _KNOWN
    if _KNOWN is None:
        try:
            from polaris.core.vocab import Vocabulary
            _KNOWN = {fold(t) for t in Vocabulary().terms() if " " not in t}
        except Exception:
            _KNOWN = set()
    return _KNOWN

def normalize(text):
    """Returns the corrected command, or the original text when nothing short and close enough matches."""
    f = " ".join(fold(text).split())
    if not f:
        return text
    learned = learn.phrase(f)
    if learned:
        return learned
    for rx, out in _REWRITE:
        m = rx.match(f)
        if m:
            if out is None:
                return f"{m.group(1)} this code"
            return m.expand(out) if "\\" in out else out
    words = f.split()
    if len(words) > 3 or any(ch.isdigit() for ch in f):
        return text
    if len(words) == 1 and words[0] in _known():               # a real word you use ("Claude"), not a misheard command
        return text
    best, bs = None, 0.0
    for c in _CANON:
        if abs(len(c.split()) - len(words)) > 1:
            continue
        sc = sounds_like(f, c)
        if sc > bs:
            best, bs = c, sc
    return best if best and bs >= (0.86 if len(words) == 1 else 0.8) and fold(best) != f else text
