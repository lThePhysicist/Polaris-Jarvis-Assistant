import numpy as np
import sounddevice as sd

def chime(volume=0.16):
    """Uyanma bipi (kısa, iki notalı). Engellemez."""
    try:
        sr = 24000
        t = np.linspace(0, 0.17, int(sr * 0.17), False)
        t2 = np.maximum(t - 0.07, 0)
        tone = np.sin(2 * np.pi * 880 * t) * np.exp(-t * 16)
        tone += np.sin(2 * np.pi * 1320 * t2) * np.exp(-t2 * 20) * (t > 0.07)
        sd.play((tone * volume).astype(np.float32), sr)
    except Exception:
        pass