import os

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")      # HuggingFace uyarı gürültüsünü kapat

from polaris.core import doctor
doctor.prepare_qt_env()                                   # Wayland -> Qt over XWayland (must be before Qt import)

import json
import logging
import queue
import signal
import sys
import threading
from PySide6.QtCore import QCoreApplication, QTimer, Qt
from PySide6.QtWidgets import QApplication

# QtWebEngine, QApplication'dan ÖNCE import edilmeli. Yüklenemezse tam ekran sahne devre dışı kalır.
_STAGE_ERR = None
try:
    from polaris.ui.stage import StageWindow
except Exception as _e:                                   # noqa: BLE001
    StageWindow, _STAGE_ERR = None, _e

from polaris.assistant import Assistant
from polaris.audio.mic import Listener
from polaris.audio.player import Player
from polaris.brain import build_brain
from polaris.core.config import Config
from polaris.core.context import Context
from polaris.core.events import Awake, Bus, Card, ConfirmPrompt, Heard, Level, Say, StateChanged
from polaris.core.vocab import Vocabulary
from polaris.inputs.console import start_console
from polaris.inputs.hotkeys import Hotkeys
from polaris.llm.ollama import OllamaClient
from polaris.skills import build_registry
from polaris.speech.stt import STT
from polaris.speech.tts import make_tts
from polaris.speech.wakeword import WakeWordDetector
from polaris.ui.bridge import UiBridge
from polaris.ui.overlay import Overlay
from polaris.ui.tray import make_tray

LOG_FILE = os.path.join(os.path.expanduser("~"), ".jarvis_cache", "polaris.log")

def _setup_io():
    """UTF-8 console (so Beşiktaş/Panevėžys print correctly) + a log file that also works without a console
    (pythonw / autostart has no stdout at all)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    from logging.handlers import RotatingFileHandler
    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    handlers = [RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=2, encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s", handlers=handlers)

_MUTEX = None
QUIT_MARK = os.path.join(os.path.expanduser("~"), ".jarvis_cache", "user_quit")

def _mark_user_quit():
    """Tells the supervisor that YOU closed Jarvis (tray / hotkey / 'quit'), so it should not restart it."""
    logging.info("quit requested by the user")
    try:
        open(QUIT_MARK, "w").close()
    except OSError:
        pass

def _single_instance():
    """Only one Jarvis may listen to the microphone. Returns False if another one is already running."""
    global _MUTEX
    import sys
    if sys.platform != "win32":                    # Linux: flock on a lock file, released automatically on exit
        import fcntl
        _MUTEX = open(os.path.join(os.path.expanduser("~"), ".jarvis_cache", "jarvis.lock"), "w")
        try:
            fcntl.flock(_MUTEX, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _MUTEX = k32.CreateMutexW(None, False, "Local\\PolarisJarvisAssistant")
    return ctypes.get_last_error() != 183          # ERROR_ALREADY_EXISTS

def main():
    """Kablolama noktası: her şey burada oluşturulur ve bağlanır. İş mantığı burada yok."""
    _setup_io()
    if not _single_instance():
        logging.warning("Jarvis is already running (tray icon). Not starting a second copy.")
        return
    for noisy in ("httpx", "httpx2", "httpcore", "huggingface_hub", "primp", "faster_whisper", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    for quiet in ("ddgs", "ddgs.ddgs"):
        logging.getLogger(quiet).setLevel(logging.CRITICAL)

    try:
        doctor.check()                                    # logs OS/session + installs the GNOME shell extension
    except Exception:                                     # noqa: BLE001
        logging.exception("startup self-check failed")
    cfg = Config()
    from polaris.core import privacy
    privacy.set_private(cfg.PRIVATE_MODE)
    bus = Bus()
    ctx = Context()
    vocab = Vocabulary(cfg.VOCAB_FILE)

    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    qt = QApplication(sys.argv)
    qt.setQuitOnLastWindowClosed(False)
    bridge = UiBridge()
    bus.on(StateChanged, lambda e: bridge.state.emit(e.state))
    bus.on(Level, lambda e: bridge.level.emit(float(e.value), e.source))
    bus.on(Say, lambda e: bridge.say.emit(e.text))
    bus.on(Heard, lambda e: bridge.heard.emit(e.text))
    bus.on(ConfirmPrompt, lambda e: bridge.confirm.emit(e.text or ""))
    bus.on(Awake, lambda e: bridge.awake.emit(e.on))
    bus.on(Card, ctx.set_card)
    bus.on(Card, lambda e: bridge.card.emit(json.dumps(e.data, ensure_ascii=True)))
    bridge.quit_requested.connect(_mark_user_quit)
    bridge.quit_requested.connect(qt.quit)

    overlay = Overlay(bridge, cfg)
    overlay.show()
    bridge.overlay_hide.connect(lambda h: overlay.hide() if h else (None if ctx.stage_visible else overlay.show()))
    from polaris.skills import scene as _scene
    _scene.HIDE_OVERLAY = bridge.overlay_hide.emit
    tray = make_tray(qt, cfg.NAME, bridge.quit_requested.emit)       # referansı sakla

    stage = None
    if StageWindow is not None:
        stage = StageWindow(bridge, cfg)
        stage.visibility_changed.connect(lambda v: overlay.hide() if v else overlay.show())
        stage.visibility_changed.connect(lambda v: setattr(ctx, "stage_visible", v))
        from polaris.handctl import HandControl
        hands_ctl = HandControl(cfg, bridge.hand.emit)
        stage.visibility_changed.connect(lambda v: threading.Thread(target=hands_ctl.start if v else hands_ctl.stop, daemon=True).start())
        qt.aboutToQuit.connect(hands_ctl.stop)
        bridge.stage_request.connect(lambda v: stage.show_stage() if v else stage.hide_stage())
    else:
        logging.warning("Tam ekran sahne kapalı (QtWebEngine yüklenemedi: %s). Çözüm: pip install PySide6-Addons", _STAGE_ERR)

    signal.signal(signal.SIGINT, lambda *a: qt.quit())
    wake_timer = QTimer()
    wake_timer.timeout.connect(lambda: None)
    wake_timer.start(300)

    inbox = queue.Queue()
    llm = OllamaClient(cfg)
    from polaris.core import memory
    memory.set_llm(llm)
    threading.Thread(target=llm.available, daemon=True).start()
    registry = build_registry(
        cfg, llm,
        notify=lambda text: bus.emit(Say(text)),
        show=lambda card: bus.emit(Card(card)),
        on_quit=bridge.quit_requested.emit,
        on_stage=bridge.stage_request.emit,
        announce=lambda text, card=None: inbox.put(("announce", (text, card))),
        ctx=ctx)
    if StageWindow is not None:
        from polaris.handctl import HandControlSkill
        registry.register(HandControlSkill(hands_ctl, lambda: ctx.stage_visible, bridge.stage_request.emit))
    brain = build_brain(cfg, registry, llm, ctx)
    listener = Listener(cfg, bus, on_utterance=lambda audio: inbox.put(("audio", audio)))
    assistant = Assistant(cfg, bus, inbox, listener,
                          stt_factory=lambda: STT(cfg, vocab), tts=make_tts(cfg), player=Player(bus),
                          brain=brain, registry=registry, ctx=ctx,
                          hide_stage=lambda: bridge.stage_request.emit(False))
    face = registry.get("face.scan")
    if face is not None:                                 # live spoken guidance while the scan skill is running
        from concurrent.futures import ThreadPoolExecutor
        _voice = ThreadPoolExecutor(max_workers=1)
        face.speak = lambda text: _voice.submit(assistant.say, text)

    if cfg.WAKE_ENGINE == "openwakeword":
        wakeword = WakeWordDetector(cfg, bus)
        wakeword.start()
        qt.aboutToQuit.connect(wakeword.stop)

    from polaris.cloud import CLOUD
    CLOUD.start(post_command=lambda t: inbox.put(("cmd", t)),
                announce=lambda text, card=None: inbox.put(("announce", (text, card))))

    hotkeys = Hotkeys({
        cfg.HOTKEY_LISTEN: assistant.post_arm,
        cfg.HOTKEY_YES: lambda: assistant.post_confirm(True),
        cfg.HOTKEY_NO: lambda: assistant.post_confirm(False),
        cfg.HOTKEY_STOP: assistant.post_interrupt,
        cfg.HOTKEY_QUIT: bridge.quit_requested.emit,
    })
    hotkeys.start()
    if cfg.CONSOLE_INPUT and sys.stdin is not None and sys.stdin.isatty():
        start_console(assistant.post_text)

    threading.Thread(target=assistant.run, daemon=True, name="assistant").start()
    qt.aboutToQuit.connect(assistant.stop)
    qt.aboutToQuit.connect(hotkeys.stop)
    code = qt.exec()
    logging.shutdown()
    os._exit(code or 0)