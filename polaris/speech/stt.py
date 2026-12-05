import inspect
import logging
import os
import re
import sys
import time
import numpy as np

log = logging.getLogger("polaris.stt")

_HALLUC = re.compile(
    r"follow\s+us\s+on\s+\w+|thanks?\s+for\s+watching|please\s+subscribe|like\s+and\s+subscribe"
    r"|subscribe\s+to\s+(?:my|our|the)\s+channel|subtitles?\s+by\s+[\w .]+|www\.\S+", re.I)

def _add_nvidia_dll_dirs():
    """pip ile kurulan nvidia-cublas/cudnn DLL klasörlerini Windows'ta yüklenebilir yapar.
    Linux: LD_LIBRARY_PATH is read only at process start, so the .so files are preloaded (RTLD_GLOBAL) instead;
    ctranslate2 then finds libcublas.so.12 / libcudnn*.so.9 already in memory."""
    if sys.platform != "win32":
        import ctypes
        import glob
        try:
            import nvidia
            roots = list(nvidia.__path__)
        except Exception:
            return
        # dependency order: cublasLt before cublas, cudnn core before its sub-libraries
        order = ("libcublasLt.so", "libcublas.so", "libnvrtc.so", "libcudnn.so", "libcudnn_")
        libs = sorted({p for r in roots for p in glob.glob(os.path.join(r, "*", "lib", "lib*.so*"))},
                      key=lambda p: next((i for i, k in enumerate(order) if os.path.basename(p).startswith(k)), 99))
        for p in libs:
            try:
                ctypes.CDLL(p, mode=ctypes.RTLD_GLOBAL)
            except OSError:
                pass
        return
    try:
        import nvidia
        roots = list(nvidia.__path__)
    except Exception:
        return
    for root in roots:
        for sub in os.listdir(root):
            d = os.path.join(root, sub, "bin")
            if os.path.isdir(d):
                os.add_dll_directory(d)
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")

class STT:
    """faster-whisper ile yerel konuşma tanıma. GPU açılamazsa ya da çalışırken hata verirse otomatik CPU'ya geçer.
    Özel isim listesi (vocabulary.txt) hem ipucu olarak verilir hem de yanlış duyulanları düzeltir."""
    def __init__(self, cfg, vocab=None):
        from faster_whisper import WhisperModel
        self._WM, self.cfg, self.vocab = WhisperModel, cfg, vocab
        self.lang, self.prompt = cfg.LANGUAGE, cfg.STT_PROMPT
        self.model, self.device = None, "cpu"
        log.info("Whisper '%s' yükleniyor...", cfg.STT_MODEL)
        if cfg.STT_DEVICE == "cuda":
            _add_nvidia_dll_dirs()
            try:
                self.model = self._make("cuda", cfg.STT_COMPUTE)
                self._warmup()
                self.device = "cuda"
                log.info("Whisper ekran kartında çalışıyor (%s)", cfg.STT_COMPUTE)
            except Exception as e:
                log.warning("GPU açılamadı (%s), CPU'ya dönülüyor", e)
                self.model = None
        if self.model is None:
            self._to_cpu()
        self._has_hot = "hotwords" in inspect.signature(self.model.transcribe).parameters

    def _make(self, device, compute):
        kw = dict(device=device, compute_type=compute)
        if device == "cpu":
            kw["cpu_threads"] = self.cfg.STT_THREADS or max(4, (os.cpu_count() or 8) // 2)
        try:
            return self._WM(self.cfg.STT_MODEL, local_files_only=True, **kw)     # önbellekten, internetsiz
        except Exception:
            log.info("model önbellekte yok ya da açılamadı, deneniyor (internet gerekebilir)...")
            return self._WM(self.cfg.STT_MODEL, **kw)

    def _to_cpu(self):
        self.model = self._make("cpu", "int8")
        self._warmup()
        self.device = "cpu"
        log.info("Whisper CPU'da çalışıyor (int8)")

    def _warmup(self):
        segs, _ = self.model.transcribe(np.zeros(16000, dtype=np.float32), language=self.lang, beam_size=1)
        list(segs)

    def transcribe(self, audio) -> str:
        try:
            return self._run(audio)
        except Exception as e:
            if self.device == "cuda":
                log.warning("GPU hatası (%s): CPU'ya geçiliyor", e)
                self._to_cpu()
                return self._run(audio)
            raise

    def _run(self, audio):
        t0 = time.time()
        kw = dict(language=self.lang, beam_size=1, vad_filter=True, without_timestamps=True,
                  condition_on_previous_text=False, initial_prompt=self.prompt or None, temperature=0.0)
        if self._has_hot:
            hot = ", ".join(x for x in (self.cfg.NAME, self.vocab.hotwords() if self.vocab else "") if x)
            if hot:
                kw["hotwords"] = hot
        segs, _ = self.model.transcribe(audio, **kw)
        parts = []
        for s in segs:
            if s.no_speech_prob > 0.6 and s.avg_logprob < -1.0:
                continue
            parts.append(s.text.strip())
        text = _HALLUC.sub("", " ".join(parts).strip())
        text = re.sub(r"\s{2,}", " ", text).strip(" .,")
        half = len(text) // 2
        if len(text) > 20 and text[:half].strip() == text[half:].strip():
            text = text[:half].strip()
        words = re.findall(r"[a-z']+", text.lower())
        if len(words) >= 5 and len(set(words)) / len(words) <= 0.5:
            log.info("tekrarlı metin filtrelendi: %s", text)
            text = ""
        if self.vocab and text and self.vocab.recited(text):
            log.info("hotword listesi uydurması atıldı: %s", text)
            text = ""
        if self.vocab and text:
            fixed = self.vocab.correct(text)
            if fixed != text:
                log.info("kelime düzeltme: %s -> %s", text, fixed)
            text = fixed
        # "WhatsApp" in the hotwords makes Whisper hear "What's the name of the song?" as "WhatsApp the name..."
        fixed = re.sub(r"\bWhats\s*App\b(?=\s+(?:the|going|happening|up|on|that|this|is|playing|wrong|new|next|it|your|my)\b)",
                       "What's", text, flags=re.I)
        if fixed != text:
            log.info("kelime düzeltme: %s -> %s", text, fixed)
            text = fixed
        log.info("STT %.1fs (%s): %s", time.time() - t0, self.device, text)
        return text