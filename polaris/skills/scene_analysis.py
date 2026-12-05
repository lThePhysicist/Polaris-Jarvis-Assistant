"""Per-person attributes for the photo analysis, all small ONNX models on the CPU (0 MB VRAM, ~20 ms per face):
- rough age range: NOT here (age_googlenet failed validation, see AGE_OK); the vision model gives it on research
- facial expression: FER+ (ONNX model zoo, MIT): neutral / happy / surprised / sad / angry / disgusted / afraid
- clothing colour: dominant colour of the upper body inside the person box (pixel statistics, no model)
- activity context: detected objects the person is holding/using (laptop, phone, cup, bag, bike, dog...)
Output joins the scene items, e.g. label "Person 1: about 25-32, smiling, black top, using a laptop".

Deliberately NOT estimated: identity, name, gender, ethnicity, or anything else not visible. Age and expression
are rough guesses from a few pixels and are labelled as such. Nothing leaves the computer.
Chosen over DeepFace (needs TensorFlow, CPU-only on Windows) and YOLOv8n (ultralytics = AGPL + PyTorch):
same job, a fraction of the install size, and the YOLOX-S detector we already run finds more people."""
import logging
import os
import numpy as np

log = logging.getLogger("polaris.people")
DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "models", "vision")
AGE = os.path.join(DIR, "age_googlenet.onnx")
EMO = os.path.join(DIR, "emotion-ferplus-8.onnx")
AGE_BUCKETS = ("0-2", "4-6", "8-12", "15-20", "25-32", "38-43", "48-53", "60+")
# Validated 2026-11-11 on Wikipedia portraits of known age (Thunberg 16, Yousafzai 20, Messi 35, Obama 50,
# Einstein 68): age_googlenet answered "25-32" for every one of them with every input scaling -> useless, off.
# The rough age range now comes from the vision model in "research person N" (it sees the whole person).
AGE_OK = False
EMOTIONS = ("calm", "smiling", "surprised", "sad", "angry", "disgusted", "afraid", "contemptuous")
_sess = {}

# colour names in RGB; the nearest one (in a perceptual-ish space) wins
_COLOURS = {"black": (25, 25, 28), "white": (235, 235, 235), "grey": (128, 128, 128), "red": (200, 30, 35),
            "orange": (235, 130, 30), "yellow": (235, 210, 40), "green": (40, 140, 60), "olive": (110, 115, 50),
            "blue": (40, 90, 200), "light blue": (130, 180, 230), "navy": (25, 35, 80), "purple": (120, 50, 150),
            "pink": (230, 130, 170), "brown": (110, 70, 40), "beige": (210, 190, 150)}
_HOLD = {"laptop": "using a laptop", "cell phone": "on the phone", "cup": "with a cup", "wine glass": "with a drink",
         "bottle": "with a bottle", "book": "reading", "keyboard": "typing", "mouse": "at a computer",
         "backpack": "with a backpack", "handbag": "with a bag", "suitcase": "with a suitcase", "umbrella": "with an umbrella",
         "bicycle": "with a bike", "motorcycle": "on a motorbike", "dog": "with a dog", "skateboard": "skateboarding",
         "sports ball": "playing ball", "tennis racket": "playing tennis", "pizza": "eating", "sandwich": "eating",
         "donut": "eating", "cake": "eating", "chair": "sitting", "couch": "sitting", "bench": "sitting", "tv": "watching TV"}


def available():
    return os.path.isfile(EMO)

def _s(path):
    if path not in _sess:
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = 2
        _sess[path] = ort.InferenceSession(path, so, providers=["CPUExecutionProvider"])
    return _sess[path]

def _softmax(x):
    e = np.exp(x - x.max())
    return e / e.sum()

def _face_crop(rgb, box, pad=0.25):
    h, w = rgb.shape[:2]
    x1, y1, x2, y2 = box
    bw, bh = x2 - x1, y2 - y1
    return rgb[int(max(0, y1 - pad * bh)):int(min(h, y2 + pad * bh)), int(max(0, x1 - pad * bw)):int(min(w, x2 + pad * bw))]

def age_range(rgb, box):
    import cv2
    c = _face_crop(rgb, box, 0.35)
    if c.size == 0:
        return "", 0.0
    x = cv2.resize(c[:, :, ::-1], (224, 224)).astype(np.float32) - np.array([104, 117, 123], np.float32)   # BGR, mean
    p = _s(AGE).run(None, {"input": x.transpose(2, 0, 1)[None]})[0][0]          # already a softmax
    i = int(p.argmax())
    return AGE_BUCKETS[i], float(p[i])

def expression(rgb, box):
    import cv2
    c = _face_crop(rgb, box, 0.1)
    if c.size == 0:
        return "", 0.0
    g = cv2.resize(cv2.cvtColor(c, cv2.COLOR_RGB2GRAY), (64, 64)).astype(np.float32)
    p = _softmax(_s(EMO).run(None, {"Input3": g[None, None]})[0][0])
    i = int(p.argmax())
    return EMOTIONS[i], float(p[i])

def torso_box(pbox, fbox=None, shape=None):
    """Where the upper body is. With a face: just under the chin (works for selfies/close-ups, where the person box
    is the whole frame and its 28-55 % band is the face and the ceiling). Without: the middle of the person box."""
    x1, y1, x2, y2 = pbox
    if fbox is not None:
        fx1, fy1, fx2, fy2 = fbox
        fw, fh = fx2 - fx1, fy2 - fy1
        t = [fx1 - 0.6 * fw, fy2 + 0.35 * fh, fx2 + 0.6 * fw, fy2 + 1.6 * fh]
    else:
        bw, bh = x2 - x1, y2 - y1
        t = [x1 + 0.3 * bw, y1 + 0.28 * bh, x2 - 0.3 * bw, y1 + 0.55 * bh]
    t = [max(t[0], x1), max(t[1], y1), min(t[2], x2), min(t[3], y2)]
    if shape is not None:
        t = [max(0, t[0]), max(0, t[1]), min(shape[1], t[2]), min(shape[0], t[3])]
    if fbox is not None and t[3] - t[1] < 0.15 * (fbox[3] - fbox[1]):
        # selfie: the face reaches the bottom of the frame -> shoulders are the bottom strip left/right of the chin
        H = shape[0] if shape is not None else y2
        fw = fbox[2] - fbox[0]
        t = [max(x1, fbox[0] - 0.9 * fw), max(y1, H - 0.14 * (y2 - y1)), min(x2, fbox[2] + 0.9 * fw), min(y2, H)]
    return t

def top_colour(rgb, pbox, fbox=None):
    """Upper-body colour (median of the torso pixels -> nearest colour name)."""
    x1, y1, x2, y2 = torso_box(pbox, fbox, rgb.shape)
    if x2 - x1 < 6 or y2 - y1 < 6 or pbox[2] - pbox[0] < 12 or pbox[3] - pbox[1] < 30:
        return ""
    t = rgb[int(y1):int(y2), int(x1):int(x2)]
    if t.size == 0:
        return ""
    import cv2
    hsv = cv2.cvtColor(t, cv2.COLOR_RGB2HSV).reshape(-1, 3).astype(np.float32)   # H 0-180, S/V 0-255
    sat, val = hsv[:, 1] / 255, hsv[:, 2] / 255
    vivid = (sat > 0.4) & (val > 0.18)
    if vivid.mean() > 0.3:                                # a coloured garment (possibly with black trim, dim light):
        h = np.median(hsv[vivid, 0]) * 2                  # name it by its hue, not by the dark-pulled average colour
        v = np.median(val[vivid])
        for lim, name in ((15, "red"), (40, "orange"), (68, "yellow"), (160, "green"), (195, "teal"), (255, "blue"),
                          (290, "purple"), (335, "pink"), (361, "red")):
            if h < lim:
                if name == "orange" and v < 0.45:
                    return "brown"
                if name == "blue" and v < 0.35:
                    return "navy"
                return name
    px = t.reshape(-1, 3).astype(np.float32)
    med = np.median(px, 0)
    best, bd = "", 1e9
    for name, c in _COLOURS.items():
        c = np.array(c, np.float32)
        d = ((med - c) * (0.30, 0.59, 0.11)).__pow__(2).sum() * 3 + ((med - c) ** 2).sum() * 0.25 \
            + 400 * abs((med.max() - med.min()) - (c.max() - c.min())) / 255     # keep saturation apart
        if d < bd:
            best, bd = name, d
    return best

def _overlap(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    ab = max(1e-6, (b[2] - b[0]) * (b[3] - b[1]))
    return ix * iy / ab                                   # how much of the OBJECT lies on the person

def describe_people(rgb, persons, faces, objects, max_people=30):
    """persons/faces/objects in pixel boxes -> per person: {"face": index or None, "age", "age_p", "emotion",
    "emotion_p", "top", "doing": [...], "label"} (same order as persons)."""
    out = []
    used = set()
    order = sorted(range(len(persons)), key=lambda i: -(persons[i][2] - persons[i][0]) * (persons[i][3] - persons[i][1]))
    big = set(order[:max_people])                         # attributes for the largest (= nearest) people
    for i, pb in enumerate(persons):
        info = {"face": None, "age": "", "age_p": 0.0, "emotion": "", "emotion_p": 0.0, "top": "", "doing": []}
        if i in big:
            close = (pb[3] - pb[1]) > 0.6 * rgb.shape[0]  # close-up / selfie: the face can sit mid-box
            for j, fb in enumerate(faces):                # the face whose centre sits in this person's head area
                cx, cy = (fb[0] + fb[2]) / 2, (fb[1] + fb[3]) / 2
                if j not in used and pb[0] <= cx <= pb[2] and pb[1] <= cy <= pb[1] + (0.75 if close else 0.45) * (pb[3] - pb[1]):
                    info["face"] = j
                    used.add(j)
                    break
            if info["face"] is not None:
                fb = faces[info["face"]]
                if min(fb[2] - fb[0], fb[3] - fb[1]) >= 36:   # smaller faces: too few pixels to guess anything
                    try:
                        if AGE_OK:
                            info["age"], info["age_p"] = age_range(rgb, fb)
                        info["emotion"], info["emotion_p"] = expression(rgb, fb)
                    except Exception as e:
                        log.info("face attributes failed: %s", e)
            fb = faces[info["face"]] if info["face"] is not None else None
            info["top"] = top_colour(rgb, pb, fb)
            # "doing": things at the body / hands, not the background behind a big close-up person box
            t = torso_box(pb, fb, rgb.shape)
            tw, th = t[2] - t[0], t[3] - t[1]
            reach = [t[0] - 0.8 * tw, t[1] - 0.3 * th, t[2] + 0.8 * tw, pb[3]]
            seen = []
            for lab, _, ob in objects:
                act = _HOLD.get(lab)
                if act and act not in seen and _overlap(reach, ob) > 0.5 and _overlap(pb, ob) > 0.5:
                    seen.append(act)
            info["doing"] = seen[:2]
        out.append(info)
    # body pose: measured posture / arms / what is really in a hand / holding hands (replaces the box-overlap guess
    # for "doing": a bike standing next to someone was reported as "with a bike")
    from polaris.skills import pose
    if pose.available():
        pts = {}
        for i in sorted(big):
            try:
                p, c = pose.estimate(rgb, persons[i])
                if p is not None and c >= 0.5:
                    pts[i] = p
            except Exception as e:
                log.info("pose failed: %s", e)
        for i, p in pts.items():
            others = [(f"person {j + 1}", q) for j, q in pts.items() if j != i]
            out[i]["pose"] = pose.facts(p, persons[i], objects, others)
        # holding hands must be mutual, and only with the nearest (largest) partner: a person standing behind two
        # dancers "borrows" their arms (the pose model sees them inside his box) and claimed to hold hands too
        area = lambda j: (persons[j][2] - persons[j][0]) * (persons[j][3] - persons[j][1])
        idx = lambda s: int(s.rsplit(" ", 1)[1]) - 1
        partner = {}
        for i in pts:
            hh = [idx(w) for w in out[i]["pose"]["with"] if w.startswith("holding hands with")]
            if hh:
                partner[i] = max(hh, key=area)
        for i in pts:
            keep = partner.get(i)
            mutual = keep is not None and partner.get(keep) == i
            out[i]["pose"]["with"] = [w for w in out[i]["pose"]["with"] if not w.startswith("holding hands with")] + \
                ([f"holding hands with person {keep + 1}"] if mutual else [])
            if mutual is False and any(a.endswith("reaching out sideways") for a in out[i]["pose"]["arms"]) \
                    and any(area(j) > 1.5 * area(i) and _overlap(persons[j], persons[i]) > 0.3 for j in pts if j != i):
                out[i]["pose"]["arms"] = [a for a in out[i]["pose"]["arms"] if not a.endswith("reaching out sideways")]
        for i in pts:
            f = out[i]["pose"]
            out[i]["doing"] = [pose.summary(f)] if pose.summary(f) else []   # measured > box-overlap guess
    return out

def label_for(n, info):
    """'Person 3: about 25-32, smiling, black top, using a laptop' (only the parts we could see)."""
    parts = []
    if info.get("age") and info.get("age_p", 0) >= 0.35:
        parts.append("about " + info["age"])
    if info.get("emotion") and info.get("emotion_p", 0) >= 0.45:
        parts.append(info["emotion"])
    if info.get("top"):
        parts.append(info["top"] + " top")
    parts += info.get("doing", [])
    return f"Person {n}" + (": " + ", ".join(parts) if parts else "")
