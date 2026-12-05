import difflib
import logging
import time
import numpy as np
from polaris.skills.keyinput import Button, MouseController as Controller
from polaris.skills.base import Skill, Result
from polaris.skills.screen import ReadScreen

log = logging.getLogger("polaris.pointer")
_TICKS = {"bit": 3, "little": 3, "more": 5, "lot": 10, "page": 8, "top": 40, "bottom": 40}

class Scroll(Skill):
    name = "pointer.scroll"
    description = "Scroll the window under the mouse up or down (a bit, a lot, to the top or bottom)"
    risk = "low"
    params = {"direction": "up or down", "amount": "bit | lot | top | bottom"}

    def run(self, args):
        a = (args.get("amount") or "bit").lower()
        ticks = next((v for k, v in _TICKS.items() if k in a), 3)
        sign = 1 if (args.get("direction") or "down").lower() == "up" else -1
        m = Controller()
        for _ in range(ticks):
            m.scroll(0, sign)
            time.sleep(0.02)
        return Result(True, "")

class ClickText(Skill):
    name = "pointer.click"
    description = "Click on a button or text that is visible on the screen (found with OCR), e.g. Subscribe, Next, Play"
    risk = "high"
    slow = True
    params = {"target": "the visible text to click"}

    def __init__(self, on_stage):
        self.on_stage = on_stage

    def describe(self, args):
        return f"I'll click on '{args.get('target')}'."

    def run(self, args):
        target = (args.get("target") or "").strip().lower()
        if not target:
            return Result(False, "What should I click?")
        self.on_stage(False)
        time.sleep(0.8)
        from polaris.skills.keyinput import grab as _grab
        img = _grab()
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError:
            return Result(False, "Clicking needs rapidocr. Run: pip install rapidocr-onnxruntime")
        if ReadScreen._ocr is None:
            ReadScreen._ocr = RapidOCR()
        res, _ = ReadScreen._ocr(np.array(img.convert("RGB")))
        best, score = None, 0.0
        for box, text, _conf in (res or []):
            t = text.lower().strip()
            s = 1.0 if t == target else 0.9 if target in t else difflib.SequenceMatcher(None, target, t).ratio()
            if s > score:
                best, score = box, s
        if best is None or score < 0.7:
            return Result(False, f"I couldn't find '{target}' on the screen.")
        x = sum(p[0] for p in best) / len(best)
        y = sum(p[1] for p in best) / len(best)
        m = Controller()
        m.position = (int(x), int(y))
        time.sleep(0.15)
        m.click(Button.left, 1)
        return Result(True, "Clicked.")