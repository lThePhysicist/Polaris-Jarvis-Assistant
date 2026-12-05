"""Routines: 'good morning' and 'study mode' (Pomodoro, music, fewer distractions)."""
import threading
from polaris.skills.base import Skill, Result

class MorningRoutine(Skill):
    name = "routine.morning"
    description = "Morning routine: greeting, weather, today's reminders, headlines, and opens your morning apps"
    risk = "none"
    slow = True

    def __init__(self, cfg, get_skill):
        self.cfg, self.get = cfg, get_skill

    def run(self, args):
        parts, card = [], None
        b = self.get("brief.show")
        if b:
            r = b.run({})
            parts.append(r.say)
            card = r.card
        rem = self.get("reminders.list")
        if rem:
            try:
                r = rem.run({})
                if r.ok and r.say:
                    parts.append(r.say)
            except Exception:
                pass
        opened = []
        op = self.get("apps.open")
        for app in getattr(self.cfg, "MORNING_APPS", ()):
            try:
                if op.run({"name": app}).ok:
                    opened.append(app)
            except Exception:
                pass
        if opened:
            parts.append("I opened " + ", ".join(opened) + ".")
        return Result(True, " ".join(p for p in parts if p) or "Good morning.", card)

class StudyMode(Skill):
    name = "routine.study"
    description = "Study mode: Pomodoro timer (25 min focus / 5 min break), focus music, closes distracting apps; or stop it"
    risk = "none"
    params = {"on": "true or false", "minutes": "focus length (default 25)"}

    def __init__(self, cfg, get_skill, announce):
        self.cfg, self.get, self.announce = cfg, get_skill, announce
        self._timer, self._round, self._active = None, 0, False

    def _schedule(self, minutes, phase):
        if not self._active:
            return
        def fire():
            if not self._active:
                return
            if phase == "focus":
                self._round += 1
                long_break = self._round % 4 == 0
                b = 15 if long_break else 5
                self.announce(f"Pomodoro {self._round} done. Take a {b} minute break.",
                              {"kind": "stat", "title": "Break", "value": f"{b} min", "text": f"Round {self._round} complete"})
                self._schedule(b, "break")
            else:
                self.announce("Break's over. Back to focus.", {"kind": "stat", "title": "Focus", "value": f"{self._focus} min", "text": "Study mode"})
                self._schedule(self._focus, "focus")
        self._timer = threading.Timer(minutes * 60, fire)
        self._timer.daemon = True
        self._timer.start()

    def run(self, args):
        on = str(args.get("on", "true")).lower() not in ("false", "0", "off", "no")
        if not on:
            self._active = False
            if self._timer:
                self._timer.cancel()
            return Result(True, f"Study mode off. You completed {self._round} Pomodoro{'s' if self._round != 1 else ''}.")
        try:
            self._focus = max(5, min(90, int(float(args.get("minutes") or 25))))
        except ValueError:
            self._focus = 25
        self._active, self._round = True, 0
        closed = []
        close = self.get("apps.close")
        for app in getattr(self.cfg, "STUDY_CLOSE", ()):
            try:
                if close and close.run({"name": app}).ok:
                    closed.append(app)
            except Exception:
                pass
        music = self.get("spotify.play")
        try:
            if not (music and music.run({"query": self.cfg.STUDY_MUSIC, "type": "playlist"}).ok):
                yt = self.get("web.youtube_play")
                yt and yt.run({"query": self.cfg.STUDY_MUSIC + " live"})
        except Exception:
            pass
        self._schedule(self._focus, "focus")
        msg = f"Study mode on. {self._focus} minutes of focus, I'll tell you when to take a break."
        if closed:
            msg += " I closed " + ", ".join(closed) + "."
        return Result(True, msg, {"kind": "stat", "title": "Focus", "value": f"{self._focus} min", "text": "Study mode · Pomodoro"})
