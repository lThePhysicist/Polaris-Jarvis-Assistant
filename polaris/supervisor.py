"""Keeps Jarvis alive: starts it, restarts it when it crashes, and restarts it when its code changes
(so after an update 'Hey Jarvis' works right away). Quitting Jarvis on purpose (tray / Ctrl+Shift+F12)
stops the supervisor too.   Run:  pythonw -m polaris.supervisor   (Linux: ./run.sh supervisor or autostart.sh)"""
import ctypes
import logging
import os
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "polaris")
LOG = os.path.join(os.path.expanduser("~"), ".jarvis_cache", "supervisor.log")
WATCH_EXT = (".py", ".html")
QUIT_MARK = os.path.join(os.path.expanduser("~"), ".jarvis_cache", "user_quit")   # written by Jarvis when YOU quit it

def _snapshot():
    out = {}
    for d, dirs, files in os.walk(PKG):
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        for f in files:
            if f.endswith(WATCH_EXT):
                p = os.path.join(d, f)
                try:
                    out[p] = os.path.getmtime(p)
                except OSError:
                    pass
    return out

def _start():
    try:
        os.remove(QUIT_MARK)
    except OSError:
        pass
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen([sys.executable, "-m", "polaris"], cwd=ROOT, creationflags=flags)

def _stop(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(8)
        except subprocess.TimeoutExpired:
            proc.kill()

def main():
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s supervisor: %(message)s",
                        handlers=[RotatingFileHandler(LOG, maxBytes=500_000, backupCount=1, encoding="utf-8")])
    if sys.platform == "win32":
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _mutex = k32.CreateMutexW(None, False, "Local\\PolarisJarvisSupervisor")      # noqa: F841 (kept alive)
        if ctypes.get_last_error() == 183:
            logging.info("already running")
            return
    else:                                                    # Linux: an flock on a lock file (freed when we exit)
        import fcntl
        global _LOCK_FH
        _LOCK_FH = open(os.path.join(os.path.dirname(LOG), "supervisor.lock"), "w")
        try:
            fcntl.flock(_LOCK_FH, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            logging.info("already running")
            return
    snap, proc, crashes, started = _snapshot(), _start(), 0, time.time()
    logging.info("Jarvis started (pid %s)", proc.pid)
    while True:
        time.sleep(2)
        code = proc.poll()
        if code is not None:
            if os.path.exists(QUIT_MARK):
                logging.info("Jarvis was quit by the user; supervisor stops")
                return
            crashes = crashes + 1 if time.time() - started < 60 else 1
            wait = min(60, 3 * crashes)
            logging.warning("Jarvis exited unexpectedly (code %s); restarting in %ss", code, wait)
            time.sleep(wait)
            snap, proc, started = _snapshot(), _start(), time.time()
            continue
        now = _snapshot()
        if now != snap:
            time.sleep(1.5)                          # let a multi-file update finish
            snap = _snapshot()
            logging.info("code changed; restarting Jarvis")
            _stop(proc)
            proc, started, crashes = _start(), time.time(), 0

if __name__ == "__main__":
    main()
