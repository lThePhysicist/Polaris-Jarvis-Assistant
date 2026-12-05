import logging
import queue
import threading
import time
import sounddevice as sd
from polaris.core.events import StateChanged, WakeDetected

log = logging.getLogger("polaris.wakeword")
FRAME = 1280                                  # 80 ms @ 16 kHz

class WakeWordDetector:
    """'Hey Jarvis' gibi hazır bir uyandırma modelini (openWakeWord) ayrı bir mikrofon akışında sürekli dinler.
    Whisper'ı beklemez: kelime biter bitmez WakeDetected yayınlanır. Asistan konuşurken durur."""
    def __init__(self, cfg, bus):
        self.cfg, self.bus = cfg, bus
        self.paused = False
        self._q = queue.Queue(maxsize=60)
        self._stop = threading.Event()
        self._stream = None
        self._last = 0.0
        self._last_log = 0.0
        bus.on(StateChanged, lambda e: setattr(self, "paused", e.state == "speaking"))

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="wakeword").start()

    def stop(self):
        self._stop.set()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass

    def _load(self):
        from openwakeword.model import Model
        try:
            return Model(wakeword_models=[self.cfg.WAKE_MODEL], inference_framework="onnx")
        except Exception:
            log.info("uyandırma modelleri indiriliyor (internet gerekir)...")
            from openwakeword.utils import download_models
            download_models()
            return Model(wakeword_models=[self.cfg.WAKE_MODEL], inference_framework="onnx")

    def _cb(self, indata, frames, time_info, status):
        try:
            self._q.put_nowait(indata[:, 0].copy())
        except queue.Full:
            pass

    def _run(self):
        try:
            model = self._load()
        except Exception:
            log.exception("openWakeWord yüklenemedi; Whisper tabanlı uyandırma kullanılacak (WAKE_ENGINE='whisper')")
            return
        self._stream = sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=FRAME,
                                      device=self.cfg.MIC_DEVICE, callback=self._cb)
        self._stream.start()
        thr = self.cfg.WAKE_THRESHOLD
        log.info("uyandırma motoru hazır: '%s' (eşik %.2f) - en hızlı uyanma için 'Hey Jarvis' de", self.cfg.WAKE_MODEL, thr)
        while not self._stop.is_set():
            try:
                frame = self._q.get(timeout=0.3)
            except queue.Empty:
                continue
            if self.paused:
                continue
            try:
                scores = model.predict(frame)
            except Exception:
                log.exception("uyandırma tahmini hatası")
                continue
            score = max(scores.values()) if scores else 0.0
            now = time.time()
            if getattr(self.cfg, "WAKE_LOG_SCORES", False) and 0.25 <= score < thr and now - self._last_log > 0.6:
                self._last_log = now
                log.info("wake skoru %.2f (eşik %.2f altında)", score, thr)
            if score >= thr and now - self._last > 2.0:
                self._last = now
                self.bus.emit(WakeDetected(float(score)))
                try:
                    model.reset()
                except Exception:
                    pass