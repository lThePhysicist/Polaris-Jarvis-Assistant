"""Captures your face with the webcam and saves a 3D face mesh (MediaPipe Face Mesh, 468 points, vertex colors).
Runs in hand3d's Python (it has mediapipe + trimesh). Prints one JSON line: {"ok": true, "path": ..., "frames": n}.
Usage: python face_capture.py <out.ply> [seconds]"""
import json
import os
import sys
import time

import cv2
import numpy as np


def triangles(edges):
    """MediaPipe ships the face tessellation as edges; every 3 mutually connected points is one triangle."""
    adj = {}
    for a, b in edges:
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    tris = set()
    for a, b in edges:
        for c in adj[a] & adj[b]:
            tris.add(tuple(sorted((a, b, c))))
    return np.array(sorted(tris), dtype=np.int64)


def sharpness(img, box):
    x0, y0, x1, y1 = box
    g = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    return cv2.Laplacian(g, cv2.CV_64F).var() if g.size else 0.0


def enhance(img, box):
    """Dim webcams make a dark, muddy face: local contrast (CLAHE) + exposure so the face's median brightness ~150."""
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(lab[:, :, 0])
    x0, y0, x1, y1 = box
    med = float(np.median(l[y0:y1, x0:x1])) if (x1 > x0 and y1 > y0) else 128.0
    gain = np.clip(150.0 / max(med, 1.0), 1.0, 3.0)
    lab[:, :, 0] = np.clip(l.astype(np.float32) * gain, 0, 255).astype(np.uint8)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def loop_of(edges):
    """Orders a closed contour given as edges (MediaPipe FACEMESH_LEFT_EYE etc.)."""
    nxt = {}
    for a, b in edges:
        nxt.setdefault(a, []).append(b)
        nxt.setdefault(b, []).append(a)
    start = next(iter(nxt))
    loop, prev, cur = [start], None, start
    while True:
        cand = [n for n in nxt[cur] if n != prev]
        if not cand or cand[0] == start:
            break
        prev, cur = cur, cand[0]
        loop.append(cur)
        if len(loop) > len(nxt):
            break
    return loop


def close_holes(v, faces, contours):
    """Eyes are holes in MediaPipe's tessellation: cap each with a fan around its centre (closed eyelids look)."""
    v, extra = list(v), []
    for loop in contours:
        c = len(v)
        v.append(np.mean([v[i] for i in loop], axis=0))
        extra += [(loop[i], loop[(i + 1) % len(loop)], c) for i in range(len(loop))]
    return np.array(v), np.vstack([faces, np.array(extra, dtype=np.int64)]) if extra else faces


def build_mesh(pts, frames, faces, trimesh, levels=3, smooth=4, holes=()):
    """Photo-colored dense face surface. The renderer only draws vertex colors, so the 468-point mesh is subdivided
    (~50k triangles) while keeping each vertex's exact position in the photo, and every vertex takes the photo's
    color there. x/y come from the sharpest frame (so color and shape line up), z (depth) is the median of all
    frames and lightly smoothed, which removes MediaPipe's depth jitter."""
    h, w = frames[0].shape[:2]
    boxes = []
    for p in pts:
        x0, y0 = np.clip(p[:, :2].min(0).astype(int), 0, [w - 1, h - 1])
        x1, y1 = np.clip(p[:, :2].max(0).astype(int), 1, [w, h])
        boxes.append((x0, y0, x1, y1))
    best = int(np.argmax([sharpness(f, b) for f, b in zip(frames, boxes)]))
    img = cv2.cvtColor(enhance(frames[best], boxes[best]), cv2.COLOR_BGR2RGB)
    v = pts[best].copy()
    # depth relative to the face centre per frame, then median across frames
    zs = np.array([p[:, 2] - p[:, 2].mean() for p in pts])
    v[:, 2] = np.median(zs, axis=0)
    f = faces.copy()
    if holes:
        v, f = close_holes(v, f, holes)
    for _ in range(levels):                          # midpoint subdivision = linear, so photo positions stay exact
        v, f = trimesh.remesh.subdivide(v, f)
    # light smoothing of depth only (x/y must stay on the photo)
    e = np.vstack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    e = np.vstack([e, e[:, ::-1]])
    deg = np.bincount(e[:, 0], minlength=len(v)).astype(np.float64)
    for _ in range(smooth):
        acc = np.bincount(e[:, 0], weights=v[e[:, 1], 2], minlength=len(v))
        v[:, 2] = 0.5 * v[:, 2] + 0.5 * acc / np.maximum(deg, 1)
    # bilinear color lookup at each vertex's photo position
    mapx = np.clip(v[:, 0], 0, w - 1).astype(np.float32).reshape(-1, 1)
    mapy = np.clip(v[:, 1], 0, h - 1).astype(np.float32).reshape(-1, 1)
    rgb = _sample(img, mapx.ravel(), mapy.ravel())
    rgba = np.hstack([rgb, np.full((len(rgb), 1), 255, np.uint8)])
    # to model space: centred, y up, z toward the viewer, face height = 1
    p = v - v.mean(axis=0)
    p[:, 1] *= -1
    p[:, 2] *= -1
    p /= np.ptp(p[:, 1])
    a, b, c = p[f[:, 0]], p[f[:, 1]], p[f[:, 2]]
    flip = np.cross(b - a, c - a)[:, 2] < 0          # height field seen from +z: normals face the viewer
    f[flip] = f[flip][:, [0, 2, 1]]
    return trimesh.Trimesh(vertices=p, faces=f, vertex_colors=rgba, process=False), best


DEPTH_ONNX = r"assets\weights\depth_anything_v2_small.onnx"     # relative to the hand3d folder (cwd); Apache-2.0
DEPTH_ONNX_BASE = r"assets\weights\depth_anything_v2_base.onnx" # sharper; CC-BY-NC (personal use); used if present


def _sample(img, x, y):
    """Bilinear colour lookup; cv2.remap maps must stay under 32767 px per side, so fold the list into rows."""
    n = len(x)
    pad = (-n) % 1024
    mx = np.concatenate([x, np.zeros(pad)]).astype(np.float32).reshape(-1, 1024)
    my = np.concatenate([y, np.zeros(pad)]).astype(np.float32).reshape(-1, 1024)
    return cv2.remap(img, mx, my, cv2.INTER_LINEAR).reshape(-1, 3)[:n]


def frontal_score(p):
    """1.0 = looking straight at the camera. Uses the nose tip (1) against the outer eye corners (33, 263)."""
    l, r, n = p[33], p[263], p[1]
    eye = np.linalg.norm(r[:2] - l[:2]) + 1e-6
    yaw = abs(n[0] - (l[0] + r[0]) / 2) / eye
    pitch = abs(n[1] - (l[1] + r[1]) / 2) / eye - 0.55     # nose sits ~0.55 eye-widths below the eye line
    return max(0.0, 1.0 - 2.5 * yaw - 1.5 * abs(pitch))


def run_depth(sess, crop, tta=False):
    """Depth Anything V2 (relative inverse depth: bigger = closer) for a BGR crop, same size as the crop.
    tta: also run the mirrored image and average (cancels left/right bias of the network)."""
    s = 518
    x = cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB), (s, s), interpolation=cv2.INTER_CUBIC).astype(np.float32) / 255
    x = ((x - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225]).transpose(2, 0, 1)[None].astype(np.float32)
    d = sess.run(None, {"pixel_values": x})[0][0]
    if tta:
        d = 0.5 * (d + sess.run(None, {"pixel_values": x[..., ::-1].copy()})[0][0][:, ::-1])
    return cv2.resize(d, (crop.shape[1], crop.shape[0]), interpolation=cv2.INTER_CUBIC)


def _fit_to_landmarks(d, lx, ly, zv):
    """Robust affine map from network depth to MediaPipe z on the landmarks (z negative = closer)."""
    dv = d[ly, lx]
    A = np.stack([dv, np.ones_like(dv)], 1)
    coef = np.linalg.lstsq(A, zv, rcond=None)[0]
    for _ in range(2):                                    # drop the worst 20 % and refit (hair, glasses, shadows)
        r = np.abs(A @ coef - zv)
        keep = r <= np.percentile(r, 80)
        coef = np.linalg.lstsq(A[keep], zv[keep], rcond=None)[0]
    return coef


def _landmark_field(p, X0, Y0, ch, cw):
    """Smooth z surface through MediaPipe's 468 points: correct overall shape (tilt, roundness), no detail."""
    from scipy.interpolate import griddata
    ys, xs = np.mgrid[0:ch, 0:cw]
    pts = p[:, :2] - [X0, Y0]
    z = griddata(pts, p[:, 2], (xs, ys), method="linear")
    zn = griddata(pts, p[:, 2], (xs, ys), method="nearest")
    z = np.where(np.isnan(z), zn, z).astype(np.float32)
    return cv2.GaussianBlur(z, (0, 0), max(ch, cw) / 60)


def build_depth_mesh(ps, frames, oval, sess, trimesh, grid=200, detail=1.0):
    """Dense face surface from a few frames (ps[0]/frames[0] is the reference: sharpest + most frontal).
    1. Each frame's depth map is fitted to its own landmarks and warped onto the reference face (similarity
       transform from the landmarks); the per-pixel median removes flicker and noise.
    2. Base + detail fusion: overall shape comes from MediaPipe's landmark surface (it never tilts the forehead or
       bulges the cheeks), fine relief (nose bridge, eyelids, lips, nostrils) is the high-pass of the neural depth.
       This is what fixes depth that 'does not sit right' when the network's relative depth is used directly."""
    p, frame = ps[0], frames[0]
    h, w = frame.shape[:2]
    x0, y0 = p[:, :2].min(0)
    x1, y1 = p[:, :2].max(0)
    pad = 0.25 * max(x1 - x0, y1 - y0)
    X0, Y0 = int(max(0, x0 - pad)), int(max(0, y0 - pad))
    X1, Y1 = int(min(w, x1 + pad)), int(min(h, y1 + pad))
    ch, cw = Y1 - Y0, X1 - X0
    stack = []
    for i, (q, f) in enumerate(zip(ps, frames)):
        # crop of frame i around its own face, then mapped onto the reference crop
        qx0, qy0 = q[:, :2].min(0) - pad
        qx1, qy1 = q[:, :2].max(0) + pad
        QX0, QY0 = int(max(0, qx0)), int(max(0, qy0))
        QX1, QY1 = int(min(w, qx1)), int(min(h, qy1))
        d = run_depth(sess, f[QY0:QY1, QX0:QX1], tta=(i == 0)).astype(np.float32)
        dh, dw = d.shape
        lx = np.clip((q[:, 0] - QX0).astype(int), 0, dw - 1)
        ly = np.clip((q[:, 1] - QY0).astype(int), 0, dh - 1)
        a, b = _fit_to_landmarks(d, lx, ly, q[:, 2] - q[:, 2].mean())
        if not a < 0:                                     # depth must grow toward the camera
            continue
        z = a * d + b
        if i == 0:
            stack.append(z)
            continue
        M, _ = cv2.estimateAffinePartial2D((q[:, :2] - [QX0, QY0]).astype(np.float32),
                                           (p[:, :2] - [X0, Y0]).astype(np.float32), method=cv2.LMEDS)
        if M is None:
            continue
        stack.append(cv2.warpAffine(z, M, (cw, ch), flags=cv2.INTER_LINEAR, borderValue=np.nan))
    if not stack or stack[0].shape != (ch, cw):
        return None
    zd = np.nanmedian(np.stack(stack), axis=0).astype(np.float32)
    zd = np.where(np.isnan(zd), stack[0], zd)
    zd = cv2.bilateralFilter(zd, 7, float(np.nanstd(zd)) * 0.3 + 1e-6, 5)
    base = _landmark_field(p - [0, 0, p[:, 2].mean()], X0, Y0, ch, cw)
    sig = max(ch, cw) / 25                                # detail = what the landmarks are too coarse to see
    z = base + detail * (zd - cv2.GaussianBlur(zd, (0, 0), sig))
    mask = _face_mask(p, oval, X0, Y0, ch, cw)
    return _assemble(z, mask, frame, (X0, Y0, X1, Y1), trimesh, grid)


def _face_mask(p, oval, X0, Y0, ch, cw):
    poly = (p[oval, :2] - [X0, Y0]).astype(np.int32)
    mask = np.zeros((ch, cw), np.uint8)
    cv2.fillPoly(mask, [poly], 1)
    return cv2.erode(mask, np.ones((5, 5), np.uint8))


def _face_box(p, w, h, pad_frac=0.25, aspect=None):
    x0, y0 = p[:, :2].min(0)
    x1, y1 = p[:, :2].max(0)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    bw, bh = (x1 - x0) * (1 + 2 * pad_frac), (y1 - y0) * (1 + 2 * pad_frac)
    if aspect:                                            # aspect = height / width the network wants
        bh, bw = max(bh, bw * aspect), max(bw, bh / aspect)
    return (int(max(0, cx - bw / 2)), int(max(0, cy - bh / 2)), int(min(w, cx + bw / 2)), int(min(h, cy + bh / 2)))


def build_sapiens_mesh(p, frame, oval, trimesh, grid=240):
    """Best quality: Sapiens normals + depth fused with the MediaPipe landmark surface (see sapiens_face.py)."""
    import sapiens_face
    h, w = frame.shape[:2]
    X0, Y0, X1, Y1 = _face_box(p, w, h, 0.3, aspect=4 / 3)
    ch, cw = Y1 - Y0, X1 - X0
    crop = frame[Y0:Y1, X0:X1]
    pc = p - [0, 0, p[:, 2].mean()]
    base = _landmark_field(pc, X0, Y0, ch, cw)
    mask = _face_mask(p, oval, X0, Y0, ch, cw)
    lx = np.clip((p[:, 0] - X0).astype(int), 0, cw - 1)
    ly = np.clip((p[:, 1] - Y0).astype(int), 0, ch - 1)
    z, agree = sapiens_face.relief(crop, base, mask, lx, ly, pc[:, 2])
    print("sapiens normal/depth agreement %.2f" % agree, file=sys.stderr)
    return _assemble(z, mask, frame, (X0, Y0, X1, Y1), trimesh, grid)


def _assemble(z, mask, frame, box, trimesh, grid):
    """Grid mesh over the face mask with photo vertex colors, in model space (centred, y up, height 1)."""
    h, w = frame.shape[:2]
    X0, Y0, X1, Y1 = box
    ch, cw = mask.shape
    step = max(1, int(max(ch, cw) / grid))
    ys, xs = np.mgrid[0:ch:step, 0:cw:step]
    gm = mask[ys, xs].astype(bool)
    idx = -np.ones(gm.shape, np.int64)
    idx[gm] = np.arange(gm.sum())
    v = np.stack([xs[gm] + X0, ys[gm] + Y0, z[ys, xs][gm]], 1).astype(np.float64)
    q00, q01, q10, q11 = idx[:-1, :-1], idx[:-1, 1:], idx[1:, :-1], idx[1:, 1:]
    ok = (q00 >= 0) & (q01 >= 0) & (q10 >= 0) & (q11 >= 0)
    f = np.vstack([np.stack([q00[ok], q10[ok], q01[ok]], 1), np.stack([q01[ok], q10[ok], q11[ok]], 1)])
    img = cv2.cvtColor(enhance(frame, (X0, Y0, X1, Y1)), cv2.COLOR_BGR2RGB)
    mapx = v[:, 0].astype(np.float32).reshape(-1, 1)
    mapy = v[:, 1].astype(np.float32).reshape(-1, 1)
    rgb = _sample(img, mapx.ravel(), mapy.ravel())
    rgba = np.hstack([rgb, np.full((len(rgb), 1), 255, np.uint8)])
    m = v - v.mean(axis=0)
    m[:, 1] *= -1
    m[:, 2] *= -1
    m /= np.ptp(m[:, 1])
    t = f.copy()
    a_, b_, c_ = m[t[:, 0]], m[t[:, 1]], m[t[:, 2]]
    flip = np.cross(b_ - a_, c_ - a_)[:, 2] < 0
    t[flip] = t[flip][:, [0, 2, 1]]
    return trimesh.Trimesh(vertices=m, faces=t, vertex_colors=rgba, process=False)


def preview(frame, text, progress):
    """Small always-on-top window so the user can see themselves while the scan runs."""
    v = cv2.flip(frame, 1)
    h, w = v.shape[:2]
    cv2.rectangle(v, (0, h - 8), (int(w * progress), h), (255, 200, 0), -1)
    cv2.putText(v, text, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 220, 0), 2, cv2.LINE_AA)
    cv2.imshow("Face scan", cv2.resize(v, (640, int(640 * h / w))))
    cv2.setWindowProperty("Face scan", cv2.WND_PROP_TOPMOST, 1)
    cv2.waitKey(1)


def main():
    out = sys.argv[1]
    seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 4.0
    import mediapipe as mp
    import trimesh
    fm = mp.solutions.face_mesh
    cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cap.isOpened():
        print(json.dumps({"ok": False, "error": "camera"}))
        return
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    pts, frames = [], []
    t_end = time.time() + seconds
    with fm.FaceMesh(static_image_mode=False, max_num_faces=1, refine_landmarks=False,
                     min_detection_confidence=0.6, min_tracking_confidence=0.6) as mesh:
        while time.time() < t_end or (not pts and time.time() < t_end + 4):
            ok, frame = cap.read()
            if not ok:
                continue
            h, w = frame.shape[:2]
            res = mesh.process(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            left = max(0.0, t_end - time.time())
            if not res.multi_face_landmarks:
                preview(frame, "Look at the camera", 1 - left / seconds)
                continue
            lm = res.multi_face_landmarks[0].landmark
            p = np.array([(l.x * w, l.y * h, l.z * w) for l in lm], dtype=np.float64)
            fs = frontal_score(p)
            preview(frame, "Hold still, look straight" if fs > 0.6 else "Turn to face the camera", 1 - left / seconds)
            pts.append(p)
            frames.append(frame)
    cap.release()
    cv2.destroyAllWindows()
    if not pts:
        print(json.dumps({"ok": False, "error": "no_face"}))
        return
    method, m = "landmarks", None
    oval = loop_of(fm.FACEMESH_FACE_OVAL)
    boxes = [tuple(np.r_[q[:, :2].min(0), q[:, :2].max(0)].astype(int).clip(0)) for q in pts]
    sh = np.array([sharpness(f, b) for f, b in zip(frames, boxes)])
    best = int(np.argmax((sh / (sh.max() + 1e-6)) * np.array([frontal_score(q) for q in pts]) ** 2))
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import sapiens_face
        if sapiens_face.available():
            m = build_sapiens_mesh(pts[best], frames[best], oval, trimesh)
            method = "sapiens"
    except Exception as e:
        print("sapiens failed: %r" % (e,), file=sys.stderr)
        m = None
    try:
        import onnxruntime as ort
        model = DEPTH_ONNX_BASE if os.path.exists(DEPTH_ONNX_BASE) else DEPTH_ONNX
        if m is None and os.path.exists(model):
            # best frames = sharp AND straight-on (side views stretch the depth map); top 3, spread out in time
            boxes = [tuple(np.r_[q[:, :2].min(0), q[:, :2].max(0)].astype(int).clip(0)) for q in pts]
            sh = np.array([sharpness(f, b) for f, b in zip(frames, boxes)])
            score = (sh / (sh.max() + 1e-6)) * np.array([frontal_score(q) for q in pts]) ** 2
            order = [int(i) for i in np.argsort(-score)]
            pick = [order[0]]
            for i in order[1:]:
                if len(pick) == 3:
                    break
                if score[i] > 0.5 * score[order[0]] and all(abs(i - j) >= 3 for j in pick):
                    pick.append(i)
            sess = ort.InferenceSession(model, providers=["CPUExecutionProvider"])
            m = build_depth_mesh([pts[i] for i in pick], [frames[i] for i in pick],
                                 loop_of(fm.FACEMESH_FACE_OVAL), sess, trimesh)
            method = ("depth-" + ("base" if model == DEPTH_ONNX_BASE else "small")) if m is not None else method
    except Exception as e:
        print("depth mesh failed: %r" % (e,), file=sys.stderr)
        m = None if method == "landmarks" else m
    if m is None:
        holes = [loop_of(fm.FACEMESH_LEFT_EYE), loop_of(fm.FACEMESH_RIGHT_EYE)]
        m, _ = build_mesh(pts[-12:], frames[-12:], triangles(fm.FACEMESH_TESSELATION), trimesh, holes=holes)
    m.export(out)
    print(json.dumps({"ok": True, "path": out, "frames": len(pts), "triangles": int(len(m.faces)), "method": method}))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(json.dumps({"ok": False, "error": repr(e)}))
