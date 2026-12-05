"""What Jarvis learns by itself, kept across restarts (~/.jarvis_cache/learned.json):
- phrases: misheard phrase -> the command you meant (learned when you repeat a failed command differently)
- places:  place names you looked at on the map (so 'basic trash' -> Beşiktaş next time)"""
import json
import logging
import os
import threading
from polaris.core.text import fold, sounds_like

log = logging.getLogger("polaris.learn")
PATH = os.path.join(os.path.expanduser("~"), ".jarvis_cache", "learned.json")
_lock = threading.Lock()
_data = None

def _load():
    global _data
    if _data is None:
        try:
            with open(PATH, encoding="utf-8") as fh:
                _data = json.load(fh)
        except Exception:
            _data = {}
        _data.setdefault("phrases", {})
        _data.setdefault("places", [])
    return _data

def _save():
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(_data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, PATH)

def key(text):
    return " ".join(fold(text).split())

def phrase(text):
    with _lock:
        return _load()["phrases"].get(key(text))

def learn_phrase(heard, meant):
    k = key(heard)
    if not k or k == key(meant):
        return
    with _lock:
        _load()["phrases"][k] = meant
        _save()
    log.info("learned: '%s' means '%s'", heard, meant)

def place_alias(heard):
    with _lock:
        return _load().setdefault("aliases", {}).get(key(heard))

def learn_place_alias(heard, real):
    with _lock:
        _load().setdefault("aliases", {})[key(heard)] = real
        _save()
    log.info("learned place: '%s' is '%s'", heard, real)

def places():
    with _lock:
        return list(_load()["places"])

def learn_place(name):
    name = (name or "").strip()
    if len(name) < 3:
        return
    with _lock:
        pl = _load()["places"]
        if any(fold(p) == fold(name) for p in pl):
            return
        pl.append(name)
        del pl[:-300]
        _save()

def best_place(spoken, extra=(), threshold=0.78):
    """Known place that sounds like what was heard (learned places + vocabulary), else None."""
    best, bs = None, 0.0
    for p in list(extra) + places():
        if fold(p) == fold(spoken):
            return p
        sc = sounds_like(spoken, p)
        if sc > bs:
            best, bs = p, sc
    return best if bs >= threshold else None
