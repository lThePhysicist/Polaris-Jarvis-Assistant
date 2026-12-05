import threading
import numpy as np
import sounddevice as sd
from polaris.core.events import Level

class Player:
    """Sesi çalarken o anda çalınan parçanın seviyesini yayınlar: hologram gerçek sesle senkron kalır."""
    def __init__(self, bus):
        self.bus = bus
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def play(self, samples, sr):
        samples = np.asarray(samples, dtype=np.float32)
        peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
        if peak > 1.0:
            samples = samples / peak
        self._stop.clear()
        done = threading.Event()
        pos = [0]

        def cb(outdata, frames, time_info, status):
            if self._stop.is_set():
                raise sd.CallbackStop
            chunk = samples[pos[0]:pos[0] + frames]
            n = len(chunk)
            outdata[:n, 0] = chunk
            if n < frames:
                outdata[n:, 0] = 0
            if n:
                level = float(np.sqrt(np.mean(chunk * chunk))) * 5
                self.bus.emit(Level(min(1.0, level), "out"))
            pos[0] += n
            if pos[0] >= len(samples):
                raise sd.CallbackStop

        with sd.OutputStream(samplerate=sr, channels=1, dtype="float32",
                             blocksize=1024, callback=cb, finished_callback=done.set):
            done.wait()
        self.bus.emit(Level(0.0, "out"))