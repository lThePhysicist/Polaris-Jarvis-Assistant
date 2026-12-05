import logging
import subprocess
import time
from polaris.skills.keyinput import Controller
from polaris.skills import winutil
from polaris.skills.base import Skill, Result

log = logging.getLogger("polaris.claude")

class AskClaude(Skill):
    name = "claude.ask"
    description = "Open the Claude desktop app and type a message into it (it is NOT sent; the user is asked first)"
    risk = "low"
    slow = True
    params = {"message": "the message to type into Claude"}

    def __init__(self, index, on_stage):
        self.index, self.on_stage = index, on_stage

    def _find(self):
        for hwnd, title, pid in winutil.list_windows():
            if winutil.proc_base(pid) == "claude" and title.strip():
                return hwnd
        return None

    def run(self, args):
        msg = (args.get("message") or "").strip()
        if not msg:
            return Result(False, "What should I say to Claude?")
        self.on_stage(False)                                   # don't let the full-screen stage cover Claude
        time.sleep(0.6)
        hwnd = self._find()
        if not hwnd:
            hit = self.index.match("claude")
            if not hit:
                return Result(False, "I couldn't find the Claude app.")
            OpenApp._launch(None, hit[1])
            for _ in range(40):
                time.sleep(0.25)
                hwnd = self._find()
                if hwnd:
                    break
            time.sleep(1.5)                                    # wait for the UI to be ready
        if not hwnd:
            return Result(False, "Claude didn't open in time.")
        if not winutil.focus(hwnd):
            return Result(False, "I couldn't bring Claude to the front.")
        time.sleep(0.6)
        Controller().type(msg)
        return Result(True, "I typed it into Claude.",
                      followup={"prompt": "Shall I send it?", "skill": "desktop.hotkey", "args": {"keys": "enter"}})