import unicodedata
from functools import lru_cache

_PUNCT = {"'": " ", "’": " ", "‘": " ", '"': " ", "“": " ", "”": " ",
          ".": " ", ",": " ", "!": " ", "?": " ", ";": " ", ":": " "}
# Letters that have no Unicode decomposition to a Latin base letter
_SPECIAL = {"ı": "i", "İ": "i", "ł": "l", "Ł": "l", "ø": "o", "Ø": "o", "đ": "d", "Đ": "d", "ð": "d", "Ð": "d",
            "ß": "s", "ẞ": "s", "æ": "a", "Æ": "a", "œ": "o", "Œ": "o", "þ": "t", "Þ": "t", "ħ": "h", "Ħ": "h",
            "ŀ": "l", "Ŀ": "l", "ŋ": "n", "Ŋ": "n", "ſ": "s"}

@lru_cache(maxsize=4096)
def _base(ch):
    """One character -> one lowercase character, accents removed for Latin letters (ş->s, ė->e, ž->z, á->a)."""
    if ch in _SPECIAL:
        return _SPECIAL[ch]
    if ch in _PUNCT:
        return _PUNCT[ch]
    if ch.isascii():
        return ch.lower()
    d = unicodedata.normalize("NFKD", ch)
    if d and d[0].isascii() and d[0].isalpha():
        return d[0].lower()
    low = ch.lower()
    return low if len(low) == 1 else ch          # non-Latin scripts stay as they are (lowercased)

def fold(s: str) -> str:
    """Accent-insensitive, lowercase, punctuation -> space. Works for any Latin-script language
    (Turkish, Lithuanian, Spanish, Polish, German...). Length is preserved: an index in the folded
    text points at the same place in the original text."""
    return "".join(_base(c) for c in s)

_PHON = (("sh", "s"), ("ch", "c"), ("ph", "f"), ("ck", "k"), ("kh", "h"), ("gh", "g"),
         ("w", "v"), ("q", "k"), ("x", "ks"), ("y", "i"), ("c", "k"), ("z", "s"), ("ou", "a"), ("au", "a"),
         ("ee", "i"), ("oo", "u"))

def phonetic(s: str) -> str:
    """How a word sounds, roughly, in any Latin script: 'Pouse' ~ 'pause', 'Beshiktash' ~ 'Beşiktaş'."""
    import re
    s = re.sub(r"[^a-z ]", "", fold(s or ""))
    for a, b in _PHON:
        s = s.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", s.replace(" ", ""))

def sounds_like(a: str, b: str) -> float:
    import difflib
    pa, pb = phonetic(a), phonetic(b)
    if not pa or not pb:
        return 0.0
    return difflib.SequenceMatcher(None, pa, pb).ratio()
