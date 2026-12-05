import difflib
import os
from polaris.skills import winutil
from polaris.core.text import fold
from polaris.skills.base import Skill, Result

class OpenFile(Skill):
    name = "files.open"
    description = "Find a file or folder by name in Desktop, Documents or Downloads and open it"
    params = {"name": "file or folder name"}

    def describe(self, args):
        return f"I'll look for {args.get('name')} and open it."

    def run(self, args):
        q = fold(args.get("name", "")).strip()
        if not q:
            return Result(False, "I need a name.")
        home = os.path.expanduser("~")
        roots = [os.path.join(home, p) for p in ("Desktop", "Documents", "Downloads",
                                                  os.path.join("OneDrive", "Desktop"),
                                                  os.path.join("OneDrive", "Documents"))]
        best, best_score, seen = None, 0.0, 0
        for root in [r for r in roots if os.path.isdir(r)]:
            for dirpath, dirs, files in os.walk(root):
                if dirpath[len(root):].count(os.sep) >= 3:
                    dirs[:] = []
                for n in dirs + files:
                    seen += 1
                    base = fold(os.path.splitext(n)[0]).strip()
                    score = 1.0 if base == q else 0.9 if q in base else difflib.SequenceMatcher(None, q, base).ratio()
                    if score > best_score:
                        best, best_score = os.path.join(dirpath, n), score
                if seen > 30000:
                    break
        if best and best_score >= 0.75:
            winutil.open_path(best)
            return Result(True, f"Opening {os.path.basename(best)}.")
        return Result(False, "I couldn't find that.")