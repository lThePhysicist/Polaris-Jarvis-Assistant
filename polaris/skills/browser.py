from polaris.skills import winutil
from polaris.skills.base import Skill, Result

class CloseTabs(Skill):
    name = "browser.close_tabs"
    description = "Close open browser tabs whose title contains a word, for example YouTube"
    risk = "high"
    params = {"match": "word that appears in the tab title, e.g. YouTube"}

    def describe(self, args):
        return f"I'll close the {args.get('match')} tabs."

    def run(self, args):
        match = args.get("match", "").strip()
        n = winutil.close_tabs(match)
        if not n:
            return Result(False, f"I couldn't find any {match} tabs open.")
        return Result(True, f"Closed {n} {match} tab{'s' if n != 1 else ''}.")