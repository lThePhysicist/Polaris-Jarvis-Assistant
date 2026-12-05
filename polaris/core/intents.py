"""Personal intent memory: learns how *you* phrase requests.
Every command that worked is stored as (sentence -> skill calls) in ~/.jarvis_cache/intents.jsonl.
For a new sentence the rules didn't catch, the most similar past examples (character n-gram TF-IDF, cosine)
are shown to the LLM as few-shot examples, so it maps your wording the way it worked before.
The same file is the training set for a later neural intent classifier / LoRA fine-tune."""
import json
import math
import os
import re
import threading
import time
from collections import Counter
from polaris.core.text import fold

PATH = os.path.join(os.path.expanduser("~"), ".jarvis_cache", "intents.jsonl")
_SKIP = ("skills.", "recipe.save", "ui.", "system.quit")
_lock = threading.Lock()
_cache = {"mtime": None, "rows": [], "vecs": [], "idf": {}}


def _grams(text):
    t = " " + re.sub(r"[^a-z0-9 ]+", " ", fold(text)).strip() + " "
    t = re.sub(r"\s+", " ", t)
    g = Counter(t[i:i + n] for n in (3, 4, 5) for i in range(len(t) - n + 1))
    g.update(f"w:{w}" for w in t.split())                 # whole words count too
    return g

def record(text, actions):
    acts = [{"skill": a.skill, "args": dict(a.args)} for a in actions if not a.skill.startswith(_SKIP)]
    if not acts or len(text) < 3:
        return
    row = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "text": text.strip(), "actions": acts}
    with _lock:
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        with open(PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

def _index():
    try:
        m = os.path.getmtime(PATH)
    except OSError:
        return [], [], {}
    if _cache["mtime"] == m:
        return _cache["rows"], _cache["vecs"], _cache["idf"]
    latest = {}
    with open(PATH, encoding="utf-8") as fh:
        for line in fh:
            try:
                r = json.loads(line)
                latest[fold(r["text"]).strip()] = r           # same sentence: the newest meaning wins
            except (ValueError, KeyError):
                continue
    rows = list(latest.values())[-3000:]
    grams = [_grams(r["text"]) for r in rows]
    df = Counter(g for gs in grams for g in gs)
    n = len(rows)
    idf = {g: math.log((n + 1) / (c + 1)) + 1 for g, c in df.items()}
    vecs = [_norm({g: c * idf[g] for g, c in gs.items()}) for gs in grams]
    _cache.update(mtime=m, rows=rows, vecs=vecs, idf=idf)
    return rows, vecs, idf

def _norm(v):
    s = math.sqrt(sum(x * x for x in v.values())) or 1.0
    return {k: x / s for k, x in v.items()}

def similar(text, k=4, min_sim=0.35):
    """[(similarity, row)] most similar past requests that worked."""
    rows, vecs, idf = _index()
    if not rows:
        return []
    q = _norm({g: c * idf.get(g, 1.0) for g, c in _grams(text).items()})
    scored = [(sum(w * v.get(g, 0.0) for g, w in q.items()), r) for r, v in zip(rows, vecs)]
    scored = [x for x in scored if x[0] >= min_sim]
    scored.sort(key=lambda x: -x[0])
    return scored[:k]

def few_shot(text):
    ex = similar(text)
    if not ex:
        return ""
    lines = [f'- "{r["text"]}" -> {json.dumps(r["actions"], ensure_ascii=False)}' for _, r in ex]
    return ("\nHow this user phrased similar requests before, and what they meant (map the new request the same way "
            "when it means the same thing; change the arguments to fit the new request):\n" + "\n".join(lines))
