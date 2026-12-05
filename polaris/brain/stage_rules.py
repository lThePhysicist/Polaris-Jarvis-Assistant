import difflib
import re
from polaris.brain.base import Action, Plan
from polaris.brain.rules import _clean, _g

_STAGE = r"(?:stage|full\s*screen(?:\s+mode)?|dashboard|hologram|display|big\s+screen)"
_SHOW = re.compile(r"^\s*(?:open|show|start|launch|enter|go\s+to|switch\s+to|turn\s+on)\s+(?:the\s+)?" + _STAGE + r"\s*$")
_HIDE = re.compile(r"^\s*(?:(?:hide|close|exit|leave|stop|turn\s+off|minimi[sz]e)\s+(?:the\s+)?" + _STAGE +
                   r"|back\s+to\s+(?:the\s+)?desktop|dismiss(?:\s+(?:the\s+)?stage)?)\s*$")
_HIDE_WORDS = {"hide", "close", "exit", "leave", "off", "minimize", "minimise", "dismiss"}
_QUESTION_WORDS = {"what", "who", "how", "why", "when", "where", "which"}
_NEWS_TAIL = re.compile(r"\s+(?:from\s+|for\s+)?(?:today|right\s+now|this\s+week|please|the\s+day|the\s+last\s+24\s+hours)\s*$")
_NEWS = re.compile(
    r"^\s*(?:(?:what\s+(?:is|s|are)|show|get|find|read|give|tell|display|bring|insert|pull|fetch|"
    r"search(?:\s+for)?|look\s+up|any)(?:\s+me)?\s+)?"
    r"(?:the\s+|some\s+|any\s+|today\s+s\s+)?(?:latest\s+|top\s+|recent\s+|breaking\s+|important\s+|most\s+important\s+|big\s+|major\s+)?(?:tech\s+|technology\s+)?news"
    r"(?:\s+(?:about|on|from|in|for|regarding|of))?\s*(?P<q>.*?)\s*$")
_TOPIC_NEWS = re.compile(
    r"^\s*(?:(?:find|show|get|give|read|search(?:\s+for)?|bring|pull\s+up|look\s+up|fetch)(?:\s+me)?\s+)?"
    r"(?:the\s+|some\s+|any\s+|all\s+(?:the\s+)?)?(?:today\s+s\s+|latest\s+|recent\s+|new\s+|todays\s+)?"
    r"(?P<q>[a-z][a-z' -]{2,40}?)\s+(?:news|stories|headlines|reports)"
    r"(?P<near>\s+(?:near\s+me|nearby|around\s+(?:me|here)|in\s+my\s+(?:area|city)))?"
    r"(?:\s+(?:today|for\s+today|from\s+today|right\s+now))?\s*$")
_BROWSER = re.compile(r"^\s*open\s+(?:it|this|that|the\s+(?:page|article|story))\s+in\s+(?:the\s+)?(?:browser|edge|chrome)\s*$")
_IMAGES = re.compile(r"^\s*(?:show|get|find|display|bring|give)(?:\s+me)?\s+(?:some\s+|a\s+few\s+)?"
                     r"(?:pictures|photos|images|pics)\s+(?:of|about)\s+(?P<q>.+?)\s*$")
_LOOKS = re.compile(r"^\s*what\s+(?:does|do|did)\s+(?:an?\s+|the\s+)?(?P<q>.+?)\s+look\s+like\s*$")
# "Open Claude" sık "open cloud" diye duyuluyor. İstemezsen bu satırı ve aşağıdaki kullanımını sil.
_CLAUDE = re.compile(r"^\s*(?:open|launch|start|run)\s+(?:the\s+)?(?:cloud|clawed|claud|clode|clod)(?:\s+app)?\s*$")

def _stage_fuzzy(f):
    """'shoulder stage' (= 'show the stage') gibi yanlış duyulan sahne komutlarını yakalar.
    True = göster, False = gizle, None = sahne komutu değil."""
    toks = f.split()
    if not 1 <= len(toks) <= 4 or toks[0] in _QUESTION_WORDS:
        return None
    if not any(difflib.SequenceMatcher(None, t, "stage").ratio() >= 0.85 for t in toks):
        return None
    return not any(t in _HIDE_WORDS for t in toks)

class StageRules:
    """Tam ekran sahne komutları (haber, resim, sahneyi aç/kapat). Eşleşmezse asıl kurallara devreder."""
    def __init__(self, inner):
        self.inner = inner

    def understand(self, text, addressed=True):
        raw, f, _ = _clean(text.strip())
        if _SHOW.match(f):
            return Plan(actions=[Action("ui.stage", {"visible": "true"})])
        if _HIDE.match(f):
            return Plan(actions=[Action("ui.stage", {"visible": "false"})])
        fz = _stage_fuzzy(f)
        if fz is not None:
            return Plan(actions=[Action("ui.stage", {"visible": "true" if fz else "false"})])

        if _CLAUDE.match(f):
            return Plan(actions=[Action("apps.open", {"name": "Claude"})])

        m = _IMAGES.match(f) or _LOOKS.match(f)
        if m:
            return Plan(actions=[Action("images.show", {"topic": _g(raw, m, "q")})])

        m = _NEWS_TAIL.search(f)
        if m:
            raw, f = raw[:m.start()], f[:m.start()]
        m = _NEWS.match(f)
        if m:
            topic = re.sub(r"^(?:the\s+)?(?:latest|top|recent|breaking)\s+", "", _g(raw, m, "q"), flags=re.I)
            return Plan(actions=[Action("news.show", {"topic": topic})])
        m = _TOPIC_NEWS.match(f)                          # "find today's car theft news", "murder news near me"
        if m and not re.match(r"^(?:the|some|any|my|your|this|that|good|bad|fake)$", m.group("q")):
            args = {"topic": _g(raw, m, "q")}
            if m.group("near"):
                args["local"] = True
            return Plan(actions=[Action("news.show", args)])
        if _BROWSER.match(f):
            return Plan(actions=[Action("ui.view", {"action": "browser"})])

        return self.inner.understand(text, addressed)