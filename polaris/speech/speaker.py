"""Speaker verification: Jarvis only obeys the enrolled voice (yours).
sherpa-onnx + WeSpeaker ResNet34 (VoxCeleb, English) embeddings; ~20-50 ms per utterance on CPU.
Enroll by voice: "learn my voice" -> say 5 sentences. Profile: ~/.jarvis_cache/voice_profile.npy"""
import logging
import os
import threading

import numpy as np

log = logging.getLogger("polaris.speaker")

CACHE = os.path.join(os.path.expanduser("~"), ".jarvis_cache")
MODEL = os.path.join(CACHE, "models", "speaker.onnx")
PROFILE = os.path.join(CACHE, "voice_profile.npy")
ENROLL_SAMPLES = 5
GATE = None                                     # the running SpeakerGate, set by the assistant at boot


class SpeakerGate:
    def __init__(self, cfg):
        self.threshold = float(getattr(cfg, "SPEAKER_THRESHOLD", 0.45))
        self.enabled = bool(getattr(cfg, "SPEAKER_VERIFY", True))
        self._ext, self._lock = None, threading.Lock()
        self.profile = np.load(PROFILE) if os.path.exists(PROFILE) else None
        self.enrolling = None                   # list of embeddings while enrolling
        if self.enabled:
            try:
                import sherpa_onnx
                self._ext = sherpa_onnx.SpeakerEmbeddingExtractor(
                    sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=MODEL, num_threads=2))
                log.info("speaker check on (%s)", "enrolled" if self.profile is not None else "not enrolled yet")
            except Exception as e:
                log.warning("speaker check unavailable: %s", e)
                self.enabled = False

    @property
    def active(self):
        """Filtering only happens once a voice is enrolled."""
        return self.enabled and self._ext is not None and self.profile is not None

    def embed(self, audio):
        a = np.asarray(audio)
        a = a.astype(np.float32) / 32768.0 if a.dtype == np.int16 else a.astype(np.float32)
        with self._lock:
            s = self._ext.create_stream()
            s.accept_waveform(16000, a.ravel())
            s.input_finished()
            e = np.array(self._ext.compute(s), dtype=np.float32)
        return e / (np.linalg.norm(e) + 1e-9)

    def score(self, audio):
        return float(np.dot(self.embed(audio), self.profile))

    def is_owner(self, audio):
        """True = your voice (or no check possible). Very short clips get a little more slack."""
        if not self.active:
            return True
        try:
            sec = len(audio) / 16000.0
            sc = self.score(audio)
        except Exception as e:
            log.warning("speaker check failed: %s", e)
            return True
        thr = self.threshold - (0.08 if sec < 1.0 else 0.0)
        log.info("speaker score %.2f (%.1fs, threshold %.2f)", sc, sec, thr)
        return sc >= thr

    # ---------- enrollment ----------
    def start_enroll(self):
        if not self.enabled or self._ext is None:
            return False
        self.enrolling = []
        return True

    def add_enroll(self, audio):
        """Returns how many samples are still needed (0 = done, profile saved)."""
        if len(audio) / 16000.0 < 1.0:          # too short to describe a voice well
            return ENROLL_SAMPLES - len(self.enrolling)
        self.enrolling.append(self.embed(audio))
        left = ENROLL_SAMPLES - len(self.enrolling)
        if left <= 0:
            p = np.mean(self.enrolling, axis=0)
            self.profile = p / np.linalg.norm(p)
            os.makedirs(CACHE, exist_ok=True)
            np.save(PROFILE, self.profile)
            sims = [float(np.dot(e, self.profile)) for e in self.enrolling]
            log.info("voice enrolled; sample similarity %.2f-%.2f", min(sims), max(sims))
            self.enrolling = None
        return max(0, left)

    def forget(self):
        self.profile = None
        if os.path.exists(PROFILE):
            os.remove(PROFILE)
