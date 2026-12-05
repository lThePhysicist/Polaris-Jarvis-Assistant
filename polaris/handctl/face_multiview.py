"""Multi-view face/head scan: the user turns their head slowly from one side to the other while Jarvis guides them.
Each key view gets a Sapiens depth map; views are aligned with MediaPipe landmarks (scaled Kabsch) and fused in a
cylindrical map around the head, so cheeks and sides come out properly instead of a front-only mask.
Runs in hand3d's venv. stdout protocol (one JSON per line):
  {"say": "..."}   spoken guidance (Jarvis reads it out)
  {"ok": true, "path": ..., "views": n, ...}  final line
Usage: python face_multiview.py <out.ply> [max_seconds]"""
import json
import math
import os
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from face_capture import _face_box, _landmark_field, enhance, loop_of, sharpness  # noqa: E402

TARGET = 32.0          # degrees to reach on each side
MAX_RATE = 50.0        # deg/s; faster than this smears the frames
BIN = 5.0              # one key view per 5 degrees


def emit(**kw):
    print(json.dumps(kw), flush=True)


def kabsch(src, dst):
    """Scaled rotation + translation so that s * R @ src + t ~ dst (rows = points)."""
    ms, md = src.mean(0), dst.mean(0)
    a, b = src - ms, dst - md
    u, sv, vt = np.linalg.svd(a.T @ b)
    dfix = np.sign(np.linalg.det(vt.T @ u.T))
    D = np.diag([1, 1, dfix])
    R = vt.T @ D @ u.T
    s = (sv * np.diag(D)).sum() / (a ** 2).sum()
    return s, R, md - s * R @ ms


def yaw_of(R):
    return math.degrees(math.atan2(R[0, 2], R[2, 2]))


class Guide:
    """Turns the measured head angle into short spoken + on-screen instructions (rate limited)."""
    def __init__(self):
        self.last_say, self.last_text = 0.0, ""
        self.text = "Look straight at the camera"

    def say(self, text, gap=2.5, force=False):
        self.text = text
        now = time.time()
        if force or (text != self.last_text and now - self.last_say > gap):
            emit(say=text)
            self.last_say, self.last_text = now, text


def draw(frame, guide, yaw, bins_done, phase_ok):
    v = cv2.flip(frame, 1)
    h, w = v.shape[:2]
    cv2.putText(v, guide.text, (20, 44), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 220, 0), 2, cv2.LINE_AA)
    # coverage bar: one cell per 5 degrees from -40 to +40 (mirrored like the preview)
    cells = int(80 / BIN)
    cw = (w - 40) // cells
    for i in range(cells):
        a = -40 + i * BIN
        x = w - 20 - (i + 1) * cw
        col = (0, 200, 0) if a in bins_done else (80, 80, 80)
        cv2.rectangle(v, (x + 2, h - 40), (x + cw - 2, h - 15), col, -1)
    if yaw is not None:
        x = int(w - 20 - (yaw + 40) / 80 * (w - 40))
        cv2.line(v, (x, h - 50), (x, h - 5), (255, 255, 255), 3)
    cv2.imshow("Face scan", cv2.resize(v, (800, int(800 * h / w))))
    cv2.setWindowProperty("Face scan", cv2.WND_PROP_TOPMOST, 1)
    cv2.waitKey(1)


def capture(max_seconds):
    import mediapipe as mp
    fm = mp.solutions.face_mesh
    cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cap.isOpened():
        return None, "camera"
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))   # 1080p at a usable frame rate
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1920)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 1080)
    print("camera %dx%d" % (cap.get(cv2.CAP_PROP_FRAME_WIDTH), cap.get(cv2.CAP_PROP_FRAME_HEIGHT)), file=sys.stderr)
    g = Guide()
    g.say("Look straight at the camera and hold still.", force=True)
    ref, bins, hist = None, {}, []
    phase, first_side = "front", 0
    t0, last_face, last_progress = time.time(), time.time(), time.time()
    lost_said, dark_said = 0.0, False
    with fm.FaceMesh(static_image_mode=False, max_num_faces=1, refine_landmarks=False,
                     min_detection_confidence=0.6, min_tracking_confidence=0.6) as mesh:
        while time.time() - t0 < max_seconds:
            ok, frame = cap.read()
            if not ok:
                continue
            h, w = frame.shape[:2]
            res = mesh.process(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            now = time.time()
            if not res.multi_face_landmarks:
                if now - last_face > 0.8 and now - lost_said > 4:
                    g.say("I lost your face. Turn back toward the camera a little.", force=True)
                    lost_said = now
                draw(frame, g, None, bins, False)
                continue
            last_face = now
            lm = res.multi_face_landmarks[0].landmark
            p = np.array([(l.x * w, l.y * h, l.z * w) for l in lm], dtype=np.float64)
            if ref is None:
                from face_capture import frontal_score
                if frontal_score(p) > 0.75 and now - t0 > 1.0:
                    x0, y0, x1, y1 = _box(p, w, h)
                    face = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
                    lr = abs(float(face[:, : face.shape[1] // 2].mean()) - float(face[:, face.shape[1] // 2:].mean()))
                    if face.mean() < 70 and not dark_said:
                        g.say("It's quite dark. More light on your face gives a much more detailed model.", force=True)
                        dark_said = True
                    elif lr > 45 and not dark_said:
                        g.say("One side of your face is in shadow. Even light gives a better model.", force=True)
                        dark_said = True
                    ref = p
                    bins[0.0] = (sharpness(frame, _box(p, w, h)), p, frame.copy(), 0.0)
                    phase = "side1"
                    g.say("Good. Now slowly turn your head to one side.", force=True)
                    last_progress = now
                elif now - t0 > 3:
                    g.say("Face the camera straight on.")
                draw(frame, g, None, bins, False)
                continue
            s, R, _ = kabsch(p, ref)
            yaw = yaw_of(R)
            hist.append((now, yaw))
            hist = [(t, y) for t, y in hist if now - t < 0.4]
            rate = abs(hist[-1][1] - hist[0][1]) / max(hist[-1][0] - hist[0][0], 1e-3) if len(hist) > 2 else 0.0
            sh = sharpness(frame, _box(p, w, h))
            if rate > MAX_RATE:
                g.say("Too fast. Slower please.", gap=1.5)
            else:
                b = round(yaw / BIN) * BIN
                if abs(b) <= 40 and (b not in bins or sh > bins[b][0]):
                    if b not in bins:
                        last_progress = now
                    bins[b] = (sh, p, frame.copy(), yaw)
            # phases: front -> one side -> the other side -> done
            if phase == "side1":
                if abs(yaw) >= TARGET:
                    first_side = 1 if yaw > 0 else -1
                    phase = "side2"
                    g.say("Great. Now slowly turn all the way to the other side.", force=True)
                    last_progress = now
                elif rate <= MAX_RATE and now - last_progress > 3:
                    g.say("Keep turning, a bit further." if abs(yaw) > 10 else "Turn your head slowly to one side.")
                    last_progress = now
                elif rate <= MAX_RATE and g.text.startswith("Too fast"):
                    g.text = "Good, keep going slowly"
            elif phase == "side2":
                if yaw * first_side <= -TARGET:
                    phase = "done"
                    g.say("Perfect. Look back at the camera.", force=True)
                    break
                if rate <= MAX_RATE and now - last_progress > 3:
                    g.say("Keep turning, a bit further." if yaw * first_side < -10 else "Keep turning to the other side.")
                    last_progress = now
                elif rate <= MAX_RATE and g.text.startswith("Too fast"):
                    g.text = "Good, keep going slowly"
            draw(frame, g, yaw, bins, True)
    cap.release()
    cv2.destroyAllWindows()
    if ref is None:
        return None, "no_face"
    if phase != "done":
        emit(say="Time is up, I'll use what I have.")
    return (ref, bins, fm), None


def _box(p, w, h):
    x0, y0 = p[:, :2].min(0)
    x1, y1 = p[:, :2].max(0)
    return (int(max(0, x0)), int(max(0, y0)), int(min(w, x1)), int(min(h, y1)))


def normal_detail(n, z, size):
    """High-pass of the integrated normal map, signed to agree with the depth (normal axis conventions vary)."""
    import sapiens_face
    s_low, s_fine = size / 5, size / 30
    m = np.ones(z.shape, np.float32)
    ref = sapiens_face._hp(z, s_low)
    best, best_c = None, -2.0
    for sx in (1, -1):
        for sy in (1, -1):
            zn = sapiens_face.integrate(sx * n[..., 0], sy * n[..., 1], n[..., 2], m)
            hp = sapiens_face._hp(zn, s_low)
            c = np.corrcoef(hp.ravel()[::7], ref.ravel()[::7])[0, 1]
            for sz in (1, -1):
                if sz * c > best_c:
                    best, best_c = sz * zn, sz * c
    if best_c < 0.3:
        return 0.0
    return sapiens_face._hp(best, s_fine)


def gentle(img, box=None):
    """Mild local contrast only: the old exposure boost blew out foreheads under bright light."""
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    lab[:, :, 0] = cv2.createCLAHE(clipLimit=1.5, tileGridSize=(8, 8)).apply(lab[:, :, 0])
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def smooth_field(p, X0, Y0, ch, cw):
    """Thin-plate RBF through the (measured) landmarks: smooth face shape without the facets of linear interp."""
    from scipy.interpolate import RBFInterpolator
    f = RBFInterpolator(p[:, :2] - [X0, Y0], p[:, 2] - p[:, 2].mean(), kernel="thin_plate_spline", smoothing=2.0)
    ys, xs = np.mgrid[0:ch:4, 0:cw:4]
    z = f(np.column_stack([xs.ravel(), ys.ravel()])).reshape(xs.shape).astype(np.float32)
    return cv2.resize(z, (cw, ch), interpolation=cv2.INTER_CUBIC)


def detail_gate(p, frame, glasses_idx, X0, Y0, ch, cw):
    """1 where the neural detail is trusted; 0 on the eye/brow band (glasses frames, lenses) and blown-out skin."""
    g = np.ones((ch, cw), np.float32)
    hull = cv2.convexHull((p[glasses_idx, :2] - [X0, Y0]).astype(np.int32))
    cv2.fillConvexPoly(g, hull, 0.0)
    fw = np.ptp(p[:, 0])
    g = cv2.erode(g, np.ones((int(fw * 0.12) | 1,) * 2, np.uint8))
    g[frame[Y0:Y0 + ch, X0:X0 + cw].max(axis=2) > 245] = 0
    return cv2.GaussianBlur(g, (0, 0), fw * 0.03)


def hybrid_depth(p, frame, d, n, glasses_idx, dw=1.0, nw=0.4):
    """Chosen after offline experiments on real captures: the measured landmark shape is the base (right
    proportions, no flattening), Sapiens depth adds only its mid band (cheeks, mouth, moustache, chin) and the
    normals the fine band, both switched off over glasses and overexposed skin. Returns a pseudo-depth for
    view_points (larger = closer, like the network output)."""
    h, w = frame.shape[:2]
    X0, Y0, X1, Y1 = _face_box(p, w, h, 0.35, aspect=4 / 3)
    ch, cw = Y1 - Y0, X1 - X0
    base = smooth_field(p, X0, Y0, ch, cw)
    size = max(ch, cw)
    lx = np.clip((p[:, 0] - X0).astype(int), 0, cw - 1)
    ly = np.clip((p[:, 1] - Y0).astype(int), 0, ch - 1)
    A = np.stack([d[ly, lx], np.ones(len(p))], 1)
    coef = np.linalg.lstsq(A, p[:, 2] - p[:, 2].mean(), rcond=None)[0]
    zd = (coef[0] * d + coef[1]).astype(np.float32)
    gate = detail_gate(p, frame, glasses_idx, X0, Y0, ch, cw)
    s_mid, s_fine = size / 8, size / 40
    band = cv2.GaussianBlur(zd, (0, 0), s_fine) - cv2.GaussianBlur(zd, (0, 0), s_mid)
    band -= cv2.GaussianBlur(base, (0, 0), s_fine) - cv2.GaussianBlur(base, (0, 0), s_mid)
    z = base + dw * gate * band
    if n is not None and nw > 0:
        z = z + nw * gate * normal_detail(n, zd, size)
    return -z


def measured_landmarks(L):
    """Tomasi-Kanade factorization of the 2D landmarks over all views -> per-view landmarks whose z is measured
    from the head turn (MediaPipe's own z is ~25-30 % too flat). L: F x 468 x 3."""
    F = len(L)
    t = L[:, :, :2].mean(1)
    W = (L[:, :, :2] - t[:, None, :]).transpose(0, 2, 1).reshape(2 * F, -1)
    U, s, Vt = np.linalg.svd(W, full_matrices=False)
    M = U[:, :3] * np.sqrt(s[:3])
    S = (np.sqrt(s[:3])[:, None] * Vt[:3]).T

    def row(a, b):
        return np.array([a[0] * b[0], a[0] * b[1] + a[1] * b[0], a[0] * b[2] + a[2] * b[0],
                         a[1] * b[1], a[1] * b[2] + a[2] * b[1], a[2] * b[2]])
    A, rhs = [], []
    for f in range(F):
        i, j = M[2 * f], M[2 * f + 1]
        A += [row(i, i) - row(j, j), row(i, j)]
        rhs += [0, 0]
    A.append(row(M[0], M[0]))
    rhs.append(1)
    l = np.linalg.lstsq(np.array(A), np.array(rhs, float), rcond=None)[0]
    Lm = np.array([[l[0], l[1], l[2]], [l[1], l[3], l[4]], [l[2], l[4], l[5]]])
    ev, V = np.linalg.eigh(Lm)
    Q = V @ np.diag(np.sqrt(np.clip(ev, 1e-9, None)))
    M = (M @ Q).reshape(F, 2, 3)
    S = S @ np.linalg.inv(Q).T
    out = []
    for f in range(F):
        i, j = M[f, 0], M[f, 1]
        r1, r2 = i / np.linalg.norm(i), j / np.linalg.norm(j)
        Vf = (np.linalg.norm(i) + np.linalg.norm(j)) / 2 * (S @ np.stack([r1, r2, np.cross(r1, r2)]).T)
        out.append(np.column_stack([L[f, :, :2], Vf[:, 2] - Vf[:, 2].mean() + L[f, :, 2].mean()]))
    out = np.array(out)
    # sanity: the nose (1) must come out closer than the cheeks (234, 454) in the frontal view, else mirror z
    f0 = int(np.argmin(np.abs(L[:, 1, 0] - L[:, [234, 454], 0].mean(1))))
    if out[f0, 1, 2] > out[f0, [234, 454], 2].mean():
        out[:, :, 2] = 2 * out[:, :, 2].mean(1, keepdims=True) - out[:, :, 2]
    return out


def view_points(p, frame, oval, d, n, step=1):
    """Dense 3D points of one view (in that frame's pixel coordinates, MediaPipe z scale) + colors."""
    h, w = frame.shape[:2]
    X0, Y0, X1, Y1 = _face_box(p, w, h, 0.35, aspect=4 / 3)
    ch, cw = Y1 - Y0, X1 - X0
    pc = p - [0, 0, p[:, 2].mean()]
    lx = np.clip((p[:, 0] - X0).astype(int), 0, cw - 1)
    ly = np.clip((p[:, 1] - Y0).astype(int), 0, ch - 1)
    dv, zv = d[ly, lx], pc[:, 2]
    A = np.stack([dv, np.ones_like(dv)], 1)
    coef = np.linalg.lstsq(A, zv, rcond=None)[0]
    for _ in range(2):
        r = np.abs(A @ coef - zv)
        keep = r <= np.percentile(r, 80)
        coef = np.linalg.lstsq(A[keep], zv[keep], rcond=None)[0]
    if abs(np.corrcoef(A[:, 0], zv)[0, 1]) < 0.4:
        return None
    z = (coef[0] * d + coef[1]).astype(np.float32)
    if n is not None:                                     # fine detail (eyelids, nostrils, lips) from the normals
        z = z + normal_detail(n, z, max(ch, cw))
    # mask: face outline grown a little (more cheek / side), minus anything far from the landmark surface
    fw = np.ptp(p[:, 0])
    poly = (p[oval, :2] - [X0, Y0]).astype(np.int32)
    mask = np.zeros((ch, cw), np.uint8)
    cv2.fillPoly(mask, [poly], 1)
    mask = cv2.dilate(mask, np.ones((int(fw * 0.06) | 1,) * 2, np.uint8))
    base = _landmark_field(pc, X0, Y0, ch, cw)
    mask &= (np.abs(z - base) < 0.15 * fw).astype(np.uint8)
    ys, xs = np.mgrid[0:ch:step, 0:cw:step]
    sel = mask[ys, xs] > 0
    pts = np.stack([xs[sel] + X0, ys[sel] + Y0, z[ys, xs][sel] + p[:, 2].mean()], 1)
    img = gentle(frame)
    col = img[ys[sel] + Y0, xs[sel] + X0][:, ::-1]           # BGR -> RGB
    # feather: weight fades to 0 at this view's mask edge, so views blend instead of leaving seams
    dist = cv2.distanceTransform(mask, cv2.DIST_L2, 5)
    ew = np.clip(dist[ys, xs][sel] / max(fw * 0.08, 1.0), 0, 1) ** 2
    return pts, col, ew


def fuse(views, ref, trimesh, dtheta=0.4):
    """Cylindrical fusion around the head's vertical axis: radius per (angle, height) cell = weighted mean over
    views, weighted by how squarely each view saw that cell (cos^4), with one outlier-rejection pass."""
    fw = np.ptp(ref[:, 0])
    fh = np.ptp(ref[:, 1])
    cx, cz = ref[:, 0].mean(), ref[:, 2].mean() + 0.55 * fw   # head axis behind the face (z grows away from camera)
    P, C, W = [], [], []
    for v_ in views:
        pts, col, phi = v_[:3]
        th = np.arctan2(pts[:, 0] - cx, -(pts[:, 2] - cz))
        wv = np.clip(np.cos(th - phi), 0, 1) ** 6          # head-on views dominate: sharper, less blur
        if len(v_) > 3:
            wv = wv * v_[3]
        P.append(pts), C.append(col), W.append(wv)
    P, C, W = np.vstack(P), np.vstack(C).astype(np.float64), np.concatenate(W)
    th = np.degrees(np.arctan2(P[:, 0] - cx, -(P[:, 2] - cz)))
    r = np.hypot(P[:, 0] - cx, P[:, 2] - cz)
    y0, ystep = P[:, 1].min(), fh / 380
    ny = int(np.ptp(P[:, 1]) / ystep) + 1
    nt = int(220 / dtheta) + 1
    ti = np.clip(((th + 110) / dtheta).astype(int), 0, nt - 1)
    yi = np.clip(((P[:, 1] - y0) / ystep).astype(int), 0, ny - 1)
    cell = yi * nt + ti
    keep = W > 1e-3
    for it in range(2):
        sw = np.bincount(cell[keep], W[keep], ny * nt)
        mr = np.bincount(cell[keep], (W * r)[keep], ny * nt) / np.maximum(sw, 1e-9)
        if it == 0:
            keep &= np.abs(r - mr[cell]) < 0.04 * fh
    cw = W ** 4                                              # colors: favour the most head-on view even more
    rgb = np.stack([np.bincount(cell[keep], (cw * C[:, k])[keep], ny * nt) for k in range(3)], 1)
    rgb /= np.maximum(np.bincount(cell[keep], cw[keep], ny * nt), 1e-9)[:, None]
    valid = (sw > 0.05).reshape(ny, nt)
    R = mr.reshape(ny, nt).astype(np.float32)
    RGB = rgb.reshape(ny, nt, 3).astype(np.float32)
    # fill small holes + smooth (normalized convolution)
    vm = valid.astype(np.float32)
    k = (0, 0)
    den = cv2.GaussianBlur(vm, k, 1.5)
    Rs = cv2.GaussianBlur(R * vm, k, 0.8) / np.maximum(cv2.GaussianBlur(vm, k, 0.8), 1e-6)
    RGBs = np.dstack([cv2.GaussianBlur(RGB[..., i] * vm, k, 1.0) / np.maximum(cv2.GaussianBlur(vm, k, 1.0), 1e-6)
                      for i in range(3)])
    filled = cv2.morphologyEx(valid.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8)) > 0
    filled &= den > 0.2
    # biggest connected piece only
    n, lab, stats, _ = cv2.connectedComponentsWithStats(filled.astype(np.uint8))
    if n > 1:
        filled = lab == (1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA])))
    idx = -np.ones(filled.shape, np.int64)
    idx[filled] = np.arange(filled.sum())
    yy, tt = np.nonzero(filled)
    thr = np.radians(tt * dtheta - 110)
    rr = Rs[yy, tt]
    v = np.stack([rr * np.sin(thr), -(yy * ystep + y0), rr * np.cos(thr)], 1)
    q00, q01, q10, q11 = idx[:-1, :-1], idx[:-1, 1:], idx[1:, :-1], idx[1:, 1:]
    ok = (q00 >= 0) & (q01 >= 0) & (q10 >= 0) & (q11 >= 0)
    f = np.vstack([np.stack([q00[ok], q01[ok], q10[ok]], 1), np.stack([q01[ok], q11[ok], q10[ok]], 1)])
    v -= v.mean(0)
    v /= np.ptp(v[:, 1])
    rgba = np.hstack([np.clip(RGBs[yy, tt], 0, 255).astype(np.uint8), np.full((len(v), 1), 255, np.uint8)])
    m = trimesh.Trimesh(vertices=v, faces=f, vertex_colors=rgba, process=False)
    if m.volume < 0:                                         # make normals point outward
        m.invert()
    return m


def free_gpu_from_ollama():
    """Jarvis may have reloaded its LLM during the capture; with it in VRAM, Sapiens spills to system RAM and
    runs ~10x slower. Unload every model Ollama has loaded (it reloads by itself on the next question)."""
    import urllib.request
    try:
        with urllib.request.urlopen("http://localhost:11434/api/ps", timeout=2) as r:
            models = [m["name"] for m in json.loads(r.read()).get("models", [])]
        for name in models:
            req = urllib.request.Request("http://localhost:11434/api/generate",
                                         data=json.dumps({"model": name, "keep_alive": 0}).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10).read()
        if models:
            time.sleep(1.0)
    except Exception as e:
        print("ollama unload: %r" % (e,), file=sys.stderr)


def save_capture(ref, bins):
    """Keeps the raw key views (photos + landmarks) in hand3d/scans/<time>/ so reconstruction can be re-run and
    tuned offline without the camera."""
    try:
        d = os.path.join("scans", time.strftime("%Y%m%d_%H%M%S"))
        os.makedirs(d, exist_ok=True)
        keys = sorted(bins)
        for b in keys:
            cv2.imwrite(os.path.join(d, "view_%+03d.png" % int(b)), bins[b][2])
        np.savez_compressed(os.path.join(d, "capture.npz"), ref=ref, keys=np.array(keys),
                            landmarks=np.stack([bins[b][1] for b in keys]),
                            yaw=np.array([bins[b][3] for b in keys]), sharp=np.array([bins[b][0] for b in keys]))
        print("capture saved to %s" % os.path.abspath(d), file=sys.stderr)
    except Exception as e:
        print("could not save the capture: %r" % (e,), file=sys.stderr)


def main():
    out = sys.argv[1]
    max_seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 35
    got, err = capture(max_seconds)
    if err:
        emit(ok=False, error=err)
        return
    ref, bins, fm = got
    save_capture(ref, bins)
    if len(bins) < 5:
        emit(ok=False, error="few_views", views=len(bins))
        return
    emit(say="Got it. Building your 3D model, this takes about half a minute.")
    import trimesh
    import sapiens_face
    oval = loop_of(fm.FACEMESH_FACE_OVAL)
    glasses = sorted({i for e in (fm.FACEMESH_LEFT_EYE, fm.FACEMESH_RIGHT_EYE, fm.FACEMESH_LEFT_EYEBROW,
                                  fm.FACEMESH_RIGHT_EYEBROW) for pair in e for i in pair})
    keys = sorted(bins)
    try:                                                  # measured shape from the head turn replaces MediaPipe z
        Lm = measured_landmarks(np.stack([bins[b][1] for b in keys]))
        for b, q in zip(keys, Lm):
            bins[b] = (bins[b][0], q, bins[b][2], bins[b][3])
        ref = bins[min(keys, key=abs)][1]
    except Exception as e:
        print("factorization failed: %r" % (e,), file=sys.stderr)
    crops = []
    for b in keys:
        _, p, frame, _ = bins[b]
        h, w = frame.shape[:2]
        X0, Y0, X1, Y1 = _face_box(p, w, h, 0.35, aspect=4 / 3)
        crops.append(frame[Y0:Y1, X0:X1])
    free_gpu_from_ollama()
    # one model on the GPU at a time: with both loaded, Windows spills VRAM to system RAM and it gets 5x slower
    tm = time.time()
    sap = sapiens_face.Sapiens(normals=False)
    ds = [sap.depth(c) for c in crops]
    sap.close()
    print("timing depth %.1fs (%s)" % (time.time() - tm, sap.dev), file=sys.stderr)
    tm = time.time()
    ns = [None] * len(crops)
    if os.path.exists(sapiens_face.NORMAL_PT):
        sap = sapiens_face.Sapiens(path=sapiens_face.NORMAL_PT, normals=False)
        ns = [sap.normals_from_main(c) for c in crops]
        sap.close()
    print("timing normals %.1fs" % (time.time() - tm), file=sys.stderr)
    tm = time.time()
    views = []
    for b, d, n in zip(keys, ds, ns):
        sh, p, frame, yaw = bins[b]
        vp = view_points(p, frame, oval, hybrid_depth(p, frame, d, n, glasses), None)
        if vp is None:
            continue
        s, R, t = kabsch(p, ref)
        pts = (s * (R @ vp[0].T)).T + t
        cam = R @ np.array([0.0, 0.0, -1.0])                 # direction from the head toward this view's camera
        views.append((pts, vp[1], math.atan2(cam[0], -cam[2]), vp[2]))
    print("timing views %.1fs" % (time.time() - tm), file=sys.stderr)
    tm = time.time()
    if len(views) < 3:
        emit(ok=False, error="fit")
        return
    m = fuse(views, ref, trimesh)
    print("timing fuse %.1fs" % (time.time() - tm), file=sys.stderr)
    m.export(out)
    emit(ok=True, path=out, views=len(views), triangles=int(len(m.faces)), method="multiview",
         yaw_range=[min(bins), max(bins)])


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        traceback.print_exc()
        emit(ok=False, error=repr(e))
