from PySide6.QtCore import QObject, Signal

class UiBridge(QObject):
    """Arka plan thread'lerinden gelen olayları güvenle arayüz thread'ine taşır (Qt sinyalleri)."""
    state = Signal(str)
    level = Signal(float, str)
    say = Signal(str)
    heard = Signal(str)
    confirm = Signal(str)          # "" = kapandı
    awake = Signal(bool)
    card = Signal(str)             # JSON: tam ekran sahnede gösterilecek kart
    hand = Signal(str)             # JSON hand keypoints for touch-free stage control
    overlay_hide = Signal(bool)    # True = hide the small Jarvis panel (photo analysis takes a clean screenshot)
    stage_request = Signal(bool)   # True = tam ekranı aç, False = kapat
    quit_requested = Signal()