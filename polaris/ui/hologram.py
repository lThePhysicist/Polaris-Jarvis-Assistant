import math
from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import QBrush, QColor, QPen, QRadialGradient

def _c(rgb, a):
    return QColor(rgb[0], rgb[1], rgb[2], int(max(0, min(255, a))))

def draw_orb(p, cx, cy, r, t, level, state, rgb, awake):
    """Hologram çekirdek: parıltı + dönen kesikli halkalar + ses çubukları + nabız."""
    base = 1.0 if awake else 0.45
    g = QRadialGradient(QPointF(cx, cy), r * 1.6)
    g.setColorAt(0.0, _c(rgb, (60 + 140 * level) * base))
    g.setColorAt(0.55, _c(rgb, (18 + 60 * level) * base))
    g.setColorAt(1.0, _c(rgb, 0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(g))
    p.drawEllipse(QPointF(cx, cy), r * 1.6, r * 1.6)

    speed = 2.2 if state == "thinking" else 0.7
    for i, (k, w, a) in enumerate(((1.0, 2, 200), (0.82, 1.5, 150), (0.64, 1, 110))):
        rad = r * k
        pen = QPen(_c(rgb, a * base), w)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        rect = QRectF(cx - rad, cy - rad, 2 * rad, 2 * rad)
        start = (t * speed * 40 * (1 if i % 2 == 0 else -1) + i * 60) % 360
        for j in range(4):
            p.drawArc(rect, int((start + j * 90) * 16), int(50 * 16))

    n, r0 = 72, r * 0.46
    p.setPen(QPen(_c(rgb, 230 * base), 2))
    for i in range(n):
        ang = 2 * math.pi * i / n
        wave = 0.5 + 0.5 * math.sin(i * 0.7 + t * 7) * math.sin(i * 0.23 - t * 3)
        idle_breath = r * 0.02 * (0.5 + 0.5 * math.sin(t * 1.5 + i * 0.3))
        length = r * (0.05 + 0.42 * level * (0.35 + 0.65 * wave)) + idle_breath
        p.drawLine(QPointF(cx + r0 * math.cos(ang), cy + r0 * math.sin(ang)),
                   QPointF(cx + (r0 + length) * math.cos(ang), cy + (r0 + length) * math.sin(ang)))

    pulse = 0.5 + 0.5 * math.sin(t * 3)
    core = r * (0.16 + 0.04 * pulse + 0.10 * level)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_c(rgb, (170 + 60 * level) * base))
    p.drawEllipse(QPointF(cx, cy), core, core)

def draw_panel(p, rect, rgb, t):
    """Cam panel: yarı saydam zemin, parlayan kenar, köşe işaretleri, tarama çizgileri."""
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 18, 28, 150))
    p.drawRoundedRect(rect, 10, 10)
    p.setPen(QPen(_c(rgb, 150), 1.2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(rect, 10, 10)

    x0, y0, x1, y1 = rect.left(), rect.top(), rect.right(), rect.bottom()
    p.setPen(QPen(_c(rgb, 255), 2))
    for x, y, sx, sy in ((x0, y0, 1, 1), (x1, y0, -1, 1), (x0, y1, 1, -1), (x1, y1, -1, -1)):
        p.drawLine(QPointF(x, y), QPointF(x + sx * 16, y))
        p.drawLine(QPointF(x, y), QPointF(x, y + sy * 16))

    p.setPen(QPen(QColor(120, 230, 255, 10), 1))
    y = y0 + 2
    while y < y1:
        p.drawLine(QPointF(x0 + 2, y), QPointF(x1 - 2, y))
        y += 3
    sy = y0 + (t * 60) % rect.height()
    p.setPen(QPen(_c(rgb, 40), 2))
    p.drawLine(QPointF(x0 + 2, sy), QPointF(x1 - 2, sy))