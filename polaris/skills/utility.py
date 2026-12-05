import time
import json
import logging
import os
import threading
import urllib.parse
import urllib.request
from datetime import datetime
from polaris.skills import websearch
from polaris.skills.base import Skill, Result

log = logging.getLogger("polaris.utility")

def _fmt(sec):
    sec = int(sec)
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    parts = [f"{h} hour{'s' if h != 1 else ''}"] if h else []
    if m:
        parts.append(f"{m} minute{'s' if m != 1 else ''}")
    if s and not h:
        parts.append(f"{s} second{'s' if s != 1 else ''}")
    return " ".join(parts) or "0 seconds"

class SetTimer(Skill):
    name = "timer.set"
    description = "Set a timer or reminder; speaks when the time is up"
    risk = "low"
    params = {"seconds": "duration in seconds", "label": "what it is for (optional)"}

    def __init__(self, announce):
        self.announce = announce

    def run(self, args):
        try:
            sec = float(args.get("seconds"))
        except (TypeError, ValueError):
            return Result(False, "How long should the timer be?")
        label = (args.get("label") or "").strip()
        text = f"Time is up. {label}".strip() if not label else f"Reminder: {label}."
        due = time.strftime("%H:%M", time.localtime(time.time() + sec))
        card = {"kind": "stat", "title": "Timer", "value": due, "text": label or "Time is up"}
        if label:                                              # named reminders also go to the phone
            due_ts = time.time() + sec
            threading.Thread(target=lambda: _cloud().add_reminder(label, due_ts), daemon=True).start()
        t = threading.Timer(sec, lambda: self.announce(text, card))
        t.daemon = True
        t.start()
        return Result(True, f"Timer set for {_fmt(sec)}." if not label else f"Okay, I'll remind you in {_fmt(sec)}.")

def _cloud():
    from polaris.cloud import CLOUD
    return CLOUD

class ListReminders(Skill):
    name = "reminders.list"
    description = "Read the reminders for the next 24 hours (from PC and phone)"
    risk = "none"

    def run(self, args):
        c = _cloud()
        if not c.enabled:
            return Result(False, "The cloud isn't connected yet.")
        items = c.upcoming_reminders(24)
        if not items:
            return Result(True, "You have no reminders for the next 24 hours.")
        lines = []
        for r in items[:6]:
            t = datetime.fromisoformat(r["due_at"].replace("Z", "+00:00")).astimezone().strftime("%H:%M")
            lines.append(f"{t} {r['text']}")
        say = f"You have {len(items)} reminder{'s' if len(items) > 1 else ''}. " + ". ".join(lines[:3]) + "."
        return Result(True, say, {"kind": "info", "title": "Reminders", "text": "\n".join(lines)})

class Forget(Skill):
    name = "memory.forget"
    description = "Forget remembered facts about something"
    risk = "low"
    params = {"about": "what to forget"}

    def describe(self, args):
        return f"I'll forget what I know about {args.get('about', 'that')}."

    def run(self, args):
        from polaris.core import memory
        n = memory.forget(args.get("about", ""))
        return Result(True, f"Done. I forgot {n} thing{'s' if n != 1 else ''}." if n else "I had nothing stored about that.")

class Recall(Skill):
    name = "memory.recall"
    description = "Tell what Jarvis remembers about the user or a topic"
    risk = "none"
    params = {"about": "topic, or empty for everything"}

    def run(self, args):
        from polaris.core import memory
        about = (args.get("about") or "").strip()
        items = memory.relevant(about, 8) if about else memory.all_facts()[-8:]
        if not items:
            return Result(True, "I don't have long-term memories about that yet.")
        return Result(True, " ".join(items[:4]), {"kind": "info", "title": "Memory", "text": "\n".join(items)})

def _notes_path():
    folder = os.path.join(os.path.expanduser("~"), "Documents", "Assistant")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "notes.txt")

class AddNote(Skill):
    name = "notes.add"
    description = "Save a short note"
    risk = "low"
    params = {"text": "the note"}

    def run(self, args):
        text = (args.get("text") or "").strip()
        if not text:
            return Result(False, "What should I note?")
        threading.Thread(target=lambda: _cloud().add_note(text), daemon=True).start()     # phone sees it too
        with open(_notes_path(), "a", encoding="utf-8") as fh:
            fh.write(f"[{datetime.now():%Y-%m-%d %H:%M}] {text}\n")
        return Result(True, "Noted.", {"kind": "answer", "title": "Note saved", "text": text})

class ReadNotes(Skill):
    name = "notes.read"
    description = "Read the latest saved notes"
    risk = "none"

    def run(self, args):
        try:
            with open(_notes_path(), encoding="utf-8") as fh:
                lines = [l.strip() for l in fh if l.strip()][-5:]
        except OSError:
            lines = []
        if not lines:
            return Result(True, "You have no notes yet.")
        spoken = " ".join(l.split("] ", 1)[-1] + "." for l in lines)
        return Result(True, f"Your latest notes. {spoken}",
                      {"kind": "answer", "title": "Notes", "text": "\n".join(lines)})

class Briefing(Skill):
    name = "brief.show"
    description = "Daily briefing: greeting, date, weather and the top news headlines"
    risk = "none"
    slow = True

    def __init__(self, cfg):
        self.city = cfg.CITY

    def _weather(self):
        try:
            url = "https://wttr.in/" + urllib.parse.quote(self.city) + "?format=j1"
            req = urllib.request.Request(url, headers={"User-Agent": "curl/8.0"})
            with urllib.request.urlopen(req, timeout=6) as r:
                d = json.loads(r.read())
            cur = d["current_condition"][0]
            return {"temp": cur["temp_C"], "desc": cur["weatherDesc"][0]["value"],
                    "area": d["nearest_area"][0]["areaName"][0]["value"]}
        except Exception as e:
            log.warning("hava durumu alınamadı: %s", e)
            return None

    def run(self, args):
        now = datetime.now()
        hello = "Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 18 else "Good evening"
        when = now.strftime("It's %I:%M %p on %A, %B %d.").replace("It's 0", "It's ")
        w = self._weather()
        wtxt = f"It's {w['temp']} degrees and {w['desc'].lower()} in {w['area']}." if w else ""
        items = websearch.news("world", 4)
        ords = ("First", "Second", "Third")
        heads = " ".join(f"{ords[i]}, {websearch.headline(it['title'])}." for i, it in enumerate(items[:3]))
        say = f"{hello}. {when} {wtxt} " + (f"Top stories. {heads}" if heads else "")
        header = f"{w['temp']}°C • {w['desc']} • {w['area']}" if w else when
        return Result(True, say.strip(), {"kind": "news", "title": "Briefing", "header": header, "items": items})