import base64
import io
import logging
import time
import numpy as np
from polaris.skills.base import Skill, Result

log = logging.getLogger("polaris.screen")

class ReadScreen(Skill):
    name = "screen.read"
    description = "Look at the screen (OCR): summarize what is on it (mode=summary) or read the text aloud (mode=read)"
    risk = "low"
    slow = True
    params = {"mode": "summary or read"}
    _ocr = None

    def __init__(self, llm, on_stage):
        self.llm, self.on_stage = llm, on_stage

    def run(self, args):
        mode = (args.get("mode") or "summary").lower()
        self.on_stage(False)                                   # keep the stage out of its own screenshot
        time.sleep(0.9)
        from polaris.skills.keyinput import grab as _grab
        img = _grab()
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError:
            return Result(False, "Screen reading needs rapidocr. Run: pip install rapidocr-onnxruntime")
        if ReadScreen._ocr is None:
            ReadScreen._ocr = RapidOCR()
        res, _ = ReadScreen._ocr(np.array(img.convert("RGB")))
        text = "\n".join(r[1] for r in (res or []))[:3000]
        if not text.strip():
            return Result(False, "I couldn't read any text on the screen.")

        spoken = text[:600]
        if mode == "summary" and self.llm.available():
            try:
                spoken = self.llm.chat(
                    [{"role": "system", "content": "Summarize in 2 or 3 short sentences what this screen shows. "
                                                   "The text comes from OCR and may be messy."},
                     {"role": "user", "content": text[:2500]}], temperature=0.2, num_predict=140)
            except Exception as e:
                log.warning("özet alınamadı: %s", e)
        thumb = img.copy()
        thumb.thumbnail((640, 400))
        buf = io.BytesIO()
        thumb.convert("RGB").save(buf, "JPEG", quality=75)
        data = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        card = {"kind": "answer", "title": "Screen", "text": spoken, "images": [{"src": data, "title": "screen"}]}
        return Result(True, spoken, card)