import logging
from collections import defaultdict
from dataclasses import dataclass

log = logging.getLogger("polaris.bus")

@dataclass
class StateChanged:
    state: str                     # idle | listening | thinking | speaking | confirming

@dataclass
class Level:
    value: float                   # 0..1
    source: str                    # "mic" | "out"

@dataclass
class Heard:
    text: str

@dataclass
class Say:
    text: str

@dataclass
class ConfirmPrompt:
    text: str | None

@dataclass
class Awake:
    on: bool

@dataclass
class SpeechStarted:
    pass

@dataclass
class WakeDetected:
    score: float                   # "Hey Jarvis" duyuldu (openWakeWord)

@dataclass
class Card:
    data: dict                     # sahne kartı (kind: answer | research | news | images | stat | _nav)

class Bus:
    """Basit olay yolu: emit edilen olay, o tipe abone herkese aynı thread'de iletilir."""
    def __init__(self):
        self._subs = defaultdict(list)

    def on(self, event_type, fn):
        self._subs[event_type].append(fn)

    def emit(self, event):
        for fn in self._subs[type(event)]:
            try:
                fn(event)
            except Exception:
                log.exception("olay işleyicisi hata verdi: %s", type(event).__name__)