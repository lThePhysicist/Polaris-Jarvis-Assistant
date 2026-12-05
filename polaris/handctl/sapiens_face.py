"""High-quality face relief with Meta Sapiens (ECCV 2024, human-centric ViT, CC-BY-NC) in PyTorch.
Normals give the fine detail (eyelids, nostrils, lip edges, wrinkles), Sapiens depth the mid-scale shape, MediaPipe's
landmark surface the overall shape. Bands are fused so no source can tilt or bulge the face.
Runs in hand3d's venv: needs torch (CUDA if available) + the .pt2 TorchScript files in assets/weights."""
import os

import cv2
import numpy as np

NORMAL_PT = r"assets\weights\sapiens_normal_0.3b.pt2"
DEPTH_PT = r"assets\weights\sapiens_depth_0.3b.pt2"
H, W = 1024, 768
MEAN = np.array([123.675, 116.28, 103.53], np.float32)
STD = np.array([58.395, 57.12, 57.375], np.float32)


def available():
    try:
        import torch  # noqa: F401
    except Exception:
        return False
    return os.path.exists(NORMAL_PT)


def _run(model, rgb, device, dtype):
    import torch
    x = (cv2.resize(rgb, (W, H), interpolation=cv2.INTER_CUBIC).astype(np.float32) - MEAN) / STD
    t = torch.from_numpy(x.transpose(2, 0, 1)[None]).to(device, dtype)
    with torch.inference_mode():
        y = model(t)
    y = torch.nn.functional.interpolate(y.float(), size=rgb.shape[:2], mode="bilinear", align_corners=False)
    return y[0].cpu().numpy()


class Sapiens:
    """Keeps the depth model loaded for many views (multi-view scan)."""
    def __init__(self, path=DEPTH_PT, normals=True):
        import torch
        self.dev = "cuda" if torch.cuda.is_available() else "cpu"
        self.dtype = torch.float16 if self.dev == "cuda" else torch.float32
        self.m = self._load(path)
        self.n = self._load(NORMAL_PT) if normals and os.path.exists(NORMAL_PT) else None

    def _load(self, path):
        import torch
        try:
            return torch.jit.load(path, map_location=self.dev).eval().to(self.dtype)
        except RuntimeError:                              # not enough GPU memory: everything on the CPU
            self.dev, self.dtype = "cpu", torch.float32
            torch.cuda.empty_cache()
            return torch.jit.load(path, map_location="cpu").eval().float()

    def depth(self, crop_bgr):
        rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB)
        return _run(self.m, rgb, self.dev, self.dtype)[0]

    def normals(self, crop_bgr):
        """Unit normals HxWx3, or None when the normal model is not available."""
        if self.n is None:
            return None
        rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB)
        n = _run(self.n, rgb, self.dev, self.dtype).transpose(1, 2, 0)
        return n / (np.linalg.norm(n, axis=2, keepdims=True) + 1e-6)

    def normals_from_main(self, crop_bgr):
        """Unit normals when this instance was loaded with the normal model as its main model."""
        rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB)
        n = _run(self.m, rgb, self.dev, self.dtype).transpose(1, 2, 0)
        return n / (np.linalg.norm(n, axis=2, keepdims=True) + 1e-6)

    def close(self):
        import torch
        self.m = self.n = None
        if self.dev == "cuda":
            torch.cuda.empty_cache()


def infer(crop_bgr):
    """Returns (normals HxWx3 unit, depth HxW or None) for a BGR crop."""
    import torch
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.float16 if dev == "cuda" else torch.float32
    rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB)
    out = {}
    for key, path in (("n", NORMAL_PT), ("d", DEPTH_PT)):
        if not os.path.exists(path):
            continue
        try:
            m = torch.jit.load(path, map_location=dev).eval().to(dtype)
            out[key] = _run(m, rgb, dev, dtype)
        except RuntimeError:                              # out of GPU memory: CPU is slow but works
            if dev == "cuda":
                torch.cuda.empty_cache()
                m = torch.jit.load(path, map_location="cpu").eval().float()
                out[key] = _run(m, rgb, "cpu", torch.float32)
            else:
                raise
        del m
        if dev == "cuda":
            torch.cuda.empty_cache()
    n = out["n"].transpose(1, 2, 0)
    n /= np.linalg.norm(n, axis=2, keepdims=True) + 1e-6
    return n, (out["d"][0] if "d" in out else None)


def integrate(nx, ny, nz, mask):
    """Frankot-Chellappa: height field whose gradients best match the normals (FFT least squares)."""
    nz = np.where(np.abs(nz) < 0.15, np.sign(nz + 1e-9) * 0.15, nz)
    p, q = -nx / nz, -ny / nz
    p, q = p * mask, q * mask
    h, w = p.shape
    wx = np.fft.fftfreq(w) * 2 * np.pi
    wy = np.fft.fftfreq(h) * 2 * np.pi
    u, v = np.meshgrid(wx, wy)
    den = u ** 2 + v ** 2
    den[0, 0] = 1
    Z = (-1j * u * np.fft.fft2(p) - 1j * v * np.fft.fft2(q)) / den
    Z[0, 0] = 0
    return np.real(np.fft.ifft2(Z)).astype(np.float32)


def _hp(z, s):
    return z - cv2.GaussianBlur(z, (0, 0), s)


def relief(crop_bgr, base, mask, lx, ly, zv):
    """Fused z map (MediaPipe pixel units, negative = closer) for the crop.
    base: landmark surface; mask: face area; lx, ly, zv: landmark pixel positions and z in the crop."""
    n, d = infer(crop_bgr)
    size = max(mask.shape)
    s_low, s_fine = size / 5, size / 30                 # the nose (~1/6 of the face) must sit in the depth band
    m = cv2.GaussianBlur(mask.astype(np.float32), (0, 0), 3)
    # bands: >s_low landmarks, s_fine..s_low Sapiens depth (or landmarks), <s_fine normals
    out = cv2.GaussianBlur(base, (0, 0), s_low if d is not None else s_fine)
    if d is not None:
        dv = d[ly, lx]
        A = np.stack([dv, np.ones_like(dv)], 1)
        coef = np.linalg.lstsq(A, zv, rcond=None)[0]
        for _ in range(2):
            r = np.abs(A @ coef - zv)
            keep = r <= np.percentile(r, 80)
            coef = np.linalg.lstsq(A[keep], zv[keep], rcond=None)[0]
        zd = (coef[0] * d + coef[1]).astype(np.float32)
        out = out + (cv2.GaussianBlur(zd, (0, 0), s_fine) - cv2.GaussianBlur(zd, (0, 0), s_low))
        ref = _hp(zd, s_low)
    else:
        ref = _hp(base, s_low)
    # the normal map's axis signs differ between conventions: pick the integration that agrees with the depth
    best, best_c = None, -2.0
    for sx in (1, -1):
        for sy in (1, -1):
            zn = integrate(sx * n[..., 0], sy * n[..., 1], n[..., 2], m)
            for sz in (1, -1):
                c = np.corrcoef((sz * _hp(zn, s_low))[mask > 0], ref[mask > 0])[0, 1]
                if c > best_c:
                    best, best_c = sz * zn, c
    # Depth scale: MediaPipe's z is known to be flattened, and everything above was fitted to it. Normals carry the
    # true slope of the surface (dz/dx = -nx/nz, scale-free), so measure how much deeper the integrated-normal relief
    # is in the nose/eye-socket band and stretch the fitted surface by that factor.
    inner = cv2.erode(mask, np.ones((15, 15), np.uint8)) > 0
    bn = (cv2.GaussianBlur(best, (0, 0), s_fine) - cv2.GaussianBlur(best, (0, 0), s_low))[inner]
    bo = (cv2.GaussianBlur(out, (0, 0), s_fine) - cv2.GaussianBlur(out, (0, 0), s_low))[inner]
    k = float(np.clip(np.dot(bn, bo) / (np.dot(bo, bo) + 1e-9), 1.0, 3.0))
    print("sapiens depth stretch %.2f" % k, file=__import__("sys").stderr)
    hp = _hp(best, s_fine) * m
    return k * out + hp, float(best_c)
