import difflib
import re
from polaris.core.text import fold

# Whisper'ın uyandırma kelimesi yerine sık yazdığı şeyler. Kendi duyduklarını buraya ekleyebilirsin.
ALIASES = {
    "polaris": ("polos", "polis", "pollaris", "polarus", "polaros", "pullers", "polar is", "paul louris",
                "pol louris", "paul harris", "poll harris", "pola ris", "bolaris", "polarize", "polarise"),
    "jarvis": ("jervis", "jarvus", "javis", "jarves", "jaris", "javas", "jovis", "joves", "joey", "joes", "jaws",
               "charles", "jarvas", "garvis", "gervis", "jarvice", "jarvi", "jarvez", "javes", "jars", "jarvish", "jarviss"),
}
# Ses benzerliği kalıpları (ör. Jarvis: j + v + s)
PATTERNS = {
    "jarvis": re.compile(r"^j[a-z]{0,3}v[a-z]{0,2}s$"),
}

def _skeleton(w):
    """Sesli harfleri atar ve tekrarları birleştirir: polaris/pullers/pollaris -> plrs"""
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[aeiouy]", "", w))

def _match(norm, i, ww, wsk, aliases, threshold):
    """norm[i:] başında uyandırma kelimesi var mı? Kullanılan kelime sayısını döndürür (0 = yok)."""
    w = norm[i]
    if not w:
        return 0
    two = f"{w} {norm[i + 1]}" if i + 1 < len(norm) else None
    if two and two in aliases:
        return 2
    if w in aliases:
        return 1
    pat = PATTERNS.get(ww)
    if pat and pat.match(w):
        return 1
    if difflib.SequenceMatcher(None, w, ww).ratio() >= threshold:
        return 1
    if len(w) >= 5 and w[0] == ww[0] and _skeleton(w) == wsk:
        return 1
    return 0

_LEAD = {"hey", "hi", "ok", "okay", "uh", "um", "well", "now", "so", "he", "hay", "hej", "a", "oh", "yo", "and"}

def extract(text: str, wake_word: str, threshold: float = 0.78):
    """Cümlenin ilk 3 kelimesinde uyandırma kelimesine benzer bir şey var mı?
    Dönüş: (bulundu_mu, kelimeden_sonraki_komut). "Hey Jarvis", "Jarvis Jarvis ..." gibi durumları da atar."""
    tokens = text.split()
    norm = [re.sub(r"[^a-z0-9]", "", fold(t)) for t in tokens]
    ww = fold(wake_word).strip()
    wsk = _skeleton(ww)
    aliases = {fold(a).strip() for a in ALIASES.get(ww, ())}

    for i in range(min(3, len(tokens))):
        used = _match(norm, i, ww, wsk, aliases, threshold)
        if not used:
            continue
        j = i + used
        if used == 1 and j < len(tokens) and norm[j] in ("is", "iz"):     # "Polar is" gibi bölünmeler
            j += 1
        while j < len(tokens):                                           # art arda tekrarlanan uyandırma kelimeleri
            u = _match(norm, j, ww, wsk, aliases, threshold)
            if not u:
                break
            j += u
        rest = " ".join(tokens[j:]).strip(" ,.!?;:")
        pre = [x for x in norm[:i] if x]
        if not rest and pre and not all(x in _LEAD for x in pre):      # "Mute yourself, Jarvis"
            rest = " ".join(tokens[:i]).strip(" ,.!?;:")
        return True, rest
    n = len(tokens)                                                      # "Mute yourself, Jarvis"
    if n >= 2 and _match(norm, n - 1, ww, wsk, aliases, threshold) == 1 and tokens[n - 2].endswith(","):
        return True, " ".join(tokens[:n - 1]).strip(" ,.!?;:")
    return False, text