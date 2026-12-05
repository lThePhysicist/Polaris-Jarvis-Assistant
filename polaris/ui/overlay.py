import time
from PySide6.QtCore import QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter
from PySide6.QtWidgets import QWidget
from polaris.ui import hologram, theme

_TEXT_FLAGS = (Qt.AlignmentFlag.AlignLeft.value | Qt.AlignmentFlag.AlignTop.value
               | Qt.TextFlag.TextWordWrap.value)

def _fmt_hotkey(s):
    return s.replace("<", "").replace(">", "").title()

class Overlay(QWidget):
    """Small see-through corner HUD. Clicks pass through it to the window behind (quit from the tray icon)."""
    def __init__(self, bridge, cfg):
        super().__init__()
        self.cfg, self._bridge = cfg, bridge
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus
                            | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.resize(cfg.UI_WIDTH, cfg.UI_HEIGHT)
        self._place()

        self.state, self.awake = "idle", False
        self.level_mic = self.level_out = self._level = 0.0
        self.say_text, self.say_t0 = "", 0.0
        self.heard_text, self.confirm_text = "", ""
        self.t0 = time.perf_counter()
        self._hint = f"[YES / NO]   {_fmt_hotkey(cfg.HOTKEY_YES)}  /  {_fmt_hotkey(cfg.HOTKEY_NO)}"

        bridge.state.connect(self._on_state)
        bridge.level.connect(self._on_level)
        bridge.say.connect(self._on_say)
        bridge.heard.connect(lambda t: setattr(self, "heard_text", t))
        bridge.confirm.connect(lambda t: setattr(self, "confirm_text", t))
        bridge.awake.connect(lambda a: setattr(self, "awake", a))

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(16)

    def _place(self):
        geo = QGuiApplication.primaryScreen().availableGeometry()
        w, h, m = self.width(), self.height(), self.cfg.UI_MARGIN
        if self.cfg.UI_CORNER == "bottom-left":
            x = geo.left() + m
        elif self.cfg.UI_CORNER == "bottom-center":
            x = geo.center().x() - w // 2
        else:
            x = geo.right() - w - m
        self.move(x, geo.bottom() - h - m)

    # ---- olaylar ----
    def _on_state(self, s):
        self.state = s

    def _on_level(self, v, src):
        if src == "mic":
            self.level_mic = v
        else:
            self.level_out = v

    def _on_say(self, text):
        self.say_text, self.say_t0 = text, time.perf_counter()

    def _tick(self):
        if self.state == "speaking":
            target = self.level_out
        elif self.state in ("listening", "confirming"):
            target = self.level_mic
        else:
            target = 0.0
        self._level += (target - self._level) * (0.35 if target > self._level else 0.12)
        self.update()

    # ---- drawing ----
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = time.perf_counter() - self.t0
        rgb = theme.COLORS.get(self.state, theme.COLORS["idle"])
        W, H = self.width(), self.height()
        r = H * 0.34
        cx, cy = W - r * 1.45, H / 2                       # orb sits in the corner, text grows to its left
        quiet = (self.state == "idle" and not self.awake and not self.confirm_text
                 and time.perf_counter() - self.say_t0 > self.cfg.UI_TEXT_SECONDS)
        p.setOpacity(self.cfg.UI_OPACITY * (0.6 if quiet else 1.0))
        hologram.draw_orb(p, cx, cy, r, t, self._level, self.state, rgb, self.awake)
        if quiet:
            return                                          # standby: only a faint orb
        panel = QRectF(6, H * 0.12, cx - r * 1.4 - 6, H * 0.76)
        hologram.draw_panel(p, panel, rgb, t)
        p.setOpacity(1.0)
        self._draw_text(p, panel, rgb)

    @staticmethod
    def _shadowed(p, rect, flags, text):
        pen = p.pen()
        p.setPen(QColor(0, 0, 0, 200))
        for dx, dy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
            p.drawText(rect.translated(dx, dy), flags, text)
        p.setPen(pen)
        p.drawText(rect, flags, text)

    def _draw_text(self, p, panel, rgb):
        pad = 10
        r = panel.adjusted(pad, 6, -pad, -4)
        head = QFont("Consolas", 9)
        head.setBold(True)
        head.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.5)
        p.setFont(head)
        p.setPen(QColor(rgb[0], rgb[1], rgb[2], 235))
        label = theme.LABELS.get(self.state, "")
        if self.state == "idle" and not self.awake:
            label = "STANDBY"
        self._shadowed(p, QRectF(r.left(), r.top(), r.width(), 16), Qt.AlignmentFlag.AlignLeft.value,
                   f"{self.cfg.NAME.upper()}  //  {label}")

        body = QRectF(r.left(), r.top() + 18, r.width(), r.height() - 34)
        p.setFont(QFont("Consolas", 10))
        if self.confirm_text:
            p.setPen(QColor(255, 190, 80, 240))
            self._shadowed(p, body, _TEXT_FLAGS, self.confirm_text + "\n\n" + self._hint)
            return
        shown = int((time.perf_counter() - self.say_t0) * 55)          # typewriter effect
        p.setPen(QColor(200, 245, 255, 235))
        cursor = "▌" if int(time.perf_counter() * 2) % 2 == 0 and shown < len(self.say_text) else ""
        self._shadowed(p, body, _TEXT_FLAGS, self.say_text[:shown] + cursor)
        if self.heard_text:
            p.setFont(QFont("Consolas", 9))
            p.setPen(QColor(120, 200, 220, 160))
            self._shadowed(p, QRectF(r.left(), r.bottom() - 18, r.width(), 18),
                       Qt.AlignmentFlag.AlignLeft.value, "› " + self.heard_text)