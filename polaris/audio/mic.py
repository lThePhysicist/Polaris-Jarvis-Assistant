import logging
import time
from collections import deque
import numpy as np
import sounddevice as sd
from polaris.core.events import Level, SpeechStarted

log = logging.getLogger("polaris.mic")
SR = 16000
BLOCK = 512                                  # ~32 ms
CALIB_BLOCKS = int(1.0 * SR / BLOCK)         # ilk 1 sn: ortam gürültüsünü öğren
PRE_ROLL = 0.7                               # sn: konuşma başlamadan önceki sesi de kaydet (ilk kelimeler kaybolmasın)

class Listener:
    """Mikrofonu dinler, cümleleri keser, on_utterance(audio) çağırır.
    - Ortam gürültüsüne uyum sağlar.
    - Kısa gürültü patlamalarını ve sabit gürültüyü (fan, müzik) Whisper'a göndermez.
    - Kısa cümlelerde bitiş için biraz daha bekler (duraklamalarda cümle bölünmesin).
    - Polaris hoparlörden konuşurken (echo_mode) sadece kendi sesinden belirgin yüksek bir ses gelirse 'araya girme' sayar."""
    def __init__(self, cfg, bus, on_utterance):
        self.cfg, self.bus, self.on_utterance = cfg, bus, on_utterance
        self.paused = False          # True: mikrofonu tamamen yok say
        self.echo_mode = False       # True: Polaris hoparlörden konuşuyor, sadece araya girmeyi algıla
        self._stream = None
        self._noise = None
        self._calib = []
        self._recent = deque(maxlen=int(3.0 * SR / BLOCK))
        self._pre = deque(maxlen=int(PRE_ROLL * SR / BLOCK))
        self._out = 0.0              # hoparlöre giden sesin anlık seviyesi (RMS)
        self._k = 1.0                # hoparlör -> mikrofon eko katsayısı (kendi kendine öğrenir)
        self._mute_until = 0.0
        self._reset()
        bus.on(Level, self._on_level)

    def _reset(self):
        self._buf, self._in_speech, self._run, self._silence, self._peak = [], False, 0, 0, 0.0
        self._barge_run = 0
        self._voiced = 0             # konuşma sayılan blok sayısı
        self._rms_hist = []          # cümle boyunca blok seviyeleri (sabit gürültü tespiti için)
        self._pre.clear()

    def mute_for(self, sec):
        """Polaris konuşmayı bitirdikten sonra oda yankısını (kuyruk) duymamak için kısa süre sustur."""
        self._mute_until = time.time() + sec

    def _on_level(self, e):
        if e.source == "out":
            self._out = e.value / 5.0          # Player seviyeyi x5 ölçekleyip yayınlıyor

    def _thr(self):
        # capped: background video/TV raised the noise floor so far that a close headset mic barely got through
        return min(getattr(self.cfg, "VAD_MAX_RMS", 0.03), max(self.cfg.VAD_MIN_RMS, self._noise * self.cfg.VAD_FACTOR))

    def _end_silence(self, dur):
        short = getattr(self.cfg, "END_SILENCE_SHORT", 0.95)
        return max(short, self.cfg.END_SILENCE) if dur < 1.8 else self.cfg.END_SILENCE

    def start(self):
        self._stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32",
                                      blocksize=BLOCK, device=self.cfg.MIC_DEVICE,
                                      callback=self._cb)
        self._stream.start()
        log.info("mikrofon açık")

    def stop(self):
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    def _cb(self, indata, frames, time_info, status):
        try:
            self._process(indata[:, 0].copy())
        except Exception:
            log.exception("mikrofon işleme hatası")

    def _process(self, x):
        if self.paused or time.time() < self._mute_until:
            self._reset()
            self.bus.emit(Level(0.0, "mic"))
            return
        cfg = self.cfg
        rms = float(np.sqrt(np.mean(x * x)))
        self.bus.emit(Level(min(1.0, rms * 12), "mic"))

        if self._noise is None:                       # kalibrasyon (Polaris konuşurken yapılmaz)
            if self.echo_mode:
                return
            self._calib.append(rms)
            if len(self._calib) >= CALIB_BLOCKS:
                self._noise = max(0.0005, float(np.percentile(self._calib, 40)))
                log.info("ortam gürültüsü %.4f, konuşma eşiği %.4f", self._noise, self._thr())
            return

        thr = self._thr()

        if self.echo_mode and not self._in_speech:    # Polaris konuşuyor: eko mu, sen mi?
            self._pre.append(x)
            out = self._out
            gate = max(thr * 2.0, self._k * out * cfg.BARGE_FACTOR)
            if rms > gate:
                self._barge_run += 1
                if self._barge_run >= 4:              # ~130 ms eko seviyesinin üstünde = araya girdin
                    self._barge_run = 0
                    self._in_speech = True
                    self._buf = list(self._pre)[-16:]
                    self._silence, self._peak, self._voiced = 0, rms, 5
                    self._rms_hist = [rms]
                    self.bus.emit(SpeechStarted())
            else:
                self._barge_run = 0
                if out > 0.01:                        # eko katsayısını öğren (sadece sen konuşmuyorken)
                    self._k = 0.97 * self._k + 0.03 * min(rms / out, 2.0)
            return

        if not self._in_speech:
            self._recent.append(rms)
            if len(self._recent) >= 30:               # gürültü tabanını sürekli güncelle
                self._noise = max(0.0005, float(np.percentile(self._recent, 30)))
            self._pre.append(x)
            if rms > thr:
                self._run += 1
                if self._run >= 3:                    # ~100 ms ardışık ses = konuşma başladı
                    self._in_speech = True
                    self._buf = list(self._pre)
                    self._silence, self._peak, self._voiced = 0, rms, self._run
                    self._rms_hist = [rms]
                    self.bus.emit(SpeechStarted())
            else:
                self._run = 0
            return

        self._buf.append(x)
        self._rms_hist.append(rms)
        if rms > thr:
            self._voiced += 1
        self._peak = max(self._peak * 0.995, rms)     # konuşma zirvesi (yavaş sönen)
        quiet = rms < max(thr, 0.22 * self._peak)     # zirvenin %22'si (~-13 dB); %35 son kelimeleri kesiyordu, %15 arka plan sesinde hiç bitmiyordu
        self._silence = self._silence + 1 if quiet else 0
        dur = len(self._buf) * BLOCK / SR
        if self._silence * BLOCK / SR > self._end_silence(dur) or dur > cfg.MAX_UTTERANCE:
            self._finish(dur)

    def _finish(self, dur):
        audio = np.concatenate(self._buf)
        voiced_s = self._voiced * BLOCK / SR
        hist = np.array(self._rms_hist) if self._rms_hist else np.zeros(1)
        cv = float(hist.std() / (hist.mean() + 1e-9))      # konuşma dalgalıdır, fan/müzik düzdür
        self._reset()
        if dur < self.cfg.MIN_UTTERANCE or voiced_s < self.cfg.MIN_VOICED:
            log.debug("kısa gürültü atıldı (%.2fs, konuşma %.2fs)", dur, voiced_s)
            return
        if dur >= self.cfg.MAX_UTTERANCE - 0.1 and cv < 0.4:
            self._noise = max(self._noise, float(np.percentile(hist, 30)))     # sabit gürültüye uyum sağla
            log.info("sabit gürültü atıldı, eşik %.4f'e yükseldi", self._thr())
            return
        self.on_utterance(audio)