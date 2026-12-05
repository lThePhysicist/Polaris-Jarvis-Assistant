import json
import threading
import logging
import time
from pathlib import Path
from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QMainWindow

log = logging.getLogger("polaris.stage")

class StageWindow(QMainWindow):
    """Tam ekran hologram sahne. Çizimi stage.html yapar; burası sadece olayları ona iletir."""
    visibility_changed = Signal(bool)

    def __init__(self, bridge, cfg):
        super().__init__()
        self.cfg = cfg
        self.setWindowTitle("Stage")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.view = QWebEngineView(self)
        self.view.page().setBackgroundColor(QColor("#02070b"))
        from PySide6.QtWebEngineCore import QWebEngineSettings      # file:// page: allow remote thumbnails directly
        self.view.settings().setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)
        # scene/focus photos are file:/// images in ~/.jarvis_cache/scene/stage (off by default in this Qt; without it
        # the analysis card showed an empty frame). stage.html's CSP + safeUrl only allow that one folder.
        self.view.settings().setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        self.setCentralWidget(self.view)

        self._ready, self._queue = False, []
        self._state, self._last_activity = "idle", time.time()
        self._lvl = [0.0, 0.0]                                  # [mikrofon, hoparlör]
        self._sent = (-1.0, -1.0)

        self.view.loadFinished.connect(self._on_loaded)
        self.view.titleChanged.connect(self._on_title)          # JS -> Python kanalı (Esc, log)
        self.view.load(QUrl.fromLocalFile(str(Path(__file__).with_name("stage.html"))))
        QShortcut(QKeySequence("Esc"), self, activated=self.hide_stage)

        bridge.state.connect(self._on_state)
        bridge.level.connect(self._on_level)
        bridge.say.connect(lambda t: self._push(f"P.say({json.dumps(t)})"))
        bridge.heard.connect(lambda t: self._push(f"P.heard({json.dumps(t)})"))
        bridge.confirm.connect(lambda t: self._push(f"P.confirm({json.dumps(t)})"))
        bridge.awake.connect(lambda a: self._push(f"P.awake({'true' if a else 'false'})"))
        bridge.card.connect(self._on_card)
        self._bridge = bridge
        bridge.hand.connect(lambda j: self.isVisible() and self._ready and self._js(f"P.hand({j})"))

        self._lvl_timer = QTimer(self)
        self._lvl_timer.timeout.connect(self._flush_level)
        self._lvl_timer.start(50)
        self._idle_timer = QTimer(self)
        self._idle_timer.timeout.connect(self._check_idle)
        self._idle_timer.start(1000)

    # ---- açma / kapama ----
    def show_stage(self):
        self._last_activity = time.time()
        self.showFullScreen()
        self.raise_()
        self.activateWindow()

    def hide_stage(self):
        self.hide()

    def showEvent(self, e):
        super().showEvent(e)
        self._js("P.pause(false)")
        self.visibility_changed.emit(True)

    def hideEvent(self, e):
        super().hideEvent(e)
        self._js("P.pause(true)")                               # gizliyken çizim durur
        self.visibility_changed.emit(False)

    def closeEvent(self, e):
        e.ignore()
        self.hide_stage()

    # ---- JS köprüsü ----
    def _on_loaded(self, ok):
        self._ready = bool(ok)
        if ok:
            fps = int(getattr(self.cfg, "STAGE_FPS", 30))
            self.view.page().runJavaScript(f"P.config({{fps:{fps}}});P.name({json.dumps(self.cfg.NAME)});")
        for code in self._queue:
            self.view.page().runJavaScript(code)
        self._queue.clear()

    def _js(self, code):
        if self._ready:
            self.view.page().runJavaScript(code)
        else:
            self._queue.append(code)

    def _push(self, code):
        self._last_activity = time.time()
        self._js(code)

    def _on_title(self, title):
        if title.startswith("polaris:hide"):
            self.hide_stage()
        elif title.startswith("polaris:read:"):
            url = title.split(":", 3)[-1]
            if url.startswith(("http://", "https://")):
                threading.Thread(target=self._read, args=(url,), daemon=True).start()
        elif title.startswith("polaris:open:"):
            url = title.split(":", 3)[-1]
            if url.startswith(("http://", "https://")):
                import webbrowser
                self.hide_stage()
                webbrowser.open(url)
        elif title.startswith("polaris:log:"):
            log.info("JS: %s", title.split(":", 3)[-1])

    def _read(self, url):
        """Article -> big reader card on the stage (runs in a thread; the bridge signal hops to the GUI thread)."""
        from polaris.skills import newsfeed
        try:
            card = newsfeed.read_article(url)
        except Exception as e:
            log.info("reader failed %s: %s", url, e)
            card = {"kind": "article", "id": "art:" + url, "url": url, "title": "This page didn't load",
                    "paras": ["The site refused or timed out. Say 'open it in the browser' or use the button."]}
        self._bridge.card.emit(json.dumps(card, ensure_ascii=False))

    # ---- olaylar ----
    def _on_state(self, s):
        self._state = s
        self._push(f"P.state({json.dumps(s)})")

    def _on_level(self, v, src):
        self._lvl[0 if src == "mic" else 1] = v

    def _flush_level(self):
        if not (self.isVisible() and self._ready):
            return
        cur = (round(self._lvl[0] * 40) / 40, round(self._lvl[1] * 40) / 40)    # sadece değişince gönder
        if cur != self._sent:
            self._sent = cur
            self._js(f"P.level({cur[0]:.3f},{cur[1]:.3f})")

    # only these open the full-screen stage by themselves; answers, timers, stats stay in the corner HUD
    _AUTO_KINDS = ("map", "research", "news", "images")

    def _on_card(self, js_json):
        self._push(f"P.card({js_json})")
        try:
            kind = json.loads(js_json).get("kind")
        except ValueError:
            kind = None
        if not self.isVisible() and (kind == "_ui" or (self.cfg.STAGE_AUTO and kind in self._AUTO_KINDS)):
            self.show_stage()

    def _check_idle(self):
        limit = self.cfg.STAGE_AUTOHIDE
        if limit and self.isVisible() and self._state == "idle" and time.time() - self._last_activity > limit:
            self.hide_stage()