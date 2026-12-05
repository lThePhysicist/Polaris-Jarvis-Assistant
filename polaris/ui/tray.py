from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

def make_tray(app, name, on_quit):
    """Görev çubuğu simgesi (Windows 11'de gizli simgeler '^' altında olabilir). Referansları döndürür, sakla."""
    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 200, 255))
    p.drawEllipse(4, 4, 24, 24)
    p.setBrush(QColor(0, 20, 30))
    p.drawEllipse(11, 11, 10, 10)
    p.end()
    tray = QSystemTrayIcon(QIcon(pm), app)
    menu = QMenu()
    action = menu.addAction(f"Quit {name}")
    action.triggered.connect(on_quit)
    tray.setContextMenu(menu)
    tray.setToolTip(name)
    tray.show()
    return tray, menu, action