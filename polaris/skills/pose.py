"""Body pose per person (OpenCV zoo MediaPipe pose ONNX, Apache-2.0, ~15-40 ms per person on the CPU) and the
facts it allows Jarvis to *measure* instead of letting the small vision model guess:
  posture (standing / sitting / walking / crouching), facing the camera or turned away, arms raised / stretched out
  sideways / crossed / hand at the face / hands on hips, holding hands with another person, and which detected
  object is actually in a hand (a bike next to someone is not "pushing a bike" unless a wrist is on it).
These facts go into the person label and into the vision prompt as ground truth.

Landmarks (BlazePose 33): 0 nose, 11/12 shoulders, 13/14 elbows, 15/16 wrists, 23/24 hips, 25/26 knees, 27/28 ankles
(odd = the person's left side)."""
import logging
import os
import numpy as np

log = logging.getLogger("polaris.pose")
MODEL = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "models", "vision",
                     "pose_estimation_mediapipe_2023mar.onnx")
_sess = None
_HOLDABLE = {"bicycle": "a bike", "motorcycle": "a motorbike", "cell phone": "a phone", "cup": "a cup", "bottle": "a bottle",
             "wine glass": "a glass", "handbag": "a bag", "backpack": "a backpack", "suitcase": "a suitcase",
             "umbrella": "an umbrella", "book": "a book", "laptop": "a laptop", "remote": "a remote", "sports ball": "a ball",
             "tennis racket": "a racket", "skateboard": "a skateboard", "dog": "a dog (leash)", "kite": "a kite",
             "knife": "a knife", "fork": "a fork", "spoon": "a spoon", "scissors": "scissors", "teddy bear": "a toy",
             "frisbee": "a frisbee", "baseball bat": "a bat", "surfboard": "a surfboard"}


def available():
    return os.path.isfile(MODEL)

def _model():
    global _sess
    if _sess is None:
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = 2
        _sess = ort.InferenceSession(MODEL, so, providers=["CPUExecutionProvider"])
    return _sess

def estimate(rgb, pbox):
    """-> (33 x (x, y, visibility) in image px, confidence) for the person in pbox (pixels)."""
    import cv2
    x1, y1, x2, y2 = pbox
    cx, cy, s = (x1 + x2) / 2, (y1 + y2) / 2, max(x2 - x1, y2 - y1) * 1.25
    s = max(s, 32.0)
    X1, Y1, P = int(cx - s / 2), int(cy - s / 2), int(s)
    pad = P
    big = cv2.copyMakeBorder(rgb, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    crop = big[Y1 + pad:Y1 + pad + P, X1 + pad:X1 + pad + P]
    if crop.size == 0:
        return None, 0.0
    inp = cv2.resize(crop, (256, 256)).astype(np.float32) / 255.0
    out = _model().run(None, {"input_1": inp[None]})
    lm = out[0].reshape(39, 5)[:33]
    k = s / 256.0
    vis = 1 / (1 + np.exp(-lm[:, 3]))
    pts = np.stack([X1 + lm[:, 0] * k, Y1 + lm[:, 1] * k, vis], 1)
    return pts, float(out[1][0][0])

def _angle(a, b, c):
    ba, bc = a[:2] - b[:2], c[:2] - b[:2]
    cosv = np.dot(ba, bc) / (np.linalg.norm(ba) * np.linalg.norm(bc) + 1e-6)
    return float(np.degrees(np.arccos(np.clip(cosv, -1, 1))))

def _in(pt, box, grow=0.12):
    """wrist on/at the object; a bike's handlebar sits just ABOVE its detected box (measured: 10 px over it)"""
    w, h = box[2] - box[0], box[3] - box[1]
    return box[0] - grow * w <= pt[0] <= box[2] + grow * w and box[1] - 0.25 * h <= pt[1] <= box[3] + grow * h

def facts(pts, pbox, objects, others):
    """pts of this person, objects [(label, score, box px)], others [(tag, pts)] -> dict of measured facts."""
    v = lambda i: pts[i][2] > 0.5
    f = {"posture": "", "facing": "", "arms": [], "hands": [], "with": []}
    sh_w = abs(pts[11][0] - pts[12][0]) if v(11) and v(12) else (pbox[2] - pbox[0]) * 0.35
    sh_w = max(sh_w, 6.0)
    # facing: on a person who faces you, their LEFT shoulder (11) is on the image right
    if v(11) and v(12):
        if pts[11][0] > pts[12][0] + 0.15 * sh_w:
            f["facing"] = "facing the camera" if pts[0][2] > 0.6 else "facing the camera, head turned"
        elif pts[11][0] < pts[12][0] - 0.15 * sh_w:
            f["facing"] = "back to the camera"
        else:
            f["facing"] = "side-on"
    # posture from hips / knees / ankles (legs are often half hidden: 0.3 visibility, either side)
    vl = lambda i: pts[i][2] > 0.3
    legs = [(h, k, a) for h, k, a in ((23, 25, 27), (24, 26, 28)) if vl(h) and vl(k)]
    if legs:
        hip_y = float(np.mean([pts[h][1] for h, _, _ in legs]))
        knee_y = float(np.mean([pts[k][1] for _, k, _ in legs]))
        torso = abs((pts[11][1] + pts[12][1]) / 2 - hip_y) if v(11) and v(12) else sh_w * 1.5
        ang = [_angle(pts[h], pts[k], pts[a]) for h, k, a in legs if vl(a)] or [170.0]
        knee_l, knee_r = min(ang), max(ang)
        if knee_y - hip_y < 0.45 * torso:
            f["posture"] = "sitting"
        elif min(knee_l, knee_r) < 110:
            f["posture"] = "crouching or mid-step" if max(knee_l, knee_r) > 150 else "crouching"
        elif vl(27) and vl(28) and abs(pts[27][0] - pts[28][0]) > 0.9 * sh_w:
            f["posture"] = "walking or mid-step"
        else:
            f["posture"] = "standing"
    elif v(11) and v(12):
        f["posture"] = "upper body visible only"
    # arms
    for side, (s_, e, w_) in (("left", (11, 13, 15)), ("right", (12, 14, 16))):
        if not (v(s_) and v(w_)):
            continue
        sp, wp = pts[s_], pts[w_]
        straight = v(e) and _angle(sp, pts[e], wp) > 145
        if wp[1] < pts[0][1] and v(0):
            f["arms"].append(f"{side} arm raised above the head")
        elif wp[1] < sp[1] - 0.1 * sh_w:
            f["arms"].append(f"{side} hand raised")
        elif (straight and abs(wp[0] - sp[0]) > 1.1 * sh_w) or abs(wp[0] - sp[0]) > 1.6 * sh_w:
            f["arms"].append(f"{side} arm reaching out sideways")
        if v(0) and np.hypot(wp[0] - pts[0][0], wp[1] - pts[0][1]) < 0.75 * sh_w:
            f["hands"].append(f"{side} hand at the face")
    if v(15) and v(16) and v(13) and v(14):
        if np.hypot(*(pts[15][:2] - pts[14][:2])) < 0.5 * sh_w and np.hypot(*(pts[16][:2] - pts[13][:2])) < 0.5 * sh_w:
            f["arms"] = ["arms crossed"]
    if all(v(i) for i in (15, 16, 23, 24)):
        if np.hypot(*(pts[15][:2] - pts[23][:2])) < 0.45 * sh_w and np.hypot(*(pts[16][:2] - pts[24][:2])) < 0.45 * sh_w:
            f["arms"].append("hands on the hips")
    # what is actually in a hand
    wrists = [pts[i] for i in (15, 16) if v(i)]
    held = []
    for lab, _, ob in objects:
        name = _HOLDABLE.get(lab)
        if name and name not in held and any(_in(w, ob) for w in wrists):
            held.append(name)
    f["hands"] += ["holding " + h for h in held[:2]]
    # holding hands / touching another person
    for tag, op in others:
        if op is None:
            continue
        ow = [op[i] for i in (15, 16) if op[i][2] > 0.5]
        # hands meet BETWEEN the two bodies and away from both torsos (people sitting side by side have their hands
        # close together on their laps too - that is not holding hands)
        my_c = float(np.mean([pts[i][0] for i in (11, 12) if v(i)] or [ (pbox[0] + pbox[2]) / 2 ]))
        their_c = float(np.mean([op[i][0] for i in (11, 12) if op[i][2] > 0.5] or [my_c]))
        lo, hi = min(my_c, their_c), max(my_c, their_c)
        # a side-on person has a tiny shoulder width: scale by the wider of the two people (or the box width)
        their_sh = abs(op[11][0] - op[12][0]) if op[11][2] > 0.5 and op[12][2] > 0.5 else 0.0
        scale = max(sh_w, their_sh, 0.3 * (pbox[2] - pbox[0]))
        meet = [((a[0] + b[0]) / 2) for a in wrists for b in ow if np.hypot(*(a[:2] - b[:2])) < 0.9 * scale]
        if any(lo + 0.15 * (hi - lo) < m < hi - 0.15 * (hi - lo) and hi - lo > 1.2 * sh_w for m in meet)                 and f["posture"] != "sitting":
            f["with"].append(f"holding hands with {tag}")
        elif any(np.hypot(*(a[:2] - op[j][:2])) < 0.5 * sh_w for a in wrists for j in (11, 12) if op[j][2] > 0.5):
            f["with"].append(f"hand on {tag}'s shoulder")
    return f

def summary(f):
    """Short, label-friendly: 'standing, left arm stretched out sideways, holding hands with person 2'"""
    parts = [f.get("posture", "")] + f.get("arms", []) + f.get("hands", []) + f.get("with", [])
    return ", ".join(p for p in parts if p and p != "upper body visible only")

def as_prompt(f):
    """Measured facts for the vision prompt (the model is told to trust these over its own guesses)."""
    lines = []
    if f.get("posture"):
        lines.append(f"posture: {f['posture']}")
    if f.get("facing"):
        lines.append(f"orientation: {f['facing']}")
    if f.get("arms"):
        lines.append("arms: " + "; ".join(f["arms"]))
    held = [h for h in f.get("hands", []) if h.startswith("holding")]
    lines.append("hands: " + ("; ".join(f.get("hands", [])) if f.get("hands") else "nothing detected in the hands")
                 + ("" if held else " (do not claim they hold an object)"))
    if f.get("with"):
        lines.append("contact: " + "; ".join(f["with"]))
    return "\n".join("- " + l for l in lines)
