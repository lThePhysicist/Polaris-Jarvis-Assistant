"""PC helpers: exact volume, what's playing, lock, battery, system status."""
import os
import re
import subprocess
import sys
import psutil
from polaris.skills.keyinput import Controller, Key
from polaris.skills import winutil
from polaris.skills.base import Skill, Result

_KB = Controller()
_LINUX = sys.platform != "win32"

def _pactl(*args):
    """PulseAudio/PipeWire volume control on Linux (exact %, unlike media keys = 5 % steps in GNOME)."""
    try:
        return subprocess.run(["pactl", *args], capture_output=True, timeout=3).returncode == 0
    except Exception:
        return False

def duck_volume(steps):
    """steps < 0 lowers, > 0 raises the master volume by |steps| media-key steps (2% each).
    Returns the number of steps needed to undo it."""
    if _LINUX and _pactl("set-sink-volume", "@DEFAULT_SINK@", f"{'-' if steps < 0 else '+'}{abs(steps) * 2}%"):
        return -steps
    key = Key.media_volume_down if steps < 0 else Key.media_volume_up
    for _ in range(abs(steps)):
        _KB.tap(key)
    return -steps

class SetVolume(Skill):
    name = "media.volume"
    description = "Set the system volume to a percentage (0-100)"
    risk = "none"
    params = {"percent": "0-100"}

    def run(self, args):
        try:
            pct = max(0, min(100, int(float(str(args.get("percent", "")).strip(" %")))))
        except ValueError:
            return Result(False, "What volume should I set?")
        if _LINUX and _pactl("set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"):
            return Result(True, f"Volume {pct} percent.")
        for _ in range(50):                      # each media key step is 2%: go to 0, then up
            _KB.tap(Key.media_volume_down)
        for _ in range(round(pct / 2)):
            _KB.tap(Key.media_volume_up)
        return Result(True, f"Volume {pct} percent.")

def now_playing():
    """Reads Spotify's and the browser's window titles: no API keys needed."""
    for _, title, pid in winutil.list_windows():
        base = winutil.proc_base(pid)
        if base == "spotify" and " - " in title:
            return title.strip(), "Spotify"
        if base in winutil.BROWSERS and re.search(r" - YouTube(?: Music)?\b", title):
            t = re.sub(r"^\(\d+\)\s*", "", title)
            t = re.split(r" - YouTube", t)[0].strip()
            return t, "YouTube"
    return None, None

class NowPlaying(Skill):
    name = "media.now_playing"
    description = "Tell which song or video is playing (Spotify or YouTube)"
    risk = "none"

    def run(self, args):
        title, src = now_playing()
        if not title:
            return Result(True, "I can't see anything playing on Spotify or YouTube.")
        return Result(True, f"On {src}: {title}.")

class Privacy(Skill):
    name = "system.privacy"
    description = "Turn privacy mode on (block all internet, everything stays on this PC) or off"
    risk = "none"
    params = {"on": "true or false"}

    def run(self, args):
        from polaris.core import privacy
        on = str(args.get("on", "true")).lower() not in ("false", "0", "off", "no")
        privacy.set_private(on)
        if on:
            return Result(True, "Privacy mode on. Nothing leaves this computer now; online features are paused.")
        return Result(True, "Privacy mode off. Online features are back.")

class ScreenRecord(Skill):
    name = "system.record"
    description = "Start or stop screen recording (Windows Game Bar / GNOME screencast, saved to Videos)"
    risk = "none"
    params = {"action": "start | stop"}

    def run(self, args):
        stop = str(args.get("action", "start")).lower() == "stop"
        if _LINUX:                                                # GNOME: Ctrl+Alt+Shift+R toggles the screencast
            with _KB.pressed(Key.ctrl), _KB.pressed(Key.alt), _KB.pressed(Key.shift):
                _KB.tap("r")
            return Result(True, "Recording stopped. It's in Videos, Screencasts." if stop else
                          "Recording the screen. Say 'stop recording' when you're done.")
        with _KB.pressed(Key.cmd), _KB.pressed(Key.alt):          # Win+Alt+R toggles Game Bar recording
            _KB.tap("r")
        return Result(True, "Recording stopped. It's in Videos, Captures." if stop else
                      "Recording the screen. Say 'stop recording' when you're done.")

class LockPC(Skill):
    name = "system.lock"
    description = "Lock the computer"
    risk = "low"

    def run(self, args):
        winutil.lock_screen()
        return Result(True, "Locking the computer.")

class Battery(Skill):
    name = "system.battery"
    description = "Tell the battery level and whether it is charging"
    risk = "none"

    def run(self, args):
        b = psutil.sensors_battery()
        if b is None:
            return Result(True, "This computer has no battery, it's on mains power.")
        plugged = b.power_plugged
        if plugged is None and _LINUX:                        # psutil only knows AC/AC0; this laptop names it ADP1
            import glob
            for d in glob.glob("/sys/class/power_supply/*"):
                try:
                    if open(os.path.join(d, "type")).read().strip() == "Mains":
                        plugged = open(os.path.join(d, "online")).read().strip() == "1"
                        break
                except OSError:
                    continue
        if plugged and b.percent >= 99:
            state = "plugged in and full"
        else:
            state = "charging" if plugged else "on battery"
        left = ""
        if not plugged and b.secsleft not in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN):
            h, m = divmod(int(b.secsleft) // 60, 60)
            left = f", about {h} hours {m} minutes left" if h else f", about {m} minutes left"
        return Result(True, f"Battery is at {round(b.percent)} percent, {state}{left}.")

class SystemStatus(Skill):
    name = "system.status"
    description = "Report CPU, memory and disk usage"
    risk = "none"

    def run(self, args):
        cpu = psutil.cpu_percent(interval=0.4)
        mem = psutil.virtual_memory().percent
        root = os.path.splitdrive(os.getcwd())[0] + "\\" if not _LINUX else os.path.expanduser("~")
        disk = psutil.disk_usage(root).percent
        card = {"kind": "stat", "title": "System", "value": f"CPU {cpu:.0f}%",
                "text": f"Memory {mem:.0f}% · Disk {disk:.0f}%"}
        return Result(True, f"CPU at {cpu:.0f} percent, memory {mem:.0f} percent, disk {disk:.0f} percent full.", card)
