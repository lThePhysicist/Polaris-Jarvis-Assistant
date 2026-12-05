import logging
import os
import subprocess
import tempfile
import time
import uuid
import wave
import numpy as np

log = logging.getLogger("polaris.tts")

def _read_wav(path):
    with wave.open(path, "rb") as w:
        sr, ch = w.getframerate(), w.getnchannels()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    return data, sr

class SapiTTS:
    """Windows'un yerleşik sesi (SAPI) / Linux'ta espeak-ng, pyttsx3 üzerinden (çevrimdışı).
    Önce wav'a yazar, sonra biz çalarız ki seviyeyi ölçebilelim."""
    def __init__(self, hints, rate=195):
        self.hints, self.rate = hints, rate

    def synthesize(self, text):
        import pyttsx3
        try:
            import comtypes
            comtypes.CoInitialize()
        except Exception:
            pass
        path = os.path.join(tempfile.gettempdir(), f"polaris_{uuid.uuid4().hex}.wav")
        engine = pyttsx3.init()
        voices = engine.getProperty("voices")
        chosen = None
        for hint in self.hints:
            for v in voices:
                if hint in f"{v.id} {v.name} {getattr(v, 'languages', '')}".lower():
                    chosen = v
                    break
            if chosen:
                break
        if chosen:
            engine.setProperty("voice", chosen.id)
        else:
            log.warning("Eşleşen ses yok. Kurulu sesler: %s", [v.name for v in voices])
        engine.setProperty("rate", self.rate)
        engine.save_to_file(text, path)
        engine.runAndWait()
        engine.stop()
        try:
            return _read_wav(path)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

class PiperTTS:
    """Piper (yerel, doğal ses). piper.exe + .onnx ses dosyası gerekir."""
    def __init__(self, exe, voice, speed=1.0):
        self.exe, self.voice, self.speed = exe, voice, speed

    def synthesize(self, text):
        out = os.path.join(tempfile.gettempdir(), f"polaris_{uuid.uuid4().hex}.wav")
        cmd = [self.exe, "--model", self.voice, "--output_file", out]
        if self.speed and abs(self.speed - 1.0) > 0.01:
            cmd += ["--length_scale", str(self.speed)]
        subprocess.run(cmd, input=text.encode("utf-8"), check=True, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))   # 0 on Linux
        try:
            return _read_wav(out)
        finally:
            try:
                os.remove(out)
            except OSError:
                pass

class FallbackTTS:
    """Birincil ses (Piper) hata verirse Windows sesine döner."""
    def __init__(self, primary, secondary):
        self.primary, self.secondary = primary, secondary

    def synthesize(self, text):
        try:
            return self.primary.synthesize(text)
        except Exception as e:
            err = getattr(e, "stderr", b"") or b""
            log.warning("Piper başarısız (%s %s), Windows sesine dönülüyor", e, err[-300:])
            return self.secondary.synthesize(text)

class CachedTTS:
    """Aynı cümleyi tekrar üretmez ("Yes?", "Done." gibi) ve üretim süresini loglar."""
    def __init__(self, inner, max_items=64):
        self.inner, self.max_items = inner, max_items
        self._cache = {}

    def synthesize(self, text):
        hit = self._cache.get(text)
        if hit is not None:
            return hit
        t0 = time.time()
        out = self.inner.synthesize(text)
        log.info("TTS %.1fs: %s", time.time() - t0, text[:50])
        if len(self._cache) >= self.max_items:
            self._cache.pop(next(iter(self._cache)))
        self._cache[text] = out
        return out

def make_tts(cfg):
    sapi = SapiTTS(cfg.SAPI_VOICE_HINTS, cfg.SAPI_RATE)
    if cfg.PIPER_EXE and cfg.PIPER_VOICE:
        if os.path.exists(cfg.PIPER_EXE) and os.path.exists(cfg.PIPER_VOICE):
            log.info("TTS: Piper (%s)", os.path.basename(cfg.PIPER_VOICE))
            return CachedTTS(FallbackTTS(PiperTTS(cfg.PIPER_EXE, cfg.PIPER_VOICE, cfg.PIPER_SPEED), sapi))
        log.warning("Piper yolları bulunamadı, Windows sesi kullanılıyor: %s | %s", cfg.PIPER_EXE, cfg.PIPER_VOICE)
    log.info("TTS: Windows SAPI")
    return CachedTTS(sapi)