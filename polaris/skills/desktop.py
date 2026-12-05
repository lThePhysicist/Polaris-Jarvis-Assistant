import os
import time
from datetime import datetime
from polaris.skills.keyinput import Controller, Key
from polaris.skills.base import Skill, Result

_KB = Controller()
_MODS = {"ctrl": Key.ctrl, "control": Key.ctrl, "alt": Key.alt, "shift": Key.shift,
         "win": Key.cmd, "windows": Key.cmd, "cmd": Key.cmd}
_NAMED = {"tab": Key.tab, "enter": Key.enter, "esc": Key.esc, "escape": Key.esc, "space": Key.space,
          "backspace": Key.backspace, "delete": Key.delete, "up": Key.up, "down": Key.down,
          "left": Key.left, "right": Key.right, "home": Key.home, "end": Key.end,
          "pageup": Key.page_up, "pagedown": Key.page_down}
for _i in range(1, 13):
    _NAMED[f"f{_i}"] = getattr(Key, f"f{_i}")

class Hotkey(Skill):
    name = "desktop.hotkey"
    description = "Press a keyboard shortcut, e.g. ctrl+c, ctrl+v, alt+tab, win+d, alt+f4, ctrl+w"
    risk = "high"
    params = {"keys": "keys joined with +, e.g. ctrl+shift+t"}

    def describe(self, args):
        return f"I'll press {args.get('keys')}."

    def run(self, args):
        keys = []
        for p in [x.strip().lower() for x in args.get("keys", "").split("+") if x.strip()]:
            if p in _MODS:
                keys.append(_MODS[p])
            elif p in _NAMED:
                keys.append(_NAMED[p])
            elif len(p) == 1:
                keys.append(p)
            else:
                return Result(False, f"I don't know the key {p}.")
        if not keys:
            return Result(False, "I need some keys.")
        for k in keys:
            _KB.press(k)
        for k in reversed(keys):
            _KB.release(k)
        return Result(True, "Done.")

class TypeText(Skill):
    name = "desktop.type_text"
    description = "Type text into the window that currently has focus"
    risk = "high"
    params = {"text": "text to type"}

    def describe(self, args):
        t = args.get("text", "")
        return f"I'll type '{t[:60]}{'...' if len(t) > 60 else ''}' into the active window."

    def run(self, args):
        time.sleep(0.5)
        _KB.type(args.get("text", ""))
        return Result(True, "Typed.")

class Screenshot(Skill):
    name = "desktop.screenshot"
    description = "Take a screenshot of all screens and save it to Pictures\\Polaris"

    def describe(self, args):
        return "I'll take a screenshot."

    params = {"where": "desktop | pictures (optional; the last choice is remembered)",
              "remember": "true to make 'where' the default from now on"}

    def run(self, args):
        from polaris.skills.keyinput import grab as _grab
        where = str(args.get("where") or "").lower()
        prefs = _prefs()
        if where in ("desktop", "pictures") and str(args.get("remember", "")).lower() in ("true", "1", "yes"):
            prefs["screenshot_dir"] = where
            _save_prefs(prefs)
        where = where or prefs.get("screenshot_dir", "pictures")
        folder = _desktop() if where == "desktop" else os.path.join(os.path.expanduser("~"), "Pictures", "Polaris")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, datetime.now().strftime("screenshot_%Y%m%d_%H%M%S.png"))
        _grab(all_screens=True).save(path)
        global LAST_SHOT
        LAST_SHOT = path
        place = "on your desktop" if where == "desktop" else "in Pictures, Polaris folder"
        return Result(True, f"Screenshot saved {place}." + (" I'll save them there from now on." if args.get("remember") else ""))


LAST_SHOT = ""
_PREFS = os.path.join(os.path.expanduser("~"), ".jarvis_cache", "prefs.json")

def _prefs():
    import json
    try:
        with open(_PREFS, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}

def _save_prefs(d):
    import json
    os.makedirs(os.path.dirname(_PREFS), exist_ok=True)
    with open(_PREFS, "w", encoding="utf-8") as fh:
        json.dump(d, fh, indent=2)

def _desktop():
    """The real Desktop folder (OneDrive can move it on Windows; XDG user dir on Linux)."""
    from polaris.skills import winutil
    return winutil.desktop_dir()

def _latest_shot():
    if LAST_SHOT and os.path.isfile(LAST_SHOT):
        return LAST_SHOT
    cands = []
    for d in (os.path.join(os.path.expanduser("~"), "Pictures", "Polaris"), _desktop()):
        try:
            cands += [os.path.join(d, f) for f in os.listdir(d) if f.startswith("screenshot_") and f.endswith(".png")]
        except OSError:
            pass
    return max(cands, key=os.path.getmtime) if cands else ""

class ScreenshotInfo(Skill):
    name = "desktop.screenshot_where"
    description = "Say where the last screenshot was saved, or open its folder with the file selected (open=true)"
    risk = "none"
    params = {"open": "true to open the folder"}

    def run(self, args):
        p = _latest_shot()
        if not p:
            return Result(False, "I haven't taken a screenshot yet.")
        if str(args.get("open", "")).lower() in ("true", "1", "yes"):
            from polaris.skills import winutil
            winutil.reveal(p)
            return Result(True, "Opening the folder with your screenshot selected.")
        where = "your desktop" if os.path.dirname(p) == _desktop() else "Pictures, in the Polaris folder"
        return Result(True, f"The last one is in {where}, named {os.path.basename(p)}.")