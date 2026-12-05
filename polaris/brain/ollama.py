import json
import logging
import re
import time
from polaris.brain.base import Action, Plan

log = logging.getLogger("polaris.brain")
# "I saved / opened / sent / took / closed ..." in a plan with no skill call = a made-up action
_CLAIM = re.compile(r"\b(?:I(?:'ve| have)?\s+(?:just\s+)?(?:saved|opened|closed|sent|deleted|created|moved|copied|took|taken|"
                    r"started|launched|set|turned|played|captured)|(?:screenshot|file|folder|message|email|note|timer|reminder)"
                    r"\s+(?:has been\s+|was\s+|is\s+)?(?:saved|sent|created|deleted|opened|set))\b", re.I)

_QUESTION = re.compile(r"^\s*(?:what|who|whom|whose|where|when|why|how|which|explain|define|describe|tell\s+me\s+about)\b", re.I)

_HEAD = (
    "You are a concise voice assistant that controls the user's Windows PC and answers questions. "
    "Decide which skill(s) to call for the user's request, or answer briefly. "
    'Reply ONLY with JSON: {"say": "<short spoken reply or empty>", "actions": [{"skill": "<name>", "args": {}}], '
    '"topic": "<main subject of the conversation in 1-4 words>"}.\n'
    "Available skills:\n")
_TAIL = (
    "\nRules: use only the skills above with exactly their parameters; if no skill fits, return an empty actions list "
    "and answer in 'say' in one or two short sentences; never invent skills. "
    "Keep the current conversation topic when the user continues it (words like it, that, this, 'on the map', "
    "'more', 'an example', 'why' refer to the current topic). "
    "The input comes from speech recognition and may contain background speech (TV, videos, other people) or errors. "
    'If it is not a clear request or question addressed to you, return {"say":"","actions":[],"topic":""}. '
    "Never search or open anything unless the user clearly asked for it.\n"
    "Examples:\n"
    'User: open spotify -> {"say":"","actions":[{"skill":"apps.open","args":{"name":"spotify"}}],"topic":""}\n'
    'User: what is the capital of France -> {"say":"The capital of France is Paris.","actions":[],"topic":"France"}\n'
    'User: (current topic: France) show me on the map -> {"say":"","actions":[{"skill":"map.show","args":{"place":"France"}}],"topic":"France"}\n'
    'User: (current topic: black holes) give me an example -> {"say":"","actions":[{"skill":"research.deeper","args":{"topic":"black holes","facet":"examples"}}],"topic":"black holes"}\n'
    'User: we will be back with more video after the break -> {"say":"","actions":[],"topic":""}\n'
    'User: write an email to my boss that I will be late and type it -> {"say":"","actions":[{"skill":"write.document","args":{"topic":"I will be late to work today","kind":"email","research":"false","output":"type"}}],"topic":""}')

_cloud_cache = ([], 0.0)

def _facts(limit=25):
    try:
        from polaris.skills.utility import _notes_path
        with open(_notes_path(), encoding="utf-8") as fh:
            lines = [l.strip() for l in fh if l.strip()]
    except Exception:
        lines = []
    try:
        from polaris.cloud import CLOUD
        global _cloud_cache
        if time.time() - _cloud_cache[1] > 120:
            _cloud_cache = ([n["text"] for n in CLOUD.notes(limit)], time.time())
        lines += [t for t in _cloud_cache[0] if t not in lines]
    except Exception:
        pass
    return "\n".join("- " + l for l in lines[-limit:])

class OllamaBrain:
    """Önce kurallar (hızlı, kesin). Anlamazsa ve asistana söylendiyse yerel LLM: son konuşmaları ve güncel konuyu görür.
    LLM yoksa sorular için internetten arayıp cevabı okuma yedeği vardır.
    Asistana söylenmediği belli olmayan cümleler (addressed=False) LLM'e gitmez."""
    def __init__(self, llm, registry, rules, ctx):
        self.llm, self.registry, self.rules, self.ctx = llm, registry, rules, ctx
        try:
            llm.warm_system = lambda: _HEAD + registry.catalog() + _TAIL
        except Exception:
            pass

    def understand(self, text, addressed=True):
        plan = self.rules.understand(text, addressed)
        if plan is not None or not addressed:
            return plan
        if self.llm.available():
            plan = self._ask_llm(text)
            if plan is not None:
                return plan
        if _QUESTION.match(text) and len(text.split()) >= 4:        # model yoksa: web aramasıyla cevapla
            return Plan(actions=[Action("research.quick", {"topic": text.strip(" ?!.,")})])
        return None

    def _ask_llm(self, text):
        ctx = self.ctx
        system = _HEAD + self.registry.catalog() + _TAIL
        if ctx.topic:
            system += f"\nCurrent conversation topic: {ctx.topic}."
        facts = _facts()
        if facts:
            system += "\nThings the user asked you to remember (use them when relevant):\n" + facts
        from polaris.core import memory
        mem = memory.relevant(text)
        if mem:
            system += ("\nLong-term memory from earlier conversations (use when relevant, never invent beyond it):\n"
                       + "\n".join("- " + m for m in mem))
        from polaris.core import intents
        system += intents.few_shot(text)
        msgs = [{"role": "system", "content": system}]
        for u, a in ctx.history[-3:]:                                # son konuşmalar: bağlam kopmasın
            msgs.append({"role": "user", "content": u})
            msgs.append({"role": "assistant", "content": json.dumps({"say": a, "actions": [], "topic": ctx.topic or ""})})
        msgs.append({"role": "user", "content": text})
        try:
            data = json.loads(self.llm.chat(msgs, json_mode=True, temperature=0.1))
        except Exception as e:
            log.warning("LLM planı alınamadı: %s", e)
            return None
        actions = []
        for a in data.get("actions") or []:
            if isinstance(a, dict) and self.registry.get(a.get("skill", "")):
                act = Action(a["skill"], a.get("args") or {})
                actions.append(act)
                t = act.args.get("topic") or act.args.get("place") or act.args.get("query")
                if t and act.skill in ("research.quick", "research.deeper", "map.show", "news.show", "images.show"):
                    ctx.topic = str(t)
        topic = data.get("topic")
        if isinstance(topic, str) and 0 < len(topic.strip()) < 60:
            ctx.topic = topic.strip()
        say = str(data.get("say") or "")
        if not actions and _CLAIM.search(say):
            # the model "did" something without calling any skill ("Screenshot saved on your desktop." - nothing was
            # saved). Never report an action that didn't happen: hand it to the agent / offer to learn instead.
            log.info("LLM claimed an action without doing it: %s", say[:80])
            return None
        return Plan(say=say, actions=actions) if (actions or say) else None