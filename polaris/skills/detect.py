"""Fast local detectors for scene analysis (CPU, ~0.3-1 s, no GPU so they never fight the LLMs for VRAM):
- YOLOX-S (OpenCV zoo, Apache-2.0): 80 COCO classes -> every person, car, chair, cup... with boxes.
- YuNet (OpenCV zoo, MIT): face boxes. Detection only: it says *where* a face is, never *who* it is.
Models live in ~/Projects/polaris/models/vision/ (downloaded once from github.com/opencv/opencv_zoo)."""
import logging
import os
import numpy as np

log = logging.getLogger("polaris.detect")
DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "models", "vision")
YOLOX = os.path.join(DIR, "object_detection_yolox_2022nov.onnx")
YUNET = os.path.join(DIR, "face_detection_yunet_2023mar.onnx")

COCO = ("person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat", "traffic light",
        "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep", "cow", "elephant",
        "bear", "zebra", "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard",
        "sports ball", "kite", "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket", "bottle",
        "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange", "broccoli",
        "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant", "bed", "dining table", "toilet",
        "tv", "laptop", "mouse", "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
        "refrigerator", "book", "clock", "vase", "scissors", "teddy bear", "hair drier", "toothbrush")
ANIMALS = {"bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe"}
_yolo = None


def _session():
    global _yolo
    if _yolo is None:
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = max(2, (os.cpu_count() or 4) // 2)     # half the cores: the stage keeps rendering
        _yolo = ort.InferenceSession(YOLOX, so, providers=["CPUExecutionProvider"])
    return _yolo

def objects(rgb, conf=0.35, nms=0.45, size=640):
    """rgb: HxWx3 uint8 -> [(label, score, [x1,y1,x2,y2] in px)]"""
    import cv2
    h, w = rgb.shape[:2]
    r = min(size / h, size / w)
    nh, nw = int(round(h * r)), int(round(w * r))
    pad = np.full((size, size, 3), 114, np.uint8)
    pad[:nh, :nw] = cv2.resize(rgb[:, :, ::-1], (nw, nh), interpolation=cv2.INTER_LINEAR)   # model expects BGR
    blob = pad.transpose(2, 0, 1)[None].astype(np.float32)
    out = _session().run(None, {"images": blob})[0][0]                                     # (8400, 85)
    grids, strides = [], []
    for s in (8, 16, 32):                                                                   # YOLOX head decoding
        g = size // s
        yv, xv = np.meshgrid(np.arange(g), np.arange(g), indexing="ij")
        grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
        strides.append(np.full((g * g, 1), s))
    grids, strides = np.concatenate(grids), np.concatenate(strides)
    xy = (out[:, :2] + grids) * strides
    wh = np.exp(out[:, 2:4]) * strides
    scores = out[:, 4:5] * out[:, 5:]
    cls = scores.argmax(1)
    sc = scores[np.arange(len(cls)), cls]
    keep = sc > conf
    xy, wh, cls, sc = xy[keep], wh[keep], cls[keep], sc[keep]
    boxes = np.concatenate((xy - wh / 2, wh), 1) / r                                        # x, y, w, h in original px
    res = []
    if len(boxes):
        idx = cv2.dnn.NMSBoxesBatched(boxes.tolist(), sc.tolist(), cls.tolist(), conf, nms)
        for i in np.array(idx).reshape(-1):
            x, y, bw, bh = boxes[i]
            res.append((COCO[int(cls[i])], float(sc[i]),
                        [max(0.0, x), max(0.0, y), min(float(w), x + bw), min(float(h), y + bh)]))
    res.sort(key=lambda t: -t[1])
    return res

def faces(rgb, conf=0.6, max_side=1600):
    """rgb -> [(score, [x1,y1,x2,y2] px)]. Upscales small screenshots a bit so far-away faces are found."""
    import cv2
    h, w = rgb.shape[:2]
    k = min(2.0, max_side / max(h, w))
    img = cv2.resize(rgb[:, :, ::-1], (int(w * k), int(h * k))) if abs(k - 1) > 0.05 else rgb[:, :, ::-1].copy()
    det = cv2.FaceDetectorYN.create(YUNET, "", (img.shape[1], img.shape[0]), conf, 0.3, 5000)
    _, found = det.detect(img)
    out = []
    for f in found if found is not None else []:
        x, y, fw, fh, s = f[0], f[1], f[2], f[3], f[-1]
        out.append((float(s), [max(0.0, x / k), max(0.0, y / k), min(float(w), (x + fw) / k), min(float(h), (y + fh) / k)]))
    out.sort(key=lambda t: (t[1][0], t[1][1]))                                               # left to right
    return out

def _tiles(h, w, tile, overlap=0.25):
    step = int(tile * (1 - overlap))
    ys = list(range(0, max(1, h - tile), step)) + [max(0, h - tile)]
    xs = list(range(0, max(1, w - tile), step)) + [max(0, w - tile)]
    return sorted({(y, x) for y in ys for x in xs})

def _merge(dets, iou=0.5):
    """NMS across tiles: dets = [(label, score, box)]"""
    import cv2
    if not dets:
        return []
    boxes = [[b[0], b[1], b[2] - b[0], b[3] - b[1]] for _, _, b in dets]
    labels = sorted({l for l, _, _ in dets})
    idx = cv2.dnn.NMSBoxesBatched(boxes, [s for _, s, _ in dets], [labels.index(l) for l, _, _ in dets], 0.0, iou)
    return [dets[i] for i in np.array(idx).reshape(-1)]

def _inside(a, b):
    """share of box a that lies inside box b"""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return ix * iy / max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))

def _drop_parts(full, tiled):
    """Tiles cut a big, close person into pieces and each piece looks like 'a person' (a single selfie gave 6 people).
    Keep a tile detection only if it isn't mostly inside a same-label box found on the whole image."""
    return [t for t in tiled if not any(f[0] == t[0] and _inside(t[2], f[2]) > 0.6 for f in full)]

def objects_tiled(rgb, conf=0.25):
    """Crowds: small far-away people vanish when 1920 px are squeezed to 640. Detect on the whole image and on
    overlapping tiles (SAHI-style), then merge. ~1 s on CPU for a 1080p screenshot."""
    h, w = rgb.shape[:2]
    full = objects(rgb, conf=max(conf, 0.35))
    parts = []
    if max(h, w) > 900:
        tile = max(512, min(h, w) // 2)
        for y, x in _tiles(h, w, tile):
            for l, s, b in objects(rgb[y:y + tile, x:x + tile], conf=conf):
                cut = b[0] < 2 or b[1] < 2 or b[2] > tile - 2 or b[3] > tile - 2     # touches the tile edge
                if cut and max(b[2] - b[0], b[3] - b[1]) > 0.45 * tile:            # = a big thing sliced by the tile
                    continue
                parts.append((l, s, [b[0] + x, b[1] + y, b[2] + x, b[3] + y]))
    return sorted(_merge(full + _drop_parts(full, parts)), key=lambda t: -t[1])

def faces_tiled(rgb, conf=0.5):
    """Small 320 px tiles upscaled 3x: far-away faces in a street photo are only ~15 px (measured on a night
    Times Square shot: 8 faces at 0.6/whole image -> 15 at 0.5/320 px tiles, same ~1.3 s)."""
    h, w = rgb.shape[:2]
    full = [("face", s, b) for s, b in faces(rgb, max(conf, 0.6))]
    parts = []
    if max(h, w) > 600:
        tile = 320
        for y, x in _tiles(h, w, tile):
            for s, b in faces(rgb[y:y + tile, x:x + tile], conf, max_side=tile * 3):
                if max(b[2] - b[0], b[3] - b[1]) > 0.5 * tile:       # a close-up face sliced by a tile: whole-image pass has it
                    continue
                parts.append(("face", s, [b[0] + x, b[1] + y, b[2] + x, b[3] + y]))
    out = [(s, b) for _, s, b in _merge(full + _drop_parts(full, parts), 0.4)]
    out.sort(key=lambda t: (round(t[1][1] / max(1, h) * 4), t[1][0]))      # rows, then left to right
    return out

def available():
    return os.path.isfile(YOLOX) and os.path.isfile(YUNET)
