import re
import time
from polaris.brain.base import Action, Plan
from polaris.brain.rules import _clean, _g, _math, _words_to_numbers
from polaris.core.text import fold

_CLAUDE = r"(?:claude|cloud|clawed|claud|clod|clode)"
_ENGINE = re.compile(r"\b(?:google|bing|browser|chrome|edge|youtube)\b", re.I)
_NO_RESEARCH = re.compile(r"\b(?:youtube|google|browser|images?|pictures?|photos?|news|weather|file|folder|document|"
                          r"app|application|write|save|email|essay|report|type|screenshot|timer|note|notes|map|maps|"
                          r"camera|cameras|webcam|webcams|zoom|scroll|click)\b")
_R_VERB = re.compile(
    r"^\s*(?:(?:search|research|investigate|learn|find\s+out|look\s+up|look\s+into|find)(?:\s+(?:for|about|up|into|out|on))*"
    r"|tell\s+me\s+(?:more\s+)?about|give\s+me\s+(?:an?\s+)?(?:overview|summary|rundown)\s+(?:of|on)"
    r"|(?:read|show|give|get|find)(?:\s+(?:me|you))?\s+(?:some\s+|the\s+)?(?:information|info|facts|details|articles?)\s+(?:about|on|regarding))"
    r"\s+(?P<q>.+?)\s*$")
_R_EXPLAIN = re.compile(r"^\s*(?:explain|describe|define|what\s+(?:is|are|was|were)|who\s+(?:is|are|was|were))\s+(?P<q>.+?)\s*$")
_BAD_Q = re.compile(r"^(?:what|how|why|when|where|which|the|a|an|my|your|this|that|it|me|you|us|them|there|going|"
                    r"wrong|something|anything|some)\b")
_ORD = r"(?:first|second|third|fourth|fifth|last|1st|2nd|3rd|4th|5th)"
_PRON = {"it", "that", "this", "them", "there"}
_STREETISH = re.compile(r"\b(?:street|st|avenue|ave|road|rd|boulevard|blvd|square|bridge|tower|mosque|palace|stadium|"
                        r"airport|station|park|harbor|harbour|port|plaza|alley|lane|caddesi|cadde|sokak|bulvari|meydani)\b")
_HIDE_W = {"hide", "close", "exit", "leave", "off", "minimize", "minimise", "dismiss"}
_DIRS = {"north": "north", "up": "north", "south": "south", "down": "south",
         "east": "east", "right": "east", "west": "west", "left": "west"}
_ASPECT_RE = re.compile(
    r"^\s*(?:(?:what\s+(?:is|are|was)|(?:tell|give|show|read)\s+(?:me|you))\s+)?(?:some\s+|more\s+)?"
    r"(?:information|info|details|facts)?\s*(?:about\s+)?(?:the\s+)?"
    r"(?P<a>history|economy|population|culture|geography|climate|food|cuisine|government|politics|language|religion|"
    r"sports|tourism|attractions|landmarks|famous\s+people)\s+of\s+(?P<q>.+?)\s*$")

# Follow-ups (when there is a current topic): more detail, example, how it works, why, simpler, history
_FACETS = [
    (r"^(?:tell\s+me\s+more|more|go\s+deeper|read\s+more|explain\s+(?:it\s+)?more|(?:in|with)\s+more\s+detail|elaborate|"
     r"explain\s+(?:it\s+)?in\s+detail|give\s+me\s+(?:more\s+)?details?|explain\s+(?:it\s+)?(?:further|deeper))"
     r"(?:\s+about\s+(?:it|that|this))?$", "more"),
    (r"^(?:(?:give|show)\s+me\s+(?:an?\s+)?examples?|(?:some\s+)?examples?|for\s+example|example\s+please|"
     r"give\s+(?:an?\s+)?examples?)(?:\s+(?:of|for)\s+(?:it|that|this))?$", "examples"),
    (r"^(?:how\s+does\s+(?:it|that|this)\s+work|how\s+do\s+(?:they|these)\s+work|how\s+it\s+works|"
     r"explain\s+how\s+(?:it|that|this)\s+works)$", "how"),
    (r"^(?:why|why\s+is\s+that|why\s+is\s+it\s+(?:so|like\s+that)|why\s+does\s+that\s+happen)$", "why"),
    (r"^(?:what\s+(?:is|s)\s+(?:this|that|it)|what\s+does\s+(?:that|this|it)\s+mean|explain\s+(?:this|that|it)|"
     r"what\s+are\s+(?:these|those|they)|(?:explain|describe)\s+(?:it|that|this)\s+(?:simply|in\s+simple\s+terms)|"
     r"eli5|like\s+i\s+m\s+five)$", "simple"),
    (r"^(?:what\s+(?:is|s|was)\s+(?:its|their)\s+history|(?:its|their)\s+history|tell\s+me\s+(?:its|the)\s+history|"
     r"history\s+of\s+(?:it|that|this))$", "history"),
]

def _sec(n, unit):
    n = float(n)
    return n * (3600 if unit.startswith(("hour", "hr")) else 60 if unit.startswith("min") else 1)

class SmartRules:
    """En dıştaki akıllı kural katmanı: bağlam ("that/it"), devam soruları, harita (zoom/kaydırma), YouTube, kameralar,
    düzeltme, anında araştırma, Claude'a yazma, zamanlayıcı, not, brifing, ekran okuma, pencere ve kart gezinme.
    Eşleşmezse StageRules/RuleBrain'e (sonra LLM'e) devreder."""
    def __init__(self, inner, ctx):
        self.inner, self.ctx = inner, ctx

    def understand(self, text, addressed=True):
        ctx = self.ctx
        expect, ctx.expect = ctx.expect, None
        if expect == "claude" and addressed and text.strip():
            plan = Plan(actions=[Action("claude.ask", {"message": text.strip()})])
        elif expect == "youtube" and addressed and text.strip():
            plan = Plan(actions=[Action("web.youtube_play", {"query": text.strip(" ,.!?")})])
        else:
            plan = self._facet(text)
            if plan is None:
                t = self._resolve(text.strip())
                plan = self._special(t)
                if plan is None:
                    plan = self._upgrade(self.inner.understand(t, addressed), t)
        self._remember(plan)
        return plan

    # ---------- context ----------
    def _facet(self, text):
        if not self.ctx.topic:
            return None
        _, f, _ = _clean(text.strip())
        f = re.sub(r"\s+", " ", f).strip()
        for pat, facet in _FACETS:
            if re.match(pat, f):
                return Plan(actions=[Action("research.deeper", {"topic": self.ctx.topic, "facet": facet})])
        return None

    def _resolve(self, text):
        topic = self.ctx.topic
        if not topic:
            return text
        out = re.sub(r"\b(about|on|of|for|regarding|into|in|at|near|around|from)\s+(?:that|it|this)\b",
                     lambda m: f"{m.group(1)} {topic}", text, flags=re.I)
        out = re.sub(r"\b(search|play|watch|find|look\s+up|show|display|locate)(\s+(?:for\s+)?)(?:that|it|this)(\s+(?:on|in)\b)",
                     lambda m: f"{m.group(1)}{m.group(2)}{topic}{m.group(3)}", out, flags=re.I)
        out = re.sub(r"\b(search|research|show|read|explain|describe|find|look\s+up|where\s+is|where\s+are)(\s+(?:me\s+)?)(?:that|it|this)\s*$",
                     lambda m: f"{m.group(1)}{m.group(2)}{topic}", out, flags=re.I)
        return out

    def _remember(self, plan):
        if not plan:
            return
        for a in plan.actions:
            if a.skill in ("research.quick", "research.deeper", "news.show", "images.show", "map.show", "cams.show",
                           "web.google_search", "web.youtube_search", "web.youtube_play", "write.document"):
                t = a.args.get("topic") or a.args.get("query") or a.args.get("place")
                if t and str(t).lower() != "world" and a.skill not in ("web.youtube_search", "web.youtube_play"):
                    self.ctx.topic = str(t)
            if a.skill in ("web.youtube_search", "web.youtube_play"):
                self.ctx.yt_query = a.args.get("query")
            if a.skill not in ("ui.card", "ui.stage", "ui.open_item", "media.key", "claude.ask",
                               "map.zoom", "map.pan", "pointer.scroll"):
                self.ctx.last_action = a

    def _upgrade(self, plan, text):
        """'search X' (motor belirtilmemiş) artık tarayıcı açmaz: anında araştırma yapar."""
        if plan and len(plan.actions) == 1 and plan.actions[0].skill == "web.google_search" \
                and not _ENGINE.search(text):
            return Plan(actions=[Action("research.quick", {"topic": plan.actions[0].args.get("query", "")})])
        return plan

    def _map(self, q, zoom=None, local=False):
        q = (q or "").strip()
        if not q or fold(q).strip() in _PRON:
            q = self.ctx.topic or ""
        if not q:
            return Plan(say="Which place should I show?")
        if zoom is None:
            zoom = "street" if _STREETISH.search(fold(q)) else ""
        return Plan(actions=[Action("map.show", {"place": q, "zoom": zoom, "local": local})])

    @staticmethod
    def _viewer(f, raw):
        V = lambda cmd, arg=None: Plan(actions=[Action("viewer.cmd", {"cmd": cmd, "arg": arg})])
        M = r"(?:\s+(?:the\s+|this\s+)?(?:model|object|thing|assembly|it|hologram))?"
        if re.search(r"\b(?:analy[sz]e|inspect|describe|examine|explain)\s+(?:the\s+|this\s+|that\s+)?(?:model|part|object|design|assembly|hologram)\b"
                     r"|\bwhat\s+(?:are|is)\s+(?:the\s+)?(?:dimensions|size|measurements)\b|\bhow\s+(?:big|long|wide|thick)\s+is\s+(?:it|the\s+(?:model|part)|this)\b"
                     r"|\bwhat\s+(?:is|does)\s+this\s+(?:model|part|object)\b|\bwhat\s+parts\b", f):
            return Plan(actions=[Action("viewer.inspect", {"question": raw})])
        if re.search(r"\bwhat\s+(?:do\s+you\s+see|did\s+i\s+(?:draw|mark|circle))\b|\blook\s+at\s+(?:the\s+|this\s+|my\s+)?(?:model|screen|viewer|drawing)\b"
                     r"|\bwhat\s+(?:is|s)\s+(?:marked|circled|highlighted|the\s+thing\s+i\s+(?:drew|marked))\b", f):
            return Plan(actions=[Action("viewer.look", {"question": raw})])
        if re.search(r"^\s*(?:show|lay\s+out|display|exhibit|spread\s+out)\s+(?:me\s+)?(?:all\s+)?(?:the\s+)?parts\b|^\s*exhibit(?:\s+mode)?\s*$", f):
            return V("exhibit", True)
        m = re.match(r"^\s*(?:load|open|show)\s+(?:the\s+)?(?P<n>.+?)\s+model\s*$", f)
        if m and m.group("n") not in ("next", "previous", "prev", "last", "3d", "this", "the"):
            return V("load", _g(raw, m, "n"))
        if re.search(r"\b(?:section|cross\s*section|cut\s*away)\s+(?:view\s+)?(?:off|close)\b|\b(?:turn\s+off|close|exit)\s+(?:the\s+)?(?:section|cross\s*section|cut)\b", f):
            return V("section", "off")
        m = re.search(r"\b(?:section|cross\s*section|cut\s*away|cut\s+(?:it|the\s+model)(?:\s+open)?)(?:\s+view)?(?:\s+(?:along|on)\s+(?:the\s+)?(?P<ax>x|y|z))?\b", f)
        if m and not re.search(r"\bmove\b", f):
            return V("section", m.group("ax") or "x")
        m = re.search(r"\bmove\s+the\s+(?:cut|section)\s+(?P<d>forward|back|backward|in|out|deeper)\b", f)
        if m:
            return V("section", 0.1 if m.group("d") in ("forward", "in", "deeper") else -0.1)
        if re.search(r"^\s*(?:clear|erase|delete)\s+(?:the\s+|my\s+)?(?:drawing|drawings|lines|sketch)\s*$", f):
            return V("clear_drawing")
        m = re.search(r"\b(?P<v>start|stop|turn\s+on|turn\s+off|enter|exit)?\s*(?:drawing|draw)\s*mode\b|^\s*let\s+me\s+draw\b|^\s*(?P<s>stop)\s+drawing\b", f)
        if m:
            off = (m.group("v") or m.group("s") or "") in ("stop", "turn off", "exit")
            return V("draw", not off)
        m = re.search(r"\b(?P<v>stop|turn\s+off|exit)?\s*(?:measure|measuring|measurement)\s*(?:mode|tool|the\s+distance|distance)\b|^\s*measure\s+(?:between|from)\b", f)
        if m:
            return V("measure", not m.group("v"))
        if re.search(r"^\s*(?:take\s+a\s+)?snapshot(?:\s+of\s+the\s+(?:model|viewer))?\s*$|\bscreenshot\s+of\s+the\s+(?:model|viewer)\b", f):
            return V("snapshot")
        if re.search(r"^\s*(?:explode|blow\s+up|take\s+apart|disassemble)" + M + r"\s*$", f):
            return V("explode")
        if re.search(r"^\s*(?:collapse|assemble|reassemble|put\s+(?:it\s+)?(?:back\s+)?together|implode)" + M + r"(?:\s+back)?\s*$", f):
            return V("collapse")
        m = re.search(r"^\s*(?:show|go\s+to|load|open)?\s*(?:the\s+)?(?P<d>next|previous|prev|last)\s+model\s*$", f)
        if m:
            return V("next_model" if m.group("d") == "next" else "prev_model")
        m = re.search(r"^\s*(?:select|pick|highlight|show)?\s*(?:the\s+)?(?P<d>next|previous|prev)\s+part\s*$", f)
        if m:
            return V("select", "next" if m.group("d") == "next" else "prev")
        if re.search(r"^\s*(?:deselect|clear\s+(?:the\s+)?selection|unselect)", f):
            return V("select", "none")
        m = re.match(r"^\s*(?:select|pick|highlight)\s+(?:the\s+)?(?P<n>.+?)(?:\s+part)?\s*$", f)
        if m and not re.search(r"\b(?:all|text|everything)\b", m.group("n")):
            return V("select", _g(raw, m, "n"))
        m = re.search(r"\b(?P<v>show|turn\s+on|enable|hide|turn\s+off|disable)\s+(?:the\s+)?(?:ruler|measurements?|dimensions)\b", f)
        if m:
            return V("ruler", m.group("v").split()[0] in ("show", "turn", "enable") and "off" not in m.group("v"))
        m = re.search(r"\b(?:this|the|it)\s*(?:model|object|part|thing)?\s+(?:is|s)\s+(?P<n>\d+(?:\.\d+)?)\s*"
                      r"(?P<u>millimeters?|mm|centimeters?|cm|meters?|m|inches?|in)\b(?:\s+(?:long|wide|big|tall))?\s*$"
                      r"|\breal\s+size\s+is\s+(?P<n2>\d+(?:\.\d+)?)\s*(?P<u2>millimeters?|mm|centimeters?|cm|meters?|m|inches?)\b", f)
        if m:
            n = float(m.group("n") or m.group("n2"))
            u = m.group("u") or m.group("u2")
            mm = n * (10 if u.startswith("c") else 1000 if u in ("m", "meter", "meters") else 25.4 if u.startswith("in") else 1)
            return V("set_size", mm)
        if re.search(r"\bwire\s*frame\b", f):
            return V("wireframe")
        m = re.search(r"^\s*(?:rotate|turn|spin)\s+(?:the\s+model|it|the\s+object)(?:\s+by)?(?:\s+(?P<deg>\d+)\s*degrees?)?(?:\s+(?:to\s+the\s+)?(?P<dir>left|right|up|down|over))?\s*$", f)
        if m:
            deg = float(m.group("deg") or 45)
            d = m.group("dir") or "right"
            vec = {"left": [0, -deg, 0], "right": [0, deg, 0], "up": [-deg, 0, 0], "down": [deg, 0, 0], "over": [180, 0, 0]}[d]
            return V("rotate", vec)
        m = re.search(r"^\s*make\s+(?:it|the\s+model)\s+(?P<s>bigger|larger|smaller)\s*$", f)
        if m:
            return V("scale", 0.75 if m.group("s") == "smaller" else 1.33)
        if re.search(r"\b(?:wrist|wear)\s+mode\b|\bput\s+it\s+on\s+my\s+(?:wrist|hand|arm)\b|\bwear\s+it\b", f):
            return V("wear")
        if re.search(r"^\s*reset\s+(?:the\s+)?(?:model|view|viewer)\s*$", f):
            return V("reset")
        if re.search(r"^\s*(?:switch\s+to\s+|go\s+to\s+)?(?:inspect|inspection|hologram|holo)\s+mode\s*$", f):
            return V("mode", "inspect" if "insp" in f else "holo")
        return None

    # ---------- special patterns ----------
    def _special(self, text):
        ctx = self.ctx
        raw, f, _ = _clean(text)

        m = re.match(r"^\s*(?:i\s+said|i\s+meant|i\s+mean|i\s+was\s+saying)\s+(?P<q>.+?)\s*$", f)
        if m and ctx.last_action:                                     # correction: redo the last command with the new topic
            a, q = ctx.last_action, _g(raw, m, "q")
            key = next((k for k in ("topic", "place", "query") if k in a.args), None)
            if key:
                return Plan(actions=[Action(a.skill, {**a.args, key: q})])

        m = re.match(rf"^\s*(?:ask|tell|message|(?:write|send)(?:\s+(?:something|a\s+message|a\s+question|a\s+note))?\s+to)"
                     rf"\s+(?:the\s+)?{_CLAUDE}\b[\s,:]*(?:(?P<w>to|about|that)\s+)?(?P<m>.*?)\s*$", f)
        if m:
            msg = _g(raw, m, "m")
            if not msg:
                ctx.expect = "claude"
                return Plan(say="What should I say to Claude?")
            if (m.group("w") or "").lower() == "about":
                msg = "Tell me about " + msg
            return Plan(actions=[Action("claude.ask", {"message": msg})])

        g = _words_to_numbers(f)
        unit = r"(sec\w*|min\w*|hour\w*|hr\w*)"
        m = re.search(rf"(?:timer|alarm)\s+(?:for\s+)?(\d+(?:\.\d+)?)\s*{unit}", g) or \
            re.search(rf"(\d+(?:\.\d+)?)\s*{unit}\s+(?:timer|alarm)", g)
        if m:
            return Plan(actions=[Action("timer.set", {"seconds": str(_sec(m.group(1), m.group(2))), "label": ""})])
        m = re.search(rf"remind\s+me\s+in\s+(\d+(?:\.\d+)?)\s*{unit}\s+(?:to\s+)?(.+)$", g)
        if m:
            return Plan(actions=[Action("timer.set", {"seconds": str(_sec(m.group(1), m.group(2))), "label": m.group(3).strip()})])
        m = re.search(rf"remind\s+me\s+to\s+(.+?)\s+in\s+(\d+(?:\.\d+)?)\s*{unit}\s*$", g)
        if m:
            return Plan(actions=[Action("timer.set", {"seconds": str(_sec(m.group(2), m.group(3))), "label": m.group(1).strip()})])

        m = re.match(r"^\s*(?:(?:take|make|add|write(?:\s+down)?)\s+(?:a\s+)?note|remember)(?:\s+(?:that|to|saying))?[\s:,]+(?P<t>.+?)\s*$", f)
        if m:
            return Plan(actions=[Action("notes.add", {"text": _g(raw, m, "t")})])
        if re.match(r"^\s*(?:read|show|what\s+are|list)\s+(?:me\s+)?(?:my\s+)?(?:last\s+)?notes\s*$", f):
            return Plan(actions=[Action("notes.read")])

        if re.match(r"^\s*(?:good\s+morning|morning\s+routine|start\s+my\s+day)(?:\s+jarvis)?\s*$", f):
            return Plan(actions=[Action("routine.morning")])
        if re.match(r"^\s*(?:good\s+(?:afternoon|evening)|daily\s+briefing|brief\s+me|"
                    r"(?:give\s+me|what\s+s)\s+(?:the\s+|my\s+)?(?:briefing|brief|day)|what\s+s\s+new(?:\s+today)?)\s*$", f):
            return Plan(actions=[Action("brief.show")])

        # thinking: "think about X", "think it through", "think carefully about X", "think again"
        m = re.match(r"^\s*(?:can\s+you\s+|please\s+|let\s+s\s+|now\s+)?(?:think|reason)\s+(?:carefully\s+|deeply\s+|hard\s+)?"
                     r"(?:about|through|over|on)\s+(?P<q>.{4,})$|^\s*(?:think\s+(?:it\s+through|again|harder|more\s+carefully|step\s+by\s+step)"
                     r"|reconsider(?:\s+that)?|are\s+you\s+sure)\s*$", f)
        if m:
            return Plan(actions=[Action("reason.think", {"question": _g(raw, m, "q") if m.group("q") else ""})])
        # a correction right after describing a person/object: learn it and describe again
        if (ctx.last_card or {}).get("kind") == "focus":
            # on the raw text: the cleaner strips a leading "No," as filler
            m = re.match(r"^\s*(?:no|nope|wrong|that'?s\s+(?:wrong|not\s+right|incorrect)|incorrect|not\s+really|actually)\b[\s,.!]*(?P<t>.{4,}?)\W*$",
                         text.strip(), re.I)
            if m:
                return Plan(actions=[Action("vision.correct", {"text": m.group("t")})])
        # right after a screenshot: "open the folder" / "open that folder" = where the screenshot is (it opened a zip)
        recent = [a for a in getattr(ctx, "action_log", [])[-3:] if time.time() - a[0] < 300]
        if recent and recent[-1][1] == "desktop.screenshot" and re.match(
                r"^\s*(?:can\s+you\s+|please\s+|ok(?:ay)?\s+|now\s+)?(?:open|show(?:\s+me)?)\s+(?:the|that|this|its)\s+(?:folder|location|place|file)\s*$", f):
            return Plan(actions=[Action("desktop.screenshot_where", {"open": "true"})])
        # photo / scene analysis (objects, people by appearance only, visible text) and "research number 3"
        PIC = r"(?:photo|picture|image|pic|photograph|screenshot|window)"
        m = re.match(r"^\s*(?:(?:analy[sz]e|scan|examine|inspect|check)\s+(?:this\s+|the\s+|my\s+|that\s+)?(?P<w>" + PIC + r"|screen)"
                     r"|what(?:\s+s|\s+is|\s+are)?\s+(?:in|inside)\s+(?:this|the|that)\s+" + PIC +
                     r"|what\s+(?:objects|things|items)\s+(?:are\s+)?(?:in|on)\s+(?:this|the)\s+(?:" + PIC + r"|screen)"
                     r"|who(?:\s+s|\s+is|\s+are)?\s+(?:in|on)\s+(?:this|the|that)\s+" + PIC +
                     r"|(?P<f>find|show|mark|detect|count)\s+(?:the\s+|all\s+(?:the\s+)?)?(?:faces|people|persons|objects)"
                     r"(?:\s+(?:in|on)\s+(?:this|the)\s+(?:" + PIC + r"|screen))?"
                     r"|how\s+many\s+(?:people|persons|faces|cars|objects)\s+(?:are\s+)?(?:there\s+)?(?:in|on)\s+(?:this|the)\s+(?:"
                     + PIC + r"|screen))\s*$", f)
        if m:
            args = {"source": "screen" if m.group("w") == "screen" else "window"}
            if m.group("f"):
                args["faces"] = "true"
            return Plan(actions=[Action("vision.analyze", args)])
        sc = getattr(ctx, "last_scene", None)
        if sc and time.time() - sc["t"] < 1800:
            N = r"(?P<n>\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|first|second|third|fourth|fifth|sixth|last)"
            m = re.match(r"^\s*(?:research|look\s+up|look\s+into|tell\s+me\s+(?:more\s+)?about|identify|investigate|"
                         r"search(?:\s+for)?|what\s+is|explain|describe)\s+(?:the\s+)?(?:(?:number|item|object|thing|person|face)\s+"
                         + N + r"|" + N.replace("?P<n>", "?P<m>") + r"\s+(?:one|item|object|thing|person|face))\s*$", f)
            if m:
                n = m.group("n") or m.group("m")
                lab = re.search(r"\b(person|face)\s+" + re.escape(n) + r"\s*$", f)
                return Plan(actions=[Action("vision.explore", {"index": f"{lab.group(1)} {n}" if lab else n})])
            # "zoom face one", "zoom in on car 3", bare "face 2" / "Stage 6" (misheard face 6) -> instant stage zoom;
            # "research face 2", "tell me about backpack wall" (misheard one) -> crop + describe/identify
            from polaris.skills.scene import parse_ref
            m = re.match(r"^\s*(?:(?:hey\s+)?jarvis\s+)?(?:(?P<z>zoom(?:\s+in)?(?:\s+(?:on|to|into))?|focus\s+on|enlarge|show\s+me|go\s+to|closer\s+(?:on|to))"
                         r"|(?P<r>research|look\s+up|look\s+into|tell\s+me\s+(?:more\s+)?about|identify|investigate|"
                         r"search(?:\s+for)?|what\s+is|who\s+is|explain|describe|analy[sz]e))?\s*(?P<ref>.+?)\s*$", f)
            tag = parse_ref(m.group("ref"), sc.get("items", [])) if m else None
            on_scene = (ctx.last_card or {}).get("kind") in ("scene", "focus")
            # a bare "Phase 6" / "person 2" / "bus 1" counts even when the stage is hidden or another card is on top:
            # the first word must really be a face word or a label of this analysis (not fuzzy guesses like "Potion")
            first = fold(m.group("ref")).split()[0] if m and m.group("ref").strip() else ""
            labels = {fold(i.get("label", "")).split()[0] for i in sc.get("items", []) if i.get("label")}
            direct = first in ("face", "faces", "phase", "fase", "faze", "person", "people") or first in labels
            if tag and (m.group("z") or m.group("r") or on_scene or direct):
                ctx.scene_focus = tag
                if tag.startswith(("person", "face")):
                    ctx.scene_person = tag
                if m.group("r"):
                    return Plan(actions=[Action("vision.explore", {"index": tag})])
                return Plan(actions=[Action("ui.view", {"action": "zoom", "name": tag})])
            # "analyze him", "how old is she", "what is he doing", "do you know his age", "describe this person"
            # the whole-photo sentence + landmarks now only on request (the automatic 1-minute pass froze everything)
            if re.match(r"^\s*(?:describe\s+(?:the\s+|this\s+)?(?:scene|photo|picture|image|place)|what\s+(?:is|s)\s+(?:happening|going\s+on)\s+(?:in\s+)?(?:the\s+|this\s+)?(?:photo|picture|image|scene)?"
                        r"|where\s+(?:is|was)\s+(?:this|it)(?:\s+(?:taken|photo|picture))?|what\s+(?:place|city|street)\s+is\s+(?:this|it)|tell\s+me\s+about\s+(?:the\s+|this\s+)?(?:scene|photo|picture))\s*$", f):
                return Plan(actions=[Action("vision.describe")])
            who = getattr(ctx, "scene_person", "") or ctx.scene_focus
            if who and re.match(
                    r"^\s*(?:(?:analy[sz]e|research|describe|look\s+at|tell\s+me\s+about|who\s+is)\s+(?:him|her|them|this\s+(?:person|one|guy|man|woman)|that\s+(?:person|one))"
                    r"|how\s+old\s+(?:is|are)\s+(?:he|she|they|this\s+person)|(?:do\s+you\s+know|what\s+is|what\s+s|guess)\s+(?:his|her|their)\s+age"
                    r"|what\s+(?:is|are)\s+(?:he|she|they)\s+(?:doing|wearing|holding|feeling)|how\s+(?:does|do)\s+(?:he|she|they)\s+(?:look|feel|seem))\b", f):
                return Plan(actions=[Action("vision.explore", {"index": who})])
            if on_scene and re.match(r"^\s*(?:zoom\s+out|reset\s+(?:the\s+)?zoom|show\s+(?:me\s+)?(?:all|everything|the\s+whole\s+(?:photo|picture|image)))\s*$", f):
                return Plan(actions=[Action("ui.view", {"action": "zoom", "name": ""})])
        if re.search(r"\bwhat\s+(?:s|is)\s+on\s+(?:my\s+|the\s+)?screen\b|\bdescribe\s+(?:my\s+|the\s+)?screen\b", f):
            return Plan(actions=[Action("screen.read", {"mode": "summary"})])
        if re.match(r"^\s*read\s+(?:my\s+|the\s+|this\s+)?(?:screen|page|answer|response|reply)(?:\s+to\s+me)?\s*$", f):
            return Plan(actions=[Action("screen.read", {"mode": "read"})])

        if re.match(r"^\s*(?:maximi[sz]e|full\s+size)(?:\s+(?:this\s+)?window)?\s*$", f):
            return Plan(actions=[Action("desktop.hotkey", {"keys": "win+up"})])
        m = re.match(r"^\s*snap(?:\s+(?:this\s+)?window)?\s+(left|right)\s*$", f)
        if m:
            return Plan(actions=[Action("desktop.hotkey", {"keys": f"win+{m.group(1)}"})])
        if re.match(r"^\s*minimi[sz]e(?:\s+(?:this\s+)?window)?\s*$", f):
            return Plan(actions=[Action("desktop.hotkey", {"keys": "win+down"})])

        # speaker verification ("learn my voice" must not become a web search)
        if re.search(r"\b(?:learn|remember|record|enroll|register)\s+(?:my\s+)?voice\b", f):
            return Plan(actions=[Action("voice.enroll")])

        # deep research: "deep research X", "research X in depth", "do a deep dive on X"
        m = re.match(r"^\s*(?:(?:do\s+(?:a\s+)?)?deep(?:\s+|ly\s+)research(?:\s+(?:on|about|into))?|"
                     r"(?:do\s+(?:a\s+)?)?deep\s+dive\s+(?:on|into|about)|research\s+(?:thoroughly|in\s+depth)(?:\s+(?:on|about))?)"
                     r"\s+(?P<q>.+?)\s*$", f) or re.match(r"^\s*research\s+(?P<q>.+?)\s+(?:in\s+depth|thoroughly|deeply)\s*$", f)
        if m:
            return Plan(actions=[Action("research.deep", {"query": m.group("q")})])
        # site finder: "find me the best site for X", "what's a good website to X", "where can I X online"
        if re.match(r"^\s*(?:find|show|give|tell|recommend|suggest|search\s+for)(?:\s+me)?\s+(?:the\s+|a\s+|some\s+)?"
                    r"(?:best|good|top|useful|great|free)\s+(?:\w+\s+){0,2}(?:sites?|websites?|tools?|apps?|services?|platforms?)\b", f) \
                or re.match(r"^\s*(?:what(?:\s+is|'s|s)?|which)\s+(?:the\s+|a\s+)?(?:best|good|top)\s+(?:\w+\s+){0,2}"
                            r"(?:sites?|websites?|tools?|apps?|services?)\b", f) \
                or re.match(r"^\s*where\s+can\s+i\s+.+\bonline\b", f):
            return Plan(actions=[Action("research.deep", {"query": f.strip(), "mode": "sites"})])

        # "can you learn how to do that?" -> learn the last request I couldn't do
        if re.match(r"^\s*(?:(?:can|could|will|would)\s+you\s+|please\s+|then\s+|ok(?:ay)?\s+|yes\s+)?"
                    r"(?:learn|teach\s+yourself)\s+(?:how\s+)?(?:to\s+)?(?:do\s+)?(?:that|this|it)(?:\s+one)?\s*(?:please)?\s*$", f):
            return Plan(actions=[Action("skills.learn_last")])
        # "news from Anatolian Agency", "investigate some news from Reuters"
        m = re.match(r"^\s*(?:(?:let\s+me\s+)?(?:just\s+)?(?:show|give|get|read|tell|find|investigate|check|see)\s+)?(?:me\s+)?"
                     r"(?:some\s+|the\s+)?(?:latest\s+)?news\s+(?:from|by|of|on)\s+(?P<q>.+?)\s*$", f)
        if m:
            return Plan(actions=[Action("news.show", {"topic": _g(raw, m, "q")})])
        # self-learning: new voice commands built from existing skills
        m = re.match(r"^\s*(?:from\s+now\s+on\s+)?(?:when(?:ever)?|if)\s+i\s+say\s+(?P<p>.+?)\s*,?\s+(?:you\s+should\s+|please\s+|then\s+)?(?P<d>(?:open|start|close|play|put|show|turn|set|search|go|launch|run|pause|stop|do|make|switch|lock|find|clean|take).+?)\s*$", f)
        if m:
            return Plan(actions=[Action("skills.teach", {"phrase": m.group("p"), "description": _g(raw, m, "d")})])
        m = re.match(r"^\s*(?:learn|create|make|add|teach\s+yourself)\s+(?:a\s+)?(?:new\s+)?(?:skill|command|shortcut|routine)\s+(?:called|named)\s+(?P<p>.+?)\s+(?:that|which|to)\s+(?P<d>.+?)\s*$", f)
        if m:
            return Plan(actions=[Action("skills.teach", {"phrase": m.group("p"), "description": _g(raw, m, "d")})])
        m = re.match(r"^\s*(?:save|remember|record)\s+(?:that|this|what\s+i\s+(?:just\s+)?did|these\s+(?:steps|commands)|the\s+last\s+(?P<n>\d+|two|three|four|five)\s+(?:commands|steps))\s+as\s+(?P<p>.+?)\s*$", f)
        if m:
            n = {"two": 2, "three": 3, "four": 4, "five": 5}.get(m.group("n") or "", m.group("n"))
            return Plan(actions=[Action("skills.record", {"phrase": m.group("p"), "count": n})])
        if re.search(r"^\s*what\s+(?:skills|commands|shortcuts)\s+(?:have\s+you\s+learned|did\s+i\s+teach\s+you|do\s+you\s+know)\b|^\s*(?:list|show)\s+(?:my\s+|the\s+)?(?:learned\s+|custom\s+)(?:skills|commands)\s*$", f):
            return Plan(actions=[Action("skills.list")])
        m = re.match(r"^\s*(?:forget|delete|remove)\s+the\s+(?:skill|command|shortcut)\s+(?P<p>.+?)\s*$", f)
        if m:
            return Plan(actions=[Action("skills.forget", {"phrase": m.group("p")})])

        # touch-free stage control
        m = re.search(r"\b(?P<v>enable|disable|start|stop|turn\s+on|turn\s+off)?\s*(?:hand|gesture|touch\s*free|touchless)\s+(?:control|mode|tracking)(?:\s+(?P<s>on|off))?\b", f)
        if m and (m.group("v") or m.group("s") or re.match(r"^\s*(?:hand|gesture)\s+(?:control|mode)\s*$", f)):
            off = (m.group("v") or "") in ("disable", "stop", "turn off") or m.group("s") == "off"
            return Plan(actions=[Action("ui.hands", {"on": not off})])

        # stage: commands (size, overview, close card, clear, full screen, compare, card N)
        U = lambda a, **kw: Plan(actions=[Action("ui.view", dict(action=a, **kw))])
        SURF = r"(?:it|this|them|the\s+(?:cards?|pages?|stage|screen|panels?|windows?)|cards|pages|panels|everything)"
        if re.search(r"^\s*make\s+" + SURF + r"\s+(?:smaller|tinier)\s*$|^\s*(?:shrink|minimi[sz]e)\s+(?:the\s+)?(?:cards?|pages?|panels?)\s*$", f):
            return U("smaller")
        if re.search(r"^\s*make\s+" + SURF + r"\s+(?:bigger|larger)\s*$|^\s*(?:enlarge|expand)\s+(?:the\s+)?(?:cards?|pages?|panels?)\s*$", f):
            return U("bigger")
        if re.search(r"^\s*(?:reset|normal)\s+(?:the\s+)?(?:size|zoom)\s*$", f):
            return U("reset_size")
        if re.search(r"^\s*(?:show|see|open)\s+(?:me\s+)?(?:all|every)\s+(?:the\s+)?(?:cards|pages|stages|screens|panels)\s*$|^\s*(?:overview|all\s+cards)\s*$", f):
            return U("overview")
        m = re.match(r"^\s*(?:go\s+to\s+|open\s+|show\s+)?(?:card|page|stage|panel)\s+(?:number\s+)?(?P<n>\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s*$", f)
        if m:
            n = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}.get(m.group("n"), m.group("n"))
            return U("goto", index=int(n))
        if re.search(r"^\s*(?:close|remove|delete|dismiss)\s+(?:this|the|that)\s+(?:card|page|panel)\s*$", f):
            return U("close_card")
        if re.search(r"^\s*(?:clear|clean|empty|reset)\s+(?:the\s+)?(?:stage|cards|board|screen)\s*$", f):
            return U("clear")
        if re.search(r"^\s*(?:full\s*screen|maximi[sz]e)\s+(?:the\s+|this\s+)?(?:card|page|panel|stage)\s*$|^\s*(?:go\s+)?full\s*screen\s*$", f) and ctx.stage_visible:
            return U("full", on=True)
        if re.search(r"^\s*(?:exit|leave)\s+full\s*screen\s*$", f):
            return U("full", on=False)
        if re.search(r"\bcompare\s+(?:it\s+|this\s+)?(?:with|to)\s+(?:the\s+)?(?:previous|last)\b|\bside\s+by\s+side\b", f):
            return U("compare", on=True)
        if re.search(r"^\s*(?:stop\s+comparing|close\s+(?:the\s+)?comparison|single\s+view)\s*$", f):
            return U("compare", on=False)
        if ctx.stage_visible and re.search(r"^\s*(?:next|previous|prev|last)\s+(?:stage|page|card|panel|screen|slide)\s*$|^\s*(?:go\s+)?(?:back|forward|next|previous)\s*$", f):
            d = -1 if re.search(r"\b(?:previous|prev|last|back)\b", f) else 1
            return Plan(actions=[Action("ui.card", {"dir": str(d)})])
        if re.search(r"^\s*(?:next|previous|prev)\s+(?:stage|card|panel|slide)\s*$", f):
            return Plan(actions=[Action("ui.card", {"dir": "-1" if "prev" in f else "1"})])
        if re.search(r"\bshow\s+(?:me\s+)?(?:the\s+|that\s+|it\s+)?(?:summary|result|answer|card|it)\b(?:\s+(?:on|in)\s+(?:the\s+)?stage(?:\s+mode)?)?\s*$|\bon\s+(?:the\s+)?stage(?:\s+mode)?\s*$", f) \
                and not re.search(r"\b(?:picture|photo|image|map|news)", f):
            return Plan(actions=[Action("ui.stage", {"visible": "true"})])
        m = re.match(r"^\s*(?:open|show|start)\s+(?:a\s+)?new\s+(?:stage|card|page)\s+(?:with|of|for|showing)\s+(?P<q>.+?)\s*$", f)
        if m:
            q = _g(raw, m, "q")
            if re.search(r"\b(?:pictures?|photos?|images?)\b", fold(q)):
                return Plan(actions=[Action("images.show", {"topic": re.sub(r"(?i)\b(?:pictures?|photos?|images?)\s+of\s+|\s+(?:pictures?|photos?|images?)\b", "", q).strip()})])
            return Plan(actions=[Action("research.quick", {"topic": q})])

        # stage: open/close, card navigation
        toks = f.split()
        if "stage" in toks and len(toks) <= 7 and toks[0] not in ("what", "how", "why", "who", "where", "which", "is", "are"):
            return Plan(actions=[Action("ui.stage", {"visible": "false" if any(t in _HIDE_W for t in toks) else "true"})])
        if ctx.stage_visible and re.match(r"^\s*(?:close|hide|dismiss|exit)\s+(?:it|that|this)\s*$", f):
            return Plan(actions=[Action("ui.stage", {"visible": "false"})])
        explicit = re.search(r"\b(?:card|slide|page|screen|view)\b", f)
        if ctx.stage_visible:                                          # tabbed news on the stage
            if re.match(r"^\s*open\s+(?:it|this|that|the\s+(?:page|article|story))\s+in\s+(?:the\s+)?(?:browser|edge|chrome)\W*$",
                        text.strip(), re.I):                   # the cleaner strips "in the browser" from f
                return Plan(actions=[Action("ui.view", {"action": "browser"})])
            if re.match(r"^\s*(?:back\s+to\s+(?:the\s+)?news|close\s+(?:the\s+)?(?:article|page|story))\s*$", f):
                return Plan(actions=[Action("ui.view", {"action": "close_card"})])
            m = re.match(r"^\s*(?:go\s+to\s+|show\s+(?:me\s+)?|open\s+|switch\s+to\s+)?(?:the\s+)?(?P<t>top|tech|technology|world|turkey|turkiye|science|saved)\s+(?:tab|news)\s*$", f)
            if m:
                t = {"technology": "tech", "turkey": "türkiye", "turkiye": "türkiye"}.get(m.group("t"), m.group("t"))
                return Plan(actions=[Action("ui.view", {"action": "tab", "name": t})])
            if re.match(r"^\s*(?:next|another)\s+tab\s*$", f):
                return Plan(actions=[Action("ui.view", {"action": "tab", "index": 1})])
            if re.match(r"^\s*(?:previous|prev|last)\s+tab\s*$", f):
                return Plan(actions=[Action("ui.view", {"action": "tab", "index": -1})])
            m = re.match(r"^\s*scroll\s+(?P<d>down|up)\s*$|^\s*(?:show\s+)?(?P<m>more)(?:\s+news|\s+stories)?\s*$", f)
            if m:
                return Plan(actions=[Action("ui.view", {"action": "scroll", "index": -1 if m.group("d") == "up" else 1})])
            m = re.match(r"^\s*open\s+(?:story\s+|news\s+|item\s+)?(?:number\s+)?(?P<n>\d{1,2})\s*$", f)
            if m:
                return Plan(actions=[Action("ui.open_item", {"index": m.group("n")})])
        nxt = re.match(r"^\s*(?:go\s+)?(?:to\s+)?(?:the\s+)?(?:next|forward)(?:\s+(?:card|slide|page|one|screen|view))?\s*$", f)
        prv = re.match(r"^\s*(?:go\s+)?(?:back|previous)(?:\s+to)?(?:\s+the)?(?:\s+(?:previous|last))?"
                       r"(?:\s+(?:card|slide|page|one|screen|view))?\s*$", f)
        if nxt and (ctx.stage_visible or explicit):
            return Plan(actions=[Action("ui.card", {"dir": "1"})])
        if prv and (ctx.stage_visible or explicit):
            return Plan(actions=[Action("ui.card", {"dir": "-1"})])
        m = re.match(rf"^\s*open\s+(?:the\s+)?(?P<o>{_ORD})\s+(?:story|news|article|paper|source|link|result|one|item)\s*$", f)
        if m:
            return Plan(actions=[Action("ui.open_item", {"index": m.group("o")})])

        # screen recording (Windows Game Bar)
        m = re.search(r"\b(?P<a>start|begin|stop|end|finish)\s+(?:the\s+|a\s+)?(?:screen\s+)?recording\b|\brecord\s+(?:the\s+|my\s+)?screen\b", f)
        if m:
            return Plan(actions=[Action("system.record", {"action": "stop" if m.group("a") in ("stop", "end", "finish") else "start"})])

        # 3D viewer: close it (not a Windows app called "viewer")
        if re.search(r"^\s*(?:close|quit|exit|shut\s+down|stop)\s+(?:the\s+)?(?:3\s*d\s+|hologram\s+|model\s+)?(?:viewer|hand\s*3\s*d)\s*$", f):
            return Plan(actions=[Action("hand3d.launch", {"close": True})])

        # the open browser: back / forward / refresh / tabs / find
        for pat, act in ((r"^\s*(?:go\s+)?back(?:\s+(?:a\s+)?page)?\s*$|^\s*previous\s+page\s*$", "back"),
                         (r"^\s*(?:go\s+)?forward(?:\s+(?:a\s+)?page)?\s*$|^\s*next\s+page\s*$", "forward"),
                         (r"^\s*(?:refresh|reload)(?:\s+(?:the|this))?(?:\s+page)?\s*$", "refresh"),
                         (r"^\s*(?:open\s+)?(?:a\s+)?new\s+tab\s*$", "new_tab"),
                         (r"^\s*(?:next|switch)\s+tab\s*$", "next_tab"), (r"^\s*previous\s+tab\s*$", "prev_tab")):
            if re.search(pat, f):
                return Plan(actions=[Action("browser.action", {"action": act})])
        m = re.match(r"^\s*find\s+(?P<q>.+?)\s+on\s+(?:this|the)\s+page\s*$", f)
        if m:
            return Plan(actions=[Action("browser.action", {"action": "find", "text": _g(raw, m, "q")})])

        # ---------- files ----------
        A = lambda skill, **kw: Plan(actions=[Action(skill, kw)])
        NUM = {"first": 1, "one": 1, "1": 1, "second": 2, "two": 2, "2": 2, "third": 3, "three": 3, "3": 3, "fourth": 4,
               "four": 4, "4": 4, "fifth": 5, "five": 5, "5": 5, "last": 10, "it": 1, "that": 1, "this": 1}
        IDX = r"(?:(?:number|file|item)\s+)?(?P<i>first|second|third|fourth|fifth|one|two|three|four|five|[1-9]|it|that|this)(?:\s+one)?"
        m = re.search(r"\b(?:biggest|largest|heaviest)\s+(?P<w>files?|folders?)\b|\bwhat\s+(?:is\s+)?(?:taking|using)\s+(?:up\s+)?(?:the\s+most\s+)?(?:disk\s+)?space\b"
                      r"|\b(?:sort|list)\s+(?:the\s+)?files\s+by\s+size\b", f)
        if m:
            where = re.search(r"\bin\s+(?:my\s+)?(?P<p>downloads|documents|desktop|pictures|videos|music)\b", f)
            return A("files.largest", folders=bool(m.group("w") and m.group("w").startswith("folder")),
                     folder=where.group("p") if where else None)
        m = re.search(r"\b(?:clean\s*(?:up)?|clear|free\s+up)\s+(?:the\s+|my\s+)?(?P<w>junk|temp(?:orary)?\s+files|recycle\s+bin|trash|disk|space|computer|pc)\b"
                      r"|\bempty\s+(?:the\s+)?(?:recycle\s+bin|trash)\b", f)
        if m:
            w = m.group("w") or "recycle"
            return A("files.clean", what="recycle" if ("recycle" in w or "trash" in w or not m.group("w")) else "temp" if "temp" in w else "all")
        m = re.match(r"^\s*(?:open|show)\s+(?:the\s+)?(?:latest|last|newest|most\s+recent)\s+(?P<k>[a-z0-9 ]+?)(?:\s+(?:i|that\s+i)\s+(?:downloaded|saved|made|took))?"
                     r"(?:\s+(?:in|from)\s+(?:my\s+)?(?P<p>downloads|documents|desktop|pictures))?\s*$", f)
        if m and m.group("k").rstrip("s") in ("pdf", "file", "document", "photo", "picture", "image", "screenshot", "video", "download", "zip", "word document", "presentation", "excel file", "song"):
            k = m.group("k").rstrip("s").replace(" file", "").replace(" document", "") if m.group("k") != "word document" else "word"
            folder = m.group("p") or ("downloads" if "download" in f else "pictures" if k == "screenshot" else None)
            return A("files.find", kind="" if k in ("file", "download") else k, folder=folder, latest=True, open=True)
        m = re.match(r"^\s*(?:find|search\s+for|look\s+for|where\s+is|where\s+are|show\s+me)\s+(?:my\s+|the\s+|all\s+(?:my\s+)?)?(?P<q>.*?)\s*(?P<k>pdfs?|files?|documents?|photos?|pictures?|images?|videos?|screenshots?|presentations?|spreadsheets?|zips?|installers?|songs?|python\s+files?|3d\s+models?)"
                     r"(?:\s+(?:from|in|on)\s+(?:my\s+|the\s+)?(?P<p>downloads|documents|desktop|pictures|videos))?(?:\s+(?:from\s+)?(?P<t>today|yesterday|this\s+week|this\s+month))?\s*$", f)
        if m:
            k = m.group("k").split()[0].rstrip("s")
            return A("files.find", query=_g(raw, m, "q") if m.group("q") else "", kind="" if k == "file" else ("3d" if k == "3d" else k),
                     folder=m.group("p"), when=(m.group("t") or "").replace("this ", ""))
        m = re.match(r"^\s*(?:open|launch)\s+" + IDX + r"\s*$", f)
        if m and ctx.files and m.group("i") not in ("it", "that", "this"):
            return A("files.act", action="open", index=NUM[m.group("i")])
        m = re.match(r"^\s*(?:show|open|reveal)\s+" + IDX + r"\s+in\s+(?:the\s+)?(?:folder|explorer|file\s+explorer)\s*$", f)
        if m:
            return A("files.act", action="reveal", index=NUM[m.group("i")])
        m = re.match(r"^\s*(?:delete|remove|trash|throw\s+away)\s+" + IDX + r"\s*$", f)
        if m and ctx.files:
            return A("files.change", action="delete", index=NUM[m.group("i")])
        m = re.match(r"^\s*(?P<a>move|copy)\s+" + IDX + r"\s+to\s+(?:the\s+|my\s+)?(?P<d>desktop|documents|downloads|pictures|videos|music)\s*$", f)
        if m and ctx.files:
            return A("files.change", action=m.group("a"), index=NUM[m.group("i")], dest=m.group("d"))
        m = re.match(r"^\s*rename\s+" + IDX + r"\s+(?:to|as)\s+(?P<n>.+?)\s*$", f)
        if m and ctx.files:
            return A("files.change", action="rename", index=NUM[m.group("i")], dest=_g(raw, m, "n"))
        m = re.match(r"^\s*(?:create|make)\s+(?:a\s+)?(?:new\s+)?folder\s+(?:called|named)\s+(?P<n>.+?)(?:\s+(?:on|in)\s+(?:the\s+|my\s+)?(?P<w>desktop|documents|downloads))?\s*$", f)
        if m:
            return A("files.mkdir", name=_g(raw, m, "n"), where=m.group("w") or "desktop")

        # ---------- windows ----------
        m = re.match(r"^\s*(?:put|move|snap|place)\s+(?P<a>.+?)\s+(?:on|to)\s+(?:the\s+)?(?P<w>left|right|top|bottom|top\s+left|top\s+right|bottom\s+left|bottom\s+right|center|middle)(?:\s+(?:side|half))?"
                     r"(?:\s+and\s+(?P<b>.+?)\s+(?:on|to)\s+(?:the\s+)?(?:left|right|top|bottom)(?:\s+(?:side|half))?)?\s*$", f)
        if m:
            return A("window.layout", app=_g(raw, m, "a"), where=m.group("w").replace("middle", "center"), app2=_g(raw, m, "b") if m.group("b") else None)
        m = re.match(r"^\s*(?P<w>maximi[sz]e|minimi[sz]e|restore|full\s*screen)\s*(?P<a>.*?)\s*$", f)
        if m and m.group("a") not in ("all", "everything", "all windows"):
            w = {"maximise": "maximize", "minimise": "minimize", "full screen": "maximize", "fullscreen": "maximize"}.get(m.group("w"), m.group("w"))
            return A("window.layout", app=_g(raw, m, "a") if m.group("a") else "this", where=w)
        m = re.match(r"^\s*(?:switch|go)\s+to\s+(?P<a>.+?)\s*$", f)
        if m and not re.search(r"\b(?:tab|page|mode|map|street|city|country)\b", m.group("a")):
            return A("apps.open", name=_g(raw, m, "a"))

        # ---------- copied text / page / dictation ----------
        m = re.search(r"\b(?P<t>summari[sz]e|translate|explain|fix|correct|proofread|reply\s+to|bullet\s*point)\s+(?:what\s+i\s+(?:copied|selected)|the\s+(?:copied|clipboard)\s+text|my\s+clipboard|the\s+clipboard|this\s+(?:text|code|message|email))"
                      r"(?:\s+(?:in)?to\s+(?P<l>[a-z]+))?", f)
        if m:
            t = {"summarise": "summarize", "correct": "fix", "proofread": "fix", "reply to": "reply", "bullet point": "bullets", "bulletpoint": "bullets"}.get(m.group("t"), m.group("t"))
            return A("text.clipboard", task=t, lang=(m.group("l") or "turkish").title())
        m = re.search(r"\b(?:summari[sz]e|read)\s+(?:this|the)\s+(?:page|article|website|site)\b|\bwhat\s+(?:is|s)\s+this\s+(?:page|article)\s+about\b", f)
        if m:
            return A("text.page")
        m = re.match(r"^\s*(?:on\s+this\s+page|in\s+this\s+article)\s*,?\s+(?P<q>.+?)\s*$", f)
        if m:
            return A("text.page", question=_g(raw, m, "q"))
        if re.search(r"^\s*(?:start\s+)?dictation(?:\s+mode)?\s*$|^\s*type\s+what\s+i\s+say\s*$|^\s*take\s+dictation\s*$", f):
            return A("text.dictation", on=True)

        # ---------- routines ----------
        if re.search(r"^\s*(?:good\s+morning|morning\s+routine|start\s+my\s+day)(?:\s+jarvis)?\s*$", f):
            return A("routine.morning")
        m = re.search(r"\b(?P<v>start|begin|enter|stop|end|exit)?\s*(?:study|focus|pomodoro)\s*(?:mode|session|timer)?\b(?:\s+for\s+(?P<n>\d+)\s+minutes?)?", f)
        if m and re.search(r"\b(?:study|focus|pomodoro)\s+(?:mode|session|timer)|\bpomodoro\b|^\s*(?:let\s+s\s+)?(?:study|focus)\s*$", f):
            return A("routine.study", on=m.group("v") not in ("stop", "end", "exit"), minutes=m.group("n") or 25)

        # ---------- Spotify (when connected) ----------
        from polaris.spotify import SPOTIFY
        if SPOTIFY.enabled:
            if re.search(r"^\s*(?:i\s+)?(?:like|love|save)\s+(?:this|this\s+song|the\s+song|it)\s*$|^\s*add\s+(?:this|it)\s+to\s+(?:my\s+)?(?:liked|favorites|favourites)", f):
                return A("spotify.control", action="like")
            m = re.match(r"^\s*add\s+(?:this|it|this\s+song)\s+to\s+(?:my\s+)?(?P<p>.+?)(?:\s+playlist)?\s*$", f)
            if m:
                return A("spotify.control", action="add_to_playlist", arg=_g(raw, m, "p"))
            m = re.match(r"^\s*(?:queue|add)\s+(?P<q>.+?)\s+(?:to\s+the\s+queue|next)\s*$|^\s*queue\s+(?P<q2>.+?)\s*$", f)
            if m:
                return A("spotify.control", action="queue", arg=_g(raw, m, "q") if m.group("q") else _g(raw, m, "q2"))
            m = re.search(r"\bshuffle\s+(?P<s>on|off)\b|\b(?P<t>turn\s+(?:on|off))\s+shuffle\b", f)
            if m:
                on = (m.group("s") == "on") or (m.group("t") or "").endswith("on")
                return A("spotify.control", action="shuffle_on" if on else "shuffle_off")
            m = re.match(r"^\s*play\s+(?:me\s+)?(?:some\s+)?(?:the\s+)?(?P<q>.+?)(?:\s+(?P<k>playlist|album|songs?|music))?(?:\s+on\s+spotify)?\s*$", f)
            if m and not re.search(r"\b(?:youtube|video)\b", f) and m.group("q") not in ("it", "music", "the music", "something", "next", "previous"):
                k = {"playlist": "playlist", "album": "album", "songs": "artist", "music": "artist"}.get(m.group("k") or "", "track")
                return A("spotify.play", query=_g(raw, m, "q"), type=k)

        # long-term memory
        m = re.match(r"^\s*what\s+do\s+you\s+(?:remember|know)\s+(?:about\s+)?(?P<q>.*?)\s*$", f)
        if m:
            q = m.group("q")
            return Plan(actions=[Action("memory.recall", {"about": "" if q in ("", "me", "us", "everything") else _g(raw, m, "q")})])
        m = re.match(r"^\s*forget\s+(?:about\s+|that\s+)?(?P<q>.+?)\s*$", f)
        if m and m.group("q") not in ("it", "that", "this"):
            return Plan(actions=[Action("memory.forget", {"about": _g(raw, m, "q")})])

        # 3D viewer (hand3d)
        v = self._viewer(f, raw)
        if v:
            return v

        # navigation: routes from the user's location
        m = re.match(r"^\s*(?:open|show|start|navigate)\s+(?:it\s+|the\s+route\s+|this\s+)?(?:in|on|with)\s+(?P<app>google\s+maps|google|waze|yandex(?:\s+maps)?)\s*$", f)
        if m:
            return Plan(actions=[Action("nav.open", {"app": m.group("app")})])
        m = re.match(r"^\s*(?:(?:create|make|plan|find|get|show|give|draw|build|open)\s+(?:me\s+)?(?:a\s+|the\s+)?(?:route|road|path|directions|way|navigation|world|rod|wrote)|route|directions|navigate|"
                     r"take\s+me|drive|walk|cycle|bike|how\s+(?:do|can)\s+i\s+get|how\s+to\s+get|guide\s+me)"
                     r"\s+(?:me\s+)?(?:to|towards?|for)\s+(?:the\s+|a\s+)?(?P<q>.+?)\s*$", f)
        if m and (re.match(r"^(?:nearest|closest)\b", m.group("q")) or not f.startswith("take me")):
            q = re.sub(r"^(?:nearest|closest)\s+", "", _g(raw, m, "q")).strip()
            mode = "walking" if re.match(r"^\s*walk", f) or re.search(r"\bon\s+foot\b|\bwalking\b", f) else \
                   "cycling" if re.match(r"^\s*(?:cycle|bike)", f) else "driving"
            q = re.sub(r"\s+(?:on\s+foot|by\s+car|walking|driving)\s*$", "", q)
            return Plan(actions=[Action("nav.route", {"target": q, "mode": mode})])
        m = re.match(r"^\s*(?:where\s+is\s+|where\s+s\s+|find\s+(?:me\s+)?|show\s+(?:me\s+)?|take\s+me\s+to\s+)?(?:the\s+|a\s+)?(?:nearest|closest)\s+(?P<q>.+?)"
                     r"(?:\s+(?:from|in|on|near|around)\s+(?:the\s+|this\s+)?(?:view|map|here|screen|area))?\s*$", f)
        if m:
            return Plan(actions=[Action("nav.route", {"target": _g(raw, m, "q"), "mode": "driving"})])

        # map: zoom, pan, go to place
        m = re.match(r"^\s*zoom\s+(?:in\s+|out\s+)?(?:to|on|into|onto|at|towards?)\s+(?:the\s+)?(?P<q>.+?)\s*$", f)
        if m:
            return self._map(_g(raw, m, "q"))
        m = re.match(r"^\s*(?:take\s+me\s+to|fly\s+to|fly\s+me\s+to)\s+(?:the\s+)?(?P<q>.+?)(?:\s+on\s+the\s+map)?\s*$", f)
        if m:
            return self._map(_g(raw, m, "q"))
        if re.match(r"^\s*(?:zoom|closer|get\s+closer|come\s+closer|move\s+closer|further|farther|enlarge|magnify|wider|go\s+wider)\b", f):
            if not ctx.map:
                return self._map("")
            zout = bool(re.search(r"\b(?:out|further|farther|wider|back)\b", f))
            if re.search(r"street", f):
                amount = "street"
            elif re.search(r"\bcity\b", f):
                amount = "city"
            elif re.search(r"\bcountry\b", f):
                amount = "country"
            elif re.search(r"\b(?:lot|much|way|max|maximum|all)\b", f):
                amount = "a lot"
            else:
                amount = "bit"
            return Plan(actions=[Action("map.zoom", {"direction": "out" if zout else "in", "amount": amount})])
        m = re.match(r"^\s*(?:move|pan|shift|drag|look|head|go)\s+(?:the\s+map\s+)?(?:a\s+bit\s+|a\s+little\s+)?"
                     r"(?P<d>north|south|east|west|up|down|left|right)(?:\s+a\s+bit|\s+a\s+little)?\s*$", f)
        if m and ctx.map:
            return Plan(actions=[Action("map.pan", {"direction": _DIRS[m.group("d")]})])

        # YouTube: open a video directly
        m = re.match(r"^\s*(?:play|watch|open|put\s+on|start)\s+(?P<q>.+?)\s+(?:on|from|in)\s+youtube\s*$", f)
        if m and not re.match(r"^(?:the\s+)?(?:first|second|third|fourth|fifth|top|1st|2nd|3rd)\s+(?:video|result|one)\s*$",
                              fold(_g(raw, m, "q"))):
            return Plan(actions=[Action("web.youtube_play", {"query": _g(raw, m, "q")})])
        m = re.match(r"^\s*(?:open|play|click(?:\s+on|\s+to)?|start|watch)\s+(?:the\s+)?"
                     r"(?P<o>first|second|third|fourth|fifth|top|1st|2nd|3rd)\s+(?:video|result|one)"
                     r"(?:\s+(?:from|on|in)\s+youtube)?\s*$", f)
        if m:
            if ctx.yt_query:
                return Plan(actions=[Action("web.youtube_play", {"query": ctx.yt_query, "index": m.group("o")})])
            ctx.expect = "youtube"
            return Plan(say="What should I play on YouTube?")

        # "open the camera" / "turn on my webcam" (no place) = the user's own camera -> face scan
        if re.match(r"^\s*(?:open|turn\s+on|start)\s+(?:the\s+|my\s+)?(?:camera|webcam)\s*$", f):
            return Plan(actions=[Action("face.scan")])

        # live cameras
        m = re.match(r"^\s*(?:show|open|get|find|display|bring\s+up)(?:\s+me)?\s+(?:some\s+|the\s+|a\s+few\s+)?(?:live\s+|public\s+)?"
                     r"(?:street\s+|traffic\s+|city\s+)?(?:cameras?|webcams?|cams?)(?:\s+(?:in|at|of|from|near|on|around|for))?\s*(?P<q>.*?)\s*$", f)
        if m:
            return Plan(actions=[Action("cams.show", {"place": _g(raw, m, "q")})])

        # a specific aspect of a topic: "history of X", "economy of X" ...
        m = _ASPECT_RE.match(f)
        if m:
            return Plan(actions=[Action("research.deeper", {"topic": _g(raw, m, "q"), "facet": "more",
                                                            "focus": re.sub(r"\s+", " ", m.group("a"))})])

        # cursor: scroll, click
        m = re.match(r"^\s*scroll\s+(?P<d>up|down)(?:\s+(?P<a>a\s+bit|a\s+little|a\s+lot|more|to\s+the\s+top|to\s+the\s+bottom|to\s+top|to\s+bottom))?\s*$", f)
        if m:
            return Plan(actions=[Action("pointer.scroll", {"direction": m.group("d"), "amount": m.group("a") or "bit"})])
        m = re.match(r"^\s*click(?:\s+(?:on|at|to))?\s+(?:the\s+)?(?P<t>.+?)\s*$", f)
        if m:
            q = _g(raw, m, "q")
            fq = fold(q).strip()
            if fq in _PRON or fq in ("closer", "in", "here", "map", "the map", "city", "street", "country"):
                if not ctx.map:
                    return self._map("")
                amount = fq if fq in ("city", "street", "country") else "bit"
                return Plan(actions=[Action("map.zoom", {"direction": "in", "amount": amount})])
            return self._map(q, local=bool(ctx.map))
        if m:
            return Plan(actions=[Action("pointer.click", {"target": _g(raw, m, "t")})])

        # harita: "where is X", "show X on the map"
        if re.match(r"^\s*open\s+(?:it|that|this|the\s+map)\s+in\s+(?:google\s+)?maps?\s*$", f):
            return Plan(actions=[Action("ui.open_item", {"index": "first"})])
        m = re.match(r"^\s*where\s+(?:is|are|was|were)\s+(?P<q>.+?)\s*$", f)
        if m:
            return self._map(_g(raw, m, "q"))
        m = re.match(r"^\s*(?:show|display|locate|find|point\s+out|put)(?:\s+me)?(?:\s+(?P<q>.+?))?\s+(?:on|in)\s+"
                     r"(?:the\s+|a\s+|google\s+)?maps?\s*$", f)
        if m:
            return self._map(_g(raw, m, "q") if m.group("q") else "")
        m = re.match(r"^\s*(?:show|open|display)\s+(?:me\s+)?(?:the\s+)?map(?:\s+of\s+(?P<q>.+?))?\s*$", f)
        if m:
            return self._map(_g(raw, m, "q") if m.group("q") else "")

        if not _NO_RESEARCH.search(f):                                 # instant research
            m = _R_VERB.match(f)
            if m and len(_g(raw, m, "q")) >= 3:
                return Plan(actions=[Action("research.quick", {"topic": _g(raw, m, "q")})])
            m = _R_EXPLAIN.match(f)
            if m:
                q = _g(raw, m, "q")
                if 3 <= len(q) and len(q.split()) <= 5 and not _BAD_Q.match(q.lower()) and _math(raw) is None:
                    return Plan(actions=[Action("research.quick", {"topic": q})])
        return None