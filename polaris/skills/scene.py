"""Scene analysis: "analyze this photo" / "what's in this picture" / "find the faces".
Looks at the photo you have open (the foreground window) or the whole screen, with the local vision model
(qwen2.5vl): objects, people, animals, places and visible text, each with a numbered box on the stage.
Then "research number 3" looks one of them up: products/plants/animals/landmarks get identified and researched.

Privacy by design: people are described only by appearance. Jarvis never tries to identify a person from their
face, never sends a face to any online service, and never searches people. The only name it will mention is one
that is already written on the screen next to the person (caption, name tag, video title), read via OCR."""
import base64
import io
import json
import logging
import os
import re
import time
import numpy as np
from polaris.skills.base import Result, Skill

log = logging.getLogger("polaris.scene")
CACHE = os.path.join(os.path.expanduser("~"), ".jarvis_cache", "scene")
_KINDS = ("object", "person", "animal", "text", "place", "face")

_PROMPT = (
    "Detect the main objects and every person in this image. Reply ONLY with JSON like this example:\n"
    '{"items":[{"label":"coffee mug","kind":"object","bbox_2d":[412,300,505,410],"desc":"white ceramic mug on the desk"},'
    '{"label":"person","kind":"person","bbox_2d":[60,40,380,560],"desc":"man in a grey hoodie, looking at the camera"}],'
    '"scene":"<one sentence about THIS image>"}\n'
    "kind is one of: object, person, animal, text, place. bbox_2d is [x1,y1,x2,y2] in pixels of this {W}x{H} image. "
    "List every distinct visible thing, not only people: devices, vehicles, furniture, food, clothes items, animals, "
    "plants, buildings, logos, pictures inside the picture. Up to 10 items, most important first, desc max 8 words. "
    "Describe people only by their appearance, clothes and what they do; "
    "never guess who a person is.")
_FACES = (" Also add one item with kind \"face\" for every visible human face (its box around the face only).")

_IDENTIFY = (
    "This is a crop of one {kind} from a photo ({label}: {desc}). Identify it as precisely as you can: brand and model "
    "for products, species for plants/animals, name for landmarks/buildings/places, title for book/film covers. "
    'Reply ONLY JSON {{"name": "<most specific name, or empty if unsure>", "query": "<a good web search query>", '
    '"facts": "<one or two sentences about what it is>", "confidence": "high|medium|low"}}')
_PERSON = (
    "This image shows ONE person (other people may be cut off at the edges: ignore them and anything they hold). "
    "Describe only this person, in this order: 1) approximate age range (like 'in their 20s' or 'around 40-50'; "
    "'hard to tell' if the face is too small); 2) mood and body language: facial expression, posture, pace and how they "
    "seem to feel (e.g. relaxed, in a hurry, confident, thoughtful, tired, cheerful) and what gives that impression; "
    "3) clothing style and colours (glasses, hat, suit, hoodie...); 4) what THIS person is doing and holding - only "
    "things in their own hands. Answer as three or four plain spoken sentences: no numbers, lists, headings or markdown. "
    "Never guess who the person is, their name, ethnicity, nationality or religion.")


# ---------------- capture ----------------
def _foreground_rect():
    from polaris.skills import winutil
    return winutil.foreground_rect()

import threading
VLM_LOCK = threading.Lock()  # one vision-model call at a time: a background scene pass + "research face 5" together
                             # took 45 s + 33 s and froze Jarvis (one 4 GB GPU, half the model on the CPU)
HIDE_OVERLAY = None          # set by app.py: bridge.overlay_hide.emit (the small Jarvis panel covered people)
_BROWSER = re.compile(r"\b(?:Edge|Chrome|Firefox|Opera|Brave)\b", re.I)

def _autocrop(img):
    """Cut uniform borders (the dark letterbox around a photo opened in a browser / viewer)."""
    import numpy as np
    a = np.asarray(img.convert("L"), dtype=np.int16)
    if a.size == 0:
        return img
    bg = int(np.median(np.concatenate([a[0], a[-1], a[:, 0], a[:, -1]])))
    busy = np.abs(a - bg) > 18
    rows, cols = np.where(busy.mean(1) > 0.02)[0], np.where(busy.mean(0) > 0.02)[0]
    if len(rows) < 20 or len(cols) < 20:
        return img
    y1, y2, x1, x2 = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
    if (y2 - y1) * (x2 - x1) < 0.15 * a.size:
        return img
    return img.crop((int(x1), int(y1), int(x2), int(y2)))

def _browser_chrome(img):
    """Tabs + address bar of a browser window: the first ~10 % rows that are mostly flat UI colours."""
    import numpy as np
    a = np.asarray(img.convert("L"), dtype=np.int16)
    h = a.shape[0]
    limit = min(int(h * 0.16), 220)
    best = 0
    for y in range(limit):                               # last row of the toolbar = a long, flat horizontal line
        row = a[y]
        if np.abs(row - np.median(row)).mean() < 4 and y > 40:
            best = y
    return img.crop((0, best + 1, img.width, h)) if best else img

def capture(source="window", path=""):
    """-> (PIL image, label). source: window (the photo you have open) | screen | file path.
    The Jarvis panel is hidden for the shot; browser tabs/address bar and dark letterbox borders are cut off."""
    from PIL import Image
    from polaris.skills.keyinput import grab as _grab
    if path and os.path.isfile(path):
        return Image.open(path).convert("RGB"), os.path.basename(path)
    if HIDE_OVERLAY:
        HIDE_OVERLAY(True)
        time.sleep(0.35)
    try:
        if source == "window":
            rect, title = _foreground_rect()
            if rect and rect[2] - rect[0] > 200 and rect[3] - rect[1] > 150 and not re.search(r"\bStage\b", title):
                img = _grab(bbox=rect, all_screens=True).convert("RGB")
                if _BROWSER.search(title):
                    img = _browser_chrome(img)
                return _autocrop(img), re.sub(r"\s+-\s+(?:Kişisel|Personal|Profile.*?)?\s*-?\s*Microsoft.*$", "", title) or "window"
        return _grab(all_screens=False).convert("RGB"), "screen"
    finally:
        if HIDE_OVERLAY:
            HIDE_OVERLAY(False)

def _fit(img, side=896):
    """Ollama's qwen2.5vl rescales every image to ~side*side pixels on a 28 px grid and answers boxes in THAT
    space (measured: 728x420 -> x1.66, 448x448 -> x2.0). Send exactly that size, then its boxes are ours."""
    w, h = img.size
    k = (side * side / float(w * h)) ** 0.5
    W, H = max(28, round(w * k / 28) * 28), max(28, round(h * k / 28) * 28)
    return img.resize((W, H))

def _b64(img, q=88):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=q)
    return base64.b64encode(buf.getvalue()).decode("ascii")

def data_uri(img, side=1280, q=80):
    """A local file:/// URL in ~/.jarvis_cache/scene/stage/ (not base64): a 600 KB base64 string pushed through
    runJavaScript froze the stage 250-350 ms; a file is decoded by the browser off the main thread."""
    im = img.copy()
    im.thumbnail((side, side))
    d = os.path.join(CACHE, "stage")
    os.makedirs(d, exist_ok=True)
    try:                                                  # keep the folder small: only the last 30 images
        old = sorted((os.path.join(d, f) for f in os.listdir(d)), key=os.path.getmtime)[:-30]
        for f in old:
            os.remove(f)
    except OSError:
        pass
    path = os.path.join(d, f"v{int(time.time() * 1000)}_{id(im) % 10000}.jpg")
    im.convert("RGB").save(path, "JPEG", quality=q)
    return "file:///" + path.replace("\\", "/").lstrip("/")      # C:/... on Windows, home/... on Linux (no 4th slash)


def free_vram(llm):
    """4 GB GPU: Whisper + qwen3 text model + qwen2.5vl don't fit together, the vision model then runs half on CPU
    (measured 52 % CPU, ~60 s). Unload the text model first (Ollama reloads it on the next command)."""
    try:
        import urllib.request
        body = json.dumps({"model": llm.model, "keep_alive": 0}).encode()
        req = urllib.request.Request(llm.url + "/api/generate", data=body,
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()
    except Exception as e:
        log.info("couldn't unload the text model: %s", e)


# ---------------- analysis ----------------
def _json(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        return json.loads(m.group(0)) if m else {}
    except ValueError:
        return {}

def _ocr(img):
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        return []
    if not hasattr(_ocr, "eng"):
        _ocr.eng = RapidOCR(intra_op_num_threads=max(2, (os.cpu_count() or 4) // 3), inter_op_num_threads=1)   # leave CPU for the stage
    import numpy as np
    res, _ = _ocr.eng(np.array(img))
    out = []
    for box, txt, conf in res or []:
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        if conf > 0.6 and len(txt.strip()) >= 2:
            out.append({"text": txt.strip(), "box": [min(xs), min(ys), max(xs), max(ys)]})
    return out

def analyze(llm, img, faces=False):
    small = _fit(img)
    W, H = small.size
    prompt = _PROMPT.replace("{W}", str(W)).replace("{H}", str(H)) + (_FACES if faces else "")
    out = llm.chat([{"role": "user", "content": prompt, "images": [_b64(small)]}], json_mode=True,
                   num_predict=650, model=llm.vision_model, temperature=0.1)
    data = _json(out)
    items = []
    for it in data.get("items") or []:
        if not isinstance(it, dict):
            continue
        b = it.get("bbox_2d") or it.get("bbox") or []
        try:
            x1, y1, x2, y2 = [float(v) for v in b[:4]]
        except (TypeError, ValueError):
            continue
        sx = max(W, x2)                                    # some builds answer in a larger grid: keep inside
        sy = max(H, y2)
        box = [max(0.0, x1 / sx), max(0.0, y1 / sy), min(1.0, x2 / sx), min(1.0, y2 / sy)]   # normalised 0..1
        if box[2] - box[0] < 0.01 or box[3] - box[1] < 0.01:
            continue
        kind = str(it.get("kind") or "object").lower()
        kind = kind if kind in _KINDS else "object"
        label = str(it.get("label") or kind).strip()[:40]
        if kind in ("person", "face"):
            label = "face" if kind == "face" else "person"   # never a name from the model
        items.append({"label": label, "kind": kind, "box": [round(v, 4) for v in box],
                      "desc": str(it.get("desc") or "").strip()[:120]})
    keep = []                                               # the small model sometimes repeats an item
    for it in items:
        same = [k for k in keep if k["label"] == it["label"]]
        if it["kind"] not in ("person", "face") and len(same) >= 2:
            continue
        if not any(k["kind"] == it["kind"] and _iou(k["box"], it["box"]) > 0.6 for k in keep):
            keep.append(it)
    return keep[:14], str(data.get("scene") or "").strip()[:200]

def _iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0

_ENRICH = (
    "Look at this image. The people, faces, cars and common objects are already counted by another tool. "
    "Reply ONLY with short JSON: "
    '{{"scene": "<one sentence: what and where this is>", "things": [{{"label": "<thing>", "bbox_2d": [x1,y1,x2,y2]}}]}} '
    "with at most 6 things that are NOT people: buildings, landmarks, signs, logos, shop fronts, monuments, "
    "vehicles types, nature. Coordinates in pixels of this {W}x{H} image.")

def enrich(llm, img):
    """Scene sentence + up to 6 things outside the detector's 80 classes. Short answer so it can't be cut off
    mid-JSON (the long item list on a crowd photo hit the token limit and nothing parsed)."""
    small = _fit(img)
    W, H = small.size
    out = llm.chat([{"role": "user", "content": _ENRICH.format(W=W, H=H), "images": [_b64(small)]}],
                   json_mode=True, num_predict=380, model=llm.vision_model, temperature=0.1)
    d = _json(out)
    scene = str(d.get("scene") or "").strip()
    if not scene:                                            # cut-off JSON: still rescue the sentence
        m = re.search(r'"scene"\s*:\s*"([^"]{5,200})', out or "")
        scene = m.group(1) if m else ""
    items = []
    for t in d.get("things") or []:
        try:
            x1, y1, x2, y2 = [float(v) for v in t.get("bbox_2d", [])[:4]]
        except (TypeError, ValueError, AttributeError):
            continue
        box = [max(0.0, x1 / W), max(0.0, y1 / H), min(1.0, x2 / W), min(1.0, y2 / H)]
        lab = str(t.get("label") or "").strip()[:40]
        if lab and box[2] - box[0] > 0.01 and box[3] - box[1] > 0.01:
            items.append({"label": lab, "kind": "place" if re.search(r"build|tower|landmark|monument|church|bridge|street|square", lab, re.I)
                          else "object", "box": [round(v, 4) for v in box], "desc": ""})
    return items[:6], scene[:200]

_NUM = {"one": 1, "won": 1, "wan": 1, "wall": 1, "first": 1, "two": 2, "to": 2, "too": 2, "second": 2,
        "three": 3, "tree": 3, "free": 3, "third": 3, "four": 4, "for": 4, "fore": 4, "fourth": 4, "five": 5,
        "fifth": 5, "six": 6, "sex": 6, "sixth": 6, "seven": 7, "eight": 8, "ate": 8, "nine": 9, "ten": 10,
        "eleven": 11, "twelve": 12, "mine": 9, "nein": 9, "night": 9, "tin": 10, "then": 10}
# not "stage": "stage 6" is the user's command to switch stage cards (goto), never a misheard face
_FACEISH = {"face", "faces", "phase", "fase", "faze", "faith", "fays"}

def parse_ref(text, items):
    """'face one', 'Stage 6' (misheard face 6), 'backpack wall' (misheard backpack one), 'the second car'
    -> an existing tag like 'face 6' / 'backpack 1', or None."""
    from polaris.core.text import fold, sounds_like
    words = re.findall(r"[a-z0-9]+", fold(text))
    words = [w for w in words if w not in ("the", "a", "an", "number", "no", "please", "jarvis")]
    if not words:
        return None
    n, label = None, []
    if words[-1].isdigit() or words[-1] in _NUM:                      # "face 2", "car three"
        n = int(words[-1]) if words[-1].isdigit() else _NUM[words[-1]]
        label = words[:-1]
    elif words[0] in _NUM and len(words) > 1:                         # "second car"
        n, label = _NUM[words[0]], words[1:]
    if n is None or not label:
        return None
    lab = " ".join(label).rstrip("s") if len(label) == 1 else " ".join(label)
    tags = {fold(i.get("tag", "")): i.get("tag", "") for i in items}
    labels = {fold(i.get("label", "")) for i in items}
    if lab in _FACEISH or label[-1] in _FACEISH:
        lab = "face"
    if lab in ("people", "persons", "man", "woman", "guy", "girl", "boy", "someone"):
        lab = "person"
    if lab not in labels:                                             # misheard label: closest one that exists
        best = max(labels, key=lambda l: sounds_like(l, lab), default="")
        if not best or sounds_like(best, lab) < 0.55:
            return None
        lab = best
    return tags.get(f"{lab} {n}")

def enhance(img, min_side=448):
    """Make a small crop easier to read for the vision model: Lanczos upscale (screen photos are often ~540 px, a
    person is then ~60 px wide), CLAHE on luminance (dark street / night shots) and a mild unsharp mask.
    Super-resolution nets (FSRCNN) don't load in this OpenCV build (DepthToSpace), and this is ~5 ms."""
    import cv2
    from PIL import Image
    a = np.asarray(img.convert("RGB"))
    h, w = a.shape[:2]
    k = max(1.0, min(4.0, min_side / max(1, min(h, w))))
    if k > 1.01:
        a = cv2.resize(a, (int(w * k), int(h * k)), interpolation=cv2.INTER_LANCZOS4)
    lab = cv2.cvtColor(a, cv2.COLOR_RGB2LAB)
    lab[:, :, 0] = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(lab[:, :, 0])
    a = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
    blur = cv2.GaussianBlur(a, (0, 0), 1.2 * k)
    a = cv2.addWeighted(a, 1.6, blur, -0.6, 0)
    return Image.fromarray(a)

LESSONS = os.path.join(os.path.expanduser("~"), ".jarvis_cache", "vision_lessons.jsonl")

def add_lesson(text):
    """A correction the user gave ("no, he is not holding a bike"): kept and shown to the model next time."""
    os.makedirs(os.path.dirname(LESSONS), exist_ok=True)
    with open(LESSONS, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M"), "text": text[:200]}, ensure_ascii=False) + "\n")

def lessons(n=6):
    try:
        with open(LESSONS, encoding="utf-8") as fh:
            rows = [json.loads(l)["text"] for l in fh if l.strip()]
    except (OSError, ValueError):
        return ""
    if not rows:
        return ""
    return ("Mistakes you made before that the user corrected (do not repeat them):\n"
            + "\n".join("- " + r for r in rows[-n:]) + "\n")

def zoom_crop(img, box, kind):
    """-> (crop for the vision model, enlarged view for the stage with the box drawn on it).
    A far-away face is ~15 px: take a square of at least 160 px (head and shoulders, 3x the face) and upscale."""
    from PIL import Image, ImageDraw
    W, H = img.size
    x1, y1, x2, y2 = box[0] * W, box[1] * H, box[2] * W, box[3] * H
    cx, cy, bw, bh = (x1 + x2) / 2, (y1 + y2) / 2, x2 - x1, y2 - y1
    k = 3.0 if kind == "face" else 1.3
    side = max(160.0, max(bw, bh) * k)
    sx1, sy1 = max(0.0, min(W - side, cx - side / 2)), max(0.0, min(H - side, cy - side / 2))
    sx2, sy2 = min(float(W), sx1 + side), min(float(H), sy1 + side)
    crop = img.crop((int(sx1), int(sy1), int(sx2), int(sy2)))
    scale = max(1.0, 480.0 / max(1, max(crop.size)))
    view = crop.resize((int(crop.width * scale), int(crop.height * scale)), Image.LANCZOS) if scale > 1 else crop.copy()
    if kind == "person":
        # the vision model gets ONLY this person: a square crop also showed the man behind pushing a bike and the
        # model gave the bike to the wrong person. Tight box + 6 % margin; on the stage the rest is dimmed.
        px, py = bw * 0.06, bh * 0.06
        crop = img.crop((int(max(0, x1 - px)), int(max(0, y1 - py)), int(min(W, x2 + px)), int(min(H, y2 + py))))
        from PIL import ImageEnhance
        dim = ImageEnhance.Brightness(view).enhance(0.35)
        bx = [int((x1 - sx1) * scale), int((y1 - sy1) * scale), int((x2 - sx1) * scale), int((y2 - sy1) * scale)]
        dim.paste(view.crop(bx), bx[:2])
        view = dim
    d = ImageDraw.Draw(view)
    d.rectangle([(x1 - sx1) * scale, (y1 - sy1) * scale, (x2 - sx1) * scale, (y2 - sy1) * scale],
                outline=(255, 209, 102) if kind in ("face", "person") else (80, 200, 255), width=3)
    return crop, view

def caption_near(ocr, box, img_size):
    """Text written right next to a person (caption, name tag): the only way Jarvis names anyone."""
    W, H = img_size
    x1, y1, x2, y2 = box[0] * W, box[1] * H, box[2] * W, box[3] * H
    bw, bh = x2 - x1, y2 - y1
    if bw < 24 or bh < 24:                      # tiny faces in a crowd: any nearby text is a sign, not a caption
        return ""
    near = []
    for o in ocr:                               # a caption sits just under (or right next to) the person/face
        bx1, by1, bx2, by2 = o["box"]
        cx, th = (bx1 + bx2) / 2, by2 - by1
        if x1 - 0.6 * bw <= cx <= x2 + 0.6 * bw and y2 - 0.2 * bh <= by1 <= y2 + 1.5 * bh and th <= bh:
            near.append(o["text"])
    return " | ".join(near[:3])[:120]


# ---------------- skills ----------------
class AnalyzeScene(Skill):
    name = "vision.analyze"
    description = ("Analyze the photo/picture that is open (or the screen): list the objects, people, animals and text in it "
                   "with numbered boxes on the stage. People are only described, never identified.")
    risk = "low"
    slow = True
    params = {"source": "window (the open photo, default) | screen", "path": "an image file instead", "faces": "true to also mark faces"}

    def __init__(self, llm, ctx, on_stage, show=None):
        self.llm, self.ctx, self.on_stage, self.show = llm, ctx, on_stage, show

    def run(self, args):
        """Fast path first (~1-5 s, CPU): YOLOX objects/people + YuNet faces + OCR -> counts, numbered boxes.
        Then, in the background, the slow vision model adds a scene sentence and things the detector has no class
        for (buildings, awnings, signs...) and the card updates itself."""
        from polaris.skills import detect
        import numpy as np
        if not detect.available():
            return Result(False, "My detector models are missing in models\\vision.")
        self.on_stage(False)                                  # don't photograph the stage itself
        time.sleep(0.8)
        img, label = capture(args.get("source") or "window", args.get("path") or "")
        if not args.get("path"):
            self.on_stage(True)                               # shot taken: bring the stage back, the card lands there
        rgb = np.array(img)
        W, H = img.size
        t0 = time.time()
        obj = detect.objects_tiled(rgb)
        fcs = detect.faces_tiled(rgb)
        people = [b for l, _, b in obj if l == "person"]
        def _on_person(fb):                                  # a face must sit on a person (or be a confident big
            cx, cy = (fb[0] + fb[2]) / 2, (fb[1] + fb[3]) / 2   # face, e.g. a portrait / billboard): drops the
            return any(p[0] <= cx <= p[2] and p[1] <= cy <= p[1] + (p[3] - p[1]) * 0.5 for p in people)   # building/sign hits
        fcs = [(s, b) for s, b in fcs if _on_person(b) or (s >= 0.85 and b[2] - b[0] >= 40)]
        log.info("scene %.1fs: %d objects, %d faces (%s)", time.time() - t0, len(obj), len(fcs), label)
        nb = lambda b: [round(float(b[0]) / W, 4), round(float(b[1]) / H, 4), round(float(b[2]) / W, 4), round(float(b[3]) / H, 4)]
        # people numbered nearest (largest) first, so "Person 1" is the one you notice first
        per = sorted([o for o in obj if o[0] == "person"], key=lambda o: -(o[2][2] - o[2][0]) * (o[2][3] - o[2][1]))
        obj = per + [o for o in obj if o[0] != "person"]
        attrs = []
        from polaris.skills import scene_analysis as sa
        if sa.available() and per:
            t1 = time.time()
            attrs = sa.describe_people(rgb, [o[2] for o in per], [b for _, b in fcs], obj)
            log.info("people attributes %.2fs for %d people", time.time() - t1, len(per))
        face_of = {a["face"]: k for k, a in enumerate(attrs) if a.get("face") is not None}
        items, count = [], {}
        for i, (s, b) in enumerate(fcs):
            k = face_of.get(i)
            items.append({"label": "face", "kind": "face", "tag": f"face {i + 1}", "box": nb(b), "score": round(float(s), 2),
                          "desc": sa.label_for(k + 1, attrs[k]) if k is not None else "", "person": f"person {k + 1}" if k is not None else ""})
        for lab, s, b in obj:
            count[lab] = count.get(lab, 0) + 1
            kind = "person" if lab == "person" else "animal" if lab in detect.ANIMALS else "object"
            it = {"label": lab, "kind": kind, "tag": f"{lab} {count[lab]}", "box": nb(b), "score": round(float(s), 2), "desc": ""}
            if kind == "person" and count[lab] - 1 < len(attrs):
                a = attrs[count[lab] - 1]
                it["desc"] = sa.label_for(count[lab], a)
                it["attrs"] = {k: a[k] for k in ("age", "emotion", "top", "doing", "pose") if a.get(k)}
                if a.get("face") is not None:
                    it["face"] = f"face {a['face'] + 1}"
            items.append(it)
        for n, it in enumerate(items):
            it["n"] = n + 1
        os.makedirs(CACHE, exist_ok=True)
        path = os.path.join(CACHE, "last.jpg")
        img.save(path, "JPEG", quality=92)
        cid = f"scene:{int(time.time() * 1000)}"
        self.ctx.last_scene = {"t": time.time(), "path": path, "items": items, "scene": "", "id": cid, "text": ""}
        card = {"kind": "scene", "id": cid, "title": f"Analysis // {label[:50]}", "image": data_uri(img, 1600, 80),
                "scene": "", "items": items,
                "counts": {"person": count.get("person", 0), "face": len(fcs), **{k: v for k, v in count.items() if k != "person"}}}
        self.ctx.last_scene["card"] = card                  # "describe the scene" enriches this card later
        if self.show:
            threading.Thread(target=self._enrich, args=(img, card), daemon=True).start()   # OCR captions only
        if not items:
            return Result(True, "I don't see any people or common objects. I'm asking my vision model what it shows.", card)
        people, nf = count.get("person", 0), len(fcs)
        parts = []
        if people:
            parts.append(f"{people} {'person' if people == 1 else 'people'}")
        if nf:
            parts.append(f"{nf} face{'s' if nf != 1 else ''}")
        others = sorted(((v, k) for k, v in count.items() if k != "person"), reverse=True)[:5]
        parts += [f"{v} {k}{'s' if v > 1 and not k.endswith('s') else ''}" for v, k in others]
        ex = "face 1" if nf else (f"{others[0][1]} 1" if others else "person 1")
        near = [i["desc"] for i in items if i["kind"] == "person" and ":" in i.get("desc", "")][:2]
        say = ("I see " + ", ".join(parts) + ". " + "".join(d + ". " for d in near)
               + f"Say zoom {ex}, research {ex}, or any label on the screen.")
        return Result(True, say, card)

    def _enrich(self, img, card, vlm=False):
        """Background: scene sentence + things outside the 80 detector classes, then update the card in place."""
        try:                                                 # captions (text under a person) first: fast, CPU
            ocr = _ocr(img)
        except Exception as e:
            log.info("ocr failed: %s", e)
            ocr = []
        for it in card["items"]:
            if it["kind"] in ("person", "face"):
                cap = caption_near(ocr, it["box"], img.size)
                if cap:
                    it["caption"] = cap
        sc = getattr(self.ctx, "last_scene", None)
        if sc and sc.get("id") == card["id"]:
            sc["text"] = " ".join(o["text"] for o in ocr)[:1500]
        if not vlm:                                          # default: OCR captions only, no 1-minute vision job
            card["scene"] = ""
            self.show({k: v for k, v in card.items() if k != "image"} | {"patch": True})
            return
        if ocr:
            self.show({k: v for k, v in card.items() if k != "image"} | {"patch": True})
        extra, scene = [], ""
        if self.llm.vision_model:
            try:
                with VLM_LOCK:
                    free_vram(self.llm)
                    extra, scene = enrich(self.llm, img)
            except Exception as e:
                log.info("scene enrich failed: %s", e)
        known = {i["label"] for i in card["items"]}
        add = [e for e in extra if e["kind"] in ("object", "place", "text", "animal") and e["label"] not in known
               and e["label"] not in ("person", "people", "face", "crowd")][:8]
        n = len(card["items"])
        seen = {}
        for k, e in enumerate(add):
            seen[e["label"]] = seen.get(e["label"], 0) + 1
            e["n"] = n + k + 1
            e["tag"] = f"{e['label']} {seen[e['label']]}"          # unique, so "research advertising sign 2" works
            e["extra"] = True
        card["items"] = card["items"] + add
        card["scene"] = scene
        sc = getattr(self.ctx, "last_scene", None)
        if sc and sc.get("id") == card["id"]:
            sc["items"], sc["scene"] = card["items"], scene
        log.info("scene enriched: %s (+%d)", scene[:80], len(add))
        self.show({k: v for k, v in card.items() if k != "image"} | {"patch": True})   # no 500 KB image re-send

class ExploreItem(Skill):
    name = "vision.explore"
    description = "Look into item N of the last photo analysis: identify and research an object, animal or place; describe a person"
    risk = "low"
    slow = True
    params = {"index": "label and number from the analysis, e.g. face 2, car 3, person 5; or a plain number"}

    def __init__(self, llm, ctx, registry):
        self.llm, self.ctx, self.reg = llm, ctx, registry

    def run(self, args):
        sc = getattr(self.ctx, "last_scene", None)
        if not sc or time.time() - sc["t"] > 1800:
            return Result(False, "Ask me to analyze a photo first.")
        stage = self.reg.get("ui.stage") if self.reg else None
        if stage:                                             # the answer is a stage card: make sure it's visible
            stage.run({"visible": "true"})
        raw = str(args.get("index", "") or getattr(self.ctx, "scene_focus", "") or "1").lower()
        words = {"first": 1, "one": 1, "second": 2, "two": 2, "third": 3, "three": 3, "fourth": 4, "four": 4,
                 "fifth": 5, "five": 5, "sixth": 6, "six": 6, "seventh": 7, "seven": 7, "eighth": 8, "eight": 8}
        it = next((x for x in sc["items"] if x.get("tag", "").lower() == raw), None)       # "face 2", "car 3"
        if it is None:
            m = re.match(r"^(.*?)\s*(\d+|" + "|".join(words) + r")$", raw)
            if m and m.group(1):                               # "people 3" / "the second car"
                lab, k = m.group(1).rstrip("s").strip(), int(m.group(2)) if m.group(2).isdigit() else words[m.group(2)]
                it = next((x for x in sc["items"] if x.get("tag", "").lower() == f"{lab} {k}"), None)
        if it is None:
            n = len(sc["items"]) if raw == "last" else int(raw) if raw.isdigit() else words.get(raw, 0)
            if not 1 <= n <= len(sc["items"]):
                return Result(False, "I can't find that one. Say a label and number from the screen, like face 2.")
            it = sc["items"][n - 1]
        n = it.get("n", 0)
        self.ctx.scene_focus = it.get("tag", "")            # "how old is he?" / "analyze him" next
        if it["kind"] in ("person", "face"):
            self.ctx.scene_person = it.get("tag", "")
        from PIL import Image
        img = Image.open(sc["path"]).convert("RGB")
        W, H = img.size
        prompt = _PERSON
        if it["kind"] == "face":
            # a face alone is ~15 px and a square around it shows whoever stands in front (a woman's shoulder filled
            # the crop and her top/hair were described as the man's). Use the linked person box, or head+shoulders,
            # and mark the face with a yellow box the model is told to follow.
            pt = it.get("person")
            pb = next((x["box"] for x in sc["items"] if x.get("tag") == pt), None) if pt else None
            fx1, fy1, fx2, fy2 = it["box"]
            fw, fh = fx2 - fx1, fy2 - fy1
            # no person box (body hidden behind someone): head and neck only, so the person in front stays out
            body = pb or [max(0, fx1 - 0.8 * fw), max(0, fy1 - 0.5 * fh), min(1, fx2 + 0.8 * fw), min(1, fy2 + 1.2 * fh)]
            crop, view = zoom_crop(img, body, "person")
            from PIL import ImageDraw
            bx1, by1 = int(max(0, body[0] - (body[2] - body[0]) * 0.06) * W), int(max(0, body[1] - (body[3] - body[1]) * 0.06) * H)
            ImageDraw.Draw(crop).rectangle([fx1 * W - bx1 - 2, fy1 * H - by1 - 2, fx2 * W - bx1 + 2, fy2 * H - by1 + 2],
                                           outline=(255, 210, 0), width=max(2, crop.width // 120))
            prompt = ("Describe ONLY the person whose face is inside the yellow box; anyone else in the picture is a "
                      "different person - ignore them, their clothes and what they hold. If this person's body is hidden "
                      "behind someone in front, say so and describe only what you can see of THEM (head, hat, hair, hands). "
                      + _PERSON)
        else:
            crop, view = zoom_crop(img, it["box"], it["kind"])
        if it["kind"] in ("person", "face"):
            # ground the model: what the pose detector MEASURED for this person, plus past corrections
            ptag = it["tag"] if it["kind"] == "person" else it.get("person", "")
            pit = next((x for x in sc["items"] if x.get("tag") == ptag), None) if ptag else None
            pf = ((pit or {}).get("attrs") or {}).get("pose")
            if pf:
                from polaris.skills import pose as _pose
                prompt = ("Measured by a body-pose detector for this person (trust these over your own guesses; only "
                          "mention an object in their hands if it is listed here):\n" + _pose.as_prompt(pf) + "\n" + prompt)
            prompt = lessons() + prompt
            if args.get("correction"):
                prompt = (f"The user just corrected your previous description of this person: \"{args['correction']}\". "
                          "Treat that as true and describe them again.\n" + prompt)
        small = _fit(enhance(crop), 672)                     # upscale + local contrast + sharpen for the small model
        crop = view                                          # what the stage shows: enlarged + the box drawn on it
        if it["kind"] in ("person", "face"):                  # appearance only; never identity
            with VLM_LOCK:                                    # never two vision calls at once (they froze everything)
                desc = self.llm.chat([{"role": "user", "content": prompt, "images": [_b64(small)]}], num_predict=200,
                                     model=self.llm.vision_model, temperature=0.2).strip()
            # spoken + card text: drop "1." / "**Mood and body language**:" scaffolding the small model still adds
            desc = re.sub(r"\*\*[^*]{2,40}\*\*\s*:?\s*", "", desc)
            desc = re.sub(r"(?m)^\s*(?:\d+[.)]|[-•])\s*", "", desc)
            desc = re.sub(r"(?i)\b(?:approximate age range|mood and body language|clothing style and colou?rs|"
                          r"what this person is doing and holding)\s*:\s*", "", desc)
            desc = " ".join(desc.split())
            desc = verify(desc, pf if it["kind"] in ("person", "face") else None)
            cap = it.get("caption")
            if it.get("desc"):                                  # age range / expression / colours from the ONNX models
                desc = it["desc"] + ". " + desc
            say = desc +(f" The text next to them on screen says: {cap}." if cap else "") + \
                " I don't identify people from their faces."
            card = {"kind": "focus", "title": f"{it.get('tag', 'person')} // appearance", "text": say, "image": data_uri(crop, 900, 88),
                    "tag": it.get("tag", "")}
            return Result(True, say, card)
        with VLM_LOCK:
            out = self.llm.chat([{"role": "user", "content": _IDENTIFY.format(kind=it["kind"], label=it["label"], desc=it["desc"]),
                                  "images": [_b64(small)]}], json_mode=True, num_predict=220,
                                model=self.llm.vision_model, temperature=0.1)
        d = _json(out)
        name = str(d.get("name") or "").strip()
        query = str(d.get("query") or name or it["label"]).strip()
        facts = str(d.get("facts") or it["desc"]).strip()
        conf = str(d.get("confidence") or "low").lower()
        research = self.reg.get("research.quick")
        extra = ""
        if research and query:
            try:
                r = research.run({"topic": query})
                if r.ok and r.say:
                    extra = r.say
            except Exception as e:
                log.info("research failed: %s", e)
        guess = (f"It looks like {name}" + ("" if conf == "high" else ", but I'm not fully sure") + ". ") if name else ""
        say = (guess + facts + (" " + extra if extra else "")).strip()
        card = {"kind": "focus", "title": f"{it.get('tag', it['label'])} // {name or it['label']}", "text": say,
                "image": data_uri(crop, 900, 88), "tag": it.get("tag", ""),
                "sources": [{"title": f"Search: {query}", "url": "https://duckduckgo.com/?q=" + query.replace(" ", "+")}]}
        return Result(True, say[:600], card)


def verify(desc, pf):
    """Check the vision model's sentences against what the pose detector MEASURED ("thinking" step, no extra model
    call): drop claims of objects in the hands that nobody's wrist touches, fix sitting/standing, and add a held
    object the model forgot. (The 3B model invented a newspaper, a phone and a bike for the wrong people.)"""
    if not pf:
        return desc
    held = [h[len("holding "):] for h in pf.get("hands", []) if h.startswith("holding ")]
    nouns = {w for h in held for w in re.findall(r"[a-z]+", h.lower()) if len(w) > 2 and w not in ("the", "and")}
    nouns |= {{"bike": "bicycle", "phone": "smartphone", "bag": "handbag"}.get(n, n) for n in nouns}
    out = []
    for s in re.split(r"(?<=[.!?])\s+", desc):
        low = s.lower()
        if re.search(r"\b(?:holding|carrying|pushing|clutching|gripping|holds|carries|pushes)\b", low) \
                and not re.search(r"\bhands?\s+(?:with|together)\b|holding\s+hands", low):
            if not nouns or not any(n in low for n in nouns):
                continue                                    # an object no wrist is on: drop the claim
        posture = pf.get("posture", "")
        if posture == "standing":
            s = re.sub(r"\b(?:sitting|seated)\b", "standing", s, flags=re.I)
        elif posture == "sitting":
            s = re.sub(r"\b(?:standing|walking)\b", "sitting", s, flags=re.I)
        out.append(s)
    text = " ".join(out)
    for h in held:
        if not any(w in text.lower() for w in re.findall(r"[a-z]+", h.lower()) if len(w) > 2):
            text += f" They are holding {h}."
    for w in pf.get("with", []):
        if "holding hands" in w and "hand" not in text.lower():
            text += f" They are {w}."
    return text


class CorrectScene(Skill):
    name = "vision.correct"
    description = "The user corrects the last person/object description ('no, he isn't holding a bike'): learn it and redo"
    risk = "none"
    slow = True
    params = {"text": "the correction in the user's words"}

    def __init__(self, ctx, explore):
        self.ctx, self.explore = ctx, explore

    def run(self, args):
        text = (args.get("text") or "").strip()
        tag = getattr(self.ctx, "scene_person", "") or getattr(self.ctx, "scene_focus", "")
        if not text or not tag:
            return Result(False, "Tell me what I got wrong.")
        add_lesson(f"When describing {tag.split()[0]}s: {text}")      # kept for all future descriptions
        res = self.explore.run({"index": tag, "correction": text})
        if res.ok:
            res.say = "Thanks, I'll remember that. " + res.say
        return res


class DescribeScene(Skill):
    name = "vision.describe"
    description = "Describe the whole last analysed photo in one sentence and add landmarks/signs/buildings to it (slow)"
    risk = "none"
    slow = True

    def __init__(self, analyzer):
        self.a = analyzer

    def run(self, args):
        sc = getattr(self.a.ctx, "last_scene", None)
        if not sc or time.time() - sc["t"] > 1800 or not sc.get("card"):
            return Result(False, "Ask me to analyze a photo first.")
        if VLM_LOCK.locked():
            return Result(False, "I'm still looking at something else, one moment.")
        from PIL import Image
        card = dict(sc["card"])
        self.a._enrich(Image.open(sc["path"]).convert("RGB"), card, vlm=True)
        return Result(True, (card.get("scene") or "I couldn't describe it.").rstrip(".") + ".")
