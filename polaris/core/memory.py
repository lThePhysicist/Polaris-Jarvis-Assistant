"""Long-term memory, entirely on this PC (~/.jarvis_cache/memory/):
- conversations.jsonl : every exchange (so Jarvis remembers the last conversation after a restart)
- memories.json       : durable facts the local LLM distilled from conversations (who you are, preferences,
                        projects, decisions). Retrieved by relevance for every question.
Nothing here is sent anywhere."""
import json
import logging
import os
import re
import threading
import time
from polaris.core.text import fold

log = logging.getLogger("polaris.memory")
DIR = os.path.join(os.path.expanduser("~"), ".jarvis_cache", "memory")
LOG = os.path.join(DIR, "conversations.jsonl")
FACTS = os.path.join(DIR, "memories.json")
_lock = threading.Lock()
_llm = None
_pending = []                    # turns not yet consolidated
_STOP = set("a an the is are was were be to of in on at for and or but i you me my your it this that what who how "
            "do does did can could would will with about from as by so not no yes please jarvis".split())

def set_llm(llm):
    global _llm
    _llm = llm

def _words(s):
    return {w for w in re.findall(r"[a-z0-9]+", fold(s)) if len(w) > 2 and w not in _STOP}

# ---------- conversation log ----------
def log_turn(user, assistant):
    if not user:
        return
    rec = {"t": time.time(), "user": user[:500], "assistant": (assistant or "")[:800]}
    with _lock:
        os.makedirs(DIR, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        _pending.append(rec)

def recent_turns(n=6, max_age_h=12):
    try:
        with open(LOG, encoding="utf-8") as fh:
            lines = fh.readlines()[-n:]
    except OSError:
        return []
    cut = time.time() - max_age_h * 3600
    out = []
    for l in lines:
        try:
            r = json.loads(l)
        except ValueError:
            continue
        if r.get("t", 0) >= cut:
            out.append((r["user"][:200], r["assistant"][:300]))
    return out

# ---------- durable facts ----------
def _load():
    try:
        with open(FACTS, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return []

def _save(items):
    os.makedirs(DIR, exist_ok=True)
    tmp = FACTS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(items, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, FACTS)

def _similar(a, b):
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / max(1, min(len(wa), len(wb))) if wa and wb else 0.0

def add_facts(facts, source="conversation"):
    facts = [f.strip() for f in facts if isinstance(f, str) and 8 <= len(f.strip()) <= 300]
    if not facts:
        return 0
    with _lock:
        items = _load()
        for f in facts:
            dup = next((it for it in items if _similar(it["text"], f) >= 0.75), None)
            if dup:                                  # newer wording wins (facts change: "exam moved to Friday")
                dup.update(text=f, t=time.time())
            else:
                items.append({"text": f, "t": time.time(), "source": source})
        del items[:-500]
        _save(items)
    return len(facts)

def forget(about):
    with _lock:
        items = _load()
        keep = [it for it in items if _similar(it["text"], about) < 0.5]
        _save(keep)
    return len(items) - len(keep)

def relevant(text, k=8):
    """Facts that share words with the question, plus the few most recent ones."""
    items = _load()
    if not items:
        return []
    q = _words(text)
    scored = sorted(items, key=lambda it: (len(q & _words(it["text"])), it["t"]), reverse=True)
    top = [it for it in scored if q & _words(it["text"])][:k]
    recent = sorted(items, key=lambda it: it["t"], reverse=True)[:3]
    seen, out = set(), []
    for it in top + recent:
        if it["text"] not in seen:
            seen.add(it["text"]); out.append(it["text"])
    return out

def all_facts():
    return [it["text"] for it in _load()]

# ---------- consolidation: conversation -> facts (local LLM, in the background) ----------
_PROMPT = ("You maintain the long-term memory of a personal assistant. From the conversation below, extract durable "
           "facts worth remembering for future conversations: about the user (name, studies, preferences, habits, "
           "people), their projects and decisions, and things they asked to keep in mind. Skip small talk, one-off "
           "commands (play music, open app, zoom map, viewer actions) and anything only true right now. Use ONLY what "
           "the user explicitly said about themselves or asked to remember; never infer interests or habits from the "
           "commands they gave, and never store what the assistant said (sizes, descriptions, answers). When in doubt, "
           "leave it out. Write each fact as a short "
           'third-person sentence ("The user ..."). Reply ONLY with JSON: {"facts": ["...", ...]} (empty list if none).')

def consolidate_async():
    with _lock:
        turns = list(_pending)
        _pending.clear()
    meaningful = [t for t in turns if len(t["user"].split()) >= 5
                  and re.search(r"\b(?:i|i'm|im|my|me|we|our)\b", t["user"].lower())]
    if not meaningful or _llm is None:
        return

    def work():
        try:
            if not _llm.available():
                with _lock:
                    _pending[:0] = turns                 # try again next time
                return
            convo = "\n".join(f"User: {t['user']}" for t in meaningful[-30:])
            out = _llm.chat([{"role": "system", "content": _PROMPT}, {"role": "user", "content": convo}],
                            json_mode=True, temperature=0.1, num_predict=400)
            facts = json.loads(out).get("facts", [])
            n = add_facts(facts)
            if n:
                log.info("memory: learned %d fact(s): %s", n, "; ".join(facts)[:300])
        except Exception:
            log.exception("memory consolidation failed")
    threading.Thread(target=work, daemon=True, name="memory").start()
